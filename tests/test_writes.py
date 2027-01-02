from pathlib import Path
from uuid import uuid4

import pytest
from fake_dav import ENDPOINT, SCHEDULE
from test_access import login
from test_sync import entry, household_calendar

from pilot import caldav, create_app

EVENTS = "/api/events"


def draft(state):
    return dict(
        source=next(c["id"] for c in state["calendars"] if c["editable"]),
        revision=state["revision"],
        session=state["session"],
        timezone=state["timezone"],
        submission=str(uuid4()),
        title="Art club",
        start="2026-03-03T11:00",
        end="2026-03-03T12:00",
        all_day=False,
    )


def change(state, title="Move"):
    item = next(
        e
        for e in state["events"]
        if e["title"] == title and e["calendar"] == "Outdoors"
    )
    return {
        **item,
        **(item["editor"] or {}),
        "revision": state["revision"],
        "session": state["session"],
        "timezone": state["timezone"],
    }


@pytest.fixture
def board(tmp_path, monkeypatch):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    return server, client, client.get(SCHEDULE).json


@pytest.mark.parametrize("weekly", [True, False])
@pytest.mark.parametrize("all_day", [True, False])
def test_round_trip(board, weekly, all_day):
    server, client, state = board
    data = draft(state)
    data.update(all_day=all_day, weekly=weekly)
    if all_day:
        data.update(start="2026-03-03", end="2026-03-04")
    assert client.post(EVENTS, json=data).status_code == 201
    assert server.mutations[0][3:] == (None, "*")
    assert client.post(EVENTS, json=data).json["reconciled"]
    assert len(server.mutations) == 1
    state = client.get(SCHEDULE).json
    assert len([i for i in state["events"] if i["title"] == "Art club"]) == (
        5 if weekly else 1
    )
    update = change(state, "Art club")
    update.update(
        title="Studio",
        start="2026-03-04" if all_day else "2026-03-04T16:00",
        end="2026-03-05" if all_day else "2026-03-04T18:00",
    )
    if weekly:
        assert client.put(EVENTS, json=update).status_code == 403
    update["whole_series"] = weekly
    assert client.put(EVENTS, json=update).status_code == 200
    assert server.mutations[-1][3] == update["version"]
    state = client.get(SCHEDULE).json
    item = change(state, "Studio")
    assert item["uid"] == update["uid"] and item["start"].startswith(update["start"])
    assert all(e["title"] != "Art club" for e in state["events"])
    assert client.delete(EVENTS, json=item).status_code == 400
    item["confirm_delete"] = True
    if weekly:
        assert client.delete(EVENTS, json=item).status_code == 403
    item["whole_series"] = weekly
    assert client.delete(EVENTS, json=item).status_code == 200
    assert server.mutations[-1][3] == item["version"]
    assert len(client.get(SCHEDULE).json["events"]) == 4
    assert client.post(EVENTS, json=data).status_code == 409
    assert len(server.mutations) == 3


@pytest.mark.parametrize("fail_check", [True, False])
def test_lost_create_response(tmp_path, monkeypatch, fail_check):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    data = draft(client.get(SCHEDULE).json)

    def interrupted(url, method, *args):
        if fail_check and method == "GET" and server.mutations:
            raise TimeoutError
        result = server.exchange(url, method, *args)
        if method == "PUT":
            raise TimeoutError
        return result

    monkeypatch.setattr(caldav, "exchange", interrupted)
    result = client.post(EVENTS, json=data)
    assert result.status_code == (503 if fail_check else 201)
    monkeypatch.setattr(caldav, "exchange", server.exchange)
    again = create_app(directory=tmp_path).test_client()
    again.environ_base["HTTP_X_PORCHBOARD"] = "1"
    again.set_cookie("porch", client.get_cookie("porch").value)
    assert again.post(EVENTS, json=data).json["reconciled"]
    assert len(server.mutations) == 1
    assert (
        len(
            [
                e
                for e in again.get(SCHEDULE).json["events"]
                if e["title"] == data["title"]
            ]
        )
        == 1
    )
    data["title"] = "Different"
    assert again.post(EVENTS, json=data).status_code == 409
    assert len(server.mutations) == 1


