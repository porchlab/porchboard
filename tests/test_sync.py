from datetime import datetime, timedelta

import pytest
from fake_dav import ENDPOINT, LOGIN, SCHEDULE, setup, share
from test_access import login

from pilot import create_app, household
from pilot.ical import new_event


def entry(uid, title="Walk", when="2026-03-30T14:00", v=1):
    start = datetime.fromisoformat(when)
    return f'"{v}"', new_event(uid, title, start, start + timedelta(hours=1))


def household_calendar(tmp_path, monkeypatch):
    server, app, owner, guest = setup(tmp_path, monkeypatch)
    client = login(app, owner)
    client.post("/api/members", json={"name": "River", "color": "#116644"})
    state = client.post(ENDPOINT, json=LOGIN).json
    key = next(c["id"] for c in state["calendars"] if c["title"] == "Green")
    first = client.put(
        ENDPOINT + "/" + key,
        json=dict(label="Outdoors", edits=True, member=1, revision=state["revision"]),
    ).json
    share(client, first, "Blue", "School")
    server.files["green"] = {"one.ics": entry("one"), "two.ics": entry("two", "Move")}
    server.files["blue"] = {
        "one.ics": entry("one"),
        "drop.ics": entry("drop", "Delete"),
    }
    server.files["private"] = {"secret.ics": entry("secret", "Hidden")}
    return server, app, owner, guest


def test_reconcile(tmp_path, monkeypatch):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    first = client.get(SCHEDULE)
    assert first.status_code == 200 and "Hidden" not in first.text
    events = first.json["events"]
    assert len(events) == 4
    assert sum(item["title"] == "Walk" for item in events) == 2
    for event in events:
        if event["calendar"] == "Outdoors":
            assert event["member_ids"] == [1] and event["editor"]
        else:
            assert event["reason"] and not event["editor"]
    assert {q[0] for q in server.queries} == {"blue", "green"}
    server.files["green"]["one.ics"] = entry("one", "Changed", v=2)
    server.files["green"]["two.ics"] = entry("two", "Moved", "2026-04-04T09:00", 2)
    del server.files["blue"]["drop.ics"]
    for _ in range(2):
        assert sorted(e["title"] for e in client.get(SCHEDULE).json["events"]) == [
            "Changed",
            "Walk",
        ]
        spill = client.get(SCHEDULE.replace("04-01", "04-12")).json
        assert sorted(e["title"] for e in spill["events"]) == [
            "Changed",
            "Moved",
            "Walk",
        ]
    server.files["green"].clear()
    server.failures["green"] = "partial"
    server.files["blue"]["one.ics"] = entry("one", "Fresh", v=2)
    result = client.get(SCHEDULE).json
    assert sorted(e["title"] for e in result["events"]) == ["Changed", "Fresh"]
    stale = next(c for c in result["calendars"] if c["stale"])
    assert (
        stale["label"] == "Outdoors" and stale["last_success"] and not stale["editable"]
    )
    server.failures["green"] = 503
    restart = login(create_app(directory=tmp_path), guest)
    assert [e["title"] for e in restart.get(SCHEDULE).json["events"]] == [
        "Changed",
        "Fresh",
    ]
    server.failures.clear()
    assert [e["title"] for e in client.get(SCHEDULE).json["events"]] == ["Fresh"]
    server.failures["green"] = 503
    assert [e["title"] for e in client.get(SCHEDULE).json["events"]] == ["Fresh"]
    manager = login(app, owner)
    rev = manager.get(ENDPOINT).json["revision"]
    manager.delete(ENDPOINT, json=dict(revision=rev))
    assert client.get(SCHEDULE).json == dict(events=[], calendars=[])
    db = household.connect(app.config["DATABASE"])
    for table in ("resources", "coverage", "occurrences"):
        assert not db.execute(f"SELECT 1 FROM {table}").fetchone()
    db.close()


def test_upcoming_and_invalid_responses(tmp_path, monkeypatch):
    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    server.files["green"]["later.ics"] = entry("later", "Later", "2026-06-07T14:00")
    both = SCHEDULE + "&today=2026-06-03"
    assert len(client.get(both).json["events"]) == 5
    assert len(server.queries) == 4
    assert any("20260602T000000Z" in q for _, q in server.queries)
    server.files["blue"]["broken.ics"] = ('"1"', b"bad event")
    stale = client.get(both).json
    assert len(stale["events"]) == 5 and any(c["stale"] for c in stale["calendars"])
    server.failures["blue"] = 403
    hidden = client.get(both).json
    assert hidden["attention"] and len(hidden["events"]) == 3
    server.failures["blue"] = 503
    assert len(client.get(both).json["events"]) == 3
    server.password = "revoked"
    revoked = client.get(both).json
    assert revoked["reconnect"] and not revoked["events"]


def test_refresh_views(tmp_path, monkeypatch, page):
    from conftest import serve
    from playwright.sync_api import expect

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        page.clock.set_fixed_time("2026-03-30T12:00:00Z")
        page.goto(url)
        page.get_by_label("Household access code").fill(guest)
        page.get_by_text("Sign in", exact=True).click()
        entries = page.locator("#days .event")
        expect(entries).to_have_count(4)
        expect(page.locator("#upcoming button")).to_have_count(4)
        expect(page.locator("#sync")).to_contain_text("Last synced")
        entries.filter(has_text="Delete").click()
        expect(page.locator("#details")).to_contain_text(
            "School · Everyone · Read-only"
        )
        page.locator("#cancel").click()
        page.locator("#members").get_by_text("River").click()
        expect(entries).to_have_count(2)
        entries.filter(has_text="Move").click()
        expect(page.locator("#details")).to_contain_text("Outdoors · River")
        page.locator("#cancel").click()
        server.files["green"]["one.ics"] = entry("one", "Changed", v=2)
        server.files["green"]["two.ics"] = entry("two", "Moved", "2026-04-04T09:00", 2)
        del server.files["blue"]["drop.ics"]
        for view in ["Month", "Week", "Agenda"]:
            page.locator("#view").select_option(view)
            for _ in range(2):
                with page.expect_response("**/api/events?*"):
                    page.locator("#refresh").click()
                expect(page.locator("#status")).to_be_empty()
                expect(entries).to_have_count(2)
                expect(entries.filter(has_text="Moved")).to_have_count(1)
                expect(entries.filter(has_text="Changed")).to_have_count(1)
                expect(page.locator("#upcoming button")).to_have_count(2)
        server.failures["green"] = "partial"
        server.files["green"].clear()
        page.locator("#refresh").click()
        expect(page.locator("#sync")).to_contain_text("Stale")
        expect(entries).to_have_count(2)
        server.failures.clear()
        page.locator("#refresh").click()
        expect(page.locator("#empty")).to_contain_text("No events")
        page.locator("#members").get_by_text("Everyone").click()
        expect(entries).to_have_count(1)
        expect(entries.first).to_contain_text("Walk")


