"""Tests for the per-project page (/projects/<name>, epic
issue_01M0AK8CM3ADKDTG8PM6GRCP8H, item 5).

The GitHub fetch is pure I/O — the Library's pr-state route (CQ·180,
replacing `gh`, via `merge_queue_build._classify`/`library_client.
list_pr_state`) for PRs — so these test the pure layer — merged-PR
mapping/sorting, the bead lookup — and the render (escaping, empty states,
unknown-project None, the unavailable states) against monkeypatched
fetches. No real Library call or subprocess runs; the bead lookup goes
through `library_client` (issue_01M1MWSCCJP7THRV8YG1KDZ2YE), seeded via
`tests/library_fake.py` rather than a real KB index.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import re
import types
import urllib.error

import pytest

import library_client
import library_fake
import merge_queue_build as mq
import project_build as p


def _pr_row(**kw):
    """A `library_client.PrStateRow` fixture — see `test_merge_queue_build.
    _row`, the same default shape, duplicated here rather than imported so
    this test file does not take on a cross-test-module import for one
    fixture."""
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


def _approved_records(reviewed_ref="abc1234567"):
    """Both required roles, APPROVE at `reviewed_ref` — see
    `test_merge_queue_build._approved`, duplicated here for the same reason
    `_pr_row` is."""
    return [library_client.ReviewRecord(
                id=f"rec-{role}", repo_identity="github:convivy/alpha", pr=1,
                reviewed_ref=reviewed_ref, role=role, run_id="run-1", verdict="APPROVE",
                findings=[], prose="", auth="run-verified", auth_reason=None,
                created_at=None, updated_at=None)
            for role in ("reviewer", "security-reviewer")]


# --- known projects / eligibility (CQ·197) --------------------------------


def _unit(**kw):
    """An eligible unit's default fields — active, "convivy", not private —
    with any override applied, for a test that only cares about ONE field."""
    base = {"lifecycle": "active", "entity": "convivy"}
    base.update(kw)
    return base


def test_known_projects_holds_an_eligible_units_slug_and_repos(tmp_path, monkeypatch):
    """A registered repo of an eligible unit resolves (CQ·189's own concern,
    carried into the unit-keyed design: a declared repo must not 404)."""
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({
        "one": _unit(repos=["repo-outside-the-kb-lists", "second-repo"])}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    known = p.known_projects()
    assert {"one", "repo-outside-the-kb-lists", "second-repo"} <= known


def test_known_projects_excludes_an_archived_units_repo(tmp_path, monkeypatch):
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({
        "retired": _unit(lifecycle="archived", repos=["retired-repo"])}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    known = p.known_projects()
    assert "retired" not in known and "retired-repo" not in known


def test_known_projects_excludes_a_private_units_repo(tmp_path, monkeypatch):
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({
        "secret": _unit(private=True, repos=["secret-repo"])}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    known = p.known_projects()
    assert "secret" not in known and "secret-repo" not in known


def test_known_projects_excludes_a_personal_entity_units_repo_even_with_private_unset(
        tmp_path, monkeypatch):
    """A personal-entity unit is excluded by the entity check alone — never
    by its own `private` field, which `personal-ask` leaves unset on
    purpose. This fixture reproduces that: `private` is absent entirely."""
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({
        "personal-ask": {"lifecycle": "active", "entity": "personal",
                         "repos": ["personal-ask"]}}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    known = p.known_projects()
    assert "personal-ask" not in known


def test_known_projects_includes_an_nyh_entity_units_repo(tmp_path, monkeypatch):
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({
        "nyh-thing": _unit(entity="nyh", repos=["nyh-thing"])}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    assert "nyh-thing" in p.known_projects()


# --- resolve_name (CQ·197) --------------------------------------------------


def test_resolve_name_answers_unit_for_the_units_own_slug(tmp_path, monkeypatch):
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({"alpha": _unit(repos=["alpha-repo"])}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    assert p.resolve_name("alpha", frozenset(), True) == ("unit", "alpha")


def test_resolve_name_answers_redirect_for_one_of_the_units_repos(tmp_path, monkeypatch):
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({"alpha": _unit(repos=["alpha-repo"])}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    assert p.resolve_name("alpha-repo", frozenset(), True) == ("redirect", "alpha")


def test_resolve_name_answers_none_for_an_unknown_name(tmp_path, monkeypatch):
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({"alpha": _unit(repos=["alpha-repo"])}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    assert p.resolve_name("not-a-real-project", frozenset(), True) is None


def test_resolve_name_answers_none_for_a_private_units_own_slug_even_whole_fleet(
        tmp_path, monkeypatch):
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({"secret": _unit(private=True, repos=["secret-repo"])}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    assert p.resolve_name("secret", frozenset(), True) is None
    assert p.resolve_name("secret-repo", frozenset(), True) is None


def test_resolve_name_answers_none_for_a_personal_units_repo_even_whole_fleet(
        tmp_path, monkeypatch):
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({
        "personal-ask": {"lifecycle": "active", "entity": "personal",
                         "repos": ["personal-ask"]}}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    assert p.resolve_name("personal-ask", frozenset(), True) is None


def test_resolve_name_answers_none_for_a_unit_outside_a_scoped_viewers_scope(
        tmp_path, monkeypatch):
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({"alpha": _unit(repos=["alpha-repo"])}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    assert p.resolve_name("alpha", frozenset({"other"}), False) is None
    assert p.resolve_name("alpha-repo", frozenset({"other"}), False) is None


def test_resolve_name_renders_for_a_scoped_viewer_whose_scope_holds_the_unit(
        tmp_path, monkeypatch):
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({"alpha": _unit(repos=["alpha-repo"])}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    assert p.resolve_name("alpha", frozenset({"alpha"}), False) == ("unit", "alpha")


def test_course_for_finds_a_course_through_its_home_repo(tmp_path, monkeypatch):
    """Steward's Chart House row links /projects/substrate, which rendered no
    Course: the Course is keyed "steward" and no alias lists substrate (CQ·189)."""
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({
        "steward": {"repos": ["substrate"], "home_dir": "<root>/substrate"}}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    library_fake.patch(monkeypatch)
    library_fake.seed_course(id="course_1", product="steward", title="Ship it",
                            entries=[{"issue_id": "i1", "state": "fixed"}])
    assert p._course_for(("substrate",)).product == "steward"
    assert p._course_for(("other-repo",)) is None


def test_bead_doc_follows_the_registry_alias_chart_house_uses(tmp_path, monkeypatch):
    """Deck's bead lives under project "deck", so its page linked none (CQ·189)."""
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({
        "convivy-deck": {"repos": ["convivy-deck"], "kb_project": "deck"}}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    doc = library_client.ReferenceDocument(
        id="deck/bead/deck", source_ref="projects/deck/bead/deck.md", kind="bead",
        project="deck", title="Deck bead", status="current", topics=[], audience=["team"],
        last_reviewed=None, updated_at=None)
    monkeypatch.setattr(library_client, "list_reference_documents", lambda **k: [doc])
    assert p._bead_doc("convivy-deck")["url"] == "/reference/doc/deck/bead/deck"
    assert p._bead_doc("unrelated-repo") is None


# --- _open_prs (reuses merge_queue_build) ---------------------------------


def test_open_prs_reuses_merge_queue_classification(monkeypatch):
    seen = {}

    def _list_pr_state(**kw):
        seen.update(kw)
        return [_pr_row()]

    monkeypatch.setattr(library_client, "list_pr_state", _list_pr_state)
    monkeypatch.setattr(library_client, "list_review_records", lambda *a, **kw: _approved_records())
    rows = p._open_prs(["alpha"])
    assert len(rows) == 1
    assert rows[0]["cleared"] and rows[0]["group"] == "cleared"
    assert seen == {"repo": ["convivy/alpha"], "closed_within_days": 0}


def test_open_prs_reads_every_repo_in_one_call(monkeypatch):
    """A multi-repo unit's PRs are read in ONE call across every repo
    (`list_pr_state` already takes a repo list) rather than one call per
    repo (CQ·197)."""
    seen = {}

    def _list_pr_state(**kw):
        seen.update(kw)
        return [_pr_row(repo="convivy/alpha"), _pr_row(repo="convivy/alpha-landing", number=2)]

    monkeypatch.setattr(library_client, "list_pr_state", _list_pr_state)
    monkeypatch.setattr(library_client, "list_review_records", lambda *a, **kw: _approved_records())
    rows = p._open_prs(["alpha", "alpha-landing"])
    assert len(rows) == 2
    assert seen == {"repo": ["convivy/alpha", "convivy/alpha-landing"], "closed_within_days": 0}


def test_open_prs_raises_on_a_library_outage(monkeypatch):
    """`_fetch` is what catches this (CQ·180, E23) — `_open_prs` itself must
    not swallow it into an empty list the way the old `_gh`-backed read did
    on any failure."""
    def _raise(**kw):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(library_client, "list_pr_state", _raise)
    with pytest.raises(urllib.error.URLError):
        p._open_prs(["alpha"])


# --- _merged_prs -----------------------------------------------------------


def test_merged_prs_maps_fields_and_sorts_recent_first(monkeypatch):
    seen = {}

    def _list_pr_state(**kw):
        seen.update(kw)
        return [
            _pr_row(number=1, title="old", state="MERGED", author="a",
                   merged_at=dt.datetime(2026, 7, 10)),
            _pr_row(number=2, title="new", state="MERGED", author="b",
                   merged_at=dt.datetime(2026, 7, 17)),
        ]

    monkeypatch.setattr(library_client, "list_pr_state", _list_pr_state)
    rows = p._merged_prs(["alpha"])
    assert [r["number"] for r in rows] == [2, 1]
    assert rows[0]["author"] == "b"
    assert rows[0]["url"] == "https://github.com/convivy/alpha/pull/2"
    assert rows[0]["repo"] == "alpha"
    assert seen["closed_within_days"] == p._MERGED_WINDOW_DAYS


def test_merged_rows_name_their_repo_when_two_repos_share_a_number(monkeypatch):
    """A multi-repo unit can merge #7 in two repos; each row names its own."""
    _stub_fetch(
        monkeypatch,
        merged_prs=[
            {"repo": "alpha", "number": 7, "title": "One", "url": "https://github.com/convivy/alpha/pull/7",
             "merged_at": dt.datetime(2026, 7, 17), "author": "ann"},
            {"repo": "alpha-landing", "number": 7, "title": "Two",
             "url": "https://github.com/convivy/alpha-landing/pull/7",
             "merged_at": dt.datetime(2026, 7, 16), "author": "bo"}],
    )
    html = p.detail_html("alpha", frozenset(), True)
    assert "alpha #7" in html
    assert "alpha-landing #7" in html


def test_merged_prs_drops_non_merged_rows(monkeypatch):
    """`closed_within_days` widens the read to include OPEN rows too (any
    still-open PR within the window); only `state == "MERGED"` rows belong
    in the Recently-merged section."""
    monkeypatch.setattr(library_client, "list_pr_state", lambda **kw: [
        _pr_row(number=1, state="OPEN"), _pr_row(number=2, state="MERGED")])
    rows = p._merged_prs(["alpha"])
    assert [r["number"] for r in rows] == [2]


def test_merged_prs_raises_on_a_library_outage(monkeypatch):
    def _raise(**kw):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(library_client, "list_pr_state", _raise)
    with pytest.raises(urllib.error.URLError):
        p._merged_prs(["alpha"])


# --- _bead_doc ---------------------------------------------------------------


def _seed_bead(**kw):
    d = {"id": "alpha/bead/x", "project": "alpha", "kind": "bead",
         "title": "Where Alpha is going", "status": "current", "audience": ["team"]}
    d.update(kw)
    return library_fake.seed_reference_doc(**d)


def test_bead_doc_found(monkeypatch):
    library_fake.patch(monkeypatch)
    _seed_bead()
    bead = p._bead_doc("alpha")
    assert bead == {
        "id": "alpha/bead/x", "title": "Where Alpha is going",
        "url": "/reference/doc/alpha/bead/x",
    }


def test_bead_doc_picks_lowest_id_when_a_project_has_more_than_one(monkeypatch):
    """`ORDER BY id LIMIT 1` in the old direct query — reproduced client-side
    now that `list_reference_documents` returns the whole entitled set rather
    than a single row."""
    library_fake.patch(monkeypatch)
    _seed_bead(id="alpha/bead/z", title="Z")
    _seed_bead(id="alpha/bead/a", title="A")
    assert p._bead_doc("alpha") == {
        "id": "alpha/bead/a", "title": "A", "url": "/reference/doc/alpha/bead/a"}


def test_bead_doc_none_when_no_bead_for_project(monkeypatch):
    library_fake.patch(monkeypatch)
    _seed_bead(project="beta")
    assert p._bead_doc("alpha") is None


def test_bead_doc_ignores_non_bead_kind(monkeypatch):
    library_fake.patch(monkeypatch)
    _seed_bead(kind="decision")
    assert p._bead_doc("alpha") is None


def test_bead_doc_excludes_archived_status(monkeypatch):
    library_fake.patch(monkeypatch)
    _seed_bead(status="archived")
    assert p._bead_doc("alpha") is None


def test_bead_doc_filters_status_itself_not_just_via_the_route(monkeypatch):
    """The test above passes even with NO status filter in `_bead_doc`, because
    `library_fake` drops non-current/draft rows itself (`library_fake.py:400`)
    the way the Library's route does. So it pins the fake, not this module —
    a widened server default would leave it green while production changed
    (reviewer, PR #263).

    This one hands `_bead_doc` an archived row directly, bypassing both
    filters, so it fails if `_BEAD_STATUSES` is ever dropped from the
    comprehension. That matters beyond tidiness: `min(docs, key=id)` picks the
    LOWEST id, so a superseded bead sorting before the current one would win
    silently and the page would link the wrong document."""
    library_fake.patch(monkeypatch)
    current = library_client.ReferenceDocument(
        id="alpha/bead/alpha", source_ref="projects/alpha/bead/alpha.md", kind="bead",
        project="alpha", title="Alpha", status="current", topics=[],
        audience=["team"], last_reviewed=None, updated_at=None, body=None)
    # A lower id than the current bead, so it wins `min` if the filter is gone.
    archived = dataclasses.replace(current, id="alpha/bead/aa-old", status="archived",
                                    title="Retired bead")
    monkeypatch.setattr(library_client, "list_reference_documents",
                        lambda **kw: [archived, current])
    assert p._bead_doc("alpha")["id"] == "alpha/bead/alpha"


def test_bead_doc_none_when_not_team_audience(monkeypatch):
    """`/reference/doc/{id}` 404s for a document outside `team` audience
    (reference_doc_build.py's own gate) — a bead outside it must get no URL
    rather than one that 404s behind the link. Collapsed into the same
    `None` as "no bead on file" — `library_client._entitled` is what makes
    that call, and this function adds no second check."""
    library_fake.patch(monkeypatch)
    _seed_bead(audience=["agent"])
    assert p._bead_doc("alpha") is None


def test_bead_doc_none_when_audience_is_a_non_list_substring_match(monkeypatch):
    """A bare-string `audience` containing "team" as a substring (e.g. a
    malformed row that stored a scalar) must not pass `"team" in aud` as a
    substring test — `library_client._entitled`'s `isinstance(aud, list)`
    guard is what closes that (PR #205 review); this test exercises it
    through the real gate, not a reimplementation of it."""
    library_fake.patch(monkeypatch)
    _seed_bead(audience="steam-team")
    assert p._bead_doc("alpha") is None


def test_bead_doc_none_when_audience_is_empty(monkeypatch):
    library_fake.patch(monkeypatch)
    _seed_bead(audience=[])
    assert p._bead_doc("alpha") is None


def test_bead_doc_raises_on_a_library_failure(monkeypatch):
    """The Library being unreachable must not read as "no bead" — the
    three-way collapse `_bead_doc` used to make around a raw sqlite
    connection (issue_01M1MWSCCJP7THRV8YG1KDZ2YE). `_bead_doc` itself raises;
    `_fetch` is what turns this into a distinct rendered state (see the
    `_fetch`/`_bead_block` tests below)."""
    def _boom(**kw):
        raise RuntimeError("Library unreachable")

    monkeypatch.setattr(library_client, "list_reference_documents", _boom)
    with pytest.raises(RuntimeError):
        p._bead_doc("alpha")


# --- _knowledge_history (CQ·165, issue_01M57NS8PJRTWJ9H6ZHHYB3BFN) ----------


def _kb_row(**kw):
    defaults = dict(commit="abc1234", committed_at=None, doc_id="alpha/kind/doc-1",
                    title="A doc", status="modified", subject="Update the thing",
                    source_ref=None)
    defaults.update(kw)
    return library_client.KnowledgeHistoryRow(**defaults)


def test_knowledge_history_calls_the_library_client_with_the_limit(monkeypatch):
    seen = {}
    monkeypatch.setattr(library_client, "list_knowledge_history",
                        lambda project, *, limit: (seen.update(project=project, limit=limit) or []))
    monkeypatch.setattr(p, "_kb_entitled_ids", lambda: set())
    p._knowledge_history("alpha")
    assert seen == {"project": "alpha", "limit": p._KB_HISTORY_LIMIT}


def test_knowledge_history_raises_on_a_library_failure(monkeypatch):
    """Matches `_bead_doc`'s own discipline: an outage must not read as "no
    knowledge history" and that is `_fetch`'s job to catch, not this
    function's."""
    def _boom(project, *, limit):
        raise RuntimeError("Library unreachable")

    monkeypatch.setattr(library_client, "list_knowledge_history", _boom)
    with pytest.raises(RuntimeError):
        p._knowledge_history("alpha")


def test_fetch_distinguishes_unreachable_knowledge_history_from_empty(monkeypatch):
    def _boom(name):
        raise RuntimeError("boom")

    monkeypatch.setattr(p, "_unit_repos", lambda name: ())
    monkeypatch.setattr(p, "_bead_doc", lambda name: None)
    monkeypatch.setattr(p, "_knowledge_history", _boom)
    p._cache.clear()
    data = p._fetch("alpha")
    assert data["kb_history"] == []
    assert data["kb_history_error"] == "The Library could not be reached (RuntimeError). Try again shortly."


# --- _kb_history_block / render (CQ·165) -------------------------------------


def test_kb_history_block_groups_several_documents_in_one_commit():
    rows = [
        _kb_row(commit="c1", doc_id="alpha/kind/a", title="A", subject="Big commit"),
        _kb_row(commit="c1", doc_id="alpha/kind/b", title="B", subject="Big commit"),
    ]
    html = p._kb_history_block(rows, None)
    assert "c1" in html
    assert 'href="/reference/doc/alpha/kind/a"' in html
    assert 'href="/reference/doc/alpha/kind/b"' in html
    assert ">A<" in html and ">B<" in html
    assert "Big commit" in html


def test_kb_history_block_null_doc_id_has_no_link_and_is_not_called_deleted():
    row = _kb_row(doc_id=None, title=None,
                  source_ref="projects/alpha/profiles/daytime.yaml", status="modified")
    html = p._kb_history_block([row], None)
    assert "projects/alpha/profiles/daytime.yaml" in html
    assert "<a " not in html
    assert "deleted" not in html.lower()
    assert "modified" in html.lower()


def test_kb_history_block_null_doc_id_labelled_deleted_when_status_says_so():
    row = _kb_row(doc_id=None, title=None,
                  source_ref="projects/alpha/old/retired.md", status="deleted")
    html = p._kb_history_block([row], None)
    assert "deleted" in html.lower()


def test_kb_history_block_empty_renders_no_knowledge_history():
    html = p._kb_history_block([], None)
    assert "No knowledge history for this project." in html


def test_kb_history_block_error_renders_unavailable_not_empty():
    html = p._kb_history_block([], "The Library could not be reached (RuntimeError). Try again shortly.")
    assert "The Library could not be reached (RuntimeError). Try again shortly." in html
    assert "No knowledge history for this project." not in html


def test_detail_html_renders_knowledge_changes_section(monkeypatch):
    _stub_fetch(monkeypatch, kb_history=[_kb_row()])
    html = p.detail_html("alpha", frozenset(), True)
    assert "Knowledge changes" in html
    assert 'href="/reference/doc/alpha/kind/doc-1"' in html


def test_detail_html_renders_a_400_as_no_knowledge_history(monkeypatch):
    """A 400 from the route is already collapsed to `[]` by
    `library_client.list_knowledge_history` — this is what the page renders
    for that empty list, never an error."""
    _stub_fetch(monkeypatch, kb_history=[], kb_history_error=None)
    html = p.detail_html("alpha", frozenset(), True)
    assert "No knowledge history for this project." in html


def test_detail_html_renders_a_503_as_unavailable(monkeypatch):
    _stub_fetch(monkeypatch, kb_history=[],
               kb_history_error="The Library could not be reached (HTTPError). Try again shortly.")
    html = p.detail_html("alpha", frozenset(), True)
    assert "The Library could not be reached (HTTPError). Try again shortly." in html
    assert "No knowledge history for this project." not in html
    # the rest of the page still renders rather than 500ing
    assert "No bead on file for this project yet." in html


# --- knowledge-history audience filter (CQ·165 revise, security review on
# PR #387, comment 6253822132) -----------------------------------------------


def test_knowledge_history_filters_out_a_non_team_document(monkeypatch):
    """A row for a document outside `_AUDIENCE` must not survive
    `_knowledge_history` — `/reference/doc/<id>` 404s for this document
    (reference_doc_build.py's own gate), so a row naming it here would link
    to a 404 and leak its title to a reader `_bead_doc` already withholds the
    same document from."""
    library_fake.patch(monkeypatch)
    library_fake.seed_reference_doc(
        id="convivy-orient/agents/orient-coder", title="Orient Coder",
        project="convivy-orient", kind="agent", audience=["orient-coder"])
    monkeypatch.setattr(
        library_client, "list_knowledge_history",
        lambda project, *, limit: [_kb_row(
            doc_id="convivy-orient/agents/orient-coder", title="Orient Coder",
            subject="Add the orient-coder agent doc")])
    assert p._knowledge_history("convivy-orient") == []


def test_knowledge_history_keeps_a_row_with_no_index_entry(monkeypatch):
    """A null `doc_id` row has no title or link to leak (it renders from
    `source_ref`/`status` alone, `_kb_doc_line`) — the audience filter must
    not touch it."""
    library_fake.patch(monkeypatch)
    monkeypatch.setattr(
        library_client, "list_knowledge_history",
        lambda project, *, limit: [_kb_row(
            doc_id=None, title=None, source_ref="projects/alpha/profiles/daytime.yaml")])
    rows = p._knowledge_history("alpha")
    assert len(rows) == 1 and rows[0].doc_id is None


def test_detail_html_omits_a_non_team_documents_title_and_commit(monkeypatch):
    """The real case the review named: `convivy-orient/agents/orient-coder`
    carries `audience: ["orient-coder"]`, so its title must not ride along
    on this page, and the commit it was the only row of must disappear
    along with it — a commit heading with no doc lines under it would be as
    misleading as the title itself."""
    library_fake.patch(monkeypatch)
    library_fake.seed_reference_doc(
        id="convivy-orient/agents/orient-coder", title="Orient Coder",
        project="convivy-orient", kind="agent", audience=["orient-coder"])
    monkeypatch.setattr(
        library_client, "list_knowledge_history",
        lambda project, *, limit: [_kb_row(
            commit="c1", doc_id="convivy-orient/agents/orient-coder", title="Orient Coder",
            subject="Add the orient-coder agent doc")])
    monkeypatch.setattr(p, "_unit_repos", lambda name: ())
    monkeypatch.setattr(p, "_bead_doc", lambda name: None)
    p._cache.clear()
    html = p.detail_html("convivy-orient", frozenset(), True)
    assert "Orient Coder" not in html
    assert "Add the orient-coder agent doc" not in html


def test_detail_html_keeps_an_entitled_row_in_a_mixed_commit(monkeypatch):
    library_fake.patch(monkeypatch)
    library_fake.seed_reference_doc(
        id="convivy-orient/agents/orient-coder", title="Orient Coder",
        project="convivy-orient", kind="agent", audience=["orient-coder"])
    library_fake.seed_reference_doc(
        id="convivy-orient/bead/x", title="Where Orient is going", project="convivy-orient")
    monkeypatch.setattr(
        library_client, "list_knowledge_history",
        lambda project, *, limit: [
            _kb_row(commit="c1", doc_id="convivy-orient/agents/orient-coder",
                   title="Orient Coder", subject="Mixed commit"),
            _kb_row(commit="c1", doc_id="convivy-orient/bead/x",
                   title="Where Orient is going", subject="Mixed commit"),
        ])
    monkeypatch.setattr(p, "_unit_repos", lambda name: ())
    monkeypatch.setattr(p, "_bead_doc", lambda name: None)
    p._cache.clear()
    html = p.detail_html("convivy-orient", frozenset(), True)
    assert "Orient Coder" not in html
    assert "Where Orient is going" in html
    # the commit's subject survives because an entitled row still backs it
    assert "Mixed commit" in html


def test_fetch_renders_unavailable_when_the_entitlement_read_fails(monkeypatch):
    """An entitlement-read failure must raise into the same "unavailable"
    state the history read's own failure does, never fall back to an
    unfiltered list — the one outcome the filter must never produce."""
    def _boom():
        raise RuntimeError("Library unreachable")

    monkeypatch.setattr(p, "_unit_repos", lambda name: ())
    monkeypatch.setattr(p, "_bead_doc", lambda name: None)
    monkeypatch.setattr(library_client, "list_knowledge_history",
                        lambda project, *, limit: [_kb_row()])
    monkeypatch.setattr(p, "_kb_entitled_ids", _boom)
    p._cache.clear()
    data = p._fetch("alpha")
    assert data["kb_history"] == []
    assert data["kb_history_error"] == "The Library could not be reached (RuntimeError). Try again shortly."


# --- detail_html / render ----------------------------------------------------


def _stub_fetch(monkeypatch, *, open_prs=None, merged_prs=None, activity_error=None,
                 bead=None, bead_error=None, repo_exists=True, repos=None,
                 kb_history=None, kb_history_error=None):
    monkeypatch.setattr(p, "_fetch", lambda name, force=False: {
        "repo_exists": repo_exists, "repos": repos if repos is not None else (("alpha",) if repo_exists else ()),
        "open_prs": open_prs or [], "merged_prs": merged_prs or [],
        "activity_error": activity_error, "bead": bead,
        "bead_error": bead_error, "kb_history": kb_history or [], "kb_history_error": kb_history_error,
    })


def test_detail_html_none_for_unknown_project():
    assert p.detail_html("not-a-real-project", frozenset(), True) is None


def test_detail_html_renders_known_project(monkeypatch):
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert html is not None
    assert "Alpha" in html


def test_detail_html_renders_merged_prs_and_knowledge_commits_with_no_recent_commits_heading(monkeypatch):
    """The commit list is gone (issue_01M6SGB1PGPNJ4ZV68W2FXC5B1): merged
    pull requests and the knowledge-history section still render, and
    nothing on the page calls it "Recent commits" anymore."""
    _stub_fetch(
        monkeypatch,
        merged_prs=[{"repo": "alpha", "number": 7, "title": "Ship the thing",
                     "url": "https://github.com/convivy/alpha/pull/7",
                     "merged_at": dt.datetime(2026, 7, 17), "author": "ann"}],
        kb_history=[_kb_row()],
    )
    html = p.detail_html("alpha", frozenset(), True)
    assert "Ship the thing" in html
    assert "#7" in html
    assert "A doc" in html
    assert "Recent commits" not in html


def test_module_starts_no_subprocess(monkeypatch):
    """Orient's server is moving to its own account and must hold no path
    into files the `agents` account writes (issue_01M6SGB1PGPNJ4ZV68W2FXC5B1)
    — `_recent_commits` used to run `git -C` on the local checkout on every
    project page view. Patches the real `subprocess` module, not `p`'s own
    (which no longer imports it), so this also catches a future reintroduction
    through a different name."""
    import subprocess as real_subprocess

    def _boom(*a, **kw):
        raise AssertionError("project_build started a subprocess")

    monkeypatch.setattr(real_subprocess, "Popen", _boom)
    monkeypatch.setattr(real_subprocess, "run", _boom)
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert html is not None


# --- scope (E19·4, issue_01M35K5JQ7Z7MHYZGWRSB5F85M) -------------------------


def test_detail_html_none_for_a_known_project_outside_the_viewers_scope(tmp_path, monkeypatch):
    """A project name is a short, guessable repo name, so this page's own
    check, not just the caller's, must refuse it — a scoped viewer not
    entitled to "alpha" gets the same 404 an unknown name gets."""
    _stub_fetch(monkeypatch)
    registry = tmp_path / "projects.json"
    # Eligible (active, "convivy", not private) so this test keeps isolating
    # the SCOPE rejection it names, rather than passing because the unit is
    # unknown or ineligible for an unrelated reason.
    registry.write_text(
        '{"alpha": {"crew": "alpha", "lifecycle": "active", "entity": "convivy", '
        '"repos": ["alpha"]}}')
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    assert p.detail_html("alpha", frozenset({"other"}), False) is None


def test_detail_html_renders_for_a_viewer_whose_scope_holds_the_repo(tmp_path, monkeypatch):
    _stub_fetch(monkeypatch)
    registry = tmp_path / "projects.json"
    registry.write_text(
        '{"alpha": {"crew": "alpha", "lifecycle": "active", "entity": "convivy", '
        '"repos": ["alpha"], "display": "Alpha"}}')
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    html = p.detail_html("alpha", frozenset({"alpha"}), False)
    assert html is not None
    assert "Alpha" in html


def test_empty_sections_render_empty_state(monkeypatch):
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "No open pull requests." in html
    assert "No pull requests merged in the last 7 days." in html
    assert "No bead on file for this project yet." in html


def test_project_page_renders_error_state_when_the_library_is_unreachable(monkeypatch):
    """A Library failure must render distinctly from "no bead on file" — the
    three-way collapse `_bead_doc` used to make around a raw sqlite
    connection (issue_01M1MWSCCJP7THRV8YG1KDZ2YE). The page must still
    render (no 500) and the bead section must show the error text, not the
    empty-state text."""
    _stub_fetch(monkeypatch, bead_error="The Library could not be reached "
                "(RuntimeError). Try again shortly.")
    html = p.detail_html("alpha", frozenset(), True)
    assert html is not None
    assert "The Library could not be reached (RuntimeError). Try again shortly." in html
    assert "No bead on file for this project yet." not in html


def test_fetch_distinguishes_unreachable_library_from_no_bead(monkeypatch):
    """`_fetch` catches `_bead_doc`'s raise and records it separately from
    `bead`, rather than letting it collapse back to `None`."""
    def _boom(name):
        raise RuntimeError("boom")

    monkeypatch.setattr(p, "_unit_repos", lambda name: ())
    monkeypatch.setattr(p, "_bead_doc", _boom)
    p._cache.clear()
    data = p._fetch("alpha")
    assert data["bead"] is None
    assert data["bead_error"] == "The Library could not be reached (RuntimeError). Try again shortly."


def test_bead_link_renders_when_present(monkeypatch):
    _stub_fetch(monkeypatch, bead={"id": "alpha/bead/x", "title": "Where Alpha is going",
                                   "url": "/reference/doc/alpha/bead/x"})
    html = p.detail_html("alpha", frozenset(), True)
    assert 'href="/reference/doc/alpha/bead/x"' in html
    assert "Where Alpha is going" in html
    # No Typora / OPEN_BASE anywhere (issue_01M17HYDBQ4GPWHPFS56M6QQPH)
    assert "localhost:8765" not in html
    assert "Typora" not in html


def test_merged_row_escapes_content(monkeypatch):
    _stub_fetch(
        monkeypatch,
        merged_prs=[{"repo": "alpha", "number": 1, "title": "<script>alert(1)</script>", "url": "https://github.com/convivy/alpha/pull/1",
                     "merged_at": dt.datetime(2026, 7, 17), "author": "<b>x</b>"}],
    )
    html = p.detail_html("alpha", frozenset(), True)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;b&gt;x&lt;/b&gt;" in html


def test_unit_repos_reads_the_units_own_repos_list(tmp_path, monkeypatch):
    path = tmp_path / "projects.json"
    path.write_text(json.dumps({"alpha-co": {"repos": ["alpha", "alpha-landing"]}}))
    monkeypatch.setenv("PROJECTS_JSON", str(path))
    assert p._unit_repos("alpha-co") == ("alpha", "alpha-landing")


def test_unit_repos_empty_for_an_unknown_slug(tmp_path, monkeypatch):
    path = tmp_path / "projects.json"
    path.write_text(json.dumps({"alpha-co": {"repos": ["alpha"]}}))
    monkeypatch.setenv("PROJECTS_JSON", str(path))
    assert p._unit_repos("not-a-unit") == ()


def test_unit_repos_empty_on_an_unreadable_registry(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECTS_JSON", str(tmp_path / "absent.json"))
    assert p._unit_repos("alpha") == ()


def test_page_for_a_project_with_no_github_repo(monkeypatch):
    _stub_fetch(monkeypatch, repo_exists=False, repos=())
    html = p.detail_html("alpha", frozenset(), True)
    assert "No GitHub repo declared for this project" in html
    # None of the misleadingly-empty sections render for a non-repo project.
    assert "No open pull requests." not in html
    assert "No recently merged pull requests." not in html


def test_fetch_skips_gh_calls_when_repo_does_not_exist(monkeypatch):
    calls = []
    monkeypatch.setattr(p, "_unit_repos", lambda name: ())
    monkeypatch.setattr(p, "_open_prs", lambda name: calls.append(("open", name)))
    monkeypatch.setattr(p, "_merged_prs", lambda name, limit=8: calls.append(("merged", name)))
    monkeypatch.setattr(p, "_bead_doc", lambda name: None)
    monkeypatch.setattr(p, "_knowledge_history", lambda name: [])
    p._cache.clear()
    data = p._fetch("company")
    assert calls == []  # neither PR fetcher ran
    assert data == {"repo_exists": False, "repos": (), "open_prs": [], "merged_prs": [],
                     "activity_error": None, "bead": None, "bead_error": None, "kb_history": [],
                     "kb_history_error": None}


def test_open_prs_count_reflected_in_heading(monkeypatch):
    pr = mq._classify(_pr_row(number=1, title="t", repo="convivy/alpha"), _approved_records())
    _stub_fetch(monkeypatch, open_prs=[pr])
    html = p.detail_html("alpha", frozenset(), True)
    assert "Open pull requests" in html
    assert "· 1" in html


def test_fetch_activity_unavailable_on_a_library_outage(monkeypatch):
    """The whole Activity section (open + recently-merged PRs) renders
    unavailable together on a Library outage (CQ·180, E23) — never an empty
    "no open pull requests" that reads as though the repo has none."""
    monkeypatch.setattr(p, "_unit_repos", lambda name: ("alpha",))

    def _raise(**kw):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(library_client, "list_pr_state", _raise)
    monkeypatch.setattr(p, "_bead_doc", lambda name: None)
    monkeypatch.setattr(p, "_knowledge_history", lambda name: [])
    p._cache.clear()
    data = p._fetch("alpha")
    assert data["open_prs"] == [] and data["merged_prs"] == []
    assert data["activity_error"] is not None
    html = p.detail_html("alpha", frozenset(), True)
    assert "unavailable" in html.lower()
    assert "No open pull requests." not in html
    assert "No recently merged pull requests." not in html


def test_fetch_caches_per_project(monkeypatch):
    calls = []

    def _open_prs(repos):
        calls.append(repos)
        return []

    monkeypatch.setattr(p, "_unit_repos", lambda name: ("alpha",))
    monkeypatch.setattr(p, "_open_prs", _open_prs)
    monkeypatch.setattr(p, "_merged_prs", lambda repos, limit=8: [])
    monkeypatch.setattr(p, "_bead_doc", lambda name: None)
    monkeypatch.setattr(p, "_knowledge_history", lambda name: [])
    p._cache.clear()
    p._fetch("alpha")
    p._fetch("alpha")
    assert calls == [("alpha",)]  # second call served from cache, not re-fetched


def test_fetch_force_bypasses_cache(monkeypatch):
    calls = []

    def _open_prs(repos):
        calls.append(repos)
        return []

    monkeypatch.setattr(p, "_unit_repos", lambda name: ("alpha",))
    monkeypatch.setattr(p, "_open_prs", _open_prs)
    monkeypatch.setattr(p, "_merged_prs", lambda repos, limit=8: [])
    monkeypatch.setattr(p, "_bead_doc", lambda name: None)
    monkeypatch.setattr(p, "_knowledge_history", lambda name: [])
    p._cache.clear()
    p._fetch("alpha")
    p._fetch("alpha", force=True)
    assert calls == [("alpha",), ("alpha",)]


# --- Course position in the lede (item issue_01M2F4MZQ9NV94KGKPRDN2SY3Y) ------


def test_lede_shows_course_position_for_a_project_with_a_live_course(monkeypatch):
    library_fake.patch(monkeypatch)
    library_fake.seed_course(
        id="course_1", product="alpha", title="Ship it",
        entries=[
            {"issue_id": "i1", "state": "fixed"},
            {"issue_id": "i2", "state": "fixed"},
            {"issue_id": "i3", "state": "open"},
        ],
    )
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "2 of 3 waypoints passed" in html
    assert 'href="/chart-house"' in html
    assert "No progress measure yet" not in html


def test_lede_matches_a_course_whose_product_key_is_not_the_repo_name(monkeypatch):
    """"bosun" is the Course's product key for the agent-platform repo
    (`chart_house_build._REPO_ALIASES`) — the two vocabularies
    `_course_progress_for`'s own docstring names as not always equal."""
    library_fake.patch(monkeypatch)
    library_fake.seed_course(
        id="course_1", product="bosun", title="Make dispatch accountable",
        entries=[{"issue_id": "i1", "state": "fixed"}],
    )
    _stub_fetch(monkeypatch, repos=("agent-platform",))
    html = p.detail_html("bosun", frozenset(), True)
    assert "1 of 1 waypoints passed" in html


def test_lede_says_no_live_course_plainly(monkeypatch):
    library_fake.patch(monkeypatch)
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "No live Course yet" in html
    assert 'href="/chart-house"' in html
    assert "No progress measure yet" not in html


def test_lede_shows_unavailable_on_a_library_failure_never_a_false_zero(monkeypatch):
    def _boom(**kw):
        raise RuntimeError("Library unreachable")

    monkeypatch.setattr(library_client, "list_courses", _boom)
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "Course progress unavailable" in html
    assert "0 of 0" not in html
    # the rest of the page still renders rather than 500ing
    assert "No bead on file for this project yet." in html


# --- Course section (CQ·161, issue_01M57NRS6D4HZ2WNCHC2G6QPE1) ---------------


def test_course_section_renders_entries_in_plan_order(monkeypatch):
    """The live Course's entries render inline, each linked to its issue
    page and marked by state — the same shape /engineering/course renders,
    so the two pages agree on what a step looks like."""
    library_fake.patch(monkeypatch)
    library_fake.seed_course(
        id="course_1", product="alpha", title="Ship it",
        entries=[
            {"issue_id": "i1", "state": "fixed", "title": "Foundation"},
            {"issue_id": "i2", "state": "open", "title": "Walls", "maturity": "approved"},
            {"issue_id": "i3", "state": "open", "title": "Roof", "maturity": "proposed"},
        ],
    )
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "Course" in html
    assert "Foundation" in html
    assert "Walls" in html
    assert "Roof" in html
    # step classes match the state-then-maturity priority
    assert "step-done" in html
    assert "step-approved" in html
    assert "step-proposed" in html
    # each step links to its issue page
    assert 'href="/engineering/issues/i1"' in html
    assert 'href="/engineering/issues/i2"' in html
    assert 'href="/engineering/issues/i3"' in html
    # links out to the full Course page
    assert 'href="/engineering/course#course-alpha"' in html


def test_course_section_splits_awaiting_from_merely_proposed(monkeypatch):
    """Proposed-with-a-written-specification (awaiting the operator's
    sign-off) and proposed-with-nothing-written-yet must not share one wash
    — the conflation Chart House split after it misreported four
    non-existent specs as awaiting the operator (finding 3). Each step also
    carries a visible glyph and an `aria-label` naming its state, so colour
    is never the only signal (SC 1.4.1)."""
    library_fake.patch(monkeypatch)
    library_fake.seed_course(
        id="course_1", product="alpha", title="Ship it",
        entries=[
            {"issue_id": "i1", "state": "open", "title": "Awaiting", "maturity": "proposed",
             "specification": "do the thing"},
            {"issue_id": "i2", "state": "open", "title": "Backlogged", "maturity": "proposed"},
            {"issue_id": "i3", "state": "open", "title": "Unspecified"},
        ],
    )
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "step-awaiting" in html and "step-proposed" in html and "step-unspecified" in html
    assert 'aria-label="Awaiting — awaits your sign-off"' in html
    assert 'aria-label="Backlogged — proposed, no spec yet"' in html
    assert 'aria-label="Unspecified — not yet specified"' in html


def test_course_section_shows_no_course_plainly(monkeypatch):
    library_fake.patch(monkeypatch)
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "No live Course for this project yet." in html


def test_course_section_renders_unavailable_on_a_library_failure(monkeypatch):
    def _boom(**kw):
        raise RuntimeError("Library unreachable")

    monkeypatch.setattr(library_client, "list_courses", _boom)
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "Course unavailable" in html
    assert "No live Course" not in html


def test_course_section_matches_a_course_whose_product_key_is_not_the_repo(monkeypatch):
    """bosun's Course is filed under product key 'bosun' but the page is
    /projects/agent-platform — the same alias split the lede's position
    clause already resolves."""
    library_fake.patch(monkeypatch)
    library_fake.seed_course(
        id="course_1", product="bosun", title="Dispatch",
        entries=[{"issue_id": "i1", "state": "fixed", "title": "Step one"}],
    )
    _stub_fetch(monkeypatch, repos=("agent-platform",))
    html = p.detail_html("bosun", frozenset(), True)
    assert "Step one" in html
    assert "step-done" in html


def test_course_section_renders_empty_entries_message(monkeypatch):
    library_fake.patch(monkeypatch)
    library_fake.seed_course(
        id="course_1", product="alpha", title="Ship it", entries=[])
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "This Course has no entries yet." in html


# --- Epics section (CQ·161) --------------------------------------------------


def _seed_epic(**kw):
    defaults = dict(id="issue_epic_1", product="alpha", title="Build the thing",
                    type="epic", state="open", maturity="approved")
    defaults.update(kw)
    return library_fake.seed_issue(**defaults)


def test_epics_section_renders_open_epics_with_maturity(monkeypatch):
    library_fake.patch(monkeypatch)
    _seed_epic(id="issue_epic_1", title="First epic", maturity="approved")
    _seed_epic(id="issue_epic_2", title="Second epic", maturity="proposed")
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset({"*"}), True)
    assert "Epics" in html
    assert "First epic" in html
    assert "Second epic" in html
    assert "maturity-approved" in html
    assert "maturity-proposed" in html
    # each epic links to its issue page
    assert 'href="/engineering/issues/issue_epic_1"' in html
    assert 'href="/engineering/issues/issue_epic_2"' in html


def test_epics_section_leaves_a_declined_epic_out_of_open_epics(monkeypatch):
    """A declined epic keeps state `open` in the Library, so the page reads
    its maturity: it is neither listed nor counted as open (CQ·210)."""
    library_fake.patch(monkeypatch)
    _seed_epic(id="issue_epic_1", title="Approved epic", maturity="approved")
    _seed_epic(id="issue_epic_2", title="Declined epic", maturity="declined")
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset({"*"}), True)
    assert "Approved epic" in html
    assert "Declined epic" not in html
    assert "1 open" in html