@pytest.mark.parametrize("deleting", [True, False])
@pytest.mark.parametrize("timing", ["opened", "racing", "gone"])
def test_conflict(board, monkeypatch, deleting, timing):
    server, client, state = board
    item = change(state)
    item.update(title="My draft", confirm_delete=True)
    newer = entry("two", "Their change", v=2)
    if timing == "opened":
        server.files["green"]["two.ics"] = newer
    elif timing == "gone":
        del server.files["green"]["two.ics"]
    else:

        def race(url, method, *args):
            if method in ("DELETE", "PUT"):
                server.files["green"]["two.ics"] = newer
            return server.exchange(url, method, *args)

        monkeypatch.setattr(caldav, "exchange", race)
    response = (client.delete if deleting else client.put)(EVENTS, json=item)
    assert response.status_code == 409
    if timing == "gone":
        assert not server.mutations and "current" not in response.json
    else:
        assert server.files["green"]["two.ics"] == newer
        assert response.json["current"]["title"] == "Their change"


def test_forbidden_writes(board):
    server, client, state = board
    item = change(state)
    item["confirm_delete"] = True
    blue = next(i for i in state["calendars"] if not i["editable"])
    for source in (blue["id"], "e" * 64):
        for action in (client.put, client.delete, client.post):
            assert action(EVENTS, json={**item, "source": source}).status_code == 403
    server.access["green"] = "read"
    assert client.put(EVENTS, json=item).status_code == 403
    assert client.post(EVENTS, json=draft(state)).status_code == 403
    assert client.delete(EVENTS, json=item).status_code == 403
    assert not server.mutations


@pytest.mark.parametrize("kind", ["exceptions", "invitation", "weak"])
def test_view_only(board, kind):
    server, client, state = board
    etag, raw = server.files["green"]["two.ics"]
    if kind == "exceptions":
        raw = Path("tests/fixtures/weekly.ics").read_bytes()
    elif kind == "weak":
        etag = 'W/"v"'
    else:
        raw = raw.replace(
            b"END:VEVENT", b"ATTENDEE:mailto:nobody@example.invalid\r\nEND:VEVENT"
        )
    server.files["green"]["two.ics"] = etag, raw
    state = client.get(SCHEDULE).json
    item = change(state, "Garden workshop" if kind == "exceptions" else "Move")
    assert item["reason"] and not item["editor"]
    item.update(whole_series=True, confirm_delete=True)
    for action in (client.put, client.delete):
        assert action(EVENTS, json=item).status_code in (400, 403)
    assert not server.mutations


def test_local_member_mapping(tmp_path, monkeypatch):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, owner)
    state = client.get(SCHEDULE).json
    item = change(state)
    assert item["member_ids"] == [1]
    assert (
        client.put(
            ENDPOINT + "/" + item["source"],
            json=dict(
                revision=item["revision"], label="Outdoors", edits=True, member=None
            ),
        ).status_code
        == 200
    )
    assert not server.mutations
    assert client.put(EVENTS, json=item).status_code == 409
    item = change(client.get(SCHEDULE).json)
    assert not item["member_ids"]
    item.update(title="Still local", member_ids=[1])
    assert client.put(EVENTS, json=item).status_code == 200
    assert b"ATTENDEE" not in server.files["green"]["two.ics"][1]


@pytest.mark.parametrize(
    "bad",
    [
        dict(title=" \n"),
        dict(start="2026-03-04T10:00"),
        dict(weekly="yes"),
        dict(all_day=1),
        dict(title="test\r\nATTENDEE:sample"),
    ],
)
def test_bad_draft(board, bad):
    server, client, state = board
    assert client.post(EVENTS, json={**draft(state), **bad}).status_code == 400
    assert not server.mutations


def test_respect_disconnection_during_get(tmp_path, monkeypatch):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    state = client.get(SCHEDULE).json
    manager = login(app, owner)

    def interrupt(url, method, *args):
        if method == "GET":
            assert (
                manager.delete(
                    ENDPOINT, json=dict(revision=state["revision"])
                ).status_code
                == 200
            )
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", interrupt)
    assert client.put(EVENTS, json=change(state)).status_code == 409
    assert not server.mutations