def test_partial_discovery_latest_success_and_single_denial(tmp_path, monkeypatch):
    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    month = client.get(SCHEDULE).json
    week = client.get(SCHEDULE.replace("03-01", "03-25")).json
    server.incomplete.add("green")
    server.files["blue"]["one.ics"] = entry("one", "Updated", v=2)
    stale = client.get(SCHEDULE).json
    assert len(stale["events"]) == 4 and "Updated" in str(stale["events"])
    unseen = client.get(SCHEDULE.replace("2026", "2027")).json

    def outdoor(data):
        return next(c for c in data["calendars"] if c["label"] == "Outdoors")

    assert outdoor(stale)["stale"] and not outdoor(unseen)["complete"]
    assert (
        outdoor(unseen)["last_success"]
        == outdoor(stale)["last_success"]
        == outdoor(week)["last_success"]
        > outdoor(month)["last_success"]
    )
    server.incomplete.clear()
    server.failures["green"] = 401
    result = client.get(SCHEDULE).json
    assert result["reconnect"] and len(result["events"]) == 2
    assert all(e["calendar"] == "School" for e in result["events"])


def test_live_deselect_includes_open_details(tmp_path, monkeypatch, page):
    from conftest import serve
    from playwright.sync_api import expect

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    manager = login(app, owner)
    with serve(app) as url:
        page.clock.set_fixed_time("2026-03-30T12:00:00Z")
        page.goto(url)
        page.get_by_label("Household access code").fill(guest)
        page.get_by_text("Sign in", exact=True).click()
        page.locator(".event").filter(has_text="Move").click()
        state = manager.get(ENDPOINT).json
        key = next(s["id"] for s in state["shared"] if s["label"] == "Outdoors")
        manager.delete(ENDPOINT + "/" + key, json={"revision": state["revision"]})
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(page.locator("dialog")).not_to_be_visible()
        expect(page.locator("#details")).to_be_empty()
        expect(page.locator(".event")).to_have_count(2)
        expect(page.locator("#upcoming")).not_to_contain_text("Move")

        def conflict(route):
            manager.delete(
                ENDPOINT, json={"revision": manager.get(ENDPOINT).json["revision"]}
            )
            route.fulfill(status=409, json={"error": "Conflict"})

        page.route("**/api/events?*", conflict, times=1)
        page.locator("#refresh").click()
        expect(page.locator("#setup")).to_contain_text("No calendars shared")
        expect(page.locator(".event")).to_have_count(0)


def test_mixed_discovery_and_limits(tmp_path, monkeypatch):
    from fake_dav import multi, response

    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    assert len(client.get(SCHEDULE).json["events"]) == 4
    phase = "limit"

    def wrapped(url, method, *args):
        if method == "REPORT" and phase == "limit":
            return (
                403,
                {},
                b'<error xmlns="DAV:"><number-of-matches-within-limits/></error>',
            )
        if url.endswith("/home/") and phase != "limit":
            if phase == "range":
                return (
                    207,
                    {"content-range": "bytes 0-50/200"},
                    multi(response("/home/", "<d:resourcetype/>"))[2],
                )
            rows = response("/home/", "<d:resourcetype/>").replace(
                "200 OK", "503 Error"
            )
            rows += (
                response("/home/green/", "<d:resourcetype/>")
                .replace("200 OK", "503 Error")
                .replace(
                    "</d:response>",
                    "<d:propstat><d:prop><d:displayname/></d:prop><d:status>HTTP/1.1 404 Missing</d:status></d:propstat></d:response>",
                )
            )
            rows += "<d:response><d:href>/home/blue/</d:href><d:status>HTTP/1.1 403 Forbidden</d:status></d:response>"
            return multi(rows)
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    for phase in ("limit", "range", "mixed"):
        result = client.get(SCHEDULE).json
        assert len(result["events"]) == (2 if phase == "mixed" else 4)
        assert all(c["stale"] for c in result["calendars"])
        if phase == "mixed":
            assert {e["calendar"] for e in result["events"]} == {"Outdoors"}


def test_missing_home_and_failed_resource_type_with_denied_grant(tmp_path, monkeypatch):
    from fake_dav import multi, response

    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    assert len(client.get(SCHEDULE).json["events"]) == 4

    def wrapped(url, method, *args):
        if method == "REPORT" and phase == "bad":
            return multi("<response xmlns='urn:other'/>")
        if url.endswith("/home/") and phase != "bad":
            rows = response(
                "/home/blue/", "<d:resourcetype><c:calendar/></d:resourcetype>"
            )
            if phase == "denied":
                rows += response(
                    "/home/green/", "<d:current-user-privilege-set/>"
                ).replace(
                    "</d:response>",
                    "<d:propstat><d:prop><d:resourcetype/></d:prop><d:status>HTTP/1.1 503 Unavailable</d:status></d:propstat></d:response>",
                )
            return multi(rows)
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    for phase in ("bad", "missing", "denied"):
        result = client.get(SCHEDULE).json
        assert len(result["events"]) == (2 if phase == "denied" else 4)
        assert (
            sum(c["stale"] for c in result["calendars"])
            == {"bad": 2, "missing": 1, "denied": 0}[phase]
        )


def test_filter_error_and_broken_sibling(tmp_path, monkeypatch):
    from fake_dav import multi

    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    assert len(client.get(SCHEDULE).json["events"]) == 4

    def wrapped(url, method, *args):
        if method == "REPORT":
            return (
                403,
                {},
                f'<error xmlns="DAV:"><{phase} xmlns="urn:ietf:params:xml:ns:caldav"/></error>'.encode(),
            )
        if url.endswith("/home/") and phase == "mixed":
            return multi(
                "<d:response><d:href>/home/green/</d:href><d:status>HTTP/1.1 403 Forbidden</d:status></d:response><d:response/>"
            )
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    for phase in ("supported-filter", "valid-filter", "mixed"):
        result = client.get(SCHEDULE).json
        assert len(result["events"]) == (2 if phase == "mixed" else 4)
        assert all(c["stale"] for c in result["calendars"])
        if phase == "mixed":
            assert all(e["calendar"] == "School" for e in result["events"])


def test_multi_href_duplicates_and_home_limit(tmp_path, monkeypatch):
    from fake_dav import multi, response

    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    assert len(client.get(SCHEDULE).json["events"]) == 4
    home = response("/home/", "<d:resourcetype><d:collection/></d:resourcetype>")
    one = response("/home/blue/", "<d:resourcetype><c:calendar/></d:resourcetype>")
    limit = "<d:response><d:href>/home/</d:href><d:status>HTTP/1.1 507 Insufficient Storage</d:status><d:error><d:number-of-matches-within-limits/></d:error></d:response>"
    duplicate = response(
        "/home/green/",
        "<d:resourcetype><c:calendar/></d:resourcetype><d:current-user-privilege-set/><d:displayname/><d:displayname/>",
    )
    denied = "<d:response><d:href>/home/green/</d:href><d:href>/home/blue/</d:href><d:status>HTTP/1.1 403 Forbidden</d:status></d:response>"

    def wrapped(url, method, *args):
        if url.endswith("/home/"):
            return multi(body)
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    for body, count in [(home + one + limit, 4), (duplicate + one, 2), (denied, 0)]:
        assert len(client.get(SCHEDULE).json["events"]) == count


