from __future__ import annotations

import os
import socket

import uvicorn


def create_dual_stack_listener(port: int) -> socket.socket:
    """Create one listener reachable over both Railway IPv6 and IPv4 traffic.

    Railway private service discovery may prefer an IPv6 address, while the
    public health checker can still reach the service over IPv4. An explicitly
    dual-stack IPv6 socket supports both address families on the same PORT.
    """
    if not 0 <= port <= 65535:
        raise ValueError("PORT must be between 0 and 65535")
    if not hasattr(socket, "AF_INET6") or not hasattr(socket, "IPV6_V6ONLY"):
        raise RuntimeError("This runtime does not provide IPv6 socket support")

    listener = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # Explicitly disable IPv6-only mode so IPv4-mapped connections are
        # accepted too. Do this before bind(), as required by the socket API.
        listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        listener.bind(("::", port))
        listener.listen(socket.SOMAXCONN)
        listener.setblocking(False)

        if listener.getsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY) != 0:
            raise RuntimeError("The backend listener did not enable dual-stack mode")
        return listener
    except Exception:
        listener.close()
        raise


def main() -> None:
    port = int(os.getenv("PORT", "8000"))
    listener = create_dual_stack_listener(port)
    config = uvicorn.Config(
        "app.main:app",
        host="::",
        port=port,
        log_level=os.getenv("LOG_LEVEL", "info").lower(),
        proxy_headers=True,
    )
    try:
        uvicorn.Server(config).run(sockets=[listener])
    finally:
        listener.close()


if __name__ == "__main__":
    main()
