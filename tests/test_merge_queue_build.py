"""Tests for the merge-queue index (/engineering/merge-queue, ARCH-359 step 3).

The Library read (CQ·180, replacing a `gh` fetch) is pure I/O, so these test
the pure layer — the CI classification, the classify grouping, the reason
line — and the render (cleared-first ordering, XSS-escaping, empty state,
the unavailable state) against a monkeypatched `library_client.list_pr_state`.
No real Library call runs.
"""
from __future__ import annotations

import datetime as dt
import urllib.error

import library_client
import merge_queue_build as m


def _row(**kw):
    """A `library_client.PrStateRow`, cleared by default (CI success, not a
    draft, mergeable clean) — every test overrides only the fields its own
    case cares about."""
    base = dict(
        repo="convivy/alpha", number=1, title="t", author="u", draft=False,
        head_sha="abc1234567", state="OPEN",
        produced_at=dt.datetime(2026, 7, 17), ingested_at=dt.datetime(2026, 7, 17),
        mergeable="clean", review_decision=None,
        created_at=dt.datetime(2026, 7, 17), merged_at=None,
        ci_conclusion="success", ci_workflow="ci.yml",
        ci_run_url="https://github.com/convivy/alpha/actions/runs/1",
        ci_captured=True, ci_last_captured_at=dt.datetime(2026, 7, 17),
        ci_capture_stale=False,
    )
    base.update(kw)
    return library_client.PrStateRow(**base)


def _record(role, verdict="APPROVE", reviewed_ref="abc1234567", auth="run-verified"):
    return library_client.ReviewRecord(
        id=f"rec-{role}", repo_identity="github:convivy/alpha", pr=1,
        reviewed_ref=reviewed_ref, role=role, run_id="run-1", verdict=verdict,
        findings=[], prose="", auth=auth, auth_reason=None,
        created_at=None, updated_at=None)


def _approved(reviewed_ref="abc1234567"):
    """Both required roles, newest-first, APPROVE at `reviewed_ref` —
    the default clearing state a `_row()` fixture needs to read `cleared`."""
    return [_record("reviewer", reviewed_ref=reviewed_ref),
            _record("security-reviewer", reviewed_ref=reviewed_ref)]


# --- _ci_status: the four rendered states, from ci_conclusion/ci_captured/
# ci_capture_stale rather than the old statusCheckRollup scan (CQ·180) -------


def test_ci_status_passing_on_a_success_conclusion():
    assert m._ci_status(_row(ci_conclusion="success")) == "passing"


def test_ci_status_passing_on_neutral_or_skipped_too():
    assert m._ci_status(_row(ci_conclusion="neutral")) == "passing"
    assert m._ci_status(_row(ci_conclusion="skipped")) == "passing"


def test_ci_status_failing_on_a_failure_conclusion():
    assert m._ci_status(_row(ci_conclusion="failure")) == "failing"


def test_ci_status_failing_on_every_other_failing_conclusion():
    for concl in ("cancelled", "timed_out", "action_required", "startup_failure"):
        assert m._ci_status(_row(ci_conclusion=concl)) == "failing", concl


def test_ci_status_pending_when_captured_and_not_stale_with_no_conclusion():
    # checks simply haven't finished yet — capture is live, nothing to report
    assert m._ci_status(_row(ci_conclusion=None, ci_captured=True, ci_capture_stale=False)) == "pending"


def test_ci_status_none_when_never_captured():
    assert m._ci_status(_row(ci_conclusion=None, ci_captured=False, ci_capture_stale=False)) == "none"


def test_ci_status_none_when_capture_has_gone_stale():
    # ci_conclusion is null AND capture has recorded nothing since this head
    # appeared — distinct from "checks haven't finished" (pending above)
    assert m._ci_status(_row(ci_conclusion=None, ci_captured=True, ci_capture_stale=True)) == "none"


def test_ci_status_conclusion_is_case_insensitive():
    assert m._ci_status(_row(ci_conclusion="SUCCESS")) == "passing"
    assert m._ci_status(_row(ci_conclusion="FAILURE")) == "failing"


# --- classify ------------------------------------------------------------- -


