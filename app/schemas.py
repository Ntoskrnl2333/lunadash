"""Pydantic schemas (request/response contracts)."""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- setup / vault ---------------------------------------------------------- #

class SetupStatus(BaseModel):
    admin_created: bool
    vault_initialized: bool
    vault_unlocked: bool


class InitRequest(BaseModel):
    admin_username: str = Field(min_length=3, max_length=64)
    admin_password: str = Field(min_length=8, max_length=128)
    master_password: str = Field(min_length=8, max_length=128)


class UnlockRequest(BaseModel):
    master_password: str


# --- auth ------------------------------------------------------------------- #

class LoginRequest(BaseModel):
    username: str
    password: str


class UserOut(ORMModel):
    id: int
    username: str
    role: str
    enabled: bool


# --- servers ---------------------------------------------------------------- #

class ServerBase(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    host: str = ""
    port: int = Field(3389, ge=1, le=65535)
    kind: str = "windows"  # windows | linux (xrdp) | mock (built-in demo)
    group: str = ""
    instance_type: str = "2 vCPU / 4 GB"
    zone: str = ""
    public_ip: str = ""
    rdp_username: str = Field("Administrator", max_length=64)
    rdp_domain: str = Field("", max_length=64)
    rdp_width: int = Field(1280, ge=640, le=1920)
    rdp_height: int = Field(800, ge=480, le=1200)
    rdp_ignore_cert: bool = True
    ssh_port: int = Field(22, ge=1, le=65535)

class ServerCreate(ServerBase):
    allowed_user_ids: list[int] = Field(default_factory=list)
    # RDP password is encrypted only while the vault is unlocked.
    password: str | None = None
    # Backwards-compatible alias for the old ``username`` field.
    username: str | None = None

    @model_validator(mode="after")
    def _fold_legacy_username(self):
        if self.username and self.rdp_username == "Administrator":
            self.rdp_username = self.username.strip() or self.rdp_username
        return self


class ServerUpdate(BaseModel):
    name: str | None = None
    host: str | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    kind: str | None = None
    group: str | None = None
    enabled: bool | None = None
    allowed_user_ids: list[int] | None = None
    instance_type: str | None = None
    zone: str | None = None
    public_ip: str | None = None
    rdp_username: str | None = Field(default=None, max_length=64)
    rdp_domain: str | None = Field(default=None, max_length=64)
    rdp_width: int | None = Field(default=None, ge=640, le=1920)
    rdp_height: int | None = Field(default=None, ge=480, le=1200)
    rdp_ignore_cert: bool | None = None
    ssh_port: int | None = Field(default=None, ge=1, le=65535)
    password: str | None = None
    # Backwards-compatible alias for the old ``username`` field.
    username: str | None = None

    @model_validator(mode="after")
    def _fold_legacy_username(self):
        if self.username and not self.rdp_username:
            self.rdp_username = self.username.strip() or None
        return self


class PeerCreate(BaseModel):
    node_id: str = Field(min_length=8, max_length=64)
    name: str = Field("", max_length=128)
    endpoints: list[str] = Field(default_factory=list)
    transports: list[str] = Field(default_factory=lambda: ["udp", "tcp"])
    psk: str = Field(min_length=8, max_length=512)
    services: list[str] = Field(
        default_factory=lambda: ["control", "status", "ssh", "rdp", "file"]
    )
    retry_interval: float = Field(10.0, ge=1.0, le=3600)
    enabled: bool = True
    server_id: int | None = None


class PeerUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=128)
    endpoints: list[str] | None = None
    transports: list[str] | None = None
    psk: str | None = Field(default=None, min_length=8, max_length=512)
    services: list[str] | None = None
    retry_interval: float | None = Field(default=None, ge=1.0, le=3600)
    enabled: bool | None = None
    server_id: int | None = None


class PeerOut(ORMModel):
    id: int
    node_id: str
    name: str
    endpoints: list[str] = Field(default_factory=list)
    transports: list[str] = Field(default_factory=list)
    services: list[str] = Field(default_factory=list)
    retry_interval: float
    enabled: bool
    server_id: int | None
    psk_set: bool = False
    state: str = "idle"
    last_error: str = ""
    transport: str = ""
    connected_at: float | None = None


class ServerOut(ORMModel):
    id: int
    name: str
    host: str
    port: int
    kind: str
    group: str
    enabled: bool
    online: bool
    last_seen: datetime | None
    sysinfo: str
    instance_id: str
    instance_type: str
    zone: str
    public_ip: str
    rdp_username: str
    rdp_domain: str
    rdp_width: int
    rdp_height: int
    rdp_ignore_cert: bool
    ssh_port: int

# --- metrics ---------------------------------------------------------------- #

class MetricPoint(BaseModel):
    ts: float
    v: float


class ServerMetricsOut(BaseModel):
    server_id: int
    online: bool
    last_seen: datetime | None
    series: dict[str, list[MetricPoint]]  # metric key -> points (oldest first)
