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


class NotSent(Unavailable):
    """No request bytes could have reached the provider."""


class Reconnect(Unavailable):
    pass


def canonical_path(path):
    # RFC 3986 section 6.2.2.2. Never decode reserved separators.
    def normalize(match):
        char = chr(int(match[0][1:], 16))
        if char.isascii() and (char.isalnum() or char in "-._~"):
            return char
        return match[0].upper()

    return re.sub(r"%[a-fA-F0-9]{2}", normalize, path)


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
    path = canonical_path(parts.path)
    if any(part in {".", ".."} for part in path.split("/")):
        raise Unavailable
    return "https://" + parts.hostname + path


def exchange(url, method, headers, body, timeout):
    parts = urlsplit(url)
    deadline = time.monotonic() + timeout
    conn = HTTPSConnection(parts.hostname, timeout=timeout)
    try:
        if method in ("PUT", "DELETE"):
            try:
                conn.connect()
            except (OSError, HTTPException):
                raise NotSent from None
            if time.monotonic() >= deadline:
                raise NotSent
        conn.request(method, parts.path, body, headers)
        response = conn.getresponse()
        if method in ("PUT", "DELETE"):
            # We always verify the object with a separate GET. A failure
            # reading an unused error body cannot obscure a known rejection.
            return response.status, {}, b""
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
    return root.tag == D + "error" and error_condition([root]) == "query"


def error_condition(errors, *, scoped=False):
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
    tags = {
        node.tag
        for error in errors
        for node in error.iter()
        if not (
            scoped
            and node.tag == D + "need-privileges"
            and node.find(".//" + D + "href") is not None
        )
    }
    if tags.intersection(
        {
            D + "need-privileges",
            D + "not-authenticated",
            D + "no-privilege",
            D + "permission-denied",
        }
    ):
        return "denied"
    return "query" if tags & known else None


class ReadDenied(Unavailable):
    pass


def missing_read_paths(root, base):
    for diagnostic in root.iter(D + "need-privileges"):
        for resource in diagnostic.findall(D + "resource") or [diagnostic]:
            if resource.find(".//" + D + "read") is None:
                continue
            links = resource.findall(D + "href")
            if not links:
                yield None
            for link in links:
                try:
                    yield urlsplit(target(base, link.text)).path.rstrip("/") + "/"
                except Unavailable:
                    yield ""  # Named but invalid, distinct from an unnamed denial.


def access_denied(row, parts, base, *, report=False):
    # A property inherits diagnostics on the enclosing response, never
    # explanations attached to a different property.
    for part in parts:
        errors = part.findall(D + "error")
        if part is not row:
            errors += row.findall(D + "error")
        condition = error_condition(errors, scoped=True)
        codes = {
            fields[1]
            for node in part.findall(D + "status")
            if len(fields := (node.text or "").split()) >= 2
        }
        if "401" in codes or condition == "denied":
            return True
        if (
            "403" in codes
            and condition != "query"
            and not any(
                (bool(path) if report else path is not None)
                for error in errors
                for path in missing_read_paths(error, base)
            )
        ):
            return True
    return False


