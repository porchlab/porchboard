"""Exercise a disposable private deployment against an in-memory CalDAV provider."""

import json
import os
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from conftest import serve
from cryptography.fernet import Fernet, InvalidToken
from fake_dav import ENDPOINT, LOGIN, PASSWORD, SCHEDULE
from playwright.sync_api import expect
from test_access import login
from test_sync import entry, household_calendar
from test_writes import draft

from pilot import caldav, create_app, household, recovery


@pytest.fixture
def household_store(tmp_path, monkeypatch):
    folders = [tmp_path / name for name in ["live", "keys", "copies", "restored"]]
    for folder in folders:
        folder.mkdir(mode=0o700)
    data, keys, copies, restored = folders
    server, app, owner, guest = household_calendar(data, monkeypatch)
    key = keys / "backup.key"
    recovery.publish(key, Fernet.generate_key())
    return server, app, owner, guest, data, key, copies, restored


def test_encrypted_configuration_and_restore(household_store):
    server, app, owner, guest, data, key, copies, restored = household_store
    manager = login(app, owner)
    zone = "America/Chicago"
    manager.put("/api/settings", json={"timezone": zone})
    before = manager.get(SCHEDULE).json
    original = draft(before)
    # Simulate a receipt without sending anything to the provider.
    with closing(household.connect(app.config["DATABASE"])) as db, db:
        db.execute(
            "INSERT INTO submissions(id, source, uid, dispatched) VALUES(?,?,?,1)",
            (
                original["submission"],
                original["source"],
                "pending",
            ),
        )
    saved = recovery.backup(data, key, copies)
    assert saved.stat().st_mode & 0o077 == 0
    assert b"Outdoors" not in saved.read_bytes()
    raw = Fernet(key.read_bytes()).decrypt(saved.read_bytes())
    assert set(json.loads(raw)["tables"]) == {
        "settings",
        "access",
        "members",
        "provider",
        "shared",
    }
    for forbidden in (
        PASSWORD,
        LOGIN["account"],
        owner,
        guest,
        household.digest(owner),
        "Walk",
        "Move",
        ".ics",
        "pending",
        original["submission"],
    ):
        assert forbidden.encode() not in raw
    server.calls.clear()
    recovery.restore(restored, key, saved)
    assert not (restored / "provider.key").exists()
    fresh = create_app(directory=restored)
    with closing(household.connect(fresh.config["DATABASE"])) as db:
        assert household.recovering(db)
        for table in (
            "resources",
            "coverage",
            "occurrences",
            "submissions",
            "sessions",
        ):
            assert not db.execute(f"SELECT * FROM {table}").fetchall()
    with pytest.raises(caldav.Reconnect):
        recovery.enable_writes(restored)
    for code in [owner, guest]:
        assert (
            fresh.test_client()
            .post("/api/session", json={"code": code}, headers={"X-PorchBoard": "1"})
            .status_code
            == 401
        )
    with pytest.raises(ValueError):
        recovery.reissue(restored, "guest", "manager")
    admin = login(fresh, recovery.reissue(restored, "owner", "manager"))
    new_guest = recovery.reissue(restored, "guest", "member")
    member = login(fresh, new_guest)
    assert member.get(ENDPOINT).status_code == 403
    assert member.get("/api/settings").json["timezone"] == zone
    assert member.get("/api/members").json == manager.get("/api/members").json
    previous = manager.get(ENDPOINT).json
    current = admin.get(ENDPOINT).json
    assert previous["shared"] == current["shared"]
    assert not server.calls
    del server.files["green"]["one.ics"]
    now = datetime.now(ZoneInfo(zone)) + timedelta(days=1)
    server.files["green"]["new.ics"] = entry(
        "new", "Fresh appointment", now.strftime("%Y-%m-%dT14:00")
    )
    assert (
        admin.post(
            ENDPOINT, json={**LOGIN, "revision": current["revision"]}
        ).status_code
        == 200
    )
    app = create_app(directory=restored)
    user = login(app, new_guest)
    state = user.get(SCHEDULE).json
    assert user.get("/api/settings").json["recovering"]
    assert len(state["calendars"]) == 2 and not any(
        c["editable"] for c in state["calendars"]
    )
    assert all(not item["editor"] for item in state["events"])
    for action in [user.post, user.put, user.delete]:
        assert action("/api/events", json=original).status_code == 403
    server.failures["blue"] = "partial"
    with pytest.raises(ValueError):
        recovery.enable_writes(restored)
    server.failures.clear()
    server.access["green"] = "read"
    with pytest.raises(ValueError):
        recovery.enable_writes(restored)
    server.access["green"] = "write"
    assert user.get("/api/settings").json["recovering"]
    server.queries.clear()
    recovery.enable_writes(restored)
    assert {q[0] for q in server.queries} == {"green", "blue"}
    with closing(household.connect(app.config["DATABASE"])) as db:
        assert not household.recovering(db)
        assert db.execute(
            "SELECT 1 FROM occurrences WHERE entry LIKE '%Fresh appointment%'"
        ).fetchone()
    assert not user.get("/api/settings").json["recovering"]
    assert user.post("/api/events", json=original).status_code == 409
    result = user.get(SCHEDULE).json
    assert any(c["editable"] for c in result["calendars"])
    assert not any(
        e["calendar"] == "Outdoors" and e["title"] == "Walk" for e in result["events"]
    )
    assert not server.mutations and {method for method, _ in server.calls} <= {
        "PROPFIND",
        "REPORT",
    }


