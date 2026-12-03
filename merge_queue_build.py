#!/usr/bin/env python3.11
"""The merge-queue index — /engineering/merge-queue (ARCH-359 step 3, read-side).

Every open PR across the org, in the box, so the operator's merge queue lives here instead
of scattered across github.com — the durable form of the "print ready-PR URLs
every turn" habit (the queue IS the list, and it survives a session close). Rows
sort by most-recent activity (produced_at desc, falling back to ingested_at when
a row carries no produced_at — see `_activity_at` — then created_at to break a
tie); the CI-green + conflict-free ones carry a ✓ badge and the "Ready" filter chip.

Source (CQ·180, replacing the `gh search prs` + `gh pr list` read this module shelled
out to before): the list is read live from the Library's `GET /signals/pr-state`
(`library_client.list_pr_state`), the Keel's own GitHub capture — TTL-cached so a
page reload doesn't re-fetch. This is the read-side step: the box reads the Keel's
state, which holds no GitHub credential of Orient's own (CQ·111). Review clearance
(2026-11-16, replacing the deferred `pr_ready` signal this paragraph used to name)
reads `library_client.list_review_records`, the Library's record of what
`agentctl review-post` posted — our reviewers verdict through that tool, not a
GitHub review, so the GitHub `review_decision` field stays uninformative (CQ·180
comment 6490) and `_classify` no longer reads it.

Full-tier only (server.py's _full_only_routes), same posture as /engineering/changelog:
a contractor gets a plain 404. This module reads the Library and renders; it never
writes. No merge/close actions here — those are step 4, human-gated.
"""
from __future__ import annotations

import datetime as dt
import logging
import time
from html import escape

import crew_registry
import design_system as ds
import library_client
import orient_time
import site_config
from url_safety import safe_http_url
from paths import STATE_ROOT

SITE = STATE_ROOT / "site"
_logger = logging.getLogger(__name__)

_CACHE_TTL = 180  # seconds; a merge queue a few minutes stale is fine
# A read with no produced_at/created_at sorts as though it happened at the
# dawn of time rather than crashing the sort or floating to the top.
_MIN_DT = dt.datetime.min

# module-level TTL cache: (fetched_at, rows) — time.time() is fine in app code
# (control_db.new_ulid makes the same call); this is not a resumable workflow.
_cache: tuple[float, list[dict]] | None = None


# --- fetch (live from the Library) --------------------------------------------


def _bare_repo(repo: str) -> str:
    """`"convivy/alpha"` → `"alpha"` — every row off `library_client.
    list_pr_state` carries the owner-prefixed form; every other reader in
    this module (scope filtering, chips, the `data-repo` attribute) works in
    the bare-repo-name space `crew_registry.repos_in_scope` resolves into."""
    return repo.rsplit("/", 1)[-1]


def cached_open_prs() -> list[dict] | None:
    """The cached PR list if it is warm, else None. NEVER fetches.

    This exists for the Home "waiting on you" strip (ARCH-362 Phase 2). Home is
    the most-requested page on the site, and `_fetch_open_prs` makes a Library
    request on a cold cache — so calling it from Home on a cold cache would
    block the landing page, which is the exact regression class behind the
    unresolved team-site slowness this cache was added to avoid.

    So the strip reads the cache opportunistically: warm, it shows a real count;
    cold, it shows no number and links through to the page, which does the fetch.
    A missing count on one tile is a far better failure than a slow Home.
    """
    if _cache is not None and (time.time() - _cache[0]) < _CACHE_TTL:
        return _cache[1]
    return None


def _read_review_records(row: library_client.PrStateRow) -> list[library_client.ReviewRecord] | None:
    """This PR's review records, or `None` if the read itself failed.

    `_classify` treats `None` distinctly from an empty list: an empty list
    is "nobody has reviewed this yet" (awaiting review), `None` is "this
    client cannot say" and must never be read as clear (2026-11-16,
    agent-platform #1233 — the operator saw a PR both reviewers had sent
    back show as ready to merge because the old rule never asked review at
    all)."""
    try:
        return library_client.list_review_records(f"github:{row.repo}", row.number)
    except library_client.LIBRARY_READ_ERRORS as exc:
        _logger.warning("merge_queue_build: review-records read failed for %s#%s (%s)",
                        row.repo, row.number, exc)
        return None


