"""A single household per private deployment."""

import hashlib
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from flask import abort, g, jsonify, request

MIGRATIONS = [
    """
    CREATE TABLE access (label TEXT PRIMARY KEY, role TEXT NOT NULL, digest TEXT UNIQUE);
    CREATE TABLE sessions (digest TEXT PRIMARY KEY, label TEXT REFERENCES access ON DELETE CASCADE, expires INTEGER);
    CREATE TABLE settings (timezone TEXT NOT NULL);
    INSERT INTO settings VALUES ('UTC');
    CREATE TABLE members (id INTEGER PRIMARY KEY, name TEXT NOT NULL, color TEXT NOT NULL);
    """,
    """
    ALTER TABLE members ADD COLUMN submission TEXT;
    CREATE UNIQUE INDEX submission_id ON members(submission);
    """,
    """
    CREATE TABLE provider (singleton INTEGER PRIMARY KEY CHECK(singleton=1), account TEXT NOT NULL, secret BLOB NOT NULL, revision TEXT NOT NULL);
    CREATE TABLE shared (id TEXT PRIMARY KEY, provider INTEGER NOT NULL DEFAULT 1 REFERENCES provider ON DELETE CASCADE, label TEXT NOT NULL, edits INTEGER NOT NULL CHECK(edits IN (0,1)));
    """,
    """
    ALTER TABLE shared ADD COLUMN canonical TEXT;
    CREATE UNIQUE INDEX shared_canonical ON shared(canonical);
    ALTER TABLE provider ADD COLUMN canonical TEXT;
    ALTER TABLE shared ADD COLUMN member INTEGER REFERENCES members;
    ALTER TABLE shared ADD COLUMN blocked INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE shared ADD COLUMN applied INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE shared ADD COLUMN last_success TEXT;
    ALTER TABLE provider ADD COLUMN attempt INTEGER NOT NULL DEFAULT 0;
    CREATE TABLE coverage(source TEXT REFERENCES shared ON DELETE CASCADE, day TEXT,
      checked TEXT NOT NULL, PRIMARY KEY(source,day));
    CREATE TABLE resources(source TEXT REFERENCES shared ON DELETE CASCADE, resource TEXT,
      path TEXT NOT NULL, uid TEXT NOT NULL, version TEXT NOT NULL,
      PRIMARY KEY(source,resource), UNIQUE(source,uid));
    CREATE TABLE occurrences(source TEXT, resource TEXT, day TEXT, entry TEXT NOT NULL,
      FOREIGN KEY(source,resource) REFERENCES resources ON DELETE CASCADE);
    CREATE INDEX by_day ON occurrences(source,day);
    CREATE INDEX by_object ON occurrences(source,resource);
    """,
    """
    ALTER TABLE provider ADD COLUMN visibility INTEGER NOT NULL DEFAULT 0;
    """,
    """
    ALTER TABLE provider ADD COLUMN lookups TEXT NOT NULL DEFAULT '[]';
    """,
    """
    ALTER TABLE provider ADD COLUMN lookup_attempt INTEGER NOT NULL DEFAULT 0;
    """,
    """
    CREATE TABLE submissions (
        id TEXT PRIMARY KEY, source TEXT NOT NULL REFERENCES shared ON DELETE CASCADE,
        uid TEXT UNIQUE NOT NULL, confirmed INTEGER NOT NULL DEFAULT 0
    );
    """,
    """
    -- Keep opaque idempotency receipts when a calendar is deselected.
    -- They grant no access and contain no event fields or provider URLs.
    ALTER TABLE submissions RENAME TO selected_submissions;
    CREATE TABLE submissions (
        id TEXT PRIMARY KEY, source TEXT NOT NULL, uid TEXT UNIQUE NOT NULL,
        confirmed INTEGER NOT NULL DEFAULT 0
    );
    INSERT INTO submissions SELECT * FROM selected_submissions;
    DROP TABLE selected_submissions;
    """,
    """
    ALTER TABLE submissions ADD COLUMN dispatched INTEGER NOT NULL DEFAULT 0;
    -- Existing receipts may have been sent before an interrupted restart.
    UPDATE submissions SET dispatched=1;
    """,
    """
    -- Only a restore creates a row. The write gate survives restarts.
    CREATE TABLE recovery (locked INTEGER PRIMARY KEY CHECK(locked=1));
    """,
]


