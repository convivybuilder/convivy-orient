#!/usr/bin/env python3.11
"""/projects/<unit> — one registry unit's own page (CQ·197, epic E28,
issue_01M7EH110VTET6GTY3JYN4MCBW item 1), carrying what's already readable
about it: its bead, its live Course, its epics, its open and
recently-merged pull requests, its knowledge-document commits, its changelog,
its release notes, its recorded agent spend and its repos' CI (CQ·199, item
3). Also renders the `/projects` index (CQ·160, CQ·197), listing every unit
the viewer can open.

**A project is a registry UNIT, not a GitHub repo** (CQ·197, replacing the
repo-keyed design CQ·160/E19·4 built). A unit's own `repos` field can list
more than one repo (Vivy's three, say); its page aggregates every section
over all of them rather than giving each repo a page of its own. `/projects/
<repo>` still resolves — `server.py` redirects it to the owning unit's page
(`resolve_name` below) — so a link built against the old repo-keyed URL, or a
GitHub-side link a reader follows backward, still lands somewhere real.

**The index lists a unit only when it is active, owned by "convivy" or
"nyh", and not private** (`_eligible`). A personal-entity unit is excluded
by that check alone, never by its own `private` field — the operator's personal assistant unit
leaves `private` unset on purpose, so the two are kept independent. The same
check gates the detail page and the repo redirect: a private, personal or
archived unit's own page, and any of its repos' addresses, 404 to every
viewer, a whole-fleet administrator included — tier is a security boundary,
and an empty pill would otherwise leak an unreleased or personal project's
existence (ARCH-228). A unit outside a SCOPED viewer's own Library scope
404s too, the same defence `detail_html` has always applied rather than
leaving it to the caller alone, because a unit or repo name is short and
guessable.

**The detail page carries the fleet nav** (`design_system.nav_component`),
highlighting Projects and its subnav (Projects, Crews, Past runs, Roster,
Policy) the same way every other full-tier page does — it stood alone under
`design_system.standalone_header` from CQ·197 until 2026-11-15
(design-critic problem 1, the operator approved), when Projects became a primary
area worth navigating out of rather than a dead end the index opened in a
new tab to avoid inviting a reader back into. Full tier only, like the
index, like every other reader here.

Open pull requests and recently-merged ones are read live from the Library's
GitHub capture (CQ·180), across every repo the unit lists in one call
(`library_client.list_pr_state` already takes a repo list) rather than one
call per repo. A unit's bead and knowledge-document history are read by the
unit's own slug — one bead per project (ADR-0024), not per repo — while its
Course, its epics, its changelog and its release notes are matched against
EVERY one of its repos, reusing the exact alias machinery
(`_product_on_page`, `_products_for_repo`) the old repo-keyed page built,
since an epic's or a Course's own `product` key is not always a repo name
either (`agent-platform`'s repo is the Bosun's `bosun` product key). Both PR
sections degrade TOGETHER on a Library failure: a Library outage renders the
whole Activity section as unavailable (CQ·180, E23), never an empty "no open
pull requests" that reads as though the unit's repos really have none.

TTL-cached per unit, matching merge_queue_build's `_CACHE_TTL` (180s), so a
reload doesn't re-read the Library once per section. This is a dedicated
per-project page, not Home, so a cold cache still fetches live on first
visit — the operator is visiting specifically to see this project's state.
That cache covers only the bead, the knowledge history and the PR
activity (`_fetch`'s own dict); the Course, epics, changelog, release
notes, spend and CI sections are read fresh on every render instead
(`_page` calls each directly), matching the live-per-request discipline
every other full-tier page follows (ARCH-182).

**Spend** (CQ·199) sums `library_client.list_finished_runs` through
`library_client.cost_rollup_by_project` — the one sum `/crews`' per-crew
cost column and Chart House's own rollup both read — keyed by the unit's
slug through `chart_house_build._cost_for`'s alias table. **CI** (CQ·199)
reads the unit's `source=ci kind=test-result` signals, whose product is the
unit, once, and groups them by the repository each run link names, for each
repo's latest run and its trailing-30-day pass rate. Both degrade to "unavailable" on a
Library failure, full tier only like every section above them.

**Colours** (CQ·202) come from the unit's Deck theme: the Library serves
each slug's theme name and Deck's palette per name, and `_theme_css` sets
the design system's brand tokens from them in light and dark. A unit with no
theme, an unknown theme or an unreadable Library keeps Orient's own tokens.

**The glance strip** (the design critic's recommendation for problem 2,
2026-11-15) puts six `design_system.glance_tile`s above the fold: Course,
Pull requests, CI, Now, Spend, Velocity. `_page` reads each tile's source
once and passes the SAME value into the tile and into the section below it,
so a count at a glance can never disagree with its own detail — Course's
`_course_for` read, in particular, retires the second `list_courses` round
trip `_course_progress_for` used to make for the lede alone. A failed read
renders its tile `unavailable` in state `err` and its section
`design_system.error_state`, never a zero. The index (`live_html`) takes the
same discipline for its own five fleet-wide reads (Course, PRs, Now, spend,
state chip): each runs once regardless of row count, and every row looks
itself up by its own slug and repos rather than iterating the read's own
keys — the leak guard a default-deny contractor bundle depends on
(ARCH-228): a read naming every registry project must never let an
out-of-scope project's row ride along just because it shares a dict.
"""
from __future__ import annotations

import datetime as dt
import re
import statistics
import sys
import time
from html import escape
from urllib.parse import quote

import archives_build
import changelog_build
import chart_house_build
import crew_registry
import crews_build
from control_db import ISSUE_ACTIVE, ISSUE_TERMINAL, ISSUE_TYPE_EPIC
import design_system as ds
import engineering_e2e_build
import issue_build
import library_client
import merge_queue_build
import orient_time
import paths
import release_notes_build
import site_config
import velocity_build
import waypoints
from logutil import clean_log_field
from models import utcnow
from url_safety import safe_http_url

_CACHE_TTL = merge_queue_build._CACHE_TTL
_MERGED_LIMIT = 8
# How many rows of any one list this page shows before folding the rest
# under "N more" (the operator, 2026-11-16: scrolling a long list defeats
# the purpose of a page meant to be scanned at a glance).
_SHOW_FIRST = 7
# Counts COMMITS, not rows (library_client.list_knowledge_history's own
# docstring): a commit touching several documents can render more than this
# many document lines.
_KB_HISTORY_LIMIT = 8
# The widest window `GET /signals/pr-state` serves (`MAX_PR_STATE_WINDOW_DAYS`
# in the Library): it refuses a larger `closed_within_days` with a 400, which
# would read as an outage on every project page.
_MERGED_WINDOW_DAYS = 90
# The bead link 404s outside `team` audience (reference_doc_build.py's own
# gate), so this is the audience the bead lookup entitles against — named
# here rather than passed as a literal so the one place this module decides
# who it serves is greppable, matching home_build._AUDIENCE/build._AUDIENCE.
_AUDIENCE = "team"
# The statuses a bead may render from, ASSERTED here rather than inherited from
# whatever `GET /reference/documents` happens to serve by default. The old SQL
# said `AND status IN ('current', 'draft')` outright; the Library applies the
# same two today, but nothing in its client's contract promises it — so a
# widened server default would put a retired or superseded bead into
# `min(docs, key=id)` below, where a lower id silently outranks the current
# one. No error, no failing test, a wrong link on the page (reviewer, PR #263).
# A caller that needs the other answer states it too: `ops_reports_build` wants
# every status, deliberately, and cannot get it from this route at all.
_BEAD_STATUSES = ("current", "draft")

# The registry entities whose units belong on /projects at all (CQ·197). A
# personal-entity unit never appears here, whatever its own `private` field says.
_INDEX_ENTITIES = ("convivy", "nyh")


def _eligible(unit: dict) -> bool:
    """Whether `unit` belongs on `/projects` or behind any of its own repos'
    redirects: active, owned by an `_INDEX_ENTITIES` entity, and not
    private. Checked independently rather than folded together — a
    personal-entity unit is excluded by the entity check alone, never by
    `private`, since the operator's personal assistant unit leaves that
    field unset on purpose."""
    return (unit.get("lifecycle") == "active"
            and unit.get("entity") in _INDEX_ENTITIES
            and unit.get("private") is not True)


def known_projects() -> frozenset[str]:
    """Every name `/projects/<name>` answers for with a 200 or a redirect: an
    eligible unit's own slug, or one of its repos — restricted to
    `_eligible` units regardless of viewer scope, the same GLOBAL membership
    check this function has always been (`crews_build._row`'s own
    project-page link test, which passes a repo name it already knows is in
    the viewer's own scope). An unreadable registry answers the empty set."""
    try:
        unit_map = crew_registry.units()
    except crew_registry.RegistryUnavailable:
        return frozenset()
    names: set[str] = set()
    for slug, unit in unit_map.items():
        if not _eligible(unit):
            continue
        names.add(slug)
        names.update(unit.get("repos") or ())
    return frozenset(names)


def _visible_units(scope: frozenset[str], whole_fleet: bool) -> dict[str, dict]:
    """Eligible units the viewer may open: every eligible unit for a
    whole-fleet viewer, or the `scope`-held subset for a scoped one — "*"
    counts as every project, matching `issue_build._in_scope`'s own rule for
    the Library's administrator answer, since `whole_fleet` alone
    (`crew_registry.covers_every_project`) does not cover that literal. An
    unreadable registry answers {}, so no unit's page or redirect reaches
    anyone while it cannot be read."""
    try:
        unit_map = crew_registry.units()
    except crew_registry.RegistryUnavailable:
        return {}
    eligible = {slug: unit for slug, unit in unit_map.items() if _eligible(unit)}
    if whole_fleet:
        return eligible
    return {slug: unit for slug, unit in eligible.items()
            if issue_build._in_scope(slug, scope)}


def resolve_name(name: str, scope: frozenset[str],
                  whole_fleet: bool) -> tuple[str, str] | None:
    """What `server.py`'s `/projects/<name>` route should answer: `("unit",
    slug)` to render that unit's own page, `("redirect", slug)` when `name`
    is one of a visible unit's own repos, or `None` for a 404 — an unlisted
    or ineligible unit, a repo of an ineligible unit, or either outside the
    viewer's own scope. `_visible_units` already applies every one of those
    checks, so a repo of an excluded unit 404s directly rather than
    redirecting to a page that would only 404 itself one hop later."""
    visible = _visible_units(scope, whole_fleet)
    if name in visible:
        return ("unit", name)
    for slug, unit in visible.items():
        if name in (unit.get("repos") or ()):
            return ("redirect", slug)
    return None


def _unit_repos(slug: str) -> tuple[str, ...]:
    """`slug`'s own `repos`, fresh from the registry each call (the same TTL
    cache `crew_registry.units()` already keeps). `()` for an unknown slug
    or an unreadable registry — this module's own convention for every other
    registry read that degrades rather than raises."""
    try:
        unit = crew_registry.units().get(slug)
    except crew_registry.RegistryUnavailable:
        return ()
    return tuple((unit or {}).get("repos") or ())


# module-level TTL cache: {slug: (fetched_at, data)}
_cache: dict[str, tuple[float, dict]] = {}


# --- fetch (live from the Library) -----------------------------------------


def _open_prs(repos: list[str]) -> list[dict]:
    """Open PRs across every one of `repos`, classified exactly as the merge
    queue classifies them — reused rather than re-derived, so a PR reads
    "cleared / blocked / draft / in-cycle" identically on both pages. One
    call across every repo (`list_pr_state` already takes a repo list)
    rather than one call per repo. Raises on a Library failure like every
    other read in this module; `_fetch` is what catches it, together with
    `_merged_prs`."""
    owned = [f"{crew_registry.repo_github_owner(r)}/{r}" for r in repos]
    rows = library_client.list_pr_state(repo=owned, closed_within_days=0)
    return [merge_queue_build._classify(r, merge_queue_build._read_review_records(r)) for r in rows]


def _merged_prs(repos: list[str], limit: int | None = _MERGED_LIMIT) -> list[dict]:
    """The unit's most recently merged pull requests across every one of
    `repos`, from the same `GET /signals/pr-state` read `_open_prs` makes,
    widened to `_MERGED_WINDOW_DAYS`. Raises on a Library failure, caught
    alongside `_open_prs` at `_fetch`."""
    owned = [f"{crew_registry.repo_github_owner(r)}/{r}" for r in repos]
    rows = library_client.list_pr_state(repo=owned, closed_within_days=_MERGED_WINDOW_DAYS)
    merged = [r for r in rows if r.state == "MERGED"]
    merged.sort(key=lambda r: r.merged_at or dt.datetime.min, reverse=True)
    return [{
        "repo": merge_queue_build._bare_repo(r.repo),
        "number": r.number,
        "title": r.title,
        "url": f"https://github.com/{r.repo}/pull/{r.number}",
        "merged_at": r.merged_at,
        "author": r.author,
    } for r in merged[:limit]]