def test_reject_bad_backup_and_retain(household_store):
    server, app, owner, guest, data, key, copies, restored = household_store
    keep = copies / "keep.pbb"
    keep.write_text("unrelated")
    for _ in range(16):
        latest = recovery.backup(data, key, copies)
    assert len(list(copies.glob("porchboard-*.pbb"))) == 14
    assert keep.exists()
    with pytest.raises(ValueError):
        recovery.restore(data, key, latest)
    wrong = key.with_name("wrong.key")
    recovery.publish(wrong, Fernet.generate_key())
    with pytest.raises(InvalidToken):
        recovery.restore(restored, wrong, latest)
    latest.write_bytes(latest.read_bytes()[:-8])
    with pytest.raises(InvalidToken):
        recovery.restore(restored, key, latest)
    assert not list(restored.iterdir())
    key.chmod(0o644)
    with pytest.raises(ValueError):
        recovery.backup(data, key, copies)
    assert not server.mutations


def test_operators_and_health(household_store, caplog):
    server, app, owner, guest, data, key, copies, restored = household_store

    app = create_app(directory=data)

    @app.get("/broken")
    def example():
        raise ValueError("PRIVATE-FIXTURE")

    client = app.test_client()
    assert client.get("/healthz").status_code == 204
    response = client.get("/broken")
    assert response.status_code == 500
    assert "PRIVATE-FIXTURE" not in response.text + caplog.text

    def command(folder, *args):
        return subprocess.run(
            [sys.executable, "-m", "pilot.recovery", *args],
            capture_output=True,
            text=True,
            env={**os.environ, "PORCH_DATA": str(folder)},
        )

    other = key.with_name("other.key")
    assert command(data, "keygen", other).returncode == 0
    assert command(data, "keygen", other).returncode != 0
    assert command(data, "backup", "--key", other, copies).returncode == 0
    saved = next(copies.iterdir())
    assert command(restored, "restore", "--key", other, saved).returncode == 0
    issued = command(restored, "reissue", "guest", "member")
    assert issued.returncode == 0
    assert (
        login(create_app(directory=restored), issued.stdout.strip())
        .get("/api/settings")
        .json["recovering"]
    )
    failed = command(restored, "enable-writes")
    assert (
        failed.returncode != 0
        and not failed.stdout
        and str(restored) not in failed.stderr
    )
    app.config["DATABASE"].unlink()
    assert client.get("/healthz").status_code == 503
    assert not app.config["DATABASE"].exists()


def test_two_sessions_across_restart_and_recovery(household_store, browser):
    server, app, owner, guest, data, key, copies, restored = household_store
    contexts = [
        browser.new_context(),
        browser.new_context(viewport={"width": 375, "height": 720}),
    ]
    try:
        pages = [ctx.new_page() for ctx in contexts]
        for page in pages:
            page.clock.set_fixed_time("2026-03-30T12:00:00Z")

        def signin(page, url, code):
            page.goto(url)
            page.get_by_label("Household access code").fill(code)
            page.get_by_text("Sign in", exact=True).click()
            expect(page.locator("main")).to_be_visible()

        with serve(app) as url:
            for page, code in zip(pages, [owner, guest], strict=True):
                signin(page, url, code)
                expect(page.locator(".event")).to_have_count(4)
            saved = recovery.backup(data, key, copies)
        with serve(create_app(directory=data)) as url:
            for page, role in zip(pages, ["manager", "member"], strict=True):
                page.goto(url)
                expect(page.locator("#role")).to_have_text(role)
                expect(page.locator(".event")).to_have_count(4)
        recovery.restore(restored, key, saved)
        with serve(create_app(directory=restored)) as url:
            for page, label, role in zip(
                pages, ["owner", "guest"], ["manager", "member"], strict=True
            ):
                page.goto(url)
                expect(page.locator("#signin")).to_be_visible()
                signin(page, url, recovery.reissue(restored, label, role))
                expect(page.locator("#restoreNotice")).to_be_visible()
                expect(page.locator("#role")).to_have_text(role)
                expect(page.locator("#create")).to_be_hidden()
                expect(page.locator("#manage")).to_be_visible(visible=role == "manager")
        assert not server.mutations
    finally:
        for ctx in contexts:
            ctx.close()


def test_recovery_backups_preserve_revocations_and_originals(household_store):
    server, app, owner, guest, data, key, copies, restored = household_store
    original = recovery.backup(data, key, copies)
    recovery.restore(restored, key, original)
    with closing(household.connect(restored / "household.sqlite")) as db:
        assert household.revoke(db, "guest")
    for _ in range(16):
        latest = recovery.backup(restored, key, copies)
    assert original.is_file()
    assert len(list(copies.glob("porchboard-recovery-*.pbb"))) == 14
    flags = json.loads(Fernet(key.read_bytes()).decrypt(latest.read_bytes()))["tables"]
    assert flags["access"] == [["owner", "manager"]]
    with closing(household.connect(restored / "household.sqlite")) as db:
        assert household.revoke(db, "owner")
    latest = recovery.backup(restored, key, copies)
    assert (
        json.loads(Fernet(key.read_bytes()).decrypt(latest.read_bytes()))["tables"][
            "access"
        ]
        == []
    )
    for _ in range(15):
        recovery.backup(data, key, copies)
    assert len(list(copies.glob("porchboard-recovery-*.pbb"))) == 14
    clean = restored.with_name("clean")
    clean.mkdir(mode=0o700)
    recovery.restore(clean, key, latest)
    with closing(household.connect(clean / "household.sqlite")) as db:
        assert household.recovering(db)
        assert not db.execute("SELECT 1 FROM access").fetchone()
        fresh = household.invite(db, "fresh", "manager")
    assert (
        login(create_app(directory=clean), fresh)
        .get("/api/settings")
        .json["recovering"]
    )
    assert not server.mutations
