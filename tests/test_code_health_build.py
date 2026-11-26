"""Tests for code_health_build.py — the code-health dashboard's data layer.

The Library/git IO is impure (excluded); these pin the metric derivation,
where a wrong CI pass-rate or test count would mislead the dashboard. The
CI-run shape is the subtle one: products run CI on PR branches and produce
cancelled runs.
"""
import json
import re
import shutil
import subprocess
from datetime import datetime, timezone

import pytest

import code_health_build as ch
import design_system as ds
import library_client
import library_fake


def _ci_run(conclusion, status="completed", created_at=None):
    """A `library_client.CiWorkflowRun` fixture — `harvest()`'s own read
    shape since CQ·180 (replacing `gh run list --json conclusion,status,
    createdAt,event`, which the `_run` dict fixture below still stands in
    for at the `ci_health` layer, since that function is unchanged)."""
    return library_client.CiWorkflowRun(
        run_id=1, branch="main", head_sha="abc123", event="push",
        status=status, conclusion=conclusion, created_at=created_at, updated_at=created_at)


def _pr_state_row(**kw):
    base = dict(
        repo="convivy/epsilon", number=1, title="t", author="u", draft=False,
        head_sha="abc123", state="OPEN",
        produced_at=datetime(2026, 6, 17), ingested_at=datetime(2026, 6, 17),
        mergeable="clean", review_decision=None,
        created_at=datetime(2026, 6, 17), merged_at=None,
        ci_conclusion="success", ci_workflow="ci.yml",
        ci_run_url="https://github.com/convivy/epsilon/actions/runs/1",
        ci_captured=True, ci_last_captured_at=datetime(2026, 6, 17),
        ci_capture_stale=False,
    )
    base.update(kw)
    return library_client.PrStateRow(**base)


def _no_library_reads(monkeypatch):
    """Every repo's row reads nothing from the Library — the safe default
    for a test that only cares about one metric."""
    monkeypatch.setattr(library_client, "list_ci_workflow_runs", lambda **kw: [])
    monkeypatch.setattr(library_client, "list_pr_state", lambda **kw: [])
    monkeypatch.setattr(library_client, "list_pr_merged_counts", lambda **kw: [])
    monkeypatch.setattr(library_client, "list_coverage", lambda **kw: [])
    monkeypatch.setattr(ch, "reverts_recent", lambda p: 0)
    monkeypatch.setattr(ch, "count_tests", lambda p: 0)


# --- ci_health ---------------------------------------------------------------


def _run(concl, status="completed", date="2026-06-02T10:00:00Z"):
    return {"conclusion": concl, "status": status, "createdAt": date}


def test_ci_health_pass_rate_excludes_cancelled():
    runs = [
        _run("success", date="2026-06-02T12:00:00Z"),
        _run("failure", date="2026-06-02T11:00:00Z"),
        _run("success", date="2026-06-02T10:00:00Z"),
        _run("cancelled", date="2026-06-02T13:00:00Z"),  # superseded — not a failure
    ]
    h = ch.ci_health(runs)
    assert h["pass_rate"] == 2 / 3            # 2 success of 3 decisive (cancelled excluded)
    assert h["last"] == "success" and h["last_date"] == "2026-06-02"  # most recent DECISIVE


def test_ci_health_none_when_no_decisive_runs():
    h = ch.ci_health([_run("cancelled"), _run("skipped"), {"status": "in_progress"}])
    assert h == {"pass_rate": None, "last": None, "last_date": None}


def test_ci_health_empty():
    assert ch.ci_health([])["pass_rate"] is None


# --- harvest: all-branch vs main-only CI (ARCH-179) --------------------------


def test_harvest_emits_main_only_ci_alongside_all_branch(monkeypatch):
    """The bug this guards: a busy night of agent PRs failing→fixing→merging
    drags the all-branch `ci_pass_rate` below the alert floor while main is
    healthy. harvest() must emit a separate `ci_pass_rate_main`/`ci_last_main`
    from a `branch=["main"]` read, so the alert can gate on merged-code health.
    """
    now = datetime(2026, 6, 17, 12, 0, 0, tzinfo=timezone.utc)
    # all-branch: 2 of 4 decisive green (50%) — PR-branch iteration noise.
    all_branch = [_ci_run("failure", created_at=datetime(2026, 6, 17, 11, 0)),
                  _ci_run("failure", created_at=datetime(2026, 6, 17, 10, 30)),
                  _ci_run("success", created_at=datetime(2026, 6, 17, 10, 0)),
                  _ci_run("success", created_at=datetime(2026, 6, 17, 9, 0))]
    # main-only: both green — merged code is healthy.
    main_only = [_ci_run("success", created_at=datetime(2026, 6, 17, 8, 0)),
                 _ci_run("success", created_at=datetime(2026, 6, 16, 8, 0))]

    def _list_ci_workflow_runs(*, repo, branch=None, count=20):
        return main_only if branch else all_branch

    _no_library_reads(monkeypatch)
    monkeypatch.setattr(library_client, "list_ci_workflow_runs", _list_ci_workflow_runs)
    monkeypatch.setattr(ch, "_registry_repos", lambda: [("epsilon", "product")])

    row = ch.harvest(now)[0]
    assert row["ci_pass_rate"] == 0.5            # all-branch — dashboard, unchanged
    assert row["ci_pass_rate_main"] == 1.0       # main-only — the alert basis
    assert row["ci_last_main"] == "success"


