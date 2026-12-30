from datetime import date, datetime
from pathlib import Path

import pytest
from icalendar import Calendar

from pilot.ical import Resource


def fixture(name):
    return (Path(__file__).parent / "fixtures" / (name + ".ics")).read_bytes()


def read(raw, zone="America/New_York"):
    return Resource(raw, "school", "asset", '"v1"', zone)


def test_series():
    r = read(fixture("weekly"))
    rows = r.between(date(2026, 3, 1), date(2026, 4, 10))
    assert [x["start"] for x in rows] == [
        "2026-03-01T09:00:00",
        "2026-03-08T09:00:00",
        "2026-03-23T11:00:00",
        "2026-04-05T09:00:00",
    ]
    moved = rows[2]
    assert moved["recurrence_id"].startswith("2026-03-22T09:00")
    assert moved["uid"] == rows[0]["uid"] and moved["source"] == "school"
    assert moved["editor"] is None and moved["reason"]
    assert r.between(date(2026, 3, 23), date(2026, 3, 24)) == [moved]
    assert not r.between(date(2026, 3, 22), date(2026, 3, 23))
    with pytest.raises(ValueError):
        r.rewrite("Flatten")


@pytest.mark.parametrize("zone", ["America/New_York", "Pacific/Auckland"])
def test_dates(zone):
    r = read(fixture("holiday"), zone)
    (row,) = r.between(date(2026, 3, 3), date(2026, 3, 4))
    assert row["all_day"] and row["end"] == "2026-03-04T00:00:00"
    assert not r.between(date(2026, 3, 4), date(2026, 3, 5))
    r = read(fixture("alarm"), zone)
    (row,) = r.between(date(2026, 3, 4), date(2026, 3, 5))
    assert row["start"] == "2026-03-03T23:00:00"
    assert not row["all_day"]
    changed = r.rewrite("Museum", datetime(2026, 3, 4, 22), datetime(2026, 3, 4, 23))
    event = Calendar.from_ical(changed).walk("VEVENT")[0]
    assert event.start == datetime(2026, 3, 4, 22)
    assert str(event["SUMMARY"]) == "Museum"
    assert str(event["X-EXAMPLE"]) == "keep"
    assert event.walk("VALARM")[0].to_ical() == r.master.walk("VALARM")[0].to_ical()
    assert str(event["UID"]) == row["uid"]


def test_simple_series():
    raw = fixture("weekly").split(b"EXDATE")[0] + b"END:VEVENT\nEND:VCALENDAR\n"
    r = read(raw)
    assert not r.reason
    changed = r.rewrite("New name", datetime(2026, 3, 1, 10), datetime(2026, 3, 1, 11))
    rows = read(changed).between(date(2026, 3, 1), date(2026, 4, 10))
    assert len(rows) == 6 and all(row["start"].endswith("10:00:00") for row in rows)
    assert rows[-1]["editor"]["start"] == rows[0]["start"]
    assert read(raw, "UTC").reason
    with pytest.raises(ValueError):
        r.rewrite("Gap", datetime(2026, 3, 8, 2, 30), datetime(2026, 3, 8, 4))


def test_utc():
    raw = (
        fixture("alarm")
        .replace(b"T230000", b"T230000Z")
        .replace(b"T010000", b"T010000Z")
    )
    (row,) = read(raw).between(date(2026, 3, 3), date(2026, 3, 4))
    assert row["start"] == "2026-03-03T18:00:00"
    assert row["end"] == "2026-03-03T20:00:00"


def test_cancelled_slot_without_start():
    raw = fixture("weekly").replace(
        b"DTSTART;TZID=America/New_York:20260329T090000\nDTEND;TZID=America/New_York:20260329T100000\n",
        b"",
    )
    r = read(raw)
    assert len(r.between(date(2026, 3, 1), date(2026, 4, 10))) == 4
    assert not r.between(date(2026, 3, 29), date(2026, 3, 30))


def test_elapsed_duration():
    raw = fixture("weekly").split(b"EXDATE")[0] + b"END:VEVENT\nEND:VCALENDAR\n"
    raw = raw.replace(b"T090000", b"T003000").replace(b"T100000", b"T033000")
    (row,) = read(raw).between(date(2026, 3, 8), date(2026, 3, 9))
    assert row["end"] == "2026-03-08T04:30:00"


