from __future__ import annotations

import argparse
import json

from alembic import command
from alembic.config import Config
from sqlalchemy import func, inspect, select

from .config import BACKEND_DIR, get_settings
from .db import SessionLocal, engine, init_db, install_immutability_guards
from .domain.seed import seed_demo
from .models import User


def alembic_config() -> Config:
    settings = get_settings()
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    config.set_main_option("sqlalchemy.url", settings.database_url.replace("%", "%%"))
    return config


def run_migrations() -> str:
    settings = get_settings()
    if settings.database_url.startswith("postgresql"):
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    config = alembic_config()
    if "users" in tables and "alembic_version" not in tables:
        command.stamp(config, "head")
        return "stamped_existing_schema"
    command.upgrade(config, "head")
    install_immutability_guards(engine)
    return "upgraded_to_head"


def initialize_database(*, seed: bool = True, reconcile: bool = True) -> dict:
    migration_mode = run_migrations()
    seeded = False
    result: dict = {}
    with SessionLocal() as db:
        user_count = int(db.scalar(select(func.count()).select_from(User)) or 0)
        if seed and user_count == 0:
            result = seed_demo(db, run_initial_reconciliation=reconcile)
            seeded = True
        elif not seed:
            init_db()
    return {
        "ok": True,
        "migration_mode": migration_mode,
        "seeded": seeded,
        "seed_result": result,
        "database": get_settings().database_url.split("://", 1)[0],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run migrations and seed the PayResolve demo database.")
    parser.add_argument("--no-seed", action="store_true", help="Only run migrations.")
    parser.add_argument("--no-reconcile", action="store_true", help="Skip initial reconciliation during seeding.")
    args = parser.parse_args()
    result = initialize_database(seed=not args.no_seed, reconcile=not args.no_reconcile)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