def _bead_doc(name: str) -> dict | None:
    """The project's bead doc (one per project, ADR-0024), linked to its own
    `/reference/doc/{id}` page — the epic asks for it linked, not embedded.
    `name` is the unit's own slug: a bead belongs to the project as a whole,
    not to any one of its repos, the same singular ADR-0024 reasoning that
    keeps this lookup off the repo-aggregated sections below it.

    Read through `library_client.list_reference_documents`, not a direct
    index read (issue_01M1MWSCCJP7THRV8YG1KDZ2YE) — no per-doc body fetch is
    needed, since the bead block only ever shows an id/title/link.

    **Raises on a Library failure rather than returning `None` for it.**
    The three-way collapse this used to make — DB unreachable, no bead for
    the project, bead not `team`-audience — conflated a real outage with an
    ordinary empty state. The caller (`_fetch`) catches the exception and
    renders that distinctly from "no bead on file", the same way
    `home_build._recent_docs` (PR #261) does for a request path.

    Still collapses the other two, deliberately: `None` means either no
    current/draft bead exists for `name`, or one does but isn't
    `team`-audience. `list_reference_documents`'s own `_entitled` gate
    (isinstance-guarded against the non-list-audience substring bypass,
    PR #205 review) makes that call; telling a reader a bead exists but
    isn't theirs would leak the document's existence, the same reasoning
    `library_client.get_reference_document`'s docstring gives for the
    identical collapse."""
    # A crew that works another project's bead resolves through the alias
    # Chart House uses, so this page and that row link the same project's bead.
    project = chart_house_build._bead_project_aliases().get(name, name)
    docs = [d for d in library_client.list_reference_documents(audience=_AUDIENCE)
            if d.project == project and d.kind == "bead" and d.status in _BEAD_STATUSES]
    if not docs:
        return None
    doc = min(docs, key=lambda d: d.id)
    return {"id": doc.id, "title": doc.title or doc.id,
            "url": f"/reference/doc/{quote(doc.id, safe='/')}"}


def _kb_entitled_ids() -> set[str]:
    """Document ids `_AUDIENCE` may open at `/reference/doc/<id>`, matching
    that route's own gate (reference_doc_build.py's `detail_html`) exactly —
    `library_client.get_reference_document` applies only the audience check,
    no status filter of its own, so this reads `status="all"` rather than the
    `list_reference_documents` default of current+draft. Passing the default
    would drop an archived or deprecated id the route still serves, and a row
    on this page would then render unlinked text for a document a reader
    could in fact open.

    Used to filter the knowledge-changes section (CQ·165,
    issue_01M57NS8PJRTWJ9H6ZHHYB3BFN security review, comment 6253822132):
    `_kb_doc_line` used to render a title and link for every row the history
    route returned, with no audience check at all — a non-`team` document's
    title rode along on a page gated only on tier."""
    return {d.id for d in library_client.list_reference_documents(audience=_AUDIENCE, status="all")}


def _knowledge_history(name: str) -> list[library_client.KnowledgeHistoryRow]:
    """The unit's recent knowledge-document commits (CQ·165,
    issue_01M57NS8PJRTWJ9H6ZHHYB3BFN), read through `library_client.
    list_knowledge_history` by the unit's own slug — never a direct index
    read, same discipline `_bead_doc` follows for the bead — with any row
    whose `doc_id` is not entitled to `_AUDIENCE` (`_kb_entitled_ids`)
    dropped before it ever reaches the render layer. A row with a null
    `doc_id` (no index entry for the changed path) is kept as it is: it
    already renders from `source_ref` and `status` alone, with no title or
    link to leak.

    `detail_html` has already confirmed the viewer's scope reaches `name`
    before `_fetch` (and so this) ever runs — `list_knowledge_history`'s own
    docstring is explicit that it does not re-check this, because Orient's
    Library token is unbound and the route itself applies no viewer-scope
    filter (library#296). The audience filter here is a separate boundary
    from that scope check: a project in scope can still hold a document
    outside `team` audience.

    **Raises on a Library failure rather than returning `[]` for it**, same
    reasoning `_bead_doc` gives: an outage — history or entitlement read,
    either one — must render as "unavailable", never as "no knowledge
    history" or an unfiltered list. `_fetch` is what catches this and turns
    it into a distinctly rendered state."""
    rows = library_client.list_knowledge_history(name, limit=_KB_HISTORY_LIMIT)
    entitled = _kb_entitled_ids()
    return [r for r in rows if r.doc_id is None or r.doc_id in entitled]


def _fetch(name: str, force: bool = False) -> dict:
    now = time.time()
    cached = _cache.get(name)
    if not force and cached is not None and (now - cached[0]) < _CACHE_TTL:
        return cached[1]
    repos = _unit_repos(name)
    repo_exists = bool(repos)
    # `_bead_doc` raises on a Library failure (issue_01M1MWSCCJP7THRV8YG1KDZ2YE)
    # rather than returning None for it, so that state can render distinctly
    # from "no bead on file" — caught here rather than left to 500 the page,
    # the same shape home_build._full_body/_contractor_body use around
    # `_recent_docs` (PR #261).
    try:
        bead = _bead_doc(name)
        bead_error = None
    except Exception as exc:
        bead = None
        bead_error = f"The Library could not be reached ({type(exc).__name__}). Try again shortly."
    try:
        kb_history = _knowledge_history(name)
        kb_history_error = None
    except Exception as exc:
        kb_history = []
        kb_history_error = f"The Library could not be reached ({type(exc).__name__}). Try again shortly."
    # No repo means nothing to fetch — two more reads that would only ever
    # come back empty, on a page that already knows why.
    #
    # Open and recently-merged pull requests both read the Library's
    # pr-state route (CQ·180) and degrade TOGETHER: an outage renders the
    # whole Activity section as unavailable (E23), never an empty "no open
    # pull requests" that reads as though the unit's repos genuinely have
    # none.
    try:
        open_prs = _open_prs(repos) if repo_exists else []
        # Every merge in the window, uncapped: "Recently finished" counts all
        # of the last seven days (the Library merged 87 in the seven days to
        # 2026-11-15), and "Recently merged" shows the newest `_MERGED_LIMIT`.
        merged_prs = _merged_prs(repos, limit=None) if repo_exists else []
        activity_error = None
    except library_client.LIBRARY_READ_ERRORS as exc:
        open_prs, merged_prs = [], []
        activity_error = f"The Library could not be reached ({type(exc).__name__}). Try again shortly."
    data = {
        "repo_exists": repo_exists,
        "repos": repos,
        "open_prs": open_prs,
        "merged_prs": merged_prs,
        "activity_error": activity_error,
        "bead": bead,
        "bead_error": bead_error,
        "kb_history": kb_history,
        "kb_history_error": kb_history_error,
    }
    _cache[name] = (now, data)
    return data


# --- render ---------------------------------------------------------------


def _product_on_page(name: str, product: str) -> bool:
    """Whether work keyed by `product` belongs to repo `name`: by Chart
    House's repo aliases, or because `name` is the product's home repo, which is
    the page that product's Chart House row links (steward's repo is substrate,
    CQ·189). The Course, the epics and the release notes all read this
    (through `_product_on_unit` below) so the sections of one page agree on
    which repos it covers."""
    if name in chart_house_build._repo_names_for(product):
        return True
    try:
        return crew_registry.home_repo(product) == name
    except crew_registry.RegistryUnavailable:
        return False


def _product_on_unit(repos: tuple[str, ...], product: str) -> bool:
    """Whether work keyed by `product` belongs to this unit's page: true when
    ANY one of its own `repos` matches (`_product_on_page`). A unit's repos
    are not always keyed by the same product (Vivy's three repos may carry
    three different product slugs), so every section that matches by product
    checks the whole list rather than one repo alone."""
    return any(_product_on_page(r, product) for r in repos)


def _log_swallowed(what: str, ex: BaseException) -> None:
    """Print a swallowed exception to stderr, never raising doing it — the
    same discipline `chart_house_build._log_swallowed` uses for its own
    per-course degrade. Reused here rather than re-imported so this module's
    render path stays free of a chart_house_build import at module top."""
    try:
        print(clean_log_field(f"project_build: {what} — {type(ex).__name__}: {ex}"),
              file=sys.stderr)
    except Exception:
        pass


def _fold_rows(rows: list[str]) -> str:
    """`rows` (already-rendered row HTML, oldest-last — whatever order the
    caller wants shown) with the first `_SHOW_FIRST` returned as they are,
    and any rest held under a closed `<details class="proj-fold">` reading
    "N more" — the one fold shape every list on this page shares, so a
    project with dozens of anything does not make scrolling the page
    defeat the point of a glance (the operator, 2026-11-16). `rows` at or
    under the cap come back untouched, with no fold at all."""
    if len(rows) <= _SHOW_FIRST:
        return "".join(rows)
    shown, rest = rows[:_SHOW_FIRST], rows[_SHOW_FIRST:]
    return ("".join(shown) + f'<details class="proj-fold"><summary>{len(rest)} more</summary>'
            + "".join(rest) + '</details>')


def _course_for(repos: tuple[str, ...]) -> library_client.CourseRecord | None:
    """This unit's live Course detail, with each entry's state and maturity
    resolved, or None when none of `repos` has a live Course.

    Matches a Course's own `product` key against any one of `repos`
    (`_product_on_unit`). Called ONCE from `_page`, feeding the glance tile,
    the status-sentence lede and the Course section alike — retiring the
    second `list_courses` read the old `_course_progress_for` made for the
    lede alone.

    Raises on a `list_courses` failure, like every Library read in this
    codebase; `_page` renders that distinctly from "no Course" for all three.
    A single course's `get_course` detail call degrades to its
    `list_courses` record (entries with no state/maturity) rather than
    taking the page down, the same discipline `chart_house_build._course_rows`
    applies."""
    for course in library_client.list_courses(status="live"):
        if _product_on_unit(repos, course.product):
            try:
                return library_client.get_course(course.id) or course
            except Exception as ex:
                _log_swallowed(f"course {course.id} detail unavailable", ex)
                return course
    return None


def _course_counts(course: library_client.CourseRecord) -> tuple[int, int, int]:
    """(passed, total, awaiting-your-signoff) for one Course — shared by the
    detail page's tile/lede and the index's Course column, so the two can
    never disagree about what "passed" or "awaits you" means. `awaiting` is
    `chart_house_build._awaits_signoff`'s own test (a specification actually
    written, not just `maturity == "proposed"`), applied per entry rather
    than added as a field on `waypoints.CourseProgress` — this module already
    holds the fetched `course.entries`, so no second read backs it either
    way."""
    entries = course.entries
    passed = sum(1 for e in entries if waypoints.is_passed(e))
    awaiting = sum(1 for e in entries if chart_house_build._awaits_signoff(e))
    return passed, len(entries), awaiting


def _unavailable_tile(label: str, href: str,
                      note: str = "the Library could not be reached") -> dict:
    """The one shape every glance tile takes on a failed read: `unavailable`
    in state `err`, never a zero or an empty state — the rule every tile
    below shares, named once here rather than six times. `note` names the
    failure when it is not the Library itself (the Now tile's run register)."""
    return {"label": label, "value": "unavailable",
            "note": note, "state": "err", "href": href}


def _course_glance(course: library_client.CourseRecord | None, now: dt.datetime) -> dict:
    """The Course tile's and lede's numbers, computed once from the already-
    fetched `course` (or `None` for "no Course")."""
    if course is None:
        return {"course": None, "passed": 0, "total": 0, "passed_within": 0, "awaiting": 0}
    passed, total, awaiting = _course_counts(course)
    passed_within = sum(1 for e in course.entries
                        if waypoints._passed_within(e, waypoints.WINDOWS[0], now))
    return {"course": course, "passed": passed, "total": total,
            "passed_within": passed_within, "awaiting": awaiting}


def _course_tile(glance: dict, error: bool) -> dict:
    if error:
        return _unavailable_tile("Course", "#course")
    course = glance["course"]
    if course is None:
        return {"label": "Course", "value": "no Course", "note": "", "state": "muted", "href": "#course"}
    value = f'{glance["passed"]} / {glance["total"]}'
    note = f'{glance["passed_within"]} passed in {waypoints.WINDOWS[0]}d'
    if glance["awaiting"]:
        n = glance["awaiting"]
        note += f' · {n} awaits you'
    state = "warn" if glance["awaiting"] else ("ok" if glance["passed"] else "muted")
    return {"label": "Course", "value": value, "note": note, "state": state, "href": "#course"}


def _status_sentence(glance: dict, error: bool) -> str:
    """The masthead's status sentence — the project's own position, not a
    description of the page (finding 10). Every value interpolated here is
    an int or a fixed word, never a Library-sourced string, so nothing needs
    escaping."""
    if error:
        return "Course progress unavailable."
    course = glance["course"]
    if course is None:
        return 'No live Course yet — see the <a href="/chart-house">Chart House</a>.'
    parts = [f'{glance["passed"]} of {glance["total"]} waypoints passed',
             f'{glance["passed_within"]} in the last {waypoints.WINDOWS[0]} days']
    if glance["awaiting"]:
        n = glance["awaiting"]
        parts.append(f'{n} spec{"s" if n != 1 else ""} awaits you')
    return " &middot; ".join(parts) + ' on its <a href="/chart-house">Course</a>.'


# A Course step's track class and visible glyph — colour is never the only
# signal (SC 1.4.1). Priority is state-then-maturity-then-specification, the
# same order `chart_house_build._step_class`/`_awaits_signoff` apply one
# layer up for the aggregate row: a step merely `maturity == "proposed"`
# with nothing written yet is NOT "awaiting your sign-off"
# (issue_01M1FN5GDQGHR1PXY4AG9QTBWX) — that is "proposed", the crew's own
# backlog, not the operator's.
_STEP_GLYPH = {"done": "✓", "approved": "◆", "awaiting": "!",
               "proposed": "·", "unspecified": ""}
_STEP_STATE_TEXT = {"done": "done", "approved": "approved",
                    "awaiting": "awaits your sign-off",
                    "proposed": "proposed, no spec yet", "unspecified": "not yet specified"}


def _step_label(entry: library_client.CourseEntry) -> str:
    if entry.state in ISSUE_TERMINAL:
        return "done"
    if entry.maturity == "approved":
        return "approved"
    if chart_house_build._awaits_signoff(entry):
        return "awaiting"
    if chart_house_build._proposed_without_spec(entry):
        return "proposed"
    return "unspecified"


