"""Private, same-origin calendar service."""

from datetime import UTC, date, datetime

from flask import Flask, abort, request
from werkzeug.exceptions import HTTPException


def interval():
    try:
        start, end = [date.fromisoformat(request.args[key]) for key in ("start", "end")]
        if 0 < (end - start).days <= 62:
            return start, end
    except (ValueError, KeyError):
        pass
    abort(400)


def create_app(*, fictional=False):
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

    if fictional:
        install_fixture(app)
    else:

        @app.before_request
        def signed_out():
            if request.path.startswith("/api/"):
                abort(401)

    return app


def install_fixture(app):
    today = datetime.now(UTC).date().isoformat()
    events = [
        dict(
            title="Observatory visit",
            start=today + "T14:00",
            end=today + "T15:00",
            member_ids=[1],
        )
    ]

    @app.get("/api/settings")
    def settings():
        return dict(timezone="UTC", fictional=True)

    @app.get("/api/members")
    def members():
        return [dict(id=1, name="River", color="#86c4ac")]

    @app.get("/api/events")
    def read():
        start, end = interval()
        return dict(
            events=[
                event
                for event in events
                if event["start"] < end.isoformat()
                and event["end"] > start.isoformat() + "T00:00"
            ]
        )

    @app.post("/api/events")
    def save():
        data = request.get_json()
        try:
            title = data["title"].strip()
            start, end = [datetime.fromisoformat(data[k]) for k in ("start", "end")]
            if (
                not title
                or len(title) > 180
                or end <= start
                or any(t.tzinfo or t.second or t.microsecond for t in (start, end))
            ):
                abort(400)
        except (ValueError, TypeError, AttributeError, KeyError):
            abort(400)
        event = dict(
            title=title,
            start=start.isoformat(timespec="minutes"),
            end=end.isoformat(timespec="minutes"),
            member_ids=[1],
        )
        events.append(event)
        return event, 201
