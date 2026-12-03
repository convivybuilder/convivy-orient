"""Tests for the Crews page (/crews, issue_01M08YM8MTNSTAEG1NV7E2GYRV).

All data sources are monkeypatched: this page never talks to GitHub itself
(unlike project_build/merge_queue_build), it reads the Library live (issue
items, leases, finished-run records — all via library_client) and
roster_build's own in-repo data. Same seam-testing shape as
test_chart_house_build.py.

The run-history section (issue_01M15C5W1GFGC81CW7YNCB0CP9, widened to the
Library by CQ·153) reads finished-run records through
`library_client.list_finished_runs`, stubbed per-test via `_patch_sources`'s
`finished_runs`/`finished_runs_raises` — nothing here reads or writes
`~/Convivy/agent-runs`."""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
import urllib.error

import pytest

import crews_build as cr
import library_client as lc


def _finished_run(run_id, *, product="convivy-orient", repo="convivy-orient",
                  agent="orient-coder", purpose="build", work_item=None, crew=None,
                  started_at=dt.datetime(2026, 8, 29, 12, 0, 0),
                  ended_at=dt.datetime(2026, 8, 29, 12, 30, 0),
                  duration_s=None, model="claude-sonnet-5",
                  model_resolved="claude-sonnet-5", cost_usd=1.0,
                  exit_status="completed", produced_at=None, trial=None):
    """A `FinishedRun` fixture — every field `_finished_run_view` reads.
    `started_at`/`ended_at`/`duration_s`/`crew`/`purpose`/`trial` default to
    the post-#1107 shape; pass them `None` for a pre-#1107 record."""
    cost = None if cost_usd is None else lc.FinishedRunCost(
        usd=cost_usd, tokens=None, by_model=None)
    outcome = None if exit_status is None else {
        "exit_status": exit_status, "terminal_reason": None}
    at = produced_at or started_at or dt.datetime(2026, 8, 29, 12, 0, 0)
    return lc.FinishedRun(
        signal_id=f"res_{run_id}", product=product, run=run_id, persona=agent, repo=repo,
        work_item=work_item, model=model, cost=cost, outcome=outcome,
        produced_at=produced_at or started_at, ingested_at=at,
        model_resolved=model_resolved, exit_status=exit_status,
        crew=crew, purpose=purpose, started_at=started_at, ended_at=ended_at,
        duration_s=duration_s, trial=trial)


def _item(id_, product, state, pr_url=None, prerequisites=None):
    prereqs = prerequisites or []
    return lc.IssueRecord(
        id=id_, url=f"/engineering/issues/{id_}", product=product, title="t",
        body="", type="bug", state=state, severity="medium", needs="agent",
        maturity=None, parent_id=None, topics=[], refs={"pr_url": pr_url} if pr_url else {},
        specification=None, definition_of_done=None, resolution=None, resolved_by=None,
        outcome_note=None, claimed_by=None, claimed_at=None, claim_expires_at=None,
        claim_expired=False, resolved_at=None, created_by="agent", created_by_kind="agent",
        created_at=None, run_id=None, park_reason=None, unpark_condition=None, parked_at=None,
        blocked=bool(prereqs), prerequisites=prereqs)


def _lease(id_, root_id, *, dead=False, expires_at=None, heartbeat_at=None, taken_at=None):
    return lc.LeaseRecord(
        id=id_, root_id=root_id, root_url=f"/engineering/issues/{root_id}",
        taken_for="build it", holder="coder", run_id="run-1", taken_at=taken_at,
        heartbeat_at=heartbeat_at, expires_at=expires_at, dead=dead, released_at=None,
        release_reason=None, released_by=None, note=None)


def _refusal(id_, product, *, requester="session-B", holder="session-A",
             root="issue_root", blocks_by="ancestor", at=None, blocked=False,
             wanted="issue_wanted"):
    return lc.LeaseRefusalRecord(
        id=id_, at=at, requested_item_id=wanted, product=product,
        requester=requester, actor="ops-mcp", blocks_by=blocks_by,
        blocking_lease_id=None if blocked else "lease_1",
        blocking_root_id=None if blocked else root,
        blocking_holder=None if blocked else holder, blocked=blocked)


# --- _work_by_crew ---------------------------------------------------------


def test_work_by_crew_counts_only_open_and_claimed():
    items = [_item("i1", "alpha", "open"), _item("i2", "alpha", "claimed"),
             _item("i3", "alpha", "fixed"), _item("i4", "alpha", "wontfix")]
    work = cr._work_by_crew(items)
    assert work["alpha"]["active"] == 2


def test_work_by_crew_counts_in_review_as_active_with_a_linked_pr():
    items = [_item("i1", "alpha", "open", pr_url="https://github.com/convivy/alpha/pull/1"),
             _item("i2", "alpha", "open")]
    work = cr._work_by_crew(items)
    assert work["alpha"] == {"active": 2, "in_review": 1}


def test_work_by_crew_groups_by_product():
    items = [_item("i1", "alpha", "open"), _item("i2", "beta", "claimed")]
    work = cr._work_by_crew(items)
    assert work["alpha"]["active"] == 1
    assert work["beta"]["active"] == 1


# --- _leases_by_crew (joined via root_id, since a lease carries no product) --


def test_leases_by_crew_joins_through_the_root_item():
    # No expires_at on this fixture lease -> the None guard in _lease_state,
    # which reads as ordinary "alive" rather than crashing or reading urgent.
    items = [_item("i1", "alpha", "claimed")]
    leases = [_lease("l1", "i1")]
    out = cr._leases_by_crew(leases, items)
    assert out["alpha"] == {"alive": 1, "near_expiry": [], "dead": 0}


def test_leases_by_crew_splits_alive_near_expiry_and_dead():
    now = dt.datetime(2026, 9, 1, 12, 0, 0)
    items = [_item("i1", "alpha", "claimed"), _item("i2", "alpha", "claimed"),
             _item("i3", "alpha", "claimed")]
    leases = [
        _lease("l1", "i1", dead=False, expires_at=now + dt.timedelta(hours=4),
              heartbeat_at=now),
        _lease("l2", "i2", dead=False, expires_at=now + dt.timedelta(minutes=4),
              heartbeat_at=now - dt.timedelta(minutes=30)),
        _lease("l3", "i3", dead=True),
    ]
    out = cr._leases_by_crew(leases, items, now=now)
    assert out["alpha"]["alive"] == 1
    assert out["alpha"]["dead"] == 1
    assert out["alpha"]["near_expiry"] == [pytest.approx(240.0)]


def test_leases_by_crew_drops_a_lease_whose_root_item_is_unknown():
    # An issue outside this credential's scope, or one from a store this
    # page didn't fetch — must not crash or misattribute to a bogus key.
    leases = [_lease("l1", "issue-not-in-items")]
    out = cr._leases_by_crew(leases, [])
    assert out == {}


def test_leases_by_crew_warns_once_per_render_when_policy_is_missing(monkeypatch):
    # A missing policy makes every short-runway lease read as near_expiry
    # (issue_01M1F1F8M4TZ0FN917DGB1Q62Q's fail-toward-warning tradeoff) —
    # that must not happen silently, and must not flood one warning per
    # lease when a render holds several. Every lease carries an expires_at
    # so `_lease_state`'s own (unrelated) "no expires_at" warning can't
    # inflate the count this test is checking.
    warnings = []
    monkeypatch.setattr(cr._logger, "warning", lambda *a, **k: warnings.append(a))
    now = dt.datetime(2026, 9, 1, 12, 0, 0)
    items = [_item("i1", "alpha", "claimed"), _item("i2", "alpha", "claimed"),
             _item("i3", "alpha", "claimed")]
    leases = [_lease("l1", "i1", expires_at=now + dt.timedelta(hours=4)),
              _lease("l2", "i2", expires_at=now + dt.timedelta(hours=4)),
              _lease("l3", "i3", expires_at=now + dt.timedelta(hours=4))]
    cr._leases_by_crew(leases, items, policy=None, now=now)
    assert len(warnings) == 1


def test_leases_by_crew_does_not_warn_when_policy_is_served(monkeypatch):
    warnings = []
    monkeypatch.setattr(cr._logger, "warning", lambda *a, **k: warnings.append(a))
    now = dt.datetime(2026, 9, 1, 12, 0, 0)
    items = [_item("i1", "alpha", "claimed")]
    leases = [_lease("l1", "i1", expires_at=now + dt.timedelta(hours=4))]
    policy = lc.LeasePolicy(grace_seconds=14400, max_lease_seconds=86400)
    cr._leases_by_crew(leases, items, policy=policy, now=now)
    assert warnings == []


# --- _lease_state (issue_01M1F1F8M4TZ0FN917DGB1Q62Q: near-expiry, before it --
# --- expires, with time remaining) ------------------------------------------


def test_lease_state_dead_lease_is_dead_regardless_of_clock():
    # A dead lease is dead even if its expires_at reads as comfortably future
    # — the Library's own dead flag always wins.
    now = dt.datetime(2026, 9, 1, 12, 0, 0)
    lease = _lease("l1", "i1", dead=True, expires_at=now + dt.timedelta(hours=4))
    assert cr._lease_state(lease, now) == ("dead", None)


def test_lease_state_alive_when_comfortably_before_expiry():
    now = dt.datetime(2026, 9, 1, 12, 0, 0)
    lease = _lease("l1", "i1", dead=False, expires_at=now + dt.timedelta(hours=4),
                   heartbeat_at=now)
    assert cr._lease_state(lease, now) == ("alive", None)


def test_lease_state_near_expiry_when_close_and_heartbeat_is_also_stale():
    # The failure the epic was filed to catch: nobody has checked in and the
    # runway is short — surfaced BEFORE the lease actually dies.
    now = dt.datetime(2026, 9, 1, 12, 0, 0)
    lease = _lease("l1", "i1", dead=False, expires_at=now + dt.timedelta(minutes=4),
                   heartbeat_at=now - dt.timedelta(minutes=30))
    state, remaining = cr._lease_state(lease, now)
    assert state == "near_expiry"
    assert remaining == pytest.approx(240.0)


def test_lease_state_is_not_near_expiry_when_the_heartbeat_is_fresh():
    """The false alarm the issue calls out by name: a healthy, actively
    heartbeated crew riding a short GRACE window must not read as at risk
    just because its absolute expiry happens to be close.

    Reachable, not hypothetical: `MIN_GRACE` is one minute, so grace tuned to
    five minutes is a legal policy, and a lease taken well within the last
    24h max-lease window has its expiry set entirely by that short grace —
    the grace arm binds (`_grace_arm_binds`), and the fix's arm-detection
    must recognize that rather than warning on every short runway."""
    now = dt.datetime(2026, 9, 1, 12, 0, 0)
    policy = lc.LeasePolicy(grace_seconds=5 * 60, max_lease_seconds=24 * 3600)
    heartbeat_at = now - dt.timedelta(minutes=1)
    lease = _lease("l1", "i1", dead=False,
                   expires_at=heartbeat_at + dt.timedelta(seconds=policy.grace_seconds),
                   heartbeat_at=heartbeat_at, taken_at=now - dt.timedelta(hours=1))
    assert cr._lease_state(lease, now, policy) == ("alive", None)


def test_lease_state_near_expiry_on_the_max_lease_arm_despite_a_fresh_heartbeat():
    """The case the old guard had backwards. A lease riding its hard
    MAX_LEASE cap, not the grace window, with a heartbeat five seconds old:
    the cap does not move no matter how alive the holder is, so the short
    runway here is unambiguous and must not be suppressed.

    Against the pre-fix guard (heartbeat freshness alone) this lease reads
    "alive" — wrong, since the lease dies on schedule regardless."""
    now = dt.datetime(2026, 9, 1, 12, 0, 0)
    policy = lc.LeasePolicy(grace_seconds=4 * 3600, max_lease_seconds=24 * 3600)
    taken_at = now - dt.timedelta(hours=24) + dt.timedelta(minutes=4)
    heartbeat_at = now - dt.timedelta(seconds=5)
    lease = _lease("l1", "i1", dead=False,
                   expires_at=taken_at + dt.timedelta(seconds=policy.max_lease_seconds),
                   heartbeat_at=heartbeat_at, taken_at=taken_at)
    state, remaining = cr._lease_state(lease, now, policy)
    assert state == "near_expiry"
    assert remaining == pytest.approx(240.0, abs=1)


