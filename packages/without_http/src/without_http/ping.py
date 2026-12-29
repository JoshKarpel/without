"""
When the client asks a silent HTTP/2 server whether it is still there.

The policy as a value, apart from the connection that carries it out, so that a pool can
check it against its other settings before any connection exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

_ANSWERED_WITHIN = timedelta(seconds=15)


@dataclass(frozen=True, slots=True)
class Http2Ping:
    """
    How long an HTTP/2 server may be silent before it is sent a `PING`, and how long it has to answer.

    HTTP/2 requires a server to acknowledge a
    [`PING`](https://www.rfc-editor.org/rfc/rfc9113.html#section-6.7) even while the
    responses it owes are slow, so one tells a slow server from a connection that is gone.

    - `interval` is how long nothing may arrive on a connection with open requests before
      the client sends a `PING`. Another follows each time it is silent for that long again.
    - `timeout` is how long to wait after a `PING` for anything at all to arrive. If nothing
      does, the connection is closed, and every request open on it raises `ConnectionError`.

    Both MUST be positive. Some servers close a connection that sends too many:
    [gRPC's](https://github.com/grpc/grpc/blob/c560bbe5a9dfd2fcc83d5666cebfd86b1dd9bdab/doc/keepalive.md)
    expect at least five minutes between pings by default while no data is flowing.
    """

    interval: timedelta
    timeout: timedelta = _ANSWERED_WITHIN

    def __post_init__(self) -> None:
        for name, value in (("interval", self.interval), ("timeout", self.timeout)):
            if value <= timedelta(0):
                raise ValueError(f"{name} must be positive, got {value}")