def _course_step_row(entry: library_client.CourseEntry) -> str:
    """One step in the Course's sequence, linked to its issue page, with a
    glyph and an `aria-label` naming its state — matching Chart House's own
    awaiting/proposed split (finding 3) rather than the single colour wash
    `.step-proposed` used to carry for both."""
    cls = _step_label(entry)
    title_text = entry.title or entry.issue_id
    title = escape(title_text)
    href = escape(f"/engineering/issues/{quote(entry.issue_id, safe='')}", quote=True)
    aria = escape(f"{title_text} — {_STEP_STATE_TEXT[cls]}", quote=True)
    glyph = _STEP_GLYPH[cls]
    glyph_html = f'<span aria-hidden="true">{glyph}</span> ' if glyph else ""
    return (f'<a class="course-step step-{cls}" href="{href}" aria-label="{aria}">'
            f'{glyph_html}{title}</a>')


def _course_section(course: library_client.CourseRecord | None, error: bool) -> str:
    """The unit's live Course, each entry in plan order with its state
    marked, from the single `course` `_page` already fetched. Renders
    "unavailable" on a Library failure (never a false empty list) and "no
    Course" when `course` is `None`.

    The section links out to `/engineering/course#course-<product>` for the
    full Course page (the anchor `issue_build.course_anchor_href` builds),
    rather than duplicating that page's per-project section here."""
    if error:
        return ds.error_state("Course unavailable — the Library could not be reached.")
    if course is None:
        return '<p class="proj-note">No live Course for this project yet.</p>'
    steps = "".join(_course_step_row(e) for e in course.entries) or (
        '<p class="proj-note">This Course has no entries yet.</p>')
    href = escape(issue_build.course_anchor_href(course.product), quote=True)
    return (f'<div class="proj-course">'
            f'<div class="course-track">{steps}</div>'
            f'<p class="course-link"><a href="{href}">View on the Course page &rarr;</a></p>'
            f'</div>')


def _project_epics(repos: tuple[str, ...],
                    scope: frozenset[str]) -> tuple[list, list, dict[str, int]]:
    """The unit's open and recently-resolved epics, filtered to the
    viewer's scope before any grouping. Reuses `library_client.
    list_issue_items` (the same read `issue_build.live_html` makes) rather
    than a parallel fetch, then filters by `type == "epic"` and product,
    the way `issue_build._epic_and_correction_groups` would for the Epics
    page.

    An epic's `product` is a project slug, not always the same string as any
    of `repos` — "bosun" is the Bosun's product key but its repo is
    `agent-platform`. The match goes through `_product_on_unit`, the same
    match the Course section uses, so the two never disagree about which
    epics belong to which unit. `issue_build._in_scope` stays in front of
    it, filtering by the same scope (project-slug space) every other page
    filters by.

    Returns `(open, resolved, child_counts)`: open epics (active states)
    oldest-first, recently-resolved epics (terminal states) newest-first,
    and a map of epic id to the number of active work items under it
    (counted from the same items list, the way
    `issue_build._epic_and_correction_groups` groups by `parent_id`).
    The lists are UNCAPPED — `_epics_section` folds each one past
    `_SHOW_FIRST` (`_fold_rows`) rather than dropping anything, so every
    epic stays reachable on the page itself, not just at its own issue
    page."""
    items = [it for it in library_client.list_issue_items()
             if issue_build._in_scope(it.product, scope)]
    on_unit = {product: _product_on_unit(repos, product) for product in {it.product for it in items}}
    all_items = [it for it in items if on_unit[it.product]]
    epics = [it for it in all_items if it.type == ISSUE_TYPE_EPIC]
    child_counts: dict[str, int] = {}
    for it in all_items:
        if it.parent_id and it.state in ISSUE_ACTIVE and it.type != ISSUE_TYPE_EPIC:
            child_counts[it.parent_id] = child_counts.get(it.parent_id, 0) + 1
    # A declined epic keeps its stored state `open` (the Library leaves an
    # unapproved epic's state alone and records the decline in `maturity`),
    # so it is left out here: the operator has said its work will not happen.
    # Its own issue page still reaches it and offers Repropose (CQ·210).
    open_epics = sorted((it for it in epics if it.state in ISSUE_ACTIVE
                         and (it.maturity or "").strip() != "declined"),
                        key=lambda it: it.created_at)
    resolved = sorted((it for it in epics if it.state in ISSUE_TERMINAL),
                      key=lambda it: (it.resolved_at or dt.datetime.min, it.created_at),
                      reverse=True)
    return open_epics, resolved, child_counts


def _epic_row(epic: library_client.IssueRecord, child_counts: dict[str, int], now,
              show_maturity: bool) -> str:
    """One epic in the epics section: title linked to its issue page, with a
    count of active work items under it. `show_maturity` carries the
    maturity badge for an OPEN epic only — a resolved epic is done, and
    "maturity not set" on one reads as a gap in a plan that already shipped
    (finding 7)."""
    href = escape(f"/engineering/issues/{quote(epic.id, safe='')}", quote=True)
    badge = ""
    if show_maturity:
        maturity = (epic.maturity or "").strip()
        badge = (f'<span class="badge maturity maturity-{escape(maturity, quote=True)}">'
                 f'{escape(maturity)}</span>' if maturity
                 else '<span class="badge maturity maturity-unset">maturity not set</span>')
    children = child_counts.get(epic.id, 0)
    progress_str = (f'<span class="epic-progress">{children} '
                    f'work item{"s" if children != 1 else ""}</span>'
                    if children else "")
    age = issue_build._age(epic.created_at, now)
    return (f'<div class="proj-row epic-row">'
            f'<a class="epic-title" href="{href}">{escape(epic.title)}</a>'
            f'{badge}{progress_str}'
            f'<span class="proj-row-meta">{escape(age)} ago</span></div>')


def _epics_section(repos: tuple[str, ...], scope: frozenset[str], now) -> tuple[str, str]:
    """`(note, body)` for the Epics section: `note` is the h2's own summary
    ("2 open &middot; 1 resolved"), empty on a Library failure so the
    heading carries no false count. `body` renders "unavailable" on that
    failure (never a false empty list) and an empty state when the unit has
    no epics at all.

    Each state's list folds past `_SHOW_FIRST` (`_fold_rows`), so a project
    with dozens of epics stays scannable without dropping any of them."""
    try:
        open_epics, resolved, child_counts = _project_epics(repos, scope)
    except Exception:
        return "", ds.error_state("Epics unavailable — the Library could not be reached.")
    note = f'{len(open_epics)} open · {len(resolved)} resolved'
    if not open_epics and not resolved:
        return note, ds.empty_state("No epics for this project.")
    open_html = (_fold_rows([_epic_row(e, child_counts, now, True) for e in open_epics])
                 or '<p class="proj-note">No open epics.</p>')
    resolved_html = (_fold_rows([_epic_row(e, child_counts, now, False) for e in resolved])
                    or '<p class="proj-note">No recently resolved epics.</p>')
    body = (f'<div class="proj-list">{open_html}</div>'
            f'<h3 class="epic-subhead">Recently resolved</h3>'
            f'<div class="proj-list">{resolved_html}</div>')
    return note, body


# --- Velocity (CQ·198, epic E28) --------------------------------------------


def _velocity_glance(data: dict | None, label: str) -> dict | None:
    """This unit's current and prior week's score from the already-fetched
    `velocity_build.load()` result, matched by the registry's own `display`
    name (the velocity-report's own bucket taxonomy keys by a crew's display
    name, not a registry slug or a repo). `None` when `data` carries no
    history at all; a bucket missing from a week it does carry resolves to
    `None` for that week rather than raising, the same "no bucket" reading
    `_velocity_section` has always given a scoreless week (reviewer, #449)."""
    if data is None:
        return None
    history = data.get("history") or []
    if not history:
        return None
    current = (history[-1].get("buckets") or {}).get(label)
    previous = (history[-2].get("buckets") or {}).get(label) if len(history) >= 2 else None
    return {"current": current, "previous": previous, "history": history}


def _velocity_tile(glance: dict | None, error: bool) -> dict:
    if error:
        return _unavailable_tile("Velocity", "#velocity")
    if glance is None or not isinstance(glance["current"], (int, float)):
        return {"label": "Velocity", "value": "—", "note": "no velocity recorded",
                "state": "muted", "href": "#velocity"}
    current, previous = glance["current"], glance["previous"]
    if isinstance(previous, (int, float)):
        arrow = "▲" if current > previous else ("▼" if current < previous else "—")
        note = f'last week {previous:.0f} {arrow}'
    else:
        note = "no prior week"
    return {"label": "Velocity", "value": f"{current:.0f}", "note": note,
            "state": "muted", "href": "#velocity"}


def _velocity_trend_compact(history: list[dict], label: str) -> str:
    """One compact mono row of week/score pairs — replacing the four
    full-width `proj-row` cards the trend used to render one score per line
    (finding 6)."""
    pairs = []
    for h in history:
        score = (h.get("buckets") or {}).get(label)
        value = f"{score:.0f}" if isinstance(score, (int, float)) else "—"
        pairs.append(f'<span class="vel-pair"><span class="vel-week">{escape(h.get("week", ""))}</span>'
                     f'<span class="vel-score">{value}</span></span>')
    return '<div class="vel-trend mono">' + "".join(pairs) + '</div>'


def _velocity_section(data: dict | None, error: bool, label: str) -> str:
    """The unit's bucket in the newest `velocity-report` memory, from the
    already-fetched `data` — one compact trend row for the whole history.

    "No velocity recorded" when the NEWEST report carries no bucket of this
    name — a unit the rollup has never tracked, or has stopped tracking,
    reads the same as one tracked but scoreless — never a false zero.
    "Unavailable" on a Library failure, never a false empty state."""
    if error:
        return ds.error_state("Velocity unavailable — the Library could not be reached.")
    glance = _velocity_glance(data, label)
    if glance is None or not isinstance(glance["current"], (int, float)):
        return ds.empty_state("No velocity recorded for this project.")
    fresh = velocity_build.freshness(data)
    return (_velocity_trend_compact(glance["history"], label)
            + f'<p class="proj-note">As of {escape(fresh.text)}.</p>')


# --- Recently finished (CQ·198, epic E28) -----------------------------------

# The trailing window "recently finished" reports over — a week, matching the
# epic's own wording ("what it finished in the last seven days").
_RECENT_WINDOW_DAYS = 7


def _within_window(when: dt.datetime | None, days: int, now: dt.datetime) -> bool:
    """Whether `when` sits in the trailing `days`, never in the future — the
    same boundary `waypoints._passed_within` uses for "passed within N days",
    reused here so "resolved" and "merged" windows read the same way."""
    if when is None:
        return False
    age = now - when
    return dt.timedelta(0) <= age <= dt.timedelta(days=days)


def _recent_resolved_items(slug: str, now: dt.datetime) -> list[library_client.IssueRecord]:
    """Work items of this unit's own product — a unit's product is its own
    slug (the same keying `crews_build._work_by_crew` reads `item.product`
    by) — resolved within `_RECENT_WINDOW_DAYS`, newest first. Raises on a
    Library failure like every other read in this module."""
    items = library_client.list_issue_items()
    resolved = [it for it in items
               if it.product == slug and it.state in ISSUE_TERMINAL
               and _within_window(it.resolved_at, _RECENT_WINDOW_DAYS, now)]
    resolved.sort(key=lambda it: it.resolved_at, reverse=True)
    return resolved


def _recent_item_row(item: library_client.IssueRecord, now: dt.datetime) -> str:
    href = escape(f"/engineering/issues/{quote(item.id, safe='')}", quote=True)
    age = issue_build._age(item.resolved_at, now)
    return (f'<div class="proj-row"><a class="proj-row-title" href="{href}">{escape(item.title)}</a>'
            f'<span class="proj-row-meta">resolved {escape(age)} ago</span></div>')


def _recent_items_html(slug: str, now: dt.datetime, items: list | None = None,
                       fetch_error: bool = False) -> str:
    """`items`/`fetch_error` let `_page` pass down the one `_recent_resolved_
    items` read it already made (so the h2's own item count agrees with
    what's rendered below it); omitted, this fetches for itself, which every
    existing direct caller of this function still relies on."""
    if fetch_error:
        return ds.error_state("Work items unavailable — the Library could not be reached.")
    if items is None:
        try:
            items = _recent_resolved_items(slug, now)
        except Exception:
            return ds.error_state("Work items unavailable — the Library could not be reached.")
    if not items:
        return ds.empty_state("No work items resolved in the last 7 days.")
    return '<div class="proj-list">' + _fold_rows([_recent_item_row(it, now) for it in items]) + '</div>'


def _recent_merged_prs(merged_prs: list[dict], now: dt.datetime) -> list[dict]:
    """`merged_prs` (the existing `_merged_prs` read, already fetched and
    cached by `_fetch`) narrowed to `_RECENT_WINDOW_DAYS` — no second Library
    call for this section."""
    return [r for r in merged_prs if _within_window(r.get("merged_at"), _RECENT_WINDOW_DAYS, now)]


def _recent_merged_html(repo_exists: bool, merged_prs: list[dict],
                        activity_error: str | None, now: dt.datetime) -> str:
    if not repo_exists:
        return ds.empty_state(
            "No GitHub repo declared for this project — nothing to read for merged pull requests.")
    if activity_error is not None:
        return ds.error_state(activity_error)
    recent = _recent_merged_prs(merged_prs, now)
    if not recent:
        return ds.empty_state("No pull requests merged in the last 7 days.")
    return '<div class="proj-list">' + _fold_rows([_merged_row(r) for r in recent]) + '</div>'


def _older_merged_prs(merged_prs: list[dict], now: dt.datetime) -> list[dict]:
    """The unit's merged pull requests outside the trailing 7-day window but
    inside the 90-day one `_fetch` already read, newest first and uncapped —
    the old standalone "Recently merged" section, folded under Shipped
    rather than duplicating what the 7-day list above it already shows
    (finding 1). `_older_merged_fold` folds this past `_SHOW_FIRST`
    (`_fold_rows`) rather than capping it a second time, so every merge in
    the 90-day window stays reachable."""
    recent_ids = {(r["repo"], r["number"]) for r in _recent_merged_prs(merged_prs, now)}
    return [r for r in merged_prs if (r["repo"], r["number"]) not in recent_ids]


