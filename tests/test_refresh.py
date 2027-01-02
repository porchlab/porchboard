"""Exercise two independent browser cookies and the simulated calendar clock."""

from contextlib import contextmanager
from threading import Thread

from conftest import serve
from playwright.sync_api import expect
from test_sync import entry, household_calendar
from werkzeug.serving import make_server

from pilot import create_app


def signin(page, url, code):
    page.clock.install(time="2026-03-30T12:00:00Z")
    page.clock.pause_at("2026-03-30T12:01:00Z")
    page.goto(url)
    page.get_by_label("Household access code").fill(code)
    page.get_by_text("Sign in", exact=True).click()
    expect(page.locator(".event")).to_have_count(4)


def tick(page, seconds):
    with page.expect_response("**/api/events?*"):
        page.clock.fast_forward(seconds * 1000 + 10)
    # Wait for the browser to consume the response and schedule its next read.
    expect(page.locator("#days")).to_have_attribute("aria-busy", "false")


def test_two_sessions(tmp_path, monkeypatch, page, browser):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    other = browser.new_context()
    try:
        peer = other.new_page()
        peer.set_default_timeout(3000)
        with serve(app) as url:
            signin(page, url, owner)
            signin(peer, url, guest)
            assert (
                peer.context.cookies()[0]["value"] != page.context.cookies()[0]["value"]
            )
            peer.locator("#members").get_by_text("River").click()
            page.locator("#create").click()
            page.get_by_label("Event title").fill("Park")
            page.locator("dialog input[name=start]").fill("2026-03-30T15:00")
            page.locator("dialog input[name=end]").fill("2026-03-30T16:00")
            page.locator("dialog .primary").click()
            own = page.locator(".event").filter(has_text="Park")
            expect(own).to_have_count(1)
            for title in ("Park", "Library"):
                if title == "Library":
                    own.click()
                    page.get_by_label("Event title").fill(title)
                    page.locator("dialog .primary").click()
                    expect(page.locator(".event").filter(has_text=title)).to_have_count(
                        1
                    )
                tick(peer, 20)
                expect(peer.locator(".event").filter(has_text=title)).to_have_count(1)
                expect(
                    peer.locator("#upcoming button").filter(has_text=title)
                ).to_have_count(1)
                expect(peer.locator(".event")).to_have_count(3)
            page.locator(".event").filter(has_text="Library").click()
            page.once("dialog", lambda dialog: dialog.accept())
            page.locator("#remove").click()
            expect(page.locator(".event")).to_have_count(4)
            tick(peer, 20)
            expect(peer.locator(".event")).to_have_count(2)
            expect(peer.locator("#upcoming")).not_to_contain_text("Library")
            server.files["green"]["new.ics"] = entry("external", "Apple change")
            tick(peer, 20)
            expect(
                peer.locator(".event").filter(has_text="Apple change")
            ).to_have_count(1)
            peer.locator("#signout").click()
            expect(peer.locator("#signin")).to_be_visible()
            sent = []
            peer.on("request", lambda req: sent.append(req.url))
            peer.clock.fast_forward(150000)
            peer.evaluate(
                "window.dispatchEvent(new Event('online'));window.dispatchEvent(new Event('focus'))"
            )
            peer.wait_for_timeout(100)
            assert not sent
    finally:
        other.close()


