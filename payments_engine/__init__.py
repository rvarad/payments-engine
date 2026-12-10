from flask import Flask


def create_app() -> Flask:
    app = Flask(__name__)

    @app.get("/healthz")
    def healthz():
        # No database query: a short MySQL outage must not make a live app look dead.
        return {"status": "ok"}

    return app