def test_classify_cleared_is_ci_green_no_conflict_not_draft_and_both_roles_approved():
    r = m._classify(_row(), _approved())
    assert r["cleared"] and r["group"] == "cleared"


def test_classify_cleared_ignores_review_decision():
    # our reviews are posted through `agentctl review-post` into review
    # records, never a GitHub review, so the GitHub `review_decision` field
    # (which the Library never serves today, CQ·180 comment 6490) plays no
    # part in `cleared` either way
    r = m._classify(_row(review_decision="REVIEW_REQUIRED"), _approved())
    assert r["cleared"]


def test_classify_blocked_on_failing_ci():
    r = m._classify(_row(ci_conclusion="failure"), _approved())
    assert not r["cleared"] and r["group"] == "blocked"


def test_classify_blocked_on_dirty_mergeable():
    r = m._classify(_row(mergeable="dirty"), _approved())
    assert r["group"] == "blocked" and r["conflicting"]


def test_classify_blocked_mergeable_state_is_not_a_conflict():
    """CQ·180's own mapping decision: "blocked" is REST's normal answer on
    every convivy repo, since rulesets reserve main for the operator, and
    must not read as a merge conflict the way GraphQL's old CONFLICTING did."""
    r = m._classify(_row(mergeable="blocked"), _approved())
    assert not r["conflicting"]
    assert r["cleared"] and r["group"] == "cleared"


def test_classify_null_mergeable_is_not_a_conflict():
    r = m._classify(_row(mergeable=None), _approved())
    assert not r["conflicting"]
    assert r["cleared"]


def test_classify_draft_group():
    r = m._classify(_row(draft=True), _approved())
    assert r["group"] == "draft" and not r["cleared"]


def test_classify_in_cycle_on_pending_ci():
    r = m._classify(_row(ci_conclusion=None, ci_captured=True, ci_capture_stale=False), _approved())
    assert r["group"] == "in-cycle"


def test_classify_url_is_built_from_repo_and_number():
    r = m._classify(_row(repo="convivy/widget", number=42), _approved())
    assert r["url"] == "https://github.com/convivy/widget/pull/42"


def test_classify_repo_is_the_bare_name():
    r = m._classify(_row(repo="convivy/widget"), _approved())
    assert r["repo"] == "widget"


def test_classify_updated_at_prefers_produced_at_then_ingested_at():
    r = m._classify(_row(produced_at=dt.datetime(2026, 7, 17), ingested_at=dt.datetime(2026, 7, 10)), _approved())
    assert r["updated_at"] == dt.datetime(2026, 7, 17)
    r = m._classify(_row(produced_at=None, ingested_at=dt.datetime(2026, 7, 10)), _approved())
    assert r["updated_at"] == dt.datetime(2026, 7, 10)


# --- review clearance (2026-11-16, convivy/agent-platform PR 1233) ---------
#
# Every case below must fail on `main`: `_classify` there takes no
# `review_records` argument at all and clears on CI/conflict/draft alone.


def test_classify_cleared_requires_both_roles_approved_at_head():
    r = m._classify(_row(), _approved())
    assert r["cleared"]
    assert m._reason(r) == "CI green · no conflicts · approved"


def test_classify_not_cleared_when_either_role_requested_changes():
    records = [_record("reviewer", verdict="REQUEST_CHANGES"), _record("security-reviewer")]
    r = m._classify(_row(), records)
    assert not r["cleared"]
    assert r["group"] == "in-cycle"
    assert m._reason(r) == "CI green · changes requested"


def test_classify_reads_review_stale_when_approval_is_at_an_older_commit():
    records = _approved(reviewed_ref="old9999999")
    r = m._classify(_row(head_sha="new0000000"), records)
    assert not r["cleared"]
    assert m._reason(r) == "CI green · review is stale"


def test_classify_reads_awaiting_review_with_no_records():
    r = m._classify(_row(), [])
    assert not r["cleared"]
    assert m._reason(r) == "CI green · awaiting review"


def test_classify_reads_awaiting_review_when_one_role_never_posted():
    r = m._classify(_row(), [_record("reviewer")])
    assert not r["cleared"]
    assert m._reason(r) == "CI green · awaiting review"


