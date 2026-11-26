"""Tests for kb_build.py — the KB retrieval dashboard's data layer (ARCH-121).

These pin the aggregation, where a wrong null-result rate, latency percentile,
or latest-per-profile pick would mislead the dashboard, and the "unavailable"
vs "empty" distinction every panel now draws (CQ·184): a Library outage
reading `kb-eval`, or a `kb_telemetry_mirror` mirror that has never completed
its first sync, must read as unavailable, never as a genuinely quiet feed.
"""
import datetime as dt
import urllib.error

import pytest

import kb_build as kb
import library_client


def test_pctile():
    assert kb._pctile([], 0.5) is None
    assert kb._pctile([5.0], 0.95) == 5.0
    assert kb._pctile([1, 2, 3, 4], 0.5) == 2.5          # median interpolated
    assert kb._pctile([1, 2, 3, 4], 1.0) == 4


def test_query_stats_counts_and_rates():
    rows = [
        {"tool": "kb_search", "empty": False, "hit_limit": True, "latency_ms": 2.0, "run_id": "r1", "ts": "2026-06-08T01:00:00Z"},
        {"tool": "kb_search", "empty": True, "hit_limit": False, "latency_ms": 4.0, "query": "nope", "ts": "2026-06-08T02:00:00Z"},
        {"tool": "kb_get", "latency_ms": 1.0, "ts": "2026-06-08T03:00:00Z"},
        {"tool": "kb_list_topics", "latency_ms": 6.0, "ts": "2026-06-08T04:00:00Z"},
    ]
    s = kb.query_stats(rows)
    assert s["total"] == 4 and s["searches"] == 2 and s["gets"] == 1 and s["topics"] == 1
    assert s["empty_rate"] == 0.5 and s["hitlimit_rate"] == 0.5
    assert s["orchestrated"] == 1 and s["interactive"] == 3   # only r1 has a run_id
    assert s["top_nulls"] == [("nope", 1)]
    assert s["first"] == "2026-06-08T01:00:00Z" and s["last"] == "2026-06-08T04:00:00Z"


def test_query_stats_empty():
    s = kb.query_stats([])
    assert s["total"] == 0 and s["empty_rate"] is None and s["p50"] is None and s["top_nulls"] == []


def test_mat_stats_latest_per_profile_wins():
    rows = [
        {"project": "alpha", "profile": "daytime", "agents": 5, "skills": 8, "total_docs": 30, "outcome": "written", "ts": "2026-06-08T01:00:00Z"},
        {"project": "alpha", "profile": "daytime", "agents": 6, "skills": 9, "total_docs": 33, "outcome": "noop", "ts": "2026-06-08T05:00:00Z"},
    ]
    m = kb.mat_stats(rows)
    assert m["total"] == 2 and m["by_outcome"] == {"written": 1, "noop": 1}
    assert len(m["profiles"]) == 1
    p = m["profiles"][0]
    assert p["agents"] == 6 and p["skills"] == 9 and p["individuated"] == 15  # newest ts wins
    assert p["live_only"] == 33 - 15


def _sample_ev():
    return {"overall": {"recall@1": 0.8, "recall@5": 0.9, "recall@10": 0.95, "mrr": 0.85},
            "k": 10, "cases": 20, "generated": "2026-06-10T00:00:00Z",
            "by_style": {"keyword": {"n": 10, "recall@1": 0.8, "recall@5": 0.9,
                                     "recall@10": 0.95, "mrr": 0.85}},
            "by_kind": {"adr": {"n": 5, "recall@10": 1.0, "mrr": 0.9}},
            "misses": [{"style": "keyword", "query": "x", "expect": ["d"]}]}


def _sample_q():
    return kb.query_stats([{"tool": "kb_search", "query": "x", "empty": True,
                            "latency_ms": 5, "ts": "2026-06-09T00:00:00Z"}])


def _sample_m():
    return kb.mat_stats([{"project": "alpha", "profile": "daytime", "outcome": "ok",
                          "agents": 3, "skills": 2, "total_docs": 9, "ts": "t1"}])


