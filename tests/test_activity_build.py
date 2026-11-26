"""Tests for activity_build.py — the /activity dashboard's freshness banner.

The session-list rendering itself has no dedicated test file (covered via
server tests); this pins the one thing added here: /activity discloses its
own feed's staleness the same way /overview's Activity card judges it
(issue_01M0TKX6DW2E1TXGN9QT6K61J5 comment 902).
"""
import datetime as dt
import json
import shutil
import subprocess

import pytest

import activity_build as ab
import library_fake


def _snap(generated_at, count=3):
    return {"generated_at": generated_at, "session_count": count, "sessions": []}


def test_freshness_stalled_past_2h():
    fresh = ab.freshness(_snap("2020-01-01T00:00:00Z"))
    assert fresh.stalled is True
    assert fresh.cadence == "every 15 minutes"


def test_freshness_not_stalled_when_recent():
    import orient_time
    fresh = ab.freshness(_snap(orient_time.now().isoformat()))
    assert fresh.stalled is False


def test_render_shows_stalled_banner_for_an_old_snapshot():
    html = ab._render(_snap("2020-01-01T00:00:00Z"))
    assert 'class="stalled-banner"' in html


def test_render_no_stalled_banner_for_a_fresh_snapshot():
    import orient_time
    html = ab._render(_snap(orient_time.now().isoformat()))
    assert 'class="stalled-banner"' not in html


# --- the workers-only cost caveat (comment 903: hover-only isn't visible enough) ---


def test_render_has_a_visible_cost_caveat_container():
    """The "workers only" marker on a row was previously a tooltip, findable
    only by hovering. A reader who never hovers must still learn that a
    session's own main-loop cost isn't captured and that the totals above
    undercount it — so the page needs a container that isn't gated behind
    `title=`."""
    html = ab._render(_snap("2026-08-26T00:00:00Z"))
    assert 'id="costCaveat"' in html
    assert "main_loop_captured" in html
    assert "execution-layer" in html or "Keel" in html


def test_cost_caveat_keys_off_the_data_rather_than_always_showing():
    """An always-visible caveat would be as misleading as the hover-only one
    was quiet — it must show only when the current window actually has a
    workers-only row, and hide otherwise."""
    html = ab._render(_snap("2026-08-26T00:00:00Z"))
    assert 'caveat.style.display = "none"' in html
    assert 'caveat.style.display = ""' in html


# --- per-node outcome class (agent-platform#568: three healthy exit_status
# values, not one) --------------------------------------------------------
# These run the embedded client-side subTable() for real in node, rather
# than grepping ab._render()'s output for a string that a Python-side change
# could produce either way — the logic under test is entirely inside the
# JS, so a string-only assertion could pass against unrelated text.


def _run_activity_js(driver_js, nodes):
    """Execute activity_build's _SCRIPT for real in node against a minimal
    DOM stub, then run `driver_js` against it, and return the JSON object it
    prints. Skips (not fails) when node is absent, matching
    test_velocity_build.py's _run_velocity_js."""
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not available to exercise the activity page JS")
    snap = {
        "generated_at": "2026-09-01T00:10:00Z",
        "session_count": 1,
        "sessions": [{
            "started_at": "2026-09-01T00:00:00Z",
            "ended_at": "2026-09-01T00:10:00Z",
            "origin": "dispatched",
            "product": "orient",
            "agent": "co",
            "label": "test session",
            "total_usd": 1.0,
            "duration_s": 600,
            "worker_count": len(nodes),
            "main_loop_captured": True,
            "nodes": nodes,
        }],
    }
    dom_stub = """
function makeEl(id) {
  return {
    id, _html: '', value: '', dataset: {}, style: {}, onchange: null,
    get innerHTML(){ return this._html; },
    set innerHTML(v){ this._html = v; },
    querySelectorAll(){ return []; },
    querySelector(){ return null; },
    setAttribute(){},
    addEventListener(){},
  };
}
const elements = {};
function el(id) { if (!elements[id]) elements[id] = makeEl(id); return elements[id]; }
global.document = {
  getElementById(id) { return el(id); },
  querySelector(sel) {
    if (sel === "#tbl thead") return el("tblThead");
    if (sel === "#tbl tbody") return el("tblTbody");
    return null;
  },
  querySelectorAll(){ return []; },
};
global.window = { _ds: { readUrlState: () => ({}), writeUrlState: () => {}, onUrlState: () => {} } };
"""
    script = (
        ab._SCRIPT.replace("__DATA__", json.dumps(snap))
        .removeprefix("<script>")
        .removesuffix("</script>")
    )
    full = f"'use strict';\n{dom_stub}\n{script}\n{driver_js}\n"
    r = subprocess.run([node_bin, "-e", full], capture_output=True, text=True, timeout=10)
    assert r.returncode == 0, f"activity page JS harness failed:\n{r.stderr}"
    return json.loads(r.stdout.strip().splitlines()[-1])