def test_protected_fields_and_limits():
    raw = fixture("alarm").replace(b"TRIGGER:-PT20M", b"TRIGGER:-PT24H")
    assert b"TRIGGER:-PT24H" in read(raw).rewrite("Renamed")
    with pytest.raises(ValueError, match="frequency"):
        read(fixture("weekly").replace(b"WEEKLY;COUNT=6", b"SECONDLY")).between(
            date(2026, 3, 1), date(2026, 3, 2)
        )


def test_mapped_dates_in_editor(page):
    from conftest import serve
    from playwright.sync_api import expect

    from pilot import create_app

    app = create_app(fictional=True)
    app.extensions["fixture_resources"].update(
        holiday=fixture("holiday"), workshop=fixture("weekly")
    )
    with serve(app) as url:
        page.clock.set_fixed_time("2026-03-01T12:00:00Z")
        page.goto(url)
        expect(
            page.locator(".event").filter(has_text="Lantern festival")
        ).to_have_count(3)
        page.get_by_text("Moved workshop", exact=False).click()
        expect(page.get_by_label("Event title")).to_be_disabled()
        expect(page.locator("dialog [role=alert]")).to_contain_text("exceptions")
        page.locator("#cancel").click()
        page.get_by_text("Lantern festival", exact=False).first.click()
        page.get_by_label("Event title").fill("Paper lanterns")
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.locator(".event").filter(has_text="Paper lanterns")).to_have_count(
            3
        )

        app.extensions["fixture_resources"]["dense"] = fixture("weekly").replace(
            b"WEEKLY;COUNT=6", b"HOURLY"
        )
        page.locator("#next").click()
        expect(page.locator("#status")).to_contain_text("Unsupported calendar")
        expect(page.locator(".event").filter(has_text="Paper lanterns")).to_have_count(
            3
        )
        del app.extensions["fixture_resources"]["dense"]
        page.get_by_role("button", name="Retry").click()
        expect(page.locator("#status")).to_be_empty()
        expect(page.locator("h1")).to_contain_text("April")
        app.extensions["fixture_resources"]["dense"] = fixture("weekly").replace(
            b"WEEKLY;COUNT=6", b"HOURLY"
        )
        page.reload()
        expect(page.locator("#status")).to_contain_text("Schedule unavailable")
        del app.extensions["fixture_resources"]["dense"]
        page.get_by_role("button", name="Retry").click()
        expect(page.locator("h1")).to_contain_text("March")


def test_duration_parts():
    raw = (
        fixture("weekly")
        .split(b"DTEND")[0]
        .replace(b"T090000", b"T003000")
        .replace(b"20260301T", b"20260308T")
    )
    for duration, expected in [
        (b"PT3H", "2026-03-08T04:30:00"),
        (b"PT24H", "2026-03-09T01:30:00"),
        (b"P1D", "2026-03-09T00:30:00"),
    ]:
        resource = read(
            raw + b"DURATION:" + duration + b"\nEND:VEVENT\nEND:VCALENDAR\n"
        )
        (row,) = resource.between(date(2026, 3, 8), date(2026, 3, 10))
        assert row["end"] == expected
    extra = (
        fixture("weekly").split(b"EXDATE")[0]
        + b"RDATE;VALUE=PERIOD:20260302T140000Z/20260302T170000Z\nEND:VEVENT\nEND:VCALENDAR\n"
    )
    (slot,) = read(extra).between(date(2026, 3, 2), date(2026, 3, 3))
    assert slot["end"] == "2026-03-02T12:00:00"
    assert read(fixture("alarm").replace(b"Mill visit", b"First\\nSecond")).reason


def test_rdate_and_range_overrides():
    base = fixture("weekly").split(b"EXDATE")[0]
    extra = (
        base.replace(
            b"RRULE:FREQ=WEEKLY;COUNT=6", b"RDATE;TZID=America/New_York:20260308T003000"
        )
        .replace(b"T090000", b"T003000")
        .replace(b"T100000", b"T033000")
    )
    (row,) = read(extra + b"END:VEVENT\nEND:VCALENDAR\n").between(
        date(2026, 3, 8), date(2026, 3, 9)
    )
    assert row["end"] == "2026-03-08T04:30:00"
    for duration in [b"DURATION:PT2H", b"DTEND;TZID=America/New_York:20260308T110000"]:
        override = (
            b"""END:VEVENT
BEGIN:VEVENT
UID:garden@example.invalid
DTSTAMP:20260101T000000Z
RECURRENCE-ID;TZID=America/New_York;RANGE=THISANDFUTURE:20260308T090000
DTSTART;TZID=America/New_York:20260308T090000
"""
            + duration
            + b"\nEND:VEVENT\nEND:VCALENDAR\n"
        )
        (row,) = read(base + override).between(date(2026, 3, 15), date(2026, 3, 16))
        assert row["end"] == "2026-03-15T11:00:00"


