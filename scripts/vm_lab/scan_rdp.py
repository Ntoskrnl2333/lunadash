"""Scan a /24 for hosts with TCP 3389 (RDP) open.

Usage: python scripts/vm_lab/scan_rdp.py 192.168.2.0/24 [port]
"""
from __future__ import annotations

import concurrent.futures
import ipaddress
import socket
import sys


def probe(ip: str, port: int, timeout: float = 0.4) -> str | None:
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        sock.connect((ip, port))
        return ip
    except OSError:
        return None
    finally:
        sock.close()


def main() -> int:
    network = ipaddress.ip_network(sys.argv[1] if len(sys.argv) > 1 else "192.168.2.0/24")
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 3389
    hosts = [str(ip) for ip in network.hosts()]
    found: list[str] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=128) as pool:
        for result in pool.map(lambda ip: probe(ip, port), hosts):
            if result:
                found.append(result)
                print(f"OPEN {result}:{port}", flush=True)
    print(f"done: {len(found)} open host(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