def test_suspended_draft_and_offline_return(tmp_path, monkeypatch, page):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        signin(page, url, guest)
        page.locator("#members").get_by_text("River").click()
        page.locator("#view").select_option("Week")
        expect(page.locator("#days section")).to_have_count(7)
        page.locator(".event").filter(has_text="Move").click()
        title = page.get_by_label("Event title")
        title.fill("My open draft")
        page.context.set_offline(True)
        expect(page.locator("#editorState")).to_contain_text("Offline")
        page.locator("dialog .primary").click()
        expect(page.locator("dialog [role=alert]")).to_contain_text("No change sent")
        assert not server.mutations
        page.evaluate("""Object.defineProperty(document,'hidden',{value:true,configurable:true});
            document.dispatchEvent(new Event('visibilitychange'))""")
        requests = len(server.calls)
        page.clock.fast_forward(135000)
        expect(page.locator("main")).to_be_hidden()
        assert len(server.calls) == requests
        server.files["green"]["two.ics"] = entry("two", "After sleep", v=2)
        del server.files["green"]["one.ics"]
        page.context.set_offline(False)
        page.evaluate("""delete document.hidden;
            document.dispatchEvent(new Event('visibilitychange'))""")
        expect(title).to_be_visible()
        expect(title).to_have_value("My open draft")
        expect(page.locator("#view")).to_have_value("Week")
        expect(page.locator(".event")).to_have_count(1)
        expect(page.locator("#upcoming")).to_contain_text("After sleep")
        expect(page.locator("#members [aria-pressed=true]")).to_have_text("River")
        page.locator("dialog .primary").click()
        expect(page.locator("#comparison")).to_contain_text("After sleep")
        assert not server.mutations
        page.locator("#cancel").click()
        expect(page.locator(".event")).to_have_count(1)
        tick(page, 20)
        expect(page.locator(".event")).to_have_count(1)


def test_transient_provider_backoff_and_foreground(tmp_path, monkeypatch, page):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        signin(page, url, guest)
        page.locator(".event").filter(has_text="Move").click()
        title = page.get_by_label("Event title")
        title.fill("Unsubmitted")
        server.failures["green"] = 503
        tick(page, 20)
        expect(page.locator("#sync")).to_contain_text("Stale")
        expect(page.locator("#editorState")).to_contain_text("5 seconds")
        tick(page, 5)
        expect(page.locator("#connectionState")).to_contain_text("10 seconds")
        count = len(server.queries)
        page.clock.fast_forward(8000)
        assert len(server.queries) == count
        server.failures.clear()
        server.files["green"]["two.ics"] = entry("two", "Renewed", v=2)
        tick(page, 2)
        expect(page.locator("#connectionState")).to_be_empty()
        expect(page.locator("#days")).to_contain_text("Renewed")
        expect(title).to_have_value("Unsubmitted")
        page.locator("#cancel").click()
        del server.files["green"]["one.ics"]
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(page.locator(".event")).to_have_count(3)
        server.password = "revoked"
        tick(page, 20)
        expect(page.locator("#setup")).to_contain_text("Reconnect iCloud")
        expect(page.locator(".event")).to_have_count(0)


@contextmanager
def running_server(app, port=0):
    server = make_server("127.0.0.1", port, app, threaded=True)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_service_restart_reconciles_missed_delete(tmp_path, monkeypatch, page):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with running_server(app) as port:
        signin(page, f"http://127.0.0.1:{port}", owner)
        page.locator("#create").click()
        page.get_by_label("Event title").fill("Recover me")
    page.clock.fast_forward(20001)
    expect(page.locator("#status")).to_contain_text("unavailable")
    expect(page.locator("dialog")).to_be_hidden()
    del server.files["green"]["two.ics"]
    with running_server(create_app(directory=tmp_path), port):
        tick(page, 5)
        expect(page.get_by_label("Event title")).to_have_value("Recover me")
        expect(page.locator(".event")).to_have_count(3)
        page.locator("#cancel").click()
        expect(page.locator(".event")).to_have_count(3)
        tick(page, 20)
        expect(page.locator("#upcoming")).not_to_contain_text("Move")


def test_superseded_foreground_refresh(tmp_path, monkeypatch, page):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        signin(page, url, guest)
        page.evaluate("""Object.defineProperty(document,'hidden',{value:true,configurable:true});
            document.dispatchEvent(new Event('visibilitychange'))""")
        page.clock.fast_forward(29000)
        server.files["green"]["one.ics"] = entry("one", "Back in view", v=2)
        pending = []
        page.route("**/api/members", lambda r: pending.append(r), times=1)
        with page.expect_response("**/api/settings"):
            page.evaluate(
                "delete document.hidden;document.dispatchEvent(new Event('visibilitychange'))"
            )
        with page.expect_response("**/api/settings"):
            page.clock.fast_forward(1100)
        pending.pop().continue_()
        expect(page.locator("#days")).to_contain_text("Back in view")
        tick(page, 20)


