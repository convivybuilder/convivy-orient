#!/usr/bin/env python3.11
"""Local mirror of the Library's per-row scorecard/judge Archives (CQ·181).

`scorecard-record` and `judge-record` are recorded ONE MEMORY PER ROW in the
Library (about 6,500 for scorecard, dozens for judge) — a `GET .../blob` per
row on every page request would defeat ARCH-182's per-request render. This
module keeps a durable JSON mirror under `STATE_ROOT` instead, written
atomically and synced on an interval by a background task started from
`server._lifespan`; `dashboard_build.normalize()` reads the mirror through
`scorecard_rows()`/`judge_rows()` rather than touching the Library per
request.

Each sync pass lists signals of the kind newest-first and stops at the first
signal id already mirrored, so only the blobs recorded since the last pass
are fetched — the first pass, with nothing mirrored yet, fetches every row.
A row is keyed by `run_id`; a row re-recorded after its fields change (e.g. a
PR merging after its scorecard row was first written) lands as a second
memory, and since a pass walks newest-first, the first occurrence of a given
`run_id` within one pass is always the newest one.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
import tempfile
from pathlib import Path

import library_client
from paths import STATE_ROOT

MIRROR_PRODUCT = "platform"
SCORECARD_KIND = "scorecard-record"
JUDGE_KIND = "judge-record"

MIRROR_DIR = STATE_ROOT / "scorecard-mirror"
SCORECARD_PATH = MIRROR_DIR / "scorecard-rows.json"
JUDGE_PATH = MIRROR_DIR / "judge-rows.json"


class MirrorUnavailable(Exception):
    """No sync of this kind has completed yet.

    Distinct from a sync that completed and found zero rows: a caller must
    render this as "unavailable", never as an empty table that reads as zero
    spend (`dashboard_build.normalize`'s own docstring)."""


def _read_state(path: Path) -> dict | None:
    """The mirrored `{"rows": {run_id: row}, "newest_signal_id": id}` state,
    or `None` if no sync of this kind has ever completed."""
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None


def _write_state(path: Path, state: dict) -> None:
    """Atomic write: a reader (`_read_state`, called from a page render on
    another thread) must never observe a partially-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(state, f)
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _rows_or_none(path: Path) -> list[dict] | None:
    state = _read_state(path)
    if state is None:
        return None
    return list((state.get("rows") or {}).values())


def scorecard_rows() -> list[dict] | None:
    """Mirrored `scorecard-record` rows, newest-`ingested_at`-wins per
    `run_id`, or `None` before the first sync of this kind has completed."""
    return _rows_or_none(SCORECARD_PATH)


def judge_rows() -> list[dict] | None:
    """Mirrored `judge-record` rows — same contract as `scorecard_rows`."""
    return _rows_or_none(JUDGE_PATH)


_INITIAL_PAGE = 100


def _list_new_signals(kind: str, stop_id: str | None) -> list[library_client.SignalRecord]:
    """Signals of `kind`, newest first, down to (not including) `stop_id` —
    the newest signal id mirrored on a previous pass. `stop_id=None` (no
    sync of this kind has ever completed) pages the whole kind, matching
    `library_client.list_signals`'s own no-cap behaviour — the first pass.

    Grows the page size by doubling rather than asking for everything: in
    steady state, a sync interval sees only a handful of new rows, so this
    stops within one or two requests instead of listing the whole table to
    find a stop id a few rows from the front."""
    if stop_id is None:
        return library_client.list_signals(kind=[kind], product=MIRROR_PRODUCT)
    cap = _INITIAL_PAGE
    while True:
        sigs = library_client.list_signals(kind=[kind], product=MIRROR_PRODUCT, cap=cap)
        for i, sig in enumerate(sigs):
            if sig.id == stop_id:
                return sigs[:i]
        if len(sigs) < cap:
            # The whole kind was read without meeting stop_id, so every row
            # here is treated as new; newest still wins per run_id.
            return sigs
        cap *= 2


def _sync_kind(kind: str, path: Path) -> None:
    state = _read_state(path) or {"rows": {}, "newest_signal_id": None}
    rows: dict = state.get("rows") or {}
    stop_id = state.get("newest_signal_id")
    new_sigs = _list_new_signals(kind, stop_id)
    if not new_sigs:
        if stop_id is None:
            # The first pass found nothing recorded yet — write the empty
            # state anyway, so `scorecard_rows()`/`judge_rows()` can tell
            # "synced, genuinely empty" apart from "never synced".
            _write_state(path, {"rows": rows, "newest_signal_id": None})
        return
    seen_this_pass: set[str] = set()
    for sig in new_sigs:
        blob = library_client.get_signal_blob(sig.id)
        if not blob:
            # Fail the pass rather than skip the row: the write below advances
            # `newest_signal_id` past this signal, so a skipped row would never
            # be fetched again.
            raise RuntimeError(f"{kind} memory {sig.id} has no readable blob")
        row = json.loads(blob)
        run_id = row["run_id"]
        # `new_sigs` is newest-first, so the first occurrence of a run_id
        # within this pass is always the newest; a later, older duplicate in
        # the same pass must not overwrite it.
        if run_id in seen_this_pass:
            continue
        seen_this_pass.add(run_id)
        rows[run_id] = row
    _write_state(path, {"rows": rows, "newest_signal_id": new_sigs[0].id})


def sync_once() -> None:
    """One sync pass over both kinds. Raises on a Library failure exactly as
    `library_client` does (its own module docstring) — the one caller that
    must not propagate a failure is `sync_forever` below, which degrades it
    into a backoff; a direct caller (the first pass, a test) sees the real
    error."""
    _sync_kind(SCORECARD_KIND, SCORECARD_PATH)
    _sync_kind(JUDGE_KIND, JUDGE_PATH)


# Not a fixed producer cadence (unlike code_health_build's daily harvest): a
# scorecard row lands whenever a dev-crew run finishes, so this just bounds
# how long a new row can sit unmirrored. 300s matches this repo's other
# background-sync tolerance for "a few minutes stale is fine"
# (merge_queue_build._CACHE_TTL).
_SYNC_EVERY = 300
_SYNC_MAX_BACKOFF = 1800  # 30 min, matching server._warm_merge_queue_cache


async def sync_forever() -> None:
    """Resync both kinds on an interval, in this process — the same shape as
    `server._warm_merge_queue_cache`: back off on repeated failure, reset to
    the normal cadence on success, and never let a failure here take the
    server down. A sync failure leaves the mirror exactly as stale as it was;
    the page already degrades to "unavailable" before the first sync ever
    completes, so there is nothing worse for a later failure to cause."""
    delay = _SYNC_EVERY
    while True:
        try:
            await asyncio.to_thread(sync_once)
            delay = _SYNC_EVERY
        except asyncio.CancelledError:
            raise
        except Exception as e:                                   # noqa: BLE001
            delay = min(delay * 2, _SYNC_MAX_BACKOFF)
            print(f"scorecard-mirror sync failed ({e!r}); next attempt in {delay:.0f}s",
                  file=sys.stderr)
        await asyncio.sleep(delay)
