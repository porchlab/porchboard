"""CalDAV stores a series and all its overrides in one resource (RFC 5545)."""

import re
from copy import deepcopy
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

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


def time_basis(event, key):
    value = event[key].dt
    if not isinstance(value, datetime):
        return "All day"
    if value.tzinfo is None:
        return "Floating time"
    return str(event[key].params.get("TZID") or "UTC")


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
            end = begin + days if days else begin
            if begin.tzinfo:
                end = (end.astimezone(UTC) + (span - days)).astimezone(begin.tzinfo)
            else:
                end += span - days
        else:
            end = span
        ends[begin] = end
    return ends


def identity(value):
    # Never compare a UTC clock reading with an unrelated local clock reading.
    if isinstance(value, datetime) and value.tzinfo:
        return value.astimezone(UTC)
    return value


def instances(event, key):
    groups = event.get(key, [])
    for group in groups if isinstance(groups, list) else [groups]:
        for item in group.dts:
            yield item.dt[0] if isinstance(item.dt, tuple) else item.dt


def check_filters(rule, origin):
    """dateutil checks UNTIL only when yielding. Admit productive patterns."""
    freq = rule["FREQ"][0]
    extra = set(rule) - {
        "FREQ",
        "INTERVAL",
        "WKST",
        "UNTIL",
        "BYDAY",
        "BYMONTH",
        "BYMONTHDAY",
    }
    months = rule.get("BYMONTH", [])
    days = rule.get("BYMONTHDAY", [])
    weekdays = rule.get("BYDAY", [])
    if (
        extra
        or (months and freq != "YEARLY")
        or (days and (weekdays or freq not in ("MONTHLY", "YEARLY")))
        or any(not 1 <= m <= 12 for m in months)
    ):
        raise ValueError("Unsupported recurrence filters")
    if weekdays:
        if len({len(day) > 2 for day in weekdays}) > 1:
            raise ValueError("Unsupported mixed ordinal weekday filters")
        # Limit ordinal positions to those present in every month.
        pattern = r"(?:[+-]?[1-4])?" if freq in ("MONTHLY", "YEARLY") else ""
        if any(
            not re.fullmatch(pattern + r"(MO|TU|WE|TH|FR|SA|SU)", d) for d in weekdays
        ):
            raise ValueError("Unsupported weekday filter")
        if (
            freq == "DAILY"
            and rule.get("INTERVAL", [1])[0] % 7 == 0
            and ("MO", "TU", "WE", "TH", "FR", "SA", "SU")[origin.weekday()]
            not in weekdays
        ):
            raise ValueError("Unreachable weekday")
    elif months or days:
        from calendar import monthrange

        # Gregorian month lengths repeat after 400 years. Prove at least
        # one valid month/day exists along this interval's progression.
        step = rule.get("INTERVAL", [1])[0] * (12 if freq == "YEARLY" else 1)

        def reachable():
            for i in range(4800 if freq == "MONTHLY" else 400):
                year, month = divmod(origin.year * 12 + origin.month - 1 + step * i, 12)
                for m in months or [month + 1]:
                    length = monthrange(2000 + year % 400, m)[1]
                    if any(1 <= abs(d) <= length for d in days or [origin.day]):
                        return True
            return False

        if not reachable():
            raise ValueError("Unreachable month day")