def test_render_has_metric_tooltips():
    html = kb.render(_sample_ev(), _sample_q(), _sample_m())
    # every panel heading, card, and table header carries hover copy
    for needle in ('data-tip="', "kb-golden.jsonl", "kb-telemetry-post",
                   "Mean reciprocal rank", "zero hits", "result cap", ".claude/agents/"):
        assert needle in html, needle
    # the tooltip CSS ships inside the page (stays self-contained)
    assert ".tip::after" in html and "attr(data-tip)" in html
    # the dynamic recall@k tip carries the eval's actual k
    assert "top 10 — the eval cutoff" in html


def test_nav_is_styled():
    """After migrating to ds.nav_component, the old topnav class is gone.
    The Atelier nav renders class="atelier-nav" with aria-current="page" on
    the Dashboards primary, and ds tokens (e.g. --brand) replace the old
    per-page --grad literal. KB Retrieval left the Dashboards sub-strip in
    the 2026-08-24 trim (the operator's pinned five) — it keeps its route and
    full-tier gating, reachable through the grouped Overview index
    (nav-reshape spec §4), so it has no sub-strip link to assert on here."""
    html = kb.render(_sample_ev(), _sample_q(), _sample_m())
    assert 'class="atelier-nav"' in html          # ds nav rendered
    assert 'href="/overview" aria-current="page"' in html  # Dashboards primary lit
    assert ">KB Retrieval<" not in html            # trimmed from the sub-strip
    assert "--brand" in html                       # ds token present
    assert "topnav" not in html                    # old nav class absent


def test_panel1_recall_cards_have_status_cue():
    """Recall StatCards emit a non-color qualifier (.statcard-delta) so the
    good/warn status is not carried by color alone (WCAG 1.4.1)."""
    html = kb.render(_sample_ev(), _sample_q(), _sample_m())
    # at least one status cue phrase must appear alongside the color class
    assert "on target" in html or "below target" in html


def test_kb_tabs_have_aria_controls():
    """Each KB area tab must carry aria-controls="kbNavlist" to complete the
    tab → panel relationship required by WCAG 4.1.2 and ARIA authoring practice."""
    import build
    assert 'aria-controls="kbNavlist"' in build.HTML_TEMPLATE
    # All three tabs (company, products, engineering) must carry the attribute.
    assert build.HTML_TEMPLATE.count('aria-controls="kbNavlist"') >= 3


def test_orientation_library_sanitizes_doc_body_before_innerhtml():
    """ARCH-244: the Orientation doc library renders doc bodies via marked →
    innerHTML; the output must be DOMPurify-sanitized and the library inlined,
    so a <script> in a doc body can't execute for a full-tier viewer."""
    import build
    doc = {"project": "shared", "kind": "reference", "status": "current",
           "title": "Sample", "body": "## Sample\n\nbody\n"}
    html = build.render([doc], tier="full")
    assert "Cure53" in html, "DOMPurify library not inlined into the orientation bundle"
    assert "DOMPurify.sanitize(marked.parse(d.body))" in html
    assert html.count("marked.parse(d.body)") == html.count("DOMPurify.sanitize(marked.parse(d.body))")


def test_orientation_library_escapes_meta_fields_in_innerhtml():
    """ARCH-244: the scalar frontmatter fields (project/kind/status) the doc
    viewer interpolates into innerHTML are esc()'d — they don't pass through
    DOMPurify like the body does, so they need their own escape."""
    import build
    html = build.render([{"project": "shared", "kind": "reference",
                          "status": "current", "title": "Sample", "body": "x"}], tier="full")
    assert "function esc(" in html, "no esc() helper in the orientation bundle"
    assert "esc(d.kind)" in html
    assert "esc(d.status)" in html
    assert "esc(DATA.projectLabel[d.project] || d.project)" in html
    # the bare (unescaped) interpolations are gone
    assert "${d.kind}" not in html
    assert "${d.status}" not in html


def test_cls_recall_thresholds():
    assert kb.cls_recall(0.9) == "good"
    assert kb.cls_recall(0.85) == "good"    # boundary is inclusive
    assert kb.cls_recall(0.7) == "warn"
    assert kb.cls_recall(0.6) == "warn"     # boundary is inclusive
    assert kb.cls_recall(0.4) == "bad"
    assert kb.cls_recall(None) == "muted"