def test_epics_section_renders_unset_maturity_badge(monkeypatch):
    library_fake.patch(monkeypatch)
    _seed_epic(id="issue_epic_1", title="No maturity", maturity=None)
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset({"*"}), True)
    assert "maturity-unset" in html


def test_epics_section_shows_recently_resolved(monkeypatch):
    library_fake.patch(monkeypatch)
    _seed_epic(id="issue_epic_open", title="Open epic", state="open")
    _seed_epic(id="issue_epic_done", title="Done epic", state="fixed",
               resolution="fixed", resolved_at=__import__("datetime").datetime(2026, 7, 1))
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset({"*"}), True)
    assert "Recently resolved" in html
    assert "Open epic" in html
    assert "Done epic" in html


def test_epics_section_shows_no_maturity_badge_on_a_resolved_epic(monkeypatch):
    """A resolved epic is done — "maturity not set" on it reads as a gap in
    a plan that already shipped (finding 7)."""
    library_fake.patch(monkeypatch)
    _seed_epic(id="issue_epic_open", title="Open epic", state="open", maturity=None)
    _seed_epic(id="issue_epic_done", title="Done epic", state="fixed", maturity=None,
               resolution="fixed", resolved_at=__import__("datetime").datetime(2026, 7, 1))
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset({"*"}), True)
    open_block, _, resolved_block = html.partition("Recently resolved")
    assert "maturity-unset" in open_block
    assert "maturity" not in resolved_block.split("Done epic")[1].split("</div>")[0]