def test_query_diagnostics_and_listing_limit_status(tmp_path, monkeypatch):
    from fake_dav import multi

    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    assert len(client.get(SCHEDULE).json["events"]) == 4

    def wrapped(url, method, *args):
        if phase == "report" and method == "REPORT":
            return (
                403,
                {},
                b'<error xmlns="DAV:"><supported-filter xmlns="urn:ietf:params:xml:ns:caldav"/><hint xmlns="urn:vendor"/></error>',
            )
        if phase != "report" and url.endswith("/home/"):
            denied = "<d:need-privileges/>" if phase == "denied" else ""
            return multi(
                f"<d:response><d:href>/home/</d:href><d:status>HTTP/1.1 403 Forbidden</d:status><d:error><d:number-of-matches-within-limits/><d:responsedescription/>{denied}</d:error></d:response>"
            )
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    for phase in ("report", "listing", "denied"):
        result = client.get(SCHEDULE).json
        assert len(result["events"]) == (0 if phase == "denied" else 4)
        assert all(c["stale"] for c in result["calendars"])


def test_scoped_discovery_diagnostics(tmp_path, monkeypatch):
    from fake_dav import multi

    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    error = "<d:error><d:number-of-matches-within-limits/></d:error>"
    prop = "<d:propstat><d:prop><d:resourcetype/></d:prop><d:status>HTTP/1.1 403 Forbidden</d:status></d:propstat>"

    def wrapped(url, method, *args):
        if body and url.endswith("/home/"):
            return multi(f"<d:response><d:href>/home/</d:href>{body}</d:response>")
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    for reason in [
        "permission-denied",
        "not-authenticated",
        "no-privilege",
        "need-privileges",
    ]:
        body = ""
        assert len(client.get(SCHEDULE).json["events"]) == 4
        body = prop + error
        result = client.get(SCHEDULE).json
        assert len(result["events"]) == 4 and all(
            c["stale"] for c in result["calendars"]
        )
        body += f"<d:error><d:{reason}/></d:error>"
        assert not client.get(SCHEDULE).json["events"]


def test_explicit_read_denial_in_optional_property(tmp_path, monkeypatch):
    from fake_dav import multi, response

    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    assert len(client.get(SCHEDULE).json["events"]) == 4

    def wrapped(url, method, *args):
        if url.endswith("/home/"):
            row = response(
                "/home/green/", "<d:resourcetype><c:calendar/></d:resourcetype>"
            )
            return multi(
                row.replace(
                    "</d:response>",
                    "<d:propstat><d:prop><d:current-user-privilege-set/></d:prop><d:status>HTTP/1.1 403 Forbidden</d:status><d:error><d:need-privileges><d:resource><d:href>/home/green/</d:href><d:privilege><d:read/></d:privilege></d:resource></d:need-privileges></d:error></d:propstat></d:response>",
                )
            )
        return server.exchange(url, method, *args)

    server.failures["green"] = 503
    monkeypatch.setattr(caldav, "exchange", wrapped)
    result = client.get(SCHEDULE).json
    assert len(result["events"]) == 2 and all(
        e["calendar"] == "School" for e in result["events"]
    )


def test_manager_check_sharing_invalidates_schedule(tmp_path, monkeypatch, page):
    from conftest import serve
    from playwright.sync_api import expect

    _, app, owner, _ = household_calendar(tmp_path, monkeypatch)
    manager = login(app, owner)
    with serve(app) as url:
        page.clock.set_fixed_time("2026-03-30T12:00:00Z")
        page.goto(url)
        page.get_by_label("Household access code").fill(owner)
        page.get_by_text("Sign in", exact=True).click()
        expect(page.locator(".event")).to_have_count(4)
        page.locator("summary").click()
        expect(page.locator("#providerStatus")).to_contain_text("2 shared")
        manager.delete(
            ENDPOINT, json={"revision": manager.get(ENDPOINT).json["revision"]}
        )
        page.locator("#checkSharing").click()
        expect(page.locator("#setup")).to_contain_text("No calendars shared")
        expect(page.locator(".event")).to_have_count(0)
        expect(page.locator("#upcoming button")).to_have_count(0)


def test_named_read_denial_in_home_property(tmp_path, monkeypatch):
    from fake_dav import multi, response

    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    assert len(client.get(SCHEDULE).json["events"]) == 4

    def wrapped(url, method, *args):
        if url.endswith("/home/"):
            home = response(
                "/home/", "<d:resourcetype><d:collection/></d:resourcetype>"
            ).replace(
                "</d:response>",
                "<d:propstat><d:prop><d:displayname/></d:prop><d:status>HTTP/1.1 403 Forbidden</d:status><d:error><d:need-privileges><d:resource><d:href>/home/green/</d:href><d:privilege><d:read/></d:privilege></d:resource></d:need-privileges></d:error></d:propstat></d:response>",
            )
            return multi(
                home
                + response(
                    "/home/blue/", "<d:resourcetype><c:calendar/></d:resourcetype>"
                )
                + response(
                    "/home/green/", "<d:resourcetype><c:calendar/></d:resourcetype>"
                )
            )
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    result = client.get(SCHEDULE).json
    assert len(result["events"]) == 2 and all(
        e["calendar"] == "School" for e in result["events"]
    )


def test_sharing_during_member_add_and_collapse(tmp_path, monkeypatch, page):
    from conftest import serve
    from playwright.sync_api import expect

    _, app, owner, _ = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        page.clock.set_fixed_time("2026-03-30T12:00:00Z")
        page.goto(url)
        page.get_by_label("Household access code").fill(owner)
        page.get_by_text("Sign in", exact=True).click()
        expect(page.locator(".event")).to_have_count(4)
        page.locator("summary").click()
        page.locator("#discover").click()
        row = page.locator("#choices form").filter(has_text="Green")
        row.get_by_label("Household display name").fill("Draft")
        page.locator("#member input[name=name]").fill("Reed")
        page.locator("#member button").click()
        expect(row.locator("select")).to_contain_text("Reed")
        expect(row.locator("select")).to_have_value("1")
        expect(row.get_by_label("Household display name")).to_have_value("Draft")
        pending = []
        page.route("**/api/connection/*", lambda r: pending.append(r), times=1)
        with page.expect_request("**/api/connection/*"):
            row.get_by_text("Stop sharing").click()
        page.locator("summary").click()
        expect(page.locator("#choices")).to_be_empty()
        pending.pop().continue_()
        expect(page.locator(".event")).to_have_count(2)
        expect(page.locator("#upcoming")).not_to_contain_text("Move")


def test_named_read_denial_in_home_and_report(tmp_path, monkeypatch):
    from fake_dav import multi, response

    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    error = "<d:error><d:need-privileges><d:resource><d:href>/home/green/</d:href><d:privilege><d:read/></d:privilege></d:resource></d:need-privileges></d:error>"

    def wrapped(url, method, *args):
        if phase == "listing" and url.endswith("/home/"):
            home = response(
                "/home/", "<d:resourcetype><d:collection/></d:resourcetype>"
            ).replace("</d:response>", error + "</d:response>")
            return multi(
                home
                + response(
                    "/home/blue/", "<d:resourcetype><c:calendar/></d:resourcetype>"
                )
                + response(
                    "/home/green/", "<d:resourcetype><c:calendar/></d:resourcetype>"
                )
            )
        if phase == "report" and method == "REPORT" and url.endswith("/green/"):
            return multi(
                "<d:response><d:href>/home/green/</d:href><d:status>HTTP/1.1 403 Forbidden</d:status>"
                + error
                + "</d:response>"
            )
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    for scenario in ["listing", "report"]:
        phase = ""
        assert len(client.get(SCHEDULE).json["events"]) == 4
        phase = scenario
        result = client.get(SCHEDULE).json
        assert len(result["events"]) == 2 and all(
            e["calendar"] == "School" for e in result["events"]
        )