def test_explicit_periods():
    base = fixture("weekly").split(b"EXDATE")[0]
    for period, day, expected in [
        (b":20260302T140000Z/20260306T170000Z", 5, "2026-03-06T12:00:00"),
        (b";TZID=America/New_York:20260308T003000/PT3H", 8, "2026-03-08T04:30:00"),
    ]:
        raw = base + b"RDATE;VALUE=PERIOD" + period + b"\nEND:VEVENT\nEND:VCALENDAR\n"
        rows = read(raw).between(date(2026, 3, day), date(2026, 3, day + 1))
        assert expected in [row["end"] for row in rows]


def test_whitespace_on_time_edit():
    from pilot import create_app

    app = create_app(fictional=True)
    resources = app.extensions["fixture_resources"]
    resources["mill"] = fixture("alarm").replace(b"Mill visit", b"  Mill visit  ")
    client = app.test_client()
    item = next(
        e
        for e in client.get("/api/events?start=2026-03-03&end=2026-03-05").json[
            "events"
        ]
        if e["resource"] == "mill"
    )
    item["start"] = "2026-03-03T22:00"
    assert client.put("/api/events", json=item).status_code == 200
    assert b"SUMMARY:  Mill visit  \r\n" in resources["mill"]


def test_property_boundaries():
    changed = read(fixture("alarm")).rewrite("Renamed")
    assert changed.index(b"SUMMARY:Renamed") < changed.index(b"BEGIN:VALARM")
    assert "180" in read(fixture("alarm").replace(b"Mill visit", b"x" * 181)).reason
    raw = fixture("weekly").split(b"EXDATE")[0]
    end = b"END:VEVENT\nEND:VCALENDAR\n"
    quoted = (
        raw + b'RDATE;X-URL="https://example.invalid/calendar":20260302T140000Z\n' + end
    )
    assert len(read(quoted).between(date(2026, 3, 2), date(2026, 3, 3))) == 1
    with pytest.raises(ValueError, match="EXRULE"):
        read(raw + b"EXRULE:FREQ=WEEKLY;BYDAY=SU\n" + end).between(
            date(2026, 3, 1), date(2026, 3, 3)
        )


def test_unsafe_resource_edges():
    raw = (
        fixture("alarm")
        .replace(b"SUMMARY:Mill visit\n", b"")
        .replace(b"END:VEVENT", b"SUMMARY:Mill visit\nEND:VEVENT")
    )
    assert read(raw).rewrite("New").count(b"SUMMARY:") == 1
    with pytest.raises(ValueError, match="time zone"):
        read(fixture("weekly").replace(b"America/New_York", b"Unknown/Zone")).between(
            date(2026, 3, 1), date(2026, 4, 1)
        )
    raw = fixture("weekly").split(b"EXDATE")[0] + b"END:VEVENT\nEND:VCALENDAR\n"
    with pytest.raises(ValueError, match="limits"):
        read(raw).rewrite(
            "Too early", datetime(1900, 1, 1, 9), datetime(1900, 1, 1, 10)
        )


def test_nonexistent_slot_and_detached_exclusion():
    raw = fixture("weekly")
    gap = (
        raw.split(b"EXDATE")[0]
        .replace(b"T090000", b"T023000")
        .replace(b"T100000", b"T033000")
        .replace(b"COUNT=6", b"COUNT=3")
        + b"END:VEVENT\nEND:VCALENDAR\n"
    )
    series = read(gap)
    for _ in range(2):
        assert [
            row["start"][:10]
            for row in series.between(date(2026, 3, 1), date(2026, 4, 1))
        ] == ["2026-03-01", "2026-03-15", "2026-03-22"]
    moved = read(raw.replace(b"20260315T090000", b"20260315T090000,20260322T090000"))
    (row,) = moved.between(date(2026, 3, 22), date(2026, 3, 25))
    assert row["start"].startswith("2026-03-23") and row["recurrence_id"].startswith(
        "2026-03-22"
    )
    old = gap.replace(b"20260301T", f"{datetime.now().year - 120}0301T".encode())
    assert read(old).reason


