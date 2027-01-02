import pytest
from conftest import serve
from fake_dav import ACCOUNT, ENDPOINT, LOGIN, PASSWORD, SCHEDULE, setup, share
from playwright.sync_api import expect
from test_access import login

from pilot import create_app, household


def test_connect_and_manage(tmp_path, monkeypatch, caplog):
    server, app, owner, guest = setup(tmp_path, monkeypatch)
    client = login(app, owner)
    member = login(app, guest)
    assert client.get(ENDPOINT).json["connected"] is False
    assert (
        client.post(
            ENDPOINT, json=dict(account=ACCOUNT, app_password="wrong")
        ).status_code
        == 400
    )
    assert not server.calls
    response = client.post(ENDPOINT, json=LOGIN)
    assert (
        PASSWORD not in response.text
        and ACCOUNT not in response.text
        and "icloud.com" not in response.text
    )
    state = response.json
    assert state["connected"] and not state["shared"]
    assert {c["title"]: c["writable"] for c in state["calendars"]} == dict(
        Green=True, Blue=False, Grey=False, Private=True
    )
    assert member.get(SCHEDULE).json["calendars"] == []
    for color in ("Blue", "Grey"):
        assert share(client, state, color, "Blocked", True).status_code == 403
    assert member.get(ENDPOINT + "?discover=1").status_code == 403
    assert member.post(ENDPOINT, json=LOGIN).status_code == 403
    assert share(member, state, "Green", "Events", True).status_code == 403
    assert member.delete(ENDPOINT, json={}).status_code == 403
    shared = share(client, state, "Green", "Garden", True).json
    key = shared["shared"][0]["id"]
    assert share(client, state, "Green", "Stale").status_code == 409
    (visible,) = member.get(SCHEDULE).json["calendars"]
    assert (visible["id"], visible["label"]) == (key, "Garden") and visible["editable"]
    assert (tmp_path / "provider.key").stat().st_mode & 0o777 == 0o600
    raw = (tmp_path / "household.sqlite").read_bytes()
    assert PASSWORD.encode() not in raw and ACCOUNT.encode() not in raw
    server.names["green"] = "Renamed"
    server.access["green"] = "read"
    app = create_app(directory=tmp_path)
    client = login(app, owner)
    current = client.get(ENDPOINT + "?discover=1").json
    renamed = next(c for c in current["calendars"] if c["title"] == "Renamed")
    assert renamed["id"] == key and not renamed["editable"]
    assert share(client, current, "Renamed", "Bad", True).status_code == 403
    server.password = "fake-" * 3 + "only"
    failed = client.get(ENDPOINT + "?discover=1")
    assert failed.status_code == 424 and PASSWORD not in failed.text
    assert client.get(ENDPOINT).json["shared"] == shared["shared"]
    data = dict(
        account=ACCOUNT,
        app_password=server.password,
        revision=client.get(ENDPOINT).json["revision"],
    )
    server.principal = "/other/"
    assert client.post(ENDPOINT, json=data).status_code == 409
    server.principal = "/123/principal/"
    again = client.post(ENDPOINT, json=data).json
    assert again["shared"] == shared["shared"]
    server.password = "revoked"
    calls = len(server.calls)
    empty = client.delete(
        ENDPOINT + "/" + key, json=dict(revision=again["revision"])
    ).json
    assert not empty["shared"] and len(server.calls) == calls
    assert member.get(SCHEDULE).json["calendars"] == []
    assert not client.delete(ENDPOINT, json=dict(revision=empty["revision"])).json[
        "connected"
    ]
    db = household.connect(app.config["DATABASE"])
    assert not db.execute("SELECT * FROM provider").fetchall()
    db.close()
    assert all(
        secret not in caplog.text
        for secret in (ACCOUNT, PASSWORD, data["app_password"])
    )


