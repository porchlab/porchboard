"""CalDAV stores a series and all its overrides in one resource (RFC 5545)."""

import re
from copy import deepcopy
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import recurring_ical_events
from dateutil.rrule import rrulestr
from dateutil.tz import datetime_exists
from icalendar import Calendar
from icalendar.parser import Contentline


def wall(value, zone):
    if not isinstance(value, datetime):
        return datetime.combine(value, time.min)
    if value.tzinfo:
        return value.astimezone(UTC).astimezone(zone).replace(tzinfo=None)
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
    title = str(event.get("SUMMARY", ""))
    if not title.strip() or len(title) > 180:
        return "Use Apple Calendar for missing titles or titles longer than 180 characters."
    if any(ch in str(event.get("SUMMARY", "")) for ch in "\r\n"):
        return "Manage multiline titles in Apple Calendar."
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
                if not datetime_exists(value.dt):
                    return "Manage clock changes in Apple Calendar."
                try:
                    in_zone(shown, zone)
                except ValueError:
                    return "Manage clock changes in Apple Calendar."
                if "RRULE" in event and not tz and zone.key != "UTC":
                    return "Manage fixed UTC series in Apple Calendar."
    return ""


def patch_fields(raw, event, keys):
    """Replace edited VEVENT fields without serializing alarms and unknown properties."""
    replacements = {}
    for name in keys:
        prop = event[name]
        replacements[name] = Contentline.from_parts(name, prop.params, prop).to_ical()
    lines = []
    for line in raw.replace(b"\r\n", b"\n").rstrip(b"\n").split(b"\n"):
        if line.startswith((b" ", b"\t")) and lines:
            lines[-1] += b"\r\n" + line
        else:
            lines.append(line)
    output = []
    depth = 0
    for line in lines:
        unfolded = re.sub(rb"\r\n[ \t]", b"", line)
        key = re.split(b"[;:]", unfolded, 1)[0].upper().decode("ascii")
        if unfolded.upper() == b"BEGIN:VEVENT":
            depth = 1
        elif depth and key == "BEGIN":
            if depth == 1:
                output.extend(replacements.values())
                replacements.clear()
            depth += 1
        elif depth and key == "END":
            depth -= 1
            if depth == 0:
                output.extend(replacements.values())
                replacements.clear()
        elif depth == 1 and key in keys:
            continue
        output.append(line)
    if depth or replacements:
        raise ValueError("Cannot safely update this resource")
    return b"\r\n".join(output) + b"\r\n"


def bounded(calendar, stop):
    for event in calendar.walk("VEVENT"):
        if "EXRULE" in event:
            raise ValueError("Unsupported legacy EXRULE")
        rule = event.get("RRULE")
        if not rule:
            continue
        if isinstance(rule, list) or rule.get("FREQ", [""])[0] not in {
            "DAILY",
            "WEEKLY",
            "MONTHLY",
            "YEARLY",
        }:
            raise ValueError("Unsupported recurrence frequency")
        if any(len(rule.get(k, [])) > 1 for k in ("BYSECOND", "BYMINUTE", "BYHOUR")):
            raise ValueError("Recurrence too dense")
        if rule.get("INTERVAL", [1])[0] < 1 or (stop.year - event.start.year) > 120:
            raise ValueError("Recurrence outside supported limits")


def nominal_days(value):
    match = re.match(rb"^\+?P(?:(\d+)([DW]))?", value.upper())
    if not match:
        raise ValueError("Unsupported event duration")
    return timedelta(days=int(match[1] or 0) * (7 if match[2] == b"W" else 1))


def duration_parts(raw, events):
    # Parsing DURATION as timedelta loses the distinction between P1D and PT24H.
    # Count the nominal days from the original property, including overrides.
    nominal = {}
    periods = {}
    components = []
    index = -1
    for line in re.sub(rb"\r?\n[ \t]", b"", raw).splitlines():
        name = re.split(b"[;:]", line, 1)[0].upper()
        if name not in {b"BEGIN", b"END", b"DURATION", b"RDATE"}:
            continue
        value = Contentline.from_ical(line).parts()[2].encode()
        if name == b"BEGIN":
            components.append(value.upper())
            if value.upper() == b"VEVENT":
                index += 1
        elif name == b"END" and components:
            components.pop()
        elif name == b"DURATION" and components and components[-1] == b"VEVENT":
            nominal[id(events[index])] = nominal_days(value)
        elif name == b"RDATE" and components and components[-1] == b"VEVENT":
            for entry in value.split(b","):
                if b"/" in entry:
                    periods.setdefault(id(events[index]), []).append(
                        entry.split(b"/")[-1]
                    )
    return nominal, periods


def period_ends(master, raw_periods):
    dates = master.get("RDATE", [])
    pairs = [
        item.dt
        for group in (dates if isinstance(dates, list) else [dates])
        for item in group.dts
        if isinstance(item.dt, tuple)
    ]
    ends = {}
    for (begin, span), text in zip(pairs, raw_periods, strict=True):
        if isinstance(span, timedelta):
            days = nominal_days(text)
            end = begin + days
            if begin.tzinfo:
                end = (end.astimezone(UTC) + (span - days)).astimezone(begin.tzinfo)
            else:
                end += span - days
        else:
            end = span
        ends[begin] = end
    return ends