# --- harvest: open PRs, merged counts and coverage from the Library (CQ·180) -


def test_harvest_open_prs_and_oldest_age_from_pr_state(monkeypatch):
    """`open_prs`/`oldest_open_days` come from `GET /signals/pr-state`
    (`closed_within_days=0`, OPEN rows only), not a merged-PR count."""
    now = datetime(2026, 6, 17, 12, 0, 0, tzinfo=timezone.utc)
    _no_library_reads(monkeypatch)
    monkeypatch.setattr(library_client, "list_pr_state", lambda **kw: [
        _pr_state_row(number=1, created_at=datetime(2026, 6, 10)),   # 7d
        _pr_state_row(number=2, created_at=datetime(2026, 5, 18)),   # 30d, oldest
    ])
    monkeypatch.setattr(ch, "_registry_repos", lambda: [("epsilon", "product")])

    row = ch.harvest(now)[0]
    assert row["open_prs"] == 2
    assert row["oldest_open_days"] == 30


def test_harvest_merged_recent_from_pr_merged_counts(monkeypatch):
    """`merged_recent` comes from `GET /signals/pr-merged-counts`, not from
    counting rows off `pr-state` — a repo's open-PR read and its merged
    count are two separate Library reads (CQ·180)."""
    now = datetime(2026, 6, 17, 12, 0, 0, tzinfo=timezone.utc)
    _no_library_reads(monkeypatch)
    monkeypatch.setattr(library_client, "list_pr_merged_counts", lambda **kw: [
        library_client.PrMergedCount(repo="convivy/epsilon", count=9),
        library_client.PrMergedCount(repo="convivy/other", count=100),
    ])
    monkeypatch.setattr(ch, "_registry_repos", lambda: [("epsilon", "product")])

    row = ch.harvest(now)[0]
    assert row["merged_recent"] == 9


def test_harvest_merged_recent_defaults_to_zero_when_absent(monkeypatch):
    """A repo absent from `pr-merged-counts` merged none in the window
    (`library_client.list_pr_merged_counts`'s own contract) — not `None`."""
    now = datetime(2026, 6, 17, 12, 0, 0, tzinfo=timezone.utc)
    _no_library_reads(monkeypatch)
    monkeypatch.setattr(ch, "_registry_repos", lambda: [("epsilon", "product")])
    row = ch.harvest(now)[0]
    assert row["merged_recent"] == 0


def test_harvest_coverage_divides_the_librarys_percent_by_100(monkeypatch):
    """The Library's `percent` is 0..100; this column stores a 0..1
    fraction, matching `fmtPct`'s own ×100 render."""
    now = datetime(2026, 6, 17, 12, 0, 0, tzinfo=timezone.utc)
    _no_library_reads(monkeypatch)
    monkeypatch.setattr(library_client, "list_coverage", lambda **kw: [
        library_client.CoverageRow(repo="convivy/epsilon", percent=92.69, source="main",
                                   workflow_run_id=1, head_sha="abc", branch="main",
                                   artifact_created_at=None, reason=None),
    ])
    monkeypatch.setattr(ch, "_registry_repos", lambda: [("epsilon", "product")])
    row = ch.harvest(now)[0]
    assert row["coverage"] == 0.9269


def test_harvest_coverage_null_with_no_qualifying_row(monkeypatch):
    """A repo with no coverage row at all (never opted in, or the route's
    own `percent: null` with a `reason`) harvests `coverage: None`, the same
    "not wired for this repo" state the page's own `cov-gap` marker renders —
    never a 0.0 that would read as a real, measured zero."""
    now = datetime(2026, 6, 17, 12, 0, 0, tzinfo=timezone.utc)
    _no_library_reads(monkeypatch)
    monkeypatch.setattr(library_client, "list_coverage", lambda **kw: [
        library_client.CoverageRow(repo="convivy/epsilon", percent=None, source=None,
                                   workflow_run_id=None, head_sha=None, branch=None,
                                   artifact_created_at=None, reason="no qualifying artifact"),
    ])
    monkeypatch.setattr(ch, "_registry_repos", lambda: [("epsilon", "product")])
    row = ch.harvest(now)[0]
    assert row["coverage"] is None


