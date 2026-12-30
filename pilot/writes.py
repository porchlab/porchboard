"""Conditional operations on one selected calendar object, never an occurrence."""

import json
import re
import time
from datetime import UTC, date, datetime, timedelta
from typing import NamedTuple
from urllib.parse import unquote, urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

from cryptography.fernet import InvalidToken
from flask import abort, g, request

from . import caldav, household, sharing, sync
from .ical import Resource, in_zone, new_event


def time_basis(event, key):
    value = event[key].dt
    if not isinstance(value, datetime):
        return "All day"
    if value.tzinfo is None:
        return "Floating time"
    return str(event[key].params.get("TZID") or "UTC")


def conflict(current=None):
    if current is None:
        return {
            "error": "The original event is missing or moved. Refresh and check iCloud before retrying."
        }, 409
    return {
        "error": "This event changed in iCloud. Compare your draft below, then reopen the latest event before editing.",
        "current": dict(
            **current.fields(current.master),
            series=current.series,
            time_basis=[
                time_basis(current.master, k)
                for k in ("DTSTART", "DTEND")
                if k in current.master
            ],
            recurrence=current.recurrence_summary(),
            reason=current.reason,
        ),
    }, 409


def parse(draft, zone):
    title = draft["title"]
    if (
        not isinstance(title, str)
        or not title.strip()
        or len(title) > 180
        or re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", title)
    ):
        raise ValueError
    all_day = draft["all_day"]
    if type(all_day) is not bool:
        raise ValueError

    def local(key):
        text = draft[key]
        if not isinstance(text, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
            + ("" if all_day else r"T[0-9]{2}:[0-9]{2}(?::00)?"),
            text,
        ):
            raise ValueError
        if all_day:
            return date.fromisoformat(text)
        value = datetime.fromisoformat(text)
        in_zone(value, zone)
        return value

    start, end = local("start"), local("end")
    if start >= end or start.year < 2 or end.year > 9998:
        raise ValueError
    return title, start, end


def read(client, calendar, url, key, zone):
    _, code, headers, raw = client.request(
        "GET", url, headers={"Accept": "text/calendar"}
    )
    if code in (404, 410):
        return None
    if code == 403:
        raise caldav.ReadDenied
    if (
        code != 200
        or "content-range" in headers
        or not sync.strong(headers.get("etag"))
    ):
        raise caldav.Unavailable
    try:
        return Resource(raw, calendar.id, key, headers["etag"], zone.key)
    except Exception:
        # XML reports need not preserve the original bytes. Never rewrite
        # from the cache or expose a parser diagnostic containing a payload.
        raise caldav.Unavailable from None


class Location(NamedTuple):
    url: str
    key: str
    uid: str
    already_sent: bool = False
    renamed: bool = False


def locate(draft, calendar, creating):
    if creating:
        receipt = g.db.execute(
            "SELECT * FROM submissions WHERE id=?", (draft["submission"],)
        ).fetchone()
        if not receipt or receipt["source"] != calendar.id:
            abort(409)
        leaf = receipt["uid"] + ".ics"
        return Location(
            calendar.url + leaf,
            household.digest(leaf),
            receipt["uid"],
            bool(receipt["confirmed"] or receipt["dispatched"]),
        )
    token = draft.get("locator")
    if not isinstance(token, str):
        abort(403)
    try:
        record = json.loads(sharing.vault().decrypt(token.encode()))
    except (ValueError, InvalidToken, OSError):
        abort(409)
    if len(record) != 2 or record[0] != sync.locator_binding(draft):
        abort(409)
    # Always check the authenticated path, even on cache hits. ETags
    # identify versions at one URL only.
    original = record[1]
    item = g.db.execute(
        "SELECT * FROM resources WHERE source=? AND uid=?",
        (calendar.id, draft["uid"]),
    ).fetchone()
    if not item:
        item = dict(resource=draft["resource"], uid=draft["uid"], path=original)
    url = caldav.target(calendar.url, item["path"])
    leaf = unquote(url[len(calendar.url) :], errors="strict")
    if (
        not url.startswith(calendar.url)
        or not leaf
        or "/" in leaf
        or "\\" in leaf
        or household.digest(url[len(calendar.url) :]) != item["resource"]
    ):
        abort(409)
    return Location(
        url, item["resource"], item["uid"], renamed=(urlsplit(url).path != original)
    )


