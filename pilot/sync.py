"""Reconcile only complete per-calendar CalDAV responses with the household cache."""

import json
import re
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from urllib.parse import unquote, urlsplit

from flask import abort, current_app, g, request

from . import caldav, household, interval, sharing
from .caldav import C, D, Unavailable
from .ical import Resource


def ranges():
    start, stop = interval()
    windows = [(start, stop)]
    try:
        if request.args.get("today"):
            today = date.fromisoformat(request.args["today"])
            until = today + timedelta(days=7)
            if (
                today < stop
                and until > start
                and (max(stop, until) - min(start, today)).days <= 62
            ):
                windows = [(min(start, today), max(stop, until))]
            else:
                windows.append((today, until))
        if any(first.year < 2 or end.year > 9998 for first, end in windows):
            abort(400)
        return windows
    except (ValueError, OverflowError):
        abort(400)


def dates(windows):
    return sorted(
        {
            (first + timedelta(days=i)).isoformat()
            for first, end in windows
            for i in range((end - first).days)
        }
    )


def report(client, calendar, start, stop):
    # Pad UTC by a day for floating, all-day and cross-zone boundaries.
    lower = (start - timedelta(days=1)).strftime("%Y%m%d")
    upper = (stop + timedelta(days=1)).strftime("%Y%m%d")
    body = f"""<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
      <d:prop><d:getetag/><c:calendar-data/></d:prop>
      <c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">
      <c:time-range start="{lower}T000000Z" end="{upper}T000000Z"/>
      </c:comp-filter></c:comp-filter></c:filter></c:calendar-query>"""
    _, code, headers, data = client.request(
        "REPORT",
        calendar.url,
        body.encode(),
        {"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
    )
    if code == 403 and caldav.query_error(data):
        raise Unavailable
    if code in (403, 404, 410):
        raise caldav.ReadDenied
    if code != 207:
        raise Unavailable
    rows = caldav.multistatus(data, report_url=calendar.url)
    if "content-range" in headers:
        raise Unavailable
    for row in rows:
        if (
            row.find(D + "status") is not None
            or row.find(D + "error") is not None
            or any(not caldav.success(p) for p in row.findall(D + "propstat"))
        ):
            raise Unavailable
        url = caldav.target(calendar.url, row.findtext(D + "href"))
        if not url.startswith(calendar.url):
            raise Unavailable
        leaf = unquote(url[len(calendar.url) :], errors="strict")
        if not leaf or leaf in (".", "..") or "/" in leaf or "\\" in leaf:
            raise Unavailable
        props = caldav.properties(row)
        etag = props[D + "getetag"].text
        raw = props[C + "calendar-data"].text
        if (
            not raw
            or not etag
            or not re.fullmatch(r'(?:W/)?"[^"\x00-\x20\x7f]*"', etag)
        ):
            raise Unavailable
        # Decode only for validation. Escaped reserved characters can
        # distinguish two different CalDAV resources.
        yield household.digest(url[len(calendar.url) :]), urlsplit(url).path, etag, raw


def fetch(client, calendar, windows, zone, uids):
    objects = {}
    failed = False
    for start, stop in windows:
        try:
            for key, path, etag, raw in report(client, calendar, start, stop):
                if key in objects:
                    if objects[key][:3] != (path, etag, raw):
                        raise Unavailable
                    continue
                resource = Resource(raw, calendar.id, key, etag, zone)
                if resource.uid in uids:
                    raise Unavailable
                uids.add(resource.uid)
                items = {}
                for first, end in windows:
                    for item in resource.between(first, end):
                        items[item["recurrence_id"]] = item
                objects[key] = (path, etag, raw, resource.uid, list(items.values()))
        except caldav.Reconnect:
            return "reconnect", {}
        except caldav.ReadDenied:
            return "denied", {}
        except Exception:
            # Continue checking other windows for access denial. Never log
            # provider payloads or replace data with a partial result.
            failed = True
    return ("stale", {}) if failed else ("ok", objects)


def refresh(row, selected, windows, zone):
    try:
        client, found = sharing.discover(row)
    except caldav.Reconnect:
        return None, {}, dict.fromkeys(selected, ("reconnect", {}))
    except Unavailable:
        return None, {}, dict.fromkeys(selected, ("stale", {}))
    observed = {key: set() for key in selected}
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {
            key: pool.submit(fetch, client, found[key], windows, zone, observed[key])
            for key in selected
            if key in found and found[key].readable
        }
        results = {}
        for key in selected:
            if key in client.denied or key in found and not found[key].readable:
                results[key] = ("denied", {})
            elif key in jobs:
                results[key] = jobs[key].result()
            elif key in client.incomplete or client.partial:
                results[key] = ("stale", {})
            else:
                results[key] = ("denied", {})
    # A validated object establishes delivery even if the next window
    # fails or a newer refresh makes this snapshot obsolete.
    if g.db.execute("SELECT 1 FROM submissions WHERE confirmed=0 LIMIT 1").fetchone():
        with g.db:
            for uids in observed.values():
                for uid in uids:
                    observe_uid(uid)
    return client, found, results


def overlaps(item, day):
    return item["start"][:10] <= day and (
        item["end"] > day + "T00:00:00"
        or item["start"] == item["end"]
        and item["start"][:10] == day
    )


def observe_uid(uid):
    # A generated UID proves delivery even if another device has already
    # edited or moved it. The receipt cannot authorize any calendar access.
    g.db.execute(
        "UPDATE submissions SET confirmed=1 WHERE uid=? AND confirmed=0", (uid,)
    )


def replace(source, days, objects, now):
    db = g.db
    # Forget superseded versions everywhere, including previously cached
    # spillover dates. A moved object can retain a UID but acquire a new href.
    placeholders = ",".join("?" for _ in days)
    old = {
        r[0]
        for r in db.execute(
            f"SELECT DISTINCT resource FROM occurrences WHERE source=? AND day IN ({placeholders})",
            (source, *days),
        )
    }
    obsolete = old - objects.keys()
    for key, (path, etag, _, uid, _) in objects.items():
        obsolete.update(
            r[0]
            for r in db.execute(
                """SELECT resource FROM resources WHERE source=? AND (resource=? OR uid=?)
            AND (resource<>? OR version<>? OR uid<>?)""",
                (source, key, uid, key, etag, uid),
            )
        )
    for key in obsolete:
        db.execute(
            "DELETE FROM coverage WHERE source=? AND day IN (SELECT day FROM occurrences WHERE source=? AND resource=?)",
            (source, source, key),
        )
        db.execute("DELETE FROM resources WHERE source=? AND resource=?", (source, key))
    db.execute(
        f"DELETE FROM occurrences WHERE source=? AND day IN ({placeholders})",
        (source, *days),
    )
    for key, (path, etag, _, uid, items) in objects.items():
        rows = [
            (source, key, day, json.dumps(item))
            for item in items
            for day in days
            if overlaps(item, day)
        ]
        # A padded query may observe a rename just outside the rendered
        # days. Retain its identity for conflicts without publishing it.
        db.execute(
            """INSERT INTO resources VALUES(?,?,?,?,?) ON CONFLICT(source,resource) DO UPDATE SET path=excluded.path""",
            (source, key, path, uid, etag),
        )
        db.executemany("INSERT INTO occurrences VALUES(?,?,?,?)", rows)
    db.executemany(
        "INSERT OR REPLACE INTO coverage VALUES(?,?,?)",
        [(source, day, now) for day in days],
    )


def strong(value):
    return isinstance(value, str) and re.fullmatch(r'"[!#-~]*"', value) is not None


def locator_binding(item):
    return household.digest(
        json.dumps(
            [
                "event-v1",
                household.browser_session(),
                item["source"],
                item["resource"],
                item["uid"],
                item["version"],
            ]
        )
    )


def snapshot(source, days, share, calendar, state):
    marks = ",".join("?" for _ in days)
    stamp = g.db.execute(
        "SELECT last_success FROM shared WHERE id=?", (source,)
    ).fetchone()[0]
    (count,) = g.db.execute(
        f"SELECT COUNT(*) FROM coverage WHERE source=? AND day IN ({marks})",
        (source, *days),
    ).fetchone()
    editable = (
        state == "ok"
        and not household.recovering(g.db)
        and sharing.allowed(share, calendar)
    )
    rows = g.db.execute(
        f"""SELECT DISTINCT entry,path FROM occurrences JOIN resources USING(source,resource)
        WHERE source=? AND day IN ({marks})""",
        (source, *days),
    )
    events = []
    locators = {}
    vault = sharing.vault() if editable else None
    for row in rows:
        item = json.loads(row[0])
        if state != "ok":
            item["reason"] = "Stale calendar. Refresh before editing."
        elif not strong(item["version"]):
            item["reason"] = "Read-only event. A strong calendar version is required."
        elif not editable:
            item["reason"] = item["reason"] or "Read-only calendar."
        if item["reason"]:
            item["editor"] = None
        else:
            # A refresh of this range can evict an event moved to another
            # month while its editor is still open. Keep the URL private.
            key = item["resource"]
            if key not in locators:
                payload = [locator_binding(item), row["path"]]
                locators[key] = vault.encrypt(json.dumps(payload).encode()).decode()
            # Leave space for all other fields including a 180-character
            # edited title, even if JSON needs to escape every character.
            size = len(
                json.dumps(
                    [item["uid"], item["version"], locators[key]], ensure_ascii=False
                ).encode()
            )
            if size + 4096 > current_app.config["MAX_CONTENT_LENGTH"]:
                item["reason"] = (
                    "This calendar identifier is too long. Manage this event in Apple Calendar."
                )
                item["editor"] = None
            else:
                item["locator"] = locators[key]
        item.update(
            calendar=share["label"],
            member_ids=[share["member"]] if share["member"] else [],
        )
        events.append(item)
    info = dict(
        id=source,
        label=share["label"],
        member=share["member"],
        editable=editable,
        stale=state != "ok",
        complete=count == len(days),
        last_success=stamp,
    )
    return info, events


def timezone():
    return g.db.execute("SELECT timezone FROM settings").fetchone()[0]


def schedule():
    windows = ranges()
    days = dates(windows)
    db = g.db
    with db:
        db.execute("BEGIN IMMEDIATE")
        selected = sharing.shares()
        if not selected:
            return dict(events=[], calendars=[])

        # Distinguish identically labeled destinations even when only one
        # of them is currently readable or writable.
        def comparable(label):
            return " ".join(unicodedata.normalize("NFKC", label).casefold().split())

        names = dict(db.execute("SELECT id,name FROM members"))

        def caption(label, c):
            return comparable(label + " · " + names.get(c["member"], "Everyone"))

        labels = Counter(comparable(c["label"]) for c in selected.values())
        captions = Counter(caption(c["label"], c) for c in selected.values())
        reserved = set(labels)
        options = set(captions)
        for key, c in selected.items():
            if (
                labels[comparable(c["label"])] > 1
                or captions[caption(c["label"], c)] > 1
            ):
                prefix = c["label"] + " · " + key[:10]
                candidate = prefix
                index = 1
                while (
                    comparable(candidate) in reserved
                    or caption(candidate, c) in options
                ):
                    index += 1
                    candidate = f"{prefix} ({index})"
                c["label"] = candidate
                reserved.add(comparable(candidate))
                options.add(caption(candidate, c))
        row = sharing.reserve()
        zone = timezone()
    client, found, results = refresh(row, selected, windows, zone)
    denied = [
        k for k, (state, _) in results.items() if state in ("denied", "reconnect")
    ]
    sharing.recheck(
        row["revision"],
        write=True,
        observation=(row, denied),
        expected_zone=zone,
        client=client,
    )
    now = datetime.now(UTC).isoformat()
    events = []
    calendars = []
    attention = reconnect = superseded = False
    with db:
        if sharing.denied_lookup(client, row):
            results = dict.fromkeys(selected, ("reconnect", {}))
        for key, share in selected.items():
            state, objects = results[key]
            # A timeout is not an authoritative access decision. It must
            # neither advance the sequence nor mask an earlier denial.
            if (
                state != "stale"
                and not db.execute(
                    "UPDATE shared SET applied=? WHERE id=? AND applied<?",
                    (row["attempt"], key, row["attempt"]),
                ).rowcount
            ):
                superseded |= state == "ok"
                state = "stale"
            blocked = db.execute(
                "SELECT blocked FROM shared WHERE id=?", (key,)
            ).fetchone()[0]
            if state in ("denied", "reconnect") or blocked and state != "ok":
                attention = True
                reconnect |= state == "reconnect"
                sharing.purge(key)
                continue
            if state == "ok":
                replace(key, days, objects, now)
                db.execute(
                    "UPDATE shared SET last_success=?,blocked=0 WHERE id=?", (now, key)
                )
            info, items = snapshot(key, days, share, found.get(key), state)
            calendars.append(info)
            events.extend(items)
        visibility = sharing.visibility()
    if superseded:
        # Commit other sources' independent denials before requesting a retry.
        abort(409)
    return dict(
        visibility=visibility,
        session=household.browser_session(),
        revision=row["revision"],
        events=events,
        calendars=calendars,
        attention=attention,
        reconnect=reconnect,
        timezone=zone,
    )
