import os

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from payments_engine import create_app

SERVER = "mysql+pymysql://root:root@127.0.0.1:3306"


@pytest.fixture(scope="session")
def app():
    # Always payments_test, whatever the shell has set, so a test run cannot delete dev data.
    os.environ["DATABASE_URL"] = f"{SERVER}/payments_test"
    with create_engine(SERVER, isolation_level="AUTOCOMMIT").connect() as conn:
        conn.execute(text("DROP DATABASE IF EXISTS payments_test"))
        conn.execute(text("CREATE DATABASE payments_test"))
    command.upgrade(Config("alembic.ini"), "head")
    return create_app()


@pytest.fixture
def client(app):
    return app.test_client()
