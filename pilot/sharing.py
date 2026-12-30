"""Household opt-in. Remote calendar names, URLs and secrets stay private."""

import json
import os
import re
import secrets
import time
from dataclasses import replace

from cryptography.fernet import Fernet, InvalidToken
from flask import abort, current_app, g, request

from . import caldav, household


def vault(create=False):
    path = current_app.config["DATABASE"].with_name("provider.key")
    if create and not path.exists():
        with os.fdopen(
            os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
        ) as f:
            f.write(Fernet.generate_key())
            f.flush()
            os.fsync(f.fileno())
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise OSError
    return Fernet(path.read_bytes())


def provider():
    return g.db.execute("SELECT * FROM provider").fetchone()


def client_for(row):
    try:
        return caldav.Client(*json.loads(vault().decrypt(row["secret"])))
    except (InvalidToken, OSError, ValueError, TypeError):
        raise caldav.Reconnect from None


def shares():
    return {
        row["id"]: dict(
            id=row["id"],
            label=row["label"],
            member=row["member"],
            edits=bool(row["edits"]),
        )
        for row in g.db.execute("SELECT * FROM shared ORDER BY label,id")
    }


def allowed(shared, collection):
    return bool(
        shared
        and collection
        and shared["id"] == collection.id
        and shared["edits"]
        and collection.readable
        and collection.writable
    )


def reconcile_ids(client, identity, found, row):
    """Keep pre-normalization selection IDs, learning aliases from the same href."""
    if row is None:
        return identity, found
    if (
        row["canonical"]
        and identity != row["canonical"]
        or not row["canonical"]
        and row["account"] not in (identity, client.legacy_account)
    ):
        raise caldav.Reconnect
    recheck(row["revision"], write=True)
    with g.db:
        g.db.execute(
            "UPDATE provider SET canonical=? WHERE canonical IS NULL", (identity,)
        )
        selected = {
            r["id"]: r["canonical"]
            for r in g.db.execute("SELECT id,canonical FROM shared")
        }
        for key, path in client.raw_paths.items():
            if key in selected or key in selected.values():
                continue
            for address in (path, caldav.canonical_path(path)):
                previous = household.digest(row["account"] + "\n" + address)
                if previous in selected and selected[previous] is None:
                    g.db.execute(
                        "UPDATE shared SET canonical=? WHERE id=?", (key, previous)
                    )
                    selected[previous] = key
                    break
        aliases = {canonical: old for old, canonical in selected.items() if canonical}
    for canonical, old in aliases.items():
        if canonical in found:
            found[old] = replace(found.pop(canonical), id=old)
        for flags in (client.incomplete, client.denied):
            if canonical in flags:
                flags.add(old)
    return row["account"], found


def discover(row):
    client = client_for(row)
    _, collections = reconcile_ids(client, *client.discover(), row)
    return client, collections


def revision():
    row = provider()
    return row["revision"] if row else None


def recheck(expected, *, write=False):
    # Discovery runs outside SQLite's writer lock. Verify the session and
    # sharing snapshot again before returning private data or committing.
    g.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
    user = g.db.execute(
        "SELECT role FROM sessions JOIN access USING(label) WHERE sessions.digest=? AND expires>?",
        (g.sid, time.time()),
    ).fetchone()
    if not user or user["role"] != g.role:
        abort(401)
    if revision() != expected:
        abort(409)


def status(collections=None):
    selected = shares()
    return dict(
        connected=provider() is not None,
        revision=revision(),
        shared=list(selected.values()),
        unmatched=[
            key
            for key in selected
            if collections is not None and key not in collections
        ],
        calendars=[
            dict(
                id=c.id,
                title=c.title,
                readable=c.readable,
                writable=c.writable,
                editable=allowed(selected.get(c.id), c),
            )
            for c in (collections or {}).values()
        ],
    )


def credentials(data):
    account, password = data.get("account"), data.get("app_password")
    if (
        not isinstance(account, str)
        or not account.isascii()
        or not account.isprintable()
        or not re.fullmatch(r"[^\s:@]{1,200}@[^\s:@]{1,100}", account)
        or not isinstance(password, str)
        or not re.fullmatch(r"[a-zA-Z]{4}(?:-[a-zA-Z]{4}){3}", password)
    ):
        abort(400)
    return account, password


def install(app):
    @app.errorhandler(caldav.Unavailable)
    def failure(error):
        if isinstance(error, caldav.Reconnect):
            return {"error": "Reconnect iCloud with a new app-specific password."}, 424
        return {"error": "Calendar service unavailable. Try again."}, 503

    @app.route("/api/connection", methods=["GET", "POST", "DELETE"])
    def connection():
        household.manager()
        if request.method in ("GET", "HEAD"):
            g.db.execute("BEGIN")
            row = provider()
            if not row or "discover" not in request.args:
                return status()
            g.db.commit()
            _, found = discover(row)
            recheck(row["revision"])
            return status(found)
        data = household.payload()
        old = revision()
        if data.get("revision") != old:
            abort(409)
        if request.method == "DELETE":
            with g.db:
                g.db.execute("DELETE FROM provider")
                result = status()
            return result
        account, password = credentials(data)
        g.db.commit()
        client = caldav.Client(account, password)
        identity, found = client.discover()
        existing = provider()
        if existing and existing["revision"] == old:
            try:
                identity, found = reconcile_ids(client, identity, found, existing)
            except caldav.Reconnect:
                abort(409)
        recheck(old, write=True)
        if old and provider()["account"] != identity:
            abort(409)
        try:
            encrypted = vault(create=True).encrypt(
                json.dumps([account, password]).encode()
            )
        except (OSError, ValueError):
            raise caldav.Unavailable from None
        with g.db:
            g.db.execute(
                """INSERT INTO provider(singleton,account,secret,revision) VALUES(1,?,?,?)
                ON CONFLICT(singleton) DO UPDATE SET secret=excluded.secret,revision=excluded.revision""",
                (identity, encrypted, secrets.token_hex(16)),
            )
            result = status(found)
        return result

    @app.route("/api/connection/<key>", methods=["PUT", "DELETE"])
    def select_calendar(key):
        household.manager()
        data = household.payload()
        row = provider()
        if not row or row["revision"] != data.get("revision"):
            abort(409)
        found = None
        if request.method == "PUT":
            member = data.get("member")
            if member is not None and (
                type(member) is not int
                or not 0 < member < 2**63
                or not g.db.execute(
                    "SELECT 1 FROM members WHERE id=?", (member,)
                ).fetchone()
            ):
                abort(400)
            label, edits = data.get("label"), data.get("edits")
            if (
                not isinstance(label, str)
                or not 0 < len(label.strip()) <= 80
                or re.search(r"[\ud800-\udfff]", label)
                or type(edits) is not bool
            ):
                abort(400)
            g.db.commit()
            _, found = discover(row)
            recheck(row["revision"], write=True)
            calendar = found.get(key)
            if (
                not calendar
                or not calendar.readable
                or (edits and not calendar.writable)
            ):
                abort(403)
            g.db.execute(
                """INSERT INTO shared(id,label,edits,member) VALUES(?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET label=excluded.label,edits=excluded.edits,member=excluded.member""",
                (key, label.strip(), edits, member),
            )
        else:
            g.db.execute("DELETE FROM shared WHERE id=?", (key,))
        with g.db:
            g.db.execute("UPDATE provider SET revision=?", (secrets.token_hex(16),))
            result = status(found)
        return result