def prepare(draft, zone, previous, uid):
    title, start, end = parse(draft, zone)
    if previous:
        raw = previous.rewrite(title, start, end)
    else:
        weekly = draft.get("weekly", False)
        if type(weekly) is not bool:
            raise ValueError
        if isinstance(start, datetime):
            start, end = in_zone(start, zone), in_zone(end, zone)
        raw = new_event(uid, title, start, end, weekly)
    candidate = Resource(raw, "", "", "", zone.key)
    if (
        candidate.reason
        or candidate.uid != uid
        or candidate.fields(candidate.master)["title"] != title
    ):
        raise ValueError
    first = date(start.year, start.month, start.day)
    if not candidate.between(
        first, min(first + timedelta(days=62), date(9998, 12, 31))
    ):
        raise ValueError
    return candidate


def same(actual, expected):
    if not actual or actual.uid != expected.uid or actual.reason:
        return False
    for key in ("DTSTART", "DTEND"):
        left, right = actual.master[key].dt, expected.master[key].dt
        if type(left) is not type(right):
            return False
        if isinstance(left, datetime):
            if bool(left.tzinfo) != bool(right.tzinfo):
                return False
            if left.tzinfo and left.astimezone(UTC) != right.astimezone(UTC):
                return False
            if expected.series and time_basis(actual.master, key) != time_basis(
                expected.master, key
            ):
                return False
    return actual.fields(actual.master) == expected.fields(
        expected.master
    ) and actual.master.get("RRULE") == expected.master.get("RRULE")


def forget(source, key):
    g.db.execute(
        """DELETE FROM coverage WHERE source=? AND day IN
        (SELECT day FROM occurrences WHERE source=? AND resource=?)""",
        (source, source, key),
    )
    g.db.execute("DELETE FROM resources WHERE source=? AND resource=?", (source, key))


def remember(draft, url, resource):
    """Replace just this object. Never declare a whole range refreshed on PUT."""
    source, key, version = (
        resource.identity[k] for k in ("source", "resource", "version")
    )
    for old in g.db.execute(
        "SELECT resource FROM resources WHERE source=? AND (resource=? OR uid=?)",
        (source, key, resource.uid),
    ).fetchall():
        forget(source, old[0])
    g.db.execute(
        "INSERT INTO resources VALUES(?,?,?,?,?)",
        (source, key, urlsplit(url).path, resource.uid, version),
    )
    first = date.fromisoformat(draft["start"][:10])
    last = min(first + timedelta(days=62), date(9998, 12, 31))
    if first < last:
        for event in resource.between(first, last):
            for day in sync.dates([(first, last)]):
                if sync.overlaps(event, day):
                    g.db.execute(
                        "INSERT INTO occurrences VALUES(?,?,?,?)",
                        (source, key, day, json.dumps(event)),
                    )


