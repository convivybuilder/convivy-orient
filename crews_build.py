#!/usr/bin/env python3.11
"""The Crews page — /crews (epic issue_01M08YM8MTNSTAEG1NV7E2GYRV, "One page
answers what every crew is doing right now, and where they are in it").

The operator's full spec (2026-08-20 broadening, epic comment): per project, roster,
utilization, cost, recent activity with dispatch detail, Course progress, and
live Bosun state, combined with the Chart House's own ledgers. "This page
overlaps Chart House, Dashboards and the knowledge base on purpose — a
different lens on the same information, not a second store of it."

Four quarters shipped here, all buildable without a Library change:

- **Roster**: `roster_build.load_roster()`, unchanged — reused, not
  reimplemented, so this page can never disagree with /engineering/roster
  about who's dispatchable where.
- **Where they are in the work**: `library_client.list_issue_items()`,
  grouped by product — active count (open + claimed) and how many of those
  carry a linked PR (`refs.pr_url`).
- **Held leases**: `library_client.list_leases()` (new — see library_client.py),
  joined to issue items by root_id for product attribution, since a lease
  itself carries no product column (the Library scopes it through the root
  item, deliberately — see `LeaseRecord`'s docstring). Three states, not two
  (issue_01M1F1F8M4TZ0FN917DGB1Q62Q): dead is rendered as its own state, not
  filtered out — "nothing holds this" and "something abandoned this" are
  different answers, per the epic's own wording — and a live lease running
  low on time is split further into "near expiry" versus comfortably "alive"
  (`_lease_state`), so a crew about to lose its hold is visible before it
  does, not just after — judged against the served `LeasePolicy`
  (`list_leases()`'s own envelope, alongside the rows) rather than a
  hardcoded grace/max-lease guess, since those are Library tunables that
  move.
- **Cost**: reuses `chart_house_build`'s rollup and alias lookup directly
  (`_cost_rollup`/`_cost_for`/`_cost_aliases`) rather than recomputing —
  one source of truth for "what a project's runs cost", read through two
  lenses. Every black-box crew's own run is stripped out of that rollup
  before any per-crew lookup (`_without_black_box`) and summed instead into
  one "Black-box crews" total (`_black_box_cost`), shown only to a
  whole-fleet viewer — the operator's 2026-11-27 ruling that a black-box
  crew's spend (`private: true`, or the newer `reporting: "black-box"` a
  unit that cannot be `private` still carries) is tracked as one group,
  never its own row, on a page that lists several crews side by side.
- **Refusals**: `library_client.list_lease_refusals()` (new), the fourth
  item of the epic's original spec and the one it said had to be asked of
  the Library first. It was: `GET /lease-refusals` shipped 2026-08-22 and
  this page's footer went on saying no route existed. Rendered as a count
  per crew AND as the collisions themselves, because the epic's reason for
  wanting them is "who collided with whom" — a count names nobody, and two
  crews repeatedly blocking each other is invisible in a number and obvious
  in a list.

Crew identity is `roster_build.discover_projects()`'s own self-updating list
— the same set that already answers "who has a dispatchable crew" for
/engineering/roster — rather than `project_build.known_projects()` (a
narrower area list Chart House uses for "which repos read as a project").
The two lists disagree at the edges (roster's discovery adds a handful of
crews with no project of their own, a product's own backend-only repo, the
`*-commercial` sandboxes;
`known_projects()` has `keel`, `platform`, `company`, none of which have
their own `.claude/agents` crew) — deliberate, not a bug: this page is about
who can be DISPATCHED, which is roster's question, not Chart House's.

**Live Bosun state** (the operator reading /crews at their screen, 2026-09-02) is now
built: `library_client.list_live_runs()` reads `GET /runs`, which the
Library serves live — `{"runs": [...], "available": bool, "reason":
str | None, "generated_at": str | None, "stale_after_seconds": float,
"count": int}`. `generated_at` is null whenever the register did not supply
one — on every degraded answer (`reason` names which failure it was) and
also on a successful answer whose payload omits the key — so this page
null-checks it regardless of what `available` says, and renders a degraded
answer as degraded, naming `reason`, never as "no runs". A per-crew "in
flight" count on each row and the full list under "Live Bosun state" both
read from this one call.

**Crew sessions** (CQ·89) come from `library_client.list_live_sessions()`,
the Library's `GET /sessions`, which forwards the run register's sessions
under the contract `agent-platform/contracts/run-register-api-sessions`.
ADR-0050 keeps Orient off the Bosun's control channel, so this chain route is
the only way a working co with nothing dispatched shows here. A working
session marks its crew's "In flight" cell, its last event feeds "Last
activity", and the "Crew sessions" section lists every session the viewer may
see. Attribution and the free-text bound are `_sessions_by_repo`'s and
`_working_on_html`'s docstrings.

**Course progress is NOT rendered here, and that is settled rather than
pending** (the operator, 2026-09-03: "Isn't course progress already covered in the
Chart house page? I don't think we need it here"). It is — `/chart-house`
renders one row per live Course with its steps classified done / approved /
proposed / unspecified, a counts line, and a state chip separating "awaits
your sign-off" from "underway" from "running uncharted". Checked before
removing the panel: six products carry a live Course and the Chart House
renders all six, so nothing would be added here that is not already
answered there.

**A second reason, which is the one that would have bitten.** A Course's
`product` key is not this page's crew slug. The Bosun's Course is keyed
`bosun` while `/crews` keys the crew `agent-platform` — the same divergence
`chart_house_build._BEAD_PROJECT_ALIAS_KEYS` exists for. Joining Courses here
would silently drop the Bosun until someone copied that alias table, and a
second copy of an alias table is how one goes stale.

This page carried an `awaiting_state` panel claiming Orient needed "a client
for GET /courses" until 2026-09-03. **The claim was false the whole time** —
`library_client.list_courses` and `get_course` exist and both
`chart_house_build` and `issue_build` consume them. Its probe read
`GET /courses -> 200`, which confirms the LIBRARY serves the route and says
nothing about whether Orient has a client, so it returned 200 either way and
made a false claim look verified. **A probe of a Library route cannot check
an `owner="orient"` claim**; the shape that works is `contradicted_by`,
holding the value that would falsify the claim at render time, as
`security_build` does.

**Sessions and runs, in flight and past** (issue_01M15C5W1GFGC81CW7YNCB0CP9,
the operator 2026-08-29). A run's full history (CQ·153, E23,
issue_01M4WXCWC5YSWSGGHR33S6EXFG) comes from the Library's finished-run
records (`library_client.list_finished_runs`, each one a `model_resolution`
signal the Bosun writes once a dispatched run ends), merged with the live
register (`library_client.list_live_runs`) by run id so a run moving from in
flight to finished appears exactly once — never in both places and never in
neither. **No module here reads a run's own directory**: this page holds no
copy of `~/Convivy/agent-runs`, and a run-history render is the same on any
machine that can reach the Library, including one that never ran a crew.

A record written before the Bosun's own `crew`/`purpose`/`started_at`/
`ended_at`/`duration_s`/`trial` change (agent-platform#1107) carries none of
those six fields — rendered as "not recorded" or an em dash, never dropped,
with `produced_at` standing in for the missing `started_at` for ordering and
display. The record carries no dispatch task sentence, label, dispatching
co-session, or PR/file count, so the "Dispatched for" cell shows the run's
purpose and work item instead, and the outcome cell drops the PR/file
counts it used to carry from a local `outcome.json`.

Each crew row that has a run in the last `RUNS_DEFAULT_WINDOW_DAYS` days gets
an expander: every run underneath it, grouped by the crew that dispatched it
(or "dispatching crew not recorded" for a pre-#1107 record), with agent, what
it was dispatched for, duration, model, cost, and outcome. Capped per crew
(`RUNS_PANEL_LIMIT`) with a link to `/crews/runs`, the click-through to the
same list over a caller-chosen window (`from`/`to`, one crew at a time,
clamped to `RUNS_MAX_WINDOW_DAYS` so a hand-typed range can't force an
unbounded Library read). When the Library cannot be reached for the
finished-run read, the run history says so in place of itself rather than
rendering empty or falling back to a local file.
"""
from __future__ import annotations

import datetime as dt
import logging
from collections import defaultdict
from html import escape
from urllib.parse import quote

import chart_house_build as ch
import crew_registry
import design_system as ds
import library_client
import orient_time
import project_build
import roster_build
import site_config
from paths import STATE_ROOT

OUT = STATE_ROOT / "site"

_logger = logging.getLogger(__name__)

# --- sessions and runs, read from the Library's finished-run records --------
#
# issue_01M15C5W1GFGC81CW7YNCB0CP9: "the Crews page is supposed to show
# sessions, subagent runs including tasks and costs, both currently in flight
# and past." CQ·153 (E23, issue_01M4WXCWC5YSWSGGHR33S6EXFG) moved the "past"
# half off local run directories and onto the Library's finished-run records
# (`library_client.list_finished_runs`, one `model_resolution` signal per
# dispatched run the Bosun's `agentctl` ends), merged with the live register
# (`library_client.list_live_runs`) by run id:
#
# - A finished run's own `repo` is the crew attribution — authoritative,
#   the same role `meta.repo` played on the local file this replaced.
# - A run present in BOTH the live register and the finished records is
#   finished: it counts toward the panel and the in-flight total exactly
#   once, from the finished side, and never appears in "Live Bosun state".
# - A record written before the Bosun's own `crew`/`purpose`/`started_at`/
#   `ended_at`/`duration_s`/`trial` change (agent-platform#1107) carries none
#   of those six fields; rendered as "not recorded" or an em dash, never
#   dropped, with `produced_at` standing in for a missing `started_at`.
# - The record carries no dispatch task sentence, label, dispatching
#   co-session, or PR/file count — gaps against the old local-file shape,
#   not bugs to work around. The "Dispatched for" cell shows purpose and
#   work item instead; the outcome cell carries no PR/file counts.
#
# **Bounded, on purpose.** `RUNS_MAX_WINDOW_DAYS` clamps the window a
# hand-typed `from`/`to` range can ask for, same as before; `/crews/runs`
# also narrows the read to one crew via the Library's `repo` filter, so it
# does not have to page through every other crew's runs in the same window.

# The recent slice shown inline on /crews, and this page's own default when
# no explicit range is given.
RUNS_DEFAULT_WINDOW_DAYS = 3
# A hand-typed custom range is clamped here — the read stays bounded no
# matter what a URL asks for.
RUNS_MAX_WINDOW_DAYS = 30
# Runs shown per crew panel on /crews itself before "N more — view all".
RUNS_PANEL_LIMIT = 12
# Runs shown on /crews/runs (one crew, a chosen window) before truncating.
RUNS_PAGE_LIMIT = 300