def _fetch_open_prs(force: bool = False) -> list[dict]:
    """The assembled, classified open-PR list, TTL-cached. One
    `list_review_records` call per open PR, made here inside the cached
    fetch so a page reload within the TTL re-reads neither the PR list nor
    its reviews (2026-11-16)."""
    global _cache
    now = time.time()
    if not force and _cache is not None and (now - _cache[0]) < _CACHE_TTL:
        return _cache[1]
    rows = [_classify(r, _read_review_records(r))
            for r in library_client.list_pr_state(closed_within_days=0)]
    # Most recent activity first (the operator 2026-07-17). `updated_at` on a
    # row is `produced_at` falling back to `ingested_at` (`_activity_at`) — the
    # Library's `pr-state` route serves neither a GitHub `updatedAt` nor
    # anything else that moves on a comment the way `updatedAt` used to; see
    # `_classify`. `created_at` breaks a tie. The cleared/blocked status stays
    # a per-card badge + the "Ready" chip, not the sort key.
    rows.sort(key=lambda r: (r["updated_at"] or _MIN_DT, r["created_at"] or _MIN_DT), reverse=True)
    _cache = (now, rows)
    return rows


# --- classification (pure) ----------------------------------------------------

# A single resolved `ci_conclusion` (the Library's own GitHub Actions
# vocabulary, lowercase — matching what `code_health_build.ci_health` already
# reads off `gh run list --json conclusion`) replaces the old `statusCheckRollup`
# scan: one finished conclusion is already the priority decision a rollup used
# to need several rows to reach.
_CI_FAILING_CONCLUSIONS = frozenset(
    {"failure", "cancelled", "timed_out", "action_required", "startup_failure"})
_CI_PASSING_CONCLUSIONS = frozenset({"success", "neutral", "skipped"})


def _ci_status(row: library_client.PrStateRow) -> str:
    """passing | failing | pending | none, from a `PrStateRow`'s
    `ci_conclusion`/`ci_captured`/`ci_capture_stale` (CQ·180, replacing the
    `statusCheckRollup` scan this read before). A resolved conclusion decides
    it outright; absent one, `ci_captured and not ci_capture_stale` means
    capture is live and no run is recorded against this commit yet (pending).
    Anything else means this client cannot say (none): the Library captures
    no CI for this repo, or capture has recorded nothing since this head
    appeared, which is also how the minutes after any push read until the
    next capture cycle. The label says "CI unknown" for both, since "no CI"
    would be false for the second (the route's docstring in the Library's
    `app.py` defines these states)."""
    conclusion = (row.ci_conclusion or "").lower()
    if conclusion in _CI_FAILING_CONCLUSIONS:
        return "failing"
    if conclusion in _CI_PASSING_CONCLUSIONS:
        return "passing"
    if row.ci_captured and not row.ci_capture_stale:
        return "pending"
    return "none"


def _activity_at(row: library_client.PrStateRow) -> dt.datetime | None:
    """The row's own stand-in for a GitHub `updatedAt`: `produced_at` (the
    PR's own `updated_at` at the moment capture saw it change — CQ·180,
    `bin/pr-state-capture.emit`'s `produced_at=row["updated_at"]`), falling
    back to `ingested_at` when a row carries none."""
    return row.produced_at or row.ingested_at


# The two roles every review cycle runs, and the only ones `_review_status`
# checks (2026-11-16): a PR with no record at all from a role not in this
# set would otherwise never clear, and no cycle here posts one.
_REVIEW_ROLES = ("reviewer", "security-reviewer")


# git's minimum default abbreviation length; agent-platform's
# review_protocol._MIN_SHA_PREFIX, which the merge gate applies.
_MIN_SHA_PREFIX = 7


def _ref_matches(ref: str, head: str) -> bool:
    """Same commit, prefix-matched in either direction: a short local sha
    and the Library's full one both appear across these records. This is
    agent-platform's review_protocol._sha_match, the rule the merge gate
    applies: both non-empty, both at least _MIN_SHA_PREFIX characters, so a
    short coincidence never reads a stale review as current (reviewer,
    PR #456 round 1)."""
    if not ref or not head:
        return False
    if len(ref) < _MIN_SHA_PREFIX or len(head) < _MIN_SHA_PREFIX:
        return False
    return ref == head or ref.startswith(head) or head.startswith(ref)