def test_epics_section_shows_no_epics_empty_state(monkeypatch):
    library_fake.patch(monkeypatch)
    # seed a non-epic item, which must not appear in the epics section
    library_fake.seed_issue(id="issue_bug_1", product="alpha", title="A bug",
                            type="bug", state="open")
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset({"*"}), True)
    assert "No epics for this project." in html


def test_epics_section_renders_unavailable_on_a_library_failure(monkeypatch):
    def _boom():
        raise RuntimeError("Library unreachable")

    monkeypatch.setattr(library_client, "list_issue_items", _boom)
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset({"*"}), True)
    assert "Epics unavailable" in html
    assert "No epics for this project." not in html


def test_epics_section_shows_child_count(monkeypatch):
    """An epic's active work items are counted from the same items list,
    the way issue_build groups by parent_id."""
    library_fake.patch(monkeypatch)
    _seed_epic(id="issue_epic_1", title="Big epic")
    library_fake.seed_issue(id="issue_child_1", product="alpha", title="Child one",
                            type="bug", state="open", parent_id="issue_epic_1")
    library_fake.seed_issue(id="issue_child_2", product="alpha", title="Child two",
                            type="bug", state="open", parent_id="issue_epic_1")
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset({"*"}), True)
    assert "Big epic" in html
    assert "2 work items" in html


def test_epics_section_filters_to_the_projects_scope(tmp_path, monkeypatch):
    """A scoped viewer sees only their project's epics — an epic in a
    project outside scope must not appear."""
    library_fake.patch(monkeypatch)
    _seed_epic(id="issue_epic_alpha", product="alpha", title="Alpha epic")
    _seed_epic(id="issue_epic_other", product="beta", title="Beta epic")
    _stub_fetch(monkeypatch)
    registry = tmp_path / "projects.json"
    # Eligible (active, "convivy", not private) so this test keeps isolating
    # the SCOPE filter it names, rather than detail_html returning None for
    # an unrelated reason.
    registry.write_text(
        '{"alpha": {"crew": "alpha", "lifecycle": "active", "entity": "convivy", '
        '"repos": ["alpha"]}}')
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    html = p.detail_html("alpha", frozenset({"alpha"}), False)
    assert "Alpha epic" in html
    assert "Beta epic" not in html


