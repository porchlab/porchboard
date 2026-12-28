from concurrent.futures import ThreadPoolExecutor

from conftest import serve
from playwright.sync_api import expect

from pilot import create_app, household


def login(app, code):
    client = app.test_client()
    client.environ_base["HTTP_X_PORCHBOARD"] = "1"
    assert client.post("/api/session", json={"code": code}).status_code == 200
    return client


def denied(client):
    db = household.connect(client.application.config["DATABASE"])
    before = db.execute("SELECT timezone FROM settings").fetchone()[0]
    client.environ_base["HTTP_X_PORCHBOARD"] = "1"
    assert (
        client.put("/api/settings", json={"timezone": "America/Chicago"}).status_code
        == 401
    )
    assert db.execute("SELECT timezone FROM settings").fetchone()[0] == before
    db.close()
    for url in ("members", "settings", "events", "connection"):
        assert client.get("/api/" + url).status_code == 401
        assert client.post("/api/" + url, json={}).status_code == 401


def test_concurrent_setup(tmp_path):
    with ThreadPoolExecutor(4) as pool:
        paths = list(pool.map(household.provision, [tmp_path] * 4))
    db = household.connect(paths[0])
    assert db.execute("PRAGMA user_version").fetchone()[0] == len(household.MIGRATIONS)
    assert db.execute("SELECT count(*) FROM settings").fetchone()[0] == 1
    db.close()


def test_retried_member(tmp_path):
    app = create_app(directory=tmp_path)
    db = household.connect(app.config["DATABASE"])
    client = login(app, household.invite(db, "owner", "manager"))
    data = {"name": "River", "color": "#123456", "submission": "a" * 36}
    for _ in range(2):
        assert len(client.post("/api/members", json=data).json) == 1
    data["submission"] = "b" * 36
    assert len(client.post("/api/members", json=data).json) == 2
    data["name"] = "Other"
    assert client.post("/api/members", json=data).status_code == 409
    db.close()


def test_access(tmp_path):
    app = create_app(directory=tmp_path)
    db = household.connect(app.config["DATABASE"])
    code = household.invite(db, "a", "manager")
    guest = household.invite(db, "b", "member")
    denied(app.test_client())
    assert (
        app.test_client().post("/api/session", json={"code": code}).status_code == 403
    )
    first, second = login(app, code), login(app, guest)
    assert first.get("/api/members").json == []
    assert second.get("/api/connection").status_code == 403
    assert (
        second.put("/api/settings", json={"timezone": "Asia/Tokyo"}).status_code == 403
    )
    assert second.post("/api/members", json={}).status_code == 403
    assert first.put("/api/settings", json={"timezone": "unknown"}).status_code == 400
    assert (
        first.put("/api/settings", json={"timezone": "Asia/Tokyo"}).status_code == 200
    )
    assert (
        first.post(
            "/api/members", json={"name": "River", "color": "#134b39"}
        ).status_code
        == 200
    )
    for client in (second, login(create_app(directory=tmp_path), guest)):
        assert client.get("/api/settings").json["timezone"] == "Asia/Tokyo"
        assert client.get("/api/members").json == [
            {"id": 1, "name": "River", "color": "#134b39"}
        ]
    household.revoke(db, "b")
    denied(second)
    assert second.post("/api/session", json={"code": guest}).status_code == 401
    assert first.delete("/api/session").status_code == 200
    denied(first)
    third = login(app, code)
    with db:
        db.execute("UPDATE sessions SET expires=0")
    denied(third)
    db.close()


def test_https(tmp_path):
    app = create_app(directory=tmp_path, secure=True)
    db = household.connect(app.config["DATABASE"])
    code = household.invite(db, "secure", "manager")
    client = app.test_client()
    result = client.post(
        "/api/session",
        base_url="https://localhost",
        headers={"X-PorchBoard": "1"},
        json={"code": code},
    )
    assert "__Host-porch=" in result.headers["Set-Cookie"]
    assert all(
        flag in result.headers["Set-Cookie"]
        for flag in ("Secure", "HttpOnly", "SameSite=Strict")
    )
    assert (
        client.put(
            "/api/settings",
            base_url="https://localhost",
            headers={"X-PorchBoard": "1"},
            json={"timezone": "posix/Europe/London"},
        ).status_code
        == 400
    )
    db.close()