def multistatus(data, discovery=None, *, report_url=None, lookup=None):
    try:
        root = ElementTree.fromstring(data, forbid_dtd=True)
    except (ParseError, DefusedXmlException, LookupError, ValueError):
        raise Unavailable from None
    if root.tag != D + "multistatus":
        raise Unavailable
    rows = root.findall(D + "response")
    errors = root.findall(D + "error")
    if error_condition(errors, scoped=True) == "denied":
        if report_url:
            raise ReadDenied
        raise Reconnect
    if discovery or lookup:
        client, url = discovery or (lookup[2], lookup[0])
        for error in errors:
            client.note_paths(error, url)
    if lookup:
        url, tag, client = lookup
        client.note_paths(root, url)
        for row in rows:
            parts = [
                row,
                *(
                    p
                    for p in row.findall(D + "propstat")
                    if p.find(D + "prop/" + tag) is not None
                ),
            ]
            removed = any(
                (node.text or "").split()[1:2] in (["404"], ["410"])
                for node in row.findall(D + "status")
            )
            if access_denied(row, parts, url) or removed:
                raise Reconnect
    if report_url:
        collection = urlsplit(report_url).path.rstrip("/") + "/"
        if any(
            path is None or path.startswith(collection)
            for path in missing_read_paths(root, report_url)
        ):
            raise ReadDenied
        for row in rows:
            # A denial can name an individual event or the collection,
            # and can be a property status for the requested event data.
            relevant = [
                row,
                *(
                    p
                    for p in row.findall(D + "propstat")
                    if p.find(D + "prop/" + C + "calendar-data") is not None
                ),
            ]
            blocked = access_denied(row, relevant, report_url, report=True)
            for href in row.findall(D + "href"):
                try:
                    path = (
                        urlsplit(target(report_url, href.text)).path.rstrip("/") + "/"
                    )
                except Unavailable:
                    continue
                if path.startswith(collection) and blocked:
                    raise ReadDenied
                if path == collection and any(
                    (node.text or "").split()[1:2] in (["404"], ["410"])
                    for node in row.findall(D + "status")
                ):
                    raise ReadDenied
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
        discovery[0].partial |= incomplete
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
        self.denied_paths = set()
        self.legacy_account = self.identity = None
        self.lookup_paths = set()
        self.partial = False
        self.deadline = time.monotonic() + 11
        self.may_have_written = False

    def remember_lookup(self, url):
        path = urlsplit(url).path.rstrip("/") + "/"
        if path in self.denied_paths:
            raise Reconnect
        self.lookup_paths.add(path)

    def request(self, method, url, body=b"", headers=None):
        url = target(ROOT, url)
        auth = base64.b64encode(":".join(self._credentials).encode()).decode()
        headers = {**(headers or {}), "Authorization": "Basic " + auth}
        if method == "PROPFIND":
            self.remember_lookup(url)
        try:
            for _ in range(4):
                remaining = self.deadline - time.monotonic()
                if remaining <= 0:
                    raise Unavailable
                mutation = method in ("PUT", "DELETE")
                if mutation:
                    self.may_have_written = True
                code, fields, data = exchange(
                    url, method, headers, body, min(remaining, 5)
                )
                # DAV 507 (RFC 4918 §11.5) is an explicit storage rejection.
                # Keep conflicts and uncertain gateway outcomes protected.
                if mutation and (
                    400 <= code < 500
                    and code not in (409, 412)
                    or code in (501, 505, 507)
                ):
                    self.may_have_written = False
                if code == 401:
                    raise Reconnect
                if code in (301, 302, 307, 308) and method == "PROPFIND":
                    url = target(url, fields.get("location"))
                    self.remember_lookup(url)
                    continue
                return url, code, fields, data
        except NotSent:
            if method in ("PUT", "DELETE"):
                self.may_have_written = False
            raise
        except (OSError, HTTPException, ValueError, UnicodeError, OverflowError):
            raise Unavailable from None
        raise Unavailable

    def note_paths(self, root, url):
        for path in missing_read_paths(root, url):
            if (
                path is None
                or path in self.lookup_paths
                or path == urlsplit(url).path.rstrip("/") + "/"
            ):
                raise Reconnect
            if path:
                self.denied_paths.add(path)
            else:
                self.partial = True

    def apply_paths(self, account):
        for path in self.denied_paths:
            # The initial lookup can fail before we learn the principal URL.
            if digest(path.rstrip("/")) == account:
                raise Reconnect
            self.denied.add(digest(account + "\n" + path))
            self.denied.add(
                digest(account + "\n" + path.rstrip("/").rpartition("/")[0] + "/")
            )

    def propfind(self, url, properties_xml, depth=0, lookup=None):
        body = f'<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop>{properties_xml}</d:prop></d:propfind>'.encode()
        actual, code, headers, data = self.request(
            "PROPFIND",
            url,
            body,
            {"Depth": str(depth), "Content-Type": "application/xml; charset=utf-8"},
        )
        if code == 403:
            try:
                error = ElementTree.fromstring(data, forbid_dtd=True)
            except (ParseError, DefusedXmlException, LookupError, ValueError):
                raise Reconnect from None
            if (
                error.tag == D + "error"
                and error_condition([error], scoped=True) != "denied"
                and (targets := list(missing_read_paths(error, actual)))
                and None not in targets
            ):
                if not depth:
                    self.note_paths(error, actual)
                    raise Unavailable
                # Process a scoped HTTP failure like a partial home listing.
                self.partial = True
                return actual, [error]
        if code == 403 and query_error(data):
            raise Unavailable
        if code in (403, 404, 410):
            raise Reconnect
        if code != 207:
            raise Unavailable
        rows = multistatus(
            data,
            (self, actual) if depth else None,
            lookup=(actual, lookup, self) if lookup else None,
        )
        if "content-range" in headers:
            if not depth:
                raise Unavailable
            self.partial = True
        return actual, rows

    def link(self, url, name, tag):
        actual, rows = self.propfind(url, f"<{name}/>", lookup=tag)
        if len(rows) != 1:
            raise Unavailable
        prop = properties(rows[0]).get(tag)
        if prop is None:
            raise Unavailable
        href = prop.findtext(D + "href")
        url = target(actual, href)
        self.remember_lookup(url)
        if tag == D + "current-user-principal":
            self.legacy_account = digest(
                urlsplit(urljoin(actual, href)).path.rstrip("/")
            )
        return url

    def discover(self):
        principal = self.link(
            ROOT, "d:current-user-principal", D + "current-user-principal"
        )
        # iCloud principals use a stable account path. The email used to
        # authenticate and the numbered serving host can both change.
        path = urlsplit(principal).path.rstrip("/")
        if not path:
            raise Unavailable
        account = self.identity = digest(path)
        self.apply_paths(account)
        home = self.link(principal, "c:calendar-home-set", C + "calendar-home-set")
        actual, rows = self.propfind(
            home,
            "<d:resourcetype/><d:displayname/><d:current-user-privilege-set/><c:supported-calendar-component-set/>",
            1,
        )
        self.apply_paths(account)
        if not rows:
            raise Unavailable
        found = {}
        self.raw_paths = {}
        home_ok = False
        parents = set()

        def deny_path(path):
            if path in self.lookup_paths:
                raise Reconnect
            self.denied_paths.add(path)
            # A diagnostic may refer to the collection or a resource inside it,
            # even if the listing omitted the owning calendar entirely.
            self.denied.add(digest(account + "\n" + path))
            parent = path.rstrip("/").rpartition("/")[0] + "/"
            if parent != urlsplit(actual).path.rstrip("/") + "/":
                self.denied.add(digest(account + "\n" + parent))

        for row in rows:
            # Process resource statuses and read denials before optional
            # metadata. An RFC 4918 status can cover several hrefs.
            propstats = row.findall(D + "propstat")
            relevant = [
                row,
                *(
                    p
                    for p in propstats
                    if p.find(D + "prop/" + D + "resourcetype") is not None
                ),
            ]
            # The resource status and its resource-type propstat may
            # share diagnostics. Treat all explicit denials as authoritative.
            condition = error_condition(
                (error for part in relevant for error in part.findall(D + "error")),
                scoped=True,
            )
            codes = {
                parts[1]
                for part in relevant
                for node in part.findall(D + "status")
                if len(parts := (node.text or "").split()) >= 2
            }
            if condition == "denied":
                codes.add("403")
            if condition == "query":
                codes.discard("403")
                codes.add("query")
            grants = [
                {priv.tag for priv in group.findall(D + "privilege/*")}
                for stat in propstats
                if success(stat)
                for group in stat.findall(
                    D + "prop/" + D + "current-user-privilege-set"
                )
            ]
            # Failure to inspect an optional property need not deny access.
            # A missing DAV:read grant explicitly named in any diagnostic does.
            missing_read = False
            for path in missing_read_paths(row, actual):
                if path == "":
                    self.partial = True
                elif path is None:
                    missing_read = True
                elif (
                    path in self.lookup_paths
                    or path == urlsplit(actual).path.rstrip("/") + "/"
                ):
                    raise Reconnect
                else:
                    deny_path(path)
            removed = any(
                (node.text or "").split()[1:2] in (["404"], ["410"])
                for node in row.findall(D + "status")
            )
            read_denied = (
                missing_read
                or access_denied(row, relevant, actual)
                or any(
                    not rights.intersection({D + "read", D + "all"})
                    for rights in grants
                )
            )
            denied = removed or read_denied
            links = row.findall(D + "href")
            if (
                "507" in codes
                or row.find(".//" + D + "number-of-matches-within-limits") is not None
            ):
                self.partial = True
            if not links:
                self.partial = True
                continue
            for link in links:
                try:
                    url = target(actual, link.text).rstrip("/") + "/"
                except Unavailable:
                    self.partial = True
                    continue
                key = digest(account + "\n" + urlsplit(url).path)
                parent = urlsplit(url).path.rstrip("/").rpartition("/")[0] + "/"
                parents.add(digest(account + "\n" + parent))
                is_home = urlsplit(url).path.rstrip("/") == urlsplit(
                    actual
                ).path.rstrip("/")
                if denied:
                    if is_home:
                        raise Reconnect
                    if read_denied:
                        deny_path(urlsplit(url).path)
                    else:
                        # An exact removal can revoke a lookup URL. Unlike
                        # a read denial it says nothing about a parent.
                        self.denied_paths.add(urlsplit(url).path)
                        self.denied.add(key)
                elif len(links) > 1 or codes - {"200"}:
                    self.incomplete.add(key)
                    if is_home:
                        self.partial = True
            if denied or len(links) != 1 or codes - {"200"}:
                continue
            try:
                url = target(actual, links[0].text).rstrip("/") + "/"
                props = properties(row)
            except Unavailable:
                self.partial = True
                continue
            kind = props.get(D + "resourcetype")
            if kind is None:
                self.incomplete.add(key)
                if is_home:
                    self.partial = True
                continue
            if is_home:
                home_ok = kind.find(D + "collection") is not None
                if not home_ok:
                    self.partial = True
                continue
            if kind.find(C + "calendar") is None:
                self.denied.add(key)
                continue
            rights = grants[0] if grants else set()
            writable = (
                bool(rights & {D + "all", D + "write"})
                or {D + "write-content", D + "bind", D + "unbind"} <= rights
            )
            components = props.get(C + "supported-calendar-component-set")
            if components is not None and not any(
                c.get("name", "").upper() == "VEVENT"
                for c in components.findall(C + "comp")
            ):
                self.denied.add(key)
                continue
            if key in found:
                self.incomplete.add(key)
                continue
            label = props.get(D + "displayname")
            title = label.text if label is not None else ""
            if not title or any(
                secret.casefold() in title.casefold() for secret in self._credentials
            ):
                title = "Calendar " + key[:6]
            self.raw_paths[key] = (
                urlsplit(urljoin(actual, links[0].text)).path.rstrip("/") + "/"
            )
            found[key] = Collection(key, url, title[:180], True, writable)
        # A child entry is evidence that its omitted collection was not listed reliably.
        self.incomplete.update(parents - found.keys() - self.denied)
        self.partial |= not home_ok
        for key in self.incomplete | self.denied:
            found.pop(key, None)
        return account, found
