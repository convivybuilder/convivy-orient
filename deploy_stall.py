#!/usr/bin/env python3.11
"""Watches Shipwright's root-run deploy step for Orient (CQ·196,
issue_01M71XY9RXSYKP0F7V09MSADFK) — step 7 of the account-move design
(shipwright/specs/orient-account-reads-and-runs, "Orient's deploy on each
merge").

After the move, a root-run job writes STATE_FILE each cycle, replacing
`com.convivy.orient-deploy-watch`, the LaunchAgent that ran deploy_watch.py
under the `agents` account until it retired 2026-11-18 (CQ·203). A step that
has died posts nothing, so Orient has to notice from outside it rather than
being told — this module polls the file from a background task in
`server._lifespan`, beside `_warm_merge_queue_cache` and gated the same way.

The four field names below (`checked_at`, `main_tip`, `deployed_commit`,
`last_refusal`) are Orient's proposal to Shipwright, which writes the file;
nothing here enforces them against a second writer.

No state file exists on any machine yet — `read_state()`
returns None in exactly that case (every install today), and `evaluate()`
then does nothing at all: no check, no banner, no signal. This module
merges before the migration for that reason.

Stall state (`_tracker`) lives only in this process. A restart that loses
it can post one more signal for a continuing stall — the cost of not
persisting across a restart nobody has named an occurrence for yet.
"""
from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import design_system as ds
import library_client
import orient_time

STATE_FILE = Path("/opt/builder/run/orient-deploy/state.json")

# serve.sh writes this just before server.py execs (see serve.sh) — the
# commit the running process is actually serving, independent of whether
# this module's own check triggered the restart.
SERVED_MARKER = Path.home() / ".orient-control" / "orient-serving-commit"

# Both triggers in `evaluate()` below use this same window: a stale
# `checked_at`, or `main_tip` differing from the served commit, each for
# over 30 minutes (CQ·196's own spec).
STALL_AFTER = timedelta(minutes=30)

SOURCE = "orient"
KIND = "deploy_stall"
ACTOR = "deploy-stall-watch"
PRODUCT = "convivy-orient"

# Poll cadence for the background task (server._watch_deploy_stall). A local
# file read plus one comparison is cheap, and the only IO this can trigger
# is a signal POST on the one poll a stall begins — so polling far inside
# the 30-minute threshold costs nothing and catches a stall promptly.
POLL_EVERY_S = 60


@dataclasses.dataclass(frozen=True)
class DeployState:
    checked_at: datetime
    main_tip: str
    deployed_commit: str
    last_refusal: str | None


def _parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def read_state() -> DeployState | None:
    """The root step's own state file, or None when it doesn't exist yet
    (every install today) — never mistaken for data, same contract as
    `read_served_commit` below."""
    try:
        raw = json.loads(STATE_FILE.read_text())
    except OSError:
        return None
    return DeployState(
        checked_at=_parse_iso(raw["checked_at"]),
        main_tip=raw["main_tip"],
        deployed_commit=raw["deployed_commit"],
        last_refusal=raw.get("last_refusal"),
    )


def read_served_commit() -> str | None:
    """Missing reads as None, never mistaken for data — same contract as
    `read_state`."""
    try:
        return SERVED_MARKER.read_text().strip()
    except OSError:
        return None


@dataclasses.dataclass
class Tracker:
    """In-process memory across polls — the state a single state-file read
    can't carry on its own.

    `divergence_since` times the second stall trigger (`main_tip` differing
    from the served commit); it is cleared the moment they agree and set the
    first time they don't. `stalled_since` is non-None for exactly as long as
    the health page should show the banner, and its None→non-None edge is
    the one moment `evaluate()` reports a stall beginning."""
    divergence_since: datetime | None = None
    stalled_since: datetime | None = None


_tracker = Tracker()


def evaluate(tracker: Tracker, now: datetime, state: DeployState | None,
            served_commit: str | None) -> bool:
    """Advance `tracker` by one poll's observation; return True exactly on
    the poll a stall begins (so the caller posts one signal for it, never
    one per check).

    `state is None` (no state file yet) is a no-op: there is no fresh check
    to end a running stall from, and nothing to start one either.

    A stall ends only on a fresh check (`checked_at` within the window)
    where the served commit already equals `main_tip` — recovering from a
    stale `checked_at` alone, with work still outstanding, does not end it;
    see the module docstring's four field names and CQ·196's own spec.
    """
    if state is None:
        return False

    if state.main_tip == served_commit:
        tracker.divergence_since = None
    elif tracker.divergence_since is None:
        tracker.divergence_since = now

    stale = now - state.checked_at > STALL_AFTER
    diverged_too_long = (tracker.divergence_since is not None
                         and now - tracker.divergence_since > STALL_AFTER)

    if not stale and state.main_tip == served_commit:
        tracker.stalled_since = None
        return False

    if (stale or diverged_too_long) and tracker.stalled_since is None:
        tracker.stalled_since = now
        return True
    return False


def _post_signal(state: DeployState, served_commit: str | None) -> None:
    library_client.create_signal(
        source=SOURCE, kind=KIND, actor=ACTOR, product=PRODUCT,
        privacy_class="internal",
        body="Orient's deploy stalled: root's deploy step for Orient has "
             "died or fallen behind origin/main.",
        refs={"checked_at": state.checked_at.isoformat(), "main_tip": state.main_tip,
              "served_commit": served_commit, "deployed_commit": state.deployed_commit,
              "last_refusal": state.last_refusal})


def poll_once() -> None:
    """One synchronous check: read the state file and the commit Orient
    serves, advance the module-level `Tracker`, and post a `deploy_stall`
    signal exactly when a stall just began. Blocking (file + HTTP IO) — the
    caller runs this through `asyncio.to_thread`, same as the merge-queue
    warmer."""
    state = read_state()
    served = read_served_commit()
    if evaluate(_tracker, datetime.now(timezone.utc), state, served):
        _post_signal(state, served)


_STALL_CADENCE = "within 30 minutes of a merge to main"


def freshness() -> ds.Freshness:
    """The health page's own stalled/clear verdict for Orient's deploy —
    read fresh on every request (ARCH-182) off the single in-process
    `Tracker`, same pattern as `code_health_build.freshness` reading its own
    `asof`."""
    if _tracker.stalled_since is None:
        return ds.Freshness(text="", stalled=False)
    return ds.Freshness(
        text=f"stall began {orient_time.fmt(_tracker.stalled_since, assume_utc=True)}",
        stalled=True,
        cadence=_STALL_CADENCE,
        reason="Root's deploy step for Orient may have died or fallen behind origin/main.",
    )
