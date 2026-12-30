"""Local operator commands for configuration-only backup and restore."""

import argparse
import json
import os
import re
import secrets
import sqlite3
import stat
import tempfile
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet
from flask import g

from . import create_app, household, sharing, sync

# Explicit allowlist. Even inside the encrypted archive there are no access
# codes, hashes, sessions, passwords, URLs, calendar payloads or write intents.
FIELDS = {
    "settings": "timezone",
    "access": "label,role",
    "members": "id,name,color",
    "provider": "account,canonical",
    "shared": "id,canonical,label,edits,member",
}
SNAPSHOT = re.compile(r"(?P<pool>porchboard-(?:recovery-)?)[0-9]{20}-[0-9a-f]{16}\.pbb")


def private(path, *, folder=False):
    info = path.lstat()
    correct_type = stat.S_ISDIR if folder else stat.S_ISREG
    if (
        not path.is_absolute()
        or not correct_type(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise ValueError("Expected a private path")


def flush_directory(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(path, data):
    # A crash may leave an encrypted temporary file. Never expose a partial
    # archive or replace an existing key or snapshot.
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".pbb.tmp") as temp:
        temp.write(data)
        temp.flush()
        os.fsync(temp.fileno())
        os.link(temp.name, path)
    flush_directory(path.parent)


def cipher(data, key, archives):
    private(key)
    private(archives, folder=True)
    private(data, folder=True)
    root, store, secret = data.resolve(), archives.resolve(), key.resolve()
    if (
        root.is_relative_to(store)
        or store.is_relative_to(root)
        or secret.is_relative_to(root)
        or secret.is_relative_to(store)
    ):
        raise ValueError("Use separate storage")
    return Fernet(key.read_bytes())


def existing(folder):
    private(folder, folder=True)
    path = folder / "household.sqlite"
    private(path)
    return path


def backup(data, key, archives):
    vault = cipher(data, key, archives)
    path = existing(data)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA user_version").fetchone()[0] != len(household.MIGRATIONS):
            raise ValueError("Unexpected schema")
        # Read-only households still need backups, including access revocations.
        # Their retention pool must never displace a pre-incident snapshot.
        prefix = "porchboard-recovery-" if household.recovering(db) else "porchboard-"
        rows = {
            name: db.execute(f"SELECT {cols} FROM {name}").fetchall()
            for name, cols in FIELDS.items()
        }
        if len(rows["settings"]) != 1 or not rows["access"]:
            raise ValueError("Uninitialized household")
    token = vault.encrypt(json.dumps(dict(version=1, tables=rows)).encode())
    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S%f")
    output = archives / f"{prefix}{stamp}-{secrets.token_hex(8)}.pbb"
    publish(output, token)
    # Only prune older snapshots in this household's dedicated directory,
    # after a durable publication. Leave unrelated names and newer files alone.
    older = sorted(
        p
        for p in archives.iterdir()
        if (match := SNAPSHOT.fullmatch(p.name))
        and match["pool"] == prefix
        and p < output
    )
    for old in older[:-13]:
        private(old)
        old.unlink()
    return output


def restore(data, key, snapshot):
    vault = cipher(data, key, snapshot.parent)
    private(snapshot)
    if any(data.iterdir()):
        raise ValueError("Destination must be empty")
    archive = json.loads(vault.decrypt(snapshot.read_bytes()))
    tables = archive["tables"]
    if (
        archive["version"] != 1
        or set(tables) != set(FIELDS)
        or len(tables["settings"]) != 1
    ):
        raise ValueError("Unknown archive format")
    # Build off to the side. The first observable database already has its
    # interlock, a fresh revision, dormant access labels and no sessions.
    with tempfile.TemporaryDirectory(dir=data) as stage:
        path = household.provision(stage)
        with closing(household.connect(path)) as db, db:
            db.execute("INSERT INTO recovery VALUES(1)")
            db.execute("DELETE FROM settings")
            for name, cols in FIELDS.items():
                marks = ",".join("?" for _ in cols.split(","))
                if name == "provider":
                    for account, canonical in tables[name]:
                        db.execute(
                            "INSERT INTO provider(singleton,account,canonical,secret,revision) VALUES(1,?,?,?,?)",
                            (account, canonical, b"", secrets.token_hex(16)),
                        )
                else:
                    db.executemany(
                        f"INSERT INTO {name}({cols}) VALUES({marks})", tables[name]
                    )
        os.link(path, data / "household.sqlite")
    flush_directory(data)


def reissue(data, label, role):
    code = secrets.token_urlsafe(32)
    with closing(household.connect(existing(data))) as db, db:
        if not db.execute(
            "UPDATE access SET digest=? WHERE label=? AND role=? AND digest IS NULL",
            (household.digest(code), label, role),
        ).rowcount:
            raise ValueError("Unknown or active invitation")
    return code


def enable_writes(data):
    """Run with the service stopped. Rebuild the cache using reads only."""
    existing(data)
    app = create_app(directory=data, secure=True)
    with app.app_context():
        g.db = household.connect(app.config["DATABASE"])
        with g.db:
            # Keep revision, mappings and zone fixed until every source has
            # passed its report. All local changes roll back on failure.
            g.db.execute("BEGIN IMMEDIATE")
            if not household.recovering(g.db):
                raise ValueError("Expected recovery mode")
            row = sharing.provider()
            selected = g.db.execute("SELECT * FROM shared").fetchall()
            if not row or not selected:
                raise ValueError("Reconnect and review selected calendars")
            client = sharing.client_for(row)
            identity, found = client.discover()
            if (
                identity != (row["canonical"] or row["account"])
                or client.partial
                or sharing.denied_lookup(client, row)
            ):
                raise ValueError("Discovery incomplete")
            zone = sync.timezone()
            start = datetime.now(ZoneInfo(zone)).date()
            windows = [(start, start + timedelta(days=14))]
            days = sync.dates(windows)
            g.db.execute("DELETE FROM resources")
            g.db.execute("DELETE FROM coverage")
            for share in selected:
                key = share["canonical"] or share["id"]
                cal = found.get(key)
                if (
                    not cal
                    or not cal.readable
                    or key in client.denied
                    or key in client.incomplete
                    or (share["edits"] and not cal.writable)
                ):
                    raise ValueError("Review provider permissions")
                state, objects = sync.fetch(
                    client, replace(cal, id=share["id"]), windows, zone, set()
                )
                if state != "ok":
                    raise ValueError("Report incomplete")
                stamp = datetime.now(UTC).isoformat()
                sync.replace(share["id"], days, objects, stamp)
                g.db.execute(
                    "UPDATE shared SET blocked=0,last_success=? WHERE id=?",
                    (stamp, share["id"]),
                )
            g.db.execute("UPDATE provider SET revision=?", (secrets.token_hex(16),))
            g.db.execute("DELETE FROM recovery")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("keygen").add_argument("path", type=Path)
    for name, arg in [("backup", "directory"), ("restore", "snapshot")]:
        command = commands.add_parser(name)
        command.add_argument("--key", type=Path, required=True)
        command.add_argument(arg, type=Path)
    issue = commands.add_parser("reissue")
    issue.add_argument("label")
    issue.add_argument("role", choices=["manager", "member"])
    commands.add_parser("enable-writes")
    args = parser.parse_args()
    try:
        if args.command == "keygen":
            private(args.path.parent, folder=True)
            publish(args.path, Fernet.generate_key())
            return
        data = Path(os.environ["PORCH_DATA"])
        if args.command == "backup":
            backup(data, args.key, args.directory)
        elif args.command == "restore":
            restore(data, args.key, args.snapshot)
        elif args.command == "reissue":
            print(reissue(data, args.label, args.role))
        else:
            enable_writes(data)
    except Exception:
        # A provider error, database exception or filename may be private.
        parser.exit(
            1,
            "Operation failed. Check storage, permissions and recovery prerequisites.\n",
        )


if __name__ == "__main__":
    main()
