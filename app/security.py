"""Security primitives: password hashing, HS256 tokens, master-password vault.

The vault protects remote-machine credentials. A Fernet key is derived from the
master password via scrypt; the key exists only in process memory after unlock.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from pathlib import Path
from typing import Any

import bcrypt
from cryptography.fernet import Fernet, InvalidToken

from .config import settings

# --------------------------------------------------------------------------- #
# Password hashing (bcrypt)
# --------------------------------------------------------------------------- #


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except ValueError:
        return False


# --------------------------------------------------------------------------- #
# HS256 tokens (stdlib-only, constant-time compare)
# --------------------------------------------------------------------------- #

_ALGO = "HS256"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def create_token(
    subject: str, role: str, ttl: int | None = None, token_version: int = 0
) -> str:
    ttl = ttl or settings.jwt_access_ttl
    header = _b64url(json.dumps({"alg": _ALGO, "typ": "JWT"}).encode())
    now = int(time.time())
    payload = _b64url(
        json.dumps(
            {
                "sub": subject,
                "role": role,
                "tv": int(token_version),
                "iat": now,
                "exp": now + ttl,
            }
        ).encode()
    )
    signing = f"{header}.{payload}".encode()
    sig = hmac.new(settings.jwt_secret.encode(), signing, hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64url(sig)}"


class TokenError(Exception):
    pass


def decode_token(token: str) -> dict[str, Any]:
    """Verify signature + expiry; return claims or raise TokenError."""
    try:
        header, payload, sig = token.split(".")
        signing = f"{header}.{payload}".encode()
        expected = hmac.new(settings.jwt_secret.encode(), signing, hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64url_decode(sig)):
            raise TokenError("bad signature")
        claims = json.loads(_b64url_decode(payload))
        if int(claims.get("exp", 0)) < int(time.time()):
            raise TokenError("token expired")
        return claims
    except (ValueError, json.JSONDecodeError) as exc:
        raise TokenError("malformed token") from exc


# --------------------------------------------------------------------------- #
# Master-password vault (Fernet via scrypt-derived key)
# --------------------------------------------------------------------------- #

_VERIFIER = b"lunadash-vault-v1"


class Vault:
    """In-memory vault key holder + on-disk salt/verifier store."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or settings.secret_path
        self._fernet: Fernet | None = None

    # -- disk state -------------------------------------------------------- #
    def exists(self) -> bool:
        return self.path.exists()

    def init(self, master_password: str) -> None:
        if self.exists():
            raise RuntimeError("vault already initialized")
        salt = os.urandom(16)
        key = self._derive(master_password, salt)
        f = Fernet(key)
        data = {
            "version": 1,
            "kdf": "scrypt",
            "salt": _b64url(salt),
            "verifier": f.encrypt(_VERIFIER).decode(),
        }
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self._fernet = f

    def _load(self) -> dict[str, Any]:
        return json.loads(self.path.read_text(encoding="utf-8"))

    @staticmethod
    def _derive(password: str, salt: bytes) -> bytes:
        dk = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=2**15,
            r=8,
            p=1,
            dklen=32,
            maxmem=128 * 1024 * 1024,  # scrypt needs ~33MB at n=2^15,r=8
        )
        return base64.urlsafe_b64encode(dk)

    # -- lock / unlock ----------------------------------------------------- #
    def unlock(self, master_password: str) -> bool:
        try:
            meta = self._load()
        except FileNotFoundError:
            return False
        salt = _b64url_decode(meta["salt"])
        key = self._derive(master_password, salt)
        f = Fernet(key)
        try:
            if f.decrypt(meta["verifier"].encode()) != _VERIFIER:
                return False
        except InvalidToken:
            return False
        self._fernet = f
        return True

    def lock(self) -> None:
        self._fernet = None

    def unlocked(self) -> bool:
        return self._fernet is not None

    # -- crypto helpers ---------------------------------------------------- #
    def _require(self) -> Fernet:
        if self._fernet is None:
            raise RuntimeError("vault locked")
        return self._fernet

    def encrypt_str(self, plain: str) -> str:
        return self._require().encrypt(plain.encode("utf-8")).decode()

    def decrypt_str(self, token: str) -> str:
        return self._require().decrypt(token.encode("utf-8")).decode()

    def encrypt_bytes(self, plain: bytes) -> str:
        return self._require().encrypt(plain).decode()

    def decrypt_bytes(self, token: str) -> bytes:
        return self._require().decrypt(token.encode("utf-8"))


vault = Vault()
