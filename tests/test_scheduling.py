"""Exercise the private calendar using disposable provider data."""

from datetime import datetime

from conftest import serve
from playwright.sync_api import expect
from test_sync import entry, household_calendar

from pilot.ical import new_event


def enter(page, url, code):
    page.clock.set_fixed_time("2026-03-30T12:00:00Z")
    page.goto(url)
    page.get_by_label("Household access code").fill(code)
    page.get_by_text("Sign in", exact=True).click()
    expect(page.locator("#days")).to_be_visible()


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.locator("dialog").evaluate("el => el.scrollWidth <= el.clientWidth")


def test_phone_to_keyboard(tmp_path, monkeypatch, page, browser):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    computer = page
    mobile = browser.new_context(
        viewport={"width": 360, "height": 740}, is_mobile=True, has_touch=True
    )
    try:
        with serve(app) as url:
            phone = mobile.new_page()
            phone.set_default_timeout(3000)
            enter(phone, url, guest)
            expect(phone.locator("#view")).to_have_value("Agenda")
            phone.locator("#create").tap()
            expect(phone.locator("#details")).to_have_text("Outdoors · River")
            expect(phone.locator("#scope")).to_contain_text("Visible to the household")
            title = phone.get_by_label("Event title")
            title.fill("Pottery workshop")
            start = phone.locator("dialog [name=start]")
            end = phone.locator("dialog [name=end]")
            start.fill("2026-04-21T16:00")
            # Simulate a keyboard that shrinks only the visual viewport.
            phone.evaluate("""() => {
                Object.defineProperty(visualViewport, 'height', {value:280,configurable:true});
                visualViewport.dispatchEvent(new Event('resize'));
            }""")
            assert start.evaluate("e => e.getBoundingClientRect().bottom <= 280")
            phone.evaluate("delete visualViewport.height")
            phone.set_viewport_size({"width": 740, "height": 300})
            phone.locator("dialog .primary").tap()
            error = phone.locator("dialog [role=alert]")
            expect(error).to_contain_text("End must follow start")
            expect(error).to_be_in_viewport()
            expect(title).to_have_value("Pottery workshop")
            expect(start).to_have_value("2026-04-21T16:00")
            fits(phone)
            phone.set_viewport_size({"width": 320, "height": 280})
            phone.locator("#cancel").scroll_into_view_if_needed()
            expect(phone.locator("#cancel")).to_be_in_viewport()
            end.fill("2026-04-21T17:00")
            fits(phone)
            phone.locator("dialog .primary").tap()
            selected = phone.locator("#days .date").first
            expect(selected).to_have_attribute("data-calendar-focus", "2026-04-21")
            expect(selected).to_be_focused()
            expect(selected).to_be_in_viewport()
            phone.set_viewport_size({"width": 360, "height": 740})
            phone.locator("#members").get_by_text("River").tap()
            expect(
                phone.locator(".event").filter(has_text="Pottery workshop")
            ).to_have_count(1)
            enter(computer, url, owner)
            expect(computer.locator("#view")).to_have_value("Month")
            computer.locator("#next").focus()
            computer.keyboard.press("Enter")
            target = computer.locator("#days .event").filter(
                has_text="Pottery workshop"
            )
            expect(target).to_be_visible()
            # Walk the dates with arrows, then Tab to the appointment.
            computer.locator("[data-calendar-focus='2026-04-14']").focus()
            computer.keyboard.press("ArrowDown")
            computer.keyboard.press("Tab")
            expect(target).to_be_focused()
            assert target.evaluate("e => getComputedStyle(e).outlineStyle == 'solid'")
            computer.keyboard.press("Enter")
            editor = computer.get_by_label("Event title")
            expect(editor).to_be_focused()
            editor.press("ControlOrMeta+a")
            computer.keyboard.type("Glazing class")
            for key in ["start", "end"]:
                field = computer.locator(f"dialog [name={key}]")
                for _ in range(12):
                    computer.keyboard.press("Tab")
                    if field.evaluate("e => document.activeElement === e"):
                        break
                expect(field).to_be_focused()
                computer.keyboard.press("Tab")  # day in the en-US date control
                computer.keyboard.press("ArrowUp")
                assert field.input_value().startswith("2026-04-22T")
            for _ in range(24):
                computer.keyboard.press("Tab")
                if computer.locator("dialog .primary").evaluate(
                    "b => document.activeElement === b"
                ):
                    break
            expect(computer.locator("dialog .primary")).to_be_focused()
            computer.keyboard.press("Enter")
            expect(
                computer.locator("#days .event").filter(has_text="Glazing class")
            ).to_have_count(1)
            expect(computer.locator("#days .date").first).to_be_focused()
            expect(computer.locator("#days .date").first).to_have_attribute(
                "data-calendar-focus", "2026-04-22"
            )
            phone.locator("#refresh").tap()
            expect(
                phone.locator(".event").filter(has_text="Glazing class")
            ).to_have_count(1)
    finally:
        mobile.close()