def advance_rule(event, lower, overrides):
    """Skip whole intervals on the expansion copy. The original remains the editor template."""
    rule = event.get("RRULE")
    if not rule or rule.get("FREQ", [""])[0] not in ("DAILY", "WEEKLY"):
        return
    count = rule.get("COUNT", [None])[0]
    if count and (
        set(rule) - {"FREQ", "INTERVAL", "COUNT"}
        or isinstance(event.start, datetime)
        and event.start.tzinfo
        and event.start.tzinfo.utcoffset(None) is None
    ):
        # Finite compound rules need their original anchor to count exclusions.
        return
    stride = rule.get("INTERVAL", [1])[0] * (7 if rule["FREQ"][0] == "WEEKLY" else 1)
    # Keep a full interval before the search and allow for cross-zone boundaries,
    # overlapping spans and detached instances shifted into the requested range.
    anchor = wall(event.start, lower.tzinfo)
    earliest = lower.replace(tzinfo=None) - (wall(event.end, lower.tzinfo) - anchor)
    for slot, override in overrides.items():
        if "DTSTART" in override:
            earliest = min(
                earliest,
                lower.replace(tzinfo=None)
                - (wall(override.end, lower.tzinfo) - wall(slot, lower.tzinfo)),
            )
    steps = ((earliest - anchor).days - 3) // stride - 1
    if count:
        steps = min(steps, count - 1)
    if steps <= 0:
        return
    if count:
        rule["COUNT"] = [count - steps]
    for key in ("DTSTART", "DTEND"):
        if key in event:
            old = event.pop(key)
            event.add(
                key, old.dt + timedelta(days=stride * steps), parameters=old.params
            )


def expansion_calendar(calendar, overrides, lower, stop):
    """Normalize library edge cases on a copy, leaving provider bytes intact."""
    prepared = deepcopy(calendar)
    for event in prepared.walk("VEVENT"):
        if "RECURRENCE-ID" in event:
            continue
        advance_rule(event, lower, overrides)
        if overrides and "EXDATE" in event:
            exclusions = event.pop("EXDATE")
            for group in exclusions if isinstance(exclusions, list) else [exclusions]:
                group.dts[:] = [item for item in group.dts if item.dt not in overrides]
                if group.dts:
                    event.add("EXDATE", group, encode=False)
        rule = event.get("RRULE")
        if not rule or not isinstance(event.start, datetime) or not event.start.tzinfo:
            continue
        # A gap affects the final date only for finite rules in a changing zone.
        # At most one slot per day is supported. If COUNT extends beyond the
        # query regardless of gaps, filter only the returned occurrences below.
        count = rule.get("COUNT", [None])[0]
        if (
            not count
            or event.start.tzinfo.utcoffset(None) is not None
            or count
            > (stop.astimezone(event.start.tzinfo).date() - event.start.date()).days + 1
        ):
            continue
        raw = deepcopy(rule)
        raw.pop("COUNT", None)
        valid = skipped = 0
        for slot in rrulestr(raw.to_ical().decode(), dtstart=event.start):
            if slot >= stop or valid >= count:
                break
            if slot == event.start or datetime_exists(slot):
                valid += 1
            else:
                skipped += 1
        if skipped:
            rule["COUNT"] = [count + skipped]
    return prepared