def test_connected_editor(tmp_path, monkeypatch, page):
    from conftest import serve
    from playwright.sync_api import expect

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        page.clock.set_fixed_time("2026-03-30T12:00:00Z")
        page.goto(url)
        page.get_by_label("Household access code").fill(guest)
        page.get_by_text("Sign in", exact=True).click()
        page.get_by_role("button", name="Add event").click()
        expect(page.locator("#destination option")).to_have_text(["Outdoors · River"])
        expect(page.locator("#scope")).to_contain_text("Visible to the household")
        title = page.get_by_label("Event title")
        title.fill("Picnic")
        page.get_by_label("All day", exact=True).check()
        page.get_by_label("Repeat weekly").check()
        expect(page.get_by_label("Last day (included)")).to_have_value("2026-03-30")
        page.locator("dialog .primary").click()
        entry = page.locator(".event").filter(has_text="Picnic").first
        expect(entry).to_be_visible()
        _, key, filename, *_ = server.mutations[-1]
        assert b"DTEND;VALUE=DATE:20260331" in server.files[key][filename][1]
        entry.click()
        expect(page.get_by_label("Last day (included)")).to_have_value("2026-03-30")
        expect(page.locator("#scope")).to_contain_text("entire series")
        title.fill("Lake visit")
        page.get_by_role("button", name="Save entire series").click()
        entry = page.locator(".event").filter(has_text="Lake visit").first
        entry.click()
        confirmations = []

        def decide(dialog):
            confirmations.append(dialog.message)
            if len(confirmations) == 1:
                dialog.dismiss()
            else:
                dialog.accept()

        page.on("dialog", decide)
        page.locator("#remove").click()
        expect(page.locator("dialog")).to_be_visible()
        page.get_by_label("Last day (included)").fill("2026-03-29")
        with page.expect_request(lambda r: r.method == "DELETE") as deletion:
            page.get_by_role("button", name="Delete entire series").click()
        assert {"start", "end", "title"}.isdisjoint(deletion.value.post_data_json)
        expect(page.locator("dialog")).not_to_be_visible()
        expect(entry).not_to_be_visible()
        assert "entire series" in confirmations[0] and "Outdoors" in confirmations[0]
        assert [m[0] for m in server.mutations] == ["PUT", "PUT", "DELETE"]
        page.locator(".event").filter(has_text="Delete").first.click()
        expect(title).to_be_disabled()
        expect(page.locator("#remove")).to_be_hidden()
        expect(page.locator("dialog .primary")).to_be_hidden()


def test_keep_conflicting_draft(tmp_path, monkeypatch, page):
    from conftest import serve
    from playwright.sync_api import expect

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        page.clock.set_fixed_time("2026-03-30T12:00:00Z")
        page.goto(url)
        page.get_by_label("Household access code").fill(guest)
        page.get_by_text("Sign in", exact=True).click()
        page.locator(".event").filter(has_text="Move").click()
        title = page.get_by_label("Event title")
        title.fill("Keep this draft")
        server.files["green"]["two.ics"] = entry(
            "two", "Other device", "2026-03-30T14:00:30", v=2
        )
        page.locator("dialog .primary").click()
        expect(page.locator("#comparison")).to_contain_text("Other device")
        expect(page.locator("#comparison")).to_contain_text("14:00:30")
        expect(title).to_have_value("Keep this draft")
        # Restore minute precision remotely before checking a separate
        # write-grant change. Second-precision events are view-only.
        server.files["green"]["two.ics"] = entry("two", "Other device", v=3)
        page.locator("#cancel").click()
        page.locator(".event").filter(has_text="Other device").click()
        title.fill("Revised")
        server.access["green"] = "read"
        page.locator("dialog .primary").click()
        expect(page.locator("dialog [role=alert]")).to_contain_text("permissions")
        expect(title).to_have_value("Revised")
        page.locator("#cancel").click()
        expect(page.locator("#create")).to_be_hidden()
        assert not server.mutations


def test_refresh_during_save(board, monkeypatch):
    server, client, state = board

    def refresh(url, method, *args):
        if method == "GET":
            assert client.get(SCHEDULE).status_code == 200
        return server.exchange(url, method, *args)

    monkeypatch.setattr(caldav, "exchange", refresh)
    for action, data in [(client.post, draft(state)), (client.put, change(state))]:
        result = action(EVENTS, json=data)
        assert result.status_code == 409 and "Retry your draft" in result.json["error"]
    assert not server.mutations