def test_lease_state_warns_rather_than_suppresses_when_policy_is_unavailable():
    """Degrading honestly (per the fix's own requirement): if the Library's
    response ever omits `policy`, `_lease_state` must not fall back to the
    pre-fix, backwards heartbeat-only suppression. A short runway with no
    policy to judge the arm against reads as near_expiry, not alive."""
    now = dt.datetime(2026, 9, 1, 12, 0, 0)
    lease = _lease("l1", "i1", dead=False, expires_at=now + dt.timedelta(minutes=4),
                   heartbeat_at=now - dt.timedelta(seconds=5),
                   taken_at=now - dt.timedelta(hours=1))
    state, remaining = cr._lease_state(lease, now, None)
    assert state == "near_expiry"
    assert remaining == pytest.approx(240.0, abs=1)


def test_lease_state_guards_a_live_lease_with_no_expires_at():
    """`expires_at` is `| None` on LeaseRecord. A live lease reaching this
    with no expiry must not crash and must not read as urgent for a TTL this
    page cannot see."""
    now = dt.datetime(2026, 9, 1, 12, 0, 0)
    lease = _lease("l1", "i1", dead=False, expires_at=None, heartbeat_at=now)
    assert cr._lease_state(lease, now) == ("alive", None)


# --- _roster_counts (reuses roster_build.load_roster(), never reimplements) -


def test_roster_counts_sums_agents_across_lanes(monkeypatch):
    fake_roster = {"projects": [
        {"slug": "alpha", "label": "Alpha", "repo": "/x",
         "lanes": [{"name": "daytime", "label": "Daytime", "agents": [{}, {}]},
                   {"name": "overnight", "label": "Overnight", "agents": [{}]}]},
    ], "autonomous": []}
    monkeypatch.setattr(cr.roster_build, "load_roster", lambda: fake_roster)
    counts = cr._roster_counts(frozenset(), True)
    assert counts == {"alpha": {"label": "Alpha", "agents": 3}}


# --- crew-name override (ADR-0042): this page is about crews, not repos ----
#
# Captured on main against the live registry (2026-10-22), before the
# function read the registry at all:
#   _CREW_NAME_OVERRIDES = {"agent-platform": "Bosun", "library": "Library",
#                            "convivy-orient": "Orient", "substrate": "Steward"}
# The first test below pins the registry-derived function to those exact
# values, so a behaviour change here is a regression, not a readjustment.


def test_crew_name_overrides_matches_the_values_captured_on_main():
    assert cr._crew_name_overrides() == {
        "agent-platform": "Bosun",
        "library": "Library",
        "convivy-orient": "Orient",
        "substrate": "Steward",
    }


def test_crew_name_overrides_comes_from_a_made_up_registry(tmp_path, monkeypatch):
    """No Convivy name: a made-up crew ('alpha') whose repo name diverges
    from its own project key, read entirely from the fixture registry."""
    path = tmp_path / "projects.json"
    path.write_text(json.dumps({
        "alpha": {"display": "Alpha", "repos": ["alpha-infra"]},
    }))
    monkeypatch.setenv("PROJECTS_JSON", str(path))
    monkeypatch.setattr(cr, "_CREW_NAME_OVERRIDE_KEYS", ("alpha-infra",))
    assert cr._crew_name_overrides() == {"alpha-infra": "Alpha"}


def test_crew_name_overrides_is_empty_on_an_unreadable_registry(tmp_path, monkeypatch):
    """Never falls back to a literal list — an unreadable registry answers
    the empty dict, so the caller falls back to the roster's own label."""
    monkeypatch.setenv("PROJECTS_JSON", str(tmp_path / "absent.json"))
    assert cr._crew_name_overrides() == {}


def test_roster_counts_renders_agent_platform_as_bosun(monkeypatch):
    """The operator, reading /crews, 2026-09-02: "the 'agent-platform' ... line" needs
    to say Bosun — ADR-0042's own crew table names this mapping."""
    fake_roster = {"projects": [
        {"slug": "agent-platform", "label": "Agent Platform", "repo": "/x", "lanes": []},
    ], "autonomous": []}
    monkeypatch.setattr(cr.roster_build, "load_roster", lambda: fake_roster)
    counts = cr._roster_counts(frozenset(), True)
    assert counts["agent-platform"]["label"] == "Bosun"


def test_roster_counts_leaves_an_unmapped_crews_label_alone(monkeypatch):
    fake_roster = {"projects": [
        {"slug": "zeta-crew", "label": "Zeta Crew", "repo": "/x", "lanes": []},
    ], "autonomous": []}
    monkeypatch.setattr(cr.roster_build, "load_roster", lambda: fake_roster)
    counts = cr._roster_counts(frozenset(), True)
    assert counts["zeta-crew"]["label"] == "Zeta Crew"


# --- scope (E19·4, issue_01M35K5JQ7Z7MHYZGWRSB5F85M): a crew whose repo is --
# --- not reachable from the viewer's project scope carries no row, no -------
# --- collision and no live-run line -----------------------------------------


def _registry(tmp_path, monkeypatch, units):
    """Point the registry at a scratch file via `$PROJECTS_JSON`, as
    tests/test_crew_registry.py does — never the real
    ~/Convivy/agent-platform/config/projects.json, which CI has no checkout
    of."""
    path = tmp_path / "projects.json"
    path.write_text(json.dumps(units))
    monkeypatch.setenv("PROJECTS_JSON", str(path))


def test_roster_counts_drops_a_crew_whose_repo_is_out_of_scope(tmp_path, monkeypatch):
    """`_visible_repos` resolves through the registry's project->repos
    mapping, the same gap `crew_registry.repos_in_scope`'s own docstring
    names: the roster row is keyed "agent-platform" (the repo), the scope is
    keyed "bosun" (the project)."""
    _registry(tmp_path, monkeypatch, {
        "bosun": {"crew": "bosun", "lifecycle": "active", "repos": ["agent-platform"]},
        "alpha": {"crew": "alpha", "lifecycle": "active", "repos": ["alpha"]},
    })
    fake_roster = {"projects": [
        {"slug": "agent-platform", "label": "Agent Platform", "repo": "/x", "lanes": []},
        {"slug": "alpha", "label": "Alpha", "repo": "/y", "lanes": []},
    ], "autonomous": []}
    monkeypatch.setattr(cr.roster_build, "load_roster", lambda: fake_roster)
    counts = cr._roster_counts(frozenset({"bosun"}), False)
    assert set(counts) == {"agent-platform"}


def test_live_html_hides_a_crews_row_entirely_when_out_of_scope(tmp_path, monkeypatch):
    _registry(tmp_path, monkeypatch, {
        "alpha": {"crew": "alpha", "lifecycle": "active", "repos": ["alpha"]},
        "delta": {"crew": "delta", "lifecycle": "active", "repos": ["delta"]},
    })
    roster = {"projects": [
        {"slug": "alpha", "label": "Alpha", "repo": "/x", "lanes": []},
        {"slug": "delta", "label": "Delta", "repo": "/y", "lanes": []},
    ], "autonomous": []}
    _patch_sources(monkeypatch, roster=roster)
    html = cr.live_html(frozenset({"alpha"}), False)
    assert ">Alpha<" in html
    assert ">Delta<" not in html


def test_live_html_hides_an_out_of_scope_collision(tmp_path, monkeypatch):
    """The "Collisions" list is not keyed by roster slug, so filtering the
    roster alone would not reach it — `_visible_refusals` filters it against
    the same visible-repo set."""
    _registry(tmp_path, monkeypatch, {
        "alpha": {"crew": "alpha", "lifecycle": "active", "repos": ["alpha"]},
    })
    _patch_sources(monkeypatch, refusals=[
        _refusal("ref1", "alpha", requester="in-scope-session", root="issue_in_scope"),
        _refusal("ref2", "keel", requester="out-of-scope-session", root="issue_out_of_scope")])
    html = cr.live_html(frozenset({"alpha"}), False)
    assert "in-scope-session" in html
    assert "out-of-scope-session" not in html
    assert "issue_out_of_scope" not in html


def test_live_html_shows_every_collision_to_a_whole_fleet_viewer(tmp_path, monkeypatch):
    """`product=None` (unattributed) collisions show only to a whole-fleet
    viewer (default-deny), same rule as `whole_fleet`'s other gated figures."""
    _registry(tmp_path, monkeypatch, {
        "alpha": {"crew": "alpha", "lifecycle": "active", "repos": ["alpha"]},
    })
    _patch_sources(monkeypatch, refusals=[_refusal("ref1", None, requester="orphan")])
    narrow = cr.live_html(frozenset({"alpha"}), False)
    assert "orphan" not in narrow
    whole = cr.live_html(frozenset({"alpha"}), True)
    assert "orphan" in whole


def test_live_html_hides_an_out_of_scope_live_run(tmp_path, monkeypatch):
    """The raw "Live Bosun state" list is not keyed by roster slug either —
    `_visible_live_runs` filters it against the same visible-repo set."""
    _registry(tmp_path, monkeypatch, {
        "alpha": {"crew": "alpha", "lifecycle": "active", "repos": ["alpha"]},
        "delta": {"crew": "delta", "lifecycle": "active", "repos": ["delta"]},
    })
    in_scope_run = lc.LiveRunRecord(run_id="r1", agent="a", task="in-scope task",
                                    started_at=dt.datetime(2026, 9, 2, 20, 0), repo="alpha",
                                    worktree="/x", pid=1, parent_run=None, holds=[])
    out_of_scope_run = lc.LiveRunRecord(run_id="r2", agent="a", task="out-of-scope task",
                                        started_at=dt.datetime(2026, 9, 2, 20, 0),
                                        repo="delta", worktree="/x", pid=2,
                                        parent_run=None, holds=[])
    _patch_sources(monkeypatch, live_runs=_live_runs_result([in_scope_run, out_of_scope_run]))
    html = cr.live_html(frozenset({"alpha"}), False)
    assert "in-scope task" in html
    assert "out-of-scope task" not in html


def test_runs_html_cannot_reach_an_out_of_scope_crews_runs(tmp_path, monkeypatch):
    """A `?product=` naming a repo outside the viewer's scope isn't `in
    roster` (already filtered), so it falls to the same "pick a crew" empty
    state an unknown product name gets — no separate scope check needed."""
    _registry(tmp_path, monkeypatch, {
        "delta": {"crew": "delta", "lifecycle": "active", "repos": ["delta"]},
    })
    roster = {"projects": [{"slug": "delta", "label": "Delta", "repo": "/x", "lanes": []}],
             "autonomous": []}
    _patch_sources(monkeypatch, roster=roster)
    html = cr.runs_html({"product": "delta"}, frozenset({"alpha"}), False)
    assert "Pick a crew" in html


def test_live_html_renders_bosun_rather_than_agent_platform(monkeypatch):
    roster = {"projects": [
        {"slug": "agent-platform", "label": "Agent Platform", "repo": "/x", "lanes": []},
    ], "autonomous": []}
    _patch_sources(monkeypatch, roster=roster)
    html = cr.live_html(frozenset(), True)
    assert ">Bosun<" in html
    assert "Agent Platform" not in html


# --- _refusals_by_crew (needs no join — a refusal names its own product) ---


def test_refusals_by_crew_groups_by_the_rows_own_product():
    out = cr._refusals_by_crew([_refusal("r1", "alpha"), _refusal("r2", "alpha"),
                                _refusal("r3", "keel")])
    assert out == {"alpha": 2, "keel": 1}


def test_refusals_by_crew_is_empty_rather_than_zeroed_when_there_are_none():
    assert cr._refusals_by_crew([]) == {}


# --- live_html: renders, links known projects, names the deferred gaps ----


def _live_runs_result(runs=None, *, available=True, reason=None, generated_at=None):
    return lc.LiveRunsResult(runs=runs or [], available=available, reason=reason,
                             generated_at=generated_at, stale_after_seconds=None,
                             count=len(runs or []))


def _live_sessions_result(sessions=None, *, available=True, reason=None, generated_at=None):
    return lc.LiveSessionsResult(sessions=sessions or [], available=available,
                                 reason=reason, generated_at=generated_at)


