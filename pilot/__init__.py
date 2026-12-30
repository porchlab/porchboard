"""Private, same-origin calendar service."""

from datetime import UTC, date, datetime

from flask import Flask, abort, request
from werkzeug.exceptions import HTTPException

from . import household


def interval():
    try:
        start, end = [date.fromisoformat(request.args[key]) for key in ("start", "end")]
        if 0 < (end - start).days <= 62:
            return start, end
    except (ValueError, KeyError):
        pass
    abort(400)


def create_app(*, fictional=False, directory=None, secure=False):
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 32768

    @app.get("/")
    def index():
        return app.send_static_file("index.html")

    @app.after_request
    def protect(response):
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            }
        )
        return response

    @app.errorhandler(HTTPException)
    def failure(error):
        return {"error": error.name}, error.code

    @app.errorhandler(Exception)
    def unexpected(_error):
        # Provider libraries may include private payloads in exception text.
        return {"error": "Internal server error"}, 500

    if fictional:
        install_fixture(app)
    else:
        household.install(app, directory, secure)

    return app


def install_fixture(app):
    from threading import Lock
    from uuid import uuid4

    from .ical import Resource, new_event

    today = datetime.now(UTC).date()
    sample = new_event(
        "observatory@example.invalid",
        "Observatory visit",
        datetime.combine(today, datetime.min.time()).replace(hour=14),
        datetime.combine(today, datetime.min.time()).replace(hour=15),
    )
    resources = app.extensions["fixture_resources"] = {"example": sample}
    lock = Lock()

    def mapped(key, raw):
        from hashlib import sha256

        return Resource(raw, "fictional", key, sha256(raw).hexdigest(), "UTC")

    @app.get("/api/settings")
    def settings():
        return dict(timezone="UTC", fictional=True)

    @app.get("/api/members")
    def members():
        return [dict(id=1, name="River", color="#86c4ac")]

    @app.get("/api/events")
    def read():
        start, end = interval()
        with lock:
            snapshot = resources.copy()
        try:
            return dict(
                events=[
                    dict(row, member_ids=[1])
                    for key, raw in snapshot.items()
                    for row in mapped(key, raw).between(start, end)
                ]
            )
        except ValueError:
            return {"error": "Unsupported calendar resource or recurrence."}, 422

    @app.route("/api/events", methods=["POST", "PUT"])
    def save():
        data = household.payload()
        try:
            title = data["title"]
            parser = (
                date.fromisoformat if data.get("all_day") else datetime.fromisoformat
            )
            start, end = [parser(data[k]) for k in ("start", "end")]
            if (
                not title.strip()
                or len(title) > 180
                or end <= start
                or any(
                    isinstance(t, datetime) and (t.tzinfo or t.second or t.microsecond)
                    for t in (start, end)
                )
            ):
                abort(400)
            with lock:
                if request.method == "PUT":
                    key = data["resource"]
                    if key not in resources:
                        abort(404)
                    resource = mapped(key, resources[key])
                    if data.get("version") != resource.identity["version"]:
                        abort(409)
                    if (
                        resource.reason
                        or resource.series
                        and data.get("whole_series") is not True
                    ):
                        abort(403)
                    view = None
                    if resource.series:
                        view = (
                            date.fromisoformat(data["view_start"]),
                            date.fromisoformat(data["view_stop"]),
                        )
                    resources[key] = resource.rewrite(title, start, end, view=view)
                    return {"ok": True}
                key = str(uuid4())
                resources[key] = new_event(key, title, start, end)
                return {"ok": True}, 201
        except (ValueError, TypeError, AttributeError, KeyError):
            abort(400)
