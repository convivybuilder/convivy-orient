#!/usr/bin/env python3.11
"""Local mirror of the Library's per-call KB telemetry Archives (CQ·184).

`kb-query` and `kb-materialization` are recorded ONE MEMORY PER ROW in the
Library (hourly posts of ~500 and ~400 rows a day respectively) — a `GET
.../blob` per row on every `/kb` request would defeat ARCH-182's per-request
render, the same problem `scorecard_mirror.py` (CQ·181) solves for the
scorecard/judge Archives; this module is that module's shape applied to this
kind. This keeps a durable JSON mirror under `STATE_ROOT` instead, written
atomically and synced on an interval by a background task started from
`server._lifespan`; `kb_build.py` reads the mirror through `query_rows()`/
`mat_rows()` rather than touching the Library per request.

Each sync pass lists signals of the kind newest-first and stops at the first
signal id already mirrored, so only the blobs recorded since the last pass
are fetched — the first pass, with nothing mirrored yet, fetches every row.

**Unlike the scorecard mirror, a row here has no natural key and is never
re-recorded after it is posted**, so each row is keyed by its own signal id
rather than by a run id with newest-wins — there is no later duplicate to
prefer. Only the fields `kb_build.query_stats()`/`mat_stats()` actually read
are kept per row (`QUERY_FIELDS`/`MAT_FIELDS`): the Bosun's materialization
post carries a large `rules` array neither function reads, and keeping it
would make an already-growing (~1,000 rows/day, rewritten whole on every
sync) mirror grow faster for no reader.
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
QUERY_KIND = "kb-query"
MAT_KIND = "kb-materialization"

MIRROR_DIR = STATE_ROOT / "kb-telemetry-mirror"
QUERY_PATH = MIRROR_DIR / "query-rows.json"
MAT_PATH = MIRROR_DIR / "mat-rows.json"

# The fields kb_build.query_stats() reads off a kb-query row.
QUERY_FIELDS = frozenset({"tool", "query", "empty", "hit_limit", "latency_ms", "run_id", "ts"})
# The fields kb_build.mat_stats() reads off a kb-materialization row.
MAT_FIELDS = frozenset({"project", "profile", "outcome", "agents", "skills", "total_docs", "ts"})


def _read_state(path: Path) -> dict | None:
    """The mirrored `{"rows": {signal_id: row}, "newest_signal_id": id}`
    state, or `None` if no sync of this kind has ever completed."""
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


def query_rows() -> list[dict] | None:
    """Mirrored `kb-query` rows, or `None` before the first sync of this kind
    has completed — distinct from a sync that completed and found zero rows,
    which `kb_build` must render as "no traffic yet," never as
    "unavailable.\""""
    return _rows_or_none(QUERY_PATH)


def mat_rows() -> list[dict] | None:
    """Mirrored `kb-materialization` rows — same contract as `query_rows`."""
    return _rows_or_none(MAT_PATH)


_INITIAL_PAGE = 100


def _list_new_signals(kind: str, stop_id: str | None) -> list[library_client.SignalRecord]:
    """Signals of `kind`, newest first, down to (not including) `stop_id` —
    the newest signal id mirrored on a previous pass. `stop_id=None` (no
    sync of this kind has ever completed) pages the whole kind, matching
    `library_client.list_signals`'s own no-cap behaviour — the first pass.

    Grows the page size by doubling rather than asking for everything: in
    steady state, a sync interval sees only a handful of new rows, so this
    stops within one or two requests instead of listing the whole kind to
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
            # here is treated as new.
            return sigs
        cap *= 2


def _sync_kind(kind: str, path: Path, keep_fields: frozenset[str]) -> None:
    state = _read_state(path) or {"rows": {}, "newest_signal_id": None}
    rows: dict = state.get("rows") or {}
    stop_id = state.get("newest_signal_id")
    new_sigs = _list_new_signals(kind, stop_id)
    if not new_sigs:
        if stop_id is None:
            # The first pass found nothing recorded yet — write the empty
            # state anyway, so `query_rows()`/`mat_rows()` can tell "synced,
            # genuinely empty" apart from "never synced".
            _write_state(path, {"rows": rows, "newest_signal_id": None})
        return
    for sig in new_sigs:
        blob = library_client.get_signal_blob(sig.id)
        if not blob:
            # Fail the pass rather than skip the row: the write below advances
            # `newest_signal_id` past this signal, so a skipped row would never
            # be fetched again.
            raise RuntimeError(f"{kind} memory {sig.id} has no readable blob")
        row = json.loads(blob)
        # Keyed by signal id, not a field inside the row: unlike a scorecard
        # row, this row carries no natural key and is never re-recorded, so
        # there is no later duplicate to prefer over an earlier one.
        rows[sig.id] = {k: row[k] for k in keep_fields if k in row}
    _write_state(path, {"rows": rows, "newest_signal_id": new_sigs[0].id})


def sync_once() -> None:
    """One sync pass over both kinds. Raises on a Library failure exactly as
    `library_client` does (its own module docstring) — the one caller that
    must not propagate a failure is `sync_forever` below, which degrades it
    into a backoff; a direct caller (the first pass, a test) sees the real
    error."""
    _sync_kind(QUERY_KIND, QUERY_PATH, QUERY_FIELDS)
    _sync_kind(MAT_KIND, MAT_PATH, MAT_FIELDS)


# Posted hourly by the Bosun's kb-telemetry-post job, so a few minutes stale
# is no loss — this just bounds how long a new row can sit unmirrored, the
# same tolerance `scorecard_mirror._SYNC_EVERY` picked for the same reason.
_SYNC_EVERY = 300
_SYNC_MAX_BACKOFF = 1800  # 30 min, matching scorecard_mirror._SYNC_MAX_BACKOFF


async def sync_forever() -> None:
    """Resync both kinds on an interval, in this process — the same shape as
    `scorecard_mirror.sync_forever`: back off on repeated failure, reset to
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
            print(f"kb-telemetry-mirror sync failed ({e!r}); next attempt in {delay:.0f}s",
                  file=sys.stderr)
        await asyncio.sleep(delay)
