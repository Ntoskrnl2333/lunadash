"""SQLAlchemy engine / session management."""
from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import settings

engine = create_engine(
    f"sqlite:///{settings.db_path}",
    connect_args={"check_same_thread": False},
    pool_pre_ping=True,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db: Session = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# Columns added after the initial release; ALTER them into older sqlite files.
_SERVER_COLUMNS = {
    "instance_id": "VARCHAR(32)",
    "instance_type": "VARCHAR(64) DEFAULT '2 vCPU / 4 GB'",
    "zone": "VARCHAR(64) DEFAULT ''",
    "public_ip": "VARCHAR(64) DEFAULT ''",
    "ssh_username": "VARCHAR(64) DEFAULT 'root'",
    "auth_type": "VARCHAR(16) DEFAULT 'password'",
    "password_enc": "VARCHAR(2048)",
    "private_key_enc": "VARCHAR(8192)",
}


def _migrate_sqlite() -> None:
    with engine.connect() as conn:
        rows = conn.exec_driver_sql("PRAGMA table_info(servers)").fetchall()
        if not rows:
            return
        existing = {row[1] for row in rows}
        for column, ddl in _SERVER_COLUMNS.items():
            if column not in existing:
                conn.exec_driver_sql(f"ALTER TABLE servers ADD COLUMN {column} {ddl}")
        conn.exec_driver_sql(
            "UPDATE servers SET instance_id = 'i-' || lower(hex(randomblob(8))) "
            "WHERE instance_id IS NULL OR instance_id = ''"
        )
        conn.exec_driver_sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_servers_instance_id ON servers (instance_id)"
        )
        conn.commit()


def init_db() -> None:
    from . import models  # noqa: F401  (register tables)

    Base.metadata.create_all(bind=engine)
    _migrate_sqlite()