class Resource:
    def __init__(self, raw, source, href, version, timezone):
        self.raw = raw.encode() if isinstance(raw, str) else raw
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
            for key in ("DTSTART", "DTEND", "RECURRENCE-ID", "EXDATE", "RDATE"):
                group = event.get(key, [])
                for prop in group if isinstance(group, list) else [group]:
                    if not prop.params.get("TZID"):
                        continue
                    for item in getattr(prop, "dts", [prop]):
                        values = item.dt if isinstance(item.dt, tuple) else (item.dt,)
                        if any(
                            isinstance(v, datetime) and v.tzinfo is None for v in values
                        ):
                            raise ValueError("Unresolved event time zone")
            # Cancellation notices can identify an instance without repeating
            # its start. Supply the original slot only to the expansion copy.
            if (
                "DTSTART" not in event
                and "RECURRENCE-ID" in event
                and str(event.get("STATUS", "")).upper() == "CANCELLED"
            ):
                event.add("DTSTART", event["RECURRENCE-ID"].dt)
        self.nominal, raw_periods = duration_parts(self.raw, events)
        roots = [e for e in events if "RECURRENCE-ID" not in e]
        if len(roots) > 1:
            raise ValueError("Ambiguous series")
        self.master = roots[0] if roots else events[0]
        self.periods = period_ends(self.master, raw_periods.get(id(self.master), []))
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
            if (
                self.series
                and not self.reason
                and datetime.now(self.zone).year + 1 - self.master.start.year > 120
            ):
                self.reason = "This series starts outside the supported editing range."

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
        bounded(self.calendar, stop)
        results = {}
        overrides = {
            e["RECURRENCE-ID"].dt: e
            for e in self.calendar.walk("VEVENT")
            if "RECURRENCE-ID" in e
        }
        ranges = sorted(
            (key, component)
            for key, component in overrides.items()
            if str(component["RECURRENCE-ID"].params.get("RANGE", "")).upper()
            == "THISANDFUTURE"
        )
        master = self.master
        dates = master.get("RDATE", [])
        explicit = {
            item.dt
            for group in (dates if isinstance(dates, list) else [dates])
            for item in group.dts
            if not isinstance(item.dt, tuple)
        }
        explicit.update(self.periods)
        explicit.update(overrides)
        explicit.add(master.start)
        # Search back to the start of any long period still active at the boundary.
        lower = start - timedelta(days=1) if first > date.min else start
        for begin, finish in self.periods.items():
            if wall(finish, self.zone) > start.replace(tzinfo=None):
                lower = min(lower, wall(begin, self.zone).replace(tzinfo=self.zone))
        if start.year - lower.year > 120:
            raise ValueError("Period outside supported limits")
        prepared = expansion_calendar(self.calendar, overrides, lower, end)
        for e in recurring_ical_events.of(prepared).between(lower, end):
            if str(e.get("STATUS", "")).upper() == "CANCELLED":
                continue
            # Never synthesize an EXDATE for a nonexistent wall time. It can
            # alias a valid, independently supplied RDATE in UTC.
            original = e.get("RECURRENCE-ID")
            if (
                original
                and "RRULE" in master
                and original.dt not in explicit
                and isinstance(original.dt, datetime)
                and original.dt.tzinfo
                and not datetime_exists(original.dt)
            ):
                continue
            finish = e.end
            template = master
            if original:
                for slot, override in ranges:
                    if slot > original.dt:
                        break
                    template = override
                template = overrides.get(original.dt, template)
            if e.start in self.periods and template is master:
                finish = self.periods[e.start]
            elif (
                id(template) in self.nominal
                and isinstance(e.start, datetime)
                and e.start.tzinfo
            ):
                nominal = self.nominal[id(template)]
                elapsed = template.decoded("DURATION") - nominal
                finish = ((e.start + nominal).astimezone(UTC) + elapsed).astimezone(
                    self.zone
                )
            elif (
                "DTEND" in template
                and isinstance(template.start, datetime)
                and template.start.tzinfo
                and isinstance(e.start, datetime)
                and e.start.tzinfo
            ):
                exact = template.end.astimezone(UTC) - template.start.astimezone(UTC)
                finish = (e.start.astimezone(UTC) + exact).astimezone(self.zone)
            # Compare instants for zoned events. Floating times and dates use the household zone.
            a, b = (
                v
                if isinstance(v, datetime) and v.tzinfo
                else wall(v, self.zone).replace(tzinfo=self.zone)
                for v in (e.start, finish)
            )
            if (
                a.timestamp() >= end.timestamp()
                or b.timestamp() < start.timestamp()
                or (
                    b.timestamp() == start.timestamp() and a.timestamp() < b.timestamp()
                )
            ):
                continue
            fields = self.fields(e)
            fields["end"] = stamp(finish, self.zone)
            slot = original.dt if original else e.start
            identity = (
                slot.astimezone(UTC)
                if isinstance(slot, datetime) and slot.tzinfo
                else slot
            )
            if identity in results and slot not in overrides:
                continue
            results[identity] = dict(
                **self.identity,
                **fields,
                uid=self.uid,
                series=self.series,
                recurrence_id=original.dt.isoformat()
                if self.series and original
                else None,
                reason=self.reason,
                editor=None if self.reason else self.fields(self.master),
            )
        return sorted(results.values(), key=lambda r: r["start"])

    def rewrite(self, title, start=None, end=None):
        """Patch supported fields on a fresh parse, never on expanded instances."""
        if self.reason:
            raise ValueError(self.reason)
        if not isinstance(title, str) or not title.strip() or len(title) > 180:
            raise ValueError("Enter a title")
        cal = Calendar.from_ical(self.raw)
        event = cal.walk("VEVENT")[0]
        keys = ["DTSTAMP"]
        if title != str(event.get("SUMMARY", "")):
            keys.append("SUMMARY")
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
                keys.append(key)
                del event[key]
                event.add(key, local, parameters=previous.params)
        event.pop("DTSTAMP", None)
        event.add("DTSTAMP", datetime.now(UTC))
        updated = patch_fields(self.raw, event, keys)
        if self.series:
            # Leave room for the next year in visible spillover ranges.
            now = datetime.now(self.zone).date()
            bounded(Calendar.from_ical(updated), date(now.year + 1, 1, 1))
        return updated


def new_event(uid, title, start, end, weekly=False):
    from icalendar import Event

    cal = Calendar()
    cal.add("version", "2.0")
    cal.add("prodid", "-//PorchBoard//Pilot//EN")
    event = Event()
    event.add("uid", uid)
    event.add("dtstamp", datetime.now(UTC))
    event.add("summary", title)
    event.add("dtstart", start)
    event.add("dtend", end)
    if weekly:
        event.add("rrule", {"FREQ": "WEEKLY"})
    cal.add_component(event)
    return cal.to_ical()