def test_explicit_date_after_gap_and_fixed_offset():

    base = (
        fixture("weekly")
        .split(b"EXDATE")[0]
        .replace(b"T090000", b"T023000")
        .replace(b"T100000", b"T033000")
        .replace(b"COUNT=6", b"COUNT=3")
    )
    extra = (
        base
        + b"RDATE;TZID=America/New_York:20260308T033000\nEND:VEVENT\nEND:VCALENDAR\n"
    )
    rows = read(extra).between(date(2026, 3, 1), date(2026, 4, 1))
    assert len(rows) == 4 and rows[1]["start"] == "2026-03-08T03:30:00"
    for raw in (
        base.replace(b";COUNT=3", b""),
        base.replace(b"America/New_York", b"UTC"),
    ):
        assert read(raw + b"END:VEVENT\nEND:VCALENDAR\n").between(
            date(2026, 3, 1), date(2026, 4, 1)
        )


def test_gap_identity():
    base = (
        fixture("weekly")
        .split(b"EXDATE")[0]
        .replace(b"T090000", b"T023000")
        .replace(b"T100000", b"T033000")
        .replace(b"COUNT=6", b"COUNT=3")
    )
    shifted = (
        base
        + b"""END:VEVENT
BEGIN:VEVENT
UID:garden@example.invalid
RECURRENCE-ID;TZID=America/New_York;RANGE=THISANDFUTURE:20260301T023000
DTSTART;TZID=America/New_York:20260302T023000
DTEND;TZID=America/New_York:20260302T033000
END:VEVENT
END:VCALENDAR
"""
    )
    rows = read(shifted).between(date(2026, 3, 1), date(2026, 4, 1))
    assert [r["start"][:10] for r in rows] == ["2026-03-02", "2026-03-16", "2026-03-23"]
    explicit = (
        base.split(b"RRULE")[0]
        .replace(b"20260301T", b"20260308T")
        .replace(b"T033000", b"T043000")
        + b"END:VEVENT\nEND:VCALENDAR\n"
    )
    (row,) = read(explicit).between(date(2026, 3, 8), date(2026, 3, 9))
    assert row["start"] == "2026-03-08T03:30:00" and row["end"] == "2026-03-08T04:30:00"


def test_instants_and_bounded_query(monkeypatch):
    from dateutil.rrule import rrule

    base = fixture("weekly").split(b"RRULE")[0]
    raw = (
        base
        + b"RDATE;TZID=America/New_York:20260308T023000,20260308T033000\nEND:VEVENT\nEND:VCALENDAR\n"
    )
    assert len(read(raw).between(date(2026, 3, 8), date(2026, 3, 9))) == 1
    starts = []
    original = rrule._iter

    def tracked(self):
        for item in original(self):
            starts.append(item)
            yield item

    monkeypatch.setattr(rrule, "_iter", tracked)
    raw = (
        base.replace(b"20260301T", b"19100301T").replace(b"America/New_York", b"UTC")
        + b"RRULE:FREQ=DAILY\nEND:VEVENT\nEND:VCALENDAR\n"
    )
    series = read(raw, "UTC")
    rows = series.between(date(2026, 3, 1), date(2026, 3, 8))
    assert len(rows) == 7 and 0 < len(starts) < 40
    assert series.master.start.year == 1910
    starts.clear()
    finite = raw.replace(b"UTC", b"America/New_York").replace(
        b"DAILY", b"DAILY;COUNT=50000"
    )
    assert len(read(finite).between(date(2026, 3, 1), date(2026, 3, 8))) == 7
    assert 0 < len(starts) < 40


def test_independent_local_and_utc_slots():
    raw = (
        fixture("weekly").split(b"EXDATE")[0]
        + b"RDATE;TZID=America/New_York:20260301T140000\n"
    )
    for exclusion in (b";TZID=America/New_York:20260301T090000", b":20260301T140000Z"):
        event = read(raw + b"EXDATE" + exclusion + b"\nEND:VEVENT\nEND:VCALENDAR\n")
        (row,) = event.between(date(2026, 3, 1), date(2026, 3, 2))
        assert row["start"] == "2026-03-01T14:00:00"
    detached = (
        fixture("weekly")
        .split(b"EXDATE")[1]
        .split(b"END:VEVENT", 1)[1]
        .replace(b"20260322", b"20260301")
        .replace(b"20260323", b"20260302")
    )
    rows = read(raw + b"END:VEVENT" + detached).between(
        date(2026, 3, 1), date(2026, 3, 3)
    )
    assert [r["start"] for r in rows] == ["2026-03-01T14:00:00", "2026-03-02T11:00:00"]