# This page is about CREWS, not repos, and the two names diverge (the operator reading
# /crews, 2026-09-02: "I see... the Bosun CO is working, but... the
# 'agent-platform' (which we need to change to Bosun) line"). ADR-0042's own
# crew table (`platform/decisions/0042-crews-not-projects-and-the-keel-splits`)
# is the source: crew `bosun` = repo `agent-platform`, `library` = Library,
# `convivy-orient` = Orient, `substrate` = Steward. `roster_build.load_roster()`'s
# `label` is the REPO's display name — right for /engineering/roster, which is
# a repo view — so this overrides it here rather than changing
# roster_build's labels, which would relabel the repo view too.
# WHICH repos need an override is the same judgment call chart_house_build's
# alias tables make for the same reason — the registry has no field for "this
# repo's name diverges from its project's crew label" on its own. The keys
# stay literal; only the display name each maps to is read fresh from the
# registry (the owning project's own `display`) rather than retyped.
_CREW_NAME_OVERRIDE_KEYS = ("agent-platform", "library", "convivy-orient", "substrate")


def _crew_name_overrides() -> dict[str, str]:
    """Each of `_CREW_NAME_OVERRIDE_KEYS`' owning project's own `display`,
    found by reverse lookup through the registry's `repos` lists. An
    unreadable registry, or a key the registry has lost, answers the empty
    dict, so the caller falls back to `roster_build`'s own repo-view label
    rather than a stale copy of this table."""
    try:
        unit_map = crew_registry.units()
    except crew_registry.RegistryUnavailable:
        return {}
    repo_to_display = {
        repo: unit["display"] for unit in unit_map.values()
        for repo in unit.get("repos") or ()
        if isinstance(unit.get("display"), str) and unit["display"].strip()}
    return {key: repo_to_display[key] for key in _CREW_NAME_OVERRIDE_KEYS
            if key in repo_to_display}


def _parse_date(value: str | None) -> dt.date | None:
    """`fromisoformat` only ever produces a year in `[MINYEAR, MAXYEAR]` —
    exactly `date.min`/`date.max`'s range — so it raises `ValueError` for
    every malformed or out-of-range string, never `OverflowError`. The real
    protection against boundary dates is `_sub_days_clamped` and
    `_window_to_datetimes`'s own handling of `date.max`, both covered by
    direct tests."""
    if not value:
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def _sub_days_clamped(d: dt.date, days: int) -> dt.date:
    """`d - timedelta(days=days)`, clamped to `date.min` instead of raising
    OverflowError when `d` is near the boundary — reachable via `?to=` from
    any full-tier caller (e.g. `?to=0001-01-01`)."""
    try:
        return d - dt.timedelta(days=days)
    except OverflowError:
        return dt.date.min


def _window_to_datetimes(since: dt.date, until: dt.date) -> tuple[dt.datetime, dt.datetime]:
    """`since`/`until` (inclusive calendar dates) to naive-UTC datetimes
    covering both whole days, for `library_client.list_finished_runs` —
    `until` runs through its last microsecond rather than its midnight, so a
    caller asking for "today" gets today's runs, not none of them.

    `dt.datetime.combine` cannot overflow past `datetime.min`/`datetime.max`
    for any `date.min`/`date.max` input, unlike the day-by-day walk the old
    local-file reader needed to guard against — a hand-typed `?to=9999-12-31`
    is safe here with no clamping of its own."""
    return (dt.datetime.combine(since, dt.time.min),
            dt.datetime.combine(until, dt.time(23, 59, 59, 999999)))


def resolve_window(query: dict | None) -> tuple[dt.date, dt.date, bool]:
    """(since, until, is_custom) from `from`/`to` query params, or the
    default recent slice when neither is given. Clamped to
    RUNS_MAX_WINDOW_DAYS regardless of what a hand-edited URL asks for, so
    the read this drives stays bounded."""
    query = query or {}
    today = dt.datetime.now(dt.timezone.utc).date()
    since = _parse_date(query.get("from"))
    until = _parse_date(query.get("to"))
    if since is None and until is None:
        return _sub_days_clamped(today, RUNS_DEFAULT_WINDOW_DAYS - 1), today, False
    until = until or today
    since = since or _sub_days_clamped(until, RUNS_DEFAULT_WINDOW_DAYS - 1)
    if since > until:
        since, until = until, since
    if (until - since).days > RUNS_MAX_WINDOW_DAYS:
        since = _sub_days_clamped(until, RUNS_MAX_WINDOW_DAYS)
    return since, until, True


def _elapsed_seconds(start, end, *, assume_utc: bool = False) -> float | None:
    """`assume_utc` matters for a naive `datetime` — a parsed ISO string
    carrying its own offset (the old local-file shape) doesn't need it, but
    `library_client`'s naive-UTC datetimes (the current shape) do, exactly
    as `orient_time.to_mst`'s own docstring describes."""
    s = orient_time.to_mst(start, assume_utc=assume_utc)
    e = orient_time.to_mst(end, assume_utc=assume_utc)
    if s is None or e is None:
        return None
    return max((e - s).total_seconds(), 0.0)


def _clip(text: str | None, n: int = 72) -> str | None:
    """A task is a paragraph; a label is a word. Clip either to one line
    rather than letting it set the row height (issue thread, comment 1354,
    "clip it rather than letting it set the row height")."""
    if not text:
        return None
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _clippable(text: str | None, n: int = 72) -> str:
    """`text`, clipped to `n` chars via `_clip`, as a native `<details>` that
    expands to the full text in place on click when it was actually clipped —
    plain escaped text otherwise. Nothing here throws the rest of the string
    away the way a bare `_clip()` call used to (the operator, reading /crews,
    2026-09-02: "there needs to be a way to click the ellipsis and expand the
    full text"). Both states are escaped; a task is free-form text that can
    contain anything a command line can.

    A `<details>` growing taller than one line inside a CSS grid cell does not
    break the grid's column tracks — track widths are fixed independently of
    a cell's content height, so an open `.cr-clip` only grows that row, never
    a neighboring column (checked against `.cr-run`'s and `.cr-row`'s actual
    grid rules, both fixed-track; see `_CSS`'s `align-items:start` on those
    rows, chosen over `baseline` for exactly this reason)."""
    if not text:
        return "—"
    clipped = _clip(text, n)
    if clipped == text:
        return escape(text)
    return (f'<details class="cr-clip"><summary>{escape(clipped)}</summary>'
            f'<div class="cr-clip-full">{escape(text)}</div></details>')


def _fmt_ago(seconds: float | None) -> str:
    """A duration since some past moment, at day/hour/minute granularity —
    "4m", "2h13m", "3d" — never finer, since a reader scanning "last
    activity" across a table of crews wants the shape of the gap, not its
    exact second. Em dash for "nothing known" (never "0s" — a crew this page
    has no timestamp for at all is a different fact from one active a moment
    ago, and `_last_activity_by_crew` already keeps that distinction; this
    only formats what it's given)."""
    if seconds is None:
        return "—"
    seconds = max(int(round(seconds)), 0)
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _rem = divmod(rem, 60)
    if days:
        return f"{days}d"
    if hours:
        return f"{hours}h{minutes:02d}m"
    if minutes:
        return f"{minutes}m"
    return "just now"


