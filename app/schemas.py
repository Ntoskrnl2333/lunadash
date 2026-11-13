"""Pydantic schemas (request/response contracts)."""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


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
    port: int = 22
    kind: str = "linux"  # linux | windows | mock
    group: str = ""
    connector: str = "ssh"
    instance_type: str = "2 vCPU / 4 GB"
    zone: str = ""
    public_ip: str = ""



class ServerCreate(ServerBase):
    allowed_user_ids: list[int] = Field(default_factory=list)
    # Real credentials are stored only when vault is unlocked.
    auth_type: str = "password"  # password | key
    username: str | None = None
    password: str | None = None
    private_key: str | None = None
    port_extra: int | None = None


class ServerUpdate(BaseModel):
    name: str | None = None
    host: str | None = None
    port: int | None = None
    kind: str | None = None
    group: str | None = None
    connector: str | None = None
    enabled: bool | None = None
    allowed_user_ids: list[int] | None = None
    instance_type: str | None = None
    zone: str | None = None
    public_ip: str | None = None
    ssh_username: str | None = None
    auth_type: str | None = None
    password: str | None = None
    private_key: str | None = None


class ServerOut(ORMModel):
    id: int
    name: str
    host: str
    port: int
    kind: str
    group: str
    connector: str
    enabled: bool
    online: bool
    last_seen: datetime | None
    sysinfo: str


# --- metrics ---------------------------------------------------------------- #

class MetricPoint(BaseModel):
    ts: float
    v: float


class ServerMetricsOut(BaseModel):
    server_id: int
    online: bool
    last_seen: datetime | None
    series: dict[str, list[MetricPoint]]  # metric key -> points (oldest first)