def test_outage_on_initial_load(tmp_path, monkeypatch, page):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        assert page.request.post(
            url + "/api/session", data={"code": guest}, headers={"X-PorchBoard": "1"}
        ).ok
        page.clock.install(time="2026-03-30T12:00:00Z")
        page.clock.pause_at("2026-03-30T12:01:00Z")
        page.route("**/api/settings", lambda r: r.abort(), times=1)
        page.goto(url)
        expect(page.locator("#status")).to_contain_text("unavailable")
        tick(page, 5)
        expect(page.locator(".event")).to_have_count(4)


def test_back_forward_cache_while_locked(tmp_path, monkeypatch, page):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        signin(page, url, guest)
        page.locator("#next").click()
        expect(page.locator("h1")).to_contain_text("April")
        page.locator("#create").click()
        page.get_by_label("Event title").fill("Keep this")
        page.route("**/api/settings", lambda r: r.abort(), times=1)
        page.clock.fast_forward(20001)
        expect(page.locator("#status")).to_contain_text("unavailable")
        page.evaluate(
            "window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}))"
        )
        expect(page.locator("dialog")).to_be_hidden()
        page.evaluate(
            "window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))"
        )
        expect(page.get_by_label("Event title")).to_have_value("Keep this")
        expect(page.locator("h1")).to_contain_text("April")


def test_refresh_keeps_keyboard_position(tmp_path, monkeypatch, page):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        signin(page, url, guest)
        for selector in (
            "#members button:last-child",
            "#days .date",
            "#days .event",
            "#upcoming button",
        ):
            control = page.locator(selector).first
            control.focus()
            key = control.get_attribute("data-calendar-focus")
            server.files["green"]["two.ics"] = entry("two", "Moved name", v=2)
            tick(page, 20)
            expect(page.locator(":focus")).to_have_attribute("data-calendar-focus", key)


def test_signout_while_retrying(tmp_path, monkeypatch, page):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        signin(page, url, guest)
        page.route("**/api/settings", lambda r: r.abort(), times=1)
        page.clock.fast_forward(20001)
        expect(page.locator("#status")).to_contain_text("unavailable")
        pending = []
        page.route("**/api/settings", lambda route: pending.append(route), times=1)
        with page.expect_request("**/api/settings"):
            page.clock.fast_forward(5001)
        page.get_by_role("button", name="Sign out", exact=True).click()
        expect(page.locator("#signin")).to_be_visible()
        pending.pop().continue_()
        page.clock.fast_forward(90000)
        expect(page.locator("main")).not_to_be_visible()


def test_keep_navigation_target_on_outage(tmp_path, monkeypatch, page):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        signin(page, url, guest)
        page.route("**/api/settings", lambda r: r.abort(), times=1)
        page.locator("#next").click()
        expect(page.locator("#status")).to_contain_text("unavailable")
        tick(page, 5)
        expect(page.locator("h1")).to_contain_text("April")


def test_refresh_read_only_details(tmp_path, monkeypatch, page):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        signin(page, url, guest)
        page.locator(".event").filter(has_text="Delete").click()
        server.files["blue"]["drop.ics"] = entry(
            "drop", "New title", "2026-03-31T09:00", v=2
        )
        tick(page, 20)
        expect(page.get_by_label("Event title")).to_have_value("New title")
        expect(page.locator("dialog input[name=start]")).to_have_value(
            "2026-03-31T09:00"
        )
        del server.files["blue"]["drop.ics"]
        tick(page, 20)
        expect(page.locator("dialog")).to_be_hidden()
        expect(page.get_by_label("Event title")).to_have_value("")


def test_escape_returns_to_refreshed_opener(tmp_path, monkeypatch, page):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        signin(page, url, guest)
        for area, title in [("#upcoming", "Move"), ("#days", "Delete")]:
            opener = page.locator(area + " button").filter(has_text=title).first
            opener.focus()
            page.keyboard.press("Enter")
            expect(page.locator("dialog")).to_be_visible()
            tick(page, 20)
            page.keyboard.press("Escape")
            expect(opener).to_be_focused()