def test_classify_not_cleared_when_review_records_read_failed():
    """`None` (the read itself failed) must never be read as "nobody has
    reviewed yet" and clear nothing by omission."""
    r = m._classify(_row(), None)
    assert not r["cleared"]
    assert r["review"] == "unavailable"
    assert m._reason(r) == "review status unavailable"


def test_classify_review_wording_only_added_when_review_is_the_sole_blocker():
    """A draft or a conflicting PR already has its own reason; a failed or
    pending review adds nothing to it."""
    r = m._classify(_row(draft=True), [])
    assert m._reason(r) == "CI green · draft"
    r = m._classify(_row(mergeable="dirty"), [])
    assert m._reason(r) == "CI green · merge conflict"


# --- _fetch_open_prs: reads the Library, only OPEN rows --------------------


def test_fetch_open_prs_asks_for_open_rows_only(monkeypatch):
    seen = {}

    def _list_pr_state(**kw):
        seen.update(kw)
        return []

    monkeypatch.setattr(library_client, "list_pr_state", _list_pr_state)
    m._cache = None
    m._fetch_open_prs(force=True)
    assert seen["closed_within_days"] == 0


def test_fetch_sorts_most_recent_activity_first(monkeypatch):
    # most-recent at top (the operator 2026-07-17), regardless of
    # cleared/blocked status
    rows = [
        _row(number=1, title="OLD-ACTIVITY", produced_at=dt.datetime(2026, 7, 10)),
        _row(number=2, title="NEW-ACTIVITY", produced_at=dt.datetime(2026, 7, 17),
             ci_conclusion="failure"),  # blocked but most recent
        _row(number=3, title="MID-ACTIVITY", produced_at=dt.datetime(2026, 7, 14)),
    ]
    monkeypatch.setattr(library_client, "list_pr_state", lambda **kw: rows)
    monkeypatch.setattr(library_client, "list_review_records", lambda *a, **kw: _approved())
    m._cache = None
    out = m._fetch_open_prs(force=True)
    titles = [r["title"] for r in out]
    assert titles == ["NEW-ACTIVITY", "MID-ACTIVITY", "OLD-ACTIVITY"]


def test_fetch_open_prs_reads_review_records_once_per_pr(monkeypatch):
    """One `list_review_records` call per open PR, inside the cached fetch —
    never per render (2026-11-16)."""
    rows = [_row(number=1, repo="convivy/alpha"), _row(number=2, repo="convivy/beta")]
    calls = []

    def _list_review_records(repo_identity, pr):
        calls.append((repo_identity, pr))
        return _approved()

    monkeypatch.setattr(library_client, "list_pr_state", lambda **kw: rows)
    monkeypatch.setattr(library_client, "list_review_records", _list_review_records)
    m._cache = None
    m._fetch_open_prs(force=True)
    assert sorted(calls) == [("github:convivy/alpha", 1), ("github:convivy/beta", 2)]
    m._fetch_open_prs()  # warm cache — must not re-read
    assert len(calls) == 2


def test_fetch_open_prs_not_cleared_when_a_records_read_fails(monkeypatch):
    rows = [_row(number=1)]

    def _raise(*a, **kw):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(library_client, "list_pr_state", lambda **kw: rows)
    monkeypatch.setattr(library_client, "list_review_records", _raise)
    m._cache = None
    out = m._fetch_open_prs(force=True)
    assert not out[0]["cleared"]
    assert out[0]["review"] == "unavailable"


# --- render ------------------------------------------------------------------


def _rows(monkeypatch, rows):
    monkeypatch.setattr(m, "_fetch_open_prs",
                        lambda force=False: [m._classify(r, _approved(r.head_sha)) for r in rows])


def test_row_shows_opened_and_updated_dates_in_mst(monkeypatch):
    """Dates render in MST (America/Phoenix, fixed UTC-7), not the UTC the
    Library stores (naive-UTC, `library_client._iso`'s own convention).

    These inputs are midnight UTC, which is 17:00 the PREVIOUS day in MST —
    so the correct render is Jul 9 / Jul 16.
    """
    _rows(monkeypatch, [_row(created_at=dt.datetime(2026, 7, 10, 0, 0, 0),
                            produced_at=dt.datetime(2026, 7, 17, 0, 0, 0))])
    html = m.live_html()
    assert "opened Jul 9" in html and "updated Jul 16" in html