def test_expansion_budget_and_calendar_edges():
    base = fixture("weekly").split(b"RRULE")[0].replace(b"20260301T", b"19100301T")
    for rule in [b"DAILY;COUNT=42000", b"YEARLY;BYDAY=MO,TU,WE,TH,FR,SA,SU"]:
        with pytest.raises(ValueError, match="budget"):
            read(
                base + b"RRULE:FREQ=" + rule + b"\nEND:VEVENT\nEND:VCALENDAR\n"
            ).between(date(2026, 3, 1), date(2026, 3, 8))
    for first, stop in [(date.min, date(1, 1, 2)), (date(9999, 12, 29), date.max)]:
        with pytest.raises(ValueError, match="date range"):
            read(fixture("alarm")).between(first, stop)


def test_coincident_utc_date_preserves_nominal_duration():
    base = fixture("weekly").split(b"DTEND")[0].replace(b"20260301T", b"20260228T")
    raw = (
        base
        + b"DURATION:P1D\nRRULE:FREQ=WEEKLY\nRDATE:20260307T140000Z\nEND:VEVENT\nEND:VCALENDAR\n"
    )
    (row,) = read(raw).between(date(2026, 3, 7), date(2026, 3, 8))
    assert row["end"] == "2026-03-08T09:00:00"


def test_unreachable_rule_and_unsafe_edit():
    base = fixture("weekly").split(b"EXDATE")[0] + b"END:VEVENT\nEND:VCALENDAR\n"
    with pytest.raises(ValueError, match="Unreachable"):
        read(base.replace(b"WEEKLY;COUNT=6", b"DAILY;INTERVAL=7;BYDAY=TU")).between(
            date(2026, 3, 1), date(2026, 3, 8)
        )
    short = read(base.replace(b"COUNT=6", b"UNTIL=20260308T130000Z"))
    assert len(short.between(date(2026, 3, 1), date(2026, 4, 1))) == 2
    old = datetime.now().year - 106
    with pytest.raises(ValueError, match="budget"):
        read(base.replace(b"COUNT=6", b"COUNT=5000")).rewrite(
            "Old", datetime(old, 3, 1, 9), datetime(old, 3, 1, 10)
        )


def test_ordinal_filters_and_long_editable_series():
    base = fixture("weekly").split(b"EXDATE")[0] + b"END:VEVENT\nEND:VCALENDAR\n"
    mixed = base.replace(b"WEEKLY;COUNT=6", b"MONTHLY;BYDAY=1MO,TU").replace(
        b"20260301T", b"20260302T"
    )
    with pytest.raises(ValueError, match="mixed ordinal"):
        read(mixed).between(date(2026, 3, 1), date(2026, 4, 1))
    old = datetime.now().year - 86
    raw = base.replace(b"COUNT=6", b"COUNT=10000").replace(
        b"20260301T", f"{old}0301T".encode()
    )
    assert b"SUMMARY:New" in read(raw).rewrite("New")
    assert read(raw.replace(b"COUNT=10000", b"COUNT=4200")).reason


def test_eligibility_does_not_expand_and_edit_checks_visible_range(monkeypatch):
    from pilot import create_app, ical

    base = fixture("weekly").split(b"EXDATE")[0] + b"END:VEVENT\nEND:VCALENDAR\n"
    with monkeypatch.context() as patch:
        patch.setattr(ical, "rrulestr", lambda *a, **k: pytest.fail("Eager expansion"))
        assert read(
            base.replace(b"COUNT=6", b"COUNT=4200").replace(b"20260301T", b"19400301T")
        ).reason
    app = create_app(fictional=True)
    resources = app.extensions["fixture_resources"]
    raw = base.replace(b";COUNT=6", b"").replace(b"America/New_York", b"UTC")
    resources["old"] = raw
    client = app.test_client()
    year = datetime.now().year + 14
    first, stop = f"{year}-03-01", f"{year}-04-01"
    event = client.get(f"/api/events?start={first}&end={stop}").json["events"][0]
    old = year - 130
    event.update(
        start=f"{old}-03-01T10:00",
        end=f"{old}-03-01T11:00",
        whole_series=True,
        view_start=first,
        view_stop=stop,
    )
    assert client.put("/api/events", json=event).status_code == 400
    assert resources["old"] == raw


