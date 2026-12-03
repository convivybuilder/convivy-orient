"""Render tests for review_record_build.py — one review record's own page at
/engineering/reviews/<record_id> (CQ·212).

The scope fence (`detail_html` answering None for "no such record", for a
Library 404, and for a record outside the viewer's scope alike) is pinned
here at the builder level; tests/test_server.py pins the route's 404 on top
of it.
"""
from __future__ import annotations

import pytest

import library_client
import library_fake
import review_record_build

_ORIENT = "github:convivy/convivy-orient"
_ALPHA = frozenset({"alpha"})
_BETA = frozenset({"beta"})
_WHOLE_FLEET = frozenset({"*"})


@pytest.fixture
def db(monkeypatch):
    library_fake.patch(monkeypatch)
    yield


def test_a_record_in_scope_renders_verdict_prose_and_findings(db):
    library_fake.seed_review_record(
        id="rev_in", repo_identity=_ORIENT, pr=350, role="reviewer",
        verdict="APPROVE", reviewed_ref="b" * 40, prose="Looks **right**.",
        findings=[{"file": "x.py", "summary": "off by one"}], product="alpha")
    html = review_record_build.detail_html("rev_in", _ALPHA)
    assert html is not None
    assert "reviewer" in html and "APPROVE" in html
    assert "<strong>right</strong>" in html
    assert "x.py" in html and "off by one" in html


def test_a_record_in_another_product_is_not_found(db):
    library_fake.seed_review_record(
        id="rev_other", repo_identity=_ORIENT, pr=350, role="reviewer",
        verdict="APPROVE", reviewed_ref="b" * 40, product="beta")
    assert review_record_build.detail_html("rev_other", _ALPHA) is None


def test_a_null_product_record_is_not_found_for_a_scoped_viewer(db):
    library_fake.seed_review_record(
        id="rev_null", repo_identity=_ORIENT, pr=350, role="reviewer",
        verdict="APPROVE", reviewed_ref="b" * 40, product=None)
    assert review_record_build.detail_html("rev_null", _ALPHA) is None


def test_a_null_product_record_is_found_for_a_whole_fleet_viewer(db):
    library_fake.seed_review_record(
        id="rev_null2", repo_identity=_ORIENT, pr=350, role="reviewer",
        verdict="APPROVE", reviewed_ref="b" * 40, product=None)
    html = review_record_build.detail_html("rev_null2", _WHOLE_FLEET)
    assert html is not None and "reviewer" in html


def test_a_missing_record_is_none(db):
    assert review_record_build.detail_html("rev_missing", _ALPHA) is None


def test_a_missing_and_an_out_of_scope_record_are_indistinguishable(db):
    """Both answer None — `server.py` turns both into the identical 404, so
    neither a guessed id nor one outside scope confirms a record exists."""
    library_fake.seed_review_record(
        id="rev_out", repo_identity=_ORIENT, pr=350, role="reviewer",
        verdict="APPROVE", reviewed_ref="b" * 40, product="beta")
    assert (review_record_build.detail_html("rev_out", _ALPHA) is
            review_record_build.detail_html("rev_missing_too", _ALPHA) is None)


def test_the_page_links_the_github_pull_request(db):
    library_fake.seed_review_record(
        id="rev_link", repo_identity=_ORIENT, pr=350, role="reviewer",
        verdict="APPROVE", reviewed_ref="b" * 40, product="alpha")
    html = review_record_build.detail_html("rev_link", _ALPHA)
    assert 'href="https://github.com/convivy/convivy-orient/pull/350"' in html


def test_a_non_github_repo_identity_names_no_pr_link(db):
    library_fake.seed_review_record(
        id="rev_nogh", repo_identity="gitlab:convivy/alpha", pr=7, role="reviewer",
        verdict="APPROVE", reviewed_ref="b" * 40, product="alpha")
    html = review_record_build.detail_html("rev_nogh", _ALPHA)
    assert html is not None
    assert "href=" not in html.split("PR #7")[0][-80:]


def test_a_library_404_reads_as_none(db, monkeypatch):
    """`get_review_record` returning None for a Library 404 must read exactly
    like a record this fake never seeded — the collapse `library_client`
    performs itself, not something this builder has to re-derive."""
    monkeypatch.setattr(library_client, "get_review_record", lambda record_id: None)
    assert review_record_build.detail_html("rev_404", _ALPHA) is None


def test_a_library_failure_other_than_404_raises(db, monkeypatch):
    def boom(record_id):
        raise RuntimeError("Library unavailable")

    monkeypatch.setattr(library_client, "get_review_record", boom)
    with pytest.raises(RuntimeError):
        review_record_build.detail_html("rev_boom", _ALPHA)
