"""Installer error types."""

from __future__ import annotations


class InstallError(RuntimeError):
    """An expected, reportable installation failure."""


class UserAbort(InstallError):
    """The operator cancelled the installation or input ended early."""