@pytest.mark.parametrize(
    "redirect",
    [
        "http://caldav.icloud.com/",
        "https://caldav.icloud.com:8443/",
        "https://caldav.icloud.com.example.invalid/",
        "https://evil@caldav.icloud.com/",
        "//example.invalid/path",
    ],
)
def test_transport_boundary(tmp_path, monkeypatch, redirect):
    server, app, owner, _ = setup(tmp_path, monkeypatch)
    server.redirect = redirect
    assert login(app, owner).post(ENDPOINT, json=LOGIN).status_code == 503
    assert len(server.calls) == 1


def test_browser_sharing(tmp_path, monkeypatch, page):
    server, app, owner, _ = setup(tmp_path, monkeypatch)
    server.names["grey"] = "A" * 79 + "🌙"
    with serve(app) as url:
        page.goto(url)
        page.get_by_label("Household access code").fill(owner)
        page.get_by_text("Sign in", exact=True).click()
        page.locator("summary").click()
        # Discovery makes the panel inert until the initial account check finishes.
        expect(page.locator("#connectButton")).to_be_enabled()
        page.locator("#appleId").fill(ACCOUNT)
        page.locator("#appPassword").fill(PASSWORD)
        page.locator("#connectButton").click()
        expect(page.locator("#providerStatus")).to_contain_text("0 shared")
        expect(page.locator("#appPassword")).to_have_value("")
        assert (
            page.evaluate("JSON.stringify([localStorage,sessionStorage])") == "[{},{}]"
        )
        expect(
            page.locator("#choices form")
            .filter(has_text="🌙")
            .get_by_label("Household display name")
        ).to_have_value(server.names["grey"])
        row = page.locator("#choices form").filter(has_text="Green")
        row.get_by_label("Household display name").fill("Garden")
        row.get_by_label("Allow household edits").check()
        row.get_by_text("Share calendar").click()
        expect(page.locator("#providerStatus")).to_contain_text("1 shared")
        expect(
            page.locator("#choices form")
            .filter(has_text="Blue")
            .get_by_label("Allow household edits")
        ).to_be_disabled()
        server.names["private"] = "Gréen   Team"
        server.names["green"] = "Gre\u0301en Team"
        page.locator("#discover").click()
        duplicates = page.locator("#choices form strong").filter(has_text="Team")
        expect(duplicates).to_have_count(2)
        assert len(set(duplicates.all_text_contents())) == 2
        expect(
            page.locator("#choices form").filter(has_text="Same name.")
        ).to_have_count(2)
        page.locator("#signout").click()
        expect(page.locator("#choices")).to_be_empty()
        assert "Private" not in page.locator("#choices").text_content()


def test_disconnect_removes_shares_even_when_key_is_unavailable(tmp_path, monkeypatch):
    server, app, owner, guest = setup(tmp_path, monkeypatch)
    client = login(app, owner)
    assert client.head(ENDPOINT, json=LOGIN).status_code == 200 and not server.calls
    state = client.post(ENDPOINT, json=LOGIN).json
    shared = share(client, state, "Blue", "Archive").json
    (tmp_path / "provider.key").unlink()
    assert client.get(ENDPOINT + "?discover=1").status_code == 424
    assert (
        client.delete(ENDPOINT, json={"revision": shared["revision"]}).status_code
        == 200
    )
    assert not login(app, guest).get(SCHEDULE).json["calendars"]
    assert not client.post(ENDPOINT, json=LOGIN).json["shared"]


def test_live_access_and_default_tls_port(tmp_path, monkeypatch):
    server, app, owner, guest = setup(tmp_path, monkeypatch)
    server.redirect = "https://p12-caldav.icloud.com:443/root/"
    client = login(app, owner)
    state = client.post(ENDPOINT, json=LOGIN).json
    selected = share(client, state, "Green", "Garden").json
    member = login(app, guest)
    assert member.get(SCHEDULE).json["calendars"]
    server.access["green"] = "denied"
    assert not member.get(SCHEDULE).json["calendars"]
    del server.access["green"]
    assert not member.get(SCHEDULE).json["calendars"]
    assert client.get(ENDPOINT).json["shared"] == selected["shared"]