def _role_status(records: list[library_client.ReviewRecord], role: str, head: str) -> str:
    """approved | awaiting | changes_requested | stale, for one role's newest
    record (`records` is newest-first, the route's own order). `stale` wins
    over the verdict whenever the ref doesn't match: an old APPROVE is not a
    current one."""
    newest = next((r for r in records if r.role == role), None)
    if newest is None:
        return "awaiting"
    if not _ref_matches(newest.reviewed_ref, head):
        return "stale"
    if newest.verdict == "REQUEST_CHANGES":
        return "changes_requested"
    if newest.verdict == "APPROVE" and newest.auth == "run-verified":
        return "approved"
    return "awaiting"


def _review_status(row: library_client.PrStateRow,
                    records: list[library_client.ReviewRecord] | None) -> str:
    """approved | awaiting | changes_requested | stale | unavailable, across
    both required roles — the rule `agentctl review-status` applies (the
    defect this fixes, 2026-11-16: convivy/agent-platform PR 1233 read
    "cleared" with both roles REQUEST_CHANGES at head, because this function
    did not exist and `_classify` never asked review at all).

    `records` is `None` when the read itself failed: `unavailable`, never
    folded into `awaiting`, so a Library hiccup cannot read as "nobody has
    reviewed this yet" and clear nothing by omission. Among the two roles,
    `awaiting` outranks `changes_requested`, which outranks `stale`: the
    worst-known state is what the operator needs to see first."""
    if records is None:
        return "unavailable"
    statuses = {_role_status(records, role, row.head_sha) for role in _REVIEW_ROLES}
    if "awaiting" in statuses:
        return "awaiting"
    if "changes_requested" in statuses:
        return "changes_requested"
    if "stale" in statuses:
        return "stale"
    return "approved"


def _classify(row: library_client.PrStateRow,
              review_records: list[library_client.ReviewRecord] | None) -> dict:
    # Cleared means mergeable by a human's own rules, not just by GitHub's:
    # CI green, no conflict, not a draft, AND both required roles' newest
    # record at this exact head is a run-verified APPROVE (`_review_status`).
    # Before 2026-11-16 this read CI/conflict/draft alone and left review
    # judgment to the human looking at the "Ready" badge — which is exactly
    # how convivy/agent-platform PR 1233 showed "cleared" with both
    # reviewers at REQUEST_CHANGES.
    review = _review_status(row, review_records)
    ci = _ci_status(row)
    # REST `mergeable_state` vocabulary (CQ·180), lowercase, replacing the old
    # GraphQL `CONFLICTING`/`MERGEABLE`: "blocked" is the common, non-conflict
    # case on every convivy repo (its ruleset reserves `main` for the
    # operator) and must not read as a conflict; null is not one either —
    # only "dirty" is.
    mergeable = row.mergeable or ""
    draft = row.draft
    conflicting = mergeable == "dirty"
    cleared = ci == "passing" and not draft and not conflicting and review == "approved"
    if cleared:
        group = "cleared"
    elif draft:
        group = "draft"
    elif conflicting or ci == "failing":
        group = "blocked"
    else:
        group = "in-cycle"
    return {
        "repo": _bare_repo(row.repo),
        "number": row.number,
        "title": row.title,
        "url": f"https://github.com/{row.repo}/pull/{row.number}",
        "author": row.author,
        "created_at": row.created_at,
        "updated_at": _activity_at(row),
        "ci": ci, "mergeable": mergeable,
        "draft": draft, "conflicting": conflicting, "review": review,
        "cleared": cleared, "group": group,
    }


# --- render -------------------------------------------------------------------

_CI_LABEL = {"passing": "CI green", "failing": "CI failing", "pending": "CI running", "none": "CI unknown"}
_REVIEW_REASON = {"awaiting": "awaiting review", "changes_requested": "changes requested",
                  "stale": "review is stale"}