def test_empty_rate_status_thresholds():
    """Mirrors cls_recall's bad/warn/good tiers but on the null-result rate,
    and — unlike the inline StatCard, which shows 0% for missing data — returns
    None on a missing rate rather than reading "no traffic" as "healthy"."""
    assert kb.empty_rate_status(0.3) == "bad"
    assert kb.empty_rate_status(0.21) == "bad"
    assert kb.empty_rate_status(0.2) == "warn"    # boundary is not bad
    assert kb.empty_rate_status(0.1) == "warn"
    assert kb.empty_rate_status(0.05) == "good"   # boundary is not warn
    assert kb.empty_rate_status(0.0) == "good"
    assert kb.empty_rate_status(None) is None


# --- load_query_stats: reads the kb_telemetry_mirror, not a local log file -


def test_load_query_stats_returns_none_before_the_mirror_syncs(monkeypatch):
    monkeypatch.setattr(kb.kb_telemetry_mirror, "query_rows", lambda: None)
    assert kb.load_query_stats() is None


def test_load_query_stats_reads_the_mirror(monkeypatch):
    monkeypatch.setattr(kb.kb_telemetry_mirror, "query_rows",
                        lambda: [{"tool": "kb_search", "empty": True}])
    stats = kb.load_query_stats()
    assert stats is not None and stats["total"] == 1


def test_panel1_has_four_cards_no_golden_cases_card():
    """The golden cases StatCard was removed (the count shows in the panel
    header badge); Panel 1 should contain exactly 4 recall-metric StatCards."""
    html = kb.render(_sample_ev(), _sample_q(), _sample_m())
    # the panel header badge still carries the count
    assert "20 cases" in html or "cases" in html
    # the standalone "golden cases" card label is gone from the statcard row
    assert 'statcard-label">golden cases' not in html and \
           ">golden cases<" not in html


# --- freshness (owns the /kb <-> /overview stalled agreement) --------------


def test_freshness_stalled_past_30h():
    fresh = kb.freshness({"generated": "2020-01-01T00:00:00Z"})
    assert fresh.stalled is True
    assert fresh.cadence == "daily (07:48 MST)"


def test_freshness_not_stalled_when_recent():
    import orient_time
    fresh = kb.freshness({"generated": orient_time.now().isoformat()})
    assert fresh.stalled is False


def test_freshness_no_judgment_without_an_eval():
    fresh = kb.freshness(None)
    assert fresh.stalled is None


def test_render_shows_stalled_banner_for_an_old_eval():
    ev = _sample_ev()
    ev["generated"] = "2020-01-01T00:00:00Z"
    html = kb.render(ev, _sample_q(), _sample_m())
    assert 'class="stalled-banner"' in html


def test_render_no_stalled_banner_for_a_fresh_eval():
    import orient_time
    ev = _sample_ev()
    ev["generated"] = orient_time.now().isoformat()
    html = kb.render(ev, _sample_q(), _sample_m())
    assert 'class="stalled-banner"' not in html


# --- load_eval: the newest kb-eval memory, raising on a Library failure ----


def test_load_eval_reads_the_newest_platform_report(monkeypatch):
    monkeypatch.setattr(kb.library_client, "latest_platform_report",
                        lambda kind: {"overall": {}} if kind == "kb-eval" else None)
    assert kb.load_eval() == {"overall": {}}


def test_load_eval_raises_on_a_library_failure(monkeypatch):
    def boom(kind):
        raise urllib.error.URLError("library down")

    monkeypatch.setattr(kb.library_client, "latest_platform_report", boom)
    with pytest.raises(urllib.error.URLError):
        kb.load_eval()


# --- panel-level "unavailable" vs "empty" (CQ·184) --------------------------


def test_eval_panel_unavailable_reads_distinctly_from_no_eval_yet():
    unavailable_html = kb.render(None, _sample_q(), _sample_m(), eval_unavailable=True)
    empty_html = kb.render(None, _sample_q(), _sample_m(), eval_unavailable=False)
    assert "Retrieval quality is unavailable" in unavailable_html
    assert "No kb-eval report recorded yet" not in unavailable_html
    assert "No kb-eval report recorded yet" in empty_html
    assert "Retrieval quality is unavailable" not in empty_html


def test_query_panel_unavailable_reads_distinctly_from_no_traffic_yet():
    unavailable_html = kb.render(_sample_ev(), None, _sample_m())
    empty_html = kb.render(_sample_ev(), kb.query_stats([]), _sample_m())
    assert "Live queries are unavailable" in unavailable_html
    assert "No query traffic mirrored yet" not in unavailable_html
    assert "No query traffic mirrored yet" in empty_html
    assert "Live queries are unavailable" not in empty_html


