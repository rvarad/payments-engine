import os
import uuid

from flask import Flask, Response, g, request
from sqlalchemy import create_engine

from payments_engine import crypto
from payments_engine.bank import bank
from payments_engine.beneficiaries import beneficiaries
from payments_engine.clients import signup, v1
from payments_engine.logs import configure_logs
from payments_engine.payouts import payouts
from payments_engine.responses import register_error_handlers


def create_app() -> Flask:
    configure_logs()
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
    for name in ("VA_PREFIX", "BANK_IFSC", "BANK_CALLBACK_SECRET"):
        app.config[name] = os.environ[name]
    for name in ("ENCRYPTION_KEY", "HASH_KEY"):
        app.config[name] = crypto.load_key(os.environ[name])
    # MySQL closes idle connections after 8 hours. pool_pre_ping replaces a dead one before use.
    app.extensions["engine"] = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    register_error_handlers(app)
    app.register_blueprint(signup)
    app.register_blueprint(v1)
    app.register_blueprint(beneficiaries)
    app.register_blueprint(payouts)
    app.register_blueprint(bank)

    @app.before_request
    def set_request_id() -> None:
        g.request_id = uuid.uuid4().hex

    @app.after_request
    def log_request(response: Response) -> Response:
        app.logger.info("%s %s %s", request.method, request.path, response.status_code)
        return response

    @app.get("/healthz")
    def healthz():
        # No database query: a short MySQL outage must not make a live app look dead.
        return {"status": "ok"}

    return app