def test_email_change_same_account(tmp_path, monkeypatch):
    server, app, owner, _ = setup(tmp_path, monkeypatch)
    client = login(app, owner)
    state = client.post(ENDPOINT, json=LOGIN).json
    shared = share(client, state, "Green", "Garden", True).json
    server.account = "new@example.invalid"
    data = dict(LOGIN, account=server.account, revision=shared["revision"])
    assert client.post(ENDPOINT, json=data).json["shared"] == shared["shared"]


def test_recover_when_schedule_is_unreachable(tmp_path, monkeypatch, page):
    _, app, owner, _ = setup(tmp_path, monkeypatch)
    client = login(app, owner)
    state = client.post(ENDPOINT, json=LOGIN).json
    share(client, state, "Green", "Garden", True)
    with serve(app) as url:
        page.route("**/api/events?*", lambda r: r.abort())
        page.goto(url)
        page.get_by_label("Household access code").fill(owner)
        page.get_by_text("Sign in", exact=True).click()
        expect(page.locator("#setup")).to_contain_text("unavailable")
        page.locator("summary").click()
        page.get_by_text("Stop sharing").click()
        expect(page.locator("#providerStatus")).to_contain_text("0 shared")


def test_session_change_clears_manager_data_before_schedule(
    tmp_path, monkeypatch, page
):
    _, app, owner, guest = setup(tmp_path, monkeypatch)
    client = login(app, owner)
    state = client.post(ENDPOINT, json=LOGIN).json
    assert share(client, state, "Green", "\ud800").status_code == 400
    with serve(app) as url:
        page.goto(url)
        page.get_by_label("Household access code").fill(owner)
        page.get_by_text("Sign in", exact=True).click()
        page.locator("summary").click()
        page.locator("#discover").click()
        expect(page.locator("#choices")).to_contain_text("Private")
        page.locator("#appPassword").fill(PASSWORD)
        pending = []
        page.route("**/api/events?*", lambda r: pending.append(r), times=1)
        page.context.request.post(
            url + "/api/session", data={"code": guest}, headers={"X-PorchBoard": "1"}
        )
        with page.expect_request("**/api/events?*"):
            page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(page.locator("#manage")).to_be_hidden()
        expect(page.locator("#choices")).to_be_empty()
        expect(page.locator("#appPassword")).to_have_value("")
        pending.pop().continue_()
        expect(page.locator("#role")).to_have_text("member")


def test_foreground_while_schedule_is_stalled(tmp_path, monkeypatch, page):
    _, app, owner, guest = setup(tmp_path, monkeypatch)
    login(app, owner).post(ENDPOINT, json=LOGIN)
    with serve(app) as url:
        page.goto(url)
        page.get_by_label("Household access code").fill(owner)
        page.get_by_text("Sign in", exact=True).click()
        page.locator("summary").click()
        page.locator("#discover").click()
        expect(page.locator("#choices")).to_contain_text("Private")
        page.locator("#appPassword").fill(PASSWORD)
        pending = []
        page.route("**/api/events?*", lambda r: pending.append(r), times=1)
        with page.expect_request("**/api/events?*"):
            page.locator("#next").click()
        page.context.request.post(
            url + "/api/session", data={"code": guest}, headers={"X-PorchBoard": "1"}
        )
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(page.locator("#manage")).to_be_hidden()
        expect(page.locator("#choices")).to_be_empty()
        expect(page.locator("#appPassword")).to_have_value("")
        pending.pop().continue_()
        expect(page.locator("#role")).to_have_text("member")


