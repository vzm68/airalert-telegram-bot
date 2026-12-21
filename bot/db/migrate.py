"""Run Alembic migrations programmatically (called at startup)."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config

ROOT = Path(__file__).resolve().parents[2]


def alembic_config(url: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.attributes["configure_logger"] = False
    return cfg


def upgrade_db(url: str) -> None:
    # make sure the sqlite directory exists before alembic connects
    from bot.db.session import create_engine_and_sessionmaker

    create_engine_and_sessionmaker(url)
    command.upgrade(alembic_config(url), "head")