def _older_merged_fold(repo_exists: bool, merged_prs: list[dict],
                       activity_error: str | None, now: dt.datetime) -> str:
    if not repo_exists or activity_error is not None:
        return ""
    older = _older_merged_prs(merged_prs, now)
    if not older:
        return ""
    # One closed fold with a count, never every older merge: the 90-day
    # window holds over a thousand merges for a busy unit, and rendering them
    # all made the library page four times its size. The last-7-days list
    # above already folds past `_SHOW_FIRST`.
    n = len(older)
    shown = older[:_SHOW_FIRST]
    rows = "".join(_merged_row(r) for r in shown)
    more = f' · newest {len(shown)} shown' if n > len(shown) else ""
    return (f'<details class="proj-fold"><summary>{n} more merged in the last '
            f'{_MERGED_WINDOW_DAYS} days{more}</summary><div class="proj-list">{rows}</div></details>')


def _shipped_section(slug: str, repo_exists: bool, merged_prs: list[dict],
                     activity_error: str | None, now: dt.datetime,
                     resolved_items: list, resolved_fetch_error: bool) -> tuple[str, str]:
    """`(note, body)` for the Shipped section — "what finished in the last
    seven days" (the epic's own wording). `note` counts resolved work items
    and merged pull requests; empty on a failed read for either, rather than
    a false count in the heading."""
    items_html = _recent_items_html(slug, now, items=resolved_items, fetch_error=resolved_fetch_error)
    merged_html = _recent_merged_html(repo_exists, merged_prs, activity_error, now)
    note = ""
    if not resolved_fetch_error and activity_error is None:
        recent_merged = _recent_merged_prs(merged_prs, now) if repo_exists else []
        note = (f'{len(resolved_items)} item{"s" if len(resolved_items) != 1 else ""} '
                f'· {len(recent_merged)} PR{"s" if len(recent_merged) != 1 else ""}')
    body = (f'<h3 class="epic-subhead">Work items resolved</h3>'
            f'{items_html}'
            f'<h3 class="epic-subhead">Pull requests merged</h3>'
            f'{merged_html}'
            f'{_older_merged_fold(repo_exists, merged_prs, activity_error, now)}'
            f'<p class="proj-note">Trailing 7 days, as of '
            f'{escape(orient_time.fmt(now, assume_utc=True))}.</p>')
    return note, body


# --- Now (CQ·198, epic E28) --------------------------------------------------


def _unit_sessions(repos: tuple[str, ...], sessions: list) -> list:
    """Every live session attributed to one of `repos`, through
    `crews_build._sessions_by_repo`'s own match (a session's `crew` resolved
    to its home repo) rather than a second attribution rule grown here."""
    by_repo = crews_build._sessions_by_repo(sessions)
    return [s for repo in repos for s in by_repo.get(repo, [])]


def _unit_live_runs(repos: tuple[str, ...], runs: list) -> list:
    """Every live-register run attributed to one of `repos`, through
    `crews_build._live_runs_by_crew`'s own match. No finished-run read backs
    this page, so `finished_ids` is empty — this page draws no distinction
    between a live run and one that has since finished, which `/crews`'
    finished-run panel exists to make and this page does not."""
    by_repo = crews_build._live_runs_by_crew(runs, frozenset())
    return [r for repo in repos for r in by_repo.get(repo, [])]


def _session_row_html(session, whole_fleet: bool) -> str:
    name = escape(session.session or "—")
    return (f'<div class="proj-row"><span class="proj-row-ref">{name}</span>'
            f'<span class="proj-row-title">{crews_build._working_on_html(session, whole_fleet)}</span></div>')


def _now_sessions_html(repos: tuple[str, ...], whole_fleet: bool,
                       result: library_client.LiveSessionsResult | None = None) -> str:
    """`result` lets `_page` pass down the one `list_live_sessions` read it
    already made for the Now tile; omitted, this fetches for itself, which
    every existing direct caller of this function still relies on."""
    if result is None:
        try:
            result = library_client.list_live_sessions()
        except Exception:
            return ds.error_state("Crew session unavailable — the Library could not be reached.")
    if not result.available:
        reason = result.reason or "no reason given"
        return ds.error_state(f"Session state is unavailable right now — {reason}.")
    sessions = _unit_sessions(repos, result.sessions)
    # Inside `.cr`, so crews_build's `.cr .cr-sess-quiet` styling applies (reviewer, #449).
    body = ('<div class="cr"><div class="proj-list">'
            + _fold_rows([_session_row_html(s, whole_fleet) for s in sessions]) + '</div></div>'
           if sessions else ds.empty_state("No crew session is running right now."))
    as_of = (f'<p class="proj-note">As of {escape(orient_time.fmt(result.generated_at, assume_utc=True))}.</p>'
            if result.generated_at else "")
    return body + as_of


def _now_runs_html(repos: tuple[str, ...],
                   result: library_client.LiveRunsResult | None = None) -> str:
    """`result` — see `_now_sessions_html`'s own docstring."""
    if result is None:
        try:
            result = library_client.list_live_runs()
        except Exception:
            return ds.error_state("Live runs unavailable — the Library could not be reached.")
    if not result.available:
        reason = result.reason or "no reason given"
        return ds.error_state(f"Live Bosun state is unavailable right now — {reason}.")
    runs = _unit_live_runs(repos, result.runs)
    body = ('<div class="cr"><div class="cr-live-runs">'
            + _fold_rows([crews_build._live_run_line_html(r) for r in runs]) + '</div></div>'
           if runs else ds.empty_state("No runs on foot right now."))
    as_of = (f'<p class="proj-note">As of {escape(orient_time.fmt(result.generated_at, assume_utc=True))}.</p>'
            if result.generated_at else "")
    return body + as_of


def _now_open_prs_html(repo_exists: bool, open_prs: list[dict], activity_error: str | None) -> str:
    if not repo_exists:
        return ds.empty_state(
            "No GitHub repo declared for this project — nothing to read for open pull requests.")
    if activity_error is not None:
        return ds.error_state(activity_error)
    if not open_prs:
        return ds.empty_state("No open pull requests.")
    return '<div class="feed">' + _fold_rows([merge_queue_build._row(r) for r in open_prs]) + '</div>'


def _now_glance(repos: tuple[str, ...], sessions_result: library_client.LiveSessionsResult | None,
                runs_result: library_client.LiveRunsResult | None) -> dict:
    """Whether this unit is "working" right now — ok on
    `crews_build._is_working` or a live run, muted when quiet — from the
    SAME two reads `_now_section` renders in full below the tile."""
    sessions = (_unit_sessions(repos, sessions_result.sessions)
               if sessions_result is not None and sessions_result.available else [])
    runs = (_unit_live_runs(repos, runs_result.runs)
           if runs_result is not None and runs_result.available else [])
    working = any(crews_build._is_working(s) for s in sessions) or bool(runs)
    return {"working": working, "sessions": sessions, "runs": runs}


def _now_tile(glance: dict, error: str | None, repo_exists: bool,
             open_prs: list[dict], activity_error: str | None) -> dict:
    """`error` is the unavailable tile's note when the live reads failed,
    otherwise None."""
    if error:
        return _unavailable_tile("Now", "#now", error)
    parts = []
    working_sessions = [s for s in glance["sessions"] if crews_build._is_working(s)]
    runs = glance["runs"]
    if len(working_sessions) == 1:
        parts.append(f'{working_sessions[0].session or "a session"} working')
    elif working_sessions:
        parts.append(f'{len(working_sessions)} working')
    elif not runs:
        # "quiet" only when nothing is running either: a live run with no
        # working session reads "working" in the value, and the note must
        # not contradict it (reviewer, PR #452 round 2).
        parts.append("quiet")
    if runs:
        parts.append(f'{len(runs)} run{"s" if len(runs) != 1 else ""}')
    if repo_exists and activity_error is None:
        n = len(open_prs)
        parts.append(f'{n} PR{"s" if n != 1 else ""} open')
    note = " · ".join(parts)
    state = "ok" if glance["working"] else "muted"
    value = "working" if glance["working"] else "quiet"
    return {"label": "Now", "value": value, "note": note, "state": state, "href": "#now"}


def _now_section(repos: tuple[str, ...], whole_fleet: bool, repo_exists: bool,
                 open_prs: list[dict], activity_error: str | None,
                 sessions_result: library_client.LiveSessionsResult | None,
                 sessions_error: bool, runs_result: library_client.LiveRunsResult | None,
                 runs_error: bool) -> str:
    sessions_html = (ds.error_state("Crew session unavailable — the Library could not be reached.")
                     if sessions_error else _now_sessions_html(repos, whole_fleet, sessions_result))
    runs_html = (ds.error_state("Live runs unavailable — the Library could not be reached.")
                if runs_error else _now_runs_html(repos, runs_result))
    prs_count = f' <span class="note">· {len(open_prs)}</span>' if (repo_exists and activity_error is None) else ""
    return (f'<h3 class="epic-subhead">Crew session</h3>{sessions_html}'
            f'<h3 class="epic-subhead">Live runs</h3>{runs_html}'
            f'<h3 class="epic-subhead">Open pull requests{prs_count}</h3>'
            f'{_now_open_prs_html(repo_exists, open_prs, activity_error)}')


# How many changelog/release-note entries to read per project — wider than
# `_SHOW_FIRST` so the "N more" fold these sections render (`_fold_rows`)
# has entries to hold, rather than a cap that coincides with the fold line.
_CHANGELOG_LIMIT = 30
_RELEASE_NOTES_LIMIT = 30


def _products_for_repo(name: str) -> list[str]:
    """Project slug(s) for GitHub repo `name`: the reverse of
    `chart_house_build._repo_names_for`, then any unit whose home repo it is
    (`_product_on_page`), then the repo's own name. Release notes are filed by
    hand under whatever product the author types, and the fleet-wide
    `/products/release-notes` fetches a scoped viewer's notes by project
    slug, so this section keys by slug too (`bosun` for the repo
    `agent-platform`). The changelog is keyed by repo name instead; see
    `_changelog_entries`."""
    aliased = [product for product in chart_house_build._repo_aliases()
               if name in chart_house_build._repo_names_for(product)]
    if aliased:
        return aliased
    try:
        homed = [slug for slug in crew_registry.units() if _product_on_page(name, slug)]
    except crew_registry.RegistryUnavailable:
        homed = []
    return homed or [name]


def _changelog_entries(repos: tuple[str, ...]) -> list[library_client.SignalRecord]:
    """The unit's most recent changelog entries across every one of `repos`,
    through the same fan-out and author-source filter `/engineering/
    changelog` uses (`changelog_build.changelog_live_html`).

    Changelog signals carry the REPO name as their `product`, unlike epics
    or the Course, so this section keys by `repos` directly rather than
    going through any alias — `_changelog_entries("agent-platform")` showed
    an empty changelog over 163 live entries the one time this was kept by
    the Bosun's `bosun` product key instead."""
    rows = archives_build.fan_out(
        "changelog", cap_per_product=_CHANGELOG_LIMIT,
        source=sorted(changelog_build.CHANGELOG_AUTHORED_SOURCES),
        products=list(repos))
    rows.sort(key=lambda s: s.produced_at or s.ingested_at, reverse=True)
    return rows[:_CHANGELOG_LIMIT]


def _unit_products(repos: tuple[str, ...]) -> list[str]:
    """Every product slug any of `repos` is filed under (`_products_for_repo`),
    de-duplicated in first-seen order across the repo list. Release notes are
    read by this union; the "view all" link picks the first entry, the same
    choice the repo-keyed page always made when a repo carried more than one
    alias."""
    out: list[str] = []
    for repo in repos:
        for product in _products_for_repo(repo):
            if product not in out:
                out.append(product)
    return out


def _release_note_entries(repos: tuple[str, ...]) -> list[library_client.SignalRecord]:
    """The unit's most recent release notes, through the same fan-out
    `/products/release-notes` uses, restricted to the union of `repos`' own
    product slug(s) (`_unit_products`)."""
    rows = archives_build.fan_out(
        release_notes_build._KIND, cap_per_product=_RELEASE_NOTES_LIMIT,
        products=_unit_products(repos))
    rows.sort(key=lambda s: s.produced_at or s.ingested_at, reverse=True)
    return rows[:_RELEASE_NOTES_LIMIT]


def _changelog_link(repo: str) -> str:
    href = escape(f"/engineering/changelog?product={quote(repo, safe='')}", quote=True)
    return (f'<p class="section-link"><a href="{href}">'
            f'View the full changelog for {escape(repo)} &rarr;</a></p>')


# --- spend (CQ·199) ---------------------------------------------------------

# This page's own trailing window, in addition to Chart House's own
# WINDOW_DAYS (30) figure both /crews' per-crew cost column and Chart
# House already read. Not a second definition of 30: aliased to Chart
# House's own constant so the two can't drift apart.
_SPEND_SHORT_WINDOW_DAYS = 7
_SPEND_WINDOW_DAYS = chart_house_build.WINDOW_DAYS