def test_epics_section_only_lists_this_projects_epics(monkeypatch):
    """Only the project's own epics render — another project's epic in
    scope must not appear on this project's page."""
    library_fake.patch(monkeypatch)
    _seed_epic(id="issue_epic_alpha", product="alpha", title="Alpha epic")
    _seed_epic(id="issue_epic_beta", product="beta", title="Beta epic")
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset({"*"}), True)
    assert "Alpha epic" in html
    assert "Beta epic" not in html


# --- Course section: get_course fallback (CQ·161 revise round 3) ------------


def test_course_section_falls_back_to_the_list_record_when_get_course_raises(monkeypatch):
    """`_course_for` degrades a single course's `get_course` detail call to
    its `list_courses` record rather than taking the section down — the same
    discipline `chart_house_build._course_rows` applies
    (`test_one_courses_detail_failing_degrades_that_row_and_not_the_others`).
    The bare record carries entries with whatever state/maturity `list_courses`
    serves, so the section renders them rather than "Course unavailable" or
    a 500."""
    library_fake.patch(monkeypatch)
    library_fake.seed_course(
        id="course_1", product="alpha", title="Ship it",
        entries=[
            {"issue_id": "i1", "state": "fixed", "title": "Foundation"},
            {"issue_id": "i2", "state": "open", "title": "Walls", "maturity": "approved"},
        ],
    )

    def _boom(cid):
        raise RuntimeError("Library unreachable")

    monkeypatch.setattr(library_client, "get_course", _boom)
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "Foundation" in html
    assert "Walls" in html
    assert "step-done" in html
    assert "step-approved" in html
    assert "Course unavailable" not in html
    # the rest of the page still renders rather than 500ing
    assert "No bead on file for this project yet." in html


# --- Epics section: folds past _SHOW_FIRST (CQ projects-page-lists-collapse) -


def test_epics_section_folds_open_epics_past_show_first(monkeypatch):
    """A state's list past `_SHOW_FIRST` folds under "N more" (`_fold_rows`)
    rather than dropping anything, so every epic stays on the page."""
    library_fake.patch(monkeypatch)
    for i in range(p._SHOW_FIRST + 3):
        _seed_epic(id=f"issue_epic_{i}", title=f"Open epic {i}", state="open")
    _, body = p._epics_section(("alpha",), frozenset({"*"}), dt.datetime(2026, 7, 17))
    assert '<details class="proj-fold"><summary>3 more</summary>' in body
    for i in range(p._SHOW_FIRST + 3):
        assert f"Open epic {i}" in body


def test_epics_section_shows_no_fold_when_at_the_cap(monkeypatch):
    library_fake.patch(monkeypatch)
    for i in range(p._SHOW_FIRST):
        _seed_epic(id=f"issue_epic_{i}", title=f"Open epic {i}", state="open")
    _, body = p._epics_section(("alpha",), frozenset({"*"}), dt.datetime(2026, 7, 17))
    assert "proj-fold" not in body


# --- Epics section: project-to-repo mapping (CQ·161 revise round 3) ---------


def test_epics_section_matches_epics_through_the_repo_alias(monkeypatch):
    """An epic's `product` is a project slug, not always the same string as
    the page's GitHub repo name — "bosun" is the Bosun's product key but the
    page is `/projects/agent-platform`. The match goes through
    `_product_on_page`, the same match the Course section uses, so the page
    shows this project's epics rather than none at all."""
    library_fake.patch(monkeypatch)
    _seed_epic(id="issue_epic_bosun", product="bosun", title="Bosun epic")
    _seed_epic(id="issue_epic_alpha", product="alpha", title="Alpha epic")
    _stub_fetch(monkeypatch, repos=("agent-platform",))
    html = p.detail_html("bosun", frozenset({"*"}), True)
    assert "Bosun epic" in html
    assert "Alpha epic" not in html


def test_a_home_repo_page_shows_its_products_epics_and_release_notes(tmp_path, monkeypatch):
    """Steward's Course reached /projects/substrate (now /projects/steward)
    through its home repo while its epics and release notes did not, so one
    page disagreed with itself (CQ·189 review)."""
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({
        "steward": {"repos": ["substrate"], "home_dir": "<root>/substrate",
                    "lifecycle": "active", "entity": "convivy"},
        "alpha": {"repos": ["alpha"], "home_dir": "<root>/alpha",
                  "lifecycle": "active", "entity": "convivy"}}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    library_fake.patch(monkeypatch)
    _seed_epic(id="issue_epic_steward", product="steward", title="Steward epic")
    _seed_epic(id="issue_epic_alpha", product="alpha", title="Alpha epic")
    _stub_fetch(monkeypatch, repos=("substrate",))
    html = p.detail_html("steward", frozenset({"*"}), True)
    assert "Steward epic" in html
    assert "Alpha epic" not in html
    assert p._products_for_repo("substrate") == ["steward"]
    assert p._products_for_repo("not-a-home-repo") == ["not-a-home-repo"]


# --- /projects index (CQ·197) -----------------------------------------------


def test_live_html_lists_exactly_the_active_convivy_and_nyh_units(tmp_path, monkeypatch):
    """None that is personal, private or archived appears — a personal-entity
    unit with `private` unset is one case, since `personal-ask` leaves that
    field unset on purpose and must still be excluded by the entity check
    alone."""
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({
        "alpha": _unit(entity="convivy", display="Alpha", repos=["alpha"]),
        "nyh-thing": _unit(entity="nyh", display="Nyh Thing", repos=["nyh-thing"]),
        "personal-ask": {"lifecycle": "active", "entity": "personal",
                         "display": "Personal Ask", "repos": ["personal-ask"]},
        "secret": _unit(entity="convivy", private=True, display="Secret", repos=["secret-repo"]),
        "retired": _unit(entity="convivy", lifecycle="archived", display="Retired",
                         repos=["retired-repo"]),
    }))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    html = p.live_html(frozenset(), True)
    assert 'href="/projects/alpha"' in html
    assert 'href="/projects/nyh-thing"' in html
    assert 'href="/projects/personal-ask"' not in html
    assert 'href="/projects/secret"' not in html
    assert 'href="/projects/retired"' not in html


def test_live_html_links_stay_in_the_fleet_nav(tmp_path, monkeypatch):
    """The detail page carries the fleet nav now (2026-11-15, design-critic
    problem 1, the operator approved), so the index no longer opens it in a new tab."""
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({"alpha": _unit(repos=["alpha"])}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    html = p.live_html(frozenset(), True)
    assert 'target="_blank"' not in html and 'rel="noopener"' not in html


def test_live_html_scoped_viewer_sees_only_their_own_units(tmp_path, monkeypatch):
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({
        "alpha": _unit(repos=["alpha"]), "beta": _unit(repos=["beta"])}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    html = p.live_html(frozenset({"alpha"}), False)
    assert 'href="/projects/alpha"' in html
    assert 'href="/projects/beta"' not in html


# --- the per-unit page rejoins the fleet nav (CQ·197, folded into Projects
# 2026-11-15, design-critic problem 1, the operator approved) ------------------------


def test_detail_html_carries_the_fleet_navigation_and_no_standalone_header(tmp_path, monkeypatch):
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({"alpha": _unit(repos=["alpha"])}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert '<nav class="atelier-nav"' in html
    assert "standalone-rail" not in html
    assert 'href="/"' in html  # the brand mark still links back to Orient's home
    assert 'href="/projects" aria-current="page"' in html
    assert 'aria-label="Projects navigation"' in html


def test_open_prs_aggregate_across_a_multi_repo_unit(tmp_path, monkeypatch):
    """A two-repo unit shows pull requests from both (CQ·197)."""
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({"alpha": _unit(repos=["alpha", "alpha-landing"])}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))

    def _list_pr_state(**kw):
        return [_pr_row(repo="convivy/alpha", number=1),
                _pr_row(repo="convivy/alpha-landing", number=2)]

    monkeypatch.setattr(library_client, "list_pr_state", _list_pr_state)
    monkeypatch.setattr(library_client, "list_review_records", lambda *a, **kw: _approved_records())
    monkeypatch.setattr(p, "_bead_doc", lambda name: None)
    monkeypatch.setattr(p, "_knowledge_history", lambda name: [])
    p._cache.clear()
    html = p.detail_html("alpha", frozenset(), True)
    assert "alpha #1" in html
    assert "alpha-landing #2" in html


# --- /projects index static fallback (CQ·160 revise round 2) --------------


def test_the_projects_static_fallback_names_no_project(tmp_path, monkeypatch):
    """Revise round 2 on PR #395: `project_build.build_static()` writes the
    `/projects` index's static fallback, served by server.py to whichever
    viewer's live render failed. Rendered for an empty scope, so it must name
    no project — a scoped viewer served this fallback during a Library stall
    must not see another project's name. Same discipline as
    `chart_house_build.build_static`'s own fallback test."""
    # Two ELIGIBLE units (active, "convivy", not private), so a non-empty
    # scope would name them. build_static() renders for an empty scope, so
    # none appear — the eligibility check alone is not why.
    registry = tmp_path / "projects.json"
    registry.write_text(
        '{"alpha": {"crew": "alpha", "lifecycle": "active", "entity": "convivy", "repos": ["alpha"]},'
        ' "beta": {"crew": "beta", "lifecycle": "active", "entity": "convivy", "repos": ["beta"]}}')
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    monkeypatch.setattr(p.paths, "STATE_ROOT", tmp_path)
    p.build_static()
    written = (tmp_path / "site" / "projects.html").read_text(encoding="utf-8")
    for name in ("alpha", "beta"):
        assert f'href="/projects/{name}"' not in written
        assert f'<span class="proj-index-slug">{name}</span>' not in written
    assert "Live view unavailable" in written


# --- Changelog and release-notes sections (CQ·162, issue_01M57NRWGBNNXNP72GF1EXY3B5) ---


def _seed_changelog(**kw):
    defaults = dict(id="sig_cl_1", source="co", kind="changelog", actor="alpha-co",
                     ingested_by="agent-platform", product="alpha", stream="alpha",
                     body="Shipped the thing.")
    defaults.update(kw)
    return library_fake.seed_signal(**defaults)


def _seed_release_note(**kw):
    defaults = dict(id="sig_rn_1", source="release-notes", kind="release_note",
                     actor="operator@example.com", ingested_by="agent-platform",
                     product="alpha", stream="v1.0.0", body="What's new.")
    defaults.update(kw)
    return library_fake.seed_signal(**defaults)


def test_changelog_section_shows_only_this_products_entries(monkeypatch):
    library_fake.patch(monkeypatch)
    _seed_changelog(id="sig_cl_alpha", product="alpha", stream="alpha",
                    body="ALPHA-CHANGELOG-ENTRY")
    _seed_changelog(id="sig_cl_beta", product="beta", stream="beta",
                    body="BETA-CHANGELOG-ENTRY")
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset({"*"}), True)
    assert "ALPHA-CHANGELOG-ENTRY" in html
    assert "BETA-CHANGELOG-ENTRY" not in html


def test_changelog_section_drops_unauthored_github_rows(monkeypatch):
    """Same `source=="co"` filter `/engineering/changelog` applies
    (ARCH-411) — the git-derived row is raw material for changelog-drain,
    never shown as an entry."""
    library_fake.patch(monkeypatch)
    _seed_changelog(id="sig_cl_authored", source="co", body="AUTHORED-ENTRY")
    _seed_changelog(id="sig_cl_github", source="github", actor="operator-gh",
                    body="RAW-GITHUB-MERGE-ROW")
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset({"*"}), True)
    assert "AUTHORED-ENTRY" in html
    assert "RAW-GITHUB-MERGE-ROW" not in html


def test_changelog_section_reads_the_repo_name_not_the_course_alias(monkeypatch):
    """The Bosun's changelog entries are filed under `agent-platform`, its
    repo name, though its Course and epics are filed under `bosun`. Keying
    this section by `bosun` showed an empty changelog on
    `/projects/agent-platform` over 163 live entries."""
    library_fake.patch(monkeypatch)
    _seed_changelog(id="sig_cl_ap", product="agent-platform", stream="agent-platform",
                    body="AGENT-PLATFORM-CHANGELOG-ENTRY")
    _seed_changelog(id="sig_cl_alpha", product="alpha", stream="alpha",
                    body="ALPHA-CHANGELOG-ENTRY")
    _stub_fetch(monkeypatch, repos=("agent-platform",))
    html = p.detail_html("bosun", frozenset({"*"}), True)
    assert "AGENT-PLATFORM-CHANGELOG-ENTRY" in html
    assert "ALPHA-CHANGELOG-ENTRY" not in html
    assert '/engineering/changelog?product=agent-platform' in html
    assert '/engineering/changelog?product=bosun' not in html


def test_changelog_section_empty_state(monkeypatch):
    library_fake.patch(monkeypatch)
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset({"*"}), True)
    assert "No changelog entries for this project yet." in html
    assert '/engineering/changelog?product=alpha' in html


def test_changelog_section_unavailable_on_a_library_failure(monkeypatch):
    def _boom(**kw):
        raise RuntimeError("Library unreachable")

    monkeypatch.setattr(library_client, "list_signals", _boom)
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset({"*"}), True)
    assert "Changelog unavailable" in html
    # the rest of the page still renders rather than 500ing
    assert "No bead on file for this project yet." in html


def test_release_notes_section_shows_only_this_products_entries(monkeypatch):
    library_fake.patch(monkeypatch)
    _seed_release_note(id="sig_rn_alpha", product="alpha", stream="v1.0.0",
                       body="ALPHA-RELEASE-NOTE")
    _seed_release_note(id="sig_rn_beta", product="beta", stream="v2.0.0",
                       body="BETA-RELEASE-NOTE")
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset({"*"}), True)
    assert "ALPHA-RELEASE-NOTE" in html
    assert "BETA-RELEASE-NOTE" not in html


def test_release_notes_section_matches_through_the_repo_alias(monkeypatch):
    library_fake.patch(monkeypatch)
    _seed_release_note(id="sig_rn_bosun", product="bosun", stream="v1.0.0",
                       body="BOSUN-RELEASE-NOTE")
    _seed_release_note(id="sig_rn_alpha", product="alpha", stream="v1.0.0",
                       body="ALPHA-RELEASE-NOTE")
    _stub_fetch(monkeypatch, repos=("agent-platform",))
    html = p.detail_html("bosun", frozenset({"*"}), True)
    assert "BOSUN-RELEASE-NOTE" in html
    assert "ALPHA-RELEASE-NOTE" not in html
    assert '/products/release-notes?product=bosun' in html
    assert '/products/release-notes?product=agent-platform' not in html


def test_release_notes_section_empty_state(monkeypatch):
    library_fake.patch(monkeypatch)
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset({"*"}), True)
    assert "No release notes for this project yet." in html
    assert '/products/release-notes?product=alpha' in html


def test_release_notes_section_unavailable_on_a_library_failure(monkeypatch):
    def _boom(**kw):
        raise RuntimeError("Library unreachable")

    monkeypatch.setattr(library_client, "list_signals", _boom)
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset({"*"}), True)
    assert "Release notes unavailable" in html
    assert "No bead on file for this project yet." in html


def test_products_for_repo_is_identity_for_an_unaliased_project():
    assert p._products_for_repo("alpha") == ["alpha"]


def test_products_for_repo_resolves_the_bosun_alias():
    assert p._products_for_repo("agent-platform") == ["bosun"]


# --- Spend and CI sections (CQ·199, epic E28, issue_01M7EH110VTET6GTY3JYN4MCBW item 3) ---


def _fixed_now(monkeypatch, when: dt.datetime) -> None:
    """Pins `project_build`'s own `utcnow()` so a spend/CI window boundary
    can be tested against a known clock, rather than the real one."""
    monkeypatch.setattr(p, "utcnow", lambda: when)