def send(client, calendar, draft, zone, location, previous, candidate):
    url, key, uid = location.url, location.key, location.uid
    creating = request.method == "POST"
    deleting = request.method == "DELETE"
    if creating and previous:
        if not same(previous, candidate):
            return conflict(previous)
        remember(draft, url, previous)
        return {"ok": True, "reconciled": True}
    if location.already_sent:
        return {
            "error": "This submission was already attempted. Check Apple Calendar for a move or deletion before creating another event. Nothing was resent."
        }, 409
    if time.time() >= g.expires:
        abort(401)
    headers = {"If-None-Match": "*"} if creating else {"If-Match": draft["version"]}
    if not deleting:
        headers["Content-Type"] = "text/calendar; charset=utf-8"
    try:
        _, code, _, _ = client.request(
            "DELETE" if deleting else "PUT",
            url,
            b"" if deleting else candidate.raw,
            headers,
        )
    except caldav.Reconnect:
        raise
    except caldav.Unavailable:
        if not client.may_have_written:
            raise
        code = None  # Ambiguous delivery. Read back, never send a second mutation here.
    if code == 507:
        return {
            "error": "iCloud has insufficient storage. Free space before retrying this draft."
        }, 507
    if code == 429:
        return {"error": "iCloud is busy. Retry this draft later."}, 429
    if code == 403:
        return {"error": "iCloud denied this change. Check calendar permissions."}, 403
    if code in (404, 410):
        forget(calendar.id, key)
        return conflict()
    if creating and code in (200, 201, 204):
        # A later read may fail, or another device may move/delete the
        # new object. Never replay an acknowledged create in that case.
        sync.observe_uid(uid)
    if deleting and code in (200, 204):
        forget(calendar.id, key)
        return {"ok": True}
    if not client.may_have_written or (
        code not in (None, 200, 201, 204, 409, 412) and code < 500
    ):
        raise caldav.Unavailable
    if code not in (409, 412):
        # Keep the opaque path for a manual retry. If the reply was lost,
        # withhold superseded occurrences until verification or refresh.
        g.db.execute(
            "DELETE FROM coverage WHERE source=? AND day IN (SELECT day FROM occurrences WHERE source=? AND resource=?)",
            (calendar.id, calendar.id, key),
        )
        g.db.execute(
            "DELETE FROM occurrences WHERE source=? AND resource=?", (calendar.id, key)
        )
    actual = read(client, calendar, url, key, zone)
    if actual:
        sync.observe_uid(actual.uid)
    if code in (409, 412) and not (creating and same(actual, candidate)):
        return conflict(actual)
    if deleting:
        if actual and actual.identity["version"] != draft["version"]:
            return conflict(actual)
        raise caldav.Unavailable
    if (
        not creating
        and actual
        and actual.identity["version"] == draft["version"]
        and code not in (200, 201, 204)
    ):
        raise caldav.Unavailable
    if not same(actual, candidate):
        if actual and (creating or actual.identity["version"] != draft.get("version")):
            return conflict(actual)
        raise caldav.Unavailable
    remember(draft, url, actual)
    return {"ok": True}, 201 if creating else 200