def rule_slots(event, lower, stop):
    """Seek by whole intervals where the remaining count is known."""
    if "RRULE" not in event:
        return
    rule = deepcopy(event["RRULE"])
    origin = event.start
    timed = isinstance(origin, datetime)
    anchor = origin if timed else datetime.combine(origin, time.min)
    zone = anchor.tzinfo
    if zone:
        lower, stop = lower.astimezone(zone), stop.astimezone(zone)
    else:
        lower, stop = lower.replace(tzinfo=None), stop.replace(tzinfo=None)
    if anchor >= stop:
        return
    count = rule.pop("COUNT", [None])[0]
    freq = rule["FREQ"][0]
    # Density validation limits rules to one candidate per day. COUNT cannot
    # expire before the upper bound in this case, even across missing hours.
    if count and count > (stop.date() - anchor.date()).days + 1:
        count = None
    simple = not set(rule) - {"FREQ", "INTERVAL"}
    if freq in ("DAILY", "WEEKLY"):
        stride = rule.get("INTERVAL", [1])[0] * (7 if freq == "WEEKLY" else 1)
        if simple and count and count * stride > (stop.date() - anchor.date()).days:
            count = None
        if not count or (simple and (not zone or zone.utcoffset(None) is not None)):
            steps = max(0, (lower.date() - anchor.date()).days // stride - 1)
            if count:
                count -= steps
                if count <= 0:
                    return
            anchor += timedelta(days=steps * stride)
    check_filters(rule, origin)
    until = rule.get("UNTIL", [None])[0]
    if until is not None and not isinstance(until, datetime):
        until = datetime.combine(until, time.min)
    if until is None or until > stop:
        rule["UNTIL"] = [stop.astimezone(UTC) if zone else stop]
    candidates = rrulestr(rule.to_ical().decode(), dtstart=anchor)
    # Weekly COUNT counts real instances, excluding clock gaps. Allow the
    # same skips as the editor, still bounded by the 120-year weekly window.
    budget = 6400 if simple and freq == "WEEKLY" and count and count <= 4096 else 4096
    for index, slot in enumerate(candidates):
        if index >= budget:
            raise ValueError("Recurrence exceeds expansion budget")
        if slot >= stop:
            break
        if zone and slot != origin and not datetime_exists(slot):
            continue
        if slot >= lower:
            yield slot if timed else slot.date()
        if count is not None:
            count -= 1
            if count <= 0:
                break


def occurrences(master, overrides, lower, stop):
    """Apply exclusions and detached instances by original recurrence identity."""
    if "RECURRENCE-ID" not in master:
        ranges = sorted(
            (key, e)
            for key, e in overrides.items()
            if str(e["RECURRENCE-ID"].params.get("RANGE", "")).upper()
            == "THISANDFUTURE"
        )
        # Include slots shifted into view and spans overlapping the lower edge.
        before = master.end - master.start
        after = timedelta()
        for _, e in ranges:
            original = e["RECURRENCE-ID"].dt
            before = max(before, e.end - original)
            after = max(after, original - e.start)
        margin = timedelta(days=2)
        excluded = {identity(d) for d in instances(master, "EXDATE")}
        slots = {
            identity(d): d
            for d in rule_slots(master, lower - before - margin, stop + after + margin)
        }
        for d in instances(master, "RDATE"):
            slots.setdefault(identity(d), d)
        slots[identity(master.start)] = master.start
        for key, slot in slots.items():
            if key in excluded or key in overrides:
                continue
            template = master
            begin = slot
            for boundary, e in ranges:
                if boundary > key:
                    break
                template = e
                original = e["RECURRENCE-ID"].dt
                if isinstance(slot, datetime) and slot.tzinfo:
                    zone = master.start.tzinfo
                    shifted = e.start.astimezone(zone)
                    local = slot.astimezone(zone)
                    original = original.astimezone(zone)
                else:
                    local = slot
                    shifted = e.start
                offset = shifted - original
                begin = local if not offset else local + offset
                # Arithmetic resets fold. Preserve a supplied second reading
                # where the shifted local time also occurs twice.
                if (
                    offset
                    and isinstance(local, datetime)
                    and local.fold
                    and datetime_exists(begin)
                ):
                    begin = begin.replace(fold=1)
            yield slot, begin, template
    for e in overrides.values():
        yield e["RECURRENCE-ID"].dt, e.start, e


def validate_series_edit(calendar, zone):
    """Bound simple weekly editor eligibility arithmetically, without expansion."""
    stop = date(datetime.now(zone).year + 1, 2, 1)
    bounded(calendar, stop)
    master = calendar.walk("VEVENT")[0]
    origin = master.start
    if origin.year in (1, 9999):
        raise ValueError("Unsupported date range")
    rule = master["RRULE"]
    count = rule.get("COUNT", [0])[0]
    if (
        count
        and isinstance(origin, datetime)
        and origin.tzinfo
        and origin.tzinfo.utcoffset(None) is None
    ):
        stride = 7 * rule.get("INTERVAL", [1])[0]
        elapsed = (stop + timedelta(days=2) - origin.date()).days
        # No scan is needed while COUNT cannot expire. Once it can, the
        # earlier candidates of a changing zone must fit the rule budget.
        if count * stride <= elapsed and count > 4096:
            raise ValueError("Recurrence exceeds expansion budget")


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
        self.periods = {
            identity(k): v
            for k, v in period_ends(
                self.master, raw_periods.get(id(self.master), [])
            ).items()
        }
        self.uid = str(self.master["UID"])
        self.series = len(events) > 1 or any(
            k in self.master for k in ("RRULE", "RDATE", "RECURRENCE-ID")
        )
        self.cancelled = str(
            self.master.get("STATUS", "")
        ).upper() == "CANCELLED" and bool(roots)
        if (
            self.cancelled
            or len(events) != 1
            or not roots
            or "METHOD" in self.calendar
            or isinstance(self.master["UID"], list)
            or any(
                part.name not in ("VEVENT", "VTIMEZONE")
                for part in self.calendar.subcomponents
            )
        ):
            self.reason = "Manage cancellations, scheduling and series exceptions in Apple Calendar."
        else:
            self.reason = unsafe(self.master, self.zone)
            if self.series and not self.reason:
                try:
                    validate_series_edit(self.calendar, self.zone)
                except ValueError:
                    self.reason = (
                        "This series starts outside the supported editing range."
                    )

    def time_basis(self):
        return [
            time_basis(self.master, key)
            for key in ("DTSTART", "DTEND")
            if key in self.master
        ]

    def recurrence_summary(self):
        if not self.series:
            return ""
        rule = self.master.get("RRULE")
        if not rule or isinstance(rule, list):
            return "Custom series. Review details in Apple Calendar"
        freq = str(rule.get("FREQ", [""])[0]).upper()
        unit = {
            "WEEKLY": "week",
            "DAILY": "day",
            "MONTHLY": "month",
            "YEARLY": "year",
        }.get(freq)
        if not unit:
            return "Custom series. Review details in Apple Calendar"
        step = rule.get("INTERVAL", [1])[0]
        count = rule.get("COUNT", [None])[0]
        text = "Every " + unit if step == 1 else f"Every {step} {unit}s"
        partial = (
            set(rule) - {"FREQ", "INTERVAL", "COUNT", "UNTIL"}
            or any(k in self.master for k in ("RDATE", "EXDATE", "RECURRENCE-ID"))
            or len(self.calendar.walk("VEVENT")) > 1
        )
        if count:
            text += f" · rule count {count}" if partial else f" · {count} occurrences"
        if rule.get("BYDAY"):
            text += " · " + ", ".join(map(str, rule["BYDAY"]))
        if rule.get("UNTIL"):
            cutoff = rule["UNTIL"][0]
            text += " · until " + cutoff.isoformat()
            if isinstance(cutoff, datetime) and not cutoff.tzinfo:
                text += " (local time)"
        if partial:
            text += (
                " · Partial summary. Review recurrence and exceptions in Apple Calendar"
            )
        return text

    def fields(self, e):
        return dict(
            title=str(e.get("SUMMARY", "")),
            start=stamp(e.start, self.zone),
            end=stamp(e.end, self.zone),
            all_day=not isinstance(e.start, datetime),
        )

    def between(self, first: date, stop: date):
        if not 0 < (stop - first).days <= 62 or first.year == 1 or stop.year == 9999:
            raise ValueError("Invalid date range")
        try:
            return self._between(first, stop)
        except OverflowError as error:
            raise ValueError("Unsupported date arithmetic") from error

    def _between(self, first, stop):
        if self.cancelled:
            return []
        start, end = (datetime.combine(d, time.min, self.zone) for d in (first, stop))
        bounded(self.calendar, stop)
        results = {}
        overrides = {
            identity(e["RECURRENCE-ID"].dt): e
            for e in self.calendar.walk("VEVENT")
            if "RECURRENCE-ID" in e
        }
        master = self.master
        for slot, begin, template in occurrences(master, overrides, start, end):
            if str(template.get("STATUS", "")).upper() == "CANCELLED":
                continue
            key = identity(slot)
            span = template.end - template.start
            finish = begin + span if span else begin
            if key in self.periods and template is master:
                finish = self.periods[key]
            elif (
                id(template) in self.nominal
                and isinstance(begin, datetime)
                and begin.tzinfo
            ):
                nominal = self.nominal[id(template)]
                elapsed = template.decoded("DURATION") - nominal
                nominal_end = begin + nominal if nominal else begin
                finish = (nominal_end.astimezone(UTC) + elapsed).astimezone(self.zone)
            elif (
                "DTEND" in template
                and isinstance(template.start, datetime)
                and template.start.tzinfo
                and isinstance(begin, datetime)
                and begin.tzinfo
            ):
                exact = template.end.astimezone(UTC) - template.start.astimezone(UTC)
                finish = (begin.astimezone(UTC) + exact).astimezone(self.zone)
            # Compare instants for zoned events. Floating times and dates use the household zone.
            a, b = (
                v
                if isinstance(v, datetime) and v.tzinfo
                else wall(v, self.zone).replace(tzinfo=self.zone)
                for v in (begin, finish)
            )
            if (
                a.timestamp() >= end.timestamp()
                or b.timestamp() < start.timestamp()
                or (
                    b.timestamp() == start.timestamp() and a.timestamp() < b.timestamp()
                )
            ):
                continue
            fields = self.fields(template)
            fields.update(start=stamp(begin, self.zone), end=stamp(finish, self.zone))
            results[key] = dict(
                **self.identity,
                **fields,
                uid=self.uid,
                series=self.series,
                recurrence=self.recurrence_summary(),
                time_basis=self.time_basis(),
                recurrence_id=slot.isoformat() if self.series else None,
                reason=self.reason,
                editor=None if self.reason else self.fields(self.master),
            )
        return sorted(results.values(), key=lambda r: r["start"])

    def rewrite(self, title, start=None, end=None, *, view=None):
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
            validate_series_edit(Calendar.from_ical(updated), self.zone)
            candidate = Resource(
                updated,
                source=self.identity["source"],
                href=self.identity["resource"],
                version=self.identity["version"],
                timezone=self.zone.key,
            )
            upper = date(datetime.now(self.zone).year + 1, 2, 1)
            candidate.between(upper - timedelta(days=62), upper)
            if view is not None:
                candidate.between(*view)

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
    if isinstance(start, datetime) and start.tzinfo:
        cal.add_missing_timezones(
            first_date=date(max(1, start.year - 1), 1, 1),
            last_date=date(min(9999, end.year + 50), 1, 1),
        )
    return cal.to_ical()