def test_series_comparison(board):
    server, client, state = board
    item = change(state)
    _, raw = server.files["green"]["two.ics"]
    raw = raw.replace(
        b"END:VEVENT",
        b"RRULE:FREQ=WEEKLY;COUNT=4;INTERVAL=2\r\nEXDATE:20260413T140000\r\nEND:VEVENT",
    )
    server.files["green"]["two.ics"] = '"2"', raw
    response = client.put(EVENTS, json=item)
    assert response.status_code == 409
    current = response.json["current"]
    assert current["recurrence"].startswith("Every 2 weeks · rule count 4")
    assert "Partial summary" in current["recurrence"]
    server.files["green"]["two.ics"] = '"3"', raw.replace(b"INTERVAL=2", b"BYDAY=MO,WE")
    assert "MO, WE" in client.put(EVENTS, json=item).json["current"]["recurrence"]
    assert "exceptions" in current["reason"]


def test_label_collision_and_filter(tmp_path, monkeypatch, page):
    from conftest import serve
    from playwright.sync_api import expect

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    manager = login(app, owner)
    server.access["blue"] = "write"
    state = manager.get(ENDPOINT).json
    blue = next(c["id"] for c in state["shared"] if c["label"] == "School")
    assert (
        manager.put(
            ENDPOINT + "/" + blue,
            json=dict(label="Outdoors", edits=True, revision=state["revision"]),
        ).status_code
        == 200
    )
    with serve(app) as url:
        page.clock.set_fixed_time("2026-03-30T12:00:00Z")
        page.goto(url)
        page.get_by_label("Household access code").fill(guest)
        page.get_by_text("Sign in", exact=True).click()
        page.locator("#members").get_by_text("River").click()
        page.locator("#create").click()
        page.locator("#destination select").select_option(blue)
        expect(page.locator("#details")).to_contain_text(blue[:10])
        page.get_by_label("Event title").fill("Field trip")
        page.locator("dialog .primary").click()
        page.locator(".event").filter(has_text="Field trip").click()
        expect(page.locator("#details")).to_contain_text(blue[:10])
        assert server.mutations[0][1] == "blue"


def test_lost_write_grant_keeps_draft(tmp_path, monkeypatch, page):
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
        page.get_by_label("Event title").fill("Draft stays")
        state = manager.get(ENDPOINT).json
        green = next(c["id"] for c in state["shared"] if c["label"] == "Outdoors")
        assert (
            manager.put(
                ENDPOINT + "/" + green,
                json=dict(
                    label="Outdoors", member=1, edits=False, revision=state["revision"]
                ),
            ).status_code
            == 200
        )
        page.locator("dialog .primary").click()
        expect(page.locator("#details")).to_contain_text("Draft only")
        expect(page.get_by_label("Event title")).to_have_value("Draft stays")
        expect(page.locator("dialog .primary")).to_be_hidden()
        assert not server.mutations


