#!/usr/bin/env python3.11
"""/engineering/reviews/<record_id> — one review record's own page (CQ·212).

Under the Bosun's E31, a pull request comment carries only the review verdict
and a link to the full review, because GitHub is where a reviewer's comment
lands but the Library is where the record lives, and the Library has no
public hostname. The link points here instead: Orient already sits behind
Cloudflare Access at the team site, reachable from any machine the operator
opens GitHub on.

Full-tier only, scoped to the viewer's own projects — the same rule
`issue_build.detail_html` applies to an issue id, for the same reason: a
record's `product` can name a project the viewer has no grant for, and a
distinguishable response would confirm the id is real even with the page
itself withheld. Reached through `library_client.get_review_record`, which
this module never calls more than once per request.

Renders LIVE per request (ARCH-182): nothing here is cached or rebuilt by
`build.py`.
"""
from __future__ import annotations

from html import escape

import design_system as ds
import issue_build
import library_client

_GITHUB_PREFIX = "github:"


def _pr_url(repo_identity: str, pr: int) -> str | None:
    """The GitHub PR URL for a record's own `repo_identity`/`pr`, or None for
    a non-GitHub identity. Built from the identity already on the record,
    unlike `issue_build._linked_pr`, which parses one back out of an item's
    stored `refs["url"]` because an issue carries no `repo_identity` of its
    own."""
    if not repo_identity.startswith(_GITHUB_PREFIX):
        return None
    return f"https://github.com/{repo_identity[len(_GITHUB_PREFIX):]}/pull/{pr}"


def _detail_page(rec: library_client.ReviewRecord) -> str:
    pr_url = _pr_url(rec.repo_identity, rec.pr)
    pr_link = (f'<a href="{escape(pr_url, quote=True)}">PR #{rec.pr} on GitHub</a>'
              if pr_url else f"PR #{rec.pr}")
    body = f'''<div class="ops ops-detail">
  <header class="ops-head">
    <div class="eyebrow-line"><span class="dot"></span>Review record</div>
    <h1>{escape(rec.role)} · {escape(rec.verdict)}</h1>
    <div class="meta">{pr_link} · {escape(rec.repo_identity)}</div>
  </header>
  <div class="wrap">
    <section class="spec-section reviews-section">
      {issue_build.review_record_html(rec)}
    </section>
    <div class="footnote">
      Signed in as <strong>__WHOAMI__</strong>.
    </div>
  </div>
</div>'''
    return ds.page_shell(
        title=f"Review · PR #{rec.pr}",
        nav_html=ds.nav_component("/engineering/issues", "full"),
        body=body,
        extra_css=issue_build._CSS + issue_build._DETAIL_CSS,
    )


def detail_html(record_id: str,
                scope: frozenset[str] = issue_build._ALL_PRODUCTS) -> str | None:
    """Render one review record's page, or None when there is no such record
    — or when its `product` is outside `scope`, the viewer's Library-resolved
    project scope. Both answer None identically, and server.py turns None
    into the same 404 either way, so a record outside scope reads exactly
    like one that does not exist, matching `issue_build.detail_html`'s own
    rule for an issue id.

    A record whose `product` is null (one the Library could not attribute to
    a project) answers None here too, unless `scope` is the whole-fleet scope
    — `issue_build._in_scope(None, scope)` is `"*" in scope`, since no
    concrete product is ever `None`, so one call covers both cases."""
    rec = library_client.get_review_record(record_id)
    if rec is None or not issue_build._in_scope(rec.product, scope):
        return None
    return _detail_page(rec)