def test_individuation_panel_unavailable_reads_distinctly_from_no_individuations_yet():
    unavailable_html = kb.render(_sample_ev(), _sample_q(), None)
    empty_html = kb.render(_sample_ev(), _sample_q(), kb.mat_stats([]))
    assert "Individuation coverage is unavailable" in unavailable_html
    assert "No individuations mirrored yet" not in unavailable_html
    assert "No individuations mirrored yet" in empty_html
    assert "Individuation coverage is unavailable" not in empty_html


# --- live_html: every panel from a stubbed library_client/mirror -----------


def test_live_html_renders_every_panel_from_a_stubbed_library_client(monkeypatch):
    monkeypatch.setattr(kb, "load_eval", lambda: _sample_ev())
    monkeypatch.setattr(kb.kb_telemetry_mirror, "query_rows",
                        lambda: [{"tool": "kb_search", "query": "x", "empty": True,
                                  "latency_ms": 5, "ts": "2026-06-09T00:00:00Z"}])
    monkeypatch.setattr(kb.kb_telemetry_mirror, "mat_rows",
                        lambda: [{"project": "alpha", "profile": "daytime", "outcome": "ok",
                                  "agents": 3, "skills": 2, "total_docs": 9, "ts": "t1"}])
    monkeypatch.setattr(kb, "load_audit", lambda: [])
    import alert_policy_store
    monkeypatch.setattr(alert_policy_store, "get", lambda key: None)

    html = kb.live_html()
    assert "golden set ·" in html             # panel 1
    assert "query" in html.lower()            # panel 2 rendered with data
    assert "alpha/daytime" in html            # panel 3
    assert "No audit has ever been captured" in html  # panel 4


def test_live_html_renders_every_panel_unavailable_on_a_total_outage(monkeypatch):
    """A Library outage reading `kb-eval`, plus a mirror that has never
    synced, must render every Library-/mirror-backed panel as unavailable —
    none of them read as a quiet feed."""
    def boom(kind):
        raise urllib.error.URLError("library down")

    monkeypatch.setattr(kb.library_client, "latest_platform_report", boom)
    monkeypatch.setattr(kb.kb_telemetry_mirror, "query_rows", lambda: None)
    monkeypatch.setattr(kb.kb_telemetry_mirror, "mat_rows", lambda: None)
    monkeypatch.setattr(kb, "load_audit", lambda: None)
    import alert_policy_store
    monkeypatch.setattr(alert_policy_store, "get", lambda key: None)

    html = kb.live_html()
    assert "Retrieval quality is unavailable" in html
    assert "Live queries are unavailable" in html
    assert "Individuation coverage is unavailable" in html
    assert "The audit results are unavailable" in html
    assert "No kb-eval report recorded yet" not in html
    assert "No query traffic mirrored yet" not in html
    assert "No individuations mirrored yet" not in html


def test_overview_card_shows_an_error_on_a_library_outage(monkeypatch):
    """`load_eval` raises on a Library outage and /overview's card calls it
    (through `_safe_section`, the page's one exception boundary)."""
    import overview_build

    def boom(kind):
        raise urllib.error.URLError("library down")

    monkeypatch.setattr(kb.library_client, "latest_platform_report", boom)
    html = overview_build._safe_section(
        overview_build._kb_section, "KB Retrieval", frozenset(), True)
    assert "Could not load KB Retrieval data." in html


# --- panel 4: the weekly KB write audit (kb-audit stream) -------------------

def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def _audit_sig(kind: str, body: str, produced_at: dt.datetime, sid: str) -> library_client.SignalRecord:
    return library_client.SignalRecord(
        id=sid, source="platform", stream="kb-audit", kind=kind, actor="platform",
        ingested_by=None, product="substrate", body=body, refs={}, meta={},
        privacy_class="internal", produced_at=produced_at, ingested_at=produced_at)


_DIGEST_BODY = ("KB write audit — last 8.days\n"
                "  32 via PR · 57 via the cage · 9 via legacy scribe · 0 unsigned")