def test_crowded_day_and_themes(tmp_path, monkeypatch, page):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    title = "Workshop " + "W" * 150
    server.files["green"]["long.ics"] = entry("long", title)
    server.files["green"]["weekly.ics"] = (
        '"1"',
        new_event(
            "weekly",
            "Rehearsal",
            datetime(2026, 3, 30, 14),
            datetime(2026, 3, 30, 15),
            weekly=True,
        ),
    )
    with serve(app) as url:
        page.set_viewport_size({"width": 320, "height": 660})
        page.emulate_media(color_scheme="dark")
        enter(page, url, guest)
        expect(page.locator("#theme")).to_have_attribute("aria-pressed", "true")
        page.locator("#theme").click()
        expect(page.locator("html")).to_have_css(
            "background-color", "rgb(247, 247, 241)"
        )
        fits(page)
        page.locator("#view").select_option("Month")
        expect(page.locator("#days section")).to_have_count(42)
        fits(page)
        day = page.locator("[aria-current=date]")
        expect(day).to_have_accessible_name(
            "Today · Mon, Mar 30, 6 events. Open full schedule"
        )
        expect(day.locator(".count")).to_have_text("6")
        day.click()
        expect(page.locator("#days .date").first).to_be_focused()
        events = page.locator("#days .today .event")
        expect(events).to_have_count(6)
        expect(events.filter(has_text=title)).to_be_visible()
        expect(events.filter(has_text="Delete")).to_contain_text("Read-only")
        events.filter(has_text="Delete").click()
        expect(page.locator("#details")).to_contain_text(
            "School · Everyone · Read-only"
        )
        expect(page.locator("dialog .primary")).to_be_hidden()
        page.keyboard.press("Escape")
        page.locator("#view").select_option("Week")
        expect(page.locator("#days section")).to_have_count(7)
        fits(page)
        weekly = events.filter(has_text="Rehearsal")
        expect(weekly).to_contain_text("Repeats")
        weekly.click()
        expect(page.locator("#scope")).to_contain_text("entire series")
        page.set_viewport_size({"width": 1280, "height": 820})
        page.keyboard.press("Escape")
        expect(weekly).to_be_focused()
        page.locator("#view").select_option("Month")
        expect(page.locator("#days section")).to_have_count(42)
        page.locator("#today").click()
        expect(day).to_be_focused()
        expect(day).to_be_in_viewport()
        weekly.click()
        page.set_viewport_size({"width": 360, "height": 500})
        page.keyboard.press("Escape")
        expect(day).to_be_focused()
        expect(day).to_be_in_viewport()
        fits(page)
        expect(page.get_by_text("Reset demo")).to_have_count(0)
        expect(page.locator("body")).not_to_contain_text("Observatory visit")


def test_slow_today_and_long_calendar(tmp_path, monkeypatch, page):
    from fake_dav import ENDPOINT
    from test_access import login

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    manager = login(app, owner)
    state = manager.get(ENDPOINT).json
    key = next(c["id"] for c in state["shared"] if c["label"] == "Outdoors")
    assert (
        manager.put(
            ENDPOINT + "/" + key,
            json=dict(label="W" * 80, member=1, edits=True, revision=state["revision"]),
        ).status_code
        == 200
    )
    with serve(app) as url:
        enter(page, url, guest)
        river = page.locator("#members").get_by_text("River")
        river.click()
        expect(river).to_have_attribute("aria-pressed", "true")
        assert river.evaluate(
            "b => getComputedStyle(b,'::before').borderLeftStyle === 'solid'"
        )
        for area in ["#upcoming", "#days"]:
            details = (
                page.locator(area + " button small").filter(has_text="River").first
            )
            expect(details).to_be_visible()
            assert details.evaluate(
                "el => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight"
            )
        pending = []
        page.route("**/api/events?*", lambda r: pending.append(r), times=1)
        page.locator("#today").focus()
        with page.expect_request("**/api/events?*"):
            page.keyboard.press("Enter")
        page.keyboard.press("Tab")
        expect(page.locator("#next")).to_be_focused()
        pending.pop().continue_()
        expect(page.locator("#days")).to_have_attribute("aria-busy", "false")
        expect(page.locator("#next")).to_be_focused()


def test_all_day_inclusive_dates_across_clock_change(tmp_path, monkeypatch, browser):
    from icalendar import Calendar

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    page = browser.new_page(
        viewport={"width": 360, "height": 740}, timezone_id="America/New_York"
    )
    page.set_default_timeout(3500)
    try:
        with serve(app) as url:
            enter(page, url, guest)
            page.locator("#create").click()
            page.get_by_label("Event title").fill("Art festival")
            page.get_by_label("All day", exact=True).check()
            start = page.locator("dialog [name=start]")
            end = page.get_by_label("Last day (included)")
            expect(end).to_have_value(start.input_value())
            start.fill("2026-10-31")
            end.fill("2026-10-30")
            page.locator("dialog .primary").click()
            expect(page.locator("dialog [role=alert]")).to_contain_text("on or after")
            assert not server.mutations
            end.fill("2026-11-02")
            fits(page)
            page.locator("dialog .primary").click()
            days = page.locator("#days .event").filter(has_text="Art festival")
            expect(days).to_have_count(3)
            days.first.click()
            expect(start).to_have_value("2026-10-31")
            expect(end).to_have_value("2026-11-02")
            page.get_by_label("Event title").fill("Craft festival")
            page.locator("dialog .primary").click()
            expect(
                page.locator("#days .event").filter(has_text="Craft festival")
            ).to_have_count(3)
            _, key, filename, *_ = server.mutations[-1]
            event = Calendar.from_ical(server.files[key][filename][1]).walk("VEVENT")[0]
            assert event.start.isoformat() == "2026-10-31"
            assert event.end.isoformat() == "2026-11-03"
    finally:
        page.close()