def _node(exit_status):
    return {
        "exit_status": exit_status, "started_at": "2026-09-01T00:05:00Z",
        "agent": "orient-coder", "label": "a worker", "model": "claude-sonnet-5",
        "duration_s": 60, "usd": 0.5, "turns": 3, "depth": 0, "prs_opened": [],
    }


_HEALTHY_STATUSES = ["completed", "committed_not_pushed", "committed_local_only", "superseded"]
_ATTENTION_STATUSES = ["primary_mutated"]
_FAILED_STATUSES = ["errored", "killed", "budget_refused", "capacity_refused"]
_STATUSES = _HEALTHY_STATUSES + _ATTENTION_STATUSES + _FAILED_STATUSES + ["running"]


def _sub_table_html(statuses):
    result = _run_activity_js(
        r"""console.log(JSON.stringify({ html: subTable(SNAP.sessions[0].nodes) }));""",
        [_node(s) for s in statuses],
    )
    return result["html"]


def _sub_table_classes():
    return _sub_table_html(_STATUSES)


def test_healthy_exit_statuses_render_ok():
    """All ten of VALID_EXIT_STATUSES (agent-platform telemetry.py) are
    covered by name below; these four are the healthy class."""
    html = _sub_table_classes()
    assert '<span class="ok">completed</span>' in html
    assert '<span class="ok">committed, not pushed</span>' in html
    assert '<span class="ok">committed, no remote</span>' in html
    assert '<span class="ok">superseded</span>' in html


def test_primary_mutated_renders_attention_not_healthy_or_failed():
    html = _sub_table_classes()
    assert '<span class="warn">primary checkout changed</span>' in html


def test_running_stays_muted_and_failures_render_bad_with_readable_labels():
    html = _sub_table_classes()
    assert '<span class="muted">running</span>' in html
    assert '<span class="bad">errored</span>' in html
    assert '<span class="bad">killed</span>' in html
    assert '<span class="bad">budget refused</span>' in html
    assert '<span class="bad">capacity refused</span>' in html


def test_unknown_exit_status_renders_bad_with_the_raw_escaped_name():
    html = _sub_table_html(["some_future_status"])
    assert '<span class="bad">some_future_status</span>' in html


def test_toString_exit_status_does_not_match_through_the_prototype_chain():
    """A status literally named `toString` must not resolve through
    Object.prototype.toString and render as a false healthy/attention/failed
    match — every *_EXIT_LABELS lookup must check an own property
    (Object.hasOwn, or a Map, or Object.create(null)), not a bare truthy
    `dict[status]` read."""
    html = _sub_table_html(["toString"])
    assert '<span class="bad">toString</span>' in html
    assert '<span class="ok">' not in html
    assert '<span class="warn">' not in html
    assert "[native code]" not in html
    assert "function" not in html


def test_committed_not_pushed_used_to_render_bad_before_the_fix():
    """Plant the old two-branch behaviour (only `completed` is healthy) and
    confirm it would have rendered committed_not_pushed as `bad`, so this
    test would have caught the original defect."""
    html = _run_activity_js(
        r"""
const oldStyleOc = n =>
  n.exit_status === "completed" ? '<span class="ok">completed</span>'
  : (n.exit_status === "running" ? '<span class="muted">running</span>'
  : '<span class="bad">' + esc(n.exit_status) + '</span>');
console.log(JSON.stringify({ html: oldStyleOc({exit_status: "committed_not_pushed"}) }));
""",
        [_node("completed")],
    )
    assert html["html"] == '<span class="bad">committed_not_pushed</span>'


# --- the Library, not a file (issue_01M6DZKVJTMB9EDTQZYX284DDV) ------------
#
# agent-activity-report now records a session-activity summary (no `nodes`,
# a `has_worker_tree` bool instead) and, separately, one `activity-session-tree`
# memory per session each time its tree changes. These tests seed both
# through `library_fake`, standing in for the Library over the wire.