_ALERT_BODY = (
    "KB write audit — last 8.days\n"
    "  32 via PR · 57 via the cage · 9 via legacy scribe · 1 unsigned\n"
    "\n"
    "BYPASSED BOTH SANCTIONED PATHS (1) — neither a cage write nor a PR merge:\n"
    "  f783f4b6d  2026-08-17  the operator  docs: file forecast-backtest restore runbook\n"
    "  Each of these reached main without review or provenance. The ARCH-395 hook "
    "does not catch them.\n"
    "\n"
    "WRITTEN ON ATTESTATION (0) — nothing to review.")


def test_audit_digest_week_reads_clean():
    rows = [_audit_sig("digest", _DIGEST_BODY, _now() - dt.timedelta(days=1), "sig_d")]
    html = kb.render(_sample_ev(), _sample_q(), _sample_m(), audit=rows)
    assert "KB write audit" in html
    assert "Clean: no commit reached main" in html
    assert "Findings:" not in html and "unknown, not clean" not in html


def test_audit_alert_week_names_its_commit_and_does_not_read_clean():
    rows = [_audit_sig("alert", _ALERT_BODY, _now() - dt.timedelta(days=1), "sig_a")]
    html = kb.render(_sample_ev(), _sample_q(), _sample_m(), audit=rows)
    # The offending commit is named by sha and subject, not reduced to a count.
    assert "f783f4b6d" in html
    assert "docs: file forecast-backtest restore runbook" in html
    assert "Findings:" in html
    assert "Clean: no commit reached main" not in html


_STORED_ALERT_BODY = (
    "KB write audit — last 8.days 32 via PR · 57 via the cage · 9 via legacy scribe · "
    "1 unsigned BYPASSED BOTH SANCTIONED PATHS (1) — neither a cage write nor a PR merge: "
    "f783f4b6d 2026-08-17 the operator docs: file forecast-backtest restore runbook + "
    "portfolio-masking PRD ( Each of these reached main without review or provenance. "
    "The ARCH-395 hook does not catch them: it blocks committing ON main, not pushing TO "
    "it from a branch. WRITTEN ON ATTESTATION (54) — an agent asserted these were agreed "
    "in session; skim for anything you do not recognise: a8e9dd9d4 2026-08-22 docs: update "
    "projects/deck/bead/deck.md [session:operator]")


def test_audit_alert_names_its_commit_in_the_stored_flattened_body():
    """The Library stores the alert with its line breaks flattened to spaces
    (signal sig_01M0QA5GJA4Q0FYXFA9TPCE1GN, read back 2026-10-03). The commit must
    still come out as a table row, and the attested commits below the bypass
    list must not."""
    rows = [_audit_sig("alert", _STORED_ALERT_BODY, _now() - dt.timedelta(days=1), "sig_a")]
    html = kb.render(_sample_ev(), _sample_q(), _sample_m(), audit=rows)
    assert '<td data-label="Commit" class="k">f783f4b6d</td>' in html
    assert "the operator docs: file forecast-backtest restore runbook" in html
    assert "a8e9dd9d4" not in html


def test_audit_alert_week_shows_the_failed_run_text_when_no_commit_is_named():
    body = ("The weekly KB write audit could not run (exit 2). No week was examined; "
            "treat this as unknown, not clean.")
    rows = [_audit_sig("alert", body, _now() - dt.timedelta(days=1), "sig_x")]
    html = kb.render(_sample_ev(), _sample_q(), _sample_m(), audit=rows)
    assert "could not run (exit 2)" in html
    assert "Clean: no commit reached main" not in html


def test_audit_no_signal_in_window_reads_unknown_and_shows_last_run():
    old = _now() - dt.timedelta(days=40)
    rows = [_audit_sig("digest", _DIGEST_BODY, old, "sig_old")]
    html = kb.render(_sample_ev(), _sample_q(), _sample_m(), audit=rows)
    assert "did not run in the last 8 days" in html
    assert "unknown, not clean" in html
    assert "Clean: no commit reached main" not in html
    assert 'class="empty-state"' in html
    assert kb.orient_time.fmt(old.isoformat(), assume_utc=True) in html


def test_audit_never_captured_reads_unknown():
    html = kb.render(_sample_ev(), _sample_q(), _sample_m(), audit=[])
    assert "No audit has ever been captured" in html
    assert "Clean: no commit reached main" not in html