def _run(product: str, cost_usd: float, produced_at: dt.datetime, *, run="r"):
    return library_client.FinishedRun(
        signal_id=f"sig-{run}", product=product, run=run, persona=None, repo=product,
        work_item=None, model="m", cost=library_client.FinishedRunCost(
            usd=cost_usd, tokens=None, by_model=None),
        outcome=None, produced_at=produced_at, ingested_at=produced_at)


_NOW = dt.datetime(2026, 11, 15, 12, 0, 0)


def test_spend_section_sums_7_and_30_day_windows(monkeypatch):
    _fixed_now(monkeypatch, _NOW)
    monkeypatch.setattr(library_client, "list_finished_runs", lambda since, until=None: [
        _run("alpha", 1.0, _NOW - dt.timedelta(days=3), run="r1"),
        _run("alpha", 2.0, _NOW - dt.timedelta(days=20), run="r2"),
    ])
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "$1.00" in html and "trailing 7 days" in html
    assert "$3.00" in html and "trailing 30 days" in html


def test_spend_section_includes_a_run_exactly_on_the_7_day_boundary(monkeypatch):
    """Window membership is inclusive at its edge (`>=`), matching
    `library_client.list_finished_runs`'s own `since <= ts` rule."""
    _fixed_now(monkeypatch, _NOW)
    monkeypatch.setattr(library_client, "list_finished_runs", lambda since, until=None: [
        _run("alpha", 5.0, _NOW - dt.timedelta(days=7), run="boundary"),
    ])
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "$5.00" in html
    # Once in the Spend tile's value, once in its note ("over 30d"), and once
    # each in the section's 7- and 30-day rows.
    assert html.count("$5.00") == 4


def test_spend_section_excludes_a_run_just_outside_the_7_day_boundary(monkeypatch):
    _fixed_now(monkeypatch, _NOW)
    monkeypatch.setattr(library_client, "list_finished_runs", lambda since, until=None: [
        _run("alpha", 5.0, _NOW - dt.timedelta(days=7, seconds=1), run="just-outside"),
    ])
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "no spend recorded</span><span class=\"proj-row-meta\">trailing 7 days" in html
    assert "$5.00" in html  # still counted in the wider 30-day figure


def test_spend_section_no_spend_recorded_when_the_unit_has_no_runs(monkeypatch):
    _fixed_now(monkeypatch, _NOW)
    monkeypatch.setattr(library_client, "list_finished_runs", lambda since, until=None: [])
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    # Once in the Spend tile's value, and once each in the section's 7- and
    # 30-day rows.
    assert html.count("no spend recorded") == 3
    assert "Spend unavailable" not in html


def test_spend_section_unavailable_on_a_library_failure(monkeypatch):
    def _boom(since, until=None):
        raise RuntimeError("Library unreachable")

    _fixed_now(monkeypatch, _NOW)
    monkeypatch.setattr(library_client, "list_finished_runs", _boom)
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "Spend unavailable" in html
    # the rest of the page still renders rather than 500ing
    assert "No bead on file for this project yet." in html


def test_spend_section_reads_the_unit_slug_not_its_repos(monkeypatch):
    """The cost rollup is keyed by unit (`bosun`, `svc`), so a unit whose only
    repository is named otherwise still shows its spend, and a run filed under
    a repository name is not the unit's."""
    _fixed_now(monkeypatch, _NOW)
    monkeypatch.setattr(library_client, "list_finished_runs", lambda since, until=None: [
        _run("alpha", 4.0, _NOW - dt.timedelta(days=2), run="r1"),
        _run("alpha-repo", 9.0, _NOW - dt.timedelta(days=2), run="r2"),
    ])
    _stub_fetch(monkeypatch, repos=("alpha-repo",))
    html = p.detail_html("alpha", frozenset(), True)
    assert html.count("$4.00") == 4
    assert "$9.00" not in html and "$13.00" not in html


def test_spend_section_shows_for_a_unit_with_no_repo(monkeypatch):
    _fixed_now(monkeypatch, _NOW)
    monkeypatch.setattr(library_client, "list_finished_runs", lambda since, until=None: [
        _run("alpha", 2.0, _NOW - dt.timedelta(days=2))])
    _stub_fetch(monkeypatch, repo_exists=False, repos=())
    html = p.detail_html("alpha", frozenset(), True)
    assert html.count("$2.00") == 4


def _ci_meta(status: str, repo: str = "alpha", run: int = 1) -> dict:
    return {"status": status, "run_number": run,
            "run_url": f"https://github.com/convivy/{repo}/actions/runs/{run}"}


def _seed_ci(**kw):
    defaults = dict(id="sig_ci_1", source="ci", kind="test-result", actor="ci-bot",
                    ingested_by="ci-bot", product="alpha", stream="ci",
                    body="", meta=_ci_meta("pass"))
    defaults.update(kw)
    if "produced_at" in defaults and "ingested_at" not in defaults:
        defaults["ingested_at"] = defaults["produced_at"]
    return library_fake.seed_signal(**defaults)


def test_ci_section_shows_the_latest_run_and_the_30_day_pass_rate(monkeypatch):
    _fixed_now(monkeypatch, _NOW)
    library_fake.patch(monkeypatch)
    _seed_ci(id="sig_ci_pass", produced_at=_NOW - dt.timedelta(days=1), meta=_ci_meta("pass", run=2))
    _seed_ci(id="sig_ci_fail", produced_at=_NOW - dt.timedelta(days=2), meta=_ci_meta("fail", run=1))
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "pass" in html and "50% passing" in html and "2 runs over 30d" in html
    assert 'href="https://github.com/convivy/alpha/actions/runs/2"' in html


def test_ci_section_no_ci_for_a_repo_with_no_records_in_30_days(monkeypatch):
    _fixed_now(monkeypatch, _NOW)
    library_fake.patch(monkeypatch)
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "no CI" in html


def test_ci_section_excludes_a_record_just_outside_the_30_day_window(monkeypatch):
    _fixed_now(monkeypatch, _NOW)
    library_fake.patch(monkeypatch)
    _seed_ci(id="sig_ci_too_old", produced_at=_NOW - dt.timedelta(days=30, seconds=1))
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "no CI" in html


def test_ci_section_excludes_a_record_produced_before_the_window_but_ingested_inside(monkeypatch):
    _fixed_now(monkeypatch, _NOW)
    library_fake.patch(monkeypatch)
    _seed_ci(id="sig_ci_late", produced_at=_NOW - dt.timedelta(days=31),
             ingested_at=_NOW - dt.timedelta(days=1))
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "no CI" in html


def test_ci_section_includes_a_record_exactly_on_the_30_day_boundary(monkeypatch):
    _fixed_now(monkeypatch, _NOW)
    library_fake.patch(monkeypatch)
    _seed_ci(id="sig_ci_boundary", produced_at=_NOW - dt.timedelta(days=30))
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "no CI" not in html
    assert "100% passing" in html


def test_ci_section_unavailable_on_a_library_failure(monkeypatch):
    def _boom(**kw):
        raise RuntimeError("Library unreachable")

    _fixed_now(monkeypatch, _NOW)
    monkeypatch.setattr(library_client, "iter_signals", _boom)
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "CI unavailable" in html
    assert "No bead on file for this project yet." in html


def test_ci_section_hidden_behind_no_repo_declared(monkeypatch):
    _fixed_now(monkeypatch, _NOW)
    monkeypatch.setattr(library_client, "iter_signals",
                        lambda **kw: (_ for _ in ()).throw(
                            AssertionError("should not read CI with no repo")))
    _stub_fetch(monkeypatch, repo_exists=False, repos=())
    html = p.detail_html("alpha", frozenset(), True)
    assert "nothing to read CI for" in html


def test_ci_section_groups_the_units_records_by_the_repo_their_run_link_names(monkeypatch):
    """A record's product is the unit; its repository is in its run link. The
    `library` unit's records hold both `library`'s and `knowledge`'s runs."""
    _fixed_now(monkeypatch, _NOW)
    library_fake.patch(monkeypatch)
    _seed_ci(id="sig_ci_a", produced_at=_NOW - dt.timedelta(days=1), meta=_ci_meta("pass", "alpha", 1))
    _seed_ci(id="sig_ci_b1", produced_at=_NOW - dt.timedelta(days=1), meta=_ci_meta("fail", "second-repo", 2))
    _seed_ci(id="sig_ci_b2", produced_at=_NOW - dt.timedelta(days=2), meta=_ci_meta("pass", "second-repo", 3))
    _seed_ci(id="sig_ci_other_unit", product="beta", produced_at=_NOW - dt.timedelta(days=1),
             meta=_ci_meta("fail", "alpha", 4))
    _stub_fetch(monkeypatch, repos=("alpha", "second-repo"))
    html = p.detail_html("alpha", frozenset(), True)
    assert html.count('<span class="proj-row-ref mono">alpha</span>') == 1
    assert html.count('<span class="proj-row-ref mono">second-repo</span>') == 1
    assert "100% passing &middot; 1 run over 30d" in html
    assert "50% passing &middot; 2 runs over 30d" in html


def _timed_meta(status: str, duration_s, run: int) -> dict:
    meta = _ci_meta(status, run=run)
    if duration_s is not None:
        meta["duration_s"] = duration_s
    return meta


def test_ci_section_shows_the_median_duration_over_the_timed_runs_only(monkeypatch):
    """Only runs captured since the Bosun's CI timing change carry
    `duration_s`, so the median covers those and says how many there are."""
    _fixed_now(monkeypatch, _NOW)
    library_fake.patch(monkeypatch)
    for n, d in enumerate([60, 300, 120, None], start=1):
        _seed_ci(id=f"sig_ci_t{n}", produced_at=_NOW - dt.timedelta(days=n),
                 meta=_timed_meta("pass", d, n))
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "median 2m00s over 3 timed runs" in html
    assert "4 runs over 30d" in html


def test_ci_section_median_of_an_even_count_is_the_midpoint(monkeypatch):
    _fixed_now(monkeypatch, _NOW)
    library_fake.patch(monkeypatch)
    for n, d in enumerate([60, 120], start=1):
        _seed_ci(id=f"sig_ci_e{n}", produced_at=_NOW - dt.timedelta(days=n),
                 meta=_timed_meta("pass", d, n))
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "median 1m30s over 2 timed runs" in html


def test_ci_section_reads_duration_not_recorded_when_no_run_is_timed(monkeypatch):
    _fixed_now(monkeypatch, _NOW)
    library_fake.patch(monkeypatch)
    _seed_ci(id="sig_ci_untimed", produced_at=_NOW - dt.timedelta(days=1))
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset(), True)
    assert "duration not recorded" in html
    assert "median" not in html


def test_running_the_module_as_a_script_writes_the_static_fallback(monkeypatch, tmp_path):
    """serve.sh runs `project_build.py` as a script at startup. With its
    `__main__` block above `_CSS`, `build_static()` read `_CSS` before it was
    assigned and the fallback went unbuilt on every restart (CQ·173)."""
    import runpy

    import paths
    library_fake.patch(monkeypatch)
    monkeypatch.setattr(paths, "STATE_ROOT", tmp_path)
    runpy.run_path(p.__file__, run_name="__main__")
    assert (tmp_path / "site" / "projects.html").read_text(encoding="utf-8")


# --- Velocity section (CQ·198, epic E28) ------------------------------------


def _velocity_data(history=None, generated_at="2026-07-17T00:00:00"):
    return {"windows": {}, "bucket_order": [], "notes": [], "generated_at": generated_at,
            "history": history if history is not None else []}


def test_velocity_section_shows_this_weeks_score_and_the_weekly_trend():
    data = _velocity_data(history=[
        {"week": "2026-07-06", "buckets": {"Alpha": 40.0}},
        {"week": "2026-07-13", "buckets": {"Alpha": 55.0}},
    ])
    html = p._velocity_section(data, False, "Alpha")
    assert "55" in html
    assert "2026-07-06" in html and "2026-07-13" in html
    assert "40" in html


def test_velocity_section_no_bucket_in_the_newest_report_reads_no_velocity_recorded():
    """The newest report is what decides it — a bucket that's dropped out of
    the latest week reads as "no velocity recorded" even though it still
    has older history, never a stale trend with no current score."""
    data = _velocity_data(history=[
        {"week": "2026-07-06", "buckets": {"Alpha": 40.0}},
        {"week": "2026-07-13", "buckets": {"Other": 10.0}},
    ])
    html = p._velocity_section(data, False, "Alpha")
    assert "No velocity recorded for this project." in html


def test_velocity_section_a_scoreless_bucket_reads_no_velocity_recorded():
    data = _velocity_data(history=[
        {"week": "2026-07-06", "buckets": {"Alpha": 40.0}},
        {"week": "2026-07-13", "buckets": {"Alpha": None}},
    ])
    html = p._velocity_section(data, False, "Alpha")
    assert "No velocity recorded for this project." in html
    assert "40" not in html


def test_velocity_section_no_history_at_all_reads_no_velocity_recorded():
    html = p._velocity_section(_velocity_data(history=[], generated_at=""), False, "Alpha")
    assert "No velocity recorded for this project." in html


def test_velocity_section_unavailable_on_a_library_failure():
    html = p._velocity_section(None, True, "Alpha")
    assert "Velocity unavailable" in html
    assert "No velocity recorded for this project." not in html


def test_velocity_section_escapes_the_week_label():
    data = _velocity_data(history=[{"week": "<script>x</script>", "buckets": {"Alpha": 1.0}}])
    html = p._velocity_section(data, False, "Alpha")
    assert "<script>x</script>" not in html


def test_velocity_tile_shows_the_direction_arrow():
    data = _velocity_data(history=[
        {"week": "2026-07-06", "buckets": {"Alpha": 55.0}},
        {"week": "2026-07-13", "buckets": {"Alpha": 40.0}},
    ])
    glance = p._velocity_glance(data, "Alpha")
    tile = p._velocity_tile(glance, False)
    assert tile["value"] == "40"
    assert "55" in tile["note"] and "▼" in tile["note"]
    assert tile["state"] == "muted"


def test_velocity_tile_unavailable_on_a_failed_read():
    tile = p._velocity_tile(None, True)
    assert tile["value"] == "unavailable" and tile["state"] == "err"


# --- Recently finished: work items (CQ·198, epic E28) -----------------------


def test_recent_resolved_items_filters_to_the_units_own_product_and_window(monkeypatch):
    library_fake.patch(monkeypatch)
    now = dt.datetime(2026, 7, 17, 12, 0, 0)
    library_fake.seed_issue(id="in-window", product="alpha", title="In window", type="bug",
                            state="fixed", resolved_at=now - dt.timedelta(days=3))
    library_fake.seed_issue(id="too-old", product="alpha", title="Too old", type="bug",
                            state="fixed", resolved_at=now - dt.timedelta(days=8))
    library_fake.seed_issue(id="other-product", product="beta", title="Other product", type="bug",
                            state="fixed", resolved_at=now - dt.timedelta(days=1))
    library_fake.seed_issue(id="still-open", product="alpha", title="Still open", type="bug",
                            state="open")
    items = p._recent_resolved_items("alpha", now)
    assert [it.id for it in items] == ["in-window"]


def test_recent_resolved_items_boundary_is_inclusive_of_exactly_seven_days(monkeypatch):
    library_fake.patch(monkeypatch)
    now = dt.datetime(2026, 7, 17, 12, 0, 0)
    library_fake.seed_issue(id="at-edge", product="alpha", title="At edge", type="bug",
                            state="fixed", resolved_at=now - dt.timedelta(days=7))
    library_fake.seed_issue(id="past-edge", product="alpha", title="Past edge", type="bug",
                            state="fixed", resolved_at=now - dt.timedelta(days=7, seconds=1))
    items = p._recent_resolved_items("alpha", now)
    assert [it.id for it in items] == ["at-edge"]


