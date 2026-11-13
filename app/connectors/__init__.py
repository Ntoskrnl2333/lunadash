"""Connectors that turn a ``Server`` row into a live remote session.

The M1 milestone ships the SSH connector; WinRM and Docker connectors are
planned for later milestones. Importing this package must stay cheap, so the
individual connectors are re-exported here only for convenience.
"""

from .ssh import connect_server, test_connection

__all__ = ["connect_server", "test_connection"]
