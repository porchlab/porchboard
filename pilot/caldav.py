"""Minimal iCloud DAV transport. Only the server knows credentials and hrefs."""

import base64
import re
import time
from dataclasses import dataclass
from http.client import HTTPException, HTTPSConnection
from urllib.parse import urljoin, urlsplit
from xml.etree.ElementTree import ParseError

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from .household import digest

D = "{DAV:}"
C = "{urn:ietf:params:xml:ns:caldav}"
ROOT = "https://caldav.icloud.com/"
LIMIT = 8 * 1024 * 1024


class Unavailable(Exception):
    """Only fixed messages cross the provider boundary."""


class Reconnect(Unavailable):
    pass


def target(base, href):
    if not href or any(ord(c) < 33 or c == "\\" for c in href):
        raise Unavailable
    try:
        parts = urlsplit(urljoin(base, href))
        port = parts.port
    except ValueError:
        raise Unavailable from None
    if (
        parts.scheme != "https"
        or parts.username is not None
        or port not in (None, 443)
        or not re.fullmatch(r"(?:p[0-9]+-)?caldav\.icloud\.com", parts.hostname or "")
        or parts.query
        or parts.fragment
        or not parts.path.startswith("/")
        or parts.path.startswith("//")
    ):
        raise Unavailable
    return "https://" + parts.hostname + parts.path