def test_unavailable_and_restored(page, tmp_path):
    app = create_app(directory=tmp_path)
    db = household.connect(app.config["DATABASE"])
    with serve(app) as url:
        page.goto(url)
        page.get_by_label("Household access code").fill(
            household.invite(db, "test", "manager")
        )
        page.route("**/api/members", lambda r: r.abort())
        page.get_by_text("Sign in", exact=True).click()
        page.get_by_role("button", name="Sign out", exact=True).wait_for()
        page.unroute("**/api/members")
        page.get_by_text("Verify session", exact=True).click()
        expect(page.locator("main")).to_be_visible()
        page.evaluate(
            "window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}))"
        )
        expect(page.locator("main")).not_to_be_visible()
        household.revoke(db, "test")
        page.evaluate(
            "window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))"
        )
        expect(page.locator("#signin")).to_be_visible()
    db.close()


def test_rejected_code_with_shared_cookie(page, tmp_path):
    app = create_app(directory=tmp_path)
    db = household.connect(app.config["DATABASE"])
    with serve(app) as url:
        peer = page.context.new_page()
        peer.goto(url)
        peer.get_by_label("Household access code").wait_for()
        page.goto(url)
        page.get_by_label("Household access code").fill(
            household.invite(db, "one", "manager")
        )
        page.get_by_text("Sign in", exact=True).click()
        expect(page.locator("main")).to_be_visible()
        peer.get_by_label("Household access code").fill("invalid")
        peer.get_by_text("Sign in", exact=True).click()
        expect(peer.locator("#status")).to_contain_text("Another session is active")
        expect(peer.locator("main")).not_to_be_visible()
        household.revoke(db, "one")
        peer.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(peer.locator("#signin")).to_be_visible()
        expect(peer.locator("main")).not_to_be_visible()
        peer.close()
    db.close()


def test_expired_session(page, tmp_path):
    app = create_app(directory=tmp_path)
    db = household.connect(app.config["DATABASE"])
    with serve(app) as url:
        page.clock.install()
        page.goto(url)
        page.get_by_label("Household access code").fill(
            household.invite(db, "temp", "manager")
        )
        page.get_by_text("Sign in", exact=True).click()
        page.get_by_role("button", name="Sign out", exact=True).wait_for()
        page.clock.fast_forward(8 * 86400000)
        expect(page.locator("#signin")).to_be_visible()
    db.close()


def test_sign_in(page, tmp_path):
    app = create_app(directory=tmp_path)
    db = household.connect(app.config["DATABASE"])
    code = household.invite(db, "owner", "manager")
    with serve(app) as url:
        page.goto(url)
        page.get_by_label("Household access code").fill(code)
        page.get_by_text("Sign in", exact=True).click()
        page.get_by_text("No calendars shared", exact=False).wait_for()
        page.get_by_text("Household settings", exact=True).click()
        page.get_by_label("Member name").fill("Private example")
        page.locator("#member").evaluate(
            "f => { f.requestSubmit(); f.requestSubmit() }"
        )
        expect(page.locator("#members")).to_contain_text("Private example")
        page.get_by_label("Member name").fill("Draft")
        other = login(app, code)
        other.put("/api/settings", json={"timezone": "Asia/Tokyo"})
        other.post(
            "/api/members", json={"name": "Changed elsewhere", "color": "#123456"}
        )
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(page.locator("#members")).to_contain_text("Changed elsewhere")
        expect(page.locator("#source")).to_contain_text("Asia/Tokyo")
        expect(page.get_by_label("Member name")).to_have_value("Draft")
        expect(page.get_by_label("Time zone", exact=True)).to_have_value("Asia/Tokyo")
        peer = page.context.new_page()
        peer.clock.install()
        peer.goto(url)
        expect(peer.locator("#members")).to_contain_text("Private example")
        expect(peer.locator("#members i").last).to_have_css(
            "background-color", "rgb(18, 52, 86)"
        )
        assert len(other.get("/api/members").json) == 2
        peer.clock.fast_forward(121000)
        expect(peer.get_by_text("Session unverified", exact=False)).to_be_visible()
        peer.get_by_text("Verify session").click()
        expect(peer.locator("#members")).to_contain_text("Private example")
        page.get_by_role("button", name="Sign out", exact=True).click()
        expect(peer.locator("#signin")).to_be_visible()
        expect(peer.locator("#members")).to_be_empty()
        peer.close()
        page.get_by_text("Sign in", exact=True).wait_for()
        expect(page.locator("body")).not_to_contain_text("Private example")
        assert not page.context.cookies()
    db.close()