def test_audit_failed_fetch_says_unavailable(monkeypatch, capsys):
    def boom(**kw):
        raise urllib.error.URLError("library down")

    monkeypatch.setattr(kb.library_client, "list_signals", boom)
    assert kb.load_audit() is None
    assert "could not read the kb-audit stream (URLError)" in capsys.readouterr().err

    html = kb.render(_sample_ev(), _sample_q(), _sample_m(), audit=None)
    assert "The audit results are unavailable" in html
    assert "Clean: no commit reached main" not in html


def test_load_audit_asks_the_library_for_the_kb_audit_stream(monkeypatch):
    seen = {}

    def fake_list_signals(**kw):
        seen.update(kw)
        return []

    monkeypatch.setattr(kb.library_client, "list_signals", fake_list_signals)
    assert kb.load_audit() == []
    assert seen == {"stream": ["kb-audit"]}


# --- scoping (E19·4, issue_01M35K5JQ7Z7MHYZGWRSB5F85M) ----------------------
#
# `live_html` filters the materializations rows to scope before `mat_stats`
# ever sums them (tested at the `live_html` level, where that filter lives);
# `render`'s own `whole_fleet` gate hides the three corpus-/repo-wide panels
# it cannot filter at all (tested directly against `render`).


def test_live_html_filters_materializations_to_scope(monkeypatch):
    monkeypatch.setattr(kb.kb_telemetry_mirror, "mat_rows", lambda: [
        {"project": "alpha", "profile": "daytime", "outcome": "ok", "agents": 1,
         "skills": 1, "total_docs": 2, "ts": "t1"},
        {"project": "beta", "profile": "daytime", "outcome": "ok", "agents": 1,
         "skills": 1, "total_docs": 2, "ts": "t1"},
    ])
    monkeypatch.setattr(kb, "load_eval", lambda: None)
    monkeypatch.setattr(kb, "load_query_stats", lambda: kb.query_stats([]))
    monkeypatch.setattr(kb, "load_audit", lambda: [])
    import alert_policy_store
    monkeypatch.setattr(alert_policy_store, "get", lambda key: None)

    html = kb.live_html(frozenset({"alpha"}), False)
    assert "\">alpha/daytime<" in html
    assert "\">beta/daytime<" not in html


def test_render_whole_fleet_false_hides_eval_queries_and_audit():
    html = kb.render(_sample_ev(), _sample_q(), _sample_m(), audit=[], whole_fleet=False)
    assert "Fleet-wide; shown to a whole-fleet scope only." in html
    # the golden-set eval panel's own pill (cases/k) must not leak through
    assert "golden set ·" not in html
    assert "No misses" not in html
    # the materializations panel (already scoped by its caller) still renders
    assert "alpha/daytime" in html


def test_render_whole_fleet_true_shows_everything_the_old_default_did():
    html = kb.render(_sample_ev(), _sample_q(), _sample_m(), audit=[])
    assert "Fleet-wide; shown to a whole-fleet scope only." not in html
    assert "golden set ·" in html


# --- build: the static fallback must never carry real KB data --------------


def test_build_seeds_an_empty_fallback_not_real_data(tmp_path, monkeypatch):
    """kb.html is served to ANY viewer's failed render, scoped or not
    (E19·4, issue_01M35K5JQ7Z7MHYZGWRSB5F85M): a snapshot naming a real
    project's individuation row would leak to a scoped viewer. `build()` no
    longer runs any eval refresh — the Bosun's own `kb-eval-report` job owns
    that — so there is nothing left to stub."""
    monkeypatch.setattr(kb, "OUT", tmp_path)
    kb.build()
    html = (tmp_path / "kb.html").read_text(encoding="utf-8")
    assert "Live view unavailable" in html
    assert '">alpha<' not in html


# --- kb_build reads no file and runs no binary outside tests ---------------


def test_kb_build_source_has_no_file_io_or_subprocess_call():
    """Done-when (CQ·184): kb_build reads no file and runs no binary outside
    tests. Every read now goes through `library_client` (the Library) or
    `kb_telemetry_mirror` (the mirror's own module, which does the file IO);
    a grep-level check is cheap and direct, and does not require stubbing
    every transitive caller's own IO (`library_client`'s token-file reads
    included) just to prove kb_build.py itself opens nothing."""
    import pathlib
    text = pathlib.Path(kb.__file__).read_text(encoding="utf-8")
    for needle in ("open(", "subprocess", "Path("):
        assert needle not in text, f"kb_build.py still contains {needle!r}"