@pytest.mark.parametrize(
    "failure", ["schedule", "zone", "provider", "members", "settings", "replacement"]
)
def test_reverify_interrupted_draft(tmp_path, monkeypatch, page, failure):
    change_zone = failure == "zone"
    from conftest import serve
    from playwright.sync_api import expect

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    manager = login(app, owner)
    with serve(app) as url:
        page.clock.set_fixed_time("2026-03-30T12:00:00Z")
        page.goto(url)
        page.get_by_label("Household access code").fill(guest)
        page.get_by_text("Sign in", exact=True).click()
        page.locator("#create").click()
        page.get_by_label("Event title").fill("Unconfirmed")
        submissions = []

        def intercept(route):
            submissions.append(route.request.post_data_json["submission"])
            route.abort()

        page.route("**/api/events", intercept, times=1)
        page.locator("dialog .primary").click()
        expect(page.locator("dialog [role=alert]")).to_contain_text("unconfirmed")
        if change_zone:
            assert (
                manager.put(
                    "/api/settings", json=dict(timezone="Europe/Paris")
                ).status_code
                == 200
            )
        else:
            state = manager.get(ENDPOINT).json
            blue = next(c["id"] for c in state["shared"] if c["label"] == "School")
            assert (
                manager.delete(
                    ENDPOINT + "/" + blue, json=dict(revision=state["revision"])
                ).status_code
                == 200
            )
        temporary_lock = failure in ("members", "settings", "replacement")
        if temporary_lock:
            n = 0

            def fail_load(route):
                nonlocal n
                n += 1
                if n == 2:
                    route.abort()
                else:
                    route.continue_()

            page.route(
                "**/api/" + ("settings" if failure == "settings" else "members"),
                fail_load,
            )
        elif failure == "provider":
            server.failures["green"] = 503
        else:
            page.route("**/api/events?*", lambda route: route.abort(), times=1)
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        if temporary_lock:
            expect(page.get_by_text("Verify session", exact=True)).to_be_visible()
            expect(page.locator("dialog")).not_to_be_visible()
            if failure == "replacement":
                assert page.request.post(
                    url + "/api/session",
                    data={"code": owner},
                    headers={"X-PorchBoard": "1"},
                ).ok
            page.get_by_text("Verify session", exact=True).click()
            if failure == "replacement":
                expect(page.locator("#role")).to_have_text("manager")
                expect(page.locator("dialog")).not_to_be_visible()
                expect(page.get_by_label("Event title")).to_have_value("")
                return
        elif failure == "provider":
            expect(page.locator("#pendingDraft")).to_be_visible()
            expect(page.locator("#sync")).to_contain_text("Stale")
            server.failures.clear()
        else:
            expect(page.locator("#setup")).to_contain_text("Schedule unavailable")
        if not temporary_lock:
            expect(page.locator("dialog")).not_to_be_visible()
            page.locator("#refresh").click()
        expect(page.locator("dialog")).to_be_visible()
        expect(page.get_by_label("Event title")).to_have_value("Unconfirmed")
        if change_zone:
            expect(page.locator("#scope")).to_contain_text("Times in UTC")
            expect(page.locator("#scope")).not_to_contain_text("Saving in")
            expect(page.locator("#editorHeading")).to_have_text("Copy draft")
            expect(page.locator("dialog .primary")).to_be_hidden()
        else:
            with page.expect_request(lambda r: r.method == "POST") as retry:
                page.locator("dialog .primary").click()
            assert retry.value.post_data_json["submission"] == submissions[0]
            expect(page.locator("dialog")).not_to_be_visible()


@pytest.mark.parametrize("time", ["080000", "100000"])
def test_precise_series_cutoff(board, time):
    server, client, state = board
    _, raw = server.files["green"]["two.ics"]
    raw = raw.replace(
        b"END:VEVENT",
        f"RRULE:FREQ=WEEKLY;UNTIL=20260406T{time}Z\r\nEND:VEVENT".encode(),
    )
    server.files["green"]["two.ics"] = '"2"', raw
    result = client.put(EVENTS, json=change(state)).json
    assert f"2026-04-06T{time[:2]}:00:00+00:00" in result["current"]["recurrence"]


def test_stable_receipt_after_reselection(tmp_path, monkeypatch):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    client = login(app, guest)
    manager = login(app, owner)
    data = draft(client.get(SCHEDULE).json)

    def lose(url, method, *args):
        if server.mutations and method == "GET":
            raise TimeoutError
        result = server.exchange(url, method, *args)
        if method == "PUT":
            raise TimeoutError
        return result

    monkeypatch.setattr(caldav, "exchange", lose)
    assert client.post(EVENTS, json=data).status_code == 503
    monkeypatch.setattr(caldav, "exchange", server.exchange)
    key = ENDPOINT + "/" + data["source"]
    current = manager.delete(key, json=dict(revision=data["revision"])).json
    data["revision"] = manager.put(
        key,
        json=dict(label="Outdoors", edits=True, member=1, revision=current["revision"]),
    ).json["revision"]
    assert client.post(EVENTS, json=data).json["reconciled"]
    assert len(server.mutations) == 1


def test_generated_label_collision(tmp_path, monkeypatch):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    manager = login(app, owner)
    server.access["blue"] = "write"
    state = manager.get(ENDPOINT + "?discover=1").json
    keys = {c["title"]: c["id"] for c in state["calendars"]}
    for name in ("Blue", "Green", "Private"):
        label = "Family" if name != "Private" else "Family · " + keys["Green"][:10]
        state = manager.put(
            ENDPOINT + "/" + keys[name],
            json=dict(label=label, edits=True, revision=state["revision"]),
        ).json
    result = login(app, guest).get(SCHEDULE).json
    assert len({c["label"] for c in result["calendars"]}) == 3