def connect(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA secure_delete=ON")
    return db


def recovering(db):
    return db.execute("SELECT 1 FROM recovery").fetchone() is not None


def provision(directory=None):
    folder = Path(
        directory or os.environ.get("PORCH_DATA", "~/.local/share/porchboard")
    ).expanduser()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / "household.sqlite"
    path.touch(mode=0o600, exist_ok=True)
    db = connect(path)
    try:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise RuntimeError("Database is newer than this service")
        for number, sql in enumerate(MIGRATIONS[version:], version + 1):
            # Development databases may already have one of these counters.
            counter = {5: "visibility", 7: "lookup_attempt"}.get(number)
            if counter and any(
                col["name"] == counter
                for col in db.execute("PRAGMA table_info(provider)")
            ):
                sql = ""
            statement = ""
            for line in sql.splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    db.execute(statement)
                    statement = ""
            if statement.strip():
                raise RuntimeError("Incomplete migration")
            db.execute(f"PRAGMA user_version={number}")
        db.commit()
    finally:
        db.close()
    return path


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def browser_session():
    """Non-authorizing binding for private in-memory drafts across a lock."""
    return digest("draft-session:" + g.sid)


def invite(db, label, role):
    code = secrets.token_urlsafe(32)
    with db:
        db.execute("INSERT INTO access VALUES (?,?,?)", (label, role, digest(code)))
    return code


def revoke(db, label):
    with db:
        return db.execute("DELETE FROM access WHERE label=?", (label,)).rowcount


def payload():
    data = request.get_json()
    if not isinstance(data, dict):
        abort(400)
    return data


def manager():
    if g.role != "manager":
        abort(403)


def install(app, directory, secure):
    path = provision(directory)
    app.config["DATABASE"] = path
    cookie = "__Host-porch" if secure else "porch"
    lifetime = 7 * 86400

    @app.get("/healthz")
    def health():
        try:
            with closing(
                sqlite3.connect(
                    path.absolute().as_uri() + "?mode=ro", uri=True, timeout=1
                )
            ) as db:
                if (
                    db.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
                    and db.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 1
                ):
                    return "", 204
        except sqlite3.Error:
            pass
        return "", 503

    @app.before_request
    def authorize():
        if not request.path.startswith("/api/"):
            return
        g.db = connect(path)
        g.sid = digest(request.cookies.get(cookie, ""))
        if (
            request.method not in ("GET", "HEAD", "OPTIONS")
            and request.endpoint != "signin"
        ):
            # Buffer the size-limited request before acquiring the only writer lock.
            request.get_data(cache=True)
            # Serialize authorization and mutation against operator revocation.
            g.db.execute("BEGIN IMMEDIATE")
        if request.endpoint != "signin":
            row = g.db.execute(
                """SELECT role,expires FROM sessions JOIN access USING(label)
                               WHERE sessions.digest=? AND expires>?""",
                (g.sid, time.time()),
            ).fetchone()
            if not row:
                abort(401)
            g.role = row["role"]
            g.expires = row["expires"]
        if (
            request.method not in ("GET", "HEAD")
            and request.headers.get("X-PorchBoard") != "1"
        ):
            abort(403)

    @app.teardown_appcontext
    def close(_):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    @app.post("/api/session")
    def signin():
        code = payload().get("code")
        if not isinstance(code, str) or not re.fullmatch("[A-Za-z0-9_-]{43}", code):
            abort(401)
        sid = secrets.token_urlsafe(32)
        with g.db:
            g.db.execute(
                "DELETE FROM sessions WHERE expires<=? OR digest=?",
                (time.time(), g.sid),
            )
            if not g.db.execute(
                "INSERT INTO sessions SELECT ?,label,? FROM access WHERE digest=?",
                (digest(sid), int(time.time()) + lifetime, digest(code)),
            ).rowcount:
                abort(401)
        res = jsonify(ok=True)
        res.set_cookie(
            cookie,
            sid,
            secure=secure,
            httponly=True,
            samesite="Strict",
            max_age=lifetime,
        )
        return res

    @app.delete("/api/session")
    def signout():
        with g.db:
            g.db.execute("DELETE FROM sessions WHERE digest=?", (g.sid,))
        res = jsonify(ok=True)
        res.delete_cookie(cookie, secure=secure, httponly=True, samesite="Strict")
        return res

    @app.route("/api/settings", methods=["GET", "PUT"])
    def settings():
        if request.method == "PUT":
            manager()
            zone = payload().get("timezone")
            try:
                if not isinstance(zone, str) or len(zone) > 100:
                    abort(400)
                if zone not in available_timezones() or (
                    zone != "UTC" and "/" not in zone
                ):
                    abort(400)
                ZoneInfo(zone)
            except (ZoneInfoNotFoundError, ValueError, OSError):
                abort(400)
            with g.db:
                if g.db.execute(
                    "UPDATE settings SET timezone=? WHERE timezone<>?", (zone, zone)
                ).rowcount:
                    g.db.execute("DELETE FROM coverage")
                    g.db.execute("DELETE FROM resources")
        return dict(
            timezone=g.db.execute("SELECT timezone FROM settings").fetchone()[0],
            role=g.role,
            recovering=recovering(g.db),
            session=browser_session(),
            revision=sharing.revision(),
            visibility=sharing.visibility(),
            remaining=max(0, g.expires - time.time()),
        )

    @app.route("/api/members", methods=["GET", "POST"])
    def members():
        if request.method == "POST":
            manager()
            data = payload()
            name, color = data.get("name"), data.get("color")
            if (
                not isinstance(name, str)
                or not 0 < len(name.strip()) <= 60
                or not isinstance(color, str)
                or not re.fullmatch("#[a-fA-F0-9]{6}", color)
            ):
                abort(400)
            key = data.get("submission")
            if key is not None and (
                not isinstance(key, str) or not re.fullmatch("[a-f0-9-]{36}", key)
            ):
                abort(400)
            with g.db:
                if not g.db.execute(
                    "INSERT INTO members(name,color,submission) VALUES (?,?,?) ON CONFLICT(submission) DO NOTHING",
                    (name.strip(), color, key),
                ).rowcount:
                    original = g.db.execute(
                        "SELECT name,color FROM members WHERE submission=?", (key,)
                    ).fetchone()
                    if tuple(original) != (name.strip(), color):
                        abort(409)
        return [
            dict(row)
            for row in g.db.execute("SELECT id,name,color FROM members ORDER BY id")
        ]

    from . import sharing

    sharing.install(app)

    from . import sync, writes

    app.add_url_rule("/api/events", view_func=sync.schedule)
    app.add_url_rule(
        "/api/events", view_func=writes.mutate, methods=["POST", "PUT", "DELETE"]
    )