def _reason(r: dict) -> str:
    """The one-line 'why it is / isn't ready' shown under the title.

    A failed review-records read reads as exactly that, whatever CI and
    conflict say — this client cannot tell the operator anything it would
    stand behind (2026-11-16). Otherwise, review wording is added only when
    review is the one thing standing between this PR and `cleared`: CI
    green, no conflict, not a draft, but `_review_status` isn't `approved`.
    A PR that's blocked or still a draft already has its own, more useful
    reason, and doesn't need review's on top of it."""
    if r["cleared"]:
        return "CI green · no conflicts · approved"
    if r["review"] == "unavailable":
        return "review status unavailable"
    bits = [_CI_LABEL.get(r["ci"], r["ci"])]
    if r["conflicting"]:
        bits.append("merge conflict")
    if r["draft"]:
        bits.append("draft")
    if r["ci"] == "passing" and not r["conflicting"] and not r["draft"]:
        bits.append(_REVIEW_REASON[r["review"]])
    return " · ".join(bits)


def _short_date(value: object) -> str:
    """A naive-UTC `datetime` or an ISO-8601 string → a short 'Jul 18' date in
    MST; "—" if unparseable or absent. Takes both shapes because `project_build`
    still passes this an ISO string straight off a `git log` read, while every
    row in this module carries a `datetime` from `library_client` (CQ·180).

    `assume_utc=True` is always safe here: a tz-aware input (every ISO string
    this module has ever been handed carries a `Z` or an offset) already has
    `tzinfo` set, so `to_mst` ignores the flag for it; it matters only for the
    naive-UTC `datetime`s `library_client._iso` now hands back.

    GitHub sends UTC. Formatting that directly put every PR opened or merged
    after 17:00 MST on the FOLLOWING day, which is the window most of our merges
    land in — so the page was reliably wrong for exactly the rows the operator looks at.
    """
    if not value:
        return "—"
    when = orient_time.to_mst(value, assume_utc=True)
    return when.strftime("%b %-d") if when else "—"


def _row(r: dict) -> str:
    icon = {"cleared": "✓", "blocked": "✕", "draft": "◦"}.get(r["group"], "·")
    label = escape(f"{r['repo']} #{r['number']}")
    safe_url = safe_http_url(r["url"])
    title_link = (f'<a href="{escape(safe_url, quote=True)}" target="_blank" rel="noopener">{label}</a>'
                  if safe_url is not None else label)
    dates = f'opened {escape(_short_date(r["created_at"]))} · updated {escape(_short_date(r["updated_at"]))}'
    return f'''
    <article class="pr" data-repo="{escape(r['repo'], quote=True)}" data-group="{escape(r['group'], quote=True)}">
      <div class="status {escape(r['group'], quote=True)}">{icon}</div>
      <div class="pr-main">
        <div class="pr-top"><span class="ref">{title_link}</span>
          <span class="who">{escape(r['author'])}</span></div>
        <div class="pr-title">{escape(r['title'])}</div>
        <div class="pr-reason">{escape(_reason(r))}</div>
        <div class="pr-dates">{dates}</div>
      </div>
    </article>'''


def _chips(repos: list[tuple[str, int]], total: int, ready: int) -> str:
    out = [f'<button class="chip" data-repo="all" aria-pressed="true">All <span class="n">{total}</span></button>']
    if ready:
        out.append(f'<button class="chip ready" data-repo="__ready__" aria-pressed="false">'
                   f'Ready <span class="n">{ready}</span></button>')
    for repo, n in repos:
        out.append(f'<button class="chip" data-repo="{escape(repo, quote=True)}" '
                   f'aria-pressed="false">{escape(repo)} <span class="n">{n}</span></button>')
    return "".join(out)


def _page(rows: list[dict]) -> str:
    ready = sum(1 for r in rows if r["cleared"])
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["repo"]] = counts.get(r["repo"], 0) + 1
    repos = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    cards = "".join(_row(r) for r in rows)
    block = cards or '<div class="allclear">No open pull requests. The queue is clear.</div>'
    lede = (f'<span class="count">{ready}</span> CI-green &amp; conflict-free, '
            f'{len(rows)} open in all.' if rows else "No open pull requests.")
    body = f'''<div class="mq">
  <header class="mq-head">
    <div class="eyebrow-line"><span class="dot"></span>{escape(site_config.address_or_name())} / engineering / merge queue</div>
    <h1>Merge queue</h1>
    <p class="lede">{lede} Most-recent activity first; the ✓ badge + Ready filter mark the CI-green, conflict-free ones.</p>
    <div class="chips" id="chips">{_chips(repos, len(rows), ready)}</div>
  </header>
  <div class="wrap">
    <div class="feed" id="feed">{block}
      <div class="empty" id="empty">Nothing matching in this filter.</div>
    </div>
    <div class="footnote">Open PRs read live from the Library's GitHub capture (mergeable state +
    CI conclusion), most-recent activity first. Merge stays on github.com until the in-box merge
    action ships (ARCH-359 step 4). Signed in as <strong>__WHOAMI__</strong>.</div>
  </div>
<script>{_JS}</script>
</div>'''
    return ds.page_shell(title="Merge queue",
                         nav_html=ds.nav_component("/engineering/merge-queue", "full"),
                         body=body, extra_css=_CSS)


