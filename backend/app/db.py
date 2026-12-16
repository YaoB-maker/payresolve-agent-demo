from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


def _build_engine():
    settings = get_settings()
    kwargs: dict = {"future": True, "pool_pre_ping": True}
    if settings.is_sqlite:
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
    engine = create_engine(settings.database_url, **kwargs)
    if settings.is_sqlite:

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_connection, _connection_record):  # pragma: no cover - driver hook
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    return engine


engine = _build_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


IMMUTABLE_TABLES = ("ledger_entries", "audit_events")


def install_immutability_guards(bind=None) -> list[str]:
    """Install database-level append-only guards where the backend supports triggers."""
    target = bind or engine
    installed: list[str] = []
    if target.dialect.name == "sqlite":
        with target.begin() as connection:
            for table in IMMUTABLE_TABLES:
                for operation in ("UPDATE", "DELETE"):
                    trigger = f"trg_{table}_no_{operation.lower()}"
                    connection.exec_driver_sql(
                        f"CREATE TRIGGER IF NOT EXISTS {trigger} "
                        f"BEFORE {operation} ON {table} "
                        "BEGIN SELECT RAISE(ABORT, 'immutable table'); END"
                    )
                    installed.append(trigger)
        return installed
    if target.dialect.name == "postgresql":
        with target.begin() as connection:
            connection.exec_driver_sql(
                "CREATE OR REPLACE FUNCTION payresolve_reject_immutable_change() "
                "RETURNS trigger LANGUAGE plpgsql AS $$ "
                "BEGIN RAISE EXCEPTION 'immutable table'; END; $$"
            )
            for table in IMMUTABLE_TABLES:
                for operation in ("UPDATE", "DELETE"):
                    trigger = f"trg_{table}_no_{operation.lower()}"
                    connection.exec_driver_sql(
                        f"DROP TRIGGER IF EXISTS {trigger} ON {table}"
                    )
                    connection.exec_driver_sql(
                        f"CREATE TRIGGER {trigger} BEFORE {operation} ON {table} "
                        "FOR EACH ROW EXECUTE FUNCTION "
                        "payresolve_reject_immutable_change()"
                    )
                    installed.append(trigger)
    return installed


def drop_immutability_guards(bind=None) -> None:
    target = bind or engine
    with target.begin() as connection:
        for table in IMMUTABLE_TABLES:
            for operation in ("UPDATE", "DELETE"):
                trigger = f"trg_{table}_no_{operation.lower()}"
                if target.dialect.name == "sqlite":
                    connection.exec_driver_sql(f"DROP TRIGGER IF EXISTS {trigger}")
                elif target.dialect.name == "postgresql":
                    connection.exec_driver_sql(f"DROP TRIGGER IF EXISTS {trigger} ON {table}")


def init_db() -> None:
    from . import models  # noqa: F401  ensure model metadata is registered

    if get_settings().database_url.startswith("postgresql"):
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
    Base.metadata.create_all(bind=engine)
    install_immutability_guards(engine)


def reset_schema() -> None:
    from . import models  # noqa: F401

    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    install_immutability_guards(engine)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