def _spend(slug: str, now: dt.datetime) -> dict:
    """The unit's recorded agent spend over the trailing
    `_SPEND_SHORT_WINDOW_DAYS` and `_SPEND_WINDOW_DAYS`: the same sum
    `/crews`' per-crew cost column and Chart House's own rollup both read
    (`library_client.cost_rollup_by_project` over `library_client.
    list_finished_runs`), looked up through `chart_house_build._cost_for`.

    The rollup is keyed by the unit's slug (`bosun`, `svc`), never by a
    repository, and `_cost_for` already folds in the unit's extra ledger
    names (`selector-backend` under `selector`). So this takes the slug once:
    summing per repository would miss a unit whose repository is not its
    slug and count an aliased repository twice.

    One Library call, at the wider window: the narrower figure is sliced
    from that same run list by its own timestamp. Raises on a Library
    failure like every other read in this module; `_spend_section` is what
    catches it."""
    since_30 = now - dt.timedelta(days=_SPEND_WINDOW_DAYS)
    runs_30 = library_client.list_finished_runs(since_30, now)
    since_7 = now - dt.timedelta(days=_SPEND_SHORT_WINDOW_DAYS)
    runs_7 = [r for r in runs_30 if (r.produced_at or r.ingested_at) >= since_7]
    return {
        "spend_7": chart_house_build._cost_for(slug, library_client.cost_rollup_by_project(runs_7)),
        "spend_30": chart_house_build._cost_for(slug, library_client.cost_rollup_by_project(runs_30)),
    }


def _spend_line(window_days: int, row: dict | None) -> str:
    if row is None:
        return (f'<div class="proj-row"><span class="proj-row-title">no spend recorded</span>'
                f'<span class="proj-row-meta">trailing {window_days} days</span></div>')
    runs = row["runs"]
    return (f'<div class="proj-row"><span class="proj-row-title">${row["cost_usd"]:,.2f}</span>'
            f'<span class="proj-row-meta">trailing {window_days} days &middot; '
            f'{runs} run{"s" if runs != 1 else ""}</span></div>')


def _spend_tile(spend: dict | None, error: bool) -> dict:
    if error:
        return _unavailable_tile("Spend", "#spend")
    row_7 = (spend or {}).get("spend_7")
    row_30 = (spend or {}).get("spend_30")
    value = f'${row_7["cost_usd"]:,.2f}' if row_7 else "no spend recorded"
    note = f'{_SPEND_SHORT_WINDOW_DAYS} days'
    if row_7:
        note += f' · {row_7["runs"]} run{"s" if row_7["runs"] != 1 else ""}'
    if row_30:
        note += f' · ${row_30["cost_usd"]:,.2f} over {_SPEND_WINDOW_DAYS}d'
    return {"label": "Spend", "value": value, "note": note, "state": "muted", "href": "#spend"}


def _spend_section(spend: dict | None, error: bool, now: dt.datetime) -> str:
    """The unit's recorded agent spend, 7- and 30-day, from the already-
    fetched `spend` (or `None` for a failed read). Renders "unavailable" on
    that failure, never a false $0.00; `_cost_for`'s own `None` keeps that
    distinction for "no spend recorded"."""
    if error:
        return ds.error_state("Spend unavailable — the Library could not be reached.")
    lines = [_spend_line(_SPEND_SHORT_WINDOW_DAYS, spend["spend_7"]),
             _spend_line(_SPEND_WINDOW_DAYS, spend["spend_30"])]
    when = merge_queue_build._short_date(now)
    return (f'<div class="proj-list">{_fold_rows(lines)}</div>'
            f'<p class="proj-note">Spend read live from the Library, as of {escape(when)}.</p>')


# --- CI (CQ·199) -------------------------------------------------------------

_CI_WINDOW_DAYS = 30
_CI_KIND = "test-result"
# A test-result record names its repository only in its run link.
_CI_RUN_REPO = re.compile(r"^https://github\.com/[^/]+/([^/]+)/actions/runs/")


def _ci_repo(record) -> str | None:
    m = _CI_RUN_REPO.match((record.meta or {}).get("run_url") or "")
    return m.group(1) if m else None


def _unit_ci(slug: str, now: dt.datetime) -> dict[str, list]:
    """The unit's `source=ci kind=test-result` records from the trailing
    `_CI_WINDOW_DAYS`, grouped by the repository their run link names.

    A record's `product` is the repository's UNIT (`library` holds both
    `library`'s and `knowledge`'s runs, `bosun` holds `agent-platform`'s),
    so this reads once by the unit's slug and splits by repository.

    Reads newest-first through `library_client.iter_signals` and stops at the
    first row ingested before the window opens: `library` alone held 9,260
    test-result records on 2026-11-15, 4,530 of them ingested in the last 30
    days, so a capped read covered about two days and a full read took 4.8s.
    A record is ingested at or after it is produced, so stopping on
    `ingested_at` drops no record produced inside the window. Raises on a
    Library failure like every other read here."""
    cutoff = now - dt.timedelta(days=_CI_WINDOW_DAYS)
    by_repo: dict[str, list] = {}
    for r in library_client.iter_signals(kind=[_CI_KIND], product=slug):
        if r.ingested_at < cutoff:
            break
        if r.source != engineering_e2e_build.CI_SOURCE:
            continue
        if (r.produced_at or r.ingested_at) < cutoff:
            continue
        by_repo.setdefault(_ci_repo(r), []).append(r)
    return by_repo


def _repo_ci_summary(records: list) -> dict | None:
    """One repository's latest run and pass rate, or `None` for "no CI"."""
    if not records:
        return None
    latest = max(records, key=lambda r: r.produced_at or r.ingested_at)
    passing = sum(1 for r in records if engineering_e2e_build._status_of(r) == "pass")
    # Only runs captured since the Bosun's CQ·692 carry `duration_s`; nothing
    # was backfilled, so the median names how many runs it covers.
    durations = [d for r in records
                 if isinstance(d := (r.meta or {}).get("duration_s"), (int, float))]
    return {"latest": latest, "pass_rate": passing / len(records), "total": len(records),
            "median_s": statistics.median(durations) if durations else None,
            "timed": len(durations)}


def _ci_duration_html(info: dict) -> str:
    if info["median_s"] is None:
        return '<span class="proj-row-meta">duration not recorded</span>'
    timed = info["timed"]
    return (f'<span class="proj-row-meta">median {crews_build._fmt_duration(info["median_s"])} '
            f'over {timed} timed run{"s" if timed != 1 else ""}</span>')


_CI_STATUS_GLYPH = {"pass": "✓", "fail": "✕"}


def _ci_row(repo: str, info: dict | None) -> str:
    label = escape(repo)
    if info is None:
        return (f'<div class="proj-row">'
                f'<span class="proj-row-ref mono">{label}</span>'
                f'<span class="proj-row-title">no CI</span></div>')
    latest = info["latest"]
    status_word = engineering_e2e_build._status_of(latest)
    status = escape(status_word)
    glyph = _CI_STATUS_GLYPH.get(status_word, "")
    glyph_html = (f'<span class="ci-glyph ci-{status_word}" aria-hidden="true">{glyph}</span> '
                 if glyph else "")
    when = escape(merge_queue_build._short_date(latest.produced_at or latest.ingested_at))
    run_html = engineering_e2e_build._run_link(latest)
    pct = f'{info["pass_rate"] * 100:.0f}%'
    runs = info["total"]
    return (f'<div class="proj-row">'
            f'<span class="proj-row-ref mono">{label}</span>'
            f'<span class="proj-row-title">{glyph_html}{status} &middot; {when}</span>'
            f'{run_html}'
            f'<span class="proj-row-meta proj-ci-rate">{pct} passing &middot; {runs} '
            f'run{"s" if runs != 1 else ""} over {_CI_WINDOW_DAYS}d</span>'
            f'{_ci_duration_html(info)}</div>')


def _ci_glance(repos: tuple[str, ...], by_repo: dict[str, list] | None) -> dict[str, dict | None]:
    """Each of `repos`' `_repo_ci_summary`, from the already-fetched
    `by_repo` (or `{}` when the unit has no repo)."""
    by_repo = by_repo or {}
    return {repo: _repo_ci_summary(by_repo.get(repo, [])) for repo in repos}


def _ci_tile(summaries: dict[str, dict | None], repo_exists: bool, error: bool) -> dict:
    if error:
        return _unavailable_tile("CI", "#ci")
    if not repo_exists:
        return {"label": "CI", "value": "no CI", "note": "no repo declared",
                "state": "muted", "href": "#ci"}
    infos = [info for info in summaries.values() if info is not None]
    if not infos:
        return {"label": "CI", "value": "no CI", "note": "no runs in 30d",
                "state": "muted", "href": "#ci"}
    statuses = {repo: engineering_e2e_build._status_of(info["latest"])
               for repo, info in summaries.items() if info is not None}
    failing = sorted(repo for repo, s in statuses.items() if s == "fail")
    passing = sorted(repo for repo, s in statuses.items() if s == "pass")
    note = " · ".join(f'{repo} {"failing" if s == "fail" else ("passing" if s == "pass" else s)}'
                             for repo, s in sorted(statuses.items()))
    total = sum(info["total"] for info in infos)
    passed = sum(round(info["pass_rate"] * info["total"]) for info in infos)
    pct = f'{(passed / total * 100):.0f}%' if total else "0%"
    note += f' · {pct} over {_CI_WINDOW_DAYS}d'
    if failing:
        return {"label": "CI", "value": "failing", "note": note, "state": "err", "href": "#ci"}
    if passing and len(passing) == len(statuses):
        return {"label": "CI", "value": "passing", "note": note, "state": "ok", "href": "#ci"}
    return {"label": "CI", "value": "no CI", "note": note, "state": "muted", "href": "#ci"}


def _ci_section(repos: tuple[str, ...], by_repo: dict[str, list] | None, error: bool,
                now: dt.datetime) -> str:
    """Each of the unit's repos' latest CI run and its trailing
    `_CI_WINDOW_DAYS` pass rate, from the already-fetched `by_repo`. Renders
    "unavailable" on a Library failure, and "no CI" for a repo with no
    record in the window rather than a zeroed rate."""
    if error:
        return ds.error_state("CI unavailable — the Library could not be reached.")
    summaries = _ci_glance(repos, by_repo)
    html = _fold_rows([_ci_row(repo, summaries[repo]) for repo in repos])
    when = merge_queue_build._short_date(now)
    return (f'<div class="proj-list">{html}</div>'
            f'<p class="proj-note">CI read live from the Library\'s test-result '
            f'signals, as of {escape(when)}.</p>')


def _merged_row(r: dict) -> str:
    safe_url = safe_http_url(r["url"])
    # Named by repo as well as number, as the open-PR rows are: a unit's repos
    # can each hold a PR with the same number (reviewer, PR #447).
    label = escape(f"{r['repo']} #{r['number']}")
    ref = (f'<a href="{escape(safe_url, quote=True)}" target="_blank" rel="noopener">{label}</a>'
           if safe_url is not None else label)
    when = merge_queue_build._short_date(r["merged_at"])
    return (f'<div class="proj-row"><span class="proj-row-ref">{ref}</span>'
            f'<span class="proj-row-title">{escape(r["title"])}</span>'
            f'<span class="proj-row-meta">{escape(r["author"])} · merged {escape(when)}</span></div>')


def _bead_block(bead: dict | None, bead_error: str | None = None) -> str:
    # bead["url"] is a same-site path this module built itself
    # (`/reference/doc/{id}`), not an external URL read off GitHub — the
    # `safe_http_url` scheme+netloc check the PR/commit rows below need
    # doesn't apply, and would reject a path with no scheme.
    if bead is not None:
        return (f'<a class="proj-bead" href="{escape(bead["url"], quote=True)}" '
                f'target="_blank" rel="noopener">{escape(bead["title"])} — open ↗</a>')
    # A Library failure renders distinctly from "no bead on file"
    # (issue_01M1MWSCCJP7THRV8YG1KDZ2YE) — the two used to collapse into the
    # same None.
    if bead_error is not None:
        return ds.error_state(bead_error)
    return '<p class="proj-note">No bead on file for this project yet.</p>'


def _kb_short_date(when: object) -> str:
    """`committed_at` (a naive-UTC `datetime`, `library_client._iso`'s own
    convention) to a short 'Jul 18' date in MST — `merge_queue_build.
    _short_date`'s rendering, reused in substance, built from a `datetime`
    rather than a raw ISO string since that is the shape `KnowledgeHistoryRow`
    already carries."""
    if when is None:
        return "—"
    mst = orient_time.to_mst(when, assume_utc=True)
    return mst.strftime("%b %-d") if mst else "—"


def _group_by_commit(rows: list) -> list[tuple[str, list]]:
    """`rows` (newest-first, one row per document changed in one commit) to
    `(commit, [row, ...])` pairs, preserving order. Assumes every commit's
    rows arrive contiguously, which is how the route serves them — a commit
    is the route's own paging unit (`library_client.list_knowledge_history`'s
    docstring), so its rows are never interleaved with another commit's."""
    groups: list[tuple[str, list]] = []
    for row in rows:
        if groups and groups[-1][0] == row.commit:
            groups[-1][1].append(row)
        else:
            groups.append((row.commit, [row]))
    return groups


def _kb_doc_line(row) -> str:
    status = escape(row.status)
    if row.doc_id is not None:
        href = f"/reference/doc/{quote(row.doc_id, safe='/')}"
        label = escape(row.title or row.doc_id)
        doc = f'<a href="{escape(href, quote=True)}">{label}</a>'
    else:
        # No index row for this path (a deleted document, the old half of a
        # rename, or a kind the index never holds) — shown as plain text from
        # `source_ref`, never linked, and never called a deletion unless
        # `status` itself says so (library_client.KnowledgeHistoryRow's own
        # docstring).
        doc = escape(row.source_ref or "(unknown path)")
    return f'<div class="kb-doc"><span class="kb-doc-status">{status}</span> {doc}</div>'


def _kb_commit_block(commit: str, rows: list) -> str:
    when = _kb_short_date(rows[0].committed_at)
    subject = escape(rows[0].subject)
    docs_html = "".join(_kb_doc_line(r) for r in rows)
    return (f'<div class="proj-row kb-commit">'
            f'<div class="kb-commit-head"><span class="proj-row-ref mono">{escape(commit[:7])}</span>'
            f'<span class="proj-row-title">{subject}</span>'
            f'<span class="proj-row-meta">{when}</span></div>'
            f'<div class="kb-docs">{docs_html}</div></div>')


