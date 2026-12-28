import os
from pathlib import Path

from conftest import serve
from playwright.sync_api import expect

from pilot import create_app


def test_demo(page):
    traffic = []
    url = os.environ.get("DEMO_URL", Path("demo/index.html").resolve().as_uri())
    url = page.evaluate("url => new URL(url).href", url)
    page.on(
        "request",
        lambda req: traffic.append((req.resource_type, req.url.split("#")[0])),
    )
    page.on("websocket", lambda socket: traffic.append(("websocket", socket.url)))
    page.goto(url)
    page.get_by_role("button", name="Calendar", exact=True).first.click()
    page.get_by_role("button", name="Agenda", exact=True).click()
    page.get_by_role("button", name="Add event", exact=True).click()
    page.get_by_label("Event title").fill("Fictional picnic")
    page.locator(
        "dialog button[type=submit], [role=dialog] button[type=submit]"
    ).click()
    page.get_by_text("Fictional picnic").first.wait_for()
    page.reload()
    page.get_by_role("button", name="Calendar", exact=True).first.click()
    page.get_by_role("button", name="Agenda", exact=True).click()
    page.get_by_text("Fictional picnic").first.wait_for()
    page.get_by_label("Settings", exact=True).first.click()
    page.get_by_text("Reset demo", exact=True).click()
    page.get_by_text("Restore sample data").click()
    page.get_by_role("button", name="Calendar", exact=True).first.click()
    page.get_by_role("button", name="Agenda", exact=True).click()
    expect(page.get_by_text("Fictional picnic")).to_have_count(0)
    page.goto(page.url.split("#")[0] + "#preview")
    page.get_by_label("Exit preview").wait_for()
    page.frame_locator("iframe").locator(".board").wait_for()
    assert set(traffic) <= {("document", url), ("document", url + "?orientation=auto")}


def test_fixture(page):
    with serve(create_app(fictional=True)) as url:
        page.goto(url)
        page.get_by_text("Fictional test data", exact=False).wait_for()
        page.get_by_text("Observatory visit", exact=False).wait_for()
        page.get_by_text("Add event").click()
        page.get_by_label("Event title").fill("Practice")
        page.locator("dialog form").evaluate(
            "(f) => { f.requestSubmit(); f.requestSubmit() }"
        )
        page.get_by_text("Practice", exact=False).wait_for()
        expect(page.get_by_text("Reset demo")).to_have_count(0)
        expect(page.locator(".event").first).to_contain_text("Practice")
        page.route("**/api/**", lambda r: r.abort())
        page.locator("#today").click()
        page.get_by_text("Household server unavailable", exact=False).wait_for()
        expect(page.locator(".event")).to_have_count(0)


def test_pending_navigation(page):
    with serve(create_app(fictional=True)) as url:
        page.goto(url)
        page.get_by_text("Add event").wait_for()
        page.evaluate(
            "document.querySelector('#next').click(); window.blocked=document.querySelector('#create').disabled"
        )
        assert page.evaluate("window.blocked")
        expect(page.locator("#create")).to_be_enabled()


def test_sign_out_on_save(page):
    with serve(create_app(fictional=True)) as url:
        page.goto(url)
        page.get_by_text("Add event").click()
        page.get_by_label("Event title").fill("Sample")
        page.route("**/api/events", lambda r: r.fulfill(status=401))
        page.get_by_text("Save", exact=True).click()
        page.get_by_text("Signed out", exact=False).wait_for()
        expect(page.locator("dialog")).not_to_be_visible()
        expect(page.locator(".event")).to_have_count(0)


def test_normal_and_offline(page, tmp_path):
    app = create_app(directory=tmp_path)
    assert app.test_client().get("/api/events").status_code == 401
    with serve(app) as url:
        page.goto(url)
        page.get_by_text("Signed out", exact=False).wait_for()
        page.route("**/api/**", lambda route: route.abort())
        page.reload()
        page.get_by_text("Household server unavailable", exact=False).wait_for()
        expect(page.locator("body")).not_to_contain_text("River")
        expect(page.locator(".event")).to_have_count(0)


def test_fixture_ranges():
    client = create_app(fictional=True).test_client()
    assert client.get("/api/events").status_code == 400
    assert (
        client.post(
            "/api/events",
            json=dict(
                title="Short", start="2000-02-10T22:00", end="2000-02-10T22:00:10"
            ),
        ).status_code
        == 400
    )
    assert client.get("/api/events?start=2020-01-01&end=2021-01-01").status_code == 400
    assert (
        client.post(
            "/api/events",
            json=dict(
                title="Overnight", start="2000-02-10T22:00", end="2000-02-11T01:00"
            ),
        ).status_code
        == 201
    )
    assert (
        len(client.get("/api/events?start=2000-02-11&end=2000-02-12").json["events"])
        == 1
    )
    assert not client.get("/api/events?start=2000-02-12&end=2000-02-13").json["events"]