def _session(*, session="co-alpha", crew="alpha", state="working", alive=True,
             progressing=True, last_event_age=30.0, ctx_pct=42.0, agent_run_count=0,
             text="building the thing", stale=False):
    return lc.LiveSessionRecord(
        session=session, crew=crew, state=state, alive=alive, progressing=progressing,
        last_event_age=last_event_age, ctx_pct=ctx_pct, agent_run_count=agent_run_count,
        working_on_text=text, working_on_age=10.0, working_on_stale=stale)


def _patch_sources(monkeypatch, *, roster=None, items=None, leases=None, policy=None,
                   cost=None, refusals=None, live_runs=None, live_sessions=None,
                   finished_runs=None, finished_runs_raises=False):
    monkeypatch.setattr(cr.roster_build, "load_roster",
                        lambda: roster or {"projects": [], "autonomous": []})
    monkeypatch.setattr(cr.library_client, "list_issue_items", lambda: items or [])
    monkeypatch.setattr(cr.library_client, "list_leases",
                        lambda **k: lc.LeaseListResult(leases=leases or [], policy=policy))
    monkeypatch.setattr(cr.library_client, "list_lease_refusals",
                        lambda **k: refusals or [])
    monkeypatch.setattr(cr.library_client, "list_live_runs",
                        lambda: live_runs if live_runs is not None else _live_runs_result())
    monkeypatch.setattr(cr.library_client, "list_live_sessions",
                        lambda: live_sessions if live_sessions is not None
                        else _live_sessions_result())
    monkeypatch.setattr(cr.ch, "_cost_rollup", lambda: cost or {})

    def _fake_finished_runs(since, until=None, *, repo=None):
        if finished_runs_raises:
            raise urllib.error.URLError("Library unreachable")
        out = []
        for r in finished_runs or []:
            if repo is not None and r.repo not in ([repo] if isinstance(repo, str) else repo):
                continue
            ts = r.produced_at
            if ts is not None and not (since <= ts <= (until or dt.datetime.max)):
                continue
            out.append(r)
        return out
    monkeypatch.setattr(cr.library_client, "list_finished_runs", _fake_finished_runs)


# --- the black-box group (CQ·213, the operator's 2026-11-27 ruling) --------


def test_live_html_counts_a_private_units_runs_in_the_group_with_no_row_of_its_own(
        tmp_path, monkeypatch):
    """ADR-0043: a private unit never gets a roster row at all, so its only
    appearance anywhere on this page is the group total — its runs must
    still count there even though nothing else here names it."""
    path = tmp_path / "projects.json"
    path.write_text(json.dumps({
        "kappa": {"display": "Kappa", "private": True},
        "alpha": {"display": "Alpha"},
    }))
    monkeypatch.setenv("PROJECTS_JSON", str(path))
    roster = {"projects": [{"slug": "alpha", "label": "Alpha", "repo": "/y", "lanes": []}],
             "autonomous": []}
    _patch_sources(monkeypatch, roster=roster, cost={
        "kappa": {"cost_usd": 7.25, "runs": 2},
        "alpha": {"cost_usd": 5.0, "runs": 1},
    })
    html = cr.live_html(frozenset(), True)
    assert "Black-box crews" in html
    assert "$7.25" in html
    assert "Kappa" not in html
    assert "$5.00" in html  # alpha's own row is untouched


def test_live_html_hides_a_reporting_black_box_crews_own_cost_cell(tmp_path, monkeypatch):
    """A unit that cannot be marked `private` (it would strip connectors it
    needs) still keeps its roster row and its name — only its cost cell is
    pulled into the group instead of showing its own figure."""
    path = tmp_path / "projects.json"
    path.write_text(json.dumps({
        "ask": {"display": "Ask", "reporting": "black-box"},
        "alpha": {"display": "Alpha"},
    }))
    monkeypatch.setenv("PROJECTS_JSON", str(path))
    roster = {"projects": [
        {"slug": "ask", "label": "Ask", "repo": "/x", "lanes": []},
        {"slug": "alpha", "label": "Alpha", "repo": "/y", "lanes": []},
    ], "autonomous": []}
    _patch_sources(monkeypatch, roster=roster, cost={
        "ask": {"cost_usd": 4.5, "runs": 3},
        "alpha": {"cost_usd": 5.0, "runs": 1},
    })
    html = cr.live_html(frozenset(), True)
    assert "Black-box crews" in html
    assert html.count("$4.50") == 1  # only in the group total, not Ask's own row
    assert "$5.00" in html
    assert "Ask" in html  # not private, so the crew's name still shows


def _black_box_registry(tmp_path, monkeypatch):
    path = tmp_path / "projects.json"
    path.write_text(json.dumps({
        "ask": {"display": "Ask", "reporting": "black-box"},
        "alpha": {"display": "Alpha"},
    }))
    monkeypatch.setenv("PROJECTS_JSON", str(path))
    return {"projects": [
        {"slug": "ask", "label": "Ask", "repo": "/x", "lanes": []},
        {"slug": "alpha", "label": "Alpha", "repo": "/y", "lanes": []},
    ], "autonomous": []}


def test_live_html_hides_a_black_box_crews_per_run_cost_in_its_runs_panel(
        tmp_path, monkeypatch):
    """CQ·214: the runs panel sits on the same page as the group total, so a
    per-run figure there would let a reader add a black-box crew's spend
    back out of it. An ordinary crew's panel keeps its per-run cost."""
    roster = _black_box_registry(tmp_path, monkeypatch)
    now = _now_naive()
    _patch_sources(monkeypatch, roster=roster, finished_runs=[
        _finished_run("run-ask", repo="ask", cost_usd=4.5,
                      started_at=now, ended_at=now, produced_at=now),
        _finished_run("run-alpha", repo="alpha", cost_usd=5.0,
                      started_at=now, ended_at=now, produced_at=now),
    ])
    html = cr.live_html(frozenset(), True)
    assert "$4.50" not in html
    assert "$5.00" in html
    # The run row's own cost cell, distinct from the crew row's cell.
    assert 'cr-run-cost">in the black-box total' in html


def test_runs_html_hides_a_black_box_crews_per_run_cost(tmp_path, monkeypatch):
    """/crews/runs is the panel's "view all" page; it renders the same rows,
    so it hides the same figure. An ordinary crew's page still shows it."""
    roster = _black_box_registry(tmp_path, monkeypatch)
    now = _now_naive()
    _patch_sources(monkeypatch, roster=roster, finished_runs=[
        _finished_run("run-ask", repo="ask", cost_usd=4.5,
                      started_at=now, ended_at=now, produced_at=now),
        _finished_run("run-alpha", repo="alpha", cost_usd=5.0,
                      started_at=now, ended_at=now, produced_at=now),
    ])
    ask = cr.runs_html({"product": "ask"}, frozenset(), True)
    assert "$4.50" not in ask
    assert 'cr-run-cost">in the black-box total' in ask
    alpha = cr.runs_html({"product": "alpha"}, frozenset(), True)
    assert "$5.00" in alpha
    assert "in the black-box total" not in alpha


def test_live_html_hides_the_black_box_total_from_a_scoped_viewer(tmp_path, monkeypatch):
    path = tmp_path / "projects.json"
    path.write_text(json.dumps({
        "kappa": {"display": "Kappa", "private": True},
        "alpha": {"display": "Alpha", "repos": ["alpha"]},
    }))
    monkeypatch.setenv("PROJECTS_JSON", str(path))
    roster = {"projects": [{"slug": "alpha", "label": "Alpha", "repo": "/y", "lanes": []}],
             "autonomous": []}
    _patch_sources(monkeypatch, roster=roster, cost={
        "kappa": {"cost_usd": 7.25, "runs": 2},
        "alpha": {"cost_usd": 5.0, "runs": 1},
    })
    html = cr.live_html(frozenset({"alpha"}), False)
    assert "Black-box crews" not in html
    assert "$7.25" not in html
    assert "Kappa" not in html
    assert "$5.00" in html


def test_live_html_reporting_excluded_unknown_or_absent_change_nothing(tmp_path, monkeypatch):
    path = tmp_path / "projects.json"
    path.write_text(json.dumps({
        "velocity-only": {"display": "Velocity Only", "reporting": "excluded"},
        "typo": {"display": "Typo", "reporting": "blackbox"},
        "plain": {"display": "Plain"},
    }))
    monkeypatch.setenv("PROJECTS_JSON", str(path))
    roster = {"projects": [
        {"slug": "velocity-only", "label": "Velocity Only", "repo": "/a", "lanes": []},
    ], "autonomous": []}
    _patch_sources(monkeypatch, roster=roster,
                   cost={"velocity-only": {"cost_usd": 3.0, "runs": 1}})
    html = cr.live_html(frozenset(), True)
    assert "$3.00" in html
    assert "Black-box crews" not in html