def test_member_caption_collision(tmp_path, monkeypatch, page):
    from conftest import serve
    from playwright.sync_api import expect

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    manager = login(app, owner)
    server.access["blue"] = "write"
    state = manager.get(ENDPOINT + "?discover=1").json
    keys = {c["title"]: c["id"] for c in state["calendars"]}
    for name, label, member in [
        ("Green", "Family", "Alex · Sam"),
        ("Blue", "Family · Alex", "Sam"),
    ]:
        person = manager.post(
            "/api/members", json=dict(name=member, color="#224466")
        ).json[-1]
        state = manager.put(
            ENDPOINT + "/" + keys[name],
            json=dict(
                label=label, edits=True, member=person["id"], revision=state["revision"]
            ),
        ).json
    with serve(app) as url:
        page.goto(url)
        page.get_by_label("Household access code").fill(guest)
        page.get_by_text("Sign in", exact=True).click()
        page.locator("#create").click()
        options = page.locator("#destination option")
        expect(options).to_have_count(2)
        assert len(set(options.all_text_contents())) == 2


def test_new_editor_after_peer_signin(tmp_path, monkeypatch, page):
    from conftest import serve
    from playwright.sync_api import expect

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    with serve(app) as url:
        page.goto(url)
        page.get_by_label("Household access code").fill(guest)
        page.get_by_text("Sign in", exact=True).click()
        page.locator("#create").click()
        title = page.get_by_label("Event title")
        title.fill("Previous session")
        assert page.request.post(
            url + "/api/session", data={"code": guest}, headers={"X-PorchBoard": "1"}
        ).ok
        with page.expect_response("**/api/events?*"):
            page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(page.locator("dialog")).not_to_be_visible()
        page.locator("#create").click()
        expect(title).to_have_value("")
        title.fill("New session")
        with page.expect_response("**/api/settings"):
            page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(title).to_be_visible()
        expect(title).to_have_value("New session")


def test_mismatched_session_cannot_submit(tmp_path, monkeypatch):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    state = login(app, guest).get(SCHEDULE).json
    replacement = login(app, guest)
    server.calls.clear()
    for action, data in [
        (replacement.post, draft(state)),
        (replacement.put, change(state)),
        (replacement.delete, dict(change(state), confirm_delete=True)),
    ]:
        assert action(EVENTS, json=data).json["session_changed"]
    assert not server.calls


@pytest.mark.parametrize("observe", ["conflict", "report", "verification"])
def test_changed_create_cannot_be_replayed_after_delete(board, monkeypatch, observe):
    from pilot.ical import Resource

    server, client, state = board
    data = draft(state)

    def lost(url, method, *args):
        if server.mutations and method == "GET" and observe != "verification":
            raise TimeoutError
        result = server.exchange(url, method, *args)
        if method == "PUT":
            name = server.mutations[0][2]
            raw = server.files["green"][name][1]
            uid = Resource(raw, "", "", "", "UTC").uid
            server.files["green"][name] = entry(uid, "Updated elsewhere", v=9)
            raise TimeoutError
        return result

    monkeypatch.setattr(caldav, "exchange", lost)
    result = client.post(EVENTS, json=data)
    assert result.status_code == (409 if observe == "verification" else 503)
    monkeypatch.setattr(caldav, "exchange", server.exchange)
    if observe == "conflict":
        assert (
            client.post(EVENTS, json=data).json["current"]["title"]
            == "Updated elsewhere"
        )
    if observe == "report":
        assert len(client.get(SCHEDULE).json["events"]) == 5
    del server.files["green"][server.mutations[0][2]]
    assert client.post(EVENTS, json=data).status_code == 409
    assert len(server.mutations) == 1


