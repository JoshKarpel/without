"""
The logging benchmark's contenders: each logger configured to render the same JSON line,
and the agreement check on what they render.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable
from collections.abc import Callable
from datetime import UTC
from datetime import datetime

import structlog
from loguru import logger as loguru_logger
from structlog.typing import Processor
from without_logging import capture
from without_logging import render_json
from without_streams import compose
from without_streams import from_sink

from benchmarks.timing import agreed

FLOOR = "json.dumps"
NAME = "bench"
MESSAGE = "order placed"

# Emits `count` calls, at `info` when `enabled` and at `debug` when not, and returns
# the lines they rendered.
type Contender = Callable[[int, bool], Awaitable[list[str]]]


async def by_hand(count: int, enabled: bool) -> list[str]:
    if not enabled:
        return []
    return [
        json.dumps(
            {
                "timestamp": datetime.now(UTC).isoformat(),
                "level": "INFO",
                "logger": NAME,
                "message": MESSAGE,
                "order_id": index,
                "user": "ada",
            }
        )
        for index in range(count)
    ]


async def without_logging(count: int, enabled: bool) -> list[str]:
    """
    A stdlib logger captured into a `render_json` pipeline that appends each line.

    The capacity is unbounded because the calls arrive as one burst with no yield to
    the loop between them, which a bounded queue would partly drop, and a timing would
    then cover fewer lines than it claims.
    """
    lines: list[str] = []

    async def append(line: str) -> None:
        lines.append(line)

    # A logger outside the registry, so no handler from another run or test can see it.
    origin = logging.Logger(NAME)  # noqa: LOG001
    async with capture(compose(render_json(), from_sink(append)), logger=origin, capacity=None):
        for index in range(count):
            if enabled:
                origin.info(MESSAGE, extra={"order_id": index, "user": "ada"})
            else:
                origin.debug(MESSAGE, extra={"order_id": index, "user": "ada"})
    return lines


# The attributes every `LogRecord` carries, so whatever else a record holds came from
# `extra=`: how a stdlib JSON formatter (python-json-logger, say) finds the fields.
_STANDARD = frozenset(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    """A stdlib formatter rendering the shared envelope plus the `extra=` fields as JSON."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _STANDARD:
                payload.setdefault(key, value)
        return json.dumps(payload, default=str)


class ListHandler(logging.Handler):
    """A stdlib handler appending each formatted record to a list."""

    def __init__(self, lines: list[str]) -> None:
        super().__init__()
        self.lines = lines

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


async def stdlib(count: int, enabled: bool) -> list[str]:
    lines: list[str] = []
    handler = ListHandler(lines)
    handler.setFormatter(JsonFormatter())
    origin = logging.Logger(NAME, logging.INFO)  # noqa: LOG001 - outside the registry, as above
    origin.addHandler(handler)
    for index in range(count):
        if enabled:
            origin.info(MESSAGE, extra={"order_id": index, "user": "ada"})
        else:
            origin.debug(MESSAGE, extra={"order_id": index, "user": "ada"})
    return lines


class ListLogger:
    """structlog's output end: each rendered line, appended to a list."""

    def __init__(self, lines: list[str]) -> None:
        self.lines = lines

    def info(self, line: str) -> None:
        self.lines.append(line)

    debug = info


async def structlog_json(count: int, enabled: bool) -> list[str]:
    """Structlog's documented production shape: a filtering bound logger and `JSONRenderer`."""
    lines: list[str] = []
    processors: list[Processor] = [
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.EventRenamer("message"),
        structlog.processors.JSONRenderer(),
    ]
    log = structlog.wrap_logger(
        ListLogger(lines),
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
    ).bind(logger=NAME)  # bound once, as `cache_logger_on_first_use` would, not lazily per call
    for index in range(count):
        if enabled:
            log.info(MESSAGE, order_id=index, user="ada")
        else:
            log.debug(MESSAGE, order_id=index, user="ada")
    return lines


async def loguru_json(count: int, enabled: bool) -> list[str]:
    """
    Loguru with a sink rendering the shared envelope from each record.

    loguru's own `serialize=True` writes a much larger nested document (the formatted
    text plus the whole record), so a custom sink is how a project gets this shape.
    loguru's logger is a process-wide object, so its handlers are replaced for the
    call and removed after it.
    """
    lines: list[str] = []

    def sink(message: object) -> None:
        record = message.record  # type: ignore[attr-defined]  # loguru's `Message` str subclass
        lines.append(
            json.dumps(
                {
                    "timestamp": record["time"].astimezone(UTC).isoformat(),
                    "level": record["level"].name,
                    "logger": NAME,
                    "message": record["message"],
                    **record["extra"],
                },
                default=str,
            )
        )

    loguru_logger.remove()
    handler_id = loguru_logger.add(sink, level="INFO", format="{message}")
    try:
        for index in range(count):
            if enabled:
                loguru_logger.info(MESSAGE, order_id=index, user="ada")
            else:
                loguru_logger.debug(MESSAGE, order_id=index, user="ada")
    finally:
        loguru_logger.remove(handler_id)
    return lines


CONTENDERS: dict[str, Contender] = {
    FLOOR: by_hand,
    "without-logging": without_logging,
    "stdlib + json formatter": stdlib,
    "structlog": structlog_json,
    "loguru": loguru_json,
}


def comparable(lines: list[str]) -> list[dict[str, object]]:
    """
    The lines with what legitimately differs removed: the timestamp, and level case.

    Every contender stamps its own time, so the timestamp can only be checked for
    presence; structlog names levels in lower case by default.
    """
    out = []
    for line in lines:
        payload = json.loads(line)
        del payload["timestamp"]  # a line without one fails here, loudly
        out.append({**payload, "level": str(payload["level"]).upper()})
    return out


async def agreed_lines(count: int) -> list[dict[str, object]]:
    """The lines every contender renders, having proven they all render the same ones."""
    emitted = {name: comparable(await contender(count, True)) for name, contender in CONTENDERS.items()}
    filtered = {name: await contender(count, False) for name, contender in CONTENDERS.items()}
    agreed("filtered calls", filtered)
    return agreed("emitted lines", emitted)
