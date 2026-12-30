"""In-process simulated provider. No network or real accounts."""

import base64
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

from pilot import caldav, create_app, household

ACCOUNT = "fixture@example.invalid"
PASSWORD = "test-" * 3 + "only"
LOGIN = dict(account=ACCOUNT, app_password=PASSWORD)
ENDPOINT = "/api/connection"
SCHEDULE = "/api/events?start=2026-03-01&end=2026-04-01"


def response(href, props):
    return f"<d:response><d:href>{escape(href)}</d:href><d:propstat><d:prop>{props}</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"


def multi(rows):
    return (
        207,
        {},
        (
            '<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
            + rows
            + "</d:multistatus>"
        ).encode(),
    )


class Server:
    def __init__(self):
        self.account = ACCOUNT
        self.password = PASSWORD
        self.principal = "/123/principal/"
        self.access = {
            "green": "write",
            "blue": "read",
            "grey": "unknown",
            "private": "write",
            "tasks": "write",
        }
        self.names = {key: key.title() for key in self.access}
        self.redirect = "https://p12-caldav.icloud.com/root/"
        self.calls = []
        self.files = {key: {} for key in self.access}
        self.failures = {}
        self.queries = []
        self.incomplete = set()
        self.mutations = []
        self.serial = 100

    def object(self, method, path, headers, body):
        if method in ("PUT", "GET", "DELETE"):
            _, home, key, name = path.split("/")
            assert home == "home" and name
            current = self.files[key].get(name)
            if method == "GET":
                return (
                    (200, {"etag": current[0]}, current[1])
                    if current
                    else (404, {}, b"")
                )
            self.mutations.append(
                (
                    method,
                    key,
                    name,
                    headers.get("If-Match"),
                    headers.get("If-None-Match"),
                )
            )
            if self.access[key] != "write":
                return 403, {}, b""
            if headers.get("If-None-Match") == "*":
                assert method == "PUT"
                if current:
                    return 412, {}, b""
            else:
                assert "If-Match" in headers
                if not current or headers["If-Match"] != current[0]:
                    return 412, {}, b""
            if method == "DELETE":
                del self.files[key][name]
                return 204, {}, b""
            self.serial += 1
            etag = f'"v{self.serial}"'
            self.files[key][name] = etag, body
            return (204 if current else 201), {"etag": etag}, b""
        assert method == "REPORT"
        assert headers["Depth"] == "1"
        key = path.split("/")[2]
        self.queries.append((key, body.decode()))
        failure = self.failures.get(key)
        if type(failure) is int:
            return failure, {}, b""
        rows = ""
        for name, (version, raw) in self.files[key].items():
            rows += response(
                path + name,
                f"<d:getetag>{escape(version)}</d:getetag><c:calendar-data>{escape(raw.decode())}</c:calendar-data>",
            )
        if failure == "partial":
            rows += f"<d:response><d:href>{path}lost.ics</d:href><d:status>HTTP/1.1 507 Insufficient Storage</d:status></d:response>"
        return multi(rows)

    def exchange(self, url, method, headers, body, timeout):
        self.calls.append((method, url))
        supplied = base64.b64decode(headers["Authorization"].split()[1]).decode()
        if supplied != self.account + ":" + self.password:
            return 401, {}, PASSWORD.encode()
        path = urlsplit(url).path
        if method != "PROPFIND":
            return self.object(method, path, headers, body)
        if path == "/":
            return 301, {"location": self.redirect}, b""
        if path == "/root/":
            return multi(
                response(
                    path,
                    f"<d:current-user-principal><d:href>{self.principal}</d:href></d:current-user-principal>",
                )
            )
        if path == self.principal:
            return multi(
                response(
                    path,
                    "<c:calendar-home-set><d:href>/home/</d:href></c:calendar-home-set>",
                )
            )
        assert path == "/home/" and headers["Depth"] == "1"
        rows = response(path, "<d:resourcetype><d:collection/></d:resourcetype>")
        for key, mode in self.access.items():
            if key in self.incomplete:
                rows += response(path + key + "/", "<d:resourcetype/>").replace(
                    "200 OK", "503 Unavailable"
                )
                continue
            component = "VTODO" if key == "tasks" else "VEVENT"
            props = f'<d:resourcetype><c:calendar/></d:resourcetype><d:displayname>{escape(self.names[key])}</d:displayname><c:supported-calendar-component-set><c:comp name="{component}"/></c:supported-calendar-component-set>'
            if mode != "unknown":
                read = (
                    "<d:privilege><d:read/></d:privilege>" if mode != "denied" else ""
                )
                props += f"<d:current-user-privilege-set>{read}<d:privilege><d:{mode}/></d:privilege></d:current-user-privilege-set>"
            rows += response(path + key + "/", props)
        return multi(rows)


def setup(tmp_path, monkeypatch, server=None):
    server = server or Server()
    monkeypatch.setattr(caldav, "exchange", server.exchange)
    app = create_app(directory=tmp_path)
    db = household.connect(app.config["DATABASE"])
    owner = household.invite(db, "owner", "manager")
    member = household.invite(db, "guest", "member")
    db.close()
    return server, app, owner, member


def share(client, state, title, label, edits=False):
    key = next(c["id"] for c in state["calendars"] if c["title"] == title)
    return client.put(
        ENDPOINT + "/" + key,
        json=dict(label=label, edits=edits, revision=state["revision"]),
    )
