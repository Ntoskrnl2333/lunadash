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
    "rdp_username": "VARCHAR(64) DEFAULT 'Administrator'",
    "rdp_domain": "VARCHAR(64) DEFAULT ''",
    "rdp_width": "INTEGER DEFAULT 1280",
    "rdp_height": "INTEGER DEFAULT 800",
    "rdp_ignore_cert": "BOOLEAN DEFAULT 1",
    "password_enc": "VARCHAR(2048)",
    "ssh_port": "INTEGER DEFAULT 22",
}

# AWS-console leftovers from the first release. They are not used by this
# server manager: the database id is the only identifier, and connectivity is
# carried by the LCHP peer (private IP / reverse dialing are fine).
_LEGACY_AWS_COLUMNS = ("instance_id", "instance_type", "zone", "public_ip")


def _migrate_legacy_connector(conn, existing: set[str]) -> None:
    """Use the removed ``connector`` column once, then drop it.

    Older databases used ``connector`` to store ssh/winrm/docker/mock/webrdp.
    Only the demo classification and default port matter now; the column is
    removed by the caller.
    """
    if "connector" not in existing:
        return
    conn.exec_driver_sql("UPDATE servers SET kind = 'mock' WHERE connector = 'mock'")
    conn.exec_driver_sql(
        "UPDATE servers SET sysinfo = '{}' "
        "WHERE kind = 'mock' AND sysinfo LIKE '%Linux (mock)%'"
    )
    conn.exec_driver_sql(
        "UPDATE servers SET port = 3389, rdp_username = 'demo' "
        "WHERE connector = 'mock'"
    )
    conn.exec_driver_sql(
        "UPDATE servers SET port = 3389 "
        "WHERE connector IS NULL OR connector != 'lunaconn'"
    )


def _migrate_peers(conn) -> None:
    rows = conn.exec_driver_sql("PRAGMA table_info(luna_peers)").fetchall()
    if not rows:
        return
    existing = {row[1] for row in rows}
    if "dial" not in existing:
        conn.exec_driver_sql("ALTER TABLE luna_peers ADD COLUMN dial BOOLEAN DEFAULT 1")


def _migrate_users(conn) -> None:
    rows = conn.exec_driver_sql("PRAGMA table_info(users)").fetchall()
    if not rows:
        return
    existing = {row[1] for row in rows}
    if "token_version" not in existing:
        conn.exec_driver_sql("ALTER TABLE users ADD COLUMN token_version INTEGER DEFAULT 0")


def _migrate_sqlite() -> None:
    with engine.connect() as conn:
        rows = conn.exec_driver_sql("PRAGMA table_info(servers)").fetchall()
        if not rows:
            return
        existing = {row[1] for row in rows}
        for column, ddl in _SERVER_COLUMNS.items():
            if column not in existing:
                conn.exec_driver_sql(f"ALTER TABLE servers ADD COLUMN {column} {ddl}")

        _migrate_legacy_connector(conn, existing)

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
        conn.exec_driver_sql(
            "UPDATE servers SET rdp_width = 1280 WHERE rdp_width IS NULL OR rdp_width < 640"
        )
        conn.exec_driver_sql(
            "UPDATE servers SET rdp_height = 800 WHERE rdp_height IS NULL OR rdp_height < 480"
        )
        conn.exec_driver_sql(
            "UPDATE servers SET rdp_ignore_cert = 1 WHERE rdp_ignore_cert IS NULL"
        )
        conn.exec_driver_sql("UPDATE servers SET ssh_port = 22 WHERE ssh_port IS NULL")

        # Remove the old multi-connector and AWS-console columns. Drop the
        # instance_id index first because SQLite refuses to drop an indexed
        # column; the table's integer primary key is the only ID now.
        if "instance_id" in existing:
            conn.exec_driver_sql("DROP INDEX IF EXISTS ix_servers_instance_id")
        for legacy in (
            "connector",
            "ssh_username",
            "auth_type",
            "private_key_enc",
            *_LEGACY_AWS_COLUMNS,
        ):
            if legacy in existing:
                conn.exec_driver_sql(f"ALTER TABLE servers DROP COLUMN {legacy}")

        _migrate_peers(conn)
        _migrate_users(conn)
        conn.commit()


def init_db() -> None:
    from . import models  # noqa: F401  (register tables)

    Base.metadata.create_all(bind=engine)
    _migrate_sqlite()
