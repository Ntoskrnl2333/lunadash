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

# Old demo seeds (connector=mock) carried AWS-style values from the first
# release. Normalise them to the vendor-neutral presets. Only mock nodes are
# touched; real/self-managed nodes keep whatever the operator stored.
_AWS_SEED_SPECS = {
    "t3.micro": "2 vCPU / 4 GB",
    "t3.medium": "4 vCPU / 8 GB",
    "m5.large": "8 vCPU / 16 GB",
}
_AWS_SEED_ZONES = {
    "ap-northeast-1a": "可用区 A",
    "ap-northeast-1b": "可用区 B",
    "ap-northeast-1c": "默认",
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
        for old_value, new_value in _AWS_SEED_SPECS.items():
            conn.exec_driver_sql(
                "UPDATE servers SET instance_type = ? WHERE connector = 'mock' AND instance_type = ?",
                (new_value, old_value),
            )
        for old_value, new_value in _AWS_SEED_ZONES.items():
            conn.exec_driver_sql(
                "UPDATE servers SET zone = ? WHERE connector = 'mock' AND zone = ?",
                (new_value, old_value),
            )
        conn.commit()


def init_db() -> None:
    from . import models  # noqa: F401  (register tables)

    Base.metadata.create_all(bind=engine)
    _migrate_sqlite()