def test_reconnect_keeps_focus_and_opens_manager(tmp_path, monkeypatch, page):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        signin(page, url, owner)
        server.password = "revoked"
        tick(page, 20)
        control = page.get_by_role("button", name="Open connection settings")
        control.focus()
        tick(page, 20)
        expect(control).to_be_focused()
        with page.expect_response("**/api/events?*"):
            page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(control).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.locator("#appleId")).to_be_focused()


def test_conflict_cancel_preserves_focus_after_reload(tmp_path, monkeypatch, page):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        signin(page, url, guest)
        page.locator(".event").filter(has_text="Move").focus()
        page.keyboard.press("Enter")
        server.files["green"]["two.ics"] = entry("two", "Changed", v=2)
        page.locator("dialog .primary").click()
        expect(page.locator("#comparison")).to_contain_text("Changed")
        page.keyboard.press("Escape")
        expect(page.locator(".event").filter(has_text="Changed")).to_be_focused()


def test_locked_signout_keeps_focus_through_failed_retries(tmp_path, monkeypatch, page):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        signin(page, url, owner)
        page.route("**/api/settings", lambda route: route.abort(), times=2)
        page.clock.fast_forward(20001)
        expect(page.locator("#recovery")).to_be_visible()
        signout = page.get_by_role("button", name="Sign out", exact=True)
        signout.focus()
        with page.expect_event(
            "requestfailed", predicate=lambda req: req.url.endswith("/api/settings")
        ):
            page.clock.fast_forward(5001)
        expect(page.locator("#status")).to_contain_text("unavailable")
        expect(signout).to_be_focused()
        tick(page, 10)
        expect(page.locator("#signout")).to_be_focused()


def test_schedule_retry_and_offline_recovery(tmp_path, monkeypatch, page):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        signin(page, url, guest)
        page.route("**/api/events?*", lambda r: r.fulfill(status=503, json={}), times=2)
        event = page.locator(".event").filter(has_text="Move")
        event.focus()
        tick(page, 20)
        expect(event).to_be_focused()
        retry = page.get_by_role("button", name="Retry")
        retry.focus()
        tick(page, 5)
        expect(retry).to_be_focused()
        tick(page, 10)
        expect(page.locator("#refresh")).to_be_focused()
        page.route("**/api/settings", lambda r: r.abort(), times=1)
        page.clock.fast_forward(20001)
        expect(page.locator("#status")).to_contain_text("unavailable")
        page.context.set_offline(True)
        expect(
            page.locator("#recovery").get_by_text("Offline.", exact=False)
        ).to_be_visible()
        page.context.set_offline(False)
        expect(page.locator("#recovery")).to_be_hidden()
        expect(page.locator("#days")).to_be_visible()


def test_cached_data_stays_hidden_during_verification(tmp_path, monkeypatch, page):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        signin(page, url, guest)
        page.locator("#create").focus()
        pending = []

        def fail(route):
            page.route("**/api/settings", lambda r: pending.append(r), times=1)
            route.fulfill(status=503, json={})

        page.route("**/api/events?*", fail, times=1)
        page.clock.fast_forward(20001)
        expect(page.locator("#days")).to_be_hidden()
        page.locator("#members").get_by_text("River").click()
        expect(page.locator("#days")).to_be_hidden()
        expect(page.locator("#dashboard")).to_be_hidden()
        page.locator("#create").click()
        expect(page.locator("dialog")).to_be_hidden()
        page.locator("#create").focus()
        pending.pop().continue_()
        expect(page.locator("#view")).to_be_focused()
        expect(page.locator("#create")).to_be_hidden()
        tick(page, 5)
        page.locator("#create").click()
        server.failures["green"] = 503
        tick(page, 20)
        expect(page.locator("#create")).to_be_hidden()
        page.keyboard.press("Escape")
        expect(page.locator("#view")).to_be_focused()