def _session_row(session_id, *, product="orient", has_worker_tree=False, **extra):
    row = {"session_id": session_id, "product": product,
          "started_at": "2026-09-01T00:00:00Z", "ended_at": "2026-09-01T00:10:00Z",
          "origin": "dispatched", "agent": "co", "label": f"session {session_id}",
          "total_usd": 1.0, "duration_s": 600, "worker_count": 0,
          "main_loop_captured": True, "has_worker_tree": has_worker_tree}
    row.update(extra)
    return row


def _seed_summary(*, generated_at="2026-09-01T00:10:00Z", sessions=None, id="sig_act_summary"):
    """Register one `activity-sessions-summary` memory in the shape
    agent-platform's producer writes — `library_fake.seed_signal`'s own
    `content` blob, read back by `ab._load_snapshot` through `get_signal_blob`."""
    sessions = sessions if sessions is not None else []
    content = json.dumps({"generated_at": generated_at, "session_count": len(sessions),
                          "window_days": 7, "sessions": sessions})
    return library_fake.seed_signal(
        id=id, source="agent-activity-report", kind=ab.SUMMARY_KIND,
        actor="agent-activity-report", ingested_by="bosun-agent",
        product=ab.MEMORY_PRODUCT, privacy_class="internal", content=content)


def _seed_tree(*, session_id, nodes, id, ingested_at=None):
    """Register one `activity-session-tree` memory naming `session_id`."""
    return library_fake.seed_signal(
        id=id, source="agent-activity-report", kind=ab.TREE_KIND,
        actor="agent-activity-report", ingested_by="bosun-agent",
        product=ab.MEMORY_PRODUCT, privacy_class="internal",
        meta={"session_id": session_id, "tree_sha256": "x"},
        content=json.dumps(nodes), ingested_at=ingested_at)


def test_live_html_renders_sessions_from_the_library_summary(monkeypatch):
    """`/activity` renders the same rows from a Library stub as it used to
    read from the file."""
    library_fake.patch(monkeypatch)
    _seed_summary(sessions=[_session_row("s-1")])
    html = ab.live_html(frozenset(), True).replace(" ", "")
    assert '"session_id":"s-1"' in html


def test_live_html_scopes_sessions_to_the_viewers_projects(monkeypatch):
    """E19·4, issue_01M35K5JQ7Z7MHYZGWRSB5F85M: a viewer scoped to one
    project never sees a session whose product is outside it, in the
    embedded JSON — backed by the Library stub, not a file."""
    library_fake.patch(monkeypatch)
    monkeypatch.setattr(ab.crew_registry, "repos_in_scope",
                        lambda scope: frozenset({"in-scope-repo"}))
    _seed_summary(sessions=[_session_row("s-0", product="in-scope-repo"),
                           _session_row("s-1", product="out-of-scope-repo")])
    html = ab.live_html(frozenset({"x"}), False).replace(" ", "")
    assert '"session_id":"s-0"' in html
    assert '"session_id":"s-1"' not in html


def test_live_html_renders_unavailable_on_a_library_outage(monkeypatch):
    """A Library outage renders the distinct "unavailable" page rather than
    the empty-table state, which would read as no sessions logged."""
    import urllib.error

    def _raise(**kwargs):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(ab.library_client, "list_signals", _raise)
    html = ab.live_html()
    assert "unavailable" in html.lower()
    assert 'id="tbl"' not in html
    assert "No sessions match" not in html


def test_session_nodes_fetches_the_newest_tree_for_a_known_session(monkeypatch):
    """Every version of a session's tree is kept as its own memory; the walk
    must land on the newest one."""
    library_fake.patch(monkeypatch)
    _seed_summary(sessions=[_session_row("s-1", has_worker_tree=True)])
    _seed_tree(session_id="s-1", nodes=[{"agent": "old"}], id="sig_tree_old",
              ingested_at=dt.datetime(2026, 9, 1, 0, 0, 0))
    _seed_tree(session_id="s-1", nodes=[{"agent": "new"}], id="sig_tree_new",
              ingested_at=dt.datetime(2026, 9, 1, 1, 0, 0))
    assert ab.session_nodes("s-1") == [{"agent": "new"}]


def test_session_nodes_answers_none_for_an_unknown_id(monkeypatch):
    library_fake.patch(monkeypatch)
    _seed_summary(sessions=[_session_row("s-1", has_worker_tree=True)])
    assert ab.session_nodes("nope") is None
    assert ab.session_nodes("") is None