def simulate_lost_response(app):
    from flask import request

    pending = []

    @app.after_request
    def disrupt(response):
        if pending and request.endpoint == pending[0] and response.status_code == 200:
            pending.pop()
            response.set_data(b"")
            response.status_code = 502
        return response

    return pending


def test_lost_deselect_response(tmp_path, monkeypatch, page):
    from conftest import serve
    from playwright.sync_api import expect

    _, app, owner, _ = household_calendar(tmp_path, monkeypatch)
    app = create_app(directory=tmp_path)
    pending = simulate_lost_response(app)
    with serve(app) as url:
        page.clock.set_fixed_time("2026-03-30T12:00:00Z")
        page.goto(url)
        page.get_by_label("Household access code").fill(owner)
        page.get_by_text("Sign in", exact=True).click()
        expect(page.locator(".event")).to_have_count(4)
        page.locator("summary").click()

        pending.append("select_calendar")
        page.locator("#choices p").filter(has_text="Outdoors").get_by_text(
            "Stop sharing"
        ).click()
        expect(page.locator(".event")).to_have_count(2)
        assert not pending
        expect(page.locator("#upcoming")).not_to_contain_text("Move")


def test_event_denial_and_unresolvable_privilege_target(tmp_path, monkeypatch):
    from fake_dav import multi, response

    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    assert len(client.get(SCHEDULE).json["events"]) == 4

    def wrapped(url, method, *args):
        if phase == "invalid" and url.endswith("/home/"):
            home = response(
                "/home/", "<d:resourcetype><d:collection/></d:resourcetype>"
            ).replace(
                "</d:response>",
                "<d:error><d:need-privileges><d:resource><d:href>/home/bad name/</d:href><d:privilege><d:read/></d:privilege></d:resource></d:need-privileges></d:error></d:response>",
            )
            return multi(home)
        if method == "REPORT" and url.endswith("/green/"):
            extra = "<d:error><c:valid-filter/></d:error>" if phase == "query" else ""
            return multi(
                "<d:response><d:href>/home/%67reen/one.ics</d:href><d:status>HTTP/1.1 403 Forbidden</d:status>"
                + extra
                + "</d:response>"
            )
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    for phase in ["invalid", "query", "denied"]:
        result = client.get(SCHEDULE).json
        assert len(result["events"]) == (2 if phase == "denied" else 4)
        if phase == "denied":
            assert all(e["calendar"] == "School" for e in result["events"])


def test_missing_report_property_is_not_collection_removal(tmp_path, monkeypatch):
    from fake_dav import multi, response

    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    assert len(client.get(SCHEDULE).json["events"]) == 4

    def wrapped(url, method, *args):
        if method == "REPORT" and url.endswith("/green/"):
            return multi(body)
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    for status in ["404", "410"]:
        body = response("/home/green/", "<c:calendar-data/>").replace(
            "200 OK", status + " Missing"
        )
        result = client.get(SCHEDULE).json
        assert len(result["events"]) == 4 and result["calendars"][0]["stale"]
    body = "<d:response><d:href>/home/green/</d:href><d:status>HTTP/1.1 500 Error</d:status><d:status>HTTP/1.1 410 Gone</d:status></d:response>"
    assert len(client.get(SCHEDULE).json["events"]) == 2


def test_event_denial_in_partial_listing_and_type_404(tmp_path, monkeypatch):
    from fake_dav import multi, response

    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    assert len(client.get(SCHEDULE).json["events"]) == 4

    def wrapped(url, method, *args):
        if url.endswith("/home/"):
            return multi(body)
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    home = response("/home/", "<d:resourcetype><d:collection/></d:resourcetype>")
    blue = response("/home/blue/", "<d:resourcetype><c:calendar/></d:resourcetype>")
    for code in ("404", "410"):
        body = (
            home
            + blue
            + response("/home/green/", "<d:resourcetype/>").replace(
                "200 OK", code + " Missing"
            )
        )
        assert len(client.get(SCHEDULE).json["events"]) == 4
    for code in ("404", "410"):
        body = (
            home
            + blue
            + f"<d:response><d:href>/home/green/one.ics</d:href><d:status>HTTP/1.1 {code} Gone</d:status></d:response>"
        )
        result = client.get(SCHEDULE).json
        assert len(result["events"]) == 4 and result["calendars"][0]["stale"]
    body = blue.replace(
        "</d:response>",
        "<d:error><d:need-privileges><d:resource><d:href>/home/%67reen/one.ics</d:href><d:privilege><d:read/></d:privilege></d:resource></d:need-privileges></d:error></d:response>",
    )
    result = client.get(SCHEDULE).json
    assert len(result["events"]) == 2 and all(
        e["calendar"] == "School" for e in result["events"]
    )


@pytest.mark.parametrize("old_path", ["/home/%67reen/", "/home/green/"])
def test_upgrade_from_encoded_principal_and_collection(tmp_path, monkeypatch, old_path):
    import json

    from cryptography.fernet import Fernet
    from fake_dav import ACCOUNT, PASSWORD, Server

    from pilot import caldav

    # Build the previous schema with the original literal-path identities.
    with monkeypatch.context() as context:
        context.setattr(household, "MIGRATIONS", household.MIGRATIONS[:3])
        path = household.provision(tmp_path)
    key = Fernet.generate_key()
    (tmp_path / "provider.key").write_bytes(key)
    (tmp_path / "provider.key").chmod(0o600)
    db = household.connect(path)
    principal = household.digest("/%3123/principal")
    manager = household.invite(db, "manager", "manager")
    selection = household.digest(principal + "\n" + old_path)
    guest = household.invite(db, "guest", "member")
    with db:
        db.execute(
            "INSERT INTO provider VALUES (1,?,?,?)",
            (
                principal,
                Fernet(key).encrypt(json.dumps([ACCOUNT, PASSWORD]).encode()),
                "revision",
            ),
        )
        db.execute("INSERT INTO shared VALUES (?,1,'Garden',1)", (selection,))
    db.close()
    server = Server()
    server.files["green"]["one.ics"] = entry("one")

    def wrapped(url, method, *args):
        code, headers, raw = server.exchange(url, method, *args)
        if encoded and method == "PROPFIND":
            raw = raw.replace(b"/123/principal/", b"/%3123/principal/").replace(
                b"/home/green/", b"/home/%67reen/"
            )
        return code, headers, raw

    monkeypatch.setattr(caldav, "exchange", wrapped)
    client = login(create_app(directory=tmp_path), guest)
    if old_path == "/home/%67reen/":
        encoded = False
        # The legacy credential fingerprint may remain encoded while the
        # collection spelling changes before any alias has been learned.
        server.principal = "/123/principal/"
        other = login(client.application, manager)

        def normalized(url, method, *args):
            code, headers, raw = server.exchange(url, method, *args)
            return code, headers, raw.replace(b"/123/principal/", b"/%3123/principal/")

        monkeypatch.setattr(caldav, "exchange", normalized)
        current = other.get(ENDPOINT + "?discover=1").json
        assert current["unmatched"] == [selection]
        assert current["shared"][0]["label"] == "Garden"
        assert not client.get(SCHEDULE).json["events"]
        monkeypatch.setattr(caldav, "exchange", wrapped)
    for encoded in (True, False):
        result = client.get(SCHEDULE).json
        assert result["events"][0]["source"] == selection
        assert result["calendars"][0]["editable"]