def exchange(url, method, headers, body, timeout):
    parts = urlsplit(url)
    deadline = time.monotonic() + timeout
    conn = HTTPSConnection(parts.hostname, timeout=timeout)
    try:
        conn.request(method, parts.path, body, headers)
        response = conn.getresponse()
        data = bytearray()
        while len(data) <= LIMIT:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Unavailable
            if conn.sock:
                conn.sock.settimeout(remaining)
            chunk = response.read1(min(65536, LIMIT + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
        if len(data) > LIMIT or (response.length is not None and response.length != 0):
            raise Unavailable
        return (
            response.status,
            {k.lower(): v for k, v in response.getheaders()},
            bytes(data),
        )
    finally:
        conn.close()


def query_error(data):
    try:
        root = ElementTree.fromstring(data, forbid_dtd=True)
    except (ParseError, DefusedXmlException, LookupError, ValueError):
        return False
    known = {
        D + "number-of-matches-within-limits",
        C + "supported-filter",
        C + "valid-filter",
        C + "valid-calendar-data",
        C + "supported-calendar-data",
        C + "valid-timezone",
        C + "supported-collation",
        D + "supported-report",
    }
    return (
        root.tag == D + "error"
        and bool(len(root))
        and all(e.tag in known for e in root)
    )


def multistatus(data, discovery=None):
    try:
        root = ElementTree.fromstring(data, forbid_dtd=True)
    except (ParseError, DefusedXmlException, LookupError, ValueError):
        raise Unavailable from None
    if root.tag != D + "multistatus":
        raise Unavailable
    rows = root.findall(D + "response")
    incomplete = (
        bool((root.text or "").strip())
        or any(
            child.tag not in {D + "response", D + "responsedescription"}
            or (child.tail or "").strip()
            for child in root
        )
        or (not rows and len(root) > 0)
    )
    if discovery is not None:
        # A bad sibling must not erase a confirmed denial on another row.
        discovery.partial |= incomplete
    elif incomplete or any(len(row.findall(D + "href")) != 1 for row in rows):
        raise Unavailable
    return rows


def success(node):
    return node.findtext(D + "status", "").split()[1:2] == ["200"]


def properties(response):
    props = {}
    for entry in response.findall(D + "propstat"):
        prop = entry.find(D + "prop")
        if success(entry) and prop is not None:
            for child in prop:
                if child.tag in props:
                    raise Unavailable
                props[child.tag] = child
    return props


@dataclass(frozen=True)
class Collection:
    id: str
    url: str
    title: str
    readable: bool
    writable: bool


class Client:
    def __init__(self, account, password):
        self._credentials = (account, password)
        self.incomplete = set()
        self.denied = set()
        self.partial = False
        self.deadline = time.monotonic() + 11

    def request(self, method, url, body=b"", headers=None):
        url = target(ROOT, url)
        auth = base64.b64encode(":".join(self._credentials).encode()).decode()
        headers = {**(headers or {}), "Authorization": "Basic " + auth}
        try:
            for _ in range(4):
                remaining = self.deadline - time.monotonic()
                if remaining <= 0:
                    raise Unavailable
                code, fields, data = exchange(
                    url, method, headers, body, min(remaining, 5)
                )
                if code == 401:
                    raise Reconnect
                if code in (301, 302, 307, 308) and method == "PROPFIND":
                    url = target(url, fields.get("location"))
                    continue
                return url, code, fields, data
        except (OSError, HTTPException, ValueError, UnicodeError, OverflowError):
            raise Unavailable from None
        raise Unavailable

    def propfind(self, url, properties_xml, depth=0):
        body = f'<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop>{properties_xml}</d:prop></d:propfind>'.encode()
        actual, code, headers, data = self.request(
            "PROPFIND",
            url,
            body,
            {"Depth": str(depth), "Content-Type": "application/xml; charset=utf-8"},
        )
        if code == 403 and query_error(data):
            raise Unavailable
        if code in (403, 410):
            raise Reconnect
        if code != 207:
            raise Unavailable
        if "content-range" in headers:
            if not depth:
                raise Unavailable
            self.partial = True
        return actual, multistatus(data, self if depth else None)

    def link(self, url, name, tag):
        actual, rows = self.propfind(url, f"<{name}/>")
        if len(rows) != 1:
            raise Unavailable
        prop = properties(rows[0]).get(tag)
        if prop is None:
            raise Unavailable
        return target(actual, prop.findtext(D + "href"))

    def discover(self):
        principal = self.link(
            ROOT, "d:current-user-principal", D + "current-user-principal"
        )
        home = self.link(principal, "c:calendar-home-set", C + "calendar-home-set")
        # iCloud principals use a stable account path. The email used to
        # authenticate and the numbered serving host can both change.
        path = urlsplit(principal).path.rstrip("/")
        if not path:
            raise Unavailable
        account = digest(path)
        actual, rows = self.propfind(
            home,
            "<d:resourcetype/><d:displayname/><d:current-user-privilege-set/><c:supported-calendar-component-set/>",
            1,
        )
        if not rows:
            raise Unavailable
        found = {}
        home_ok = False
        for row in rows:
            try:
                if len(row.findall(D + "href")) != 1:
                    raise Unavailable
                url = target(actual, row.findtext(D + "href")).rstrip("/") + "/"
            except Unavailable:
                self.partial = True
                continue
            key = digest(account + "\n" + urlsplit(url).path)
            # Optional properties commonly have a separate 404 propstat.
            # Only the row or its resource type establishes removal.
            relevant = [
                row,
                *(
                    p
                    for p in row.findall(D + "propstat")
                    if p.find(D + "prop/" + D + "resourcetype") is not None
                ),
            ]
            codes = {
                parts[1]
                for p in relevant
                if len(parts := p.findtext(D + "status", "").split()) >= 2
            }
            if codes & {"403", "404", "410"}:
                self.denied.add(key)
                found.pop(key, None)
                if url.rstrip("/") == actual.rstrip("/"):
                    raise Reconnect
                continue
            if key in self.denied:
                continue
            try:
                props = properties(row)
            except Unavailable:
                self.incomplete.add(key)
                continue
            kind = props.get(D + "resourcetype")
            permissions = props.get(D + "current-user-privilege-set")
            grants = (
                set()
                if permissions is None
                else {
                    p.tag for item in permissions.findall(D + "privilege") for p in item
                }
            )
            readable = (
                permissions is None or D + "read" in grants or D + "all" in grants
            )
            writable = readable and (
                bool(grants & {D + "all", D + "write"})
                or {D + "write-content", D + "bind", D + "unbind"} <= grants
            )
            if kind is None or codes - {"200"}:
                if not readable:
                    self.denied.add(key)
                    found.pop(key, None)
                    continue
                self.incomplete.add(key)
                if url.rstrip("/") == actual.rstrip("/"):
                    self.partial = True
                continue
            if (
                url.rstrip("/") == actual.rstrip("/")
                and kind.find(D + "collection") is not None
            ):
                home_ok = True
            if kind.find(C + "calendar") is None:
                self.denied.add(key)
                continue
            components = props.get(C + "supported-calendar-component-set")
            if components is not None and not any(
                c.get("name", "").upper() == "VEVENT"
                for c in components.findall(C + "comp")
            ):
                self.denied.add(key)
                continue
            if key in found:
                if not readable or not found[key].readable:
                    self.denied.add(key)
                self.incomplete.add(key)
                continue
            label = props.get(D + "displayname")
            title = label.text if label is not None else ""
            if not title or any(
                secret.casefold() in title.casefold() for secret in self._credentials
            ):
                title = "Calendar " + key[:6]
            found[key] = Collection(key, url, title[:180], readable, writable)
        self.partial |= not home_ok
        for key in self.incomplete | self.denied:
            found.pop(key, None)
        return account, found