def _unavailable_html() -> str:
    """The merge queue's own "unavailable" render (CQ·180, E23): a Library
    outage must read distinctly from "nothing open" — the old `_gh` helper
    swallowed every failure into an empty list, which is exactly the
    collapse this function exists to stop carrying forward."""
    body = f'''<div class="mq">
  <header class="mq-head">
    <div class="eyebrow-line"><span class="dot"></span>{escape(site_config.address_or_name())} / engineering / merge queue</div>
    <h1>Merge queue</h1>
  </header>
  <div class="wrap">
    {ds.error_state("The merge queue is unavailable — the Library could not be reached.")}
  </div>
</div>'''
    return ds.page_shell(title="Merge queue",
                         nav_html=ds.nav_component("/engineering/merge-queue", "full"),
                         body=body, extra_css=_CSS)


def live_html(scope: frozenset[str] = frozenset(), whole_fleet: bool = True) -> str:
    """/engineering/merge-queue — the org's open PRs, most-recent activity
    first, restricted to `scope` (E19·4, issue_01M35K5JQ7Z7MHYZGWRSB5F85M):
    a PR whose repo the registry lists under no project in `scope` is
    dropped before any count, chip or card is built from it.

    A Library outage (`library_client.LIBRARY_READ_ERRORS`) renders the
    distinct "unavailable" page (CQ·180, E23) rather than an empty queue;
    any other exception is a bug and is left to propagate to `server.py`'s
    own static-fallback catch."""
    try:
        rows = _fetch_open_prs()
    except library_client.LIBRARY_READ_ERRORS as exc:
        _logger.warning("merge_queue_build: pr-state read failed (%s) — "
                        "the merge queue is unavailable this render", exc)
        return _unavailable_html()
    if not whole_fleet:
        repos = crew_registry.repos_in_scope(scope)
        rows = [r for r in rows if r["repo"] in repos]
    return _page(rows)


def build_static() -> None:
    """Seed the empty-state fallback at site/engineering-merge-queue.html (served
    only if a live render throws). Deliberately does NOT call `gh` — serve.sh runs
    this at startup, and shelling out to the network there would stall the boot;
    the fallback is intentionally empty, never a stale queue snapshot."""
    SITE.mkdir(parents=True, exist_ok=True)
    html = _page([]).replace(
        "No open pull requests. The queue is clear.",
        "Live view unavailable — reload in a moment.")
    (SITE / "engineering-merge-queue.html").write_text(html, encoding="utf-8")
    print("Wrote site/engineering-merge-queue.html (static fallback)")


