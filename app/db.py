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
# This release removes the SSH/WinRM/Docker profiles; their old columns are left
# in place in existing databases but are never read or written again.
_SERVER_COLUMNS = {
    "connector": "VARCHAR(16) DEFAULT 'webrdp'",
    "instance_id": "VARCHAR(32)",
    "instance_type": "VARCHAR(64) DEFAULT '2 vCPU / 4 GB'",
    "zone": "VARCHAR(64) DEFAULT ''",
    "public_ip": "VARCHAR(64) DEFAULT ''",
    "rdp_username": "VARCHAR(64) DEFAULT 'Administrator'",
    "rdp_domain": "VARCHAR(64) DEFAULT ''",
    "rdp_width": "INTEGER DEFAULT 1280",
    "rdp_height": "INTEGER DEFAULT 800",
    "rdp_ignore_cert": "BOOLEAN DEFAULT 1",
    "password_enc": "VARCHAR(2048)",
}

# Old demo seeds (connector=mock) carried AWS-style values from the first
# release. Normalise them to the vendor-neutral presets. Only demo nodes are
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

        # Legacy demo rows (connector='mock') become WebRDP demo instances.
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
        conn.exec_driver_sql("UPDATE servers SET kind = 'mock' WHERE connector = 'mock'")
        conn.exec_driver_sql(
            "UPDATE servers SET sysinfo = '{}' "
            "WHERE kind = 'mock' AND sysinfo LIKE '%Linux (mock)%'"
        )
        conn.exec_driver_sql(
            "UPDATE servers SET port = 3389, rdp_username = 'demo' "
            "WHERE connector = 'mock'"
        )

        # There is exactly one connector now. Anything else (ssh/winrm/docker/
        # mock) is remapped so the UI never offers or silently keeps an old
        # protocol. Old default ports (SSH 22, WinRM 5985/5986, RDP 3389) all
        # collapse to the WebRDP default.
        conn.exec_driver_sql(
            "UPDATE servers SET port = 3389 "
            "WHERE connector IS NULL OR connector != 'webrdp'"
        )
        conn.exec_driver_sql("UPDATE servers SET connector = 'webrdp'")
        conn.exec_driver_sql("UPDATE servers SET port = 3389 WHERE port IS NULL")
        conn.exec_driver_sql(
            "UPDATE servers SET kind = 'windows' "
            "WHERE kind IS NULL OR kind NOT IN ('windows', 'linux', 'mock')"
        )

        # Preserve the old (SSH/WinRM) username where it is more specific than
        # the new default. The column may not exist in freshly created DBs.
        if "ssh_username" in existing:
            conn.exec_driver_sql(
                "UPDATE servers SET rdp_username = ssh_username "
                "WHERE ssh_username IS NOT NULL AND ssh_username != '' "
                "AND kind != 'mock' "
                "AND (rdp_username IS NULL OR rdp_username = '' OR rdp_username = 'Administrator')"
            )

        conn.exec_driver_sql(
            "UPDATE servers SET rdp_username = 'Administrator' "
            "WHERE rdp_username IS NULL OR rdp_username = ''"
        )
        conn.exec_driver_sql("UPDATE servers SET rdp_domain = '' WHERE rdp_domain IS NULL")
        conn.exec_driver_sql("UPDATE servers SET rdp_width = 1280 WHERE rdp_width IS NULL OR rdp_width < 640")
        conn.exec_driver_sql("UPDATE servers SET rdp_height = 800 WHERE rdp_height IS NULL OR rdp_height < 480")
        conn.exec_driver_sql("UPDATE servers SET rdp_ignore_cert = 1 WHERE rdp_ignore_cert IS NULL")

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