def test_recent_resolved_items_excludes_a_future_resolved_at(monkeypatch):
    """A clock skew between this host and the Library must not count a
    future `resolved_at` as "this week" — the same guard `waypoints.
    _passed_within` applies to a passed waypoint."""
    library_fake.patch(monkeypatch)
    now = dt.datetime(2026, 7, 17, 12, 0, 0)
    library_fake.seed_issue(id="future", product="alpha", title="Future", type="bug",
                            state="fixed", resolved_at=now + dt.timedelta(days=1))
    assert p._recent_resolved_items("alpha", now) == []


def test_recent_resolved_items_sorts_newest_first(monkeypatch):
    library_fake.patch(monkeypatch)
    now = dt.datetime(2026, 7, 17, 12, 0, 0)
    library_fake.seed_issue(id="older", product="alpha", title="Older", type="bug",
                            state="fixed", resolved_at=now - dt.timedelta(days=5))
    library_fake.seed_issue(id="newer", product="alpha", title="Newer", type="bug",
                            state="fixed", resolved_at=now - dt.timedelta(days=1))
    items = p._recent_resolved_items("alpha", now)
    assert [it.id for it in items] == ["newer", "older"]


def test_recent_items_html_escapes_the_title(monkeypatch):
    library_fake.patch(monkeypatch)
    now = dt.datetime(2026, 7, 17, 12, 0, 0)
    library_fake.seed_issue(id="i1", product="alpha", title="<script>alert(1)</script>", type="bug",
                            state="fixed", resolved_at=now - dt.timedelta(days=1))
    html = p._recent_items_html("alpha", now)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_recent_items_html_empty_state(monkeypatch):
    library_fake.patch(monkeypatch)
    html = p._recent_items_html("alpha", dt.datetime(2026, 7, 17))
    assert "No work items resolved in the last 7 days." in html


def test_recent_items_html_unavailable_on_a_library_failure(monkeypatch):
    def _boom():
        raise RuntimeError("boom")

    monkeypatch.setattr(library_client, "list_issue_items", _boom)
    html = p._recent_items_html("alpha", dt.datetime(2026, 7, 17))
    assert "Work items unavailable" in html
    assert "No work items resolved in the last 7 days." not in html


# --- Recently finished: merged pull requests (CQ·198, epic E28) -------------


def test_recent_merged_prs_filters_to_the_trailing_seven_days():
    now = dt.datetime(2026, 7, 17, 12, 0, 0)
    in_window = {"merged_at": now - dt.timedelta(days=3)}
    at_edge = {"merged_at": now - dt.timedelta(days=7)}
    too_old = {"merged_at": now - dt.timedelta(days=8)}
    past_edge = {"merged_at": now - dt.timedelta(days=7, seconds=1)}
    kept = p._recent_merged_prs([in_window, at_edge, too_old, past_edge], now)
    assert kept == [in_window, at_edge]


def test_recent_merged_html_no_github_repo():
    html = p._recent_merged_html(False, [], None, dt.datetime(2026, 7, 17))
    assert "No GitHub repo declared" in html


def test_recent_merged_html_unavailable_reuses_the_activity_error():
    error = "The Library could not be reached (RuntimeError). Try again shortly."
    html = p._recent_merged_html(True, [], error, dt.datetime(2026, 7, 17))
    assert error in html


def test_recent_merged_html_empty_state():
    html = p._recent_merged_html(True, [], None, dt.datetime(2026, 7, 17))
    assert "No pull requests merged in the last 7 days." in html


def test_recent_merged_html_populated():
    now = dt.datetime(2026, 7, 17, 12, 0, 0)
    rows = [{"repo": "alpha", "number": 5, "title": "Ship the thing",
            "url": "https://github.com/convivy/alpha/pull/5",
            "merged_at": now - dt.timedelta(days=1), "author": "ann"}]
    html = p._recent_merged_html(True, rows, None, now)
    assert "alpha #5" in html and "Ship the thing" in html


def test_shipped_lists_every_7_day_merge_with_no_cap(monkeypatch):
    """The Library merged 87 pull requests in the seven days to 2026-11-15, so
    the seven-day list must not inherit "Recently merged"'s old cap of
    eight."""
    now = dt.datetime(2026, 7, 17, 12, 0, 0)
    monkeypatch.setattr(p, "utcnow", lambda: now)
    rows = [{"repo": "alpha", "number": n, "title": f"Change {n}",
             "url": f"https://github.com/convivy/alpha/pull/{n}",
             "merged_at": now - dt.timedelta(hours=n), "author": "ann"} for n in range(1, 11)]
    _stub_fetch(monkeypatch, merged_prs=rows)
    html = p.detail_html("alpha", frozenset(), True)
    assert html.count("alpha #10<") == 1
    assert html.count("alpha #1<") == 1


def test_older_merges_fold_under_shipped_without_duplicating_the_7_day_list(monkeypatch):
    """The old standalone "Recently merged" section folds under Shipped as
    the merges OUTSIDE its 7-day list — a merge already shown there must
    never render a second time (finding 1). At or under `_SHOW_FIRST`,
    `_fold_rows` shows them directly with no fold at all."""
    now = dt.datetime(2026, 7, 17, 12, 0, 0)
    monkeypatch.setattr(p, "utcnow", lambda: now)
    recent = [{"repo": "alpha", "number": 1, "title": "Recent one",
              "url": "https://github.com/convivy/alpha/pull/1",
              "merged_at": now - dt.timedelta(days=1), "author": "ann"}]
    older = [{"repo": "alpha", "number": 100 + n, "title": f"Older {n}",
             "url": f"https://github.com/convivy/alpha/pull/{100 + n}",
             "merged_at": now - dt.timedelta(days=10 + n), "author": "bo"} for n in range(1, 4)]
    _stub_fetch(monkeypatch, merged_prs=recent + older)
    html = p.detail_html("alpha", frozenset(), True)
    assert html.count("Recent one") == 1
    for n in range(1, 4):
        assert f"Older {n}" in html


def test_older_merges_fold_omitted_when_there_are_none(monkeypatch):
    now = dt.datetime(2026, 7, 17, 12, 0, 0)
    recent = [{"repo": "alpha", "number": 1, "title": "Recent one",
              "url": "https://github.com/convivy/alpha/pull/1",
              "merged_at": now - dt.timedelta(days=1), "author": "ann"}]
    assert p._older_merged_fold(True, recent, None, now) == ""


def test_fetch_reads_every_merge_in_the_window(monkeypatch):
    seen = {}

    def _merged(repos, limit=p._MERGED_LIMIT):
        seen["limit"] = limit
        return []

    monkeypatch.setattr(p, "_merged_prs", _merged)
    monkeypatch.setattr(p, "_open_prs", lambda repos: [])
    monkeypatch.setattr(p, "_unit_repos", lambda slug: ("alpha",))
    monkeypatch.setattr(p, "_bead_doc", lambda name: None)
    monkeypatch.setattr(p, "_knowledge_history", lambda name: [])
    p._fetch("alpha", force=True)
    assert seen["limit"] is None


def test_detail_html_renders_recently_finished_section(monkeypatch):
    library_fake.patch(monkeypatch)
    now = dt.datetime(2026, 7, 17, 12, 0, 0)
    monkeypatch.setattr(p, "utcnow", lambda: now)
    library_fake.seed_issue(id="i1", product="alpha", title="Shipped the thing", type="bug",
                            state="fixed", resolved_at=now - dt.timedelta(days=1))
    _stub_fetch(monkeypatch, merged_prs=[
        {"repo": "alpha", "number": 9, "title": "Fix the bug",
         "url": "https://github.com/convivy/alpha/pull/9",
         "merged_at": now - dt.timedelta(days=2), "author": "bo"}])
    html = p.detail_html("alpha", frozenset(), True)
    assert "Shipped the thing" in html
    assert "alpha #9" in html


# --- Now: crew sessions (CQ·198, epic E28) -----------------------------------


def _session(**kw):
    base = dict(session="co-1", crew="alpha", state="working", alive=True, progressing=True,
               last_event_age=10.0, ctx_pct=20.0, agent_run_count=0,
               working_on_text="building the thing", working_on_age=5.0, working_on_stale=False)
    base.update(kw)
    return library_client.LiveSessionRecord(**base)


def test_now_sessions_html_shows_the_working_on_line_for_a_whole_fleet_viewer(monkeypatch):
    result = library_client.LiveSessionsResult(
        sessions=[_session()], available=True, reason=None,
        generated_at=dt.datetime(2026, 7, 17))
    monkeypatch.setattr(library_client, "list_live_sessions", lambda: result)
    html = p._now_sessions_html(("alpha",), True)
    assert "building the thing" in html
    assert "co-1" in html


def test_now_sessions_html_hides_the_text_from_a_scoped_viewer(monkeypatch):
    """`working_on` is free text (CQ·89, constraint 1) — a scoped viewer sees
    the session exists but never its content, matching /crews."""
    result = library_client.LiveSessionsResult(
        sessions=[_session()], available=True, reason=None, generated_at=None)
    monkeypatch.setattr(library_client, "list_live_sessions", lambda: result)
    html = p._now_sessions_html(("alpha",), False)
    assert "building the thing" not in html
    assert "shown to the whole-fleet view only" in html
    # crews_build styles `.cr .cr-sess-quiet`, so the label needs a `.cr` ancestor.
    assert html.index('<div class="cr">') < html.index('class="cr-sess-quiet"')


def test_now_sessions_html_drops_a_session_attributed_to_another_repo(monkeypatch):
    result = library_client.LiveSessionsResult(
        sessions=[_session(crew="beta")], available=True, reason=None, generated_at=None)
    monkeypatch.setattr(library_client, "list_live_sessions", lambda: result)
    html = p._now_sessions_html(("alpha",), True)
    assert "No crew session is running right now." in html


def test_now_sessions_html_empty_state(monkeypatch):
    result = library_client.LiveSessionsResult(sessions=[], available=True, reason=None, generated_at=None)
    monkeypatch.setattr(library_client, "list_live_sessions", lambda: result)
    html = p._now_sessions_html(("alpha",), True)
    assert "No crew session is running right now." in html


def test_now_sessions_html_unavailable_on_a_library_failure(monkeypatch):
    def _boom():
        raise RuntimeError("boom")

    monkeypatch.setattr(library_client, "list_live_sessions", _boom)
    html = p._now_sessions_html(("alpha",), True)
    assert "Crew session unavailable" in html


def test_now_sessions_html_degraded_names_the_reason(monkeypatch):
    result = library_client.LiveSessionsResult(
        sessions=[], available=False, reason="register unreachable", generated_at=None)
    monkeypatch.setattr(library_client, "list_live_sessions", lambda: result)
    html = p._now_sessions_html(("alpha",), True)
    assert "register unreachable" in html
    # A failed read is an error state, never an empty one.
    assert 'class="error-state"' in html and "empty-state" not in html


# --- Now: live dispatched runs (CQ·198, epic E28) ----------------------------


def _live_run(**kw):
    base = dict(run_id="r1", agent="deck-coder", task="ship the thing",
               started_at=dt.datetime(2026, 7, 17), repo="alpha", worktree=None, pid=None,
               parent_run=None, holds=[])
    base.update(kw)
    return library_client.LiveRunRecord(**base)


def test_now_runs_html_shows_agent_and_task(monkeypatch):
    result = library_client.LiveRunsResult(
        runs=[_live_run()], available=True, reason=None,
        generated_at=dt.datetime(2026, 7, 17), stale_after_seconds=None, count=1)
    monkeypatch.setattr(library_client, "list_live_runs", lambda: result)
    html = p._now_runs_html(("alpha",))
    assert "deck-coder" in html
    assert "ship the thing" in html


def test_now_runs_html_drops_a_run_attributed_to_another_repo(monkeypatch):
    result = library_client.LiveRunsResult(
        runs=[_live_run(repo="beta")], available=True, reason=None,
        generated_at=None, stale_after_seconds=None, count=1)
    monkeypatch.setattr(library_client, "list_live_runs", lambda: result)
    html = p._now_runs_html(("alpha",))
    assert "No runs on foot right now." in html


def test_now_runs_html_empty_state(monkeypatch):
    result = library_client.LiveRunsResult(
        runs=[], available=True, reason=None, generated_at=None, stale_after_seconds=None, count=0)
    monkeypatch.setattr(library_client, "list_live_runs", lambda: result)
    html = p._now_runs_html(("alpha",))
    assert "No runs on foot right now." in html


def test_now_runs_html_unavailable_on_a_library_failure(monkeypatch):
    def _boom():
        raise RuntimeError("boom")

    monkeypatch.setattr(library_client, "list_live_runs", _boom)
    html = p._now_runs_html(("alpha",))
    assert "Live runs unavailable" in html


def test_now_runs_html_degraded_names_the_reason(monkeypatch):
    result = library_client.LiveRunsResult(
        runs=[], available=False, reason="Bosun not answering",
        generated_at=None, stale_after_seconds=None, count=0)
    monkeypatch.setattr(library_client, "list_live_runs", lambda: result)
    html = p._now_runs_html(("alpha",))
    assert "Bosun not answering" in html
    assert 'class="error-state"' in html and "empty-state" not in html


# --- Now: open pull requests (CQ·198, epic E28) ------------------------------


def test_now_open_prs_html_populated():
    pr = mq._classify(_pr_row(number=1, title="t", repo="convivy/alpha"), _approved_records())
    html = p._now_open_prs_html(True, [pr], None)
    assert "#1" in html


def test_now_open_prs_html_empty_state():
    html = p._now_open_prs_html(True, [], None)
    assert "No open pull requests." in html


def test_now_open_prs_html_no_github_repo():
    html = p._now_open_prs_html(False, [], None)
    assert "No GitHub repo declared" in html


def test_now_open_prs_html_unavailable_reuses_the_activity_error():
    error = "The Library could not be reached (RuntimeError). Try again shortly."
    html = p._now_open_prs_html(True, [], error)
    assert error in html


# --- the three new sections on the full page (CQ·198, epic E28) -------------


def test_detail_html_renders_the_three_new_section_headings(monkeypatch):
    _stub_fetch(monkeypatch)
    monkeypatch.setattr(p.velocity_build, "load", lambda: _velocity_data(history=[], generated_at=""))
    monkeypatch.setattr(library_client, "list_issue_items", lambda: [])
    monkeypatch.setattr(library_client, "list_live_sessions", lambda: library_client.LiveSessionsResult(
        sessions=[], available=True, reason=None, generated_at=None))
    monkeypatch.setattr(library_client, "list_live_runs", lambda: library_client.LiveRunsResult(
        runs=[], available=True, reason=None, generated_at=None, stale_after_seconds=None, count=0))
    html = p.detail_html("alpha", frozenset(), True)
    assert "<h2>Velocity</h2>" in html
    assert 'id="shipped"' in html and "Shipped" in html
    assert '<h2>Now <span class="note">' in html


def test_detail_html_escapes_a_session_name_in_the_now_heading_and_tile(monkeypatch):
    """A session's name is free text from the Library's GET /sessions, and the
    Now note carries it into both the tile and the section heading (security
    review, PR #452). Notes are plain text, so neither place may show a
    double-escaped separator either."""
    _stub_fetch(monkeypatch)
    monkeypatch.setattr(p.velocity_build, "load", lambda: _velocity_data(history=[], generated_at=""))
    monkeypatch.setattr(library_client, "list_issue_items", lambda: [])
    monkeypatch.setattr(library_client, "list_live_sessions", lambda: library_client.LiveSessionsResult(
        sessions=[_session(session="<script>alert(1)</script>")], available=True, reason=None,
        generated_at=None))
    monkeypatch.setattr(library_client, "list_live_runs", lambda: library_client.LiveRunsResult(
        runs=[], available=True, reason=None, generated_at=None, stale_after_seconds=None, count=0))
    html = p.detail_html("alpha", frozenset(), True)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt; working" in html
    assert "&amp;middot;" not in html


# --- Glance tiles (CQ project-page-glance-redesign) -------------------------
#
# Each tile's pure builder is tested directly here, against the already-
# fetched data `_page` would pass it — the same fixtures the section tests
# above use, not a second mini-fixture language.