def test_remote_reconnect_and_all_day_recovery(tmp_path, monkeypatch, page):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        signin(page, url, owner)
        password = server.password
        server.password = "revoked"
        tick(page, 20)
        page.locator("#reconnectSettings").focus()
        server.password = password
        tick(page, 20)
        expect(page.locator("#refresh")).to_be_focused()
        page.locator("#create").click()
        all_day = page.locator("dialog [name=all_day]")
        all_day.check()
        page.route("**/api/events?*", lambda r: r.fulfill(status=503, json={}), times=1)
        tick(page, 20)
        expect(page.locator("dialog")).to_be_hidden()
        tick(page, 5)
        expect(all_day).to_be_checked()
        all_day.uncheck()
        expect(page.locator("dialog [name=end]")).to_have_value("2026-03-30T10:00")


def test_focus_after_remote_sharing_and_member_changes(tmp_path, monkeypatch, page):
    from fake_dav import ENDPOINT, share
    from test_access import login

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    manager = login(app, owner)
    with serve(app) as url:
        signin(page, url, guest)
        event = page.locator(".event").filter(has_text="Move")
        event.focus()
        state = manager.get(ENDPOINT + "?discover").json
        assert share(manager, state, "Blue", "Classes").status_code == 200
        tick(page, 20)
        expect(page.locator("#sync")).to_contain_text("Classes")
        expect(event).to_be_focused()
        manager.post("/api/members", json={"name": "Oak", "color": "#aa2211"})
        tick(page, 10)
        expect(page.locator("#members")).to_contain_text("Oak")
        expect(event).to_be_focused()
        entry = page.locator(".event").filter(has_text="Delete")
        entry.focus()
        page.keyboard.press("Enter")
        expect(page.locator("dialog")).to_be_visible()
        state = manager.get(ENDPOINT + "?discover").json
        assert share(manager, state, "Blue", "Workshop").status_code == 200
        tick(page, 20)
        expect(page.locator("dialog")).to_be_hidden()
        expect(entry).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.locator("dialog")).to_be_visible()
        state = manager.get(ENDPOINT).json
        key = next(c["id"] for c in state["shared"] if c["label"] == "Workshop")
        manager.delete(ENDPOINT + "/" + key, json={"revision": state["revision"]})
        tick(page, 20)
        expect(entry).to_have_count(0)
        expect(page.locator("#view")).to_be_focused()


def test_all_day_last_day_on_refresh_and_conflict(tmp_path, monkeypatch, page):
    from datetime import date

    from pilot.ical import new_event

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        signin(page, url, guest)

        def dates(uid, title, last, version):
            return f'"{version}"', new_event(
                uid, title, date(2026, 3, 30), date(2026, 4, last)
            )

        server.files["green"]["two.ics"] = dates("two", "Workshop", 2, 2)
        server.files["blue"]["drop.ics"] = dates("drop", "Read only", 2, 2)
        tick(page, 20)
        end = page.get_by_label("Last day (included)")
        page.locator("#days .event").filter(has_text="Read only").first.click()
        expect(end).to_be_disabled()
        expect(end).to_have_value("2026-04-01")
        server.files["blue"]["drop.ics"] = dates("drop", "Read only", 3, 3)
        tick(page, 20)
        expect(end).to_have_value("2026-04-02")
        page.locator("#cancel").click()
        page.locator("#days .event").filter(has_text="Workshop").first.click()
        expect(end).to_have_value("2026-04-01")
        end.fill("2026-04-03")
        page.route("**/api/events?*", lambda r: r.fulfill(status=503, json={}), times=1)
        tick(page, 20)
        expect(page.locator("dialog")).to_be_hidden()
        tick(page, 5)
        expect(end).to_have_value("2026-04-03")
        server.files["green"]["two.ics"] = dates("two", "Rescheduled", 3, 3)
        page.locator("dialog .primary").click()
        expect(page.locator("#comparison")).to_contain_text("2026-03-30 – 2026-04-02")
        expect(end).to_have_value("2026-04-03")
        assert not server.mutations