@pytest.mark.parametrize("partial", [True, False])
def test_ambiguous_create_moved_before_retry(board, monkeypatch, partial):
    from pilot import household

    server, client, state = board
    data = draft(state)

    def lost(url, method, *args):
        if server.mutations and method == "GET":
            raise TimeoutError
        result = server.exchange(url, method, *args)
        if method == "PUT":
            raise TimeoutError
        return result

    monkeypatch.setattr(caldav, "exchange", lost)
    assert client.post(EVENTS, json=data).status_code == 503
    name = server.mutations[0][2]
    dest = "blue" if partial else "private"
    server.files[dest][name] = server.files["green"].pop(name)
    monkeypatch.setattr(caldav, "exchange", server.exchange)
    if partial:
        count = 0

        def interrupted(url, method, *args):
            nonlocal count
            if method == "REPORT" and url.endswith("/blue/"):
                count += 1
                if count == 2:
                    raise TimeoutError
            return server.exchange(url, method, *args)

        monkeypatch.setattr(caldav, "exchange", interrupted)
        result = client.get(SCHEDULE + "&today=2026-07-01").json
        assert count == 2 and all(e["title"] != data["title"] for e in result["events"])
        db = household.connect(client.application.config["DATABASE"])
        assert db.execute("SELECT confirmed FROM submissions").fetchone()[0] == 1
        db.close()
        del server.files[dest][name]
    response = client.post(EVENTS, json=data)
    assert (
        response.status_code == 409 and "Nothing was resent" in response.json["error"]
    )
    assert len(server.mutations) == 1
    assert not any("/private/" in url for _, url in server.calls)


@pytest.mark.parametrize(
    "failure", ["throttle", "storage", "incomplete", "deadline", "precheck", "connect"]
)
def test_not_sent_and_definitive_rejection_can_retry(board, monkeypatch, failure):
    from flask import abort, g

    from pilot import sharing, writes

    server, client, state = board
    data = draft(state)
    with monkeypatch.context() as patch:

        def reject(url, method, *args):
            if method == "PUT":
                if failure == "connect":
                    raise caldav.NotSent
                return (
                    {"throttle": 429, "storage": 507, "incomplete": 408}[failure],
                    {},
                    b"",
                )
            return server.exchange(url, method, *args)

        patch.setattr(caldav, "exchange", reject)
        if failure == "deadline":
            original_read = writes.read

            def expire(dav, *args):
                result = original_read(dav, *args)
                dav.deadline = 0
                return result

            patch.setattr(writes, "read", expire)
        if failure == "precheck":
            original_check = sharing.recheck

            def fail_check(*args, **kwargs):
                original_check(*args, **kwargs)
                if g.db.execute("SELECT dispatched FROM submissions").fetchone()[0]:
                    abort(409)

            patch.setattr(sharing, "recheck", fail_check)
        assert client.post(EVENTS, json=data).status_code == {
            "throttle": 429,
            "storage": 507,
            "precheck": 409,
        }.get(failure, 503)
    assert client.post(EVENTS, json=data).status_code == 201
    assert len(server.mutations) == 1


@pytest.mark.parametrize("deleting", [False, True])
def test_remote_reschedule_after_eviction(tmp_path, monkeypatch, deleting):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    first = login(app, guest)
    peer = login(app, owner)
    item = change(first.get(SCHEDULE).json)
    assert "two.ics" not in str(item)
    item.update(title="My draft", confirm_delete=True)
    server.files["green"]["two.ics"] = entry(
        "two", "August instead", "2026-08-14T11:00", v=3
    )
    assert len(peer.get(SCHEDULE).json["events"]) == 3
    action = first.delete if deleting else first.put
    assert action(EVENTS, json=dict(item, locator="invalid")).status_code == 409
    response = action(EVENTS, json=item)
    assert (
        response.status_code == 409
        and response.json["current"]["start"] == "2026-08-14T11:00:00"
    )
    assert not server.mutations


@pytest.mark.parametrize("deleting", [True, False])
def test_renamed_resource_comparison_only(board, deleting):
    server, client, state = board
    old = change(state)
    old.update(title="Draft", confirm_delete=True)
    del server.files["green"]["two.ics"]
    # ETags only identify versions at one URL.
    server.files["green"]["new.ics"] = entry("two", "Renamed", "2026-03-28T12:00", v=1)
    assert change(client.get(SCHEDULE).json, "Renamed")["resource"] != old["resource"]
    result = (client.delete if deleting else client.put)(EVENTS, json=old)
    assert result.status_code == 409
    assert result.json["current"]["title"] == "Renamed"
    assert not server.mutations


