import os

from alembic import context
from sqlalchemy import create_engine

# Alembic's stock env.py also calls fileConfig. Left out on purpose: it disables the app's loggers.
with create_engine(os.environ["DATABASE_URL"]).connect() as connection:
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()