def _course_record(entries, product="alpha", title="Ship it"):
    return library_client.CourseRecord(
        id="course_1", product=product, title=title, status="live", version=1,
        entries=entries, created_by="co", created_at=None, updated_by="co", updated_at=None)


def test_course_tile_is_warn_when_a_step_awaits_signoff():
    course = _course_record([
        library_client.CourseEntry(issue_id="i1", state="open", maturity="proposed",
                                   specification="do the thing")])
    glance = p._course_glance(course, dt.datetime(2026, 7, 17))
    tile = p._course_tile(glance, False)
    assert tile["state"] == "warn" and "awaits you" in tile["note"]


def test_course_tile_is_ok_when_a_step_is_done_and_none_await():
    course = _course_record([library_client.CourseEntry(issue_id="i1", state="fixed")])
    glance = p._course_glance(course, dt.datetime(2026, 7, 17))
    tile = p._course_tile(glance, False)
    assert tile["state"] == "ok" and tile["value"] == "1 / 1"


def test_course_tile_is_muted_when_nothing_is_done_or_awaiting():
    course = _course_record([library_client.CourseEntry(issue_id="i1", state="open",
                                                         maturity="approved")])
    glance = p._course_glance(course, dt.datetime(2026, 7, 17))
    tile = p._course_tile(glance, False)
    assert tile["state"] == "muted"


def test_course_tile_is_muted_with_no_live_course():
    glance = p._course_glance(None, dt.datetime(2026, 7, 17))
    tile = p._course_tile(glance, False)
    assert tile["state"] == "muted" and tile["value"] == "no Course"


def test_course_tile_is_unavailable_on_a_failed_read():
    tile = p._course_tile(p._course_glance(None, dt.datetime(2026, 7, 17)), True)
    assert tile["value"] == "unavailable" and tile["state"] == "err"


def test_pr_tile_is_ok_when_every_open_pr_is_cleared():
    pr = mq._classify(_pr_row(number=1, ci_conclusion="success", mergeable="clean"), _approved_records())
    tile = p._pr_tile(True, [pr], [], None, dt.datetime(2026, 7, 17))
    assert tile["state"] == "ok" and tile["value"] == "1 open"


def test_pr_tile_is_err_when_an_open_pr_is_blocked():
    pr = mq._classify(_pr_row(number=1, ci_conclusion="failure"), _approved_records())
    tile = p._pr_tile(True, [pr], [], None, dt.datetime(2026, 7, 17))
    assert tile["state"] == "err"


def test_pr_tile_is_muted_with_no_repo():
    tile = p._pr_tile(False, [], [], None, dt.datetime(2026, 7, 17))
    assert tile["state"] == "muted" and tile["value"] == "no repo"


def test_pr_tile_is_unavailable_on_a_failed_read():
    tile = p._pr_tile(True, [], [], "The Library could not be reached (RuntimeError).",
                      dt.datetime(2026, 7, 17))
    assert tile["value"] == "unavailable" and tile["state"] == "err"


def _ci_info(status: str, total: int = 1) -> dict:
    passing = total if status == "pass" else 0
    return {"latest": types.SimpleNamespace(meta={"status": status},
                                            produced_at=None, ingested_at=None),
            "pass_rate": passing / total, "total": total, "median_s": None, "timed": 0}


def test_ci_tile_is_err_when_any_repo_is_failing():
    tile = p._ci_tile({"alpha": _ci_info("fail"), "beta": _ci_info("pass")}, True, False)
    assert tile["state"] == "err" and tile["value"] == "failing"


def test_ci_tile_is_ok_when_every_repo_is_passing():
    tile = p._ci_tile({"alpha": _ci_info("pass"), "beta": _ci_info("pass")}, True, False)
    assert tile["state"] == "ok" and tile["value"] == "passing"


def test_ci_tile_is_muted_with_no_records_in_the_window():
    tile = p._ci_tile({"alpha": None}, True, False)
    assert tile["state"] == "muted" and tile["value"] == "no CI"


def test_ci_tile_is_muted_with_no_repo():
    tile = p._ci_tile({}, False, False)
    assert tile["state"] == "muted" and tile["value"] == "no CI"


def test_ci_tile_is_unavailable_on_a_failed_read():
    tile = p._ci_tile({}, True, True)
    assert tile["value"] == "unavailable" and tile["state"] == "err"


def test_now_tile_is_ok_when_a_session_is_working():
    result = library_client.LiveSessionsResult(
        sessions=[_session(crew="alpha", state="working", alive=True)],
        available=True, reason=None, generated_at=None)
    glance = p._now_glance(("alpha",), result, None)
    tile = p._now_tile(glance, None, True, [], None)
    assert tile["state"] == "ok" and tile["value"] == "working"


def test_now_tile_is_ok_with_a_live_run_and_no_working_session():
    runs_result = library_client.LiveRunsResult(
        runs=[_live_run(repo="alpha")], available=True, reason=None,
        generated_at=None, stale_after_seconds=None, count=1)
    glance = p._now_glance(("alpha",), None, runs_result)
    tile = p._now_tile(glance, None, True, [], None)
    assert tile["state"] == "ok" and "1 run" in tile["note"]
    # The value reads "working"; the note must not say "quiet" beside it.
    assert tile["value"] == "working" and "quiet" not in tile["note"]


def test_now_tile_is_muted_when_quiet():
    glance = p._now_glance(("alpha",), None, None)
    tile = p._now_tile(glance, None, True, [], None)
    assert tile["state"] == "muted" and tile["value"] == "quiet"


def test_now_tile_is_unavailable_on_a_failed_read():
    glance = p._now_glance(("alpha",), None, None)
    tile = p._now_tile(glance, "the Library could not be reached", True, [], None)
    assert tile["value"] == "unavailable" and tile["state"] == "err"
    assert tile["note"] == "the Library could not be reached"


def test_spend_tile_is_muted_regardless_of_amount():
    spend = {"spend_7": {"cost_usd": 4.0, "runs": 1}, "spend_30": {"cost_usd": 10.0, "runs": 3}}
    tile = p._spend_tile(spend, False)
    assert tile["state"] == "muted" and tile["value"] == "$4.00"
    assert "$10.00" in tile["note"]


def test_spend_tile_no_spend_recorded():
    spend = {"spend_7": None, "spend_30": None}
    tile = p._spend_tile(spend, False)
    assert tile["value"] == "no spend recorded" and tile["state"] == "muted"


def test_spend_tile_is_unavailable_on_a_failed_read():
    tile = p._spend_tile(None, True)
    assert tile["value"] == "unavailable" and tile["state"] == "err"


# --- /projects index leak guard (ARCH-228) -----------------------------------


def test_index_leak_guard_never_names_an_out_of_scope_projects_repo(tmp_path, monkeypatch):
    """Every fleet-wide read `live_html` makes answers for EVERY registry
    project, including ones outside this viewer's own scope. A row must be
    built by looking up the visible unit's own slug/repos — never by
    iterating the read's own keys — or a private project's repo name could
    ride along in a public unit's row."""
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({
        "alpha": _unit(repos=["alpha"], display="Alpha"),
        "secret": _unit(private=True, repos=["secret-repo"], display="Secret"),
    }))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    # Fleet-wide reads that answer for EVERY project, "secret" included —
    # exactly the shape a real Library/registry read takes.
    monkeypatch.setattr(p.waypoints, "fetch_courses", lambda: [
        library_client.CourseRecord(id="c1", product="secret", title="Secret course",
                                    status="live", version=1,
                                    entries=[library_client.CourseEntry(issue_id="i1", state="open")],
                                    created_by="co", created_at=None, updated_by="co", updated_at=None)])
    monkeypatch.setattr(p.merge_queue_build, "cached_open_prs",
                        lambda: [mq._classify(_pr_row(repo="convivy/secret-repo", number=1), _approved_records())])
    monkeypatch.setattr(p.chart_house_build, "_merge_counts_by_repo", lambda: {"secret-repo": 9})
    monkeypatch.setattr(library_client, "list_live_sessions", lambda: library_client.LiveSessionsResult(
        sessions=[_session(crew="secret")], available=True, reason=None, generated_at=None))
    monkeypatch.setattr(p.chart_house_build, "_cost_rollup", lambda: {"secret": {"cost_usd": 1.0, "runs": 1}})
    html = p.live_html(frozenset({"alpha"}), False)
    assert "Secret" not in html
    assert "secret-repo" not in html
    assert "secret" not in html


# --- Deck theme on the project site (CQ·202) --------------------------------

_LIGHT = {"accent": "#2A6F97", "on_accent": "#FFFFFF", "wash": "#E3EEF5", "on_wash": "#173F57"}
_DARK = {"accent": "#6FB3D9", "on_accent": "#0B1A24", "wash": "#14262F", "on_wash": "#A9D3EA"}


def _stub_library_routes(monkeypatch, *, palette=None, projects=None):
    """Answer `_request` for the two theme routes with the Library's own
    envelopes (library#380): `themes` null until Deck writes, `projects` {}."""
    def _request(path, params=None, **kw):
        if path == "/themes/palette":
            return {"catalog": None, "themes": palette, "digest": None,
                    "updated_at": None, "updated_by": None}
        if path == "/themes/projects":
            return {"projects": projects or {}}
        raise AssertionError(f"unexpected Library path {path}")
    monkeypatch.setattr(library_client, "_request", _request)


def test_get_theme_palette_answers_empty_while_deck_has_written_nothing(monkeypatch):
    _stub_library_routes(monkeypatch, palette=None)
    assert library_client.get_theme_palette() == {}


def test_get_theme_palette_drops_a_theme_that_is_not_hex_or_incomplete(monkeypatch):
    """The colours go into a <style> block, so a value that is not #rrggbb
    must not survive the read."""
    _stub_library_routes(monkeypatch, palette={
        "harbor": {"light": _LIGHT, "dark": _DARK},
        "inject": {"light": {**_LIGHT, "accent": "red;}</style><script>x()</script>"},
                   "dark": _DARK},
        "half": {"light": _LIGHT},
        "short": {"light": {**_LIGHT, "wash": "#FFF"}, "dark": _DARK},
    })
    assert library_client.get_theme_palette() == {"harbor": {"light": _LIGHT, "dark": _DARK}}


def test_get_project_themes_maps_slug_to_theme_name(monkeypatch):
    _stub_library_routes(monkeypatch, projects={
        "alpha": {"theme": "harbor", "source": "crews-d", "updated_at": None, "updated_by": "deck"},
        "beta": {"theme": None, "source": "hash"},
    })
    assert library_client.get_project_themes() == {"alpha": "harbor"}


def _stub_themes(monkeypatch, *, palette=None, projects=None):
    """Stub the two theme reads alone, so the rest of the page renders as it
    does in every other detail_html test here."""
    monkeypatch.setattr(library_client, "get_theme_palette", lambda: palette or {})
    monkeypatch.setattr(library_client, "get_project_themes", lambda: projects or {})


def test_detail_html_sets_brand_tokens_from_the_units_theme_in_light_and_dark(monkeypatch):
    _stub_fetch(monkeypatch)
    _stub_themes(monkeypatch, palette={"harbor": {"light": _LIGHT, "dark": _DARK}},
                 projects={"alpha": "harbor"})
    html = p.detail_html("alpha", frozenset(), True)
    light = (":root{--brand:#2A6F97;--on-brand:#FFFFFF;"
             "--brand-wash:#E3EEF5;--brand-ink:#173F57;}")
    dark = ('[data-theme="dark"]{--brand:#6FB3D9;--on-brand:#0B1A24;'
            '--brand-wash:#14262F;--brand-ink:#A9D3EA;}')
    # After the design system's own tokens, light before dark, so each wins
    # in its own mode.
    assert html.index("--brand:#E85533;") < html.index(light) < html.index(dark)


def test_detail_html_keeps_orients_brand_tokens_without_a_theme_name(monkeypatch):
    _stub_fetch(monkeypatch)
    _stub_themes(monkeypatch, palette={"harbor": {"light": _LIGHT, "dark": _DARK}},
                 projects={"beta": "harbor"})
    html = p.detail_html("alpha", frozenset(), True)
    assert "#2A6F97" not in html
    assert "--brand:#E85533;" in html


def test_theme_css_is_empty_for_a_theme_the_palette_lacks(monkeypatch):
    _stub_themes(monkeypatch, palette={}, projects={"alpha": "harbor"})
    assert p._theme_css("alpha") == ""


def test_detail_html_renders_with_orients_tokens_when_the_theme_read_fails(monkeypatch):
    _stub_fetch(monkeypatch)
    def _raise():
        raise urllib.error.URLError("down")
    monkeypatch.setattr(library_client, "get_project_themes", _raise)
    assert p._theme_css("alpha") == ""
    html = p.detail_html("alpha", frozenset(), True)
    assert "No bead on file for this project yet." in html
    assert "--brand:#E85533;" in html


# --- index state chip on a failed read (reviewer, PR #452) -----------------


def test_index_state_chip_reports_a_failed_courses_read_rather_than_no_course():
    assert p._index_state_chip(None, None, courses_unavailable=True) == ("chip-err", "Course unavailable")
    assert p._index_state_chip(None, None) == ("chip-muted", "no Course")


def test_index_state_chip_reports_a_failed_cost_read_when_spend_decides_the_chip():
    uncharted = _course_record([])
    assert p._index_state_chip(uncharted, None, cost_unavailable=True) == ("chip-err", "spend unavailable")
    assert p._index_state_chip(uncharted, None) == ("chip-muted", "not yet specified")


def test_index_state_chip_ignores_a_failed_cost_read_when_spend_does_not_decide():
    awaiting = _course_record([
        library_client.CourseEntry(issue_id="i1", state="open", maturity="proposed",
                                   specification="do the thing")])
    assert p._index_state_chip(awaiting, None, cost_unavailable=True) == ("chip-warn", "awaits your sign-off")


def test_older_merged_fold_counts_every_older_merge_and_shows_the_newest_seven():
    """The 90-day fold is one closed fold with the true count and the newest
    `_SHOW_FIRST` rows, never every older merge: rendering them all put 1,397
    rows on one live page."""
    now = dt.datetime(2026, 7, 17)
    merged = [{"repo": "alpha", "number": n, "title": f"t{n}",
               "url": f"https://github.com/convivy/alpha/pull/{n}",
               "merged_at": now - dt.timedelta(days=10 + n), "author": "ann"} for n in range(11)]
    html = p._older_merged_fold(True, merged, None, now)
    assert "11 more merged in the last 90 days · newest 7 shown" in html
    assert html.count('class="proj-row"') == 7


# --- Now tile on a run register that did not answer -------------------------


def _detail_with_now_reads(monkeypatch, sessions_result, runs_result):
    _stub_fetch(monkeypatch)
    monkeypatch.setattr(p.velocity_build, "load", lambda: _velocity_data(history=[], generated_at=""))
    monkeypatch.setattr(library_client, "list_issue_items", lambda: [])
    monkeypatch.setattr(library_client, "list_live_sessions", lambda: sessions_result)
    monkeypatch.setattr(library_client, "list_live_runs", lambda: runs_result)
    return p.detail_html("alpha", frozenset(), True)


def _now_tile_in(html):
    tile = re.search(r'<a class="glance-tile gt-(\w+)"[^>]*>\s*<div class="gt-label">Now</div>'
                     r'\s*<div class="gt-value">([^<]*)</div>', html)
    return tile.group(1), tile.group(2)


def test_now_tile_is_unavailable_when_the_run_register_did_not_answer(monkeypatch):
    """A 200 with `available: False` (live, 2026-11-15: GET /sessions timed
    out at the run register) must not read as a quiet project."""
    sessions = library_client.LiveSessionsResult(
        sessions=[], available=False, reason="timed out", generated_at=None)
    runs = library_client.LiveRunsResult(
        runs=[], available=True, reason=None, generated_at=None, stale_after_seconds=None, count=0)
    html = _detail_with_now_reads(monkeypatch, sessions, runs)
    assert _now_tile_in(html) == ("err", "unavailable")
    # The Library answered, so the note names the run register instead.
    assert "the run register did not answer" in html