_CSS = r"""
[hidden]{display:none!important;}
.mq{--muted:var(--ink-2);--faint:var(--ink-3);--accent:var(--brand-ink);--accent-soft:var(--brand-wash);
--good:var(--ok);--good-soft:color-mix(in srgb,var(--ok) 14%,var(--surface));
--bad:var(--err);--bad-soft:color-mix(in srgb,var(--err) 12%,var(--surface));
--warn-soft:color-mix(in srgb,var(--warn) 16%,var(--surface));line-height:1.5;}
.mq .wrap{max-width:760px;margin:0 auto;padding:0 2px 72px;}
.mq .mq-head{max-width:760px;margin:0 auto;padding:22px 2px 0;}
.mq .eyebrow-line{font-family:var(--mono);font-size:.7rem;letter-spacing:.14em;text-transform:uppercase;color:var(--faint);display:flex;align-items:center;gap:8px;}
.mq .eyebrow-line .dot{width:6px;height:6px;border-radius:50%;background:var(--accent);box-shadow:0 0 0 4px var(--accent-soft);}
.mq h1{font-size:1.55rem;letter-spacing:-.02em;margin:6px 0 2px;font-weight:640;}
.mq .lede{color:var(--muted);font-size:.92rem;margin:0 0 12px;}
.mq .count{color:var(--good);font-variant-numeric:tabular-nums;font-weight:680;}
.mq .chips{display:flex;gap:7px;overflow-x:auto;padding:0 0 14px;scrollbar-width:none;}
.mq .chips::-webkit-scrollbar{display:none;}
.mq .chip{flex:0 0 auto;font-family:var(--mono);font-size:.74rem;padding:6px 11px;border-radius:999px;
border:1px solid var(--line);background:var(--surface);color:var(--muted);cursor:pointer;white-space:nowrap;}
.mq .chip[aria-pressed="true"]{background:var(--ink);color:var(--bg);border-color:var(--ink);}
.mq .chip.ready{color:var(--good);border-color:color-mix(in srgb,var(--ok) 40%,var(--line));}
.mq .chip.ready[aria-pressed="true"]{background:var(--good);color:var(--surface);border-color:var(--good);}
.mq .chip .n{opacity:.6;margin-left:5px;}
.mq .feed{display:flex;flex-direction:column;gap:9px;}
.mq .pr{display:flex;align-items:flex-start;gap:11px;background:var(--surface);border:1px solid var(--line);
border-radius:12px;padding:12px 14px;}
.mq .pr[data-group="cleared"]{border-color:color-mix(in srgb,var(--ok) 34%,var(--line));
background:color-mix(in srgb,var(--ok) 5%,var(--surface));}
.mq .status{flex:0 0 auto;width:24px;height:24px;border-radius:7px;display:grid;place-items:center;font-size:.78rem;font-weight:700;margin-top:1px;}
.mq .status.cleared{background:var(--good-soft);color:var(--good);}
.mq .status.blocked{background:var(--bad-soft);color:var(--bad);}
.mq .status.in-cycle{background:var(--warn-soft);color:var(--warn);}
.mq .status.draft{background:var(--surface-2);color:var(--faint);}
.mq .pr-main{flex:1;min-width:0;}
.mq .pr-top{display:flex;align-items:baseline;gap:9px;font-family:var(--mono);font-size:.74rem;}
.mq .pr-top .ref a{color:var(--accent);text-decoration:none;font-weight:600;}
.mq .pr-top .ref a:hover{text-decoration:underline;}
.mq .pr-top .who{color:var(--faint);margin-left:auto;white-space:nowrap;}
.mq .pr-title{font-size:.94rem;font-weight:540;margin:3px 0 0;overflow-wrap:anywhere;}
.mq .pr-reason{font-family:var(--mono);font-size:.72rem;color:var(--faint);margin-top:3px;}
.mq .pr[data-group="cleared"] .pr-reason{color:var(--good);}
.mq .pr-dates{font-family:var(--mono);font-size:.68rem;color:var(--faint);margin-top:3px;opacity:.85;}
.mq .empty{text-align:center;color:var(--faint);font-family:var(--mono);font-size:.8rem;padding:26px 0;display:none;}
.mq .allclear{text-align:center;color:var(--faint);font-family:var(--mono);font-size:.82rem;padding:34px 0;}
.mq .footnote{margin-top:32px;padding-top:16px;border-top:1px solid var(--line);color:var(--faint);font-size:.8rem;}
@media (max-width:520px){.mq h1{font-size:1.35rem;}}
"""

_JS = r"""
(function(){
  var chips=document.getElementById('chips'),feed=document.getElementById('feed'),
      empty=document.getElementById('empty'),active='all';
  function apply(){var vis=0,total=0;
    feed.querySelectorAll('.pr').forEach(function(c){total++;
      var m=active==='all'||(active==='__ready__'?c.dataset.group==='cleared':c.dataset.repo===active);
      c.style.display=m?'':'none';if(m)vis++;});
    empty.style.display=(vis===0&&total>0)?'block':'none';}
  chips.addEventListener('click',function(e){var chip=e.target.closest('.chip');if(!chip)return;
    chips.querySelectorAll('.chip').forEach(function(c){c.setAttribute('aria-pressed','false');});
    chip.setAttribute('aria-pressed','true');active=chip.dataset.repo;apply();});
})();
"""


if __name__ == "__main__":
    build_static()
