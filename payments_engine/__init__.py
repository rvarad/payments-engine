import os

from flask import Flask
from sqlalchemy import create_engine


def create_app() -> Flask:
    app = Flask(__name__)
    # MySQL closes idle connections after 8 hours. pool_pre_ping replaces a dead one before use.
    app.extensions["engine"] = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)

    @app.get("/healthz")
    def healthz():
        # No database query: a short MySQL outage must not make a live app look dead.
        return {"status": "ok"}

    return app