def test_row_dates_unchanged_when_utc_and_mst_share_a_day(monkeypatch):
    """The other direction: a mid-day UTC timestamp is the same calendar day
    in MST, and must not be shifted."""
    _rows(monkeypatch, [_row(created_at=dt.datetime(2026, 7, 10, 18, 0, 0),
                            produced_at=dt.datetime(2026, 7, 17, 18, 0, 0))])
    html = m.live_html()
    assert "opened Jul 10" in html and "updated Jul 17" in html


def test_render_escapes_title_and_author(monkeypatch):
    _rows(monkeypatch, [_row(title="<script>alert(1)</script>", author="<b>x</b>")])
    html = m.live_html()
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html and "&lt;b&gt;x&lt;/b&gt;" in html


def test_render_url_is_always_a_safe_github_link(monkeypatch):
    """The PR url is synthesized from `repo`/`number` (CQ·180), never taken
    off a GitHub payload, so there is no longer a field here an untrusted
    source could set to a `javascript:` URL the way the old `gh`-sourced
    `url` field could in principle have carried one."""
    _rows(monkeypatch, [_row(repo="convivy/alpha", number=7)])
    html = m.live_html()
    assert 'href="https://github.com/convivy/alpha/pull/7"' in html


def test_empty_state(monkeypatch):
    monkeypatch.setattr(m, "_fetch_open_prs", lambda force=False: [])
    assert "queue is clear" in m.live_html().lower()


def test_live_html_renders_unavailable_on_a_library_outage(monkeypatch):
    """A Library outage must read distinctly from "nothing open" (CQ·180,
    E23): the old `_gh` helper swallowed every failure into an empty list,
    which read exactly like a clear queue."""
    def _raise(**kw):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(library_client, "list_pr_state", _raise)
    m._cache = None
    html = m.live_html()
    assert "unavailable" in html.lower()
    assert "queue is clear" not in html.lower()
    assert "No open pull requests" not in html


def test_route_registered_full_tier():
    """/engineering/merge-queue moved out of `_full_only_routes()` into
    `server.SCOPED_ROUTES` (E19·4, issue_01M35K5JQ7Z7MHYZGWRSB5F85M): that
    dispatcher calls its renderer with no arguments, and this page now needs
    the viewer's scope. `tests/test_server.py`'s
    `_MOVED_OUT_OF_FULL_ONLY_ROUTES` carries the full-tier/nav/contractor-leak
    coverage this move must not lose."""
    import server
    assert "/engineering/merge-queue" in server.SCOPED_ROUTES
    assert "/engineering/merge-queue" not in server._full_only_routes()


def test_nav_places_merge_queue_in_engineering():
    import design_system as ds
    html = ds.nav_component("/engineering/merge-queue", "full")
    assert 'href="/engineering/merge-queue"' in html


# --- build_static: the static fallback must never carry real PR data -------


def test_build_static_seeds_an_empty_fallback_not_real_data(tmp_path, monkeypatch):
    """engineering-merge-queue.html is served to ANY viewer's failed render,
    scoped or not (E19·4, issue_01M35K5JQ7Z7MHYZGWRSB5F85M): a snapshot
    naming a real PR would leak to a scoped viewer. `build_static` never
    reads the Library at all, so the cached rows a running server might hold
    never reach this file."""
    monkeypatch.setattr(m, "SITE", tmp_path)
    m.build_static()
    html = (tmp_path / "engineering-merge-queue.html").read_text(encoding="utf-8")
    assert "Live view unavailable" in html


def test_ref_matches_rejects_a_prefix_shorter_than_seven_characters():
    """The merge gate's rule (review_protocol._sha_match): a short ref must
    not match a head it merely begins (reviewer, PR #456 round 1)."""
    head = "abc1234def5678"
    assert not m._ref_matches("abc123", head)
    assert not m._ref_matches("a", head)
    assert m._ref_matches("abc1234", head)
    assert m._ref_matches(head, "abc1234")
    assert not m._ref_matches("", head)
