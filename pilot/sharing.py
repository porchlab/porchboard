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
        client = caldav.Client(*json.loads(vault().decrypt(row["secret"])))
        return client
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


def lookup_records(client, row, current):
    """Only complete listings can retire earlier links. Retain newer partial results."""
    paths = json.loads(current["lookups"])
    latest = current["lookup_attempt"]
    if isinstance(paths, list):
        paths = dict.fromkeys(paths, latest)
    attempt = row["attempt"]
    if client.lookup_paths and attempt >= latest:
        if not client.partial:
            latest = attempt
            paths = {key: seen for key, seen in paths.items() if seen >= latest}
        for key in map(household.digest, client.lookup_paths):
            paths[key] = max(paths.get(key, 0), attempt)
    return paths, latest


def persist_lookups(client, row, current):
    if client.lookup_paths and current["lookup_attempt"] <= row["attempt"]:
        paths, latest = lookup_records(client, row, current)
        g.db.execute(
            "UPDATE provider SET canonical=?,lookups=?,lookup_attempt=?",
            (
                client.identity or current["canonical"],
                json.dumps(paths, sort_keys=True),
                latest,
            ),
        )


def denied_lookup(client, row):
    """Check both newly resolved links and still-current stored links under lock."""
    if not client or not client.denied_paths:
        return False
    paths, _ = lookup_records(client, row, provider())
    return bool(client.lookup_paths & client.denied_paths) or any(
        household.digest(p) in paths for p in client.denied_paths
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

    def missing_selections():
        # Evaluate under the revision check's writer lock. The provider uses
        # canonical IDs while upgraded households may still use older keys.
        for selected in g.db.execute("SELECT id,canonical FROM shared"):
            if inaccessible(client, selected["canonical"] or selected["id"], found):
                yield selected["id"]

    recheck(
        row["revision"],
        write=True,
        observation=(row, missing_selections()),
        client=client,
    )
    with g.db:
        # Calendar listing completeness is independent of the verified
        # principal and home links. Merge under the same revision lock.
        current = provider()
        if denied_lookup(client, row):
            raise caldav.Reconnect
        persist_lookups(client, row, current)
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
    try:
        result = client.discover()
    except caldav.Reconnect:
        raise
    except caldav.Unavailable:
        if not client.denied_paths and not client.lookup_paths:
            raise
        # Even an interrupted lookup can carry a named revocation.
        client.partial = True
        client.raw_paths = {}
        identity = client.identity or row["canonical"] or row["account"]
        if not client.denied_paths:
            reconcile_ids(client, identity, {}, row)
            raise
        client.apply_paths(identity)
        result = identity, {}
    _, collections = reconcile_ids(client, *result, row)
    return client, collections


def reserve():
    """Order manager discovery, member refresh and provider mutations."""
    g.db.execute("UPDATE provider SET attempt=attempt+1")
    return provider()


def purge(source):
    resources = g.db.execute("DELETE FROM resources WHERE source=?", (source,)).rowcount
    days = g.db.execute("DELETE FROM coverage WHERE source=?", (source,)).rowcount
    changed = g.db.execute(
        "UPDATE shared SET blocked=1 WHERE id=? AND blocked=0", (source,)
    ).rowcount
    if changed or resources or days:
        g.db.execute("UPDATE provider SET visibility=visibility+1")


def visibility():
    row = provider()
    return row["visibility"] if row else 0


def inaccessible(client, key, found):
    return (
        client is None
        or key in client.denied
        or key not in found
        and not client.partial
        and key not in client.incomplete
    )


def observe(row, client, found):
    """Persist confirmed revocations even if the manager action later fails."""
    denied = [k for k in shares() if inaccessible(client, k, found)]
    recheck(row["revision"], write=True, observation=(row, denied), client=client)
    with g.db:
        revoked = denied_lookup(client, row)
        for key in shares():
            if (revoked or inaccessible(client, key, found)) and g.db.execute(
                "UPDATE shared SET applied=? WHERE id=? AND applied<?",
                (row["attempt"], key, row["attempt"]),
            ).rowcount:
                purge(key)
        result = revision()
    if revoked:
        raise caldav.Reconnect
    return result


def manager_discovery():
    row = reserve()
    g.db.commit()
    try:
        client, found = discover(row)
    except caldav.Reconnect:
        observe(row, None, {})
        raise
    current = observe(row, client, found)
    recheck(current, write=True)
    return found


def revision():
    row = provider()
    return row["revision"] if row else None


def recheck(
    expected, *, write=False, observation=None, expected_zone=None, client=None
):
    # Discovery runs outside SQLite's writer lock. Verify the session and
    # sharing snapshot again before returning private data or committing.
    g.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
    user = g.db.execute(
        "SELECT role FROM sessions JOIN access USING(label) WHERE sessions.digest=? AND expires>?",
        (g.sid, time.time()),
    ).fetchone()
    invalid = not user or user["role"] != g.role
    if (
        invalid
        or revision() != expected
        or (
            expected_zone is not None
            and expected_zone
            != g.db.execute("SELECT timezone FROM settings").fetchone()[0]
        )
    ):
        # Never publish the obsolete result. An unrelated selection may have
        # changed while the provider was confirming an access revocation.
        current = provider()
        if observation and current:
            row, denied = observation
            if (
                current["secret"] == row["secret"]
                and current["account"] == row["account"]
            ):
                with g.db:
                    # Retain same-provider evidence even if a different
                    # calendar or the requesting session changed mid-flight.
                    if client:
                        persist_lookups(client, row, current)
                    for key in shares() if denied_lookup(client, row) else denied:
                        if g.db.execute(
                            "UPDATE shared SET applied=? WHERE id=? AND applied<?",
                            (row["attempt"], key, row["attempt"]),
                        ).rowcount:
                            purge(key)
        abort(401 if invalid else 409)


def status(collections=None):
    selected = shares()
    return dict(
        connected=provider() is not None,
        revision=revision(),
        visibility=visibility(),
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
            g.db.execute("BEGIN IMMEDIATE" if "discover" in request.args else "BEGIN")
            row = provider()
            if not row or "discover" not in request.args:
                return status()
            return status(manager_discovery())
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
        existing = reserve()
        g.db.commit()
        client = caldav.Client(account, password)
        identity, found = client.discover()
        if existing:
            try:
                identity, found = reconcile_ids(client, identity, found, existing)
                old = observe(existing, client, found)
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
                """INSERT INTO provider(singleton,account,secret,revision,lookups) VALUES(1,?,?,?,?)
                ON CONFLICT(singleton) DO UPDATE SET secret=excluded.secret,revision=excluded.revision""",
                (
                    identity,
                    encrypted,
                    secrets.token_hex(16),
                    json.dumps(sorted(map(household.digest, client.lookup_paths))),
                ),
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
            found = manager_discovery()
            calendar = found.get(key)
            if (
                not calendar
                or not calendar.readable
                or (edits and not calendar.writable)
            ):
                abort(403)
            g.db.execute(
                """INSERT INTO shared(id,label,edits,member,applied) VALUES(?,?,?,?,(SELECT attempt FROM provider))
                ON CONFLICT(id) DO UPDATE SET label=excluded.label,edits=excluded.edits,member=excluded.member""",
                (key, label.strip(), edits, member),
            )
        else:
            g.db.execute("DELETE FROM shared WHERE id=?", (key,))
        with g.db:
            g.db.execute("UPDATE provider SET revision=?", (secrets.token_hex(16),))
            result = status(found)
        return result