def test_later_window_denial_overrides_first_failure(tmp_path, monkeypatch):
    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    query = SCHEDULE + "&today=2026-06-03"
    assert len(client.get(query).json["events"]) == 4

    def wrapped(url, method, headers, body, timeout):
        if method == "REPORT" and url.endswith("/green/"):
            return (403 if b"20260602" in body else 503), {}, b""
        return server.exchange(url, method, headers, body, timeout)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    events = client.get(query).json["events"]
    assert len(events) == 2 and all(e["calendar"] == "School" for e in events)


def test_home_forbidden_for_specific_calendar(tmp_path, monkeypatch):
    from fake_dav import multi

    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    assert len(client.get(SCHEDULE).json["events"]) == 4

    def wrapped(url, method, *args):
        if url.endswith("/home/"):
            return multi(
                "<d:response><d:href>/home/</d:href><d:status>HTTP/1.1 403 Forbidden</d:status><d:error><d:need-privileges><d:resource><d:href>/home/green/</d:href><d:privilege><d:read/></d:privilege></d:resource></d:need-privileges></d:error></d:response>"
            )
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    result = client.get(SCHEDULE).json
    assert len(result["events"]) == 2 and all(
        e["calendar"] == "School" for e in result["events"]
    )
    assert result["calendars"][0]["stale"]


def test_independent_and_http_scoped_failure(tmp_path, monkeypatch):
    from fake_dav import multi

    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    assert len(client.get(SCHEDULE).json["events"]) == 4

    def wrapped(url, method, *args):
        if url.endswith("/home/"):
            diagnostic = '<d:error xmlns:d="DAV:"><d:need-privileges><d:resource><d:href>/home/green/</d:href><d:privilege><d:read/></d:privilege></d:resource></d:need-privileges></d:error>'
            if phase == "http":
                return 403, {}, diagnostic.encode()
            return multi(
                "<d:response><d:href>/home/blue/</d:href><d:propstat><d:prop><d:resourcetype/></d:prop><d:status>HTTP/1.1 403 Forbidden</d:status></d:propstat><d:propstat><d:prop><d:displayname/></d:prop><d:status>HTTP/1.1 403 Forbidden</d:status>"
                + diagnostic
                + "</d:propstat></d:response>"
            )
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    phase = "http"
    result = client.get(SCHEDULE).json
    assert len(result["events"]) == 2 and all(
        e["calendar"] == "School" for e in result["events"]
    )
    phase = "independent"
    assert not client.get(SCHEDULE).json["events"]


def test_manager_denial_blocks_later_stale_reads(tmp_path, monkeypatch):
    from pilot import caldav

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    member = login(app, guest)
    assert len(member.get(SCHEDULE).json["events"]) == 4
    server.access["green"] = "denied"
    assert login(app, owner).get(ENDPOINT + "?discover=1").status_code == 200
    monkeypatch.setattr(caldav, "exchange", lambda *args: (503, {}, b""))
    stale = member.get(SCHEDULE).json
    assert len(stale["events"]) == 2 and all(
        e["calendar"] == "School" for e in stale["events"]
    )


def test_mixed_named_and_unnamed_denial(tmp_path, monkeypatch):
    from fake_dav import multi

    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    member = login(app, guest)
    assert len(member.get(SCHEDULE).json["events"]) == 4

    def wrapped(url, method, *args):
        if url.endswith("/home/"):
            other = (
                "<d:resource><d:privilege><d:read/></d:privilege></d:resource>"
                if mixed
                else ""
            )
            error = (
                '<d:error xmlns:d="DAV:"><d:need-privileges><d:resource><d:href>/home/green/</d:href><d:privilege><d:read/></d:privilege></d:resource>'
                + other
                + "</d:need-privileges></d:error>"
            )
            if mixed:
                return 403, {}, error.encode()
            return multi(
                "<d:response><d:href>/home/</d:href><d:propstat><d:prop><d:resourcetype/></d:prop><d:status>HTTP/1.1 403 Forbidden</d:status></d:propstat>"
                + error
                + "</d:response>"
            )
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    mixed = False
    assert len(member.get(SCHEDULE).json["events"]) == 2
    mixed = True
    assert not member.get(SCHEDULE).json["events"]