def test_live_html_black_box_degrades_to_todays_behaviour_on_an_unreadable_registry(
        tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECTS_JSON", str(tmp_path / "absent.json"))
    roster = {"projects": [{"slug": "alpha", "label": "Alpha", "repo": "/y", "lanes": []}],
             "autonomous": []}
    _patch_sources(monkeypatch, roster=roster, cost={"alpha": {"cost_usd": 5.0, "runs": 1}})
    html = cr.live_html(frozenset(), True)
    assert "$5.00" in html
    assert "Black-box crews" not in html


def test_live_html_renders_a_row_per_roster_crew(monkeypatch):
    roster = {"projects": [
        {"slug": "alpha", "label": "Alpha", "repo": "/x", "lanes": []},
        {"slug": "beta", "label": "Beta", "repo": "/y", "lanes": []},
    ], "autonomous": []}
    _patch_sources(monkeypatch, roster=roster)
    html = cr.live_html(frozenset(), True)
    assert "Alpha" in html
    assert "Beta" in html


def test_live_html_links_a_crew_that_is_also_a_known_project(monkeypatch):
    roster = {"projects": [{"slug": "alpha", "label": "Alpha", "repo": "/x", "lanes": []}],
             "autonomous": []}
    _patch_sources(monkeypatch, roster=roster)
    html = cr.live_html(frozenset(), True)
    assert 'href="/projects/alpha"' in html


def test_live_html_does_not_link_a_crew_with_no_project_page(monkeypatch):
    # A dispatchable crew per roster discovery, but no repo in the registry and
    # none of project_build.known_projects()'s names.
    roster = {"projects": [{"slug": "unregistered-crew", "label": "Unregistered Crew",
                           "repo": "/x", "lanes": []}], "autonomous": []}
    _patch_sources(monkeypatch, roster=roster)
    html = cr.live_html(frozenset(), True)
    assert 'href="/projects/unregistered-crew"' not in html
    assert "Unregistered Crew" in html


def test_live_html_defers_nothing_and_names_no_missing_library_route(monkeypatch):
    """Every gap this page once deferred is closed or has moved elsewhere.
    Refusals shipped 2026-08-22, live Bosun state shipped in #246, and Course
    progress turned out to belong on the Chart House. Naming any of them as
    missing would be the page lying about the Library — the exact failure this
    epic's thread records twice over."""
    _patch_sources(monkeypatch)
    html = cr.live_html(frozenset(), True)
    assert "Bosun" in html
    assert "lease refusals (neither has a Library route" not in html
    # The RENDERED element, not the string: `.awaiting-state` is a rule in the
    # shared stylesheet every page ships, so a bare substring check for it can
    # never fail and would pin nothing.
    assert '<div class="awaiting-state' not in html


def test_live_html_no_longer_blames_the_library_for_course_progress(monkeypatch):
    """The old lede sentence — "Course progress (no Library read path
    exists)" — was wrong (issue_01M0TKX6DW2E1TXGN9QT6K61J5's reconciliation):
    `GET /courses` is live and served by the Library today."""
    _patch_sources(monkeypatch)
    html = cr.live_html(frozenset(), True)
    assert "no Library read path exists" not in html
    assert "no route yet" not in html


def test_live_html_does_not_claim_orient_lacks_a_courses_client(monkeypatch):
    """The panel this replaces said Orient needed "a client for GET /courses"
    and was false the whole time it was up: `library_client.list_courses` and
    `get_course` exist and both `chart_house_build` and `issue_build` consume
    them. Its `probe=("/courses", 200)` asked the Library whether it served the
    route — the half nobody doubted — so it passed at every render while the
    claim it stamped was wrong.

    **The `probe_route` stub below covers no branch that exists today** —
    `crews_build` no longer calls `probe_route` anywhere, because the panel
    that called it is gone. It is a forward-looking guard: if the panel is
    ever reintroduced, it renders under the unreachable-Library branch as well
    as the probed one, and this test fails either way. Said plainly rather
    than left to read as current coverage, since not overclaiming what a check
    verifies is the whole point of the change it guards.

    Course progress itself is NOT missing and is deliberately not built here
    (the operator, 2026-09-03): `/chart-house` already renders every live Course, and a
    Course's `product` key is not this page's crew slug — `bosun` versus
    `agent-platform` — so joining Courses here would silently drop the Bosun
    until someone copied `_BEAD_PROJECT_ALIAS_KEYS`."""
    monkeypatch.setattr(cr.library_client, "probe_route", lambda path, **k: None)
    _patch_sources(monkeypatch)
    html = cr.live_html(frozenset(), True)
    assert "a client for GET /courses" not in html
    assert "Course progress" not in html
    assert '<div class="awaiting-state' not in html


def test_live_html_no_longer_claims_bosun_state_is_awaiting_orient(monkeypatch):
    """`GET /runs` now has a client (`library_client.list_live_runs`) and a
    real render — the Bosun panel must never again claim to be waiting on
    Orient, which is exactly what it said before this was built."""
    _patch_sources(monkeypatch)
    html = cr.live_html(frozenset(), True)
    assert "WAITING ON ORIENT — a client for GET /runs" not in html


def test_live_html_shows_a_live_run_when_the_bosun_register_has_one(monkeypatch):
    run = lc.LiveRunRecord(run_id="run-live-1", agent="deck-coder", task="ship the thing",
                           started_at=dt.datetime(2026, 9, 2, 20, 0), repo="agent-platform",
                           worktree="/x", pid=123, parent_run=None, holds=[])
    _patch_sources(monkeypatch, live_runs=_live_runs_result([run]))
    html = cr.live_html(frozenset(), True)
    assert "deck-coder" in html
    assert "ship the thing" in html


def test_live_html_names_the_reason_when_the_bosun_register_is_degraded(monkeypatch):
    """`available: False` is the Library successfully reporting its OWN
    upstream didn't answer — this must say so, never render as "no runs",
    which would be indistinguishable from the healthy empty case."""
    _patch_sources(monkeypatch, live_runs=_live_runs_result(
        available=False, reason="bosun unreachable"))
    html = cr.live_html(frozenset(), True)
    assert "bosun unreachable" in html
    assert "No runs on foot right now." not in html


def test_live_html_says_so_when_no_runs_are_on_foot(monkeypatch):
    _patch_sources(monkeypatch, live_runs=_live_runs_result())
    html = cr.live_html(frozenset(), True)
    assert "No runs on foot right now." in html


def test_live_html_in_flight_column_counts_a_crews_live_runs(monkeypatch):
    roster = _roster_one_crew(slug="alpha", label="Alpha")
    run = lc.LiveRunRecord(run_id="run-live-1", agent="a", task="t",
                           started_at=dt.datetime(2026, 9, 2, 20, 0), repo="alpha",
                           worktree="/x", pid=1, parent_run=None, holds=[])
    _patch_sources(monkeypatch, roster=roster, live_runs=_live_runs_result([run]))
    html = cr.live_html(frozenset(), True)
    assert "1 running" in html


def test_live_html_in_flight_column_is_em_dash_with_no_live_runs(monkeypatch):
    roster = _roster_one_crew(slug="alpha", label="Alpha")
    _patch_sources(monkeypatch, roster=roster)
    html = cr.live_html(frozenset(), True)
    assert "running</span>" not in html


def test_live_html_renders_a_collision_as_who_was_blocked_by_whom(monkeypatch):
    """The epic wants refusals so a collision between two crews is visible at
    all. A count cannot show that, so the page names both sides and the subtree
    they met on.

    Deliberately not "two crews wanting the same thing" — the epic's own
    framing, and one this row cannot support (reviewer, PR #200). The page
    shows who met where; what each of them was after is not on the wire."""
    _patch_sources(monkeypatch, refusals=[
        _refusal("ref1", "keel", requester="session-B", holder="session-A",
                 root="issue_epic1")])
    html = cr.live_html(frozenset(), True)
    assert "session-B" in html
    assert "session-A" in html
    assert "issue_epic1" in html


def test_the_caption_says_where_the_fence_sat_and_claims_nothing_more(
        monkeypatch):
    """**Two versions each claimed more than the row supports** (reviewer,
    PR #200, both rounds), so this pins the retreat rather than a distinction.

    Version one read `blocks_by` as "an epic fenced a sibling". Wrong:
    `live_conflicts` walks `[root_id, *ancestor_ids(root_id)]` and tags a lease
    on the requested item itself `"ancestor"` too.

    Version two compared the blocking root to the requested item and called
    equality a race for the same work. Wrong for the case it most needed to be
    right about: `root_id_for` makes a LEAF lease its PARENT, so two crews
    racing for the identical leaf under one epic store different ids and never
    compare equal.

    What survives is true of both: the caption says where the FENCE sat.
    Whether the other crew wanted the same item is not on this row, and
    `issue_01M0RCF408K7TBE0N9VP224MGA` asks the Library for it rather than
    guessing here."""
    _patch_sources(monkeypatch, refusals=[
        _refusal("ref1", "keel", root="issue_same", wanted="issue_same")])
    itself = cr.live_html(frozenset(), True)
    assert "the item itself" in itself
    assert "fences what it asked for" not in itself

    _patch_sources(monkeypatch, refusals=[
        _refusal("ref1", "keel", root="issue_epic", wanted="issue_child")])
    above = cr.live_html(frozenset(), True)
    assert "fences what it asked for" in above
    assert "the item itself" not in above


def test_a_race_for_one_leaf_is_not_captioned_as_the_item_itself(monkeypatch):
    """**The case version two got wrong, pinned so version four cannot.** Two
    crews both want leaf L under epic E. The first checks out L, which leases E
    because `root_id_for` makes a leaf lease its parent. The second is refused,
    storing `requested_item_id = L` and `blocking_root_id = E`.

    The fence sat on E, so the caption must say that. It must NOT say "the item
    itself", which was the reading that made a genuine race look like an epic
    fencing a sibling — and it must not claim the reverse either, because the
    row cannot tell this apart from E fencing a DIFFERENT leaf."""
    _patch_sources(monkeypatch, refusals=[
        _refusal("ref1", "keel", root="issue_epic_E", wanted="issue_leaf_L")])
    html = cr.live_html(frozenset(), True)
    assert "the item itself" not in html
    assert "fences what it asked for" in html
    assert "issue_epic_E" in html


def test_a_descendant_collision_is_captioned_as_one(monkeypatch):
    """The enum's other real value. The first version's test exercised this
    branch with `blocks_by="item"`, which the Library never emits — it passed
    because the code only special-cased `"ancestor"`, so it proved nothing about
    the value the code actually meets (reviewer, PR #200)."""
    _patch_sources(monkeypatch, refusals=[
        _refusal("ref1", "keel", blocks_by="descendant",
                 root="issue_child", wanted="issue_parent")])
    assert "sits under what it asked for" in cr.live_html(frozenset(), True)


def test_a_withheld_blocker_says_so_rather_than_rendering_three_blanks(
        monkeypatch):
    """**The Library omits the blocker when its subtree is out of the reading
    credential's scope**, sending `blocked: true` instead so the row still reads
    as "something held this" rather than "nothing did". Rendering that through
    the normal template gives "blocked by — on —", which reads as a parsing
    fault rather than a privacy boundary (reviewer, PR #200).

    Orient's own credential is `*`-scoped so this shape does not arrive today.
    That is a fact about one token, not a promise of the contract, and it is
    exactly the kind of thing that stops being true quietly."""
    _patch_sources(monkeypatch, refusals=[
        _refusal("ref1", "keel", blocked=True, wanted="issue_asked")])
    html = cr.live_html(frozenset(), True)
    assert "outside this view" in html
    assert "issue_asked" in html
    # The em-dash placeholder is what the blank-rendering bug looked like.
    assert "blocked by — on —" not in html


def test_the_collisions_section_says_it_is_unwindowed(monkeypatch):
    """It sits beside a rolling cost window, so the asymmetry reads as a bug to
    anyone who has not read the PR that defended it (reviewer, PR #200)."""
    _patch_sources(monkeypatch)
    assert "all time" in cr.live_html(frozenset(), True)


def test_live_html_says_so_plainly_when_no_crew_has_been_refused(monkeypatch):
    """The common case, and the one a bare empty div renders as a missing
    feature. One refusal exists across the whole live store, so this is what
    the section shows almost always."""
    _patch_sources(monkeypatch)
    assert "No crew has been refused a lease." in cr.live_html(frozenset(), True)


def test_a_refusal_with_no_product_is_still_shown_even_though_it_counts_nowhere(
        monkeypatch):
    """`product` is nullable on the row. Counting a null under a placeholder
    crew would invent an attribution the row does not carry; dropping it from
    the list would hide a real collision. So it counts nowhere and shows."""
    _patch_sources(monkeypatch, refusals=[
        _refusal("ref1", None, requester="orphan-session")])
    html = cr.live_html(frozenset(), True)
    assert "orphan-session" in html
    assert cr._refusals_by_crew([_refusal("ref1", None)]) == {}


def test_live_html_never_throws_on_every_source_empty(monkeypatch):
    _patch_sources(monkeypatch)
    html = cr.live_html(frozenset(), True)
    assert "Crews" in html


def test_live_html_shows_leases_as_alive_and_dead_not_just_a_total(monkeypatch):
    roster = {"projects": [{"slug": "alpha", "label": "Alpha", "repo": "/x", "lanes": []}],
             "autonomous": []}
    items = [_item("i1", "alpha", "claimed"), _item("i2", "alpha", "claimed")]
    leases = [_lease("l1", "i1", dead=False), _lease("l2", "i2", dead=True)]
    _patch_sources(monkeypatch, roster=roster, items=items, leases=leases)
    html = cr.live_html(frozenset(), True)
    assert "1 alive" in html
    assert "1 dead" in html


def test_live_html_marks_a_lease_near_expiry_before_it_expires_with_time_remaining(
        monkeypatch):
    """Nothing on the live store is near expiry right now — every real lease
    measured while filing this issue was already dead — so this is the only
    way to see the marking exist at all: construct one and render it through
    the real path, `live_html()`, rather than asserting on `_lease_state`
    alone."""
    roster = _roster_one_crew(slug="alpha", label="Alpha")
    items = [_item("i1", "alpha", "claimed")]
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    leases = [_lease("l1", "i1", dead=False, expires_at=now + dt.timedelta(minutes=4),
                     heartbeat_at=now - dt.timedelta(minutes=30))]
    _patch_sources(monkeypatch, roster=roster, items=items, leases=leases)
    html = cr.live_html(frozenset(), True)
    assert "near expiry" in html
    # The quoted attribute, not a bare substring: the stylesheet defines
    # `.cr-lease-near` regardless of whether any row uses it, so a bare
    # substring check would pass even with the marking never rendered.
    assert 'class="cr-lease-near"' in html
    assert re.search(r"1 near expiry \(\d+m\d{2}s\)", html)


def test_live_html_marks_a_lease_near_expiry_on_the_max_lease_arm_end_to_end(
        monkeypatch):
    """The full `live_html()` path for the case the finding named: a lease
    pinned against MAX_LEASE with a fresh heartbeat, and the served policy
    that lets `_lease_state` tell that arm apart from grace. Without the
    served `policy` threaded through, this renders "alive" — wrong."""
    roster = _roster_one_crew(slug="alpha", label="Alpha")
    items = [_item("i1", "alpha", "claimed")]
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    policy = lc.LeasePolicy(grace_seconds=4 * 3600, max_lease_seconds=24 * 3600)
    taken_at = now - dt.timedelta(hours=24) + dt.timedelta(minutes=4)
    leases = [_lease("l1", "i1", dead=False,
                     expires_at=taken_at + dt.timedelta(seconds=policy.max_lease_seconds),
                     heartbeat_at=now - dt.timedelta(seconds=5), taken_at=taken_at)]
    _patch_sources(monkeypatch, roster=roster, items=items, leases=leases, policy=policy)
    html = cr.live_html(frozenset(), True)
    assert "near expiry" in html
    assert 'class="cr-lease-near"' in html


def test_live_html_renders_near_expiry_alive_and_dead_as_three_distinct_states(
        monkeypatch):
    roster = _roster_one_crew(slug="alpha", label="Alpha")
    items = [_item("i1", "alpha", "claimed"), _item("i2", "alpha", "claimed"),
             _item("i3", "alpha", "claimed")]
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    leases = [
        _lease("l1", "i1", dead=False, expires_at=now + dt.timedelta(minutes=4),
              heartbeat_at=now - dt.timedelta(minutes=30)),  # near expiry
        _lease("l2", "i2", dead=False, expires_at=now + dt.timedelta(hours=4),
              heartbeat_at=now),                              # alive
        _lease("l3", "i3", dead=True),                        # dead
    ]
    _patch_sources(monkeypatch, roster=roster, items=items, leases=leases)
    html = cr.live_html(frozenset(), True)
    # Quoted attributes, not bare substrings — see the comment on the test
    # above for why a bare `"cr-lease-near" in html` check is a false
    # positive (the stylesheet always defines the class).
    assert 'class="cr-lease-near"' in html
    assert 'class="cr-lease-alive"' in html
    assert 'class="cr-lease-dead"' in html


# --- the assumption the Library's disclosure bound rests on -------------------


def test_crews_is_full_tier_only_and_also_filters_by_viewer_scope():
    """**The Library bounds this disclosure on an assumption THIS page used to
    rely on the tier gate alone to keep** (security-reviewer, PR #200).

    `GET /lease-refusals`'s docstring accepts that a refusal names the holder it
    collided with because "the row is already scoped to products the reader can
    see." That scoping is applied to ORIENT'S credential, which carries
    `products: ["*"]` — so the client receives every crew's refusals, and the
    bound used to be enforced only one layer up, by this site's binary tier
    gate.

    E19·4 (issue_01M35K5JQ7Z7MHYZGWRSB5F85M) closes that gap from the other
    side too: `live_html` now re-derives the viewer's own scope and filters
    the refusal list and the raw "Live Bosun state" list against it
    (`_visible_refusals`/`_visible_live_runs`), rather than trusting the tier
    gate to be the only audience distinction that will ever exist. /crews
    left `_full_only_routes()` for its own explicit, scope-threading block in
    server.py — pinned here via the dispatch source, the way
    test_chart_house_build.py pins /engineering/course — but the full-tier
    gate inside that block is unchanged."""
    import inspect
    import server as srv
    assert "/crews" not in srv._full_only_routes()
    source = inspect.getsource(srv.handle_get)
    assert 'if path == "/crews":' in source
    assert "crews_build.live_html(scope, whole_fleet)" in source


def test_a_hostile_requester_name_cannot_break_out_of_the_collision_line(
        monkeypatch):
    """`requester`, `blocking_holder` and `actor` are CALLER-SUPPLIED at refusal
    time — a session names its own owner — so they are the untrusted input in
    this diff, unlike the ids and timestamps the Library generates.

    Escaping is correct today; the point is to pin it against a later refactor
    of `_collision`, which builds its HTML by concatenation
    (security-reviewer, PR #200)."""
    nasty = '<script>alert(1)</script>'
    _patch_sources(monkeypatch, refusals=[
        _refusal("r1", "alpha", requester=nasty, holder=nasty, root=nasty)])
    html = cr.live_html(frozenset(), True)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


# --- sessions and runs (issue_01M15C5W1GFGC81CW7YNCB0CP9, CQ·153) -----------


# --- resolve_window -----------------------------------------------------


def test_resolve_window_defaults_to_the_recent_slice_with_no_query():
    since, until, is_custom = cr.resolve_window(None)
    today = dt.datetime.now(dt.timezone.utc).date()
    assert until == today
    assert since == today - dt.timedelta(days=cr.RUNS_DEFAULT_WINDOW_DAYS - 1)
    assert is_custom is False


def test_resolve_window_honors_an_explicit_from_and_to():
    since, until, is_custom = cr.resolve_window({"from": "2026-08-01", "to": "2026-08-05"})
    assert (since, until, is_custom) == (dt.date(2026, 8, 1), dt.date(2026, 8, 5), True)


def test_resolve_window_swaps_a_backwards_range():
    since, until, _ = cr.resolve_window({"from": "2026-08-05", "to": "2026-08-01"})
    assert since == dt.date(2026, 8, 1)
    assert until == dt.date(2026, 8, 5)


def test_resolve_window_clamps_a_hand_typed_range_to_the_max(monkeypatch):
    since, until, _ = cr.resolve_window({"from": "2020-01-01", "to": "2026-08-29"})
    assert until == dt.date(2026, 8, 29)
    assert (until - since).days == cr.RUNS_MAX_WINDOW_DAYS


def test_resolve_window_ignores_unparseable_dates():
    # An unparseable `from` behaves as if it were never given — the default
    # recent slice, not a crash and not a bogus range.
    since, until, is_custom = cr.resolve_window({"from": "not-a-date"})
    today = dt.datetime.now(dt.timezone.utc).date()
    assert until == today
    assert since == today - dt.timedelta(days=cr.RUNS_DEFAULT_WINDOW_DAYS - 1)
    assert is_custom is False


# --- boundary dates: date.min/date.max must clamp, never raise OverflowError -


def test_resolve_window_does_not_raise_on_date_min_as_to():
    # `until - timedelta(days=N)` used to underflow past date.min here.
    since, until, is_custom = cr.resolve_window({"to": "0001-01-01"})
    assert until == dt.date.min
    assert since == dt.date.min
    assert is_custom is True


def test_resolve_window_does_not_raise_on_date_max_as_to():
    since, until, is_custom = cr.resolve_window({"to": "9999-12-31"})
    assert until == dt.date.max
    assert is_custom is True


def test_window_to_datetimes_does_not_raise_on_date_min_or_date_max():
    # `dt.datetime.combine` on `date.min`/`date.max` used to risk the same
    # boundary overflow the old day-by-day `_date_dirs` walk needed its own
    # guard for.
    since, until = cr._window_to_datetimes(dt.date.min, dt.date.min)
    assert since == dt.datetime.min
    since, until = cr._window_to_datetimes(dt.date.max, dt.date.max)
    assert until.date() == dt.date.max


def test_window_to_datetimes_covers_the_until_day_through_its_last_microsecond():
    since, until = cr._window_to_datetimes(dt.date(2026, 8, 1), dt.date(2026, 8, 3))
    assert since == dt.datetime(2026, 8, 1, 0, 0, 0)
    assert until == dt.datetime(2026, 8, 3, 23, 59, 59, 999999)


def test_runs_html_does_not_500_on_boundary_to_dates(monkeypatch):
    _patch_sources(monkeypatch, roster=_roster_one_crew())
    html_min = cr.runs_html({"product": "convivy-orient", "to": "0001-01-01"}, frozenset(), True)
    assert "Crew runs" in html_min
    html_max = cr.runs_html({"product": "convivy-orient", "to": "9999-12-31"}, frozenset(), True)
    assert "Crew runs" in html_max


# --- duration / clipping helpers ---------------------------------------


def test_elapsed_seconds_between_two_iso_timestamps():
    secs = cr._elapsed_seconds("2026-08-29T12:00:00Z", "2026-08-29T12:30:00Z")
    assert secs == 1800.0


def test_elapsed_seconds_is_none_on_unparseable_input():
    assert cr._elapsed_seconds(None, "2026-08-29T12:30:00Z") is None


def test_elapsed_seconds_between_two_naive_utc_datetimes_needs_assume_utc():
    """`library_client`'s naive-UTC datetimes (the current shape for a
    finished or live run's timestamps) need `assume_utc=True`, exactly as
    `orient_time.to_mst`'s own docstring describes — the ISO-string tests
    above don't need it because the string already carries its own offset."""
    start = dt.datetime(2026, 8, 29, 12, 0, 0)
    end = dt.datetime(2026, 8, 29, 12, 30, 0)
    assert cr._elapsed_seconds(start, end, assume_utc=True) == 1800.0


def test_fmt_duration_shapes():
    assert cr._fmt_duration(None) == "—"
    assert cr._fmt_duration(45) == "45s"
    assert cr._fmt_duration(125) == "2m05s"
    assert cr._fmt_duration(3725) == "1h02m"


def test_clip_leaves_a_short_label_alone():
    assert cr._clip("short label") == "short label"


def test_clip_shortens_a_paragraph_and_never_sets_the_row_height():
    task = "word " * 50
    clipped = cr._clip(task, n=40)
    assert len(clipped) <= 40
    assert clipped.endswith("…")


def test_clip_of_falsy_input_is_none():
    assert cr._clip(None) is None
    assert cr._clip("") is None


def test_fmt_ago_shapes():
    assert cr._fmt_ago(None) == "—"
    assert cr._fmt_ago(30) == "just now"
    assert cr._fmt_ago(240) == "4m"
    assert cr._fmt_ago(2 * 3600 + 13 * 60) == "2h13m"
    assert cr._fmt_ago(3 * 86400 + 100) == "3d"


# --- _clippable: click-to-expand, in place of a plain "…" that threw the ---
# --- rest of the string away (the operator, reading /crews, 2026-09-02) -------------


def test_clippable_leaves_short_text_as_plain_escaped_text():
    assert cr._clippable("short") == "short"
    assert "<details" not in cr._clippable("short")


def test_clippable_wraps_long_text_in_a_details_the_reader_can_open():
    text = "word " * 50
    html = cr._clippable(text, n=40)
    assert "<details class=\"cr-clip\">" in html
    assert "<summary>" in html
    assert text in html  # the full text survives, not just the clipped summary


def test_clippable_escapes_a_hostile_task_string():
    nasty = "<script>alert(1)</script> " * 10
    html = cr._clippable(nasty, n=20)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_clippable_of_falsy_input_is_an_em_dash():
    assert cr._clippable(None) == "—"
    assert cr._clippable("") == "—"


# --- _outcome_summary ----------------------------------------------------


def test_outcome_summary_in_flight_is_running_never_unknown():
    assert cr._outcome_summary(None, in_flight=True) == "running"
    assert cr._outcome_summary("completed", in_flight=True) == "running"


def test_outcome_summary_names_the_gap_when_no_exit_status_is_recorded():
    assert cr._outcome_summary(None, in_flight=False) == "no outcome recorded"


@pytest.mark.parametrize("status,label", [
    # healthy
    ("completed", "completed"),
    ("committed_not_pushed", "committed, not pushed"),
    ("committed_local_only", "committed, no remote"),
    ("superseded", "superseded"),
    # attention
    ("primary_mutated", "primary checkout changed"),
    # failed
    ("errored", "errored"),
    ("killed", "killed"),
    ("budget_refused", "budget refused"),
    ("capacity_refused", "capacity refused"),
])
def test_outcome_summary_renders_every_exit_status_readably(status, label):
    """All ten of VALID_EXIT_STATUSES (agent-platform telemetry.py) — `running`
    is covered separately above since it never reaches _EXIT_LABELS."""
    assert cr._outcome_summary(status, in_flight=False) == label


def test_outcome_summary_falls_back_to_the_raw_name_for_an_unknown_status():
    assert cr._outcome_summary("some_future_status", in_flight=False) == "some_future_status"


# --- _finished_run_view / _live_run_view: a run's row, finished or live ----


def test_finished_run_view_of_a_finished_run():
    fr = _finished_run("run-x1", agent="del-coder", purpose="build",
                       work_item="issue_0001", cost_usd=4.5)
    rv = cr._finished_run_view(fr)
    assert rv["agent"] == "del-coder"
    assert rv["purpose"] == "build"
    assert rv["work_item"] == "issue_0001"
    assert rv["in_flight"] is False
    assert rv["duration_s"] == 1800.0
    assert rv["model"] == "claude-sonnet-5"
    assert rv["cost_usd"] == 4.5
    assert rv["cost_known"] is True
    assert rv["outcome_text"] == "completed"


def test_finished_run_view_falls_back_to_duration_from_timestamps_when_duration_s_is_absent():
    fr = _finished_run("run-x1", started_at=dt.datetime(2026, 8, 29, 12, 0, 0),
                       ended_at=dt.datetime(2026, 8, 29, 12, 30, 0), duration_s=None)
    assert cr._finished_run_view(fr)["duration_s"] == 1800.0


def test_finished_run_view_prefers_duration_s_when_both_are_present():
    fr = _finished_run("run-x1", started_at=dt.datetime(2026, 8, 29, 12, 0, 0),
                       ended_at=dt.datetime(2026, 8, 29, 12, 30, 0), duration_s=999.0)
    assert cr._finished_run_view(fr)["duration_s"] == 999.0


def test_finished_run_view_of_a_pre_1107_record_is_not_recorded_not_dropped():
    """A record written before agent-platform#1107 carries none of
    crew/purpose/started_at/ended_at/duration_s — rendered as "not recorded"
    or an em dash, never a dropped run, with `produced_at` standing in for
    the missing `started_at`."""
    produced = dt.datetime(2026, 8, 29, 12, 0, 0)
    fr = _finished_run("run-old", crew=None, purpose=None, started_at=None,
                       ended_at=None, duration_s=None, produced_at=produced)
    rv = cr._finished_run_view(fr)
    assert rv["crew"] is None
    assert rv["purpose"] is None
    assert rv["started_at"] == produced
    assert rv["duration_s"] is None
    html = cr._run_row_html(rv)
    assert "—" in html  # the duration cell, never a dropped row


def test_finished_run_view_model_resolved_wins_over_model_which_wins_over_em_dash():
    assert cr._finished_run_view(_finished_run(
        "r1", model="claude-opus-5-5", model_resolved="claude-sonnet-5"))["model"] == "claude-sonnet-5"
    assert cr._finished_run_view(_finished_run(
        "r1", model="claude-opus-5-5", model_resolved=None))["model"] == "claude-opus-5-5"
    assert cr._finished_run_view(_finished_run(
        "r1", model=None, model_resolved=None))["model"] == "—"


def test_live_run_view_of_a_running_run_has_no_cost_or_outcome_yet():
    run = lc.LiveRunRecord(run_id="run-live-1", agent="a", task="t",
                           started_at=dt.datetime(2026, 8, 29, 12, 0, 0), repo="alpha",
                           worktree="/x", pid=1, parent_run=None, holds=[])
    rv = cr._live_run_view(run, dt.datetime(2026, 8, 29, 12, 5, 0))
    assert rv["in_flight"] is True
    assert rv["cost_known"] is False
    assert rv["outcome_text"] == "running"
    assert rv["duration_s"] == pytest.approx(300.0)


# --- _dispatched_for_html: purpose/work-item for a finished run, the live --
# --- register's raw task for a still-running one, an em dash for neither ---


def test_dispatched_for_shows_purpose_and_links_the_work_item():
    rv = {"task": None, "purpose": "build", "work_item": "issue_0001"}
    html = cr._dispatched_for_html(rv)
    assert "build" in html
    assert 'href="/engineering/issues/issue_0001"' in html
    assert "issue_0001" in html


def test_dispatched_for_shows_purpose_alone_when_there_is_no_work_item():
    html = cr._dispatched_for_html({"task": None, "purpose": "build", "work_item": None})
    assert "build" in html
    assert "/engineering/issues/" not in html


def test_dispatched_for_falls_back_to_the_live_task_when_set():
    """The live register's raw task wins when it's the only thing on the
    row — the one case `task` is ever set is a still-running run with no
    finished record yet."""
    rv = {"task": "Round-3 security re-review of PR #475", "purpose": None, "work_item": None}
    assert "Round-3 security re-review of PR #475" in cr._dispatched_for_html(rv)


def test_dispatched_for_is_an_em_dash_when_nothing_is_set():
    rv = {"task": None, "purpose": None, "work_item": None}
    assert "—" in cr._dispatched_for_html(rv)


def test_dispatched_for_escapes_work_item_and_quotes_the_href():
    nasty = 'issue"><script>alert(1)</script>'
    html = cr._dispatched_for_html({"task": None, "purpose": "build", "work_item": nasty})
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


# --- _runs_by_crew: finished + live, merged by run id, repo-attributed, ----
# --- newest first ------------------------------------------------------------


def test_runs_by_crew_groups_finished_runs_by_their_own_repo_field():
    finished = [_finished_run("run-a", repo="alpha"), _finished_run("run-b", repo="delta")]
    grouped = cr._runs_by_crew(finished, [], frozenset(), dt.datetime(2026, 8, 29))
    assert set(grouped) == {"alpha", "delta"}
    assert len(grouped["alpha"]) == 1


def test_runs_by_crew_sorts_newest_first():
    early = _finished_run("run-early", repo="alpha",
                          started_at=dt.datetime(2026, 8, 29, 9, 0, 0),
                          ended_at=dt.datetime(2026, 8, 29, 9, 10, 0))
    late = _finished_run("run-late", repo="alpha",
                         started_at=dt.datetime(2026, 8, 29, 15, 0, 0),
                         ended_at=dt.datetime(2026, 8, 29, 15, 10, 0))
    grouped = cr._runs_by_crew([early, late], [], frozenset(), dt.datetime(2026, 8, 29))
    assert [rv["run_id"] for rv in grouped["alpha"]] == ["run-late", "run-early"]


def test_runs_by_crew_drops_a_finished_run_with_no_repo():
    grouped = cr._runs_by_crew([_finished_run("run-norepo", repo=None)], [], frozenset(),
                               dt.datetime(2026, 8, 29))
    assert grouped == {}


def test_runs_by_crew_includes_a_live_run_with_no_finished_record():
    live = lc.LiveRunRecord(run_id="run-live-1", agent="a", task="t",
                            started_at=dt.datetime(2026, 8, 29, 12, 0, 0), repo="alpha",
                            worktree="/x", pid=1, parent_run=None, holds=[])
    grouped = cr._runs_by_crew([], [live], frozenset(), dt.datetime(2026, 8, 29, 12, 5, 0))
    assert [rv["run_id"] for rv in grouped["alpha"]] == ["run-live-1"]
    assert grouped["alpha"][0]["in_flight"] is True


def test_runs_by_crew_excludes_a_live_run_already_finished():
    """A run present in BOTH the live register and the finished records
    appears exactly once — from the finished side."""
    finished = _finished_run("run-1", repo="alpha")
    live = lc.LiveRunRecord(run_id="run-1", agent="a", task="t",
                            started_at=dt.datetime(2026, 8, 29, 12, 0, 0), repo="alpha",
                            worktree="/x", pid=1, parent_run=None, holds=[])
    grouped = cr._runs_by_crew([finished], [live], frozenset({"run-1"}), dt.datetime(2026, 8, 29))
    assert len(grouped["alpha"]) == 1
    assert grouped["alpha"][0]["in_flight"] is False


def test_live_runs_by_crew_excludes_a_run_already_finished():
    live = lc.LiveRunRecord(run_id="run-1", agent="a", task="t", started_at=None,
                            repo="alpha", worktree="/x", pid=1, parent_run=None, holds=[])
    assert cr._live_runs_by_crew([live], frozenset({"run-1"})) == {}
    assert cr._live_runs_by_crew([live], frozenset()) == {"alpha": [live]}


# --- _last_activity_by_crew: the max of three signals, never a liveness ----
# --- check (that's `last_event_age`'s right use — see the function's own ---
# --- docstring) --------------------------------------------------------------


def test_last_activity_by_crew_a_live_run_counts_as_activity_now():
    now = cr.orient_time.to_mst("2026-09-02T20:00:00Z")
    out = cr._last_activity_by_crew(
        ["alpha"], live_runs_by_crew={"alpha": [object()]}, runs_by_crew={}, now=now)
    assert out["alpha"] == now


def test_last_activity_by_crew_uses_the_newest_finished_runs_activity_at():
    now = cr.orient_time.to_mst("2026-09-02T20:00:00Z")
    runs_by_crew = {"alpha": [
        {"activity_at": dt.datetime(2026, 9, 2, 10, 30, 0)},
        {"activity_at": dt.datetime(2026, 9, 2, 9, 10, 0)},
    ]}
    out = cr._last_activity_by_crew(["alpha"], live_runs_by_crew={}, runs_by_crew=runs_by_crew,
                                    now=now)
    assert out["alpha"] == cr.orient_time.to_mst("2026-09-02T10:30:00Z", assume_utc=True)


def test_last_activity_by_crew_uses_a_live_sessions_last_event_age():
    now = cr.orient_time.to_mst("2026-09-02T20:00:00Z")
    live_sessions_by_crew = {"alpha": [_session(last_event_age=300.0)]}
    out = cr._last_activity_by_crew(["alpha"], live_runs_by_crew={}, runs_by_crew={}, now=now,
                                    live_sessions_by_crew=live_sessions_by_crew)
    assert out["alpha"] == now - dt.timedelta(seconds=300.0)


def test_last_activity_by_crew_is_none_for_a_crew_with_no_signal_at_all():
    now = cr.orient_time.to_mst("2026-09-02T20:00:00Z")
    out = cr._last_activity_by_crew(["alpha"], live_runs_by_crew={}, runs_by_crew={}, now=now)
    assert out["alpha"] is None


# --- live_html: default order is most-recent-activity-first, not -----------
# --- alphabetical, and click-to-sort headers are rendered -------------------


def _now_naive():
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def test_live_html_sorts_most_recent_activity_first_by_default(monkeypatch):
    now = _now_naive()
    roster = {"projects": [
        {"slug": "alpha", "label": "Alpha", "repo": "/x", "lanes": []},
        {"slug": "quiet", "label": "Quiet", "repo": "/y", "lanes": []},
    ], "autonomous": []}
    _patch_sources(monkeypatch, roster=roster,
                   finished_runs=[_finished_run("run-1", repo="alpha", started_at=now,
                                                ended_at=now, produced_at=now)])
    html = cr.live_html(frozenset(), True)
    assert html.index(">Alpha<") < html.index(">Quiet<")


def test_live_html_a_crew_with_no_activity_signal_sorts_last(monkeypatch):
    now = _now_naive()
    roster = {"projects": [
        {"slug": "quiet", "label": "Quiet", "repo": "/y", "lanes": []},
        {"slug": "active", "label": "Active", "repo": "/x", "lanes": []},
    ], "autonomous": []}
    _patch_sources(monkeypatch, roster=roster,
                   finished_runs=[_finished_run("run-1", repo="active", started_at=now,
                                                ended_at=now, produced_at=now)])
    html = cr.live_html(frozenset(), True)
    assert html.index(">Active<") < html.index(">Quiet<")


def test_live_html_renders_click_to_sort_column_headers(monkeypatch):
    _patch_sources(monkeypatch)
    html = cr.live_html(frozenset(), True)
    assert 'class="cr-sort-btn' in html
    assert 'data-col="0"' in html
    assert 'data-default-dir="desc"' in html  # "Last activity" is the default
    assert "cr-group" in html
    assert "sortGroups" in html  # the click-to-sort JS is actually embedded


# --- live_html: the per-crew runs panel -------------------------------------


def _roster_one_crew(slug="convivy-orient", label="Convivy Orient"):
    return {"projects": [{"slug": slug, "label": label, "repo": "/x", "lanes": []}],
           "autonomous": []}


def test_live_html_shows_a_runs_panel_for_a_crew_with_recent_runs(monkeypatch):
    now = _now_naive()
    run = _finished_run("run-1", agent="orient-coder", purpose="ship the crews page",
                        repo="convivy-orient", started_at=now, ended_at=now, produced_at=now)
    _patch_sources(monkeypatch, roster=_roster_one_crew(), finished_runs=[run])
    html = cr.live_html(frozenset(), True)
    assert "orient-coder" in html
    assert "ship the crews page" in html
    assert "cr-runs" in html


def test_live_html_runs_panel_has_column_headers(monkeypatch):
    """The operator, reading /crews, 2026-09-02: "the expanded table needs column
    headers" — `runs_html`'s standalone page already had them; the per-crew
    panel on /crews itself did not."""
    now = _now_naive()
    run = _finished_run("run-1", repo="convivy-orient", started_at=now, ended_at=now,
                        produced_at=now)
    _patch_sources(monkeypatch, roster=_roster_one_crew(), finished_runs=[run])
    html = cr.live_html(frozenset(), True)
    assert '<div class="cr-run cr-run-head">' in html
    assert "<span class=\"cr-run-when\">Started</span>" in html


def test_live_html_shows_no_runs_panel_for_a_crew_with_none_in_window(monkeypatch):
    _patch_sources(monkeypatch, roster=_roster_one_crew())
    html = cr.live_html(frozenset(), True)
    assert 'class="cr-runs"' not in html


def test_live_html_renders_an_in_flight_run_as_running(monkeypatch):
    now = _now_naive()
    live = lc.LiveRunRecord(run_id="run-live", agent="a", task="t", started_at=now,
                            repo="convivy-orient", worktree="/x", pid=1, parent_run=None,
                            holds=[])
    _patch_sources(monkeypatch, roster=_roster_one_crew(),
                   live_runs=_live_runs_result([live]))
    html = cr.live_html(frozenset(), True)
    assert "running" in html
    assert "in progress" in html  # the cost cell, honest about not being $0


def test_live_html_groups_the_panel_by_dispatching_crew(monkeypatch):
    """`rv["crew"]`'s group line uses the roster's own label when the
    dispatching crew is one of the viewer's visible rows, else the raw
    slug — `_roster_one_crew()` only carries "convivy-orient", so the
    dispatching crew "vivy" here falls back to its raw slug."""
    now = _now_naive()
    run = _finished_run("run-1", repo="convivy-orient", crew="vivy", started_at=now,
                        ended_at=now, produced_at=now)
    _patch_sources(monkeypatch, roster=_roster_one_crew(), finished_runs=[run])
    html = cr.live_html(frozenset(), True)
    assert "dispatched by vivy" in html


def _both_and_live_only(now):
    """A run in both the live register and the finished records
    ("run-both", task BOTH-TASK-MARKER), plus a live-only control
    ("run-live", task LIVE-ONLY-MARKER)."""
    finished = _finished_run("run-both", repo="convivy-orient", crew="convivy-orient",
                             started_at=now, ended_at=now, produced_at=now)
    both = lc.LiveRunRecord(run_id="run-both", agent="a", task="BOTH-TASK-MARKER",
                            started_at=now, repo="convivy-orient", worktree="/x", pid=1,
                            parent_run=None, holds=[])
    live_only = lc.LiveRunRecord(run_id="run-live", agent="a", task="LIVE-ONLY-MARKER",
                                 started_at=now, repo="convivy-orient", worktree="/y", pid=2,
                                 parent_run=None, holds=[])
    return finished, [both, live_only]


def test_live_bosun_state_omits_a_run_that_has_a_finished_record(monkeypatch):
    """`_visible_live_runs`'s `finished_ids` filter: the run in both stores
    is finished, so its live task text renders nowhere on /crews (the panel
    shows its finished row, which carries no task), while the live-only
    control still shows in the Live Bosun state list."""
    now = _now_naive()
    finished, live = _both_and_live_only(now)
    _patch_sources(monkeypatch, roster=_roster_one_crew(), finished_runs=[finished],
                   live_runs=_live_runs_result(live))
    html = cr.live_html(frozenset(), True)
    assert "BOTH-TASK-MARKER" not in html
    live_section = html.split("Live Bosun state", 1)[1]
    assert "LIVE-ONLY-MARKER" in live_section


def test_crews_runs_page_shows_a_run_in_both_stores_once(monkeypatch):
    """`runs_html`'s own dedup for /crews/runs: the run in both stores is
    one finished row, and the live-only control is one running row."""
    now = _now_naive()
    finished, live = _both_and_live_only(now)
    _patch_sources(monkeypatch, roster=_roster_one_crew(), finished_runs=[finished],
                   live_runs=_live_runs_result(live))
    html = cr.runs_html({"product": "convivy-orient"}, frozenset(), True)
    # The label comes from the crew-name override, which reads the registry,
    # so match the count alone.
    assert re.search(r"\b2 runs for ", html)
    assert "BOTH-TASK-MARKER" not in html
    assert html.count("LIVE-ONLY-MARKER") == 1


def test_dispatching_crew_slug_is_labelled_through_its_home_repo(tmp_path, monkeypatch):
    """A record's `crew` is a project slug ("bosun") while the roster keys
    the row by repo ("agent-platform"); the group line uses that row's
    label, not the raw slug."""
    _registry(tmp_path, monkeypatch, {
        "bosun": {"crew": "bosun", "lifecycle": "active", "repos": ["agent-platform"],
                  "home_dir": "<root>/agent-platform"}})
    now = _now_naive()
    run = _finished_run("run-1", repo="agent-platform", crew="bosun", started_at=now,
                        ended_at=now, produced_at=now)
    _patch_sources(monkeypatch, roster=_roster_one_crew("agent-platform", "Bosun Crew"),
                   finished_runs=[run])
    html = cr.live_html(frozenset({"bosun"}), True)
    assert "dispatched by Bosun Crew" in html
    assert "dispatched by bosun" not in html


def test_a_scoped_viewer_is_not_told_which_hidden_crew_dispatched_a_run(tmp_path, monkeypatch):
    """A run in a repo the viewer may see, dispatched by a crew outside
    their scope, names that crew only to a whole-fleet viewer: a scoped
    viewer sees "another crew", so the hidden crew's existence does not
    ride along on a visible row."""
    _registry(tmp_path, monkeypatch, {
        "alpha": {"crew": "alpha", "lifecycle": "active", "repos": ["alpha"],
                  "home_dir": "<root>/alpha"},
        "zzsecretcrew": {"crew": "zzsecretcrew", "lifecycle": "active",
                         "repos": ["zzsecretcrew"], "home_dir": "<root>/zzsecretcrew"}})
    now = _now_naive()
    run = _finished_run("run-1", product="alpha", repo="alpha", crew="zzsecretcrew",
                        started_at=now, ended_at=now, produced_at=now)
    _patch_sources(monkeypatch, roster=_roster_one_crew("alpha", "Alpha"),
                   finished_runs=[run])
    scoped = cr.live_html(frozenset({"alpha"}), False)
    assert "dispatched by another crew" in scoped
    assert "zzsecretcrew" not in scoped
    assert "dispatched by zzsecretcrew" in cr.live_html(frozenset({"alpha"}), True)


def test_live_html_names_dispatching_crew_not_recorded_for_a_pre_1107_run(monkeypatch):
    now = _now_naive()
    run = _finished_run("run-1", repo="convivy-orient", crew=None, started_at=None,
                        ended_at=None, duration_s=None, produced_at=now)
    _patch_sources(monkeypatch, roster=_roster_one_crew(), finished_runs=[run])
    html = cr.live_html(frozenset(), True)
    assert "dispatching crew not recorded" in html


def test_live_html_caps_the_panel_and_links_to_view_all(monkeypatch):
    now = _now_naive()
    runs = [_finished_run(f"run-{i:03d}", repo="convivy-orient",
                          started_at=now - dt.timedelta(minutes=i), ended_at=now,
                          produced_at=now - dt.timedelta(minutes=i))
            for i in range(cr.RUNS_PANEL_LIMIT + 3)]
    _patch_sources(monkeypatch, roster=_roster_one_crew(), finished_runs=runs)
    html = cr.live_html(frozenset(), True)
    assert "3 more in this window" in html
    assert "/crews/runs?product=convivy-orient" in html


def test_run_row_html_escapes_a_hostile_work_item():
    now = _now_naive()
    run = _finished_run("run-1", repo="convivy-orient", work_item='x"><script>alert(1)</script>',
                        started_at=now, ended_at=now, produced_at=now)
    rv = cr._finished_run_view(run)
    html = cr._run_row_html(rv)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


# --- runs_html: the custom-window click-through -----------------------------


def test_runs_html_with_no_product_asks_the_reader_to_pick_a_crew(monkeypatch):
    _patch_sources(monkeypatch, roster=_roster_one_crew())
    html = cr.runs_html({}, frozenset(), True)
    assert "Pick a crew" in html


def test_runs_html_with_an_unknown_product_also_asks_the_reader_to_pick_a_crew(monkeypatch):
    _patch_sources(monkeypatch, roster=_roster_one_crew())
    html = cr.runs_html({"product": "not-a-real-crew"}, frozenset(), True)
    assert "Pick a crew" in html


def test_runs_html_lists_a_crews_runs_over_the_default_window(monkeypatch):
    now = _now_naive()
    run = _finished_run("run-1", agent="orient-coder", purpose="a task",
                        repo="convivy-orient", started_at=now, ended_at=now, produced_at=now)
    _patch_sources(monkeypatch, roster=_roster_one_crew(), finished_runs=[run])
    html = cr.runs_html({"product": "convivy-orient"}, frozenset(), True)
    assert "orient-coder" in html
    assert "a task" in html


def test_runs_html_honors_an_explicit_custom_range(monkeypatch):
    old = dt.datetime(2026, 8, 1, 10, 0, 0)
    run = _finished_run("run-old", agent="orient-coder", purpose="archived task",
                        repo="convivy-orient", started_at=old, ended_at=old, produced_at=old)
    _patch_sources(monkeypatch, roster=_roster_one_crew(), finished_runs=[run])
    # Outside the default window, so it should be absent with no range given...
    assert "archived task" not in cr.runs_html({"product": "convivy-orient"}, frozenset(), True)
    # ...and present once the range covers it.
    html = cr.runs_html({"product": "convivy-orient", "from": "2026-08-01", "to": "2026-08-01"}, frozenset(), True)
    assert "archived task" in html


def test_runs_html_says_so_when_a_crew_has_no_runs_in_the_chosen_window(monkeypatch):
    # slug "convivy-orient" carries the ADR-0042 crew-name override
    # ("Orient"), so this is what the roster's own label resolves to
    # regardless of the fixture's own (unused) `label=` default.
    _patch_sources(monkeypatch, roster=_roster_one_crew())
    html = cr.runs_html({"product": "convivy-orient"}, frozenset(), True)
    assert "No runs for Orient in this window." in html


def _library_and_knowledge(tmp_path, monkeypatch):
    """The Library's home repo has a row and its `knowledge` repo has none,
    because roster discovery skips `knowledge`."""
    _registry(tmp_path, monkeypatch, {
        "library": {"crew": "library", "lifecycle": "active",
                    "repos": ["library", "knowledge"], "home_dir": "<root>/library"},
        "alpha": {"crew": "alpha", "lifecycle": "active", "repos": ["alpha"],
                  "home_dir": "<root>/alpha"}})


def test_a_run_in_a_repo_with_no_row_shows_on_its_owning_crews_row(tmp_path, monkeypatch):
    """E23: a run is never in neither list. On 2026-11-05 twenty runs in
    `knowledge` appeared on no /crews row."""
    _library_and_knowledge(tmp_path, monkeypatch)
    now = _now_naive()
    run = _finished_run("run-k", product="library", repo="knowledge", crew="library",
                        started_at=now, ended_at=now, produced_at=now)
    live = lc.LiveRunRecord(run_id="run-l", agent="a", task="t", started_at=now,
                            repo="knowledge", worktree="/x", pid=1, parent_run=None, holds=[])
    _patch_sources(monkeypatch, roster=_roster_one_crew("library", "Library"),
                   finished_runs=[run], live_runs=_live_runs_result([live]))
    html = cr.live_html(frozenset({"library"}), True)
    assert re.search(r"<summary>2 runs ", html)
    page = cr.runs_html({"product": "library"}, frozenset({"library"}), True)
    assert re.search(r"\b2 runs for ", page)


def test_runs_html_omits_a_live_run_started_after_the_window(monkeypatch):
    """Seen live 2026-11-06: two runs started that day counted on the page for
    2026-11-05. The control started before the window's end stays."""
    after = lc.LiveRunRecord(run_id="run-after", agent="a", task="AFTER-MARKER",
                             started_at=dt.datetime(2026, 11, 6, 9, 0), repo="convivy-orient",
                             worktree="/x", pid=1, parent_run=None, holds=[])
    during = lc.LiveRunRecord(run_id="run-during", agent="a", task="DURING-MARKER",
                              started_at=dt.datetime(2026, 11, 5, 23, 0), repo="convivy-orient",
                              worktree="/y", pid=2, parent_run=None, holds=[])
    _patch_sources(monkeypatch, roster=_roster_one_crew(),
                   live_runs=_live_runs_result([after, during]))
    page = cr.runs_html({"product": "convivy-orient", "from": "2026-11-05", "to": "2026-11-05"},
                        frozenset(), True)
    assert "AFTER-MARKER" not in page
    assert "DURING-MARKER" in page


def test_runs_html_asks_the_library_for_every_repo_of_the_row(tmp_path, monkeypatch):
    _library_and_knowledge(tmp_path, monkeypatch)
    seen = {}

    def _fake(since, until=None, *, repo=None):
        seen["repo"] = repo
        return []
    _patch_sources(monkeypatch, roster=_roster_one_crew("library", "Library"))
    monkeypatch.setattr(cr.library_client, "list_finished_runs", _fake)
    cr.runs_html({"product": "library"}, frozenset({"library"}), True)
    assert seen["repo"] == ["library", "knowledge"]


def test_a_sibling_repo_is_not_placed_on_a_row_the_viewer_cannot_see(tmp_path, monkeypatch):
    """A scoped viewer without the Library has no row for its home repo, so a
    `knowledge` run reaches no row they can see."""
    _library_and_knowledge(tmp_path, monkeypatch)
    now = _now_naive()
    run = _finished_run("run-k", product="library", repo="knowledge", crew="library",
                        started_at=now, ended_at=now, produced_at=now)
    _patch_sources(monkeypatch, roster=_roster_one_crew("alpha", "Alpha"), finished_runs=[run])
    html = cr.live_html(frozenset({"alpha"}), False)
    assert 'class="cr-runs"' not in html
    assert "knowledge" not in html


def test_an_unreadable_registry_places_no_sibling_repo(monkeypatch):
    def down():
        raise cr.crew_registry.RegistryUnavailable("no file")
    monkeypatch.setattr(cr.crew_registry, "units", down)
    assert cr._sibling_repo_rows({"library"}) == {}


def test_live_bosun_state_shows_a_utc_start_in_mst():
    """`library_client._iso` makes `started_at` naive UTC, and `orient_time.fmt`
    reads a naive value as MST unless told otherwise. Seen live 2026-11-06: a
    16:54Z start read "16:54 MST"."""
    run = lc.LiveRunRecord(run_id="run-x", agent="a", task="t",
                           started_at=dt.datetime(2026, 11, 6, 16, 54, 41),
                           repo="alpha", worktree="/x", pid=1, parent_run=None, holds=[])
    assert "2026-11-06 09:54 MST" in cr._live_run_line_html(run)


def test_runs_html_sends_repo_as_the_query_filter(monkeypatch):
    """`/crews/runs` narrows the Library read to one crew via `repo=`,
    rather than paging through every other crew's runs in the window."""
    seen = {}

    def _fake(since, until=None, *, repo=None):
        seen["repo"] = repo
        return []
    _patch_sources(monkeypatch, roster=_roster_one_crew())
    monkeypatch.setattr(cr.library_client, "list_finished_runs", _fake)
    cr.runs_html({"product": "convivy-orient"}, frozenset(), True)
    assert "convivy-orient" in seen["repo"]


# --- run history unavailable: the Library cannot be reached ----------------


def test_live_html_says_run_history_is_unavailable_when_the_library_raises(monkeypatch):
    _patch_sources(monkeypatch, roster=_roster_one_crew(), finished_runs_raises=True)
    html = cr.live_html(frozenset(), True)
    assert "Run history is unavailable: the Library could not be reached." in html
    assert 'class="cr-runs"' not in html


def test_runs_html_says_run_history_is_unavailable_when_the_library_raises(monkeypatch):
    _patch_sources(monkeypatch, roster=_roster_one_crew(), finished_runs_raises=True)
    html = cr.runs_html({"product": "convivy-orient"}, frozenset(), True)
    assert "Run history is unavailable: the Library could not be reached." in html


def test_live_html_renders_from_a_library_stub_with_no_run_directory_on_disk(
        tmp_path, monkeypatch):
    """E23's definition of done: the panel renders from a Library stub with
    no run directory present on disk, and nothing under the stubbed home
    directory is ever created or opened."""
    monkeypatch.setattr(pathlib.Path, "home", lambda: tmp_path)
    now = _now_naive()
    run = _finished_run("run-1", repo="convivy-orient", purpose="build", started_at=now,
                        ended_at=now, produced_at=now)
    _patch_sources(monkeypatch, roster=_roster_one_crew(), finished_runs=[run])
    html = cr.live_html(frozenset(), True)
    assert "build" in html
    assert list((tmp_path).glob("**/*")) == []


def test_runs_html_renders_from_a_library_stub_with_no_run_directory_on_disk(
        tmp_path, monkeypatch):
    monkeypatch.setattr(pathlib.Path, "home", lambda: tmp_path)
    now = _now_naive()
    run = _finished_run("run-1", repo="convivy-orient", purpose="build", started_at=now,
                        ended_at=now, produced_at=now)
    _patch_sources(monkeypatch, roster=_roster_one_crew(), finished_runs=[run])
    html = cr.runs_html({"product": "convivy-orient"}, frozenset(), True)
    assert "build" in html
    assert list((tmp_path).glob("**/*")) == []


# --- build_static: the static fallback must never carry real crew data ------


def test_build_static_seeds_an_empty_fallback_not_real_data(tmp_path, monkeypatch):
    """crews.html is served to ANY viewer's failed render, scoped or not
    (issue_01M2KVHTVFF4MAQF94M2SP6TZ0's own crews.html-shaped leak, closed
    further at E19·4, issue_01M35K5JQ7Z7MHYZGWRSB5F85M): a snapshot naming a
    real crew would leak to a scoped viewer."""
    roster = {"projects": [{"slug": "alpha", "label": "Alpha", "repo": "/x", "lanes": []}],
             "autonomous": []}
    _patch_sources(monkeypatch, roster=roster)
    monkeypatch.setattr(cr, "OUT", tmp_path)
    cr.build_static()
    html = (tmp_path / "crews.html").read_text(encoding="utf-8")
    assert "Alpha" not in html
    assert "Live view unavailable" in html


# --- live crew sessions from the Library's GET /sessions (CQ·89) -------------

_TWO_HOMES = {
    "alpha": {"crew": "alpha", "lifecycle": "active", "repos": ["alpha"],
              "home_dir": "<root>/alpha"},
    "delta": {"crew": "delta", "lifecycle": "active", "repos": ["delta"],
              "home_dir": "<root>/delta"},
}
_TWO_CREWS = {"projects": [
    {"slug": "alpha", "label": "Alpha", "repo": "/x", "lanes": []},
    {"slug": "delta", "label": "Delta", "repo": "/y", "lanes": []},
], "autonomous": []}


def _row_for(html, label):
    start = html.index(f">{label}<")
    return html[start:html.index('<div class="cr-group">', start)
                if '<div class="cr-group">' in html[start:] else len(html)]


def test_a_working_co_with_nothing_dispatched_shows_in_flight(tmp_path, monkeypatch):
    """CQ·89's reported case: a crew whose co was working with no run out
    showed nothing in its row."""
    _registry(tmp_path, monkeypatch, _TWO_HOMES)
    _patch_sources(monkeypatch, roster=_TWO_CREWS,
                   live_sessions=_live_sessions_result([_session(crew="alpha")]))
    html = cr.live_html(frozenset({"alpha", "delta"}), True)
    assert "co working" in _row_for(html, "Alpha")
    assert "co working" not in _row_for(html, "Delta")


@pytest.mark.parametrize("kw", [{"state": "waiting"}, {"alive": False}, {"alive": None}])
def test_only_an_alive_working_session_marks_in_flight(tmp_path, monkeypatch, kw):
    _registry(tmp_path, monkeypatch, _TWO_HOMES)
    _patch_sources(monkeypatch, roster=_TWO_CREWS,
                   live_sessions=_live_sessions_result([_session(crew="alpha", **kw)]))
    html = cr.live_html(frozenset({"alpha", "delta"}), True)
    assert "co working" not in _row_for(html, "Alpha")


def test_a_live_sessions_last_event_feeds_last_activity(tmp_path, monkeypatch):
    _registry(tmp_path, monkeypatch, _TWO_HOMES)
    _patch_sources(monkeypatch, roster=_TWO_CREWS, live_sessions=_live_sessions_result(
        [_session(crew="alpha", last_event_age=300.0)]))
    html = cr.live_html(frozenset({"alpha", "delta"}), True)
    assert ">5m<" in _row_for(html, "Alpha")


def test_sessions_unavailable_names_the_reason_and_never_reads_as_none(tmp_path, monkeypatch):
    _registry(tmp_path, monkeypatch, _TWO_HOMES)
    _patch_sources(monkeypatch, live_sessions=_live_sessions_result(
        available=False, reason="no run register is reachable"))
    html = cr.live_html(frozenset({"alpha", "delta"}), True)
    assert "Session state is unavailable right now — no run register is reachable." in html
    assert "No crew session is running right now." not in html


def test_the_working_on_line_is_bounded_collapsed_and_escaped(tmp_path, monkeypatch):
    _registry(tmp_path, monkeypatch, _TWO_HOMES)
    long_text = "<script>x</script>\n\n" + "word " * 100
    _patch_sources(monkeypatch, live_sessions=_live_sessions_result(
        [_session(crew="alpha", text=long_text)]))
    html = cr.live_html(frozenset({"alpha", "delta"}), True)
    doing = html[html.index('<span class="cr-sess-doing">'):]
    doing = doing[:doing.index("</span>")]
    shown = doing[len('<span class="cr-sess-doing">'):]
    # The page ships its own <script>, so the check is on the session's line.
    assert "<script>x" not in html
    assert "&lt;script&gt;x&lt;/script&gt; word" in shown
    assert len(shown.replace("&lt;", "<").replace("&gt;", ">")) <= cr.WORKING_ON_LIMIT
    assert shown.endswith("…")
    assert "\n" not in shown


def test_a_scoped_viewer_sees_no_working_on_text_and_no_other_crews_session(
        tmp_path, monkeypatch):
    """Constraint 1: the page cannot establish where a working-on line came
    from, so the text reaches only the whole-fleet view. An out-of-scope
    crew's session is absent outright."""
    _registry(tmp_path, monkeypatch, _TWO_HOMES)
    _patch_sources(monkeypatch, roster=_TWO_CREWS, live_sessions=_live_sessions_result([
        _session(session="co-alpha", crew="alpha", text="alpha private note"),
        _session(session="co-delta", crew="delta", text="delta note")]))
    html = cr.live_html(frozenset({"alpha"}), False)
    assert "co-alpha" in html
    assert "alpha private note" not in html
    assert "shown to the whole-fleet view only" in html
    assert "co-delta" not in html
    assert "delta note" not in html


def test_a_session_with_no_home_repo_is_dropped_for_a_scoped_viewer(tmp_path, monkeypatch):
    _registry(tmp_path, monkeypatch, {
        "alpha": {"crew": "alpha", "lifecycle": "active", "repos": ["alpha"]}})
    _patch_sources(monkeypatch, live_sessions=_live_sessions_result(
        [_session(session="co-alpha", crew="alpha")]))
    assert "co-alpha" not in cr.live_html(frozenset({"alpha"}), False)
    assert "co-alpha" in cr.live_html(frozenset({"alpha"}), True)


def test_the_page_no_longer_says_a_working_co_is_invisible(monkeypatch):
    _patch_sources(monkeypatch)
    html = cr.live_html(frozenset(), True)
    assert "does not appear" not in html
    assert "Crew sessions" in html


def test_roster_counts_keeps_a_crews_home_and_drops_its_other_repos(tmp_path, monkeypatch):
    """`www` has its own profile and so its own /engineering/roster row, but it
    is Orient's repo, and its runs roll up to Orient's row here."""
    _registry(tmp_path, monkeypatch, {
        "convivy-orient": {"display": "Orient", "home_dir": "/srv/convivy/convivy-orient",
                           "repos": ["convivy-orient", "www"]}})
    lane = [{"agents": [{"slug": "coder"}]}]
    monkeypatch.setattr(cr.roster_build, "load_roster", lambda: {
        "projects": [{"slug": "convivy-orient", "label": "Orient", "lanes": lane},
                     {"slug": "www", "label": "Www", "lanes": lane}],
        "autonomous": []})
    assert list(cr._roster_counts(frozenset(), True)) == ["convivy-orient"]


def test_a_black_box_crews_own_cost_cell_names_the_group(monkeypatch):
    """A black-box crew that still has a row of its own (`reporting:
    "black-box"` on a crew that is not `private`) has its runs summed into
    the group total, so its cell says so rather than reading "—" as if it
    never ran (CQ·213)."""
    monkeypatch.setattr(cr.project_build, "known_projects", lambda: set())
    row = cr._row("synthetic-ask", "Synthetic Ask", 1, None, None, None, black_box=True)
    assert "in the black-box total" in row
    plain = cr._row("synthetic-other", "Synthetic Other", 1, None, None, None)
    assert "in the black-box total" not in plain
