"""SSH connector built on asyncssh.

Credential flow
---------------
Credentials never live in the database in plaintext: ``password_enc`` and
``private_key_enc`` hold Fernet blobs produced by ``app.security.vault``. The
vault key only exists in process memory after the master password has unlocked
it, so every connect/test call requires ``vault.unlocked()``.

Host-key policy
---------------
``known_hosts=None`` disables host-key verification. lunadash targets trusted
LAN / on-prem nodes and currently has no host-key store or trust-on-first-use
prompt, so this is the documented "intranet trust" model: an attacker able to
MITM the panel -> target SSH traffic could impersonate the target. Put the
panel and its targets on a trusted network (or terminate SSH through a bastion)
until a known-hosts store lands in a later milestone.
"""

from __future__ import annotations

import asyncssh

from ..security import vault

CONNECT_TIMEOUT = 10
"""Seconds allowed for TCP + SSH handshake + authentication."""

_TEST_COMMAND = "echo lunadash-ok"


class SSHConnectorError(Exception):
    """A server row is missing data required to open an SSH connection."""


def _require_unlocked_vault() -> None:
    if not vault.unlocked():
        raise RuntimeError("vault locked")


def _auth_kwargs(server) -> dict:
    """Build the asyncssh authentication keyword arguments for ``server``."""
    auth_type = (server.auth_type or "password").lower()
    if auth_type == "password":
        if not server.password_enc:
            raise SSHConnectorError("未配置 SSH 密码")
        return {"password": vault.decrypt_str(server.password_enc)}
    if auth_type == "key":
        if not server.private_key_enc:
            raise SSHConnectorError("未配置 SSH 私钥")
        try:
            key = asyncssh.import_private_key(vault.decrypt_str(server.private_key_enc))
        except (asyncssh.KeyImportError, ValueError) as exc:
            raise SSHConnectorError(f"SSH 私钥无法解析: {exc}") from exc
        return {"client_keys": [key]}
    raise SSHConnectorError(f"不支持的认证方式: {auth_type}")


async def connect_server(server) -> asyncssh.SSHClientConnection:
    """Open an authenticated SSH connection for a ``Server`` row.

    Raises :class:`RuntimeError` when the vault is locked and
    :class:`SSHConnectorError` when the row lacks credentials. asyncssh/OS
    errors propagate to the caller so it can surface the real failure reason.
    """
    _require_unlocked_vault()
    if not server.host:
        raise SSHConnectorError("未配置主机地址")
    if not server.ssh_username:
        raise SSHConnectorError("未配置 SSH 用户名")

    return await asyncssh.connect(
        host=server.host,
        port=server.port or 22,
        username=server.ssh_username,
        known_hosts=None,  # intranet trust model, see module docstring
        connect_timeout=CONNECT_TIMEOUT,
        **_auth_kwargs(server),
    )


async def test_connection(server) -> tuple[bool, str]:
    """Run ``echo lunadash-ok`` over SSH and report whether auth + exec work.

    Never raises: every failure is folded into ``(False, detail)`` so the
    admin UI can display the reason.
    """
    if not vault.unlocked():
        return False, "凭据库已锁定，请先用主密码解锁"

    conn = None
    try:
        conn = await connect_server(server)
        result = await conn.run(_TEST_COMMAND, check=False, timeout=CONNECT_TIMEOUT)
        stdout = (result.stdout or "").strip()
        if result.exit_status == 0 and _TEST_COMMAND.split()[-1] in stdout:
            return True, f"SSH 认证成功（{server.ssh_username}@{server.host}）"
        stderr = (result.stderr or "").strip()
        detail = f"认证成功但命令回显异常（exit={result.exit_status}）"
        if stdout or stderr:
            detail += f": {stdout or stderr}"
        return False, detail
    except SSHConnectorError as exc:
        return False, str(exc)
    except RuntimeError as exc:  # vault locked between check and connect
        return False, str(exc)
    except (asyncssh.Error, OSError, ValueError) as exc:
        return False, f"SSH 连接失败: {exc}"
    finally:
        if conn is not None:
            conn.close()