def _fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    seconds = int(round(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h{m:02d}m"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


_EXIT_LABELS = {
    # healthy
    "completed": "completed",
    "committed_not_pushed": "committed, not pushed",
    "committed_local_only": "committed, no remote",
    "superseded": "superseded",
    # attention — neither healthy nor failed; see activity_build.py's
    # ATTENTION_EXIT_LABELS for why primary_mutated isn't classed as failed
    "primary_mutated": "primary checkout changed",
    # failed
    "errored": "errored",
    "killed": "killed",
    "budget_refused": "budget refused",
    "capacity_refused": "capacity refused",
}


def _outcome_summary(exit_status: str | None, *, in_flight: bool) -> str:
    """What a run did, in one line. A finished-run record's `exit_status` is
    the only outcome field this repo reads (`library_client.FinishedRun`
    carries no PR/file count — the local `outcome.json` this replaced did,
    and that detail is gone with it, not dropped by this function)."""
    if in_flight:
        return "running"
    if exit_status is None:
        return "no outcome recorded"
    return _EXIT_LABELS.get(exit_status, exit_status)


def _finished_run_view(fr: library_client.FinishedRun) -> dict:
    """One finished run's record, normalized to the shape `_run_row_html`
    and `_dispatched_for_html` share with `_live_run_view`'s in-flight rows.

    `started_at` falls back to `produced_at` when the record predates the
    Bosun's own `started_at` field (agent-platform#1107) — it is both this
    row's displayed start and `_runs_by_crew`'s sort key, so an older record
    still orders and renders rather than sorting as if it never happened.
    `duration_s` falls back to `ended_at - started_at` when the record
    predates `duration_s` itself but does carry both timestamps; a record
    with neither renders "—", never a dropped run."""
    duration_s = fr.duration_s
    if duration_s is None and fr.started_at is not None and fr.ended_at is not None:
        duration_s = max((fr.ended_at - fr.started_at).total_seconds(), 0.0)
    return {
        "run_id": fr.run,
        "agent": fr.persona or "—",
        "purpose": fr.purpose,
        "work_item": fr.work_item,
        "task": None,
        "started_at": fr.started_at or fr.produced_at,
        "ended_at": fr.ended_at,
        "in_flight": False,
        "duration_s": duration_s,
        "model": fr.model_resolved or fr.model or "—",
        "cost_usd": fr.cost.usd if fr.cost is not None else None,
        "cost_known": fr.cost is not None,
        "outcome_text": _outcome_summary(fr.exit_status, in_flight=False),
        "crew": fr.crew,
        "activity_at": fr.ended_at or fr.started_at or fr.produced_at,
    }


def _live_run_view(run, now: dt.datetime) -> dict:
    """One live-register row with no finished record yet, in the same shape
    `_finished_run_view` produces. The live register carries a raw dispatch
    `task` but no purpose or work item — `_dispatched_for_html` prefers
    `task` when it is set, which is exactly the running-only case."""
    duration_s = (_elapsed_seconds(run.started_at, now, assume_utc=True)
                  if run.started_at is not None else None)
    return {
        "run_id": run.run_id,
        "agent": run.agent or "—",
        "purpose": None,
        "work_item": None,
        "task": run.task,
        "started_at": run.started_at,
        "ended_at": None,
        "in_flight": True,
        "duration_s": duration_s,
        "model": "—",
        "cost_usd": None,
        "cost_known": False,
        "outcome_text": _outcome_summary(None, in_flight=True),
        "crew": None,
        "activity_at": None,
    }


def _dispatched_for_html(rv: dict) -> str:
    """The "Dispatched for" cell. A live run with no finished record yet
    carries no purpose or work item, only the live register's raw dispatch
    `task` — shown clipped with click-to-expand, the one case `task` is set.
    A finished run shows its purpose as primary text and its work item, when
    present, as a secondary link to its issue page. A record with neither
    purpose nor work item nor task shows an em dash."""
    task = rv.get("task")
    if task:
        return f'<span class="cr-run-primary">{_clippable(task)}</span>'
    purpose = rv.get("purpose")
    work_item = rv.get("work_item")
    if not purpose and not work_item:
        return '<span class="cr-run-primary">—</span>'
    primary = escape(purpose) if purpose else "—"
    secondary = ""
    if work_item:
        href = f"/engineering/issues/{quote(work_item)}"
        secondary = (f'<span class="cr-run-secondary">'
                    f'<a href="{escape(href, quote=True)}">{escape(work_item)}</a></span>')
    return f'<span class="cr-run-primary">{primary}</span>{secondary}'


def _sibling_repo_rows(rows) -> dict[str, str]:
    """{repo: row} for every repo the registry lists under a crew whose home
    repo is one of `rows`, when that repo has no row of its own (`knowledge`
    on the Library's row, `vivy-landing` on Vivy's). E23: a finished run is
    never in neither list, and roster discovery gives these repos no row.

    `rows` is already scoped to the viewer, and a sibling repo belongs to the
    same project as its home repo, so this cannot place a run outside the
    viewer's scope. An unreadable registry answers the empty dict: such a run
    attributes to no row, the same as a repo no crew lists."""
    try:
        out: dict[str, str] = {}
        for slug, unit in crew_registry.units().items():
            home = crew_registry.home_repo(slug)
            if home not in rows:
                continue
            for repo in unit.get("repos") or ():
                if repo not in rows:
                    out[repo] = home
        return out
    except crew_registry.RegistryUnavailable:
        return {}


def _runs_by_crew(finished_runs: list, live_runs: list, finished_ids: frozenset[str],
                  now: dt.datetime, *, siblings: dict[str, str] | None = None,
                  ) -> dict[str, list[dict]]:
    """{repo: [run_view, ...]}, newest first — every finished run in the
    window plus every live run NOT already finished, attributed to the crew
    row by the record's own `repo` (the repo the run worked in), or by the
    row `siblings` names for a repo with no row of its own. A live run
    already in `finished_ids` is excluded here: it is finished, and
    `_finished_run_view` already produced its row."""
    siblings = siblings or {}
    out: dict[str, list[dict]] = defaultdict(list)
    for fr in finished_runs:
        if fr.repo:
            out[siblings.get(fr.repo, fr.repo)].append(_finished_run_view(fr))
    for run in live_runs:
        if run.run_id and run.run_id in finished_ids:
            continue
        if run.repo:
            out[siblings.get(run.repo, run.repo)].append(_live_run_view(run, now))
    for views in out.values():
        views.sort(key=lambda v: v["started_at"] or dt.datetime.min, reverse=True)
    return dict(out)


def _live_runs_by_crew(runs: list, finished_ids: frozenset[str], *,
                       siblings: dict[str, str] | None = None) -> dict[str, list]:
    """{repo: [LiveRunRecord, ...]} from the Bosun's live register
    (`library_client.list_live_runs()`) — the "runs on foot right now"
    column and panel. A run already in `finished_ids` is finished, however
    recently the register last saw it, so it is excluded here: it must not
    double-count toward "in flight" once its finished record has landed.
    `siblings` places a repo with no row of its own, as in `_runs_by_crew`."""
    siblings = siblings or {}
    out: dict[str, list] = defaultdict(list)
    for run in runs:
        if run.run_id and run.run_id in finished_ids:
            continue
        if run.repo:
            out[siblings.get(run.repo, run.repo)].append(run)
    return dict(out)


def _sessions_by_repo(sessions: list) -> dict[str, list]:
    """{repo: [LiveSessionRecord, ...]} from the Library's `GET /sessions`.

    **The Library's attribution is the one this page uses.** The run
    register resolves a session's `crew` from its working directory by
    containment in a registered project's home directory, and that is also
    the slug its privacy filter checked. This page keys rows by repo, so
    `crew_registry.home_repo` maps the project to the repo its home
    directory names. Attribution is never re-derived from a session's own
    `cwd` here: doing so would let the page and the privacy wall disagree
    about which crew a session belongs to (CQ·89, constraint 2). A session
    whose project has no home repo, or a registry that cannot be read,
    attributes to no row; such a session still appears in the sessions list
    under its own `crew` slug."""
    out: dict[str, list] = defaultdict(list)
    try:
        for s in sessions:
            repo = crew_registry.home_repo(s.crew) if s.crew else None
            if repo:
                out[repo].append(s)
    except crew_registry.RegistryUnavailable:
        return {}
    return dict(out)


def _is_working(session) -> bool:
    """A session the register says is alive and working. `alive` and
    `state` come from the session's own state machine, never from heartbeat
    age (the contract)."""
    return session.alive is True and session.state == "working"


def _last_activity_by_crew(slugs, *, live_runs_by_crew: dict[str, list],
                           runs_by_crew: dict[str, list[dict]],
                           now: dt.datetime,
                           live_sessions_by_crew: dict[str, list] | None = None,
                           ) -> dict[str, dt.datetime | None]:
    """{slug: most-recent-activity-datetime-or-None}, the max of three
    signals: a live in-flight run (activity is NOW — the window bounds the
    other two, so this is the one signal that can't just be read off a
    timestamp), the newest finished run's `activity_at` in that same window
    (`ended_at`, else `started_at`, else `produced_at` — `_finished_run_view`'s
    own fallback order), and a live session's last observed event. There is
    no co-session heartbeat signal any more: the local co-session record this
    once read is gone with the rest of the local run-directory read (CQ·153).

    **`last_event_age` is the live-session analogue of the old
    `heartbeat_at` signal** — "when did something last happen", not "is a
    crew live right now" — and must stay that, never a liveness check."""
    out: dict[str, dt.datetime | None] = {}
    for slug in slugs:
        candidates: list[dt.datetime] = []
        if live_runs_by_crew.get(slug):
            candidates.append(now)
        for rv in runs_by_crew.get(slug, []):
            ts = orient_time.to_mst(rv.get("activity_at"), assume_utc=True)
            if ts is not None:
                candidates.append(ts)
        for s in (live_sessions_by_crew or {}).get(slug, []):
            age = s.last_event_age
            if isinstance(age, (int, float)) and not isinstance(age, bool) and age >= 0:
                candidates.append(now - dt.timedelta(seconds=age))
        out[slug] = max(candidates) if candidates else None
    return out


# --- data ---------------------------------------------------------------------


def _work_by_crew(items: list) -> dict[str, dict]:
    """{product: {"active": n, "in_review": n}} — active is open + claimed;
    in_review is the subset of those carrying a linked PR (`refs.pr_url`),
    the cheapest available proxy for "where in the work" without a second
    state-machine reimplementation. `items` is unfiltered by parent type, so
    full detail is one click away at /engineering/issues (Epics) and
    /engineering/corrections (Corrections), both filtered, since the
    Epics/Corrections split (PR #232) moved corrections off the former page."""
    out: dict[str, dict] = defaultdict(lambda: {"active": 0, "in_review": 0})
    for item in items:
        if item.state not in ("open", "claimed"):
            continue
        bucket = out[item.product]
        bucket["active"] += 1
        if (item.refs or {}).get("pr_url"):
            bucket["in_review"] += 1
    return dict(out)


# A lease with this little time left is marked "near expiry" instead of
# merely counted as alive (issue_01M1F1F8M4TZ0FN917DGB1Q62Q). There is no
# fleet history to calibrate this from — every lease on this machine measured
# while writing this was already dead, none near-expiry — so the number is a
# starting guess: long enough that a reader checking /crews every few minutes
# sees the warning before the lease actually dies, short enough that it
# doesn't fire hours in advance for every held lease. Revisit once a real
# near-expiry lease has actually been observed against it. This is the
# RUNWAY CUTOFF — "how soon do we warn" — a different question from
# LEASE_HEARTBEAT_STALE_MINUTES below ("how long since a check-in counts as
# quiet"); see `_lease_state` for why the two are not interchangeable.
LEASE_NEAR_EXPIRY_MINUTES = 15

# How long since a heartbeat before it stops excusing a short runway on the
# GRACE arm (see `_grace_arm_binds`). Kept as its own constant, not reused
# from LEASE_NEAR_EXPIRY_MINUTES above, even though both start at 15: a lease
# with `remaining <= LEASE_NEAR_EXPIRY_MINUTES` under the grace arm implies
# `heartbeat_age >= grace - LEASE_NEAR_EXPIRY_MINUTES`, which is only ever
# `< LEASE_NEAR_EXPIRY_MINUTES` itself when grace is tuned below double that
# cutoff — at the shipped 4-hour default the two constants sharing one name
# would silently never both matter on the same lease.
LEASE_HEARTBEAT_STALE_MINUTES = 15


def _grace_arm_binds(lease, policy: library_client.LeasePolicy | None) -> bool:
    """Whether the GRACE arm of the Library's `expires_at = min(heartbeat_at
    + grace, taken_at + max_lease)` is what actually set this lease's expiry
    — the only arm a fresh heartbeat can excuse, since the max-lease arm is a
    hard cap from checkout that the holder's activity cannot move.

    Computed independently from `policy` and the lease's own timestamps
    rather than trusted from `expires_at` alone, because `expires_at` on the
    wire doesn't say which arm produced it.

    Returns `False` — meaning "do not suppress, warn" — whenever the policy
    or either timestamp needed to tell the arms apart is missing. That is a
    deliberate asymmetry: a wrongly suppressed warning is the exact failure
    this page exists to catch (a lease dying quietly while marked healthy), a
    wrongly shown one is merely a false alarm, so an unresolvable case must
    fail toward the warning.
    """
    if policy is None or lease.taken_at is None or lease.heartbeat_at is None:
        return False
    grace_end = lease.heartbeat_at + dt.timedelta(seconds=policy.grace_seconds)
    max_end = lease.taken_at + dt.timedelta(seconds=policy.max_lease_seconds)
    return grace_end <= max_end


def _lease_state(lease, now: dt.datetime,
                  policy: library_client.LeasePolicy | None = None) -> tuple[str, float | None]:
    """(state, remaining_seconds) for one lease at `now` — one of "dead",
    "near_expiry" or "alive". `remaining_seconds` is only set for
    "near_expiry" (clamped to >=0, for display); the other two states carry
    `None`.

    `now` and both lease timestamps are naive UTC, matching the Library's own
    `lease.is_dead()` convention and what `library_client._iso` already
    produces — so this never touches a timezone.

    A dead lease is dead regardless of its clock. `expires_at` of `None` on a
    non-dead lease is unexpected — the Library's own `is_dead()` already
    treats a lease whose `taken_at`/`heartbeat_at` can't be parsed as dead
    server-side, so a genuinely live row should always carry a derivable
    expiry — but it must not crash and must not read as urgent for a TTL this
    page cannot see, so it renders as ordinary "alive" (logged, since it's a
    row shape nothing should produce).

    **Why `heartbeat_at` alone is not enough.** `expires_at` on the wire is
    already `min(heartbeat_at + grace, taken_at + max_lease)` — so a short
    runway alone doesn't say WHY: it reads identically whether the holder has
    gone quiet on the GRACE arm, or is pinned against the immovable MAX_LEASE
    cap while being actively heartbeated. Only the first is the false alarm
    this guard exists to prevent (`_grace_arm_binds`, checked with `policy`
    against the served tunables); the second is unambiguous no matter how
    fresh the heartbeat is, because the cap does not move for it. A previous
    version of this function suppressed on heartbeat freshness alone and, at
    the shipped defaults (grace=4h, max_lease=24h), that suppressed every
    near-expiry max-lease case and none of the grace-arm ones it was written
    for — exactly backwards.
    """
    if lease.dead:
        return "dead", None
    if lease.expires_at is None:
        _logger.warning("crews_build: live lease %s has no expires_at", lease.id)
        return "alive", None
    remaining = (lease.expires_at - now).total_seconds()
    if remaining > LEASE_NEAR_EXPIRY_MINUTES * 60:
        return "alive", None
    if _grace_arm_binds(lease, policy) and lease.heartbeat_at is not None:
        heartbeat_age = (now - lease.heartbeat_at).total_seconds()
        if heartbeat_age < LEASE_HEARTBEAT_STALE_MINUTES * 60:
            return "alive", None
    return "near_expiry", max(remaining, 0.0)


def _leases_by_crew(leases: list, items: list, *,
                     policy: library_client.LeasePolicy | None = None,
                     now: dt.datetime | None = None) -> dict[str, dict]:
    """{product: {"alive": n, "near_expiry": [remaining_seconds, ...], "dead": n}},
    joined via each lease's root_id — a lease carries no product of its own
    (see LeaseRecord's docstring). Three states, not two: dead already read as
    distinct from absent; near_expiry is now split out of what used to be a
    single undifferentiated "live" count, per `_lease_state`'s reasoning.

    `policy` is threaded straight through to `_lease_state` — the served
    `LeasePolicy` from the same `list_leases()` call `leases` came from, or
    `None` when the Library's response didn't carry one, which `_lease_state`
    treats as "warn rather than suppress."

    `now` is a parameter (defaulting to the real current time) so a caller —
    this module's own tests included — can pin the clock a near-expiry lease
    is judged against, rather than the render racing a wall-clock deadline."""
    now = now or dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    if policy is None:
        _logger.warning("crews_build: no lease policy served — every short-runway "
                         "lease this render warns as near_expiry, since grace-arm "
                         "suppression can't be computed without it. Check the "
                         "Library's GET /leases response for a `policy` object "
                         "carrying integer grace_seconds and max_lease_seconds")
    product_of = {item.id: item.product for item in items}
    out: dict[str, dict] = defaultdict(lambda: {"alive": 0, "near_expiry": [], "dead": 0})
    for lease in leases:
        product = product_of.get(lease.root_id)
        if product is None:
            continue
        state, remaining = _lease_state(lease, now, policy)
        if state == "near_expiry":
            out[product]["near_expiry"].append(remaining)
        else:
            out[product][state] += 1
    return dict(out)


def _refusals_by_crew(refusals: list) -> dict[str, int]:
    """{product: n}. A refusal names its own product, so unlike `_leases_by_crew`
    this needs no join — see `LeaseRefusalRecord`'s docstring. A refusal whose
    product is null is counted nowhere rather than under a placeholder crew: the
    collision list below still shows it, so it is visible without inventing an
    attribution the row does not carry."""
    out: dict[str, int] = defaultdict(int)
    for refusal in refusals:
        if refusal.product:
            out[refusal.product] += 1
    return dict(out)


def _visible_repos(scope: frozenset[str], whole_fleet: bool) -> frozenset[str] | None:
    """The repo names (roster_build's own project-slug identity, e.g.
    "agent-platform" rather than the registry's "bosun") the viewer's scope
    reaches — `None` means every repo, for a `whole_fleet` viewer (E19·4,
    issue_01M35K5JQ7Z7MHYZGWRSB5F85M).

    This page's "crew" is a repo, not a registry project slug — the same gap
    `crew_registry.repos_in_scope`'s own docstring names (a repo's own name
    is not always its owning project's registry slug) — so that function,
    which already resolves a project slug the Library returns to the repo
    names a project unit lists, is reused rather than a second alias table
    grown here."""
    if whole_fleet:
        return None
    return crew_registry.repos_in_scope(scope)


def _non_home_repos() -> frozenset[str]:
    """Every repo a crew lists besides its home repo. An unreadable registry
    answers the empty set, the same way `_sibling_repo_rows` degrades."""
    try:
        return frozenset(
            repo
            for slug, unit in crew_registry.units().items()
            if (home := crew_registry.home_repo(slug)) is not None
            for repo in unit.get("repos") or ()
            if repo != home)
    except crew_registry.RegistryUnavailable:
        return frozenset()


def _roster_counts(scope: frozenset[str], whole_fleet: bool) -> dict[str, dict]:
    """{slug: {"label": str, "agents": n}} from roster_build's own payload —
    reused, not reimplemented, so this page can't disagree with the roster
    page about who's dispatchable.

    A roster project whose slug is not a repo the viewer's scope reaches
    (`_visible_repos`) is dropped before any row is built for it (E19·4) —
    the same "filter before grouping" rule `issue_build.live_html` applies.

    The roster gives a repo like `www` or `knowledge` a row of its own, because
    it has its own profile. This page is about crews, so such a repo stays off
    it and `_sibling_repo_rows` places its runs on its crew's row."""
    roster = roster_build.load_roster()
    visible = _visible_repos(scope, whole_fleet)
    non_home = _non_home_repos()
    out = {}
    for proj in roster["projects"]:
        if visible is not None and proj["slug"] not in visible:
            continue
        if proj["slug"] in non_home:
            continue
        agent_count = sum(len(lane["agents"]) for lane in proj["lanes"])
        label = _crew_name_overrides().get(proj["slug"], proj["label"])
        out[proj["slug"]] = {"label": label, "agents": agent_count}
    return out


# --- render ---------------------------------------------------------------------


def _cell(value, empty="—") -> str:
    return escape(str(value)) if value else empty


# The crew table's columns, in render order — one place both the header row
# (`_crew_table_head_html`) and each data row (`_row`) draw from, so a column
# can't be added to one and forgotten in the other. `key` is what a header
# button's `data-col` and the click-to-sort JS resolve by index rather than
# by name (simpler than a name-keyed lookup client-side, and the index is
# fixed by this same list at render time either way).
_CREW_COLUMNS = ("name", "last_activity", "in_flight", "roster", "work",
                 "leases", "refused", "cost")


def _row(slug: str, label: str, agents: int, work: dict | None,
         leases: dict | None, cost: dict | None, refusals: int = 0, *,
         in_flight: int = 0, last_activity: dt.datetime | None = None,
         now: dt.datetime | None = None, sessions_working: int = 0,
         black_box: bool = False) -> str:
    active = work["active"] if work else 0
    in_review = work["in_review"] if work else 0
    work_cell = f"{active} active" + (f" · {in_review} in review" if in_review else "") \
        if active else "—"
    lease_cell = "—"
    lease_total = 0
    if leases:
        lease_total = leases["alive"] + len(leases["near_expiry"]) + leases["dead"]
        parts = []
        if leases["near_expiry"]:
            times = ", ".join(_fmt_duration(s) for s in sorted(leases["near_expiry"]))
            n = len(leases["near_expiry"])
            parts.append(f'<span class="cr-lease-near">{n} near expiry '
                        f'({escape(times)})</span>')
        if leases["alive"]:
            parts.append(f'<span class="cr-lease-alive">{leases["alive"]} alive</span>')
        if leases["dead"]:
            parts.append(f'<span class="cr-lease-dead">{leases["dead"]} dead</span>')
        if parts:
            lease_cell = " · ".join(parts)
    cost_usd = cost["cost_usd"] if cost else 0.0
    cost_cell = f"${cost['cost_usd']:,.2f} · {cost['runs']} run{'s' if cost['runs'] != 1 else ''}" \
        if cost else "—"
    if black_box:
        # A black-box crew's runs are summed into the one group total below
        # the table (CQ·213), so its own cell says where they went rather than
        # reading "—" as if it never ran.
        cost_cell = "in the black-box total"
    href = f"/projects/{slug}" if slug in project_build.known_projects() else None
    name_html = (f'<a href="{escape(href, quote=True)}">{escape(label)}</a>'
                if href else escape(label))
    now = now or orient_time.now()
    # Empty (never "0") is what makes a never-active crew sort last regardless
    # of direction — the click-to-sort JS treats an empty `data-sort` as
    # "unknown, always after every known value" for every column, not just
    # this one (the operator: "a crew with no activity sorts last, never first").
    activity_sort = f"{last_activity.timestamp():.0f}" if last_activity else ""
    activity_cell = _fmt_ago((now - last_activity).total_seconds()) if last_activity else "—"
    # A working co with nothing dispatched is in flight too (the operator, 2026-09-02:
    # "the Bosun CO is working, but there's nothing indicating that"). The
    # sort key stays the run count.
    in_flight_parts = []
    if in_flight:
        in_flight_parts.append(f"{in_flight} running")
    if sessions_working:
        in_flight_parts.append("co working" if sessions_working == 1
                               else f"{sessions_working} cos working")
    in_flight_cell = " · ".join(in_flight_parts) or "—"
    return (f'<div class="cr-row" role="row">'
            f'<span class="cr-row-name" data-sort="{escape(label.lower(), quote=True)}">'
            f'{name_html}</span>'
            f'<span class="cr-row-cell" data-sort="{escape(activity_sort, quote=True)}">'
            f'{escape(activity_cell)}</span>'
            f'<span class="cr-row-cell" data-sort="{in_flight}">{escape(in_flight_cell)}</span>'
            f'<span class="cr-row-cell" data-sort="{agents}">{_cell(agents)}</span>'
            f'<span class="cr-row-cell" data-sort="{active}">{_cell(work_cell)}</span>'
            f'<span class="cr-row-cell" data-sort="{lease_total}">{lease_cell}</span>'
            f'<span class="cr-row-cell" data-sort="{refusals}">{_cell(refusals)}</span>'
            f'<span class="cr-row-cell" data-sort="{cost_usd}">{escape(cost_cell)}</span>'
            f'</div>')


def _crew_table_head_html() -> str:
    """The crew table's header — one `<button>` per column (native focus and
    Enter/Space activation, no `role`/`tabindex` needed), each carrying the
    `data-col` index the click-to-sort JS reorders `.cr-group`s by
    (`_CREW_SORT_JS`).
    "Last activity" is marked as the page's default sort so the arrow it
    shows on load matches the order `live_html` actually rendered rows in —
    JS reads that marker to initialize its own state without re-sorting
    already-correctly-ordered rows on page load."""
    labels = {"name": "Crew", "last_activity": "Last activity", "in_flight": "In flight",
              "roster": "Roster", "work": "Work", "leases": "Leases", "refused": "Refused",
              "cost": f"{ch.WINDOW_DAYS}d cost"}
    cells = []
    for i, key in enumerate(_CREW_COLUMNS):
        is_default = key == "last_activity"
        default_attr = ' data-default-dir="desc"' if is_default else ""
        arrow = "▾" if is_default else ""
        cls = "cr-sort-btn cr-sort-active" if is_default else "cr-sort-btn"
        cells.append(f'<button type="button" class="{cls}" data-col="{i}"{default_attr}>'
                    f'{escape(labels[key])}<span class="cr-sort-arrow">{arrow}</span></button>')
    return f'<div class="cr-row cr-row-head" role="row">{"".join(cells)}</div>'


def _dispatching_crew_label(slug: str | None, roster: dict, *, whole_fleet: bool) -> str:
    """The group line's crew name. The record's `crew` is a project slug
    (`bosun`), while `roster` is keyed by repo (`agent-platform`) and holds
    only the viewer's visible rows, so the slug is matched as a row key
    first and then through `crew_registry.home_repo`.

    A dispatching crew that matches no visible row is named only to a
    whole-fleet viewer. A scoped viewer sees "another crew": the run sits in
    a repo they may see, but the crew that dispatched it may be one the
    scope exists to hide, and naming it would leak that crew's existence.

    `slug` is `None` for a pre-#1107 record or a live run with no finished
    record, neither of which carries a dispatching crew."""
    if slug is None:
        return "dispatching crew not recorded"
    info = roster.get(slug)
    if info is None:
        try:
            repo = crew_registry.home_repo(slug)
        except crew_registry.RegistryUnavailable:
            repo = None
        info = roster.get(repo) if repo else None
    if info is not None:
        return f"dispatched by {info['label']}"
    return f"dispatched by {slug}" if whole_fleet else "dispatched by another crew"


def _run_row_html(rv: dict, *, black_box: bool = False) -> str:
    """`black_box`: the row belongs to a black-box crew, whose spending shows
    only inside the one group total (the operator, 2026-11-27, CQ·214), so
    its cost cell says where the figure went, matching `_row`'s cell."""
    started = orient_time.fmt(rv["started_at"], assume_utc=True) if rv["started_at"] else "—"
    if rv["in_flight"]:
        dur = f"running ({_fmt_duration(rv['duration_s'])} so far)"
    else:
        dur = _fmt_duration(rv["duration_s"])
    if black_box:
        cost = "in the black-box total"
    elif rv["in_flight"] and not rv["cost_known"]:
        cost = "in progress"
    elif not rv["cost_known"]:
        cost = "cost not recorded"
    elif isinstance(rv["cost_usd"], (int, float)):
        cost = f"${rv['cost_usd']:,.2f}"
    else:
        cost = "cost not recorded"
    return (f'<div class="cr-run">'
            f'<span class="cr-run-agent">{escape(rv["agent"])}</span>'
            f'<span class="cr-run-label">{_dispatched_for_html(rv)}</span>'
            f'<span class="cr-run-when">{escape(started)}</span>'
            f'<span class="cr-run-dur">{escape(dur)}</span>'
            f'<span class="cr-run-model">{escape(rv["model"])}</span>'
            f'<span class="cr-run-cost">{escape(cost)}</span>'
            f'<span class="cr-run-outcome">{escape(rv["outcome_text"])}</span>'
            f'</div>')


def _run_columns_head_html() -> str:
    """The run table's column headers — shared by the per-crew panel
    (`_runs_panel_html`) and the custom-window page (`runs_html`) so the two
    can never drift apart (the operator, reading /crews, 2026-09-02: the expanded
    panel had none at all)."""
    return ('<div class="cr-run cr-run-head">'
            '<span class="cr-run-agent">Agent</span>'
            '<span class="cr-run-label">Dispatched for</span>'
            '<span class="cr-run-when">Started</span>'
            '<span class="cr-run-dur">Duration</span>'
            '<span class="cr-run-model">Model</span>'
            '<span class="cr-run-cost">Cost</span>'
            '<span class="cr-run-outcome">Outcome</span>'
            '</div>')


def _runs_panel_html(slug: str, runs: list[dict], since: dt.date, until: dt.date,
                     roster: dict, *, whole_fleet: bool, black_box: bool = False) -> str:
    """The crew panel's expand-into-run-detail (issue_01M15C5W1GFGC81CW7YNCB0CP9):
    a native <details> — no JS needed — grouped by the crew that DISPATCHED
    each run (`rv["crew"]`, a finished record's own `crew` field; `None` for
    a pre-#1107 record or a still-live run), capped at RUNS_PANEL_LIMIT with
    a link to the unbounded custom-window page for the rest."""
    if not runs:
        return ""
    shown = runs[:RUNS_PANEL_LIMIT]
    order: list[str | None] = []
    grouped: dict[str | None, list[dict]] = {}
    for rv in shown:
        key = rv["crew"]
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(rv)
    groups_html = "".join(
        f'<div class="cr-run-session">'
        f'<div class="cr-run-session-line">{escape(_dispatching_crew_label(key, roster, whole_fleet=whole_fleet))}</div>'
        + "".join(_run_row_html(rv, black_box=black_box) for rv in grouped[key])
        + '</div>'
        for key in order)
    more = len(runs) - len(shown)
    href = f"/crews/runs?product={escape(quote(slug), quote=True)}"
    more_html = (f'<div class="cr-run-more">{more} more in this window — '
                f'<a href="{href}">view all</a></div>') if more > 0 else ""
    window_label = f"{since.isoformat()} to {until.isoformat()}"
    return (f'<details class="cr-runs">'
            f'<summary>{len(runs)} run{"s" if len(runs) != 1 else ""} '
            f'({escape(window_label)})</summary>'
            f'<div class="cr-runs-body">{_run_columns_head_html()}{groups_html}{more_html}'
            f'<div class="cr-run-custom"><a href="{href}">custom time window &rarr;</a></div>'
            f'</div></details>')


def _collision(refusal) -> str:
    """One collision, as the sentence the epic wants: who was refused, by whom,
    and on what. The blocking ROOT is named rather than the requested item —
    that root is the subtree the fence covers, so it is what the two crews
    actually contended for, and it is the thing either of them can act on.

    **THE WITHHELD CASE IS SAID, NOT BLANKED** (reviewer, PR #200). When the
    blocking subtree is outside the reading credential's scope the Library omits
    the holder, the lease and the root, and sends `blocked: true` instead so the
    row still reads as "something held this". Rendering that through the normal
    template produces "blocked by — on —", which looks like a parsing fault
    rather than the privacy boundary it is. Orient's credential is `*`-scoped
    today so this shape does not arrive, and that is a fact about one token
    rather than a promise of the contract.

    **THE CAPTION SAYS WHERE THE FENCE SAT AND STOPS THERE.** Two earlier
    versions each claimed more than the row supports. The first read `blocks_by`
    as "an epic fenced a sibling", which is wrong because `live_conflicts` tags
    a lease on the requested item itself `"ancestor"` too. The second compared
    the blocking root against the requested item and called equality a race for
    the same work, which is wrong for the case it most needed to be right about:
    a leaf leases its PARENT, so two crews racing for the identical leaf never
    compare equal (reviewer, PR #200, both rounds).

    Whether the other crew wanted the same item is not on this row and is not
    inferred here — `issue_01M0RCF408K7TBE0N9VP224MGA` asks the Library for it.
    A reader who wants it today has the root and the requester on the line and
    can look. That is less than the page could say and all that is true.
    """
    when = orient_time.fmt(refusal.at, assume_utc=True) if refusal.at else "—"
    if refusal.blocked:
        return (f'<div class="cr-col">'
                f'<span class="cr-col-who">{escape(refusal.requester)}</span>'
                f'<span class="cr-col-arrow">blocked</span>'
                f'<span class="cr-col-on">by a crew outside this view, on '
                f'<code>{escape(refusal.requested_item_id)}</code></span>'
                f'<span class="cr-col-when">{escape(when)}</span>'
                f'</div>')
    root = refusal.blocking_root_id or "—"
    if refusal.fence_was_the_requested_item:
        by = " (the item itself)"
    elif refusal.blocks_by == "ancestor":
        by = " (which fences what it asked for)"
    elif refusal.blocks_by == "descendant":
        by = " (which sits under what it asked for)"
    else:
        by = ""
    return (f'<div class="cr-col">'
            f'<span class="cr-col-who">{escape(refusal.requester)}</span>'
            f'<span class="cr-col-arrow">blocked by</span>'
            f'<span class="cr-col-who">{escape(refusal.blocking_holder or "—")}</span>'
            f'<span class="cr-col-on">on <code>{escape(root)}</code>{by}</span>'
            f'<span class="cr-col-when">{escape(when)}</span>'
            f'</div>')


def _live_run_line_html(run) -> str:
    started = orient_time.fmt(run.started_at, assume_utc=True) if run.started_at else "—"
    return (f'<div class="cr-live-run">'
            f'<span class="cr-live-run-repo">{escape(run.repo or "—")}</span>'
            f'<span class="cr-live-run-agent">{escape(run.agent or "—")}</span>'
            f'<span class="cr-live-run-task">{_clippable(run.task)}</span>'
            f'<span class="cr-live-run-when">{escape(started)}</span>'
            f'</div>')


def _visible_refusals(refusals: list, visible: frozenset[str] | None) -> list:
    """Drop a refusal whose own `product` the viewer's scope does not reach
    (E19·4). `visible is None` is the whole-fleet viewer, who sees every
    refusal including the unattributed ones (`product` is nullable on the
    row — `_refusals_by_crew`'s own docstring); a scoped viewer sees neither
    an out-of-scope product's collision nor an unattributed one, the same
    default-deny rule the Library's own disclosure bound rests on for this
    page (`test_crews_is_full_tier_only_because_the_disclosure_bound_depends_on_it`)."""
    if visible is None:
        return list(refusals)
    return [r for r in refusals if r.product in visible]


def _visible_live_runs(runs: list, visible: frozenset[str] | None,
                       finished_ids: frozenset[str]) -> list:
    """Drop a live Bosun run whose own `repo` the viewer's scope does not
    reach (E19·4) — the raw "Live Bosun state" list is not keyed by roster
    slug the way the in-flight column is, so it needs its own filter rather
    than inheriting one from `_roster_counts`. Also drop a run already in
    `finished_ids`: it is finished, not on foot, however recently the
    register last saw it (CQ·153 — a run appears here XOR in a crew's run
    panel, never both)."""
    out = [r for r in runs if not (r.run_id and r.run_id in finished_ids)]
    if visible is None:
        return out
    return [r for r in out if r.repo in visible]


def _live_runs_section_html(result, visible: frozenset[str] | None,
                            finished_ids: frozenset[str]) -> str:
    """The real "Live Bosun state" panel (the operator, reading /crews, 2026-09-02:
    replacing the `awaiting_state` placeholder now that
    `library_client.list_live_runs()` exists). `available: False` is the
    Library successfully reporting its OWN upstream (the Bosun) didn't
    answer — rendered by naming `reason`, never blanked and never read as
    "no runs", which would be indistinguishable from the healthy empty case
    to a reader (this module's own docstring, and the reasoning
    `library_client`'s module docstring already applies to a hard request
    failure — this is the same rule one layer up, for a soft one the wire
    itself reports)."""
    if not result.available:
        reason = result.reason or "no reason given"
        return ds.empty_state(f"Live Bosun state is unavailable right now — {reason}.")
    runs = _visible_live_runs(result.runs, visible, finished_ids)
    if not runs:
        return ds.empty_state("No runs on foot right now.")
    as_of = ""
    if result.generated_at:
        as_of = (f'<p class="cr-sub">As of '
                f'{escape(orient_time.fmt(result.generated_at, assume_utc=True))}.</p>')
    rows = "".join(_live_run_line_html(r) for r in runs)
    return as_of + f'<div class="cr-live-runs">{rows}</div>'


# The longest working-on line this page shows, in characters, after its
# whitespace is collapsed to single spaces (CQ·89, constraint 3).
WORKING_ON_LIMIT = 140


def _session_state_text(session) -> str:
    """The register's own state-machine fields in words."""
    if session.alive is False:
        return "ended"
    if session.alive is None or not session.state:
        return "state unknown"
    if session.state == "working":
        return "working" if session.progressing is not False else "working, transcript not moving"
    return session.state


def _working_on_html(session, show_text: bool) -> str:
    """The line a session wrote about itself, bounded.

    **The text reaches only a whole-fleet viewer.** `working_on` is free text
    the session wrote, and a black-box crew can hand its content to any
    session it can message, where it lands in a normal crew's row that no row
    filter has a reason to drop (CQ·89, constraint 1; ADR-0043's amendment).
    This page cannot establish where a line came from. A whole-fleet viewer is
    the operator, who already sees every crew, so nothing crosses a wall by
    showing it to them. A scoped viewer sees the session's state and no text.

    **What does reach the page is one line of at most `WORKING_ON_LIMIT`
    characters**, whitespace collapsed and escaped, with no expander: a raw
    cross-session message pasted whole has been seen in this field
    (constraint 3), and the bound is the point."""
    if not show_text:
        return '<span class="cr-sess-quiet">shown to the whole-fleet view only</span>'
    text = " ".join((session.working_on_text or "").split())
    if not text:
        return '<span class="cr-sess-quiet">nothing written</span>'
    if len(text) > WORKING_ON_LIMIT:
        text = text[:WORKING_ON_LIMIT - 1].rstrip() + "\u2026"
    stale = ' <span class="cr-sess-quiet">(stale)</span>' if session.working_on_stale else ""
    return f"{escape(text)}{stale}"


def _session_line_html(session, show_text: bool) -> str:
    ctx = (f"{session.ctx_pct:.0f}% context"
           if isinstance(session.ctx_pct, (int, float)) and not isinstance(session.ctx_pct, bool)
           else "context unknown")
    runs = session.agent_run_count
    runs_text = f"{runs} run{'s' if runs != 1 else ''} out" if runs else "no runs out"
    last = (f"last event {_fmt_ago(session.last_event_age)} ago"
            if isinstance(session.last_event_age, (int, float)) else "no event seen")
    return (f'<div class="cr-sess">'
            f'<span class="cr-sess-crew">{escape(session.crew or "—")}</span>'
            f'<span class="cr-sess-name">{escape(session.session or "—")}</span>'
            f'<span class="cr-sess-state">{escape(_session_state_text(session))}</span>'
            f'<span class="cr-sess-meta">{escape(last)} · {escape(ctx)} · {escape(runs_text)}</span>'
            f'<span class="cr-sess-doing">{_working_on_html(session, show_text)}</span>'
            f'</div>')


def _visible_sessions(sessions: list, by_repo: dict[str, list],
                      visible: frozenset[str] | None) -> list:
    """Every session for a whole-fleet viewer; for a scoped viewer, only the
    sessions whose project's home repo is in reach (E19·4). A session that
    attributes to no repo is dropped for a scoped viewer, the default-deny
    rule `_visible_refusals` applies to an unattributed refusal."""
    if visible is None:
        return list(sessions)
    return [s for repo, rows in by_repo.items() if repo in visible for s in rows]


def _sessions_section_html(result, by_repo: dict[str, list],
                           visible: frozenset[str] | None, show_text: bool) -> str:
    """The crews' live sessions from the Library's `GET /sessions`. An
    `available: False` answer names its reason and is never rendered as "no
    sessions", which would look like the healthy empty case."""
    if not result.available:
        reason = result.reason or "no reason given"
        return ds.empty_state(f"Session state is unavailable right now — {reason}.")
    sessions = _visible_sessions(result.sessions, by_repo, visible)
    if not sessions:
        return ds.empty_state("No crew session is running right now.")
    sessions.sort(key=lambda x: (not _is_working(x), x.crew or "", x.session or ""))
    as_of = ""
    if result.generated_at:
        as_of = (f'<p class="cr-sub">As of '
                f'{escape(orient_time.fmt(result.generated_at, assume_utc=True))}.</p>')
    rows = "".join(_session_line_html(x, show_text) for x in sessions)
    return as_of + f'<div class="cr-sessions">{rows}</div>'


def live_html(scope: frozenset[str], whole_fleet: bool) -> str:
    """Render /crews at request time, restricted to the viewer's project
    scope (E19·4, issue_01M35K5JQ7Z7MHYZGWRSB5F85M): a crew whose repo is not
    reachable from `scope` carries no row, no runs panel, no in-flight count
    and no cost figure; the lease-refusal "Collisions" list and the raw
    "Live Bosun state" list — the two sections not keyed by roster slug, so
    filtering the roster alone would not reach them — are filtered against
    the same visible-repo set. `whole_fleet`
    (`crew_registry.covers_every_project(scope)`, computed by the caller)
    gates nothing further here beyond lifting that filter entirely, since
    every figure on this page already carries its own project."""
    visible = _visible_repos(scope, whole_fleet)
    roster = _roster_counts(scope, whole_fleet)
    items = library_client.list_issue_items()
    lease_result = library_client.list_leases(state="all")
    refusals = _visible_refusals(library_client.list_lease_refusals(), visible)
    live_runs_result = library_client.list_live_runs()
    live_sessions_result = library_client.list_live_sessions()
    live_sessions_by_repo = _sessions_by_repo(
        live_sessions_result.sessions if live_sessions_result.available else [])
    work = _work_by_crew(items)
    lease_counts = _leases_by_crew(lease_result.leases, items, policy=lease_result.policy)
    refusal_counts = _refusals_by_crew(refusals)
    cost = ch._cost_rollup()
    black_box = ch._black_box_cost(cost) if whole_fleet else None
    cost = ch._without_black_box(cost)
    black_box_keys = ch._black_box_cost_keys()

    now = orient_time.now()
    runs_since, runs_until, _ = resolve_window(None)
    since_dt, until_dt = _window_to_datetimes(runs_since, runs_until)
    # The finished-run read is the one Library call this function catches:
    # a Library outage here degrades the run history to "unavailable",
    # never to a silent empty panel and never to a local-file fallback. No
    # other read above or below is wrapped — a failure in any of them
    # raises past this function, same as before, for server.py's own
    # try/except and static fallback to handle.
    try:
        finished_runs = library_client.list_finished_runs(since_dt, until_dt)
        history_unavailable = False
    except library_client.LIBRARY_READ_ERRORS as exc:
        _logger.warning("crews_build: finished-run read failed (%s) — "
                        "run history is unavailable this render", exc)
        finished_runs = []
        history_unavailable = True

    all_live_runs = live_runs_result.runs if live_runs_result.available else []
    finished_ids = frozenset(fr.run for fr in finished_runs if fr.run)
    siblings = _sibling_repo_rows(roster)
    live_runs_by_crew = _live_runs_by_crew(all_live_runs, finished_ids, siblings=siblings)
    runs_by_crew = _runs_by_crew(finished_runs, all_live_runs, finished_ids, now,
                                 siblings=siblings)

    last_activity = _last_activity_by_crew(
        roster, live_runs_by_crew=live_runs_by_crew, runs_by_crew=runs_by_crew, now=now,
        live_sessions_by_crew=live_sessions_by_repo)

    # Default order is most-recent-activity-first, not alphabetical (the operator,
    # reading /crews, 2026-09-02) — a crew this page has no activity signal
    # for at all sorts last, never first, matching the click-to-sort JS'
    # own rule for an unknown `data-sort` value on any column.
    def _default_sort_key(slug: str):
        la = last_activity.get(slug)
        return (0, -la.timestamp()) if la is not None else (1, 0)

    rows = "".join(
        '<div class="cr-group">'
        + _row(slug, info["label"], info["agents"], work.get(slug),
              lease_counts.get(slug), ch._cost_for(slug, cost),
              refusal_counts.get(slug, 0),
              black_box=slug in black_box_keys,
              in_flight=len(live_runs_by_crew.get(slug, [])),
              last_activity=last_activity.get(slug), now=now,
              sessions_working=sum(1 for x in live_sessions_by_repo.get(slug, [])
                                   if _is_working(x)))
        + (_runs_panel_html(slug, runs_by_crew.get(slug, []), runs_since, runs_until, roster,
                            whole_fleet=whole_fleet, black_box=slug in black_box_keys)
           if not history_unavailable else "")
        + '</div>'
        for slug, info in sorted(roster.items(), key=lambda kv: _default_sort_key(kv[0])))
    history_banner = (
        ds.empty_state("Run history is unavailable: the Library could not be reached.")
        if history_unavailable else "")

    # Newest first, and every one of them: a refusal exists only when two crews
    # reached for one fenced subtree, so the whole history is short enough to
    # read and a truncated list would hide exactly the repeat collision this is
    # for.
    collisions = "".join(_collision(r) for r in refusals)

    black_box_html = ""
    if black_box:
        n = black_box["runs"]
        black_box_html = (
            f'<p class="cr-sub"><strong>Black-box crews</strong> &mdash; '
            f'${black_box["cost_usd"]:,.2f} &middot; {n} run{"s" if n != 1 else ""} '
            f'in the last {ch.WINDOW_DAYS} days, tracked as one group rather than a row '
            f'of their own.</p>')

    body = f'''<div class="cr">
  <header class="cr-head">
    <div class="eyebrow-line"><span class="dot"></span>{escape(site_config.address_or_name())} / crews</div>
    <h1>Crews</h1>
    <p class="lede">Every crew at once: roster size, active work, held leases —
    alive, near expiry (with time left) or dead, a dead lease being a different
    answer from no lease — and a {ch.WINDOW_DAYS}-day
    cost rollup, and the collisions the lease fence refused. A crew with a
    finished or in-flight run in the last {RUNS_DEFAULT_WINDOW_DAYS} days carries
    a "runs" expander underneath — what ran, for what, how long, on which model,
    at what cost, and what it did. Sorted by last activity by default; click a
    column heading to sort by it, click again to reverse.</p>
  </header>
  <div class="wrap">
    <div class="cr-table" id="cr-table">
      {_crew_table_head_html()}
      {rows or ds.empty_state("No crews discovered.")}
    </div>
    {black_box_html}
    {history_banner}
    <h2 class="cr-h2">Collisions <span class="cr-h2-note">all time</span></h2>
    <p class="cr-sub">Every time the lease fence refused one crew because
    another held the subtree. The same two crews meeting repeatedly on one root
    is the thing worth looking at — whether they wanted the same item or one
    epic kept fencing the other's siblings, the row cannot say, and the answer
    changes what to do about it. A count alone names nobody. Unwindowed, unlike
    the cost column above: a repeat collision across a long stretch is the
    finding, and a rolling window would hide it.</p>
    <div class="cr-cols">
      {collisions or ds.empty_state("No crew has been refused a lease.")}
    </div>
    <h2 class="cr-h2">Crew sessions</h2>
    <p class="cr-sub">Each crew's live sessions as the Bosun's run register reports
    them, forwarded by the Library's <code>GET /sessions</code> and read fresh on
    every load: whether a session is working, when it last did something, how full
    its context is, how many runs it has out, and the line it wrote about what it
    is doing. A private or walled-off crew's session is never served. The written
    line shows only to the whole-fleet view, at most {WORKING_ON_LIMIT} characters,
    because this page cannot tell where its text came from.</p>
    {_sessions_section_html(live_sessions_result, live_sessions_by_repo, visible, whole_fleet)}
    <h2 class="cr-h2">Live Bosun state</h2>
    <p class="cr-sub">Runs the Bosun reports as on foot right now, across every
    crew, read live from <code>GET /runs</code>. Orient reads the Bosun's run
    register through the Library, never its control channel (ADR-0050).</p>
    {_live_runs_section_html(live_runs_result, visible, finished_ids)}
    <div class="footnote">Roster from /engineering/roster's own data, crew names
    per ADR-0042 where they differ from a repo's own label. Work and leases read
    live from the Library, joined by issue id; refusals carry their own product
    and need no join. A crew's cost and its run history both come from the
    Library's finished-run records (<code>GET /signals?kind=model_resolution</code>);
    Orient reads no run directory on disk. A finished run's own "repo" field is
    what attributes it to a crew. Live runs and live sessions come from the
    Library's <code>GET /runs</code> and <code>GET /sessions</code>; a live
    session is attributed to the crew whose home directory it runs in, as the
    run register resolves it, and a run present in both the live register and
    the finished records counts once, as finished. A crew name links to its
    project page when one exists.</div>
  </div>
</div>
<script>
{_CREW_SORT_JS}
</script>'''
    return ds.page_shell(title="Crews",
                         nav_html=ds.nav_component("/crews", "full"),
                         body=body, extra_css=_CSS)


def _crew_controls_html(roster: dict, selected: str, since: dt.date, until: dt.date) -> str:
    options = "".join(
        f'<option value="{escape(slug, quote=True)}"'
        f'{" selected" if slug == selected else ""}>{escape(info["label"])}</option>'
        for slug, info in sorted(roster.items(), key=lambda kv: kv[1]["label"]))
    return (f'<form method="get" action="/crews/runs" class="cr-form">'
            f'<label>Crew<br><select name="product">'
            f'<option value="">Choose a crew…</option>{options}</select></label>'
            f'<label>From<br><input type="date" name="from" '
            f'value="{escape(since.isoformat(), quote=True)}"></label>'
            f'<label>To<br><input type="date" name="to" '
            f'value="{escape(until.isoformat(), quote=True)}"></label>'
            f'<button type="submit">View</button></form>')


def runs_html(query: dict | None, scope: frozenset[str], whole_fleet: bool) -> str:
    """The click-through the epic asks for: the same per-crew run list /crews
    shows a recent slice of, over a time window the reader picks — one crew
    at a time, so the read stays bounded (RUNS_PAGE_LIMIT) instead of an
    unbounded fleet-wide scan.

    `scope`/`whole_fleet` (E19·4, issue_01M35K5JQ7Z7MHYZGWRSB5F85M): `roster`
    is already filtered to the viewer's visible repos, so a `?product=`
    naming one outside it simply isn't `in roster` and falls to the same
    "pick a crew" empty state an unknown product name already got — no
    separate scope check needed here."""
    query = query or {}
    since, until, _ = resolve_window(query)
    roster = _roster_counts(scope, whole_fleet)
    product = (query.get("product") or "").strip()

    if product and product in roster:
        since_dt, until_dt = _window_to_datetimes(since, until)
        row_repos = [product] + sorted(
            repo for repo, row in _sibling_repo_rows(roster).items() if row == product)
        try:
            finished_runs = library_client.list_finished_runs(since_dt, until_dt, repo=row_repos)
            history_unavailable = False
        except library_client.LIBRARY_READ_ERRORS as exc:
            _logger.warning("crews_build: finished-run read failed for %r (%s) — "
                            "run history is unavailable this render", product, exc)
            finished_runs = []
            history_unavailable = True
        if history_unavailable:
            rows_html = ds.empty_state(
                "Run history is unavailable: the Library could not be reached.")
            count_line = ""
        else:
            now = orient_time.now()
            live_runs_result = library_client.list_live_runs()
            all_live_runs = [r for r in
                            (live_runs_result.runs if live_runs_result.available else [])
                            if r.repo in row_repos
                            # A run started after the window was not running
                            # in it; one started earlier and still going was.
                            and (r.started_at is None or r.started_at <= until_dt)]
            finished_ids = frozenset(fr.run for fr in finished_runs if fr.run)
            runs = sorted(
                [_finished_run_view(fr) for fr in finished_runs if fr.repo in row_repos]
                + [_live_run_view(r, now) for r in all_live_runs
                   if not (r.run_id and r.run_id in finished_ids)],
                key=lambda v: v["started_at"] or dt.datetime.min, reverse=True)
            shown = runs[:RUNS_PAGE_LIMIT]
            black_box = product in ch._black_box_cost_keys()
            rows_html = "".join(_run_row_html(rv, black_box=black_box)
                                for rv in shown) or ds.empty_state(
                f"No runs for {escape(roster[product]['label'])} in this window.")
            more = len(runs) - len(shown)
            more_note = f" (showing the most recent {RUNS_PAGE_LIMIT})" if more > 0 else ""
            count_line = (f'{len(runs)} run{"s" if len(runs) != 1 else ""} for '
                          f'{escape(roster[product]["label"])}, {since.isoformat()} '
                          f'to {until.isoformat()}{more_note}')
    else:
        rows_html = ds.empty_state("Pick a crew above to see its runs.")
        count_line = ""

    body = f'''<div class="cr">
  <header class="cr-head">
    <div class="eyebrow-line"><span class="dot"></span>{escape(site_config.address_or_name())} / crews / runs</div>
    <h1>Crew runs</h1>
    <p class="lede">One crew's dispatched runs over a time window you choose — the
    same list each crew's panel on <a href="/crews">Crews</a> shows a recent slice
    of. Bounded to the crew and range picked below; nothing here scans the whole
    fleet at once.</p>
  </header>
  <div class="wrap">
    {_crew_controls_html(roster, product, since, until)}
    <p class="cr-sub">{count_line}</p>
    <div class="cr-runs-page">
      {_run_columns_head_html()}
      {rows_html}
    </div>
  </div>
</div>'''
    return ds.page_shell(title="Crew runs",
                         nav_html=ds.nav_component("/crews", "full"),
                         body=body, extra_css=_CSS)


# The click-to-sort table's client-side reordering. `.cr-group` (name +
# runs panel, kept together by `display:contents` in `_CSS` — see there for
# why) is the unit this moves; the header row itself is never one, so it can
# never end up sorted into the body.
_CREW_SORT_JS = r"""
(function () {
  var table = document.getElementById('cr-table');
  if (!table) return;
  var groups = Array.prototype.slice.call(table.querySelectorAll('.cr-group'));
  var buttons = Array.prototype.slice.call(table.querySelectorAll('.cr-row-head .cr-sort-btn'));
  var state = null;
  buttons.forEach(function (btn) {
    if (btn.hasAttribute('data-default-dir')) {
      state = {col: Number(btn.dataset.col), dir: btn.dataset.defaultDir === 'asc' ? 1 : -1};
    }
  });

  function cellAt(group, col) {
    var row = group.querySelector('.cr-row');
    return row ? row.children[col] : null;
  }

  // An empty `data-sort` (no value known) always sorts last, in EITHER
  // direction — "a crew with no activity sorts last, never first" (the operator,
  // reading /crews, 2026-09-02), generalized to every column rather than
  // special-cased to just "last activity".
  function sortValue(cell) {
    if (!cell) return null;
    var raw = cell.getAttribute('data-sort');
    return raw === null || raw === '' ? null : raw;
  }

  function sortGroups(col, dir) {
    groups.sort(function (a, b) {
      var av = sortValue(cellAt(a, col));
      var bv = sortValue(cellAt(b, col));
      if (av === null && bv === null) return 0;
      if (av === null) return 1;
      if (bv === null) return -1;
      var an = parseFloat(av), bn = parseFloat(bv);
      var cmp = (!isNaN(an) && !isNaN(bn)) ? an - bn : String(av).localeCompare(String(bv));
      return cmp * dir;
    });
    groups.forEach(function (g) { table.appendChild(g); });
  }

  function paint() {
    buttons.forEach(function (btn) {
      var arrow = btn.querySelector('.cr-sort-arrow');
      var active = !!state && Number(btn.dataset.col) === state.col;
      btn.classList.toggle('cr-sort-active', active);
      if (arrow) arrow.textContent = active ? (state.dir === 1 ? '▴' : '▾') : '';
    });
  }

  buttons.forEach(function (btn) {
    btn.addEventListener('click', function () {
      var col = Number(btn.dataset.col);
      var dir = (state && state.col === col && state.dir === -1) ? 1 : -1;
      state = {col: col, dir: dir};
      sortGroups(col, dir);
      paint();
    });
  });

  // The server already rendered rows in the default order (most-recent-
  // activity-first) — this only paints the arrow to match, it does not
  // re-sort, so it can't disagree with the SSR order over a float rounding
  // difference.
  paint();
})();
"""

_CSS = r"""
.cr .cr-head{margin-bottom:24px;}
.cr .lede{color:var(--ink-2);}
.cr .cr-table{display:flex;flex-direction:column;gap:6px;}
.cr .cr-group{display:contents;}
.cr .cr-row{display:grid;
grid-template-columns:1.1fr 115px 90px 70px 160px 130px 90px 150px;
align-items:center;gap:9px;background:var(--surface);border:1px solid var(--line);
border-radius:10px;padding:9px 13px;font-size:.86rem;}
.cr .cr-row-head{background:transparent;border-color:transparent;font-weight:640;
font-size:.78rem;color:var(--ink-3);padding:0 13px;}
.cr .cr-row-name{font-weight:560;}
.cr .cr-row-name a{color:inherit;text-decoration:none;}
.cr .cr-row-name a:hover{text-decoration:underline;}
.cr .cr-row-cell{font-family:var(--mono);font-size:.8rem;color:var(--ink-2);white-space:nowrap;}
.cr .cr-sort-btn{all:unset;box-sizing:border-box;display:flex;align-items:center;
gap:4px;cursor:pointer;font:inherit;font-weight:640;font-size:.78rem;color:var(--ink-3);
white-space:nowrap;}
.cr .cr-sort-btn:hover,.cr .cr-sort-btn.cr-sort-active{color:var(--ink);}
.cr .cr-sort-btn:focus-visible{outline:2px solid var(--brand);outline-offset:2px;
border-radius:3px;}
.cr .cr-sort-arrow{font-size:.7em;}
.cr .cr-lease-near{color:var(--warn);font-weight:610;}
.cr .cr-lease-alive{color:var(--ok);}
.cr .cr-lease-dead{color:var(--err);}
.cr .cr-h2{margin:30px 0 4px;font-size:1rem;}
.cr .cr-h2-note{font-weight:400;font-size:.76rem;color:var(--ink-3);
text-transform:uppercase;letter-spacing:.03em;margin-left:.4rem;}
.cr .cr-sub{color:var(--ink-3);font-size:.84rem;margin:0 0 12px;max-width:62ch;}
.cr .cr-cols{display:flex;flex-direction:column;gap:6px;}
.cr .cr-col{display:flex;flex-wrap:wrap;align-items:baseline;gap:7px;
background:var(--surface);border:1px solid var(--line);border-radius:10px;
padding:9px 13px;font-size:.84rem;}
.cr .cr-col-who{font-family:var(--mono);font-size:.8rem;font-weight:560;}
.cr .cr-col-arrow{color:var(--ink-3);font-size:.78rem;}
.cr .cr-col-on{color:var(--ink-2);}
.cr .cr-col-on code{font-family:var(--mono);font-size:.76rem;}
.cr .cr-col-when{margin-left:auto;color:var(--ink-3);font-size:.78rem;white-space:nowrap;}
.cr .cr-runs{margin:-2px 0 2px;background:var(--surface);border:1px solid var(--line);
border-top:none;border-radius:0 0 10px 10px;font-size:.82rem;}
.cr .cr-runs summary{cursor:pointer;padding:6px 13px;color:var(--ink-3);
font-size:.78rem;list-style:none;}
.cr .cr-runs summary::-webkit-details-marker{display:none;}
.cr .cr-runs summary::before{content:"▸ ";}
.cr .cr-runs[open] summary::before{content:"▾ ";}
.cr .cr-runs-body{padding:0 13px 10px;}
.cr .cr-run-session{margin-top:8px;}
.cr .cr-run-session-line{color:var(--ink-3);font-size:.74rem;text-transform:uppercase;
letter-spacing:.03em;margin:0 0 4px;}
/* Every fixed track sized to its widest real content plus headroom, measured
   against the live corpus 2026-08-31..2026-09-02 (417 records): agent max 22
   chars/169px, "started" max 20/154px, an in-flight duration max 23/177px,
   model max 15/115px, cost-cell max 17/131px — four of five were previously
   undersized, which is how the "MST" timezone label overtyped the duration
   column (the operator, reading /crews, 2026-09-02). Header and body rows are two
   separate grid containers sharing this one literal template — the only
   thing holding their columns in line — so re-measure and update both call
   sites (`_run_columns_head_html`, `_run_row_html`) if this ever changes. */
.cr .cr-run{display:grid;
grid-template-columns:190px 1.6fr 178px 200px 130px 148px 1fr;
gap:9px;align-items:start;padding:4px 0;font-size:.8rem;border-top:1px solid var(--line);}
.cr .cr-run:first-child{border-top:none;}
.cr .cr-run-agent{font-family:var(--mono);font-weight:560;}
.cr .cr-run-label{color:var(--ink-2);}
.cr .cr-run-primary{display:block;}
.cr .cr-run-secondary{display:block;color:var(--ink-3);font-size:.74rem;
font-family:var(--mono);margin-top:2px;}
.cr .cr-run-when,.cr .cr-run-dur,.cr .cr-run-cost{font-family:var(--mono);
color:var(--ink-2);white-space:nowrap;}
.cr .cr-run-model{font-family:var(--mono);color:var(--ink-3);white-space:nowrap;}
.cr .cr-run-outcome{color:var(--ink-3);}
.cr .cr-run-more,.cr .cr-run-custom{margin-top:8px;font-size:.78rem;}
.cr .cr-run-custom a,.cr .cr-run-more a{color:var(--brand);}
.cr .cr-runs-page .cr-run{border-top:1px solid var(--line);}
.cr .cr-run-head{font-weight:640;font-size:.76rem;color:var(--ink-3);border-top:none;}
/* A <details> opening inside a fixed-track grid cell only grows that row's
   height — track WIDTHS are independent of a cell's content, so this cannot
   misalign a neighboring column the way an unbounded nowrap cell can (that
   was item 3's bug, above). `align-items:start` (rather than the previous
   `baseline`) keeps the other cells pinned to the top of the row once one
   cell's content goes multi-line, instead of baseline-aligning to a moving
   target. */
.cr .cr-clip summary{cursor:pointer;list-style:none;display:inline;}
.cr .cr-clip summary::-webkit-details-marker{display:none;}
.cr .cr-clip[open] summary{color:var(--ink-3);}
.cr .cr-clip-full{margin-top:4px;white-space:normal;word-break:break-word;}
.cr .cr-live-runs{display:flex;flex-direction:column;gap:6px;}
.cr .cr-live-run{display:grid;grid-template-columns:150px 170px 1fr 175px;
gap:9px;align-items:start;background:var(--surface);border:1px solid var(--line);
border-radius:10px;padding:9px 13px;font-size:.84rem;}
.cr .cr-live-run-repo{font-weight:560;}
.cr .cr-live-run-agent{font-family:var(--mono);color:var(--ink-2);white-space:nowrap;}
.cr .cr-live-run-task{color:var(--ink-2);}
.cr .cr-live-run-when{font-family:var(--mono);color:var(--ink-3);white-space:nowrap;}
.cr .cr-sessions{display:flex;flex-direction:column;gap:6px;}
.cr .cr-sess{display:grid;grid-template-columns:150px 150px 190px 260px 1fr;gap:10px;
align-items:start;border:1px solid var(--line);border-radius:10px;padding:9px 13px;
font-size:.84rem;}
.cr .cr-sess-crew{font-weight:560;}
.cr .cr-sess-name{font-family:var(--mono);color:var(--ink-2);white-space:nowrap;}
.cr .cr-sess-meta{color:var(--ink-3);}
.cr .cr-sess-doing{color:var(--ink-2);overflow-wrap:anywhere;}
.cr .cr-sess-quiet{color:var(--ink-3);font-style:italic;}
.cr .cr-form{display:flex;flex-wrap:wrap;gap:14px;align-items:flex-end;
margin:0 0 16px;font-size:.84rem;}
.cr .cr-form label{color:var(--ink-2);}
.cr .cr-form select,.cr .cr-form input{margin-top:3px;padding:5px 8px;
border:1px solid var(--line);border-radius:6px;background:var(--surface);
color:inherit;font-size:.84rem;}
.cr .cr-form button{padding:6px 14px;border-radius:6px;border:1px solid var(--line);
background:var(--brand-wash);cursor:pointer;font-size:.84rem;}
"""


def build_static() -> None:
    """Seed the static fallback (issue_01M2KVHTVFF4MAQF94M2SP6TZ0): /crews had
    no builder at all, so a live-render throw during a Library stall had
    nothing to fall back to and server.py returned 500 naming this file
    rather than a stale page.

    **Deliberately empty, not `live_html()` of some scope** (E19·4,
    issue_01M35K5JQ7Z7MHYZGWRSB5F85M): this file is served to whichever
    viewer's live render failed, scoped or not, so a snapshot naming every
    crew's roster, work and cost would leak to a scoped viewer — the same
    reasoning `chart_house_build.build_static` and `issue_build.main` already
    apply to their own fallbacks."""
    OUT.mkdir(parents=True, exist_ok=True)
    fallback = ds.page_shell(
        title="Crews",
        nav_html=ds.nav_component("/crews", "full"),
        body=ds.empty_state("Live view unavailable — reload in a moment."),
        extra_css=_CSS)
    (OUT / "crews.html").write_text(fallback, encoding="utf-8")
    print("Wrote site/crews.html")


if __name__ == "__main__":
    build_static()
