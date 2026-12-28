"""CalDAV stores a series and all its overrides in one resource (RFC 5545)."""

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import recurring_ical_events
from icalendar import Calendar


def wall(value, zone):
    if not isinstance(value, datetime):
        return datetime.combine(value, time.min)
    if value.tzinfo:
        return value.astimezone(zone).replace(tzinfo=None)
    return value


def stamp(value, zone):
    return wall(value, zone).isoformat(timespec="seconds")


def in_zone(value, zone):
    """Reject ambiguous and nonexistent local editor times."""
    local = value.replace(tzinfo=zone)
    if local.utcoffset() != local.replace(fold=1).utcoffset():
        raise ValueError("Choose a time outside the clock change")
    return local


def unsafe(event, zone):
    if any(isinstance(event.get(key), list) for key in ("SUMMARY", "DTSTART", "DTEND")):
        return "Multiple values need Apple Calendar."
    if "ATTENDEE" in event or "ORGANIZER" in event:
        return "Manage invitations in Apple Calendar."
    if any(k in event for k in ("EXDATE", "EXRULE", "RDATE", "RECURRENCE-ID")):
        return "Manage series exceptions in Apple Calendar."
    if "RRULE" in event:
        rule = event["RRULE"]
        if (
            isinstance(rule, list)
            or set(rule) - {"FREQ", "COUNT", "INTERVAL"}
            or rule.get("FREQ") != ["WEEKLY"]
        ):
            return "Manage this recurrence rule in Apple Calendar."
    if "DTEND" not in event or event.get("DURATION") or event.end <= event.start:
        return "This duration needs Apple Calendar."
    for key in ("DTSTART", "DTEND"):
        value = event[key]
        tz = value.params.get("TZID")
        if tz and (not getattr(value.dt, "tzinfo", None) or str(tz) != zone.key):
            return "Manage this calendar time zone in Apple Calendar."
        if isinstance(value.dt, datetime):
            shown = wall(value.dt, zone)
            if shown.second or shown.microsecond:
                return "This event needs seconds precision."
            if value.dt.tzinfo:
                try:
                    in_zone(shown, zone)
                except ValueError:
                    return "Manage clock changes in Apple Calendar."
                if "RRULE" in event and not tz and zone.key != "UTC":
                    return "Manage fixed UTC series in Apple Calendar."
    return ""


class Resource:
    def __init__(self, raw, source, href, version, timezone):
        self.raw = raw
        self.zone = ZoneInfo(timezone)
        self.identity = {"source": source, "resource": href, "version": version}
        self.calendar = Calendar.from_ical(raw)
        events = self.calendar.walk("VEVENT")
        if (
            not events
            or any(not e.get("UID") for e in events)
            or len({str(e["UID"]) for e in events}) != 1
        ):
            raise ValueError("Expected one event UID per resource")
        if any(c.errors for c in self.calendar.walk()):
            raise ValueError("Incomplete calendar resource")
        for event in events:
            # Cancellation notices can identify an instance without repeating
            # its start. Supply the original slot only to the expansion copy.
            if (
                "DTSTART" not in event
                and "RECURRENCE-ID" in event
                and str(event.get("STATUS", "")).upper() == "CANCELLED"
            ):
                event.add("DTSTART", event["RECURRENCE-ID"].dt)
        roots = [e for e in events if "RECURRENCE-ID" not in e]
        if len(roots) > 1:
            raise ValueError("Ambiguous series")
        self.master = roots[0] if roots else events[0]
        self.uid = str(self.master["UID"])
        self.series = len(events) > 1 or any(
            k in self.master for k in ("RRULE", "RDATE", "RECURRENCE-ID")
        )
        self.cancelled = str(
            self.master.get("STATUS", "")
        ).upper() == "CANCELLED" and bool(roots)
        if self.cancelled or len(events) != 1 or not roots or "METHOD" in self.calendar:
            self.reason = "Manage cancellations, scheduling and series exceptions in Apple Calendar."
        else:
            self.reason = unsafe(self.master, self.zone)

    def fields(self, e):
        return dict(
            title=str(e.get("SUMMARY", "")),
            start=stamp(e.start, self.zone),
            end=stamp(e.end, self.zone),
            all_day=not isinstance(e.start, datetime),
        )

    def between(self, first: date, stop: date):
        if not 0 < (stop - first).days <= 62:
            raise ValueError("Invalid date range")
        if self.cancelled:
            return []
        start, end = (datetime.combine(d, time.min, self.zone) for d in (first, stop))
        results = []
        for e in recurring_ical_events.of(self.calendar).between(start, end):
            if str(e.get("STATUS", "")).upper() == "CANCELLED":
                continue
            # Compare instants for zoned events. Floating times and dates use the household zone.
            a, b = (
                v
                if isinstance(v, datetime) and v.tzinfo
                else wall(v, self.zone).replace(tzinfo=self.zone)
                for v in (e.start, e.end)
            )
            if (
                a.timestamp() >= end.timestamp()
                or b.timestamp() < start.timestamp()
                or (
                    b.timestamp() == start.timestamp() and a.timestamp() < b.timestamp()
                )
            ):
                continue
            original = e.get("RECURRENCE-ID")
            results.append(
                dict(
                    **self.identity,
                    **self.fields(e),
                    uid=self.uid,
                    series=self.series,
                    recurrence_id=original.dt.isoformat()
                    if self.series and original
                    else None,
                    reason=self.reason,
                    editor=None if self.reason else self.fields(self.master),
                )
            )
        return sorted(results, key=lambda r: r["start"])

    def rewrite(self, title, start=None, end=None):
        """Patch supported fields on a fresh parse, never on expanded instances."""
        if self.reason:
            raise ValueError(self.reason)
        if not isinstance(title, str) or not title.strip() or len(title) > 180:
            raise ValueError("Enter a title")
        cal = Calendar.from_ical(self.raw)
        event = cal.walk("VEVENT")[0]
        if title != str(event.get("SUMMARY", "")):
            params = getattr(event.get("SUMMARY"), "params", {})
            event.pop("SUMMARY", None)
            event.add("SUMMARY", title, parameters=params)
        if start is not None or end is not None:
            if (
                not start
                or not end
                or type(start) is not type(end)
                or type(start) is not type(event.start)
                or end <= start
            ):
                raise ValueError("Invalid interval or changed date type")
            for key, local in (("DTSTART", start), ("DTEND", end)):
                previous = event[key]
                if isinstance(local, datetime):
                    if local.tzinfo or local.second or local.microsecond:
                        raise ValueError("Use local times to the minute")
                    if previous.dt.tzinfo:
                        local = in_zone(local, self.zone).astimezone(previous.dt.tzinfo)
                del event[key]
                event.add(key, local, parameters=previous.params)
        event.pop("DTSTAMP", None)
        event.add("DTSTAMP", datetime.now(UTC))
        return cal.to_ical()
