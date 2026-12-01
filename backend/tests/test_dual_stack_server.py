from __future__ import annotations

import socket

from app.server import create_dual_stack_listener


def test_backend_listener_accepts_ipv4_and_ipv6() -> None:
    listener = create_dual_stack_listener(0)
    port = listener.getsockname()[1]

    try:
        assert listener.family == socket.AF_INET6
        assert listener.getsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY) == 0

        # Exercise the same listener through both address families. This guards
        # against a deployment that is healthy on the public IPv4 edge but
        # unreachable from Railway's IPv6 private network (or vice versa).
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass

        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as client:
            client.settimeout(2)
            client.connect(("::1", port))
    finally:
        listener.close()


def test_backend_listener_rejects_invalid_port() -> None:
    for invalid_port in (-1, 65536):
        try:
            create_dual_stack_listener(invalid_port)
        except ValueError:
            continue
        raise AssertionError(f"Expected ValueError for invalid port {invalid_port}")
