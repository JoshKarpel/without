import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from integration.mounted import reparsed
from integration.mounted import yaml_file
from pydantic import BaseModel
from pydantic import ValidationError
from without_streams import Context
from without_streams import Processor
from without_streams import Transition
from without_streams import collect
from without_streams import from_scan
from without_streams import sample


class Routing(BaseModel):
    upstream: str


def write_routing(mount: Path, upstream: str) -> None:
    (mount / "routing.yaml").write_text(f"upstream: {upstream}\n")


async def test_the_mount_is_parsed_again_on_each_change(tmp_path: Path) -> None:
    write_routing(tmp_path, "db.before")

    async def changes() -> AsyncIterator[object]:
        yield object()
        write_routing(tmp_path, "db.after")
        yield object()

    parsed = await collect(reparsed(tmp_path, yaml_file(Routing, "routing.yaml"), changes()))

    assert parsed == [Routing(upstream="db.before"), Routing(upstream="db.after")]


async def test_a_reload_that_fails_validation_ends_the_stream(tmp_path: Path) -> None:
    write_routing(tmp_path, "db.before")

    async def changes() -> AsyncIterator[object]:
        yield object()
        (tmp_path / "routing.yaml").write_text("downstream: db.after\n")
        yield object()

    configs = reparsed(tmp_path, yaml_file(Routing, "routing.yaml"), changes())
    await anext(configs)

    with pytest.raises(ValidationError):
        await anext(configs)


@dataclass(frozen=True, slots=True)
class Limits:
    max_connections: int


@dataclass(frozen=True, slots=True)
class Request:
    id: int


@dataclass(frozen=True, slots=True)
class Routed:
    request_id: int
    upstream: str
    sequence: int
    within_limit: bool


def make_router(limits: Limits, routing: Context[Routing]) -> Processor[Request, Routed]:
    async def step(request: Request, handled: int) -> Transition[int, Routed]:
        sequence = handled + 1
        routed = Routed(
            request_id=request.id,
            upstream=routing.current().upstream,
            sequence=sequence,
            within_limit=sequence <= limits.max_connections,
        )
        return Transition(state=sequence, output=routed)

    return from_scan(0, step)


async def test_a_processor_reading_a_mounted_config_tracks_a_reload_mid_stream(tmp_path: Path) -> None:
    write_routing(tmp_path, "db.before")
    reload_now = asyncio.Event()

    async def changes() -> AsyncIterator[object]:
        yield object()
        await reload_now.wait()
        write_routing(tmp_path, "db.after")
        yield object()

    async with sample(reparsed(tmp_path, yaml_file(Routing, "routing.yaml"), changes())) as routing:

        async def requests() -> AsyncIterator[Request]:
            yield Request(id=10)
            yield Request(id=11)
            reload_now.set()
            await routing.updated()  # request 12 is held back until the reload has landed
            yield Request(id=12)

        routed = await collect(make_router(Limits(max_connections=2), routing)(requests()))

    assert routed == [
        Routed(request_id=10, upstream="db.before", sequence=1, within_limit=True),
        Routed(request_id=11, upstream="db.before", sequence=2, within_limit=True),
        Routed(request_id=12, upstream="db.after", sequence=3, within_limit=False),
    ]