def _kb_history_block(rows: list, error: str | None) -> str:
    # A Library failure (503, or any other transport problem) renders
    # distinctly from "no knowledge history" — the same collapse `_bead_block`
    # avoids for the bead section, and for the same reason: an outage must not
    # read as an empty queue.
    if error is not None:
        return ds.error_state(error)
    groups = _group_by_commit(rows)
    if not groups:
        # Also what a 400 (unknown project, or one out of this credential's
        # view) renders as — `library_client.list_knowledge_history` collapses
        # that into an empty list, so this is the one message both cases need.
        return ds.empty_state("No knowledge history for this project.")
    return '<div class="proj-list">' + "".join(
        _kb_commit_block(c, rs) for c, rs in groups) + '</div>'


def _repo_links(repos: tuple[str, ...]) -> str:
    """Every one of the unit's own repos, each linking out to its GitHub
    page — the lede's "about" clause for a unit that may carry more than
    one, where the old repo-keyed page linked exactly one."""
    return ", ".join(
        f'<a href="{escape(f"https://github.com/{crew_registry.repo_github_owner(r)}/{r}", quote=True)}" '
        f'target="_blank" rel="noopener">{escape(r)}</a>'
        for r in repos)


# Which design-system brand token each Deck colour role sets (CQ·202).
_THEME_TOKENS = (("accent", "--brand"), ("on_accent", "--on-brand"),
                 ("wash", "--brand-wash"), ("on_wash", "--brand-ink"))


def _theme_css(slug: str) -> str:
    """The unit's Deck theme as brand-token overrides for its page, light
    under `:root` and dark under `[data-theme="dark"]`, in the same order
    `design_system.TOKENS` uses so the dark block still wins in dark mode.
    Empty, leaving Orient's own brand tokens, when the Library serves no
    theme name for `slug`, names a theme its palette lacks, or cannot be
    read. Only `slug` is looked up, and `detail_html` has already checked
    the viewer may see it, so no other project's theme reaches the page."""
    try:
        name = library_client.get_project_themes().get(slug)
        if name is None:
            return ""
        entry = library_client.get_theme_palette().get(name)
    except Exception as ex:  # noqa: BLE001 — a theme outage must not cost the page
        _log_swallowed("project theme", ex)
        return ""
    if entry is None:
        return ""

    def block(selector: str, colours: dict[str, str]) -> str:
        decls = "".join(f"{token}:{colours[role]};" for role, token in _THEME_TOKENS)
        return f"{selector}{{{decls}}}"

    return "\n" + block(":root", entry["light"]) + "\n" + block('[data-theme="dark"]', entry["dark"]) + "\n"


# `chart_house_build._open_pr_summary` already returns a `_GROUP_DOT` value
# (`"ok"|"warn"|"err"|"draft"`) — only its "draft" needs mapping, onto
# "muted": a glance tile has no health-neutral "draft" state of its own, and
# a draft carries no more urgency than "nothing open at all".
_PR_DOT_STATE = {"draft": "muted"}


def _pr_tile(repo_exists: bool, open_prs: list[dict], merged_prs: list[dict],
            activity_error: str | None, now: dt.datetime) -> dict:
    """The Pull requests tile, from the SAME `open_prs`/`merged_prs`
    `_fetch` already read for the Now and Shipped sections below it."""
    if activity_error is not None:
        return _unavailable_tile("Pull requests", "#now")
    if not repo_exists:
        return {"label": "Pull requests", "value": "no repo", "note": "nothing to read",
                "state": "muted", "href": "#now"}
    merged_7 = len(_recent_merged_prs(merged_prs, now))
    summary = chart_house_build._open_pr_summary(open_prs)
    if summary is None:
        note = f'no PRs open · {merged_7} merged in 7d'
        state = "muted"
    else:
        dot_class, label = summary
        note = f'{label} · {merged_7} merged in 7d'
        state = _PR_DOT_STATE.get(dot_class, dot_class)
    return {"label": "Pull requests", "value": f'{len(open_prs)} open', "note": note,
            "state": state, "href": "#now"}


def _course_section_note(glance: dict, error: bool) -> str:
    if error or glance["course"] is None:
        return ""
    note = f'{glance["passed"]} of {glance["total"]}'
    if glance["awaiting"]:
        note += f' · {glance["awaiting"]} awaits you'
    return note


def _changelog_section(repos: tuple[str, ...]) -> tuple[str, str]:
    """`(note, body)` for the open Changelog section — an `h2`/note pair in
    the same shape Now and Course use, rather than the closed `<details>`
    this used to render as: changelogs and release notes are key to
    understanding a project (the operator, 2026-11-16), so they open with
    the page instead of behind a second click. `note` is escaped by the
    caller (`_page`), matching every other section's own note, so it carries
    the literal "&middot;" separator the design system's other notes use
    rather than an HTML entity that would double-escape."""
    try:
        entries = _changelog_entries(repos)
    except Exception:
        return "", ds.error_state("Changelog unavailable — the Library could not be reached.")
    links = "".join(_changelog_link(r) for r in repos)
    if not entries:
        return "", ds.empty_state("No changelog entries for this project yet.") + links
    cards = [changelog_build._card(sig) for sig in entries]
    latest = merge_queue_build._short_date(entries[0].produced_at or entries[0].ingested_at)
    note = f'{len(entries)} entr{"y" if len(entries) == 1 else "ies"} · latest {latest}'
    body = f'<div class="chglog"><div class="feed">{_fold_rows(cards)}</div></div>{links}'
    return note, body


def _release_notes_section(repos: tuple[str, ...]) -> tuple[str, str]:
    """`(note, body)` for the open Release notes section, matching
    `_changelog_section`'s own shape."""
    try:
        entries = _release_note_entries(repos)
    except Exception:
        return "", ds.error_state("Release notes unavailable — the Library could not be reached.")
    products = _unit_products(repos)
    link = ""
    if products:
        href = escape(f"/products/release-notes?product={quote(products[0], safe='')}", quote=True)
        link = f'<p class="section-link"><a href="{href}">View all release notes &rarr;</a></p>'
    if not entries:
        return "", ds.empty_state("No release notes for this project yet.") + link
    cards = [release_notes_build._card(sig) for sig in entries]
    when = merge_queue_build._short_date(entries[0].produced_at or entries[0].ingested_at)
    note = f'{entries[0].stream or "release"} · {when}'
    body = f'<div class="rn"><div class="feed">{_fold_rows(cards)}</div></div>{link}'
    return note, body


# The producer whose `deploy_success` rows record what a Builder release
# contains (shipwright#321), rather than a build a deploy watcher saw serving.
# Its rows are labelled as a release so a page never reads a release's commit
# as the commit the component is running.
_RELEASE_RECORD_ACTOR = "shipwright-release-record"


def _deploy_fields(body: str | None) -> dict[str, str]:
    """The `key=value` fields of a deploy record's body. Every deploy_success
    producer writes `kind= product= component= commit= version= deployed_at=`
    (the App Kit's shape, issue_01M7ESRDJ0YQWCK66WQ7EEDTV7); a deploy_failure
    body is free text, sometimes with `app=` or `component=` fields."""
    return dict(tok.split("=", 1) for tok in (body or "").split() if "=" in tok)


def _parse_utc(value: str | None) -> dt.datetime | None:
    """An RFC 3339 UTC string to a naive-UTC datetime, the shape
    `SignalRecord.ingested_at` carries, or None when it does not parse."""
    if not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return parsed


def _deploy_rows(repos: tuple[str, ...]) -> list[dict]:
    """The newest successful deploy per (component, producer) among this
    unit's own repos, newest first, each with the newest later failure from
    the same producer (CQ·201).

    A record belongs to the unit when its `component` is one of `repos`. That
    match is used in place of the record's `product`, which is the Library's
    product slug and not always the unit slug: Deck's records say
    `product=deck` while its unit is `convivy-deck`, and its component,
    `convivy-deck`, is the repo. A failure belongs to a row when the same
    `actor` wrote it, its `product` is on the row's own component repo, its `app=` or
    `component=` field (when it has one) names the row's component, and it
    was ingested after the row's deploy."""
    successes = library_client.list_signals(kind=["deploy_success"])
    failures = library_client.list_signals(kind=["deploy_failure"])
    newest: dict[tuple[str, str], dict] = {}
    for sig in successes:
        fields = _deploy_fields(sig.body)
        component = fields.get("component")
        if component not in repos:
            continue
        deployed_at = _parse_utc(fields.get("deployed_at")) or sig.ingested_at
        key = (component, sig.actor or "")
        if key in newest and newest[key]["deployed_at"] >= deployed_at:
            continue
        newest[key] = {"component": component, "actor": sig.actor or "",
                       "commit": fields.get("commit", ""), "version": fields.get("version", "-"),
                       "deployed_at": deployed_at, "failure": None}
    for row in newest.values():
        for sig in failures:
            # Per component, never unit-wide: in a unit of several repos, a
            # free-text failure keyed to one repo's product must not show under
            # a sibling component's row (review round 1 on #459).
            if sig.actor != row["actor"] or not _product_on_page(row["component"], sig.product):
                continue
            fields = _deploy_fields(sig.body)
            named = fields.get("component") or fields.get("app")
            if named is not None and named != row["component"]:
                continue
            if sig.ingested_at <= row["deployed_at"]:
                continue
            if row["failure"] is None or sig.ingested_at > row["failure"].ingested_at:
                row["failure"] = sig
    return sorted(newest.values(), key=lambda r: r["deployed_at"], reverse=True)


def _deploy_row_html(row: dict) -> str:
    commit = row["commit"][:7] if row["commit"] else "no commit"
    if row["actor"] == _RELEASE_RECORD_ACTOR:
        what = f'in Builder release {row["version"]}'
    else:
        what = "deployed" + (f' as {row["version"]}' if row["version"] not in ("", "-") else "")
    failure = ""
    if row["failure"] is not None:
        failure = (f'<p class="proj-note deploy-failure">Newer deploy failure, '
                   f'{escape(orient_time.fmt(row["failure"].ingested_at, assume_utc=True))}: '
                   f'{escape(row["failure"].body or "no detail")}. This build is still the '
                   f'newest that succeeded.</p>')
    return (f'<div class="proj-row deploy-row">'
            f'<span class="deploy-component">{escape(row["component"])}</span> '
            f'<code title="{escape(row["commit"], quote=True)}">{escape(commit)}</code> '
            f'<span class="proj-row-meta">{escape(what)} &middot; '
            f'{escape(orient_time.fmt(row["deployed_at"], assume_utc=True))}</span>'
            f'</div>{failure}')


def _what_it_runs_section(repos: tuple[str, ...]) -> tuple[str, str]:
    """`(note, body)` for the What it runs section: each of the unit's
    deployed components with the build it serves and when, from the newest
    successful-deploy record per component and producer (CQ·201). A unit
    with no record reads "no deploy record yet", never "not deployed": the
    section reads the record store, and a unit can be deployed by a rail
    that writes no record (Selector on App Kit v0.3.4, Vivy on Render). A
    Library failure reads unavailable."""
    try:
        rows = _deploy_rows(repos)
    except Exception:
        return "", ds.error_state("What it runs unavailable — the Library could not be reached.")
    if not rows:
        return "no deploy record yet", ds.empty_state(
            "No deploy record yet: nothing has recorded a deploy of this project's "
            "repositories, so this page cannot say what it runs.")
    n = len({r["component"] for r in rows})
    note = f'{n} component{"s" if n != 1 else ""}'
    return note, f'<div class="proj-list">{_fold_rows([_deploy_row_html(r) for r in rows])}</div>'


# The knowledge-document kind a project's editable marketing copy is filed
# under (CQ·205): NYH Marketing's campaign email templates, which the operator
# edits in the Reference Room editor rather than in the sender's repository.
_MARKETING_KIND = "marketing"


def _marketing_docs(slug: str) -> list[library_client.ReferenceDocument]:
    """The project's current and draft `marketing` documents that `_AUDIENCE`
    may open, ordered by title. The project is resolved through the same alias
    `_bead_doc` uses, so a unit filed under another knowledge project reads
    that project's documents. Only `team`-audience documents are returned
    (`list_reference_documents`' own gate), because `/reference/doc/<id>`
    answers 404 for any other and a listed title would leak a document the
    reader cannot open. Raises on a Library failure."""
    project = chart_house_build._bead_project_aliases().get(slug, slug)
    docs = [d for d in library_client.list_reference_documents(audience=_AUDIENCE)
            if d.project == project and d.kind == _MARKETING_KIND
            and d.status in _BEAD_STATUSES]
    return sorted(docs, key=lambda d: (_natural_key(d.title or d.id), d.id))


def _natural_key(text: str) -> list:
    """`text` split into lowercase words and integers, so "about 6 months"
    sorts before "about 11 months" the way a reader expects."""
    return [(0, int(part), "") if part.isdigit() else (1, 0, part)
            for part in re.split(r"(\d+)", text.lower()) if part]


def _marketing_row_html(doc: library_client.ReferenceDocument) -> str:
    href = f"/reference/doc/{quote(doc.id, safe='/')}"
    draft = ' <span class="proj-row-meta">draft</span>' if doc.status == "draft" else ""
    return (f'<div class="proj-row"><a class="proj-row-title" href="{escape(href, quote=True)}">'
            f'{escape(doc.title or doc.id)}</a>{draft}</div>')


def _marketing_section(slug: str) -> tuple[str, str] | None:
    """`(note, body)` for the Marketing documents section, or None when the
    project has no `marketing` document, so the many projects with none carry
    no empty section. Each row links to the document's Reference Room page,
    where a reader holding `kb_write` edits it. A Library failure reads
    unavailable on every project page, since the page cannot tell whether
    this project has any."""
    try:
        docs = _marketing_docs(slug)
    except Exception as ex:  # noqa: BLE001 — one section's outage must not cost the page
        _log_swallowed("marketing documents", ex)
        return "", ds.error_state("Marketing documents unavailable — the Library could not be reached.")
    if not docs:
        return None
    note = f'{len(docs)} document{"s" if len(docs) != 1 else ""}'
    body = (f'<div class="proj-list">{"".join(_marketing_row_html(d) for d in docs)}</div>'
            '<p class="proj-note">Open a document to edit it in the Reference Room.</p>')
    return note, body