def test_session_nodes_skips_the_tree_read_when_has_worker_tree_is_false(monkeypatch):
    """Step 2 of the spec: a session the summary marks with no worker tree
    answers `[]` with no further Library read at all."""
    library_fake.patch(monkeypatch)
    _seed_summary(sessions=[_session_row("s-1", has_worker_tree=False)])
    calls = []

    def _spy(**kwargs):
        calls.append(kwargs)
        return iter(())

    monkeypatch.setattr(ab.library_client, "iter_signals", _spy)
    assert ab.session_nodes("s-1") == []
    assert calls == []


def test_session_nodes_answers_an_out_of_scope_session_like_an_unknown_id_and_reads_no_tree(
        monkeypatch):
    """E19·4, issue_01M35K5JQ7Z7MHYZGWRSB5F85M: a session whose product the
    registry lists under no project in the viewer's scope must answer
    byte-identically to an unknown id, never a distinguishable refusal — and
    the scope check must run BEFORE any tree memory is read, for either."""
    library_fake.patch(monkeypatch)
    monkeypatch.setattr(ab.crew_registry, "repos_in_scope",
                        lambda scope: frozenset({"in-scope-repo"}))
    _seed_summary(sessions=[_session_row("s-0", product="in-scope-repo", has_worker_tree=True),
                           _session_row("s-1", product="out-of-scope-repo", has_worker_tree=True)])
    tree_calls = []

    def _spy(session_id):
        tree_calls.append(session_id)
        return None

    monkeypatch.setattr(ab, "_find_session_tree", _spy)

    unknown = ab.session_nodes("nope", frozenset({"x"}), False)
    out_of_scope = ab.session_nodes("s-1", frozenset({"x"}), False)
    assert unknown is None
    assert out_of_scope is None
    assert tree_calls == []  # no tree memory walked, and so no tree blob requested, for either

    in_scope = ab.session_nodes("s-0", frozenset({"x"}), False)
    assert in_scope is not None


def test_expanding_a_row_fetches_its_tree_once_and_renders_it():
    """Runs the page's own loadNodes against a stub fetch: the first open
    asks /activity/nodes for that session, renders the answer, and a second
    open reuses it without asking again."""
    result = _run_activity_js(r"""
const calls = [];
global.fetch = (url) => { calls.push(url); return Promise.resolve({ ok: true,
  json: () => Promise.resolve({ nodes: [{ exit_status: "completed", agent: "fetched-agent",
    started_at: "2026-09-01T00:05:00Z", depth: 0, prs_opened: [] }] }) }); };
const s = { session_id: "a b/c" };
const inner = { innerHTML: "" };
loadNodes(s, inner);
setTimeout(() => { const first = inner.innerHTML; loadNodes(s, inner);
  console.log(JSON.stringify({ calls, first, second: inner.innerHTML })); }, 20);
""", [])
    assert result["calls"] == ["/activity/nodes?id=a%20b%2Fc"]
    assert "fetched-agent" in result["first"]
    assert result["second"] == result["first"]


def test_a_failed_fetch_says_so_in_the_row():
    result = _run_activity_js(r"""
global.fetch = () => Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({}) });
const inner = { innerHTML: "" };
loadNodes({ session_id: "x" }, inner);
setTimeout(() => console.log(JSON.stringify({ html: inner.innerHTML })), 20);
""", [])
    assert "load workers" in result["html"] and "HTTP 404" in result["html"]


# --- build: the static fallback must never carry real session data --------


def test_build_seeds_an_empty_fallback_not_real_data(tmp_path, monkeypatch):
    """activity.html is served to ANY viewer's failed render, scoped or not
    (E19·4, issue_01M35K5JQ7Z7MHYZGWRSB5F85M): the static fallback must never
    carry a real session, so `build()` must not read the Library at all —
    unlike `live_html`, it writes the deliberately-empty shape every time."""
    def _fail(**kwargs):
        raise AssertionError("build() must not read the Library")

    monkeypatch.setattr(ab.library_client, "list_signals", _fail)
    out = tmp_path / "out"
    import paths
    monkeypatch.setattr(paths, "STATE_ROOT", out)
    monkeypatch.setattr(ab, "STATE_ROOT", out)
    ab.build()
    html = (out / "site" / "activity.html").read_text(encoding="utf-8")
    assert "REAL-REPO" not in html
    assert "REAL-SESSION-LABEL" not in html