def mutate():
    draft = household.payload()
    if draft.get("session") != household.browser_session():
        return {
            "error": "The browser session changed. Verify access again.",
            "session_changed": True,
        }, 409
    source = draft.get("source")
    if not isinstance(source, str) or not re.fullmatch("[0-9a-f]{64}", source):
        abort(400)
    selected = sharing.shares().get(source)
    if not selected or not selected["edits"]:
        abort(403)
    zone = ZoneInfo(sync.timezone())
    if draft.get("revision") != sharing.revision() or draft.get("timezone") != zone.key:
        abort(409)
    creating = request.method == "POST"
    deleting = request.method == "DELETE"
    if deleting and draft.get("confirm_delete") is not True:
        abort(400)
    if creating:
        submission = draft.get("submission")
        if not isinstance(submission, str) or not re.fullmatch(
            "[a-f0-9-]{36}", submission
        ):
            abort(400)
        g.db.execute(
            "INSERT INTO submissions(id,source,uid) VALUES(?,?,?) ON CONFLICT(id) DO NOTHING",
            (submission, source, str(uuid4())),
        )
    elif not sync.strong(draft.get("version")) or any(
        not isinstance(draft.get(k), str) or re.search(r"[\ud800-\udfff]", draft[k])
        for k in ("resource", "uid")
    ):
        abort(400)
    row = sharing.reserve()
    g.db.commit()
    try:
        client, found = sharing.discover(row)
    except caldav.Reconnect:
        sharing.observe(row, None, {})
        raise
    sharing.observe(row, client, found)
    calendar = found.get(source)
    if not calendar and not sharing.inaccessible(client, source, found):
        raise caldav.Unavailable
    if not sharing.allowed(selected, calendar):
        abort(403)
    location = locate(draft, calendar, creating)
    url, key, uid = location.url, location.key, location.uid
    try:
        previous = read(client, calendar, url, key, zone)
    except caldav.Reconnect:
        sharing.observe(row, None, {})
        raise
    except caldav.ReadDenied:
        client.denied.add(source)
        sharing.observe(row, client, found)
        abort(403)
    if creating and previous and previous.uid == uid:
        # Record the observation independently of form validation and
        # conflict handling. A later deletion must never cause a replay.
        with g.db:
            sync.observe_uid(uid)
        location = location._replace(already_sent=True)
    sharing.recheck(row["revision"], write=True, expected_zone=zone.key)
    claimed = False
    try:
        with g.db:
            # Serialize the final permission check and dispatch against local
            # revocation. Fence out earlier REPORTs even when responses cross.
            state = g.db.execute(
                "SELECT blocked,applied FROM shared WHERE id=?", (source,)
            ).fetchone()
            if state["blocked"] or sharing.denied_lookup(client, row):
                abort(403)
            if state["applied"] > row["attempt"]:
                return {
                    "error": "The calendar refreshed during this request. Retry your draft to check the latest version."
                }, 409
            if locate(draft, calendar, creating) != location:
                return conflict()
            if not creating:
                if not previous or previous.uid != uid:
                    return conflict()
                if (
                    location.renamed
                    or key != draft["resource"]
                    or previous.identity["version"] != draft["version"]
                ):
                    return conflict(previous)
                if (
                    previous.reason
                    or previous.series
                    and draft.get("whole_series") is not True
                ):
                    abort(403)
            try:
                candidate = (
                    None
                    if deleting
                    else prepare(draft, zone, None if creating else previous, uid)
                )
            except (KeyError, TypeError, ValueError, OverflowError):
                abort(400)
            if creating and not previous and not location.already_sent:
                # Claim a single dispatch durably. A missing object on retry
                # could have moved to an unshared collection. Never replay it.
                g.db.execute("UPDATE submissions SET dispatched=1 WHERE uid=?", (uid,))
                g.db.commit()
                claimed = True
                sharing.recheck(row["revision"], write=True, expected_zone=zone.key)
                current = g.db.execute(
                    "SELECT blocked,applied FROM shared WHERE id=?", (source,)
                ).fetchone()
                if current["blocked"] or sharing.denied_lookup(client, row):
                    abort(403)
                if current["applied"] > row["attempt"]:
                    return {"error": "Calendar refreshed. Retry your draft."}, 409
                if g.db.execute(
                    "SELECT confirmed FROM submissions WHERE uid=?", (uid,)
                ).fetchone()[0]:
                    return conflict()
            barrier = sharing.reserve()
            g.db.execute(
                "UPDATE shared SET applied=? WHERE id=?", (barrier["attempt"], source)
            )
            client.deadline = min(client.deadline, time.monotonic() + 4)
            try:
                return send(
                    client, calendar, draft, zone, location, previous, candidate
                )
            except caldav.Reconnect:
                for key in sharing.shares():
                    sharing.purge(key)
                return {
                    "error": "Reconnect iCloud. Check the calendar before retrying."
                }, 424
            except caldav.ReadDenied:
                sharing.purge(source)
                return {
                    "error": "Read access changed. Check calendar permissions."
                }, 403
            except caldav.Unavailable:
                return {
                    "error": "iCloud could not confirm the change. Check the calendar before retrying."
                }, 503
    finally:
        # Outside the dispatch transaction so even an authorization abort
        # rolls back before we release a claim that could not have been sent.
        if claimed and not client.may_have_written:
            with g.db:
                g.db.execute(
                    "UPDATE submissions SET dispatched=0 WHERE uid=? AND confirmed=0",
                    (uid,),
                )