def test_harvest_coverage_null_when_the_repo_has_no_row(monkeypatch):
    now = datetime(2026, 6, 17, 12, 0, 0, tzinfo=timezone.utc)
    _no_library_reads(monkeypatch)
    monkeypatch.setattr(ch, "_registry_repos", lambda: [("epsilon", "product")])
    row = ch.harvest(now)[0]
    assert row["coverage"] is None


# --- count_reverts (ARCH-180) ------------------------------------------------


def test_count_reverts_matches_revert_subjects_only():
    """Real reverts are `git revert`'s subject `Revert "..."`. Prose lines that
    merely start with "reverts"/"Reverting" are NOT reverts — the old whole-message
    `git log --grep=^Revert` matched those body lines (every nonzero 2026-06-17
    count was such a false positive)."""
    subjects = [
        'Revert "agentctl: attribute reviews to the real model"',  # real revert
        "iterm: wire cmd-click file-open into the co-* DynamicProfiles",  # false: body said "reverts on a reset"
        "agentctl: attribute reviews to the real model, not Claude",       # false: body said "reverts to sonnet"
        "metric-alerts: threshold alerts on cost/quality + code-health",   # false: body said "reverts >= 2"
        "Reverting is sometimes necessary",  # prose, not a git revert subject
    ]
    assert ch.count_reverts(subjects) == 1


def test_count_reverts_empty():
    assert ch.count_reverts([]) == 0


# --- REPOS comes from the registry's own `code_health` arrays (CQ-171
# slice 5, the steward's registry-fields ruling) -----------------------------
#
# Live-registry-shaped fixture (own `repos`/`products` per unit, a
# `code_health` array naming which of a unit's own repos get a health row),
# since the live file doesn't carry `code_health` yet.
_CODE_HEALTH_REGISTRY = {
    "alpha": {"products": ["alpha"], "repos": ["alpha"], "code_health": ["alpha"]},
    "beta": {"products": ["beta"], "repos": ["beta"], "code_health": ["beta"]},
    "epsilon": {"products": ["epsilon"], "repos": ["epsilon"], "code_health": ["epsilon"]},
    "delta": {"products": ["delta"], "repos": ["delta", "delta-backend"],
                 "code_health": ["delta"]},
    "gamma": {"products": ["gamma"], "repos": ["gamma"], "code_health": ["gamma"]},
    "bosun": {"products": [], "repos": ["agent-platform"], "code_health": ["agent-platform"]},
    "library": {"products": [], "repos": ["library", "knowledge"], "code_health": ["knowledge"]},
    "convivy-orient": {"products": [], "repos": ["convivy-orient", "www"],
                       "code_health": ["convivy-orient"]},
    "lambda-kit": {"products": [], "repos": ["convivy-app-kit", "convivy-services"],
            "code_health": ["convivy-app-kit"]},
    "_products": {
        "alpha": {"display": "Alpha", "owner": "convivy"},
        "beta": {"display": "Beta", "owner": "convivy"},
        "epsilon": {"display": "Epsilon", "owner": "convivy"},
        "delta": {"display": "Delta", "owner": "convivy"},
        "gamma": {"display": "Gamma", "owner": "convivy"},
    },
}


def _set_code_health_registry(tmp_path, monkeypatch, registry):
    path = tmp_path / "projects.json"
    path.write_text(json.dumps(registry))
    monkeypatch.setenv("PROJECTS_JSON", str(path))


def test_registry_repos_is_exactly_todays_nine(tmp_path, monkeypatch):
    """The set of harvested repos is each unit's own `code_health` array —
    today's nine repos exactly, no more and no fewer."""
    _set_code_health_registry(tmp_path, monkeypatch, _CODE_HEALTH_REGISTRY)
    repos = {repo for repo, _ in ch._registry_repos()}
    assert repos == {"alpha", "beta", "epsilon", "delta", "agent-platform",
                     "knowledge", "convivy-orient", "gamma", "convivy-app-kit"}


def test_registry_repos_tags_gamma_as_product_not_internal(tmp_path, monkeypatch):
    """gamma links a product in `_products` (same as alpha/beta/
    epsilon/delta), so it is tagged "product" — the flip from the old
    literal's "internal" tag, since the registry draws no such distinction."""
    _set_code_health_registry(tmp_path, monkeypatch, _CODE_HEALTH_REGISTRY)
    kinds = dict(ch._registry_repos())
    assert kinds["gamma"] == "product"
    assert kinds["alpha"] == "product" and kinds["epsilon"] == "product"
    assert kinds["agent-platform"] == "internal"
    assert kinds["knowledge"] == "internal"
    assert kinds["convivy-orient"] == "internal"
    assert kinds["convivy-app-kit"] == "internal"