def test_delayed_denial_after_later_outage(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from pilot import caldav

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    member = login(app, guest)
    manager = login(app, owner)
    assert len(member.get(SCHEDULE).json["events"]) == 4
    waiting, release = Event(), Event()
    server.access["green"] = "denied"

    def wrapped(url, method, *args):
        if waiting.is_set():
            return 503, {}, b""
        if url.endswith("/home/"):
            waiting.set()
            assert release.wait(5)
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(manager.get, ENDPOINT + "?discover=1")
        assert waiting.wait(5)
        assert len(member.get(SCHEDULE).json["events"]) == 4
        release.set()
        assert pending.result().status_code == 200
    events = member.get(SCHEDULE).json["events"]
    assert len(events) == 2 and all(e["calendar"] == "School" for e in events)


def test_reconnect_after_discovery_purge(tmp_path, monkeypatch, page):
    from conftest import serve
    from fake_dav import ACCOUNT
    from playwright.sync_api import expect

    server, app, owner, _ = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        page.clock.set_fixed_time("2026-03-30T12:00:00Z")
        page.goto(url)
        page.get_by_label("Household access code").fill(owner)
        page.get_by_text("Sign in", exact=True).click()
        expect(page.locator(".event")).to_have_count(4)
        page.locator("summary").click()
        server.password = "fake-" * 3 + "only"
        page.locator("#discover").click()
        expect(page.locator("#providerStatus")).to_contain_text("Reconnect")
        expect(page.locator(".event")).to_have_count(0)
        expect(page.locator("#upcoming button")).to_have_count(0)
        page.locator("#appleId").fill(ACCOUNT)
        page.locator("#appPassword").fill(server.password)
        page.locator("#connectButton").click()
        expect(page.locator(".event")).to_have_count(4)


@pytest.mark.parametrize("deny", [True, False])
def test_overlapping_refreshes_preserve_independent_denials_and_retry(
    tmp_path, monkeypatch, deny
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    early, late = login(app, guest), login(app, guest)
    if deny:
        assert len(early.get(SCHEDULE).json["events"]) == 4
    waiting, release = Event(), Event()

    def wrapped(url, method, headers, body, timeout):
        if method == "REPORT":
            march = b"20260228T" in body
            if march:
                waiting.set()
                assert release.wait(5)
            if deny:
                return (403 if march == url.endswith("/green/") else 503), {}, b""
        return server.exchange(url, method, headers, body, timeout)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(early.get, SCHEDULE)
        assert waiting.wait(5)
        assert (
            late.get("/api/events?start=2026-04-01&end=2026-05-01").status_code == 200
        )
        release.set()
        result = pending.result()
    if deny:
        assert result.status_code == 200
        monkeypatch.setattr(caldav, "exchange", lambda *args: (503, {}, b""))
        assert not late.get(SCHEDULE).json["events"]
    else:
        assert result.status_code == 409
        assert len(early.get(SCHEDULE).json["events"]) == 4


@pytest.mark.parametrize("mode", ["report", "missing", "alias", "timezone"])
def test_denial_survives_other_calendar_deselection(tmp_path, monkeypatch, mode):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from pilot import caldav

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    if mode == "alias":
        db = household.connect(app.config["DATABASE"])
        with db:
            db.execute(
                "UPDATE shared SET canonical=id,id='previous' WHERE label='Outdoors'"
            )
        db.close()
    member = login(app, guest)
    manager = login(app, owner)
    assert len(member.get(SCHEDULE).json["events"]) == 4
    state = manager.get(ENDPOINT).json
    blue = next(s for s in state["shared"] if s["label"] == "School")
    waiting, release = Event(), Event()

    def wrapped(url, method, *args):
        if mode in ("missing", "alias") and url.endswith("/home/"):
            waiting.set()
            assert release.wait(5)
            if mode == "missing":
                del server.access["green"]
            else:
                server.access["green"] = "denied"
        if method == "REPORT":
            if url.endswith("/green/"):
                return 403, {}, b""
            waiting.set()
            assert release.wait(5)
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(member.get, SCHEDULE)
        assert waiting.wait(5)
        if mode == "timezone":
            manager.put("/api/settings", json={"timezone": "Asia/Tokyo"})
        else:
            manager.delete(
                ENDPOINT + "/" + blue["id"], json=dict(revision=state["revision"])
            )
        release.set()
        assert pending.result().status_code == 409
    if mode == "timezone":
        assert member.get("/api/settings").json["visibility"] > state["visibility"]
    monkeypatch.setattr(caldav, "exchange", lambda *args: (503, {}, b""))
    assert not member.get(SCHEDULE).json["events"]


@pytest.mark.parametrize("existing", [True, False])
def test_visibility_upgrade(tmp_path, monkeypatch, existing):
    with monkeypatch.context() as context:
        context.setattr(household, "MIGRATIONS", household.MIGRATIONS[:4])
        path = household.provision(tmp_path)
    db = household.connect(path)
    with db:
        if existing:
            db.execute(
                "ALTER TABLE provider ADD COLUMN visibility INTEGER NOT NULL DEFAULT 0"
            )
        db.execute(
            "INSERT INTO provider(singleton,account,secret,revision) VALUES(1,'test',X'00','rev')"
        )
    db.close()
    db = household.connect(household.provision(tmp_path))
    assert db.execute("SELECT visibility FROM provider").fetchone()[0] == 0
    db.close()


@pytest.mark.parametrize("endpoint", ["schedule", "connection"])
def test_lost_schedule_response_after_revocation(tmp_path, monkeypatch, page, endpoint):
    from conftest import serve
    from playwright.sync_api import expect

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    app = create_app(directory=tmp_path)
    pending = simulate_lost_response(app)
    with serve(app) as url:
        page.clock.set_fixed_time("2026-03-30T12:00:00Z")
        page.goto(url)
        page.get_by_label("Household access code").fill(owner)
        page.get_by_text("Sign in", exact=True).click()
        expect(page.locator(".event")).to_have_count(4)
        server.access["green"] = "denied"

        if endpoint == "connection":
            page.locator("summary").click()
            expect(page.locator("#discover")).to_be_visible()
        pending.append(endpoint)
        page.locator("#refresh" if endpoint == "schedule" else "#discover").click()
        expect(page.locator(".event")).to_have_count(2)
        assert not pending
        expect(page.locator("#upcoming")).not_to_contain_text("Move")


def test_independent_report_denial_and_empty_cache(tmp_path, monkeypatch):
    from fake_dav import multi

    from pilot import caldav

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    manager = login(app, owner)
    member = login(app, guest)
    assert len(member.get(SCHEDULE).json["events"]) == 4

    def wrapped(url, method, *args):
        if method == "REPORT" and url.endswith("/green/"):
            prop = "<d:propstat><d:prop><c:calendar-data/></d:prop><d:status>HTTP/1.1 403 Forbidden</d:status>"
            return multi(
                "<d:response><d:href>/home/green/one.ics</d:href>"
                + prop
                + "</d:propstat>"
                + prop
                + "<d:error><c:supported-filter/></d:error></d:propstat></d:response>"
            )
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    result = member.get(SCHEDULE).json
    assert len(result["events"]) == 2 and all(
        e["calendar"] == "School" for e in result["events"]
    )
    for zone in ("Asia/Tokyo", "UTC"):
        manager.put("/api/settings", json={"timezone": zone})
    before = member.get("/api/settings").json["visibility"]
    server.access["blue"] = "denied"
    manager.get(ENDPOINT + "?discover=1")
    assert member.get("/api/settings").json["visibility"] > before


@pytest.mark.parametrize("stage", ["principal", "home", "event"])
def test_early_lookup_and_malformed_report_denials(tmp_path, monkeypatch, stage):
    from fake_dav import multi

    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    assert len(client.get(SCHEDULE).json["events"]) == 4

    def wrapped(url, method, *args):
        if (stage == "principal" and url.endswith("/root/")) or (
            stage == "home" and url.endswith("/principal/")
        ):
            return multi(
                "<d:response><d:href>/</d:href><d:status>HTTP/1.1 403 Forbidden</d:status><d:error><d:permission-denied/></d:error></d:response>"
            )
        if stage == "event" and method == "REPORT" and url.endswith("/green/"):
            return multi(
                "<d:response><d:href>/home/green/one.ics</d:href><d:status>HTTP/1.1 403 Forbidden</d:status><d:error><d:need-privileges><d:resource><d:href>/home/bad name/</d:href><d:privilege><d:read/></d:privilege></d:resource></d:need-privileges></d:error></d:response>"
            )
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    result = client.get(SCHEDULE).json
    assert len(result["events"]) == (2 if stage == "event" else 0)
    assert result["attention"]


@pytest.mark.parametrize("stage", ["principal", "home", "http", "invalid"])
def test_early_scoped_denial_and_removal(tmp_path, monkeypatch, stage):
    from fake_dav import multi

    from pilot import caldav

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    assert len(client.get(SCHEDULE).json["events"]) == 4

    def wrapped(url, method, *args):
        path = "/home/bad name/" if stage == "invalid" else "/home/green/"
        error = f'<d:error xmlns:d="DAV:"><d:need-privileges><d:resource><d:href>{path}</d:href><d:privilege><d:read/></d:privilege></d:resource></d:need-privileges></d:error>'
        if stage == "invalid" and url.endswith("/home/"):
            return multi(
                "<d:response><d:href>/home/</d:href><d:status>HTTP/1.1 403 Forbidden</d:status>"
                + error
                + "</d:response>"
            )
        if (
            url.endswith("/principal/" if stage == "home" else "/root/")
            and stage != "invalid"
        ):
            if remove:
                return multi(
                    f"<d:response><d:href>{url}</d:href><d:status>HTTP/1.1 410 Gone</d:status></d:response>"
                )
            if stage == "http":
                return 403, {}, error.encode()
            code, headers, data = server.exchange(url, method, *args)
            return (
                code,
                headers,
                data.replace(b"</d:response>", error.encode() + b"</d:response>"),
            )
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    remove = False
    result = client.get(SCHEDULE).json
    assert len(result["events"]) == (4 if stage == "invalid" else 2)
    if stage != "invalid":
        assert all(e["calendar"] == "School" for e in result["events"])
        remove = True
        assert client.get(SCHEDULE).json["reconnect"]


@pytest.mark.parametrize(
    "stage",
    [
        "root",
        "principal",
        "home",
        "named",
        "legacy",
        "stored",
        "known_home",
        "envelope",
        "empty_envelope",
    ],
)
def test_http_removals_and_principal_diagnostic(tmp_path, monkeypatch, stage):
    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    assert len(client.get(SCHEDULE).json["events"]) == 4
    if stage == "legacy":
        db = household.connect(app.config["DATABASE"])
        with db:
            db.execute("UPDATE provider SET canonical=NULL")
        db.close()

    def wrapped(url, method, *args):
        if stage.endswith("envelope") and url.endswith("/home/"):
            from fake_dav import multi, response

            home = (
                response("/home/", "<d:resourcetype><d:collection/></d:resourcetype>")
                if stage == "envelope"
                else ""
            )
            return multi(
                home
                + "<d:error><d:need-privileges><d:resource><d:href>/home/green/</d:href><d:privilege><d:read/></d:privilege></d:resource></d:need-privileges></d:error>"
            )
        if url.endswith("/" + stage + "/"):
            return 404, {}, b""
        if url.endswith("/root/"):
            path = {"legacy": "/home/green/", "known_home": "/home/"}.get(
                stage, server.principal
            )
            error = f'<d:error xmlns:d="DAV:"><d:need-privileges><d:resource><d:href>{path}</d:href><d:privilege><d:read/></d:privilege></d:resource></d:need-privileges></d:error>'.encode()
            if stage in ("legacy", "stored", "known_home"):
                return 403, {}, error
            if stage == "named":
                code, headers, data = server.exchange(url, method, *args)
                return (
                    code,
                    headers,
                    data.replace(b"</d:response>", error + b"</d:response>"),
                )
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    result = client.get(SCHEDULE).json
    assert len(result["events"]) == (
        2 if stage == "legacy" or stage.endswith("envelope") else 0
    )
    assert result["attention"]


@pytest.mark.parametrize("mode", ["report", "partial", "failed"])
def test_report_envelope_and_interrupted_listing(tmp_path, monkeypatch, mode):
    from fake_dav import multi

    from pilot import caldav

    server, app, _, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    assert len(client.get(SCHEDULE).json["events"]) == 4
    db = household.connect(app.config["DATABASE"])
    with db:
        db.execute("UPDATE provider SET lookups='[]'")
    db.close()

    def wrapped(url, method, *args):
        if mode == "report" and method == "REPORT" and url.endswith("/green/"):
            return multi("<d:error><d:permission-denied/></d:error>")
        if block and url.endswith("/root/"):
            return (
                403,
                {},
                b'<d:error xmlns:d="DAV:"><d:need-privileges><d:resource><d:href>/home/</d:href><d:privilege><d:read/></d:privilege></d:resource></d:need-privileges></d:error>',
            )
        if url.endswith("/home/") and mode != "report":
            if mode == "failed":
                return 503, {}, b""
            status, headers, data = server.exchange(url, method, *args)
            return status, {"content-range": "bytes 0-100/200"}, data
        return server.exchange(url, method, *args)

    block = False
    monkeypatch.setattr(caldav, "exchange", wrapped)
    result = client.get(SCHEDULE).json
    if mode == "report":
        assert len(result["events"]) == 2 and result["attention"]
        assert all(e["calendar"] == "School" for e in result["events"])
    else:
        assert len(result["events"]) == 4
        block = True
        result = client.get(SCHEDULE).json
        assert not result["events"] and result["reconnect"]


def test_manager_outage_and_retirement_of_old_lookup(tmp_path, monkeypatch):
    from pilot import caldav

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    manager = login(app, owner)
    client = login(app, guest)
    assert len(client.get(SCHEDULE).json["events"]) == 4
    db = household.connect(app.config["DATABASE"])
    with db:
        db.execute("UPDATE provider SET lookups='[]'")

    def wrapped(url, method, *args):
        if phase == "failure" and url.endswith("/home/"):
            return 503, {}, b""
        if phase == "denial" and url.endswith("/root/"):
            return (
                403,
                {},
                b'<d:error xmlns:d="DAV:"><d:need-privileges><d:resource><d:href>/home/</d:href><d:privilege><d:read/></d:privilege></d:resource></d:need-privileges></d:error>',
            )
        if url.endswith("/new/"):
            url = url[:-5] + "/home/"
        code, headers, data = server.exchange(url, method, *args)
        if phase == "move":
            data = data.replace(b">/home/<", b">/new/<")
        return code, headers, data

    monkeypatch.setattr(caldav, "exchange", wrapped)
    phase = "failure"
    assert manager.get(ENDPOINT + "?discover=1").status_code == 503
    state = manager.get(ENDPOINT).json
    assert (
        manager.put(
            ENDPOINT + "/" + state["shared"][0]["id"],
            json=dict(label="Work", edits=False, revision=state["revision"]),
        ).status_code
        == 503
    )
    assert (
        household.digest("/home/")
        in db.execute("SELECT lookups FROM provider").fetchone()[0]
    )
    phase = "move"
    assert len(client.get(SCHEDULE).json["events"]) == 4
    phase = "denial"
    assert len(client.get(SCHEDULE).json["events"]) == 4
    db.close()


@pytest.mark.parametrize("existing", [True, False])
def test_lookup_upgrade(tmp_path, monkeypatch, existing):
    with monkeypatch.context() as patch:
        patch.setattr(household, "MIGRATIONS", household.MIGRATIONS[:6])
        path = household.provision(tmp_path)
    db = household.connect(path)
    with db:
        if existing:
            db.execute(
                "ALTER TABLE provider ADD COLUMN lookup_attempt INTEGER NOT NULL DEFAULT 0"
            )
        db.execute(
            "INSERT INTO provider(singleton,account,secret,revision) VALUES(1,'test',X'00','rev')"
        )
    db.close()
    db = household.connect(household.provision(tmp_path))
    assert db.execute("SELECT lookup_attempt FROM provider").fetchone()[0] == 0
    db.close()


def test_overlapping_partial_lookup_retains_redirects(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from pilot import caldav

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    manager = login(app, owner)
    waiting, release = Event(), Event()

    def wrapped(url, method, *args):
        if url.endswith("/home/"):
            return (
                301,
                {"location": "/newer/" if waiting.is_set() else "/resolved/"},
                b"",
            )
        if url.endswith("/newer/"):
            return 503, {}, b""
        if url.endswith("/resolved/"):
            waiting.set()
            assert release.wait(5)
            code, headers, body = server.exchange(
                url.replace("/resolved/", "/home/"), method, *args
            )
            return code, headers, body.replace(b">/home/<", b">/resolved/<")
        if release.is_set() and url.endswith("/root/"):
            return (
                403,
                {},
                b'<d:error xmlns:d="DAV:"><d:need-privileges><d:resource><d:href>/resolved/</d:href><d:privilege><d:read/></d:privilege></d:resource></d:need-privileges></d:error>',
            )
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(client.get, SCHEDULE)
        assert waiting.wait(5)
        assert manager.get(ENDPOINT + "?discover=1").status_code == 503
        release.set()
        assert len(pending.result().json["events"]) == 4
    db = household.connect(app.config["DATABASE"])
    lookups = db.execute("SELECT lookups FROM provider").fetchone()[0]
    db.close()
    assert all(household.digest(p) in lookups for p in ["/resolved/", "/newer/"])
    assert not client.get(SCHEDULE).json["events"]


def test_lookup_learned_during_early_denial(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from pilot import caldav

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    manager = login(app, owner)
    assert len(client.get(SCHEDULE).json["events"]) == 4
    waiting, release = Event(), Event()

    def wrapped(url, method, *args):
        if url.endswith("/root/") and not waiting.is_set():
            waiting.set()
            assert release.wait(5)
            return (
                403,
                {},
                b'<d:error xmlns:d="DAV:"><d:need-privileges><d:resource><d:href>/newer/</d:href><d:privilege><d:read/></d:privilege></d:resource></d:need-privileges></d:error>',
            )
        if url.endswith("/home/"):
            return 301, {"location": "/newer/"}, b""
        if url.endswith("/newer/"):
            return 503, {}, b""
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(client.get, SCHEDULE)
        assert waiting.wait(5)
        assert manager.get(ENDPOINT + "?discover=1").status_code == 503
        release.set()
        result = pending.result().json
        assert result["reconnect"] and not result["events"]
    assert not client.get(SCHEDULE).json["events"]


@pytest.mark.parametrize("current", [True, False])
def test_denied_collection_is_current_or_retired_lookup(tmp_path, monkeypatch, current):
    from pilot import caldav

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    assert len(client.get(SCHEDULE).json["events"]) == 4
    manager = login(app, owner)
    phase = "redirect"

    def wrapped(url, method, *args):
        if phase == "redirect":
            if url.endswith("/home/"):
                return 301, {"location": "/home/green/"}, b""
            if url.endswith("/green/"):
                return 503, {}, b""
        if current and phase == "listing":
            if url.endswith("/principal/"):
                return 301, {"location": "/resolved/"}, b""
            if url.endswith("/resolved/"):
                return server.exchange(
                    url.replace("/resolved/", server.principal), method, *args
                )
        code, headers, body = server.exchange(url, method, *args)
        if phase == "listing" and url.endswith("/home/"):
            denial = b"<d:response><d:href>/resolved/</d:href><d:status>HTTP/1.1 403 Forbidden</d:status></d:response>"
            if current:
                return (
                    code,
                    {"content-range": "bytes 0-1/10"},
                    body.replace(b"</d:multistatus>", denial + b"</d:multistatus>"),
                )
        return code, headers, body

    monkeypatch.setattr(caldav, "exchange", wrapped)
    assert manager.get(ENDPOINT + "?discover=1").status_code == 503
    phase = "listing"
    if not current:
        server.access["green"] = "denied"
    server.queries.clear()
    result = client.get(SCHEDULE).json
    if current:
        assert result["reconnect"] and not result["events"] and not server.queries
    else:
        assert not result["reconnect"] and len(result["events"]) == 2
        assert all(e["calendar"] == "School" for e in result["events"])


@pytest.mark.parametrize("stage", ["root", "principal", "home"])
@pytest.mark.parametrize("timeout", [True, False])
def test_failed_redirect_and_later_revocation(tmp_path, monkeypatch, stage, timeout):
    from pilot import caldav

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    assert len(client.get(SCHEDULE).json["events"]) == 4
    manager = login(app, owner)

    def wrapped(url, method, *args):
        if denied and url.endswith("/root/"):
            return (
                403,
                {},
                b'<d:error xmlns:d="DAV:"><d:need-privileges><d:resource><d:href>/resolved/</d:href><d:privilege><d:read/></d:privilege></d:resource></d:need-privileges></d:error>',
            )
        if url.endswith("/" + stage + "/"):
            return 301, {"location": "/resolved/"}, b""
        if url.endswith("/resolved/"):
            if timeout:
                raise TimeoutError()
            return 503, {}, b""
        return server.exchange(url, method, *args)

    denied = False
    monkeypatch.setattr(caldav, "exchange", wrapped)
    assert manager.get(ENDPOINT + "?discover=1").status_code == 503
    denied = True
    result = client.get(SCHEDULE).json
    assert result["reconnect"] and not result["events"]


@pytest.mark.parametrize("removed", ["403", "404", "410", "event"])
def test_sharing_conflict_retains_lookup_before_revocation(
    tmp_path, monkeypatch, removed
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from fake_dav import multi

    from pilot import caldav

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    manager = login(app, owner)
    assert len(client.get(SCHEDULE).json["events"]) == 4
    state = manager.get(ENDPOINT).json
    blue = next(c["id"] for c in state["shared"] if c["label"] == "School")
    waiting, release = Event(), Event()

    def wrapped(url, method, *args):
        if release.is_set():
            if removed == "403" and url.endswith("/root/"):
                return (
                    403,
                    {},
                    b'<d:error xmlns:d="DAV:"><d:need-privileges><d:resource><d:href>/resolved/</d:href><d:privilege><d:read/></d:privilege></d:resource></d:need-privileges></d:error>',
                )
            if url.endswith("/home/"):
                path, code = (
                    ("/home/green/one.ics", "410")
                    if removed == "event"
                    else ("/resolved/", removed)
                )
                return multi(
                    f"<d:response><d:href>{path}</d:href><d:status>HTTP/1.1 {code} Gone</d:status></d:response>"
                )
        if url.endswith("/principal/") and not release.is_set():
            return 301, {"location": "/resolved/"}, b""
        if url.endswith("/resolved/"):
            waiting.set()
            assert release.wait(5)
            raise TimeoutError()
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", wrapped)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(client.get, SCHEDULE)
        assert waiting.wait(5)
        assert (
            manager.delete(
                ENDPOINT + "/" + blue, json=dict(revision=state["revision"])
            ).status_code
            == 200
        )
        release.set()
        assert pending.result().status_code == 409
    result = client.get(SCHEDULE).json
    if removed == "event":
        assert len(result["events"]) == 2 and result["calendars"][0]["stale"]
    else:
        assert result["reconnect"] and not result["events"]