def _knowledge_fold(kb_history: list, kb_history_error: str | None) -> str:
    """The Knowledge changes section as a closed `<details>`, summary
    counting commits ("N commits &middot; latest <date>"). Stays folded
    (unlike Changelog/Release notes above) — its own rows fold again past
    `_SHOW_FIRST` once a reader opens it (`_fold_rows`)."""
    if kb_history_error is not None:
        return (f'<details class="proj-fold"><summary>Knowledge changes &middot; unavailable</summary>'
                f'{ds.error_state(kb_history_error)}</details>')
    groups = _group_by_commit(kb_history)
    if not groups:
        return (f'<details class="proj-fold"><summary>Knowledge changes &middot; none yet</summary>'
                f'{ds.empty_state("No knowledge history for this project.")}</details>')
    latest = _kb_short_date(groups[0][1][0].committed_at)
    n = len(groups)
    summary = f'{n} commit{"s" if n != 1 else ""} &middot; latest {escape(latest)}'
    body = '<div class="proj-list">' + _fold_rows([_kb_commit_block(c, rs) for c, rs in groups]) + '</div>'
    return f'<details class="proj-fold"><summary>Knowledge changes &middot; {summary}</summary>{body}</details>'


def _page(slug: str, unit: dict, data: dict, scope: frozenset[str], whole_fleet: bool) -> str:
    label = unit.get("display") or slug
    repos = data["repos"]
    repo_exists = data["repo_exists"]
    open_prs, merged_prs = data["open_prs"], data["merged_prs"]
    activity_error = data.get("activity_error")
    now = utcnow()

    # --- each source read ONCE, feeding both a glance tile and its section
    # below — so a count at a glance can never disagree with its own detail.
    try:
        course = _course_for(repos)
        course_error = False
    except Exception:
        course = None
        course_error = True
    course_glance = _course_glance(course, now)

    try:
        resolved_items = _recent_resolved_items(slug, now)
        resolved_error = False
    except Exception:
        resolved_items = []
        resolved_error = True

    try:
        spend = _spend(slug, now)
        spend_error = False
    except Exception:
        spend = None
        spend_error = True

    ci_by_repo, ci_error = None, False
    if repo_exists:
        try:
            ci_by_repo = _unit_ci(slug, now)
        except Exception:
            ci_error = True

    try:
        velocity_data = velocity_build.load()
        velocity_error = False
    except Exception:
        velocity_data = None
        velocity_error = True

    try:
        sessions_result = library_client.list_live_sessions()
        sessions_error = False
    except Exception:
        sessions_result = None
        sessions_error = True
    try:
        runs_result = library_client.list_live_runs()
        runs_error = False
    except Exception:
        runs_result = None
        runs_error = True
    now_glance = _now_glance(repos, None if sessions_error else sessions_result,
                             None if runs_error else runs_result)

    # --- the six glance tiles, each from the read above --------------------
    # A 200 carrying `available: False` (the run register did not answer)
    # is as unreadable as an exception, and `_now_section` below renders it
    # as unavailable; the tile must agree rather than read "quiet". A read
    # that did answer and shows the unit working still says so.
    if sessions_error or runs_error:
        now_error = "the Library could not be reached"
    elif ((sessions_result is not None and not sessions_result.available)
          or (runs_result is not None and not runs_result.available)):
        now_error = "the run register did not answer"
    else:
        now_error = None
    now_tile = _now_tile(now_glance, None if now_glance["working"] else now_error,
                         repo_exists, open_prs, activity_error)
    tiles = [
        _course_tile(course_glance, course_error),
        _pr_tile(repo_exists, open_prs, merged_prs, activity_error, now),
        _ci_tile(_ci_glance(repos, ci_by_repo), repo_exists, ci_error),
        now_tile,
        _spend_tile(spend, spend_error),
        _velocity_tile(_velocity_glance(velocity_data, label), velocity_error),
    ]
    glance_html = '<div class="glance-strip">' + "".join(
        ds.glance_tile(t["label"], t["value"], t["note"], t["state"], t["href"]) for t in tiles
    ) + '</div>'

    # --- masthead ------------------------------------------------------------
    about = _repo_links(repos) if repo_exists else f'<strong>{escape(label)}</strong>'
    if course_error:
        course_title_html = "Course unavailable"
    elif course is None:
        course_title_html = "no live Course"
    else:
        course_title_html = f'<a href="#course">{escape(course.title)}</a>'
    status_html = _status_sentence(course_glance, course_error)

    # --- sections below the fold --------------------------------------------
    now_section_html = _now_section(repos, whole_fleet, repo_exists, open_prs, activity_error,
                                    sessions_result, sessions_error, runs_result, runs_error)
    changelog_note, changelog_body = _changelog_section(repos)
    release_notes_note, release_notes_body = _release_notes_section(repos)
    runs_note, runs_body = _what_it_runs_section(repos)
    marketing = _marketing_section(slug)
    marketing_section_html = "" if marketing is None else (
        f'<section class="proj-section" id="marketing">\n'
        f'      <h2>Marketing documents <span class="note">{escape(marketing[0])}</span></h2>\n'
        f'      {marketing[1]}\n'
        f'    </section>')
    course_section_html = _course_section(course, course_error)
    epics_note, epics_body = _epics_section(repos, scope, now)
    shipped_note, shipped_body = _shipped_section(
        slug, repo_exists, merged_prs, activity_error, now, resolved_items, resolved_error)
    velocity_section_html = _velocity_section(velocity_data, velocity_error, label)
    spend_section_html = _spend_section(spend, spend_error, now)
    ci_section_html = (_ci_section(repos, ci_by_repo, ci_error, now) if repo_exists else
                       ds.empty_state("No GitHub repo declared for this project — "
                                      "nothing to read CI for."))

    body = f'''<div class="mq proj">
  <header class="mq-head proj-mast">
    <h1>{escape(label)}</h1>
    <p class="proj-mast-meta">{about} &middot; {_bead_block(data["bead"], data.get("bead_error"))}
      &middot; {course_title_html}</p>
    <p class="lede">{status_html}</p>
  </header>
  <div class="wrap">
    {glance_html}
    <section class="proj-section" id="now">
      <h2>Now <span class="note">{escape(now_tile["note"])}</span></h2>
      {now_section_html}
    </section>
    {marketing_section_html}
    <section class="proj-section" id="changelog">
      <h2>Changelog <span class="note">{escape(changelog_note)}</span></h2>
      {changelog_body}
    </section>
    <section class="proj-section" id="release-notes">
      <h2>Release notes <span class="note">{escape(release_notes_note)}</span></h2>
      {release_notes_body}
    </section>
    <section class="proj-section" id="what-it-runs">
      <h2>What it runs <span class="note">{escape(runs_note)}</span></h2>
      {runs_body}
    </section>
    <section class="proj-section" id="course">
      <h2>Course <span class="note">{escape(_course_section_note(course_glance, course_error))}</span></h2>
      {course_section_html}
    </section>
    <section class="proj-section" id="shipped">
      <h2>Shipped <span class="note">· last 7 days &middot; {escape(shipped_note)}</span></h2>
      {shipped_body}
    </section>
    <section class="proj-section" id="epics">
      <h2>Epics <span class="note">{escape(epics_note)}</span></h2>
      {epics_body}
    </section>
    <section class="proj-section">
      {_knowledge_fold(data["kb_history"], data.get("kb_history_error"))}
    </section>
    <section class="proj-section" id="velocity">
      <h2>Velocity</h2>
      {velocity_section_html}
    </section>
    <section class="proj-section" id="activity">
      <h2>Spend and CI</h2>
      <h3 class="epic-subhead" id="spend">Spend</h3>
      {spend_section_html}
      <h3 class="epic-subhead" id="ci">CI</h3>
      {ci_section_html}
    </section>
  </div>
  <div class="footnote">Open PRs and merged PRs read live from the Library's
    GitHub capture (cached {int(_CACHE_TTL)}s).</div>
</div>'''
    return ds.page_shell(title=label,
                         nav_html=ds.nav_component(f"/projects/{slug}", "full"),
                         whoami_placeholder=True,
                         body=body, extra_css=(merge_queue_build._CSS + changelog_build._CSS
                                                + release_notes_build._CSS
                                                + crews_build._CSS + _CSS + _theme_css(slug)))


def detail_html(slug: str, scope: frozenset[str], whole_fleet: bool) -> str | None:
    """One unit's own page, or `None` when `slug` names no unit, an
    ineligible one (archived, private, or outside "convivy"/"nyh"), or one
    outside the viewer's own scope — the 404 the caller (server.py's
    `/projects/<name>` route) must serve. This page's own check, not just
    `resolve_name`'s, because a unit slug can be guessed (it is a short,
    literal string) — the same defence the old repo-keyed page always ran
    for itself.

    Carries the fleet nav (`design_system.nav_component`), highlighting
    Projects. Every section below aggregates over `unit["repos"]`."""
    visible = _visible_units(scope, whole_fleet)
    unit = visible.get(slug)
    if unit is None:
        return None
    return _page(slug, unit, _fetch(slug), scope, whole_fleet)


# --- project index (/projects) ----------------------------------------------
#
# Each of the five reads below runs ONCE regardless of row count — the same
# "once per page" discipline the detail page's tiles follow. `_index_row`
# looks each unit up by its OWN slug and repos; it never iterates a read's
# own keys, because every one of these reads answers for every registry
# project, including ones outside this viewer's `_visible_units` — a
# contractor-tier leak (ARCH-228) is one `for slug in rollup` away.


def _index_state_chip(course: library_client.CourseRecord | None,
                      cost_row: dict | None, *, courses_unavailable: bool = False,
                      cost_unavailable: bool = False) -> tuple[str, str]:
    """`chart_house_build._state_chip`, reused verbatim, plus "no Course" —
    the one case that function has no input shape for, since the fleet-wide
    Chart House page it was built for only ever rows a product WITH a live
    Course.

    A failed read never reads as a state (reviewer, PR #452): a failed
    Courses read is "Course unavailable" rather than "no Course", and a
    failed cost read is "spend unavailable" in the one case spend decides,
    a Course with nothing charted, where `_state_chip` would otherwise call
    the project idle when it may be running uncharted."""
    if courses_unavailable:
        return "chip-err", "Course unavailable"
    if course is None:
        return "chip-muted", "no Course"
    steps = [chart_house_build._step_class(e) for e in course.entries]
    awaiting_signoff = sum(1 for e in course.entries if chart_house_build._awaits_signoff(e))
    proposed_unspecified = sum(1 for e in course.entries if chart_house_build._proposed_without_spec(e))
    chip = chart_house_build._state_chip(
        steps.count("d"), steps.count("a"), awaiting_signoff, proposed_unspecified, cost_row)
    if cost_unavailable and chip == ("chip-muted", "not yet specified"):
        return "chip-err", "spend unavailable"
    return chip


def _index_course_cell(course: library_client.CourseRecord | None, courses_unavailable: bool) -> str:
    if courses_unavailable:
        return '<span class="pir-muted">unavailable</span>'
    if course is None:
        return "no Course"
    passed, total, awaiting = _course_counts(course)
    # Every value here is an int — never a Library-sourced string — so
    # nothing needs escaping, the same rule `_status_sentence` documents.
    text = f'{passed} / {total}'
    if awaiting:
        text += f' &middot; {awaiting} awaits you'
    return text


def _index_pr_cell(repos: tuple[str, ...], open_prs_cache: list[dict] | None,
                   merge_counts: dict[str, int] | None) -> str:
    if open_prs_cache is None:
        open_html = '<span class="pir-muted">PR feed unavailable</span>'
    else:
        repo_set = set(repos)
        prs = [pr for pr in open_prs_cache if pr.get("repo") in repo_set]
        summary = chart_house_build._open_pr_summary(prs)
        if summary is None:
            open_html = '<span class="pir-muted">no PRs open</span>'
        else:
            dot_class, text = summary
            open_html = f'<span class="pir-dot {escape(dot_class, quote=True)}"></span>{escape(text)}'
    if merge_counts is None:
        merged_html = '<span class="pir-muted">merges unavailable</span>'
    else:
        merged = sum(merge_counts.get(r, 0) for r in repos)
        merged_html = f'{merged} merged, {chart_house_build.MERGE_WINDOW_DAYS}d'
    return f'{open_html} &middot; {merged_html}'


def _index_now_cell(repos: tuple[str, ...],
                    sessions_result: library_client.LiveSessionsResult | None) -> str:
    if sessions_result is None or not sessions_result.available:
        return "unavailable"
    by_repo = crews_build._sessions_by_repo(sessions_result.sessions)
    sessions = [s for r in repos for s in by_repo.get(r, [])]
    return "working" if any(crews_build._is_working(s) for s in sessions) else "quiet"


def _index_spend_cell(cost_rollup: dict | None, cost_row: dict | None) -> str:
    if cost_rollup is None:
        return "unavailable"
    if cost_row is None:
        # Every finished-run record names its project, so no row means no
        # finished run in the window (CQ·204), the same reading as Chart House.
        return "no runs"
    return f'${cost_row["cost_usd"]:,.2f}'