def test_foreground_pending_verification(tmp_path, monkeypatch, page):
    _, app, owner, _ = setup(tmp_path, monkeypatch)
    login(app, owner).post(ENDPOINT, json=LOGIN)
    with serve(app) as url:
        page.goto(url)
        page.get_by_label("Household access code").fill(owner)
        page.get_by_text("Sign in", exact=True).click()
        page.locator("summary").click()
        page.locator("#discover").click()
        expect(page.locator("#choices")).to_contain_text("Private")
        page.locator("#appPassword").fill(PASSWORD)
        pending = []
        page.route("**/api/settings", lambda r: pending.append(r), times=1)
        with page.expect_request("**/api/settings"):
            page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(page.locator("#manage")).to_be_hidden()
        expect(page.locator("#choices")).to_be_empty()
        expect(page.locator("#appPassword")).to_have_value("")
        pending.pop().continue_()
        expect(page.locator("#manage")).to_be_visible()
        expect(page.locator("#choices")).to_be_empty()


@pytest.mark.parametrize("action", ["#checkSharing", "#zone button", "#member button"])
def test_denied_manager_call_clears_draft(tmp_path, monkeypatch, page, action):
    _, app, owner, guest = setup(tmp_path, monkeypatch)
    login(app, owner).post(ENDPOINT, json=LOGIN)
    with serve(app) as url:
        page.goto(url)
        page.get_by_label("Household access code").fill(owner)
        page.get_by_text("Sign in", exact=True).click()
        page.locator("summary").click()
        page.locator("#discover").click()
        expect(page.locator("#choices")).to_contain_text("Private")
        page.locator("#appPassword").fill(PASSWORD)
        page.context.request.post(
            url + "/api/session", data={"code": guest}, headers={"X-PorchBoard": "1"}
        )
        page.locator("#member input[name=name]").fill("Taylor")
        page.locator(action).click()
        expect(page.locator("#manage")).to_be_hidden()
        expect(page.locator("#choices")).to_be_empty()
        expect(page.locator("#appPassword")).to_have_value("")
        expect(page.locator("#role")).to_have_text("member")


def test_duplicate_saved_names_during_outage(tmp_path, monkeypatch, page):
    server, app, owner, _ = setup(tmp_path, monkeypatch)
    client = login(app, owner)
    state = client.post(ENDPOINT, json=LOGIN).json
    first = share(client, state, "Green", "Home").json
    second = share(client, first, "Blue", "Home").json
    server.password = "revoked"
    with serve(app) as url:
        page.goto(url)
        page.get_by_label("Household access code").fill(owner)
        page.get_by_text("Sign in", exact=True).click()
        page.locator("summary").click()
        rows = page.locator("#choices p")
        expect(rows).to_have_count(2)
        assert len(set(rows.all_text_contents())) == 2
        for item in second["shared"]:
            expect(
                page.get_by_role(
                    "button", name="Stop sharing Home · " + item["id"][:10]
                )
            ).to_be_visible()
        page.locator("#appleId").fill(ACCOUNT)
        page.locator("#appPassword").fill(PASSWORD)
        page.once("dialog", lambda confirm: confirm.accept())
        page.locator("#disconnect").click()
        expect(page.locator("#providerStatus")).to_contain_text("No account connected")
        expect(page.locator("#appleId")).to_have_value("")
        expect(page.locator("#appPassword")).to_have_value("")
        expect(page.locator("#choices")).to_be_empty()


def test_remote_disconnect_resets_credentials(tmp_path, monkeypatch, page):
    _, app, owner, _ = setup(tmp_path, monkeypatch)
    other = login(app, owner)
    state = other.post(ENDPOINT, json=LOGIN).json
    with serve(app) as url:
        page.goto(url)
        page.get_by_label("Household access code").fill(owner)
        page.get_by_text("Sign in", exact=True).click()
        page.locator("summary").click()
        expect(page.locator("#disconnect")).to_be_visible()
        page.locator("#appleId").fill(ACCOUNT)
        page.locator("#appPassword").fill(PASSWORD)
        other.delete(ENDPOINT, json=dict(revision=state["revision"]))
        page.locator("#checkSharing").click()
        expect(page.locator("#providerStatus")).to_contain_text("No account connected")
        expect(page.locator("#appleId")).to_have_value("")
        expect(page.locator("#appPassword")).to_have_value("")
