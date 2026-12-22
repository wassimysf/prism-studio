"""Alembic environment. The engine is handed over by ``prism_studio.db.engine``."""

from __future__ import annotations

from alembic import context
from sqlalchemy import create_engine, text

from prism_studio.core.config import Settings
from prism_studio.db.models import Base

LOCK_ID = 7_283_661_004  # serialises migrations when several replicas start at once


def run() -> None:
    engine = context.config.attributes.get("engine") or create_engine(Settings().effective_database_url)
    with engine.connect() as connection:
        postgres = connection.dialect.name == "postgresql"
        if postgres:
            connection.execute(text("SELECT pg_advisory_lock(:id)"), {"id": LOCK_ID})
            connection.commit()
        try:
            context.configure(connection=connection, target_metadata=Base.metadata, render_as_batch=not postgres)
            with context.begin_transaction():
                context.run_migrations()
            connection.commit()
        finally:
            if postgres:
                connection.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": LOCK_ID})
                connection.commit()


run()