def _index_row(slug: str, unit: dict, courses: list | None, courses_unavailable: bool,
               open_prs_cache: list[dict] | None, merge_counts: dict[str, int] | None,
               sessions_result: library_client.LiveSessionsResult | None,
               cost_rollup: dict | None) -> tuple[str, str, str]:
    """`(chip_class, label, html)` for one VISIBLE unit, looked up by its own
    slug and repos against the five fleet-wide reads `live_html` made once —
    `chip_class`/`label` feed the caller's own sort, so a unit outside this
    viewer's scope is never consulted a second time to order the list."""
    repos = tuple(unit.get("repos") or ())
    label = unit.get("display") or slug
    course = (next((c for c in courses if _product_on_unit(repos, c.product)), None)
             if courses is not None else None)
    cost_row = chart_house_build._cost_for(slug, cost_rollup) if cost_rollup is not None else None
    # A black-box crew's runs are stripped from `cost_rollup` and summed into
    # the one group total on Chart House and /crews (CQ·213), so its own cell
    # says where they went rather than reading "no runs".
    black_box = unit.get("private") is True or unit.get("reporting") == "black-box"
    spend_cell = ("in the black-box total" if black_box and cost_rollup is not None
                  else _index_spend_cell(cost_rollup, cost_row))
    chip_class, chip_label = _index_state_chip(
        course, cost_row, courses_unavailable=courses_unavailable,
        cost_unavailable=cost_rollup is None)
    href = escape(f"/projects/{quote(slug, safe='')}", quote=True)
    html = (f'<a class="proj-index-row" href="{href}">'
            f'<span class="pir-name">{escape(label)}</span>'
            f'<span class="pir-course">{_index_course_cell(course, courses_unavailable)}</span>'
            f'<span class="pir-prs">{_index_pr_cell(repos, open_prs_cache, merge_counts)}</span>'
            f'<span class="pir-now">{escape(_index_now_cell(repos, sessions_result))}</span>'
            f'<span class="pir-spend">{escape(spend_cell)}</span>'
            f'<span class="chip {chip_class}">{escape(chip_label)}</span>'
            f'</a>')
    return chip_class, label, html


# warn, err, ok, muted, then name: the course chip's own priority, where a
# step awaiting sign-off outranks everything (`chart_house_build._state_chip`).
_INDEX_CHIP_ORDER = {"chip-warn": 0, "chip-err": 1, "chip-ok": 2, "chip-muted": 3}


def live_html(scope: frozenset[str], whole_fleet: bool) -> str:
    """The project index at `/projects` (CQ·160, CQ·197): every eligible unit
    the viewer can open (active, "convivy" or "nyh", not private — see
    `_eligible`), each linking to its own `/projects/<unit>` page, with its
    Course, pull requests, Now and 30-day spend at a glance and ordered by
    state (warn, err, ok, muted, then name). Applies the viewer's own scope
    the same way `detail_html` does — a unit outside
    the viewer's scope never appears on the list, and an empty scope makes
    none of the five fleet-wide reads below at all. Full-tier only, live per
    request like every other builder. CI stays off the index: Orient has no
    single read giving the latest test-result per product cheaply enough
    for a page every row of which would need it."""
    units = _visible_units(scope, whole_fleet)
    if units:
        try:
            courses = waypoints.fetch_courses()
            courses_unavailable = False
        except Exception:
            courses = None
            courses_unavailable = True
        open_prs_cache = merge_queue_build.cached_open_prs()
        try:
            merge_counts = chart_house_build._merge_counts_by_repo()
        except Exception:
            merge_counts = None
        try:
            sessions_result = library_client.list_live_sessions()
        except Exception:
            sessions_result = None
        try:
            # Every black-box crew's own run is stripped out before any row's
            # own spend cell looks itself up (CQ·213, the operator's
            # 2026-11-27 ruling) — this index lists several projects side by
            # side, the same shape Chart House and /crews apply the rule to.
            # No "Black-box crews" total is added here: that figure lives on
            # the two pages the ruling named, and adding a third copy of it
            # is not what was asked.
            cost_rollup = chart_house_build._without_black_box(chart_house_build._cost_rollup())
        except Exception:
            cost_rollup = None
        rows = [_index_row(slug, unit, courses, courses_unavailable, open_prs_cache,
                           merge_counts, sessions_result, cost_rollup)
                for slug, unit in units.items()]
        rows.sort(key=lambda r: (_INDEX_CHIP_ORDER.get(r[0], 4), r[1]))
        head = ('<div class="proj-index-head"><span>Name</span><span>Course</span>'
                '<span>Pull requests</span><span>Now</span><span>30-day spend</span><span></span></div>')
        body_list = f'<div class="proj-index-grid">{head}' + "".join(r[2] for r in rows) + '</div>'
    else:
        body_list = ds.empty_state("No projects in your scope.")
    body = f'''<div class="mq proj proj-index">
  <header class="mq-head">
    <div class="eyebrow-line"><span class="dot"></span>{escape(site_config.address_or_name())} / projects</div>
    <h1>Projects</h1>
    <p class="lede">Every project you can see, each opening its own
    page — pull requests, recent merges, bead and Course.</p>
  </header>
  <div class="wrap">
    {body_list}
  </div>
</div>'''
    return ds.page_shell(title="Projects",
                         nav_html=ds.nav_component("/projects", "full"),
                         body=body, extra_css=_CSS)


def build_static() -> None:
    """Seed the static fallback for `/projects` (CQ·160): rendered for an
    empty scope so it names no project, the same discipline
    `chart_house_build.build_static` and `issue_build.main` follow — a
    scoped viewer served this fallback during a Library stall must not see
    another project's name."""
    out = paths.STATE_ROOT / "site"
    out.mkdir(parents=True, exist_ok=True)
    fallback = live_html(frozenset(), False).replace(
        "No projects in your scope.",
        "Live view unavailable — reload in a moment.")
    (out / "projects.html").write_text(fallback, encoding="utf-8")
    print("Wrote site/projects.html (static fallback)")


_CSS = r"""
.proj .proj-section{margin:0 0 28px;}
.proj .proj-section h2{font-size:1.05rem;font-weight:640;margin:0 0 10px;letter-spacing:-.01em;}
.proj .proj-section h2 .note{font-weight:500;font-size:.8rem;color:var(--ink-3);opacity:.7;}
.proj .proj-list{display:flex;flex-direction:column;gap:7px;}
.proj .proj-row{display:flex;flex-wrap:wrap;align-items:baseline;gap:9px;background:var(--surface);
border:1px solid var(--line);border-radius:10px;padding:9px 13px;font-size:.86rem;}
.proj .proj-row-ref{font-family:var(--mono);font-size:.76rem;color:var(--brand-ink);flex:0 0 auto;}
.proj .proj-row-ref a{color:inherit;text-decoration:none;}
.proj .proj-row-ref a:hover{text-decoration:underline;}
.proj .proj-row-title{flex:1;min-width:200px;overflow-wrap:anywhere;}
.proj .proj-row-meta{font-family:var(--mono);font-size:.72rem;color:var(--ink-3);white-space:nowrap;}
.proj .proj-bead{display:inline-block;background:var(--surface);border:1px solid var(--line);
border-radius:10px;padding:9px 13px;font-size:.88rem;color:var(--brand-ink);text-decoration:none;}
.proj .proj-bead:hover{text-decoration:underline;}
.proj .proj-note{color:var(--ink-3);font-size:.86rem;}
.proj .kb-commit{flex-direction:column;align-items:stretch;gap:6px;}
.proj .kb-commit-head{display:flex;flex-wrap:wrap;align-items:baseline;gap:9px;}
.proj .kb-docs{display:flex;flex-direction:column;gap:3px;padding-left:15px;}
.proj .kb-doc{font-size:.82rem;color:var(--ink-2);overflow-wrap:anywhere;}
.proj .kb-doc a{color:var(--brand-ink);text-decoration:none;}
.proj .kb-doc a:hover{text-decoration:underline;}
.proj .kb-doc-status{font-family:var(--mono);font-size:.7rem;color:var(--ink-3);
text-transform:uppercase;margin-right:4px;}
.proj .proj-course{display:flex;flex-direction:column;gap:8px;}
.proj .course-track{display:flex;flex-wrap:wrap;gap:6px;}
.proj .course-step{font-family:var(--mono);font-size:.74rem;padding:6px 10px;border-radius:8px;
border:1px solid var(--line);background:var(--surface);color:var(--ink-2);
text-decoration:none;}
.proj .course-step:hover{border-color:var(--brand);color:var(--brand-ink);}
.proj .course-step.step-done{background:var(--ok-wash);color:var(--ok);border-color:transparent;}
.proj .course-step.step-approved{background:var(--brand-wash);color:var(--brand-ink);border-color:transparent;}
.proj .course-step.step-awaiting{background:var(--warn-wash);color:var(--warn);border-color:transparent;font-weight:600;}
.proj .course-step.step-proposed{background:var(--surface-2);color:var(--ink-2);border-color:transparent;}
.proj .course-step.step-unspecified{background:transparent;border:1.5px dashed var(--ink-3);color:var(--ink-3);}
.proj .course-link{margin:4px 0 0;font-size:.78rem;}
.proj .course-link a{color:var(--brand-ink);text-decoration:underline dotted;text-underline-offset:3px;}
.proj .section-link{margin:8px 0 0;font-size:.78rem;}
.proj .section-link a{color:var(--brand-ink);text-decoration:underline dotted;text-underline-offset:3px;}
.proj .epic-subhead{font-size:.82rem;font-weight:600;color:var(--ink-3);margin:14px 0 6px;}
.proj .epic-row{align-items:center;}
.proj .epic-title{flex:1;min-width:200px;font-size:.86rem;color:var(--brand-ink);
text-decoration:none;overflow-wrap:anywhere;}
.proj .epic-title:hover{text-decoration:underline;}
.proj .badge.maturity{font-family:var(--mono);font-size:.68rem;letter-spacing:.05em;
text-transform:uppercase;padding:3px 8px;border-radius:6px;font-weight:600;
background:var(--surface-2);color:var(--ink-3);border:1px solid var(--line);}
.proj .badge.maturity-approved{background:var(--ok-wash);color:var(--ok);border-color:transparent;}
.proj .badge.maturity-proposed{background:var(--brand-wash);color:var(--brand-ink);border-color:transparent;font-weight:600;}
.proj .badge.maturity-unset{background:var(--surface-2);color:var(--ink-3);border-color:transparent;}
.proj .epic-progress{font-family:var(--mono);font-size:.72rem;color:var(--ink-3);}

/* Masthead (the glance redesign folds the old Bead section and lede into
   this one block) and the fold-shaped sections below it. */
.proj .proj-mast-meta{color:var(--ink-2);font-size:.9rem;margin:0 0 6px;}
.proj .proj-mast-meta a{color:var(--brand-ink);}
.proj .proj-fold{margin:0 0 28px;}
.proj .proj-fold>summary{font-size:1.05rem;font-weight:640;letter-spacing:-.01em;
cursor:pointer;list-style:none;}
.proj .proj-fold>summary::-webkit-details-marker{display:none;}
.proj .proj-fold>summary::before{content:"\25b8";display:inline-block;margin-right:6px;
color:var(--ink-3);transition:transform .15s;}
.proj .proj-fold[open]>summary::before{transform:rotate(90deg);}
.proj .proj-fold>*:not(summary){margin-top:10px;}
@media (prefers-reduced-motion:reduce){.proj .proj-fold>summary::before{transition:none;}}

/* CI row glyph + the pass-rate contrast fix (finding 5: --ink-3 → --ink-2). */
.proj .ci-glyph{font-weight:700;margin-right:3px;}
.proj .ci-glyph.ci-pass{color:var(--ok);}
.proj .ci-glyph.ci-fail{color:var(--err);}
.proj .proj-ci-rate{color:var(--ink-2);}

/* Velocity's compact trend row (finding 6: one mono row, not four cards). */
.proj .vel-trend{display:flex;flex-wrap:wrap;gap:14px;font-family:var(--mono);font-size:.82rem;
margin:4px 0;}
.proj .vel-pair{display:flex;gap:5px;color:var(--ink-3);}
.proj .vel-pair .vel-score{font-weight:650;color:var(--ink);}

/* Project index: a grid row per unit (the slug column is gone). */
.proj .proj-index-grid{display:flex;flex-direction:column;gap:6px;}
.proj .proj-index-head,.proj .proj-index-row{display:grid;
grid-template-columns:1.3fr 1.1fr 1.6fr .7fr .9fr .8fr;gap:10px;align-items:center;}
.proj .proj-index-head{padding:0 13px;font-size:.72rem;font-weight:650;text-transform:uppercase;
letter-spacing:.04em;color:var(--ink-3);}
.proj .proj-index-row{background:var(--surface);border:1px solid var(--line);border-radius:10px;
padding:9px 13px;font-size:.86rem;color:inherit;text-decoration:none;overflow-x:auto;}
.proj .proj-index-row:hover{border-color:var(--brand);}
.proj .pir-name{font-weight:580;color:var(--brand-ink);}
.proj .pir-course,.proj .pir-prs,.proj .pir-now,.proj .pir-spend{font-size:.8rem;color:var(--ink-2);
white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
.proj .pir-muted{color:var(--ink-3);}
.proj .pir-dot{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:5px;}
.proj .pir-dot.ok{background:var(--ok);}
.proj .pir-dot.warn{background:var(--warn);}
.proj .pir-dot.err{background:var(--err);}
.proj .pir-dot.draft{background:var(--ink-3);}
.proj .chip{font-family:var(--mono);font-size:.72rem;font-weight:600;padding:4px 9px;
border-radius:7px;text-decoration:none;white-space:nowrap;}
.proj .chip-ok{background:var(--ok-wash);color:var(--ok);}
.proj .chip-warn{background:var(--warn-wash);color:var(--warn);}
.proj .chip-err{background:var(--err-wash);color:var(--err);}
.proj .chip-muted{background:var(--surface-2);color:var(--ink-3);}
@media (max-width:720px){
  .proj .proj-index-head{display:none;}
  .proj .proj-index-row{grid-template-columns:1fr;gap:3px;}
}
"""


if __name__ == "__main__":
    build_static()