def test_registry_repos_comes_from_a_made_up_registry(tmp_path, monkeypatch):
    """No Convivy name: a made-up unit's own `code_health` array and
    `_products` map drive REPOS entirely from the fixture registry."""
    _set_code_health_registry(tmp_path, monkeypatch, {
        "beta-studio": {"products": ["beta-studio"], "repos": ["beta-app"],
                        "code_health": ["beta-app"]},
        "gamma-tools": {"products": [], "repos": ["gamma-cli"], "code_health": ["gamma-cli"]},
        "_products": {"beta-studio": {"display": "Beta Studio", "owner": "acme"}},
    })
    assert dict(ch._registry_repos()) == {"beta-app": "product", "gamma-cli": "internal"}


def test_registry_repos_is_empty_on_an_unreadable_registry(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECTS_JSON", str(tmp_path / "absent.json"))
    assert ch._registry_repos() == []


def test_registry_repos_drops_a_code_health_entry_outside_the_units_repos(tmp_path, monkeypatch):
    """A `code_health` entry naming a repo its own unit doesn't list under
    `repos` never reaches the harvest — only `crew_registry.code_health_repos`
    enforces this, but `_registry_repos` is the function `harvest` actually
    calls, so the gap has to be checked all the way through."""
    _set_code_health_registry(tmp_path, monkeypatch, {
        "beta-studio": {"products": [], "repos": ["beta-app"],
                        "code_health": ["beta-app", "not-betas-repo"]},
    })
    assert dict(ch._registry_repos()) == {"beta-app": "internal"}


# --- pr_metrics --------------------------------------------------------------


def test_pr_metrics_open_age_and_recent_merges():
    now = datetime(2026, 6, 2, tzinfo=timezone.utc)
    open_prs = [
        {"number": 1, "createdAt": "2026-05-30T00:00:00Z"},   # 3d
        {"number": 2, "createdAt": "2026-05-01T00:00:00Z"},   # 32d (oldest)
    ]
    merged = [
        {"number": 3, "mergedAt": "2026-05-20T00:00:00Z"},    # within 30d
        {"number": 4, "mergedAt": "2026-04-01T00:00:00Z"},    # outside 30d
    ]
    m = ch.pr_metrics(open_prs, merged, now)
    assert m["open"] == 2 and m["oldest_open_days"] == 32 and m["merged_recent"] == 1


def test_pr_metrics_empty():
    now = datetime(2026, 6, 2, tzinfo=timezone.utc)
    m = ch.pr_metrics([], [], now)
    assert m == {"open": 0, "oldest_open_days": None, "merged_recent": 0}


# --- threshold status (reused by alerts_build.py's /alerts evaluator) --------


def test_ci_status_thresholds():
    assert ch.ci_status(0.95) == "good"
    assert ch.ci_status(0.9) == "good"     # boundary is inclusive
    assert ch.ci_status(0.8) == "warn"
    assert ch.ci_status(0.7) == "warn"     # boundary is inclusive
    assert ch.ci_status(0.5) == "bad"
    assert ch.ci_status(None) is None


def test_oldest_pr_status_thresholds():
    assert ch.oldest_pr_status(3) == "good"
    assert ch.oldest_pr_status(7) == "good"    # boundary is inclusive on the good side
    assert ch.oldest_pr_status(8) == "warn"
    assert ch.oldest_pr_status(14) == "warn"   # boundary is inclusive on the warn side
    assert ch.oldest_pr_status(15) == "bad"
    assert ch.oldest_pr_status(None) is None


def test_reverts_status():
    assert ch.reverts_status(0) == "good"
    assert ch.reverts_status(1) == "bad"
    assert ch.reverts_status(None) is None


# --- count_tests (the heuristic that must skip worktrees) ---------------------


def test_count_tests_counts_def_test_and_skips_worktrees(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text(
        "def test_one():\n    pass\ndef test_two():\n    pass\n")
    (tmp_path / "mod_test.py").write_text("def test_three():\n    pass\n")
    (tmp_path / "helpers.py").write_text("def helper():\n    pass\n")  # not a test file
    # an agent worktree under .claude duplicates tests — must NOT be counted
    wt = tmp_path / ".claude" / "worktrees" / "x" / "tests"
    wt.mkdir(parents=True)
    (wt / "test_dupe.py").write_text("def test_dupe():\n    pass\ndef test_dupe2():\n    pass\n")
    assert ch.count_tests(tmp_path) == 3  # 2 + 1, the .claude copies excluded


def test_count_tests_none_for_missing_checkout(tmp_path):
    assert ch.count_tests(tmp_path / "does-not-exist") is None


# --- history accumulation (the trend data layer) -----------------------------


def _row(repo, **kw):
    base = {"repo": repo, "kind": "internal", "ci_pass_rate": 0.9, "ci_last": "success",
            "ci_last_date": "2026-06-02", "open_prs": 0, "oldest_open_days": None,
            "merged_recent": 6, "reverts_recent": 0, "test_count": 173, "coverage": None}
    base.update(kw)
    return base


def test_history_record_is_slim_and_carries_only_trend_metrics():
    rec = ch.history_record(_row("alpha", ci_pass_rate=0.8, test_count=42), "2026-06-02")
    assert rec["date"] == "2026-06-02" and rec["repo"] == "alpha"
    assert rec["ci_pass_rate"] == 0.8 and rec["test_count"] == 42
    assert set(rec) == {"date", "repo", *ch.TREND_METRICS}
    assert "ci_last" not in rec and "kind" not in rec   # non-trend fields dropped


def test_merge_history_appends_new_day():
    day1 = ch.merge_history([], [_row("alpha"), _row("beta")], "2026-06-01")
    day2 = ch.merge_history(day1, [_row("alpha"), _row("beta")], "2026-06-02")
    assert len(day2) == 4
    assert sorted({r["date"] for r in day2}) == ["2026-06-01", "2026-06-02"]


def test_merge_history_same_day_rerun_overwrites_not_duplicates():
    first = ch.merge_history([], [_row("alpha", test_count=10)], "2026-06-02")
    again = ch.merge_history(first, [_row("alpha", test_count=20)], "2026-06-02")
    assert len(again) == 1                       # idempotent — last run of the day wins
    assert again[0]["test_count"] == 20


def test_merge_history_sorted_by_date_then_repo():
    h = ch.merge_history(
        ch.merge_history([], [_row("alpha"), _row("agent-platform")], "2026-06-02"),
        [_row("beta")], "2026-06-01")
    assert [(r["date"], r["repo"]) for r in h] == [
        ("2026-06-01", "beta"),
        ("2026-06-02", "agent-platform"), ("2026-06-02", "alpha")]


# --- render ------------------------------------------------------------------


def test_render_self_contained(tmp_path):
    rows = [_row("agent-platform")]
    history = [ch.history_record(rows[0], "2026-06-01"),
               ch.history_record(rows[0], "2026-06-02")]
    html = ch.render(rows, history)
    assert "__DATA__" not in html and "__NREPOS__" not in html
    assert "__HISTORY__" not in html and "__NDAYS__" not in html
    assert "const ROWS = [" in html and "const HISTORY = [" in html
    assert "agent-platform" in html


def test_render_has_metric_tooltips():
    html = ch.render([_row("agent-platform")], [])
    # every metric label carries hover copy; spot-check the load-bearing claims
    for needle in ("const TIPS", 'data-tip="', "ci.yml", "def test_",
                   "coverage artifact", "health-history.jsonl"):
        assert needle in html, needle
    # the tooltip CSS ships inside the page (stays self-contained)
    assert ".tip::after" in html and "attr(data-tip)" in html


def test_coverage_dash_carries_its_meaning_at_the_point_of_use():
    """A "—" in the Cov% column previously explained itself only in a hover —
    the column-header tooltip and a per-cell `title` attribute, neither of
    which a reader scanning the table without hovering would ever see. The
    fix is a marker that's part of the cell's own text, plus a legend line
    that's on the page unconditionally, not behind a hover
    (issue_01M0TKX6DW2E1TXGN9QT6K61J5 comment 903)."""
    html = ch.render([_row("agent-platform")], [])
    assert 'class="cov-gap"' in html
    assert 'id="covLegend"' in html
    assert "Coverage CI step not wired for this repo" in html
    # the marker's visibility is driven by data at render time, not left to a hover
    assert 'document.getElementById("covLegend").hidden = !ROWS.some(r=>r.coverage==null);' in html


def test_coverage_dash_marker_scoped_to_the_null_branch():
    """The false-positive direction: rendering happens client-side (rows are
    serialized JSON, the fmt function is JS source shared by every row), so
    pytest can't observe a per-row DOM. What it CAN pin is that the marker
    sits only in the `v==null` branch of the ternary and the real-coverage
    branch renders through plain `fmtPct(v)` with no marker — asserting only
    that the marker string appears somewhere (as the test above does) would
    pass identically if it had leaked into the non-null branch too."""
    html = ch.render([_row("agent-platform")], [])
    assert ('fmt:v=>v==null?\'— <sup class="cov-gap" aria-hidden="true">'
            '&dagger;</sup>\':fmtPct(v)') in html


# --- freshness (owns the /health <-> /overview stalled agreement) -----------


def test_freshness_stalled_past_30h():
    fresh = ch.freshness("2020-01-01T00:00:00Z")
    assert fresh.stalled is True
    assert fresh.cadence == "daily (07:45 MST)"


def test_freshness_not_stalled_when_recent():
    import orient_time
    fresh = ch.freshness(orient_time.now().isoformat())
    assert fresh.stalled is False


def test_render_shows_stalled_banner_for_an_old_harvest():
    html = ch.render([_row("agent-platform")], [], fresh=ch.freshness("2020-01-01T00:00:00Z"))
    assert 'class="stalled-banner"' in html
    assert "agent-platform" in html  # the banner sits above the data, not instead of it


def test_render_no_stalled_banner_for_a_fresh_harvest():
    import orient_time
    html = ch.render([_row("agent-platform")], [], fresh=ch.freshness(orient_time.now().isoformat()))
    assert 'class="stalled-banner"' not in html


# --- deploy_fresh: the deploy-stall banner (CQ·196) --------------------------


def test_render_shows_deploy_stall_banner_when_stalled():
    fresh = ds.Freshness(text="stall began 2026-11-01 12:00 MST", stalled=True,
                         cadence="within 30 minutes of a merge to main", reason="r")
    html = ch.render([_row("agent-platform")], [], deploy_fresh=fresh)
    assert 'class="stalled-banner"' in html
    assert "agent-platform" in html  # the banner sits above the data, not instead of it


def test_render_no_deploy_stall_banner_when_clear():
    fresh = ds.Freshness(text="", stalled=False)
    html = ch.render([_row("agent-platform")], [], deploy_fresh=fresh)
    assert 'class="stalled-banner"' not in html


def test_render_omits_the_deploy_banner_entirely_when_not_passed():
    """Every existing caller of `render()` passes no `deploy_fresh` — this
    pins that the new parameter changes nothing for them."""
    html = ch.render([_row("agent-platform")], [])
    assert 'class="stalled-banner"' not in html


def test_live_html_shows_the_deploy_stall_banner(tmp_path, monkeypatch):
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({"_meta": {}, "bosun": {"repos": ["agent-platform"]}}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    library_fake.patch(monkeypatch)
    _seed_memory(repos=[_row("agent-platform")], history=[])
    monkeypatch.setattr(ch.deploy_stall, "freshness",
                        lambda: ds.Freshness(text="stalled", stalled=True,
                                             cadence="c", reason="r"))

    html = ch.live_html(frozenset({"bosun"}))

    assert 'class="stalled-banner"' in html


def test_nav_is_styled():
    """After migrating to ds.nav_component, the old topnav class is gone.
    The Atelier nav renders class="atelier-nav" with aria-current="page" on
    the Dashboards primary, and ds tokens (e.g. --brand) replace the old
    per-page --grad literal. Code Health left the Dashboards sub-strip in the
    2026-08-24 trim (the operator's pinned five: Overview/Spending/Velocity/Security/
    Alerts) — it keeps its route and full-tier gating, reachable through the
    grouped Overview index (nav-reshape spec §4), so it no longer has its own
    sub-strip link to assert on here."""
    html = ch.render([_row("agent-platform")], [])
    assert 'class="atelier-nav"' in html          # ds nav rendered
    assert 'href="/overview" aria-current="page"' in html  # Dashboards primary lit
    assert ">Code Health<" not in html             # trimmed from the sub-strip
    assert "--brand" in html                       # ds token present
    assert "topnav" not in html                    # old nav class absent
    assert "--grad" not in html or "var(--grad)" in html  # no old palette literal bare


# --- live_html scoping (E19·3, issue_01M35K5EAZD85FBYXEBQVRKVZV) ------------


def _seed_memory(*, asof="2026-06-02T00:00:00Z", repos=None, history=None):
    """Register one code-health memory in the shape `build()` writes —
    `library_fake.seed_signal`'s own `content` blob, read back by
    `_latest_record()` through `get_signal_blob`."""
    content = json.dumps({"snapshot": {"asof": asof, "repos": repos or []},
                          "history": history or []})
    return library_fake.seed_signal(
        id="sig_ch1", source=ch.MEMORY_SOURCE, kind=ch.MEMORY_KIND,
        actor="code-health-build", ingested_by="orient-agent",
        product=ch.MEMORY_PRODUCT, privacy_class="internal",
        content=content, meta={"generated_at": asof})


def test_live_html_scopes_rows_and_history_to_the_viewer(tmp_path, monkeypatch):
    """A viewer scoped to one of two projects sees only that project's repo
    row and trend history — the other repo never appears, in the embedded
    JSON or the trend table. A viewer holding both projects sees both. The
    repo `agent-platform` belongs to project `bosun`, as in the real
    registry, so a filter against the slug would drop it. Backed by a
    Library stub (`library_fake`), not the old files — `/health` renders the
    same rows from the stub as it did from `SNAPSHOT`/`HISTORY`."""
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({"_meta": {}, "alpha": {"repos": ["alpha"]},
                                    "bosun": {"repos": ["agent-platform"]}}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    library_fake.patch(monkeypatch)
    rows = [_row("alpha", test_count=10), _row("agent-platform", test_count=20)]
    history = [ch.history_record(_row("alpha", test_count=10), "2026-06-01"),
              ch.history_record(_row("agent-platform", test_count=20), "2026-06-01")]
    _seed_memory(repos=rows, history=history)

    scoped = ch.live_html(frozenset({"alpha"})).replace(" ", "")
    assert '"repo":"alpha"' in scoped
    assert '"repo":"agent-platform"' not in scoped

    bosun = ch.live_html(frozenset({"bosun"})).replace(" ", "")
    assert '"repo":"agent-platform"' in bosun
    assert '"repo":"alpha"' not in bosun

    both = ch.live_html(frozenset({"alpha", "bosun"})).replace(" ", "")
    assert '"repo":"alpha"' in both
    assert '"repo":"agent-platform"' in both


def test_live_html_request_path_never_opens_a_file(tmp_path, monkeypatch):
    """The request path reads the Library, never `HISTORY`. The constant is
    pointed at a path nothing has written — were `live_html()` to still open
    it, it would read nothing and the row below would never reach the page;
    reading it proves the render came from the Library stub instead."""
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({"_meta": {}, "bosun": {"repos": ["agent-platform"]}}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    monkeypatch.setattr(ch, "HISTORY", tmp_path / "does-not-exist" / "health-history.jsonl")
    library_fake.patch(monkeypatch)
    _seed_memory(repos=[_row("agent-platform", test_count=20)],
                history=[ch.history_record(_row("agent-platform", test_count=20), "2026-06-01")])

    html = ch.live_html(frozenset({"bosun"}))
    assert "agent-platform" in html


def test_build_writes_an_empty_static_fallback_naming_no_repo(tmp_path, monkeypatch):
    """server.py serves site/health.html to ANY viewer whose live render
    throws, before scope is known to this file at all — so the fallback
    `build()` writes must name no repo, even though `build()`'s harvest still
    sees both (the memory `live_html()` reads is unaffected)."""
    calls = []
    monkeypatch.setattr(ch, "OUT", tmp_path)
    monkeypatch.setattr(ch, "HISTORY", tmp_path / "health-history.jsonl")
    monkeypatch.setattr(ch, "harvest", lambda now: [_row("repo-alpha"), _row("repo-beta")])
    monkeypatch.setattr(library_client, "create_signal",
                        lambda **kw: calls.append(kw) or ("sig_ch1", False, None))

    ch.build()

    fallback = (tmp_path / "health.html").read_text()
    assert "repo-alpha" not in fallback and "repo-beta" not in fallback
    assert "Live view unavailable" in fallback
    repos = [r["repo"] for r in json.loads(calls[0]["content"])["snapshot"]["repos"]]
    assert repos == ["repo-alpha", "repo-beta"]  # the memory itself is unaffected


def test_build_writes_no_health_json(tmp_path, monkeypatch):
    """`bin/metric-alerts` reads the code-health memory (the Bosun's CQ·656),
    and nothing else reads `agent-runs/scorecard/health.json`, so `build()`
    must not write it anywhere. Every `Path.write_text` is recorded; the
    fallback page and the history file in the list are the positive control
    that the recorder sees `build()`'s writes at all."""
    import pathlib

    written = []
    real_write_text = pathlib.Path.write_text

    def _recording_write_text(self, *args, **kwargs):
        written.append(self)
        return real_write_text(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "write_text", _recording_write_text)
    monkeypatch.setattr(ch, "OUT", tmp_path)
    monkeypatch.setattr(ch, "HISTORY", tmp_path / "health-history.jsonl")
    monkeypatch.setattr(ch, "harvest", lambda now: [_row("repo-alpha")])
    monkeypatch.setattr(library_client, "create_signal", lambda **kw: ("sig_ch1", False, None))

    ch.build()

    names = {p.name for p in written}
    assert {"health.html", "health-history.jsonl"} <= names
    assert "health.json" not in names


# --- build() records a memory ---


def test_build_records_a_memory_with_the_snapshot_and_history(tmp_path, monkeypatch):
    """One memory per run: source/kind naming the report, `convivy-orient`,
    internal privacy, the agent credential (no `human_reserved`, no
    `acting_human`), a `content` blob holding the snapshot + history, and
    `meta` carrying the generated time — and the local history file each run
    merges into is still written."""
    calls = []

    def _fake_create_signal(**kwargs):
        calls.append(kwargs)
        return "sig_ch1", False, None

    monkeypatch.setattr(ch, "OUT", tmp_path)
    monkeypatch.setattr(ch, "HISTORY", tmp_path / "health-history.jsonl")
    monkeypatch.setattr(ch, "harvest", lambda now: [_row("repo-alpha")])
    monkeypatch.setattr(library_client, "create_signal", _fake_create_signal)

    ch.build()

    assert len(calls) == 1
    kw = calls[0]
    # The literal kind on purpose: bin/metric-alerts reads this kind too.
    assert kw["source"] == "code-health" and kw["kind"] == "code-health-report"
    assert kw["product"] == ch.MEMORY_PRODUCT
    assert kw["privacy_class"] == "internal"
    assert kw.get("acting_human") is None
    assert kw.get("human_reserved", False) is False
    data = json.loads(kw["content"])
    assert data["snapshot"]["repos"][0]["repo"] == "repo-alpha"
    assert data["history"][0]["repo"] == "repo-alpha"
    assert kw["meta"]["generated_at"]

    assert "repo-alpha" in (tmp_path / "health-history.jsonl").read_text()


def test_build_merges_into_the_history_file_when_no_memory_exists_yet(tmp_path, monkeypatch):
    """The first run after deploy has no memory to read. It must merge into the
    existing history file, or it would overwrite that file and record a memory
    holding one day of trend data."""
    calls = []

    def _fake_create_signal(**kwargs):
        calls.append(kwargs)
        return "sig_ch1", False, None

    history = tmp_path / "health-history.jsonl"
    old = {"date": "2020-01-01", "repo": "repo-alpha", "test_count": 7}
    history.write_text(json.dumps(old) + "\n")
    monkeypatch.setattr(ch, "OUT", tmp_path)
    monkeypatch.setattr(ch, "HISTORY", history)
    monkeypatch.setattr(ch, "harvest", lambda now: [_row("repo-alpha")])
    monkeypatch.setattr(library_client, "create_signal", _fake_create_signal)

    ch.build()

    assert "2020-01-01" in history.read_text()
    assert any(h["date"] == "2020-01-01" for h in json.loads(calls[0]["content"])["history"])


def test_build_fails_when_recording_the_memory_fails(tmp_path, monkeypatch):
    """A failed memory write must fail the job visibly — the same posture a
    failed Library read inside `harvest()` already has — never swallowed so
    the scheduled run reports success with nothing recorded."""
    monkeypatch.setattr(ch, "OUT", tmp_path)
    monkeypatch.setattr(ch, "HISTORY", tmp_path / "health-history.jsonl")
    monkeypatch.setattr(ch, "harvest", lambda now: [_row("repo-alpha")])

    def _boom(**kwargs):
        raise RuntimeError("Library unreachable")

    monkeypatch.setattr(library_client, "create_signal", _boom)

    with pytest.raises(RuntimeError, match="Library unreachable"):
        ch.build()


# --- a forged memory cannot inject markup into /health ------------------------
#
# Any holder of the agent credential can write the newest code-health memory, and
# the page's own script builds its tables with innerHTML. This runs that script in
# node, because a text assertion on the template would pass with one sink missed.

_HOSTILE = "<img src=x onerror=alert(1)>"


def _health_innerhtml_under_a_forged_memory():
    # `test_count` stays a number: `render()` sums it, so a string there raises in
    # Python and the page takes its fallback before any of this script runs.
    rows = [_row("alpha", kind=_HOSTILE, ci_last=_HOSTILE,
                 coverage=None, open_prs=_HOSTILE, oldest_open_days=_HOSTILE,
                 merged_recent=_HOSTILE, reverts_recent=_HOSTILE)]
    history = [{"repo": _HOSTILE, "date": f"2026-06-0{d}{_HOSTILE}", "test_count": 1}
               for d in (1, 2)]
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available to exercise the code health page JS")
    page = ch.render(rows, history)
    script = re.search(r"<script>\s*(const ROWS = .*?)</script>", page, re.S).group(1)
    stub = """
const els = {};
function el(key){ return els[key] = els[key] || {
  innerHTML: "", style: {}, dataset: {}, hidden: false,
  closest(){ return el("wrap"); }, setAttribute(){}, addEventListener(){} }; }
const document = {
  getElementById: el, querySelector: el, querySelectorAll(){ return []; } };
const _ds = { readUrlState(){ return {}; }, writeUrlState(){}, onUrlState(){} };
"""
    driver = """
const out = {};
state.view = "table"; draw(); out.table = els["#tbl tbody"].innerHTML;
out.cards = els["cards"].innerHTML; out.chips = els["kinds"].innerHTML;
state.view = "trends"; draw(); out.trends = els["trendwrap"].innerHTML;
console.log(JSON.stringify(out));
"""
    done = subprocess.run([node, "-e", stub + script + driver], capture_output=True,
                          text=True, timeout=10)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_a_forged_memory_reaches_no_sink_as_markup():
    html = _health_innerhtml_under_a_forged_memory()
    for sink, text in html.items():
        assert "<img" not in text, sink
    # The value still renders as text, so the assertion above is not passing on
    # an empty table.
    for sink in ("table", "chips", "trends"):
        assert "&lt;img" in html[sink], sink
    assert "&lt;img" in html["cards"]


def test_the_coverage_gap_marker_stays_markup():
    assert '<sup class="cov-gap"' in _health_innerhtml_under_a_forged_memory()["table"]
