"""ORM models (v1 tables; alert/audit tables arrive with their milestones)."""
from __future__ import annotations

import secrets
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Table, Column
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _new_instance_id() -> str:
    return "i-" + secrets.token_hex(8)


# Many-to-many: users <-> servers they are allowed to operate.
server_users = Table(
    "server_users",
    Base.metadata,
    Column("server_id", ForeignKey("servers.id"), primary_key=True),
    Column("user_id", ForeignKey("users.id"), primary_key=True),
)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(256))
    role: Mapped[str] = mapped_column(String(16), default="operator")  # admin | operator
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    servers: Mapped[list["Server"]] = relationship(
        secondary=server_users, back_populates="allowed_users"
    )


class Server(Base):
    __tablename__ = "servers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), index=True)
    host: Mapped[str] = mapped_column(String(255), default="")
    port: Mapped[int] = mapped_column(Integer, default=3389)
    kind: Mapped[str] = mapped_column(String(16), default="windows")  # windows | linux | mock(demo)
    group: Mapped[str] = mapped_column(String(64), default="")
    # Operational state
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    online: Mapped[bool] = mapped_column(Boolean, default=False)
    last_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # System info cached from latest agent report
    sysinfo: Mapped[str] = mapped_column(String(1024), default="{}")  # JSON: os/arch/kernel/hostname
    # EC2-like instance attributes (vendor-neutral, free-form values)
    instance_id: Mapped[str] = mapped_column(String(32), unique=True, index=True, default=_new_instance_id)
    instance_type: Mapped[str] = mapped_column(String(64), default="2 vCPU / 4 GB")
    zone: Mapped[str] = mapped_column(String(64), default="")
    public_ip: Mapped[str] = mapped_column(String(64), default="")
    # RDP credential profile (password encrypted through the vault)
    rdp_username: Mapped[str] = mapped_column(String(64), default="Administrator")
    rdp_domain: Mapped[str] = mapped_column(String(64), default="")
    rdp_width: Mapped[int] = mapped_column(Integer, default=1280)
    rdp_height: Mapped[int] = mapped_column(Integer, default=800)
    rdp_ignore_cert: Mapped[bool] = mapped_column(Boolean, default=True)
    password_enc: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    ssh_port: Mapped[int] = mapped_column(Integer, default=22)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    allowed_users: Mapped[list[User]] = relationship(
        secondary=server_users, back_populates="servers"
    )
    peer: Mapped["LunaPeer | None"] = relationship(
        back_populates="server", uselist=False, cascade="all, delete-orphan"
    )


class LunaPeer(Base):
    __tablename__ = "luna_peers"

    id: Mapped[int] = mapped_column(primary_key=True)
    node_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    endpoints_json: Mapped[str] = mapped_column(String(1024), default="[]")
    transports_json: Mapped[str] = mapped_column(String(64), default='["udp", "tcp"]')
    psk_enc: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    services_json: Mapped[str] = mapped_column(
        String(512), default='["control", "status", "ssh", "rdp", "file"]'
    )
    retry_interval: Mapped[float] = mapped_column(Float, default=10.0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    server_id: Mapped[int | None] = mapped_column(
        ForeignKey("servers.id", ondelete="CASCADE"), unique=True, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    server: Mapped["Server | None"] = relationship(back_populates="peer")
