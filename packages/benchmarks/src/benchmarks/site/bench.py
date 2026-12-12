"""
The static-site benchmark: the example blog built from a generated corpus, with each
phase of the build timed on its own, cold and with warm caches.

Run it with `just bench-site`. It answers the questions the static-sites plan left to a
measurement: which phase dominates a build, how much the `lru_cache`s on `parse_post`
and `build_post` save a rebuild, what precompressing and writing cost next to building,
and how much memory the whole build holds.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from collections.abc import Callable
from collections.abc import Sequence
from pathlib import Path

if sys.platform != "win32":
    import resource

from integration.blog.build import build_post
from integration.blog.parse import parse_post
from integration.blog.site import COMPRESSORS
from integration.blog.site import Built
from integration.blog.site import Sources
from integration.blog.site import build_site
from integration.blog.site import check_site
from integration.blog.site import encode_site
from integration.blog.site import parse_sources
from integration.blog.site import precompress
from integration.blog.site import with_host_files
from without_site import write

from benchmarks.site.corpus import write_corpus

PHASES = ("parse", "build", "encode", "check", "precompress", "write")
BASE = "https://blog.example"

# Phases timed against each other, as seconds, for one build.
type Timings = dict[str, float]


def timed[T](timings: Timings, phase: str, call: Callable[[], T]) -> T:
    """Run `call`, record how long it took under `phase`, and return its result."""
    start = time.perf_counter()
    result = call()
    timings[phase] = time.perf_counter() - start
    return result


def checked(sources: Sources, built: Built, files: dict[str, bytes]) -> dict[str, bytes]:
    """
    Check the site and add the files its host reads, which `headers_file` checks against
    every URL, so the two are timed as one phase.
    """
    check_site(built, files)
    return with_host_files(sources, files)


def one_build(source: Path, output: Path, *, per_page: int) -> tuple[Timings, dict[str, bytes]]:
    """
    Build the blog in `source` into `output` the way `site` and `write` do, timing each
    phase; the caches are whatever earlier builds in this process left in them.
    """
    timings: Timings = {}
    sources = timed(timings, "parse", lambda: parse_sources(source))
    built = timed(timings, "build", lambda: build_site(sources, BASE, per_page))
    files = timed(timings, "encode", lambda: encode_site(sources, built))
    hosted = timed(timings, "check", lambda: checked(sources, built, files))
    compressed = timed(timings, "precompress", lambda: precompress(hosted))
    timed(timings, "write", lambda: write(compressed, output))
    return timings, compressed


def clear_caches() -> None:
    """Empty the caches a rebuild in the same process would hit, so the next build is cold."""
    parse_post.cache_clear()
    build_post.cache_clear()
    for compress in COMPRESSORS.values():
        compress.cache_clear()  # type: ignore[attr-defined]


def best(runs: Sequence[Timings]) -> Timings:
    """Each phase's fastest time across `runs`: noise only ever makes a run slower."""
    return {phase: min(run[phase] for run in runs) for phase in PHASES}


def report(cold: Timings, warm: Timings, files: dict[str, bytes], posts: int) -> None:
    """Print each phase's cold and warm time, its share of a cold build, and the site's size."""
    pages = sum(1 for path in files if path.endswith("/"))
    sidecars = sum(1 for path in files if path.endswith((".br", ".zst", ".gz")))
    print(
        f"\n{posts:,} posts: {pages:,} pages, {len(files):,} files ({sidecars:,} precompressed copies), "
        f"{sum(map(len, files.values())) / 1e6:,.1f} MB written"
    )
    total_cold, total_warm = sum(cold.values()), sum(warm.values())
    print(f"  {'phase':<13}{'cold':>10}{'share':>8}{'warm':>10}{'warm/cold':>11}")
    for phase in PHASES:
        print(
            f"  {phase:<13}{cold[phase] * 1e3:>8.0f}ms{cold[phase] / total_cold:>8.0%}"
            f"{warm[phase] * 1e3:>8.0f}ms{warm[phase] / cold[phase]:>10.0%}"
        )
    print(f"  {'total':<13}{total_cold * 1e3:>8.0f}ms{'':>8}{total_warm * 1e3:>8.0f}ms{total_warm / total_cold:>10.0%}")
    # Windows has no `resource` module, so its runs report no peak.
    if sys.platform != "win32":
        # `ru_maxrss` is kilobytes on Linux and bytes on macOS.
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)
        print(f"  peak resident memory: {peak / 1e6:,.0f} MB")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1] if __doc__ else None)
    parser.add_argument("--posts", type=int, default=1000, help="how many posts to generate")
    parser.add_argument("--assets", type=int, default=100, help="how many binary images to put in static/")
    parser.add_argument("--asset-kb", type=int, default=500, help="the size of each image, in kilobytes")
    parser.add_argument("--repeat", type=int, default=3, help="how many cold and warm builds to take the best of")
    parser.add_argument("--per-page", type=int, default=10, help="posts per index page")
    parser.add_argument("--seed", type=int, default=0, help="the corpus generator's seed")
    arguments = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="bench-site-") as scratch:
        source, output = Path(scratch, "content"), Path(scratch, "public")
        write_corpus(
            source,
            posts=arguments.posts,
            asset_files=arguments.assets,
            asset_bytes=arguments.asset_kb * 1000,
            seed=arguments.seed,
        )
        one_build(source, output, per_page=arguments.per_page)  # warm up: imports, first-call setup
        colds: list[Timings] = []
        warms: list[Timings] = []
        files: dict[str, bytes] = {}
        for _ in range(arguments.repeat):
            clear_caches()
            cold, _ = one_build(source, output, per_page=arguments.per_page)
            warm, files = one_build(source, output, per_page=arguments.per_page)
            colds.append(cold)
            warms.append(warm)
        report(best(colds), best(warms), files, arguments.posts)


if __name__ == "__main__":
    main()