def test_now_tile_still_reads_working_from_a_live_run_when_sessions_are_unavailable(monkeypatch):
    """Guards the fix's exemption: a read that did answer and shows the unit
    working outranks an unavailable read beside it. It passes on main too,
    which never marked this case unavailable; it fails if `_page` passes the
    unavailable note to `_now_tile` regardless of `now_glance["working"]`
    (checked by removing that condition, PR #453 round 2)."""
    sessions =library_client.LiveSessionsResult(
        sessions=[], available=False, reason="timed out", generated_at=None)
    runs = library_client.LiveRunsResult(
        runs=[_live_run(repo="alpha")], available=True, reason=None, generated_at=None,
        stale_after_seconds=None, count=1)
    assert _now_tile_in(_detail_with_now_reads(monkeypatch, sessions, runs)) == ("ok", "working")


# --- _fold_rows / page lists collapse to _SHOW_FIRST (operator, 2026-11-16) --


def test_fold_rows_at_zero_rows():
    assert p._fold_rows([]) == ""


def test_fold_rows_at_exactly_show_first_rows_has_no_fold():
    rows = [f"<r{i}/>" for i in range(p._SHOW_FIRST)]
    assert p._fold_rows(rows) == "".join(rows)


def test_fold_rows_past_show_first_folds_the_rest():
    rows = [f"<r{i}/>" for i in range(p._SHOW_FIRST + 1)]
    assert p._fold_rows(rows) == (
        "".join(rows[:p._SHOW_FIRST])
        + '<details class="proj-fold"><summary>1 more</summary>'
        + rows[p._SHOW_FIRST] + '</details>')


def test_detail_html_opens_changelog_before_course_and_folds_a_dozen_recent_merges(monkeypatch):
    """Changelog and Release notes open directly under Now, ahead of Course
    (the operator, 2026-11-16: changelogs and release notes are key to
    understanding a project) — and a list of merged pull requests past
    `_SHOW_FIRST` folds like every other list on the page rather than
    scrolling on."""
    library_fake.patch(monkeypatch)
    now = dt.datetime(2026, 7, 17, 12, 0, 0)
    monkeypatch.setattr(p, "utcnow", lambda: now)
    merged = [{"repo": "alpha", "number": n, "title": f"Change {n}",
              "url": f"https://github.com/convivy/alpha/pull/{n}",
              "merged_at": now - dt.timedelta(hours=n), "author": "ann"} for n in range(1, 13)]
    _stub_fetch(monkeypatch, merged_prs=merged)
    html = p.detail_html("alpha", frozenset(), True)
    assert html.index("<h2>Changelog") < html.index("<h2>Course")
    assert '<details class="proj-fold"><summary>5 more</summary>' in html
    for n in range(1, 13):
        assert f"Change {n}" in html


def test_index_spend_cell_reads_no_runs_for_a_project_absent_from_the_rollup():
    """Every finished-run record names its project, so a project with no
    rollup row ran nothing in the window; the cell says so rather than
    implying an attribution fault (CQ·204)."""
    assert p._index_spend_cell({}, None) == "no runs"
    assert p._index_spend_cell(None, None) == "unavailable"
    assert p._index_spend_cell({"x": {}}, {"cost_usd": 2.5, "runs": 1}) == "$2.50"


# --- What it runs (CQ·201) ---------------------------------------------------


def _seed_deploy(*, id, component="alpha", product="alpha", actor="deploy-watch",
                 commit="a" * 40, version="-", deployed_at="2026-11-18T19:24:34Z"):
    return library_fake.seed_signal(
        id=id, source=actor, kind="deploy_success", actor=actor, ingested_by=actor,
        product=product, stream=actor,
        body=(f"kind=deploy_success product={product} component={component} "
              f"commit={commit} version={version} deployed_at={deployed_at}"),
        ingested_at=p._parse_utc(deployed_at))


def _seed_deploy_failure(*, id, body, at, product="alpha", actor="deploy-watch"):
    return library_fake.seed_signal(
        id=id, source=actor, kind="deploy_failure", actor=actor, ingested_by=actor,
        product=product, stream=actor, body=body, ingested_at=p._parse_utc(at))


def test_what_it_runs_shows_the_newest_deploy_per_component(monkeypatch):
    """The row carries the newest success's commit and time, never an older one."""
    library_fake.patch(monkeypatch)
    _seed_deploy(id="d_old", commit="1" * 40, deployed_at="2026-11-15T10:00:00Z")
    _seed_deploy(id="d_new", commit="2" * 40, deployed_at="2026-11-18T19:24:34Z")
    note, body = p._what_it_runs_section(("alpha",))
    assert note == "1 component"
    assert "2222222" in body and "1111111" not in body
    assert "2026-11-18 12:24" in body  # 19:24 UTC in MST


def test_what_it_runs_matches_by_component_repo_not_product_slug(monkeypatch):
    """Deck's records say product=deck while its unit's repo is convivy-deck:
    the component names the repo, so the row lands on the unit anyway, and a
    record whose component is another unit's repo never does."""
    library_fake.patch(monkeypatch)
    _seed_deploy(id="d_deck", component="alpha", product="not-the-unit-slug", commit="3" * 40)
    _seed_deploy(id="d_other", component="beta", product="alpha", commit="4" * 40)
    _, body = p._what_it_runs_section(("alpha",))
    assert "3333333" in body and "4444444" not in body


def test_a_release_record_is_labelled_as_a_release_beside_the_live_deploy(monkeypatch):
    """A Builder release record says what a release contains, not what runs, so
    it is its own row and says so, and the live deploy keeps its own row."""
    library_fake.patch(monkeypatch)
    _seed_deploy(id="d_rel", actor=p._RELEASE_RECORD_ACTOR, commit="5" * 40, version="v0.7.1",
                 deployed_at="2026-11-14T19:09:40Z")
    _seed_deploy(id="d_live", commit="6" * 40, deployed_at="2026-11-18T19:25:06Z")
    _, body = p._what_it_runs_section(("alpha",))
    assert "in Builder release v0.7.1" in body
    assert body.index("6666666") < body.index("5555555"), "newest first"


def test_a_newer_failure_from_the_same_producer_shows_beside_the_build_it_left(monkeypatch):
    library_fake.patch(monkeypatch)
    _seed_deploy(id="d_ok", commit="7" * 40, deployed_at="2026-11-18T10:00:00Z")
    _seed_deploy_failure(id="f_old", body="OLDER-FAILURE", at="2026-11-17T10:00:00Z")
    _seed_deploy_failure(id="f_new", body="kind=deploy_stall app=alpha reason=ci_failed",
                         at="2026-11-18T11:00:00Z")
    _seed_deploy_failure(id="f_other_app", body="kind=deploy_stall app=beta reason=x",
                         at="2026-11-18T12:00:00Z")
    _seed_deploy_failure(id="f_other_actor", body="OTHER-PRODUCER", at="2026-11-18T12:00:00Z",
                         actor="someone-else")
    _, body = p._what_it_runs_section(("alpha",))
    assert "Newer deploy failure" in body and "reason=ci_failed" in body
    assert "OLDER-FAILURE" not in body
    assert "app=beta" not in body
    assert "OTHER-PRODUCER" not in body


def test_a_project_with_no_deploy_record_never_reads_as_not_deployed(monkeypatch):
    """The section reads the record store, not the deployment: Selector and
    Vivy were both deployed on 2026-11-18 by rails that write no record. So
    no record reads as exactly that, and the page never says "not deployed"."""
    library_fake.patch(monkeypatch)
    _stub_fetch(monkeypatch)
    note, body = p._what_it_runs_section(("alpha",))
    assert note == "no deploy record yet"
    assert "No deploy record yet" in body
    html = p.detail_html("alpha", frozenset({"*"}), True)
    assert "not deployed" not in html.lower()


def test_what_it_runs_is_unavailable_on_a_library_failure_and_the_page_still_renders(monkeypatch):
    def _boom(**kw):
        raise RuntimeError("Library unreachable")

    monkeypatch.setattr(library_client, "list_signals", _boom)
    _stub_fetch(monkeypatch)
    html = p.detail_html("alpha", frozenset({"*"}), True)
    assert "What it runs unavailable" in html
    assert "No deploy record yet" not in html
    assert 'id="what-it-runs"' in html


def test_a_free_text_failure_never_shows_under_a_sibling_components_row(monkeypatch):
    """In a unit of two repos, a failure keyed to product alpha (home repo
    alpha) attaches to alpha's row and never to alpha-api's (round 1 on #459)."""
    library_fake.patch(monkeypatch)
    _seed_deploy(id="d_a", component="alpha", commit="8" * 40, deployed_at="2026-11-18T10:00:00Z")
    _seed_deploy(id="d_b", component="alpha-api", commit="9" * 40, deployed_at="2026-11-18T10:00:00Z")
    _seed_deploy_failure(id="f_free", body="FREE-TEXT-FAILURE", at="2026-11-18T11:00:00Z")
    rows = p._deploy_rows(("alpha", "alpha-api"))
    by_component = {r["component"]: r for r in rows}
    assert by_component["alpha"]["failure"] is not None
    assert by_component["alpha-api"]["failure"] is None


def test_an_unparseable_deployed_at_falls_back_to_the_ingest_time(monkeypatch):
    library_fake.patch(monkeypatch)
    library_fake.seed_signal(
        id="d_bad", source="deploy-watch", kind="deploy_success", actor="deploy-watch",
        ingested_by="deploy-watch", product="alpha", stream="deploy-watch",
        body="kind=deploy_success product=alpha component=alpha commit=" + "b" * 40
             + " version=- deployed_at=not-a-time",
        ingested_at=p._parse_utc("2026-11-18T19:00:00Z"))
    (row,) = p._deploy_rows(("alpha",))
    assert row["deployed_at"] == p._parse_utc("2026-11-18T19:00:00Z")


def test_two_records_at_the_same_time_give_one_row(monkeypatch):
    """A tie on deployed_at keeps the first record the Library lists, which
    is the newest ingested, and never renders the component twice."""
    library_fake.patch(monkeypatch)
    _seed_deploy(id="d_t1", commit="c" * 40, deployed_at="2026-11-18T10:00:00Z")
    _seed_deploy(id="d_t2", commit="d" * 40, deployed_at="2026-11-18T10:00:00Z")
    rows = p._deploy_rows(("alpha",))
    assert len(rows) == 1


# --- marketing documents (CQ·205) -------------------------------------------


def _seed_marketing(**kw):
    d = {"id": "alpha/marketing/email-30", "project": "alpha", "kind": "marketing",
         "title": "Campaign email: 30 days after the stay"}
    d.update(kw)
    return library_fake.seed_reference_doc(**d)


def test_marketing_docs_lists_only_this_projects_team_marketing_documents(monkeypatch):
    library_fake.patch(monkeypatch)
    _seed_marketing(id="alpha/marketing/b", title="B email")
    _seed_marketing(id="alpha/marketing/a", title="A email", status="draft")
    _seed_marketing(id="beta/marketing/x", project="beta", title="Other project")
    _seed_marketing(id="alpha/decisions/y", kind="decision", title="Not marketing")
    _seed_marketing(id="alpha/marketing/hidden", title="Not team", audience=["operator", "coder"])
    _seed_marketing(id="alpha/marketing/old", title="Archived", status="archived")
    assert [d.id for d in p._marketing_docs("alpha")] == ["alpha/marketing/a", "alpha/marketing/b"]


def test_marketing_docs_drops_an_archived_row_the_route_returns(monkeypatch):
    """The fake drops archived rows itself, as the route does, so this hands
    one over directly to pin the status filter in `_marketing_docs`."""
    doc = library_client.ReferenceDocument(
        id="alpha/marketing/old", source_ref="projects/alpha/marketing/old.md", kind="marketing",
        project="alpha", title="Old", status="archived", topics=[], audience=["team"],
        last_reviewed=None, updated_at=None)
    monkeypatch.setattr(library_client, "list_reference_documents", lambda **k: [doc])
    assert p._marketing_docs("alpha") == []


def test_marketing_docs_follow_the_registry_alias(tmp_path, monkeypatch):
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({
        "convivy-deck": {"repos": ["convivy-deck"], "kb_project": "deck"}}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    doc = library_client.ReferenceDocument(
        id="deck/marketing/m", source_ref="projects/deck/marketing/m.md", kind="marketing",
        project="deck", title="Deck copy", status="current", topics=[], audience=["team"],
        last_reviewed=None, updated_at=None)
    monkeypatch.setattr(library_client, "list_reference_documents", lambda **k: [doc])
    assert [d.id for d in p._marketing_docs("convivy-deck")] == ["deck/marketing/m"]


def test_detail_html_lists_marketing_documents_linking_to_the_editor_page(monkeypatch):
    library_fake.patch(monkeypatch)
    _stub_fetch(monkeypatch)
    _seed_marketing(title="Thank you <b>email</b>")
    _seed_marketing(id="alpha/marketing/hidden", title="Secret plan", audience=["operator"])
    html = p.detail_html("alpha", frozenset(), True)
    assert 'id="marketing"' in html
    assert "Marketing documents" in html
    assert 'href="/reference/doc/alpha/marketing/email-30"' in html
    assert "Thank you &lt;b&gt;email&lt;/b&gt;" in html
    assert "1 document" in html
    assert "Secret plan" not in html


def test_detail_html_omits_the_section_for_a_project_with_no_marketing_documents(monkeypatch):
    library_fake.patch(monkeypatch)
    _stub_fetch(monkeypatch)
    _seed_marketing(id="beta/marketing/x", project="beta", title="Other project")
    html = p.detail_html("alpha", frozenset(), True)
    assert 'id="marketing"' not in html
    assert "Other project" not in html


def test_detail_html_marketing_section_reads_unavailable_on_a_library_failure(monkeypatch):
    def _boom(**kw):
        raise urllib.error.URLError("connection refused")

    _stub_fetch(monkeypatch)
    monkeypatch.setattr(library_client, "list_reference_documents", _boom)
    html = p.detail_html("alpha", frozenset(), True)
    assert "Marketing documents unavailable" in html


def test_marketing_docs_sort_numbers_by_value():
    titles = ["about 11 months", "30 days", "about 6 months", "about 18 months"]
    assert sorted(titles, key=p._natural_key) == [
        "30 days", "about 6 months", "about 11 months", "about 18 months"]


def test_the_index_strips_a_black_box_crews_spend_and_names_the_group(tmp_path, monkeypatch):
    """The /projects index lists several projects side by side, so a
    black-box crew's runs leave its own spend cell (CQ·213): a public crew
    marked `reporting: "black-box"` reads "in the black-box total" rather
    than its dollar figure or "no runs", and a plain crew keeps its own."""
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({
        "alpha": _unit(repos=["alpha"], display="Alpha"),
        "asky": {**_unit(repos=["asky"], display="Asky"), "reporting": "black-box"},
    }))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    monkeypatch.setattr(p.waypoints, "fetch_courses", lambda: [])
    monkeypatch.setattr(p.merge_queue_build, "cached_open_prs", lambda: [])
    monkeypatch.setattr(p.chart_house_build, "_merge_counts_by_repo", lambda: {})
    monkeypatch.setattr(library_client, "list_live_sessions", lambda: library_client.LiveSessionsResult(
        sessions=[], available=True, reason=None, generated_at=None))
    monkeypatch.setattr(p.chart_house_build, "_cost_rollup", lambda: {
        "alpha": {"cost_usd": 3.0, "runs": 1}, "asky": {"cost_usd": 7.5, "runs": 2}})
    html = p.live_html(frozenset({"*"}), True)
    assert "$3.00" in html
    assert "$7.50" not in html
    assert "in the black-box total" in html