def test_weekly_count_budget_ignores_gap_slots():
    raw = fixture("weekly").split(b"EXDATE")[0] + b"END:VEVENT\nEND:VCALENDAR\n"
    raw = (
        raw.replace(b"20260301T", b"19400107T")
        .replace(b"T090000", b"T023000")
        .replace(b"T100000", b"T033000")
        .replace(b"COUNT=6", b"COUNT=4096")
    )
    series = read(raw)
    assert series.between(date(1940, 1, 1), date(1940, 1, 14))[0]["editor"]
    assert b"SUMMARY:New" in series.rewrite("New")
    assert not series.between(date(2026, 1, 1), date(2026, 1, 14))


def test_editor_waits_for_displayed_range_while_navigating(page):
    from conftest import serve
    from playwright.sync_api import expect

    from pilot import create_app

    app = create_app(fictional=True)
    raw = fixture("weekly").split(b"EXDATE")[0] + b"END:VEVENT\nEND:VCALENDAR\n"
    app.extensions["fixture_resources"]["series"] = raw.replace(
        b"America/New_York", b"UTC"
    )
    with serve(app) as url:
        page.clock.set_fixed_time("2026-03-01T12:00:00Z")
        page.goto(url)
        workshop = page.locator(".event").filter(has_text="Garden workshop").first
        expect(workshop).to_be_visible()
        pending = []
        page.route("**/api/events?*", lambda route: pending.append(route))
        with page.expect_request("**/api/events?*"):
            page.locator("#next").click()
        expect(page.locator("#days")).to_have_js_property("inert", True)
        workshop.dispatch_event("click")
        expect(page.locator("dialog")).not_to_be_visible()
        pending.pop().continue_()
        expect(page.locator("h1")).to_contain_text("April")
        expect(page.locator("#days")).to_have_js_property("inert", False)
        page.unroute("**/api/events?*")
        workshop.click()
        with page.expect_request(lambda r: r.method == "PUT") as saving:
            page.get_by_role("button", name="Save", exact=True).click()
        data = saving.value.post_data_json
        assert (data["view_start"], data["view_stop"]) == ("2026-03-29", "2026-05-10")
        expect(page.locator("dialog")).not_to_be_visible()


def test_utc_range_identity_across_clock_change():
    raw = (
        fixture("weekly").split(b"EXDATE")[0]
        + b"""END:VEVENT
BEGIN:VEVENT
UID:garden@example.invalid
SUMMARY:Shifted
RECURRENCE-ID;RANGE=THISANDFUTURE:20260301T140000Z
DTSTART;TZID=America/New_York:20260301T100000
DTEND;TZID=America/New_York:20260301T110000
END:VEVENT
END:VCALENDAR
"""
    )
    (row,) = read(raw).between(date(2026, 3, 8), date(2026, 3, 9))
    assert row["start"] == "2026-03-08T10:00:00"
    assert row["end"] == "2026-03-08T11:00:00"
    utc = raw.replace(
        b"DTSTART;TZID=America/New_York:20260301T100000", b"DTSTART:20260301T150000Z"
    ).replace(b"DTEND;TZID=America/New_York:20260301T110000", b"DTEND:20260301T160000Z")
    assert read(utc).between(date(2026, 3, 8), date(2026, 3, 9)) == [row]


@pytest.mark.parametrize("minute,end", [(30, "02:30"), (45, "02:45")])
def test_range_override_keeps_explicit_second_fold(minute, end):
    raw = (
        fixture("weekly").split(b"DTSTART")[0]
        + f"""DTSTART;TZID=America/New_York:20261025T013000
DTEND;TZID=America/New_York:20261025T023000
RDATE:20261101T063000Z
END:VEVENT
BEGIN:VEVENT
UID:garden@example.invalid
SUMMARY:Second reading
RECURRENCE-ID;RANGE=THISANDFUTURE:20261025T053000Z
DTSTART:20261025T05{minute}00Z
DTEND:20261025T06{minute}00Z
END:VEVENT
END:VCALENDAR
""".encode()
    )
    (row,) = read(raw).between(date(2026, 11, 1), date(2026, 11, 2))
    assert row["end"] == f"2026-11-01T{end}:00"
    duration = raw.replace(f"DTEND:20261025T06{minute}00Z".encode(), b"DURATION:PT1H")
    assert read(duration).between(date(2026, 11, 1), date(2026, 11, 2)) == [row]
    instant = duration.replace(b"DURATION:PT1H\n", b"")
    (point,) = read(instant, "UTC").between(date(2026, 11, 1), date(2026, 11, 2))
    assert point["start"] == point["end"] == f"2026-11-01T06:{minute}:00"