def test_long_uid_fits_submission_budget(board):
    server, client, state = board
    server.files["green"]["two.ics"] = entry("x" * 15000, "Move", v=2)
    item = change(client.get(SCHEDULE).json)
    assert len(item["locator"]) < 300
    data = {
        k: item[k]
        for k in (
            "resource",
            "source",
            "version",
            "uid",
            "session",
            "revision",
            "timezone",
            "locator",
            "all_day",
            "start",
            "end",
        )
    }
    assert client.put(EVENTS, json=dict(data, title="Long UID")).status_code == 200
    server.files["green"]["two.ics"] = entry("y" * 33000, "Move", v=3)
    large = change(client.get(SCHEDULE).json)
    assert large["reason"] and not large["editor"]


@pytest.mark.parametrize("deleting", [True, False])
def test_reserved_escape_rename_is_comparison_only(board, deleting):
    server, client, state = board
    files = server.files["green"]
    files["a+b.ics"] = files.pop("two.ics")
    old = change(client.get(SCHEDULE).json)
    old.update(title="My draft", confirm_delete=True)
    del files["a+b.ics"]
    files["a%2Bb.ics"] = entry("two", "Replacement")
    fresh = change(client.get(SCHEDULE).json, "Replacement")
    assert fresh["version"] == old["version"] and fresh["resource"] != old["resource"]
    action = client.delete if deleting else client.put
    result = action(EVENTS, json=old)
    assert (
        result.status_code == 409 and result.json["current"]["title"] == "Replacement"
    )
    assert action(EVENTS, json=dict(old, resource=fresh["resource"])).status_code == 409
    assert not server.mutations


def test_renamed_outside_range(board):
    server, client, state = board
    old = change(state)
    files = server.files["green"]
    del files["two.ics"]
    files["other.ics"] = entry("two", "New day", "2026-04-01T09:30", 2)
    assert len(client.get(SCHEDULE).json["events"]) == 3
    result = client.put(EVENTS, json=old)
    assert result.status_code == 409 and result.json["current"]["title"] == "New day"
    assert not server.mutations


def test_ambiguous_weekly_create_changed_to_floating(tmp_path, monkeypatch):
    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    manager = login(app, owner)
    assert (
        manager.put("/api/settings", json=dict(timezone="America/New_York")).status_code
        == 200
    )
    client = login(app, guest)
    data = draft(client.get(SCHEDULE).json)
    data["weekly"] = True

    def lost(url, method, *args):
        if server.mutations and method == "GET":
            raise TimeoutError
        result = server.exchange(url, method, *args)
        if method == "PUT":
            raise TimeoutError
        return result

    monkeypatch.setattr(caldav, "exchange", lost)
    assert client.post(EVENTS, json=data).status_code == 503
    monkeypatch.setattr(caldav, "exchange", server.exchange)
    key = server.mutations[0][2]
    _, raw = server.files["green"][key]
    assert b";TZID=America/New_York" in raw
    server.files["green"][key] = '"4"', raw.replace(b";TZID=America/New_York", b"")
    result = client.post(EVENTS, json=data)
    assert (
        result.status_code == 409
        and result.json["current"]["time_basis"] == ["Floating time"] * 2
    )
    assert len(server.mutations) == 1


def test_browser_compares_floating_to_zoned_series(tmp_path, monkeypatch, page):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from conftest import serve
    from playwright.sync_api import expect

    from pilot.ical import new_event

    server, app, owner, guest = household_calendar(tmp_path, monkeypatch)
    manager = login(app, owner)
    zone = "America/New_York"
    assert manager.put("/api/settings", json=dict(timezone=zone)).status_code == 200

    def weekly(tz):
        return new_event(
            "two",
            "Workshop",
            datetime(2026, 3, 30, 10, tzinfo=tz),
            datetime(2026, 3, 30, 11, tzinfo=tz),
            True,
        )

    server.files["green"]["two.ics"] = '"1"', weekly(None)
    with serve(app) as url:
        page.clock.set_fixed_time("2026-03-30T12:00:00Z")
        page.goto(url)
        page.get_by_label("Household access code").fill(guest)
        page.get_by_text("Sign in", exact=True).click()
        page.locator(".event").filter(has_text="Workshop").first.click()
        server.files["green"]["two.ics"] = '"2"', weekly(ZoneInfo(zone))
        page.locator("dialog .primary").click()
        expect(page.locator("#comparison")).to_contain_text("Saved as America/New_York")
        expect(page.locator("#scope")).to_contain_text(
            "Originally saved as Floating time"
        )
        assert not server.mutations
