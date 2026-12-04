# Copyright 2020 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Stage SVGs for COLRv0 nanoemoji build (copy, flatten gradients, picosvg, merge)."""

from __future__ import annotations

import argparse
import logging
import shutil
import sys
from multiprocessing import cpu_count, get_context
from pathlib import Path

from lxml import etree
from picosvg.svg import SVG

from colr_svg_sources import NOTO_SVG_DIR, NOTO_WAVED_FLAG_SVG_DIR, all_colr_svg_paths
from colrv0_merge_paths import (
    _STRICT_UNIONS,
    clip_and_drop_empty,
    merge_shapes_for_colrv0,
    rebuild_svg_with_shapes,
)
from colrv0_svg_prep import load_and_prepare_svg

STAGED_ROOT = Path("colrv0/staged")
STAGED_SVG = STAGED_ROOT / "svg"
STAGED_WAVED = STAGED_ROOT / "waved-svg"

log = logging.getLogger(__name__)

_STAGING_POOL_CONTEXT = "spawn"
_STAGING_POOL_MAX = 8
# Parallel PathOps unions can fail under memory pressure and inflate layer counts.


def _staging_process_count(jobs: int | None) -> int:
    if jobs is not None:
        return max(1, jobs)
    n = cpu_count() or 1
    return max(1, min(n, _STAGING_POOL_MAX))


def _dest_for_source(src: Path) -> Path:
    if src.parent.resolve() == NOTO_SVG_DIR.resolve():
        return STAGED_SVG / src.name
    if src.parent.resolve() == NOTO_WAVED_FLAG_SVG_DIR.resolve():
        return STAGED_WAVED / src.name
    raise ValueError(f"Unexpected svg path: {src}")


def stage_one(
    src: Path,
    dest: Path,
    *,
    non_consecutive: bool = True,
    snap_grid: float | None = None,
    disjoint_same_paint: bool = False,
) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    work = dest.with_suffix(".work.svg")
    shutil.copy2(src, work)
    try:
        root = load_and_prepare_svg(str(work))
        etree.ElementTree(root).write(
            work, encoding="utf-8", xml_declaration=True, pretty_print=False
        )
        svg = SVG.parse(work).topicosvg()

        shapes = tuple(svg.shapes())
        # Skipping non-consecutive merge on very large glyphs regresses layer count.
        allow_non_consecutive = non_consecutive and len(shapes) <= 600
        is_waved_flag = dest.parent.name == "waved-svg"
        merged_shapes = merge_shapes_for_colrv0(
            shapes,
            non_consecutive=allow_non_consecutive,
            snap_grid=snap_grid,
            disjoint_same_paint=disjoint_same_paint and not is_waved_flag,
            disjoint_bbox_only=is_waved_flag,
            waved_flag_merge=is_waved_flag,
        )
        merged = clip_and_drop_empty(rebuild_svg_with_shapes(svg, merged_shapes))
        merged.remove_empty_subpaths(inplace=True)
        if not tuple(merged.shapes()):
            raise ValueError("staged SVG has no drawable paths")
        dest.write_text(merged.tostring(), encoding="utf-8")
    finally:
        if work.exists():
            work.unlink()


def _stage_task(args):
    src, dest, non_consecutive, snap_grid, disjoint_same_paint = args
    _STRICT_UNIONS.set(True)
    try:
        stage_one(
            Path(src),
            Path(dest),
            non_consecutive=non_consecutive,
            snap_grid=snap_grid,
            disjoint_same_paint=disjoint_same_paint,
        )
        return ("ok", str(src), str(dest), None)
    except Exception as e:
        return ("retry", str(src), str(dest), str(e))


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--snap-grid",
        type=float,
        default=None,
        help="Optional coordinate snap grid (COLRv0 rung C)",
    )
    parser.add_argument(
        "--no-non-consecutive-merge",
        action="store_true",
        help="Only merge consecutive same-paint paths",
    )
    parser.add_argument(
        "--disjoint-same-paint-merge",
        action="store_true",
        help="Also cluster and union non-overlapping same-paint paths (slow on flags)",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=None,
        metavar="N",
        help=(
            "Parallel workers for emoji staging only "
            f"(default min(logical CPUs, {_STAGING_POOL_MAX}); flags always serial)"
        ),
    )
    args = parser.parse_args(argv)

    if STAGED_ROOT.exists():
        shutil.rmtree(STAGED_ROOT)
    STAGED_SVG.mkdir(parents=True)
    STAGED_WAVED.mkdir(parents=True)

    all_paths = all_colr_svg_paths()
    flag_paths = tuple(
        p
        for p in all_paths
        if p.parent.resolve() == NOTO_WAVED_FLAG_SVG_DIR.resolve()
    )
    emoji_paths = tuple(
        p for p in all_paths if p.parent.resolve() == NOTO_SVG_DIR.resolve()
    )
    failures: list[tuple[str, str]] = []
    non_consecutive = not args.no_non_consecutive_merge
    snap_grid = args.snap_grid
    disjoint_same_paint = args.disjoint_same_paint_merge

    log.info(
        "Staging %d waved flags serially (PathOps unions are RAM-heavy).",
        len(flag_paths),
    )
    for i, src in enumerate(flag_paths):
        dest = _dest_for_source(src)
        try:
            stage_one(
                src,
                dest,
                non_consecutive=non_consecutive,
                snap_grid=snap_grid,
                disjoint_same_paint=disjoint_same_paint,
            )
        except Exception as e:
            log.error("Failed %s: %s", src, e)
            failures.append((str(src), str(e)))
        if (i + 1) % 50 == 0:
            log.info("Staged flags %d / %d", i + 1, len(flag_paths))

    emoji_tasks = [
        (
            str(src),
            str(_dest_for_source(src)),
            non_consecutive,
            snap_grid,
            disjoint_same_paint,
        )
        for src in emoji_paths
    ]
    num_processes = _staging_process_count(args.jobs)
    log.info(
        "Staging %d emoji SVGs with %d processes (%s, max %d).",
        len(emoji_paths),
        num_processes,
        _STAGING_POOL_CONTEXT,
        _STAGING_POOL_MAX,
    )
    retry_list: list[tuple[str, str, str]] = []
    done = 0
    pool_ctx = get_context(_STAGING_POOL_CONTEXT)
    with pool_ctx.Pool(processes=num_processes) as pool:
        for status, src, dest, err in pool.imap_unordered(_stage_task, emoji_tasks):
            done += 1
            if status == "ok":
                pass
            else:
                log.warning("Worker failed %s: %s", src, err)
                retry_list.append((src, dest, err or "unknown error"))
            if done % 200 == 0:
                log.info("Staged emoji %d / %d", done, len(emoji_paths))

    for src, dest, worker_err in retry_list:
        log.info(
            "Retrying %s in main process after worker failure: %s",
            src,
            worker_err,
        )
        try:
            stage_one(
                Path(src),
                Path(dest),
                non_consecutive=non_consecutive,
                snap_grid=snap_grid,
                disjoint_same_paint=disjoint_same_paint,
            )
        except Exception as e:
            log.error("Failed %s: %s", src, e)
            failures.append((src, str(e)))

    log.info(
        "Staged %d SVGs to %s",
        len(all_paths) - len(failures),
        STAGED_ROOT,
    )
    if failures:
        for src, err in failures[:20]:
            log.error("  %s: %s", src, err)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())