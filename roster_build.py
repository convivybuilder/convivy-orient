#!/usr/bin/env python3.11
"""/engineering/roster — live roster of agents available to each project.

Renders LIVE per request (ARCH-182 pattern): live_html() re-reads the agent
catalog and resolved activation profiles from the Library each time, so
adding a new agent or updating a profile appears on the next page load
without a rebuild.

**Every data source is the Library** (issue_01M6SFV8QTSXH4PCED1EKGSAFF, moving
this off the knowledge checkout and `~/Convivy` that `library_client`'s own
module docstring says this repo must not hold a path into):

1. **Reference documents of `kind: agent`**
   (`library_client.list_reference_documents_unfiltered`) — the agent
   catalog itself: `title`, `desc` (the Library's own `blurb`, a
   body-derived one-line extract — the same field `/memory` reads for the
   same reason) and `model`. An agent's slug is the last path segment of its
   own document id, never a knowledge-schema `audience` field. See
   `load_agents`. `GET /roster` is NOT this catalog: every one of its rows
   carries `source_doc: null`, and ten of its names are audience labels or
   agents with no reference document at all (confirmed live, 2026-11-06).
2. **Which project/variant activation profiles exist**
   (`library_client.list_profiles`, `GET /profiles`) — a (project, variant)
   pair, `project` a KB project name, which may or may not be a registered
   repo's own name. Replaces the registry-only `_registry_rows`, since
   `crew_registry.activation_lanes_for_repo` answers `[]` for several
   projects that do have profiles (selector, hollis, library,
   convivy-orient).
3. **A project's resolved activation profile**
   (`library_client.get_resolved_profile`, `GET /profiles/{project}/{variant}`)
   — which catalog agents are individuated into that project's lane,
   replacing the knowledge repo's own `profiles/<lane>.yaml` and this
   module's old `_parse_profile`.

**The Library serves no repository's `.claude/agents`.** A project's
repo-local crew — an agent that exists only in its own repo and in no
central catalog entry — no longer has a source this page can read, so the
"repo-crew" lane this page used to render is gone, and `load_repo_agents` is
deleted with it. See the PR body for which projects that affects.

Full-tier only (server.py gates /engineering/roster); a contractor gets 404.
"""
from __future__ import annotations

import json

import crew_registry
import design_system as ds
import library_client
from paths import STATE_ROOT

OUT = STATE_ROOT / "site"

def _row_label(repo: str, unit: dict) -> str:
    """A project row's display label: the unit's `repo_display` entry for
    this repo, then the unit's own `display` (CQ-171 ruling 2) when this repo
    is the unit's home, else a label from the repo's own name. A unit's other
    repos each get their own row, and `www` under Orient or `knowledge` under
    Library must not read as a second copy of their unit's row."""
    named = (unit.get("repo_display") or {}).get(repo)
    if isinstance(named, str) and named.strip():
        return named
    display = unit.get("display")
    if isinstance(display, str) and display.strip() and _is_home_repo(repo, unit):
        return display
    return repo.replace("-", " ").title()


def _is_home_repo(repo: str, unit: dict) -> bool:
    """Whether `repo` is the checkout the unit's `home_dir` names."""
    home = crew_registry.resolve_home_dir(unit.get("home_dir"))
    return home is not None and home.name == repo


def _row_repo_path(repo: str, unit: dict) -> str:
    """A project row's repo path: the unit's `home_dir` resolved against this
    install's root when that is this repo's checkout, else the checkout of
    that name beside it, since a launch command `cd`s here and `co` resolves
    its profile from the directory (live on 2026-11-06: `www`,
    `knowledge`, `convivy-services`, `constance-landing` and `vivy-landing`
    each sit beside their unit's home). The repo slug alone when the
    registry gives no placeable home."""
    home = crew_registry.resolve_home_dir(unit.get("home_dir"))
    if home is None:
        return repo
    return str(home if home.name == repo else home.parent / repo)


# Human-readable lane labels for profile variants.
LANE_LABEL = {
    "daytime":    "Daytime (interactive)",
    "commercial": "Commercial",
    "overnight":  "Overnight (autonomous)",
}

# Variant display order inside a project: daytime, then commercial, then
# every other variant alphabetically (issue_01M6SFV8QTSXH4PCED1EKGSAFF point
# 2) — this already covers a variant LANE_LABEL has no literal for, such as
# `ea-daytime`, which sorts among "every other variant" and falls back to
# its own name in LANE_LABEL.get below.
_VARIANT_RANK = {"daytime": 0, "commercial": 1}


def _variant_sort_key(variant: str) -> tuple[int, str]:
    return (_VARIANT_RANK.get(variant, 2), variant)


def _registry_project_index() -> tuple[dict[str, str], dict[str, str], dict[str, str], list[str]]:
    """Every KB project name a registry unit's repo resolves to, mapped back
    to that repo's own slug, label and path — the reverse of the mapping
    agent-platform's own `projects._explicit_project_by_name` computes from
    the registry (CQ·178, issue_01M67XWNTMQ3TK62ZK1581MXKN), read here
    instead of agent-platform's literal so the roster and agentctl resolve a
    workspace alike.

    A repo's KB project is its own unit's `kb_project` field when set (a
    unit's repo and its KB project name can differ, e.g. `convivy-deck`'s
    repo resolves to KB project `deck`), overridden per repo by that unit's
    `kb_project_by_repo` then `kb_scope_exceptions` (the same two fields and
    order `_explicit_project_by_name` reads), else the repo's own name.

    Order is the registry's own top-level unit order (CQ-171 slice 6), then
    that unit's own `repos` order; the first repo to resolve to a given KB
    project wins ties, so the page doesn't reorder between renders. `{}, {},
    {}, []` on an unreadable registry, which leaves the roster with no rows."""
    try:
        unit_map = crew_registry.units()
    except crew_registry.RegistryUnavailable:
        return {}, {}, {}, []
    repo_for_kb: dict[str, str] = {}
    label_for_kb: dict[str, str] = {}
    path_for_kb: dict[str, str] = {}
    order: list[str] = []
    for unit in unit_map.values():
        for repo, kb_project in _repo_kb_projects(unit).items():
            if kb_project in repo_for_kb:
                continue
            repo_for_kb[kb_project] = repo
            label_for_kb[kb_project] = _row_label(repo, unit)
            path_for_kb[kb_project] = _row_repo_path(repo, unit)
            order.append(kb_project)
    return repo_for_kb, label_for_kb, path_for_kb, order


def _repo_kb_projects(unit: dict) -> dict[str, str]:
    """{repo: KB project} for one unit's repos, in its `repos` order."""
    unit_kb_project = unit.get("kb_project")
    per_repo_kb: dict[str, str] = {}
    for name, entry in (unit.get("kb_project_by_repo") or {}).items():
        if isinstance(entry, dict) and isinstance(entry.get("kb_project"), str):
            per_repo_kb[name] = entry["kb_project"]
    for repo, exc in (unit.get("kb_scope_exceptions") or {}).items():
        if isinstance(exc, dict) and isinstance(exc.get("kb_project"), str):
            per_repo_kb[repo] = exc["kb_project"]
    out: dict[str, str] = {}
    for repo in unit.get("repos") or ():
        kb_project = per_repo_kb.get(repo)
        if kb_project is None and isinstance(unit_kb_project, str) and unit_kb_project.strip():
            kb_project = unit_kb_project
        out[repo] = kb_project if kb_project is not None else repo
    return out


def _other_crew_homes(repo_for_kb: dict[str, str]) -> dict[str, list[tuple[str, str, str]]]:
    """{KB project: [(repo, label, path), ...]} for each crew's home repo that
    shares a KB project with an earlier repo, so it gets a row of its own.
    Live on 2026-11-06, `substrate` (the Steward) shares `platform` with `EA`
    and `convivy-commercial` shares `company` with `convivy-product`; /crews
    builds its rows from this roster, so without this those crews vanish
    from it."""
    try:
        unit_map = crew_registry.units()
    except crew_registry.RegistryUnavailable:
        return {}
    out: dict[str, list[tuple[str, str, str]]] = {}
    for slug, unit in unit_map.items():
        home = crew_registry.home_repo(slug)
        kb_project = _repo_kb_projects(unit).get(home)
        if kb_project is not None and repo_for_kb.get(kb_project) != home:
            out.setdefault(kb_project, []).append(
                (home, _row_label(home, unit), _row_repo_path(home, unit)))
    return out


# A variant that belongs to one repo alone, and which that repo is confined to.
# knowledge-ctx's `_PROFILE_ALLOWLIST` restricts EA to `ea-daytime`, and the
# registry has no structured field for it, only prose on EA's `kb_project_by_repo`
# entry. Live on 2026-11-06, the other repo on `platform` is `substrate`, whose
# agents are exactly `platform/daytime`.
_REPO_ONLY_VARIANT = {"EA": "ea-daytime"}


def _variants_for_repo(repo: str, variants: list[str]) -> list[str]:
    only = _REPO_ONLY_VARIANT.get(repo)
    if only is not None:
        return [v for v in variants if v == only]
    return [v for v in variants if v not in _REPO_ONLY_VARIANT.values()]


# Shorthand aliases from the `co` script (lines 857-864 in agent-platform/bin/co).
# These match only in product repos (not the company-level commercial
# workspace below, which has its own alias set). Keys are agent slugs;
# values are the shortest alias.
_PRODUCT_CO_ALIASES: dict[str, str] = {
    "planning-orchestrator": "co",
    "planner":               "co p",
    "coder":                 "co c",
    "bug-investigator":      "co b",
    "bug-fixer":             "co f",
    "explainer":             "co e",
    "architect":             "co a",
    "reviewer":              "co rev",
}

# Aliases specific to the company-level commercial workspace (co script
# lines 711-714). Which repo that is comes from the registry's own
# `company_workspace` field (CQ-171 slice 6, replacing `_COMMERCIAL_SLUG`):
# the one unit so marked, as opposed to every per-product
# `<product>-commercial` workspace, which uses `_PRODUCT_CO_ALIASES` above
# instead. None marked, or more than one, fails closed — no alias applied —
# the same shape `crew_registry.company_workspace()` itself fails closed on.
_COMMERCIAL_CO_ALIASES: dict[str, str] = {
    "positioning-strategist": "co",
    "commercial-writer":      "co writer",
    "product-analyst":        "co pa",
}


# The project whose agents are generic roles rather than one product's crew.
_CENTRAL_AGENT_PROJECT = "agent-platform"


def load_agents() -> dict[str, dict]:
    """Return {slug: agent_record} for every `kind: agent` reference
    document the Library carries (`library_client.
    list_reference_documents_unfiltered`) — the agent catalog itself, not
    `GET /roster` (see the module docstring on why that route is the wrong
    one). A document's slug is the last path segment of its own `id` (e.g.
    `agent-platform/agents/architect` -> `architect`), never its `audience`.

    **A slug backed by more than one document keeps each document's text.**
    `svc-architect`, `svc-coder`, `svc-planner`, `svc-reviewer` and
    `svc-security-reviewer` each have a document under both `convivy-app-kit`
    and `convivy-services`. The lowest id supplies the record, so the result
    doesn't depend on Library order, and `documents` holds every document's
    own text for `load_roster` to resolve a lane entry by the id its profile
    names. `load_roster` removes `documents` and `project_specific` before
    anything reaches a page."""
    docs = sorted((d for d in library_client.list_reference_documents_unfiltered()
                  if d.kind == "agent"), key=lambda d: d.id)
    agents: dict[str, dict] = {}
    for doc in docs:
        slug = doc.id.rsplit("/", 1)[-1]
        text = {"title": doc.title, "desc": doc.blurb or "", "model": doc.model}
        record = agents.setdefault(slug, {
            "slug": slug, **text, "documents": {},
            "project_specific": doc.project != _CENTRAL_AGENT_PROJECT})
        record["documents"][doc.id] = text
    return agents


def discover_projects() -> list[tuple[str, str, str, str, list[str]]]:
    """One row per repo that a `GET /profiles` project is placed on, as
    (kb_project, label, repo_path, repo_slug, variants): `kb_project` is the
    name to call `GET /profiles/{project}/{variant}` with, and the other
    fields come from the registry unit `_registry_project_index` resolves it
    to. A profile project the registry places on no repo gets no row, because
    a row's slug is what the scope filter matches, and only the registry can
    say which repo a project's agents belong to. On 2026-11-06 every live
    profile project resolved to a repo.

    Project order is the registry's own unit order, so the page doesn't
    reorder between renders. Variant order inside a project is
    `_variant_sort_key` (daytime, commercial, then the rest alphabetically)."""
    profiles = library_client.list_profiles()
    by_project: dict[str, list[str]] = {}
    for row in profiles:
        by_project.setdefault(row.project, []).append(row.variant)

    repo_for_kb, label_for_kb, path_for_kb, registry_order = _registry_project_index()
    other_homes = _other_crew_homes(repo_for_kb)

    rows = []
    for kb_project in (p for p in registry_order if p in by_project):
        variants = sorted(by_project[kb_project], key=_variant_sort_key)
        placements = [(repo_for_kb[kb_project], label_for_kb[kb_project], path_for_kb[kb_project]),
                      *other_homes.get(kb_project, [])]
        for repo, repo_label, path in placements:
            rows.append((kb_project, repo_label, path, repo, _variants_for_repo(repo, variants)))
    return rows


def _lane_agent_ids(project: str, variant: str) -> list[str] | None:
    """The agent document ids the Library's resolved activation profile names
    for `project`/`variant` (`GET /profiles/{project}/{variant}`). `None` for a
    project/variant with no such profile. Only a `kind: agent` entry names an
    agent, and the last path segment of its id is its slug (confirmed live,
    2026-11-06: see `library_client.get_resolved_profile`'s docstring)."""
    entries = library_client.get_resolved_profile(project, variant)
    if entries is None:
        return None
    return [entry["id"] for entry in entries if entry.get("kind") == "agent"]


def _public_agent(record: dict) -> dict:
    """An agent record as a page may carry it, without the catalog's own fields."""
    return {k: v for k, v in record.items() if k not in ("documents", "project_specific")}


def _agentctl_launch(slug: str, product: str) -> str:
    """Return the programmatic agentctl launch command for a scheduled/autonomous agent."""
    return f'agentctl spawn {slug} --on {product} --task "<task>"'


def _launch_command(slug: str, repo_path: str, project_slug: str,
                    lane: str = "daytime") -> str:
    """Return the copy-pasteable launch command for an agent in a product repo.

    Overnight-lane agents run via agentctl, not an interactive co session.
    """
    if lane == "overnight":
        return _agentctl_launch(slug, project_slug)
    if project_slug == crew_registry.company_workspace():
        alias = _COMMERCIAL_CO_ALIASES.get(slug, f"co {slug}")
        return f"cd {repo_path} && {alias}"
    alias = _PRODUCT_CO_ALIASES.get(slug)
    if alias:
        return f"cd {repo_path} && {alias}"
    return f"cd {repo_path} && co {slug}"


def load_roster() -> dict:
    """Build the full roster payload.

    Returns a dict with:
      - projects: list of project records (slug, label, repo, lanes)
      - autonomous: list of agent records not in any interactive (non-overnight) profile
    """
    catalog = load_agents()

    # Collect all slugs that appear in at least one interactive (non-overnight) profile.
    # Any agent in a daytime or commercial lane is project-assigned, not autonomous.
    interactive_slugs: set[str] = set()

    projects_out = []
    for kb_project, label, repo_path, repo_slug, variants in discover_projects():
        lanes = []
        for variant in variants:
            doc_ids = _lane_agent_ids(kb_project, variant)
            if not doc_ids:
                continue
            slugs = [doc_id.rsplit("/", 1)[-1] for doc_id in doc_ids]
            if variant != "overnight":
                interactive_slugs.update(slugs)
            agents_in_lane = []
            for doc_id, slug in zip(doc_ids, slugs):
                # A profile may name an agent the catalog doesn't carry.
                # Rendering an explicit placeholder beats a silent `continue`,
                # which made a broken profile reference and a deliberately-
                # empty lane look identical on the page.
                if slug in catalog:
                    # The document this profile names, since two projects can
                    # each hold their own agent under one slug.
                    own_text = catalog[slug].get("documents", {}).get(doc_id, {})
                    agent = {**_public_agent(catalog[slug]), **own_text}
                else:
                    agent = {"slug": slug, "title": slug, "model": None,
                             "desc": "Named in this profile but the Library's "
                                     "agent catalog carries no such document — "
                                     "the reference is stale or the agent was removed.",
                             "unresolved": True}
                agent["launch"] = _launch_command(slug, repo_path, repo_slug, variant)
                agents_in_lane.append(agent)
            if agents_in_lane:
                lanes.append({
                    "name":    variant,
                    "label":   LANE_LABEL.get(variant, variant),
                    "agents":  agents_in_lane,
                })

        projects_out.append({
            "slug":  repo_slug,
            "label": label,
            "repo":  repo_path,
            "lanes": lanes,
        })

    # Autonomous / cross-cutting agents: central agents in no interactive
    # profile. `live_html` shows this list to every scoped viewer, so a
    # product's own agent stays off it even when no lane names that agent: its
    # title and description can name an unreleased product.
    autonomous = []
    for slug, agent in sorted(catalog.items()):
        if slug in interactive_slugs or agent.get("project_specific"):
            continue
        rec = _public_agent(agent)
        rec["launch"] = _agentctl_launch(slug, "<repo>")
        autonomous.append(rec)

    return {"projects": projects_out, "autonomous": autonomous}


# ---------------------------------------------------------------------------
# Page-local CSS: Roster (/engineering/roster)
# ---------------------------------------------------------------------------

_ROSTER_CSS = r"""
/* ---- Page layout (centered reading width, max 900px) ------------------- */
.roster-main {
  max-width: 900px;
  margin: 0 auto;
  padding: 32px 32px 120px;
}
.roster-area-title {
  font-size: 1.5em;
  font-weight: 700;
  letter-spacing: -.01em;
  margin: 0 0 6px;
  color: var(--ink);
}
.roster-intro { color: var(--ink-3); font-size: 13.5px; max-width: 640px; margin: 0 0 20px; }

/* [hidden] must win over the display rules below — the /signals lesson: an
   element with `display:flex` silently defeats the hidden attribute. */
[hidden] { display: none !important; }

/* Filter bar: sticky so the chips stay reachable while scrolling a long roster. */
.roster-filter { position: sticky; top: 0; z-index: 5; padding: 10px 0 12px;
  background: var(--bg); border-bottom: 1px solid var(--line); margin: 0 0 24px; }
.agent-search { width: 100%; max-width: 460px; font-family: var(--sans); font-size: 13.5px;
  color: var(--ink); background: var(--surface); border: 1px solid var(--line);
  border-radius: 8px; padding: 8px 11px; }
.agent-search:focus-visible { outline: 2px solid var(--brand-ink); outline-offset: 1px; }
.roster-filter .chips { display: flex; gap: 7px; flex-wrap: wrap; margin-top: 10px; }
.roster-filter .chip { font-family: var(--mono); font-size: 12px; padding: 5px 10px;
  border-radius: 999px; border: 1px solid var(--line); background: var(--surface);
  color: var(--ink-2); cursor: pointer; white-space: nowrap;
  transition: background .15s, color .15s, border-color .15s; }
.roster-filter .chip[aria-pressed="true"] { background: var(--ink); color: var(--bg);
  border-color: var(--ink); }
.roster-filter .chip .n { opacity: .6; margin-left: 4px; }
.project-count { font-family: var(--mono); font-size: 11.5px; color: var(--ink-3);
  font-weight: 400; margin-left: 6px; }
/* A profile naming an agent that exists nowhere — surfaced, not silently dropped. */
.agent-card.unresolved { border-style: dashed; opacity: .75; }

/* ---- Project sections -------------------------------------------------- */
.project { margin: 0 0 40px; }
.project-header { border-top: 2px solid var(--line); padding-top: 20px; margin-bottom: 18px; }
.project-name { font-size: 1.2em; font-weight: 700; margin: 0 0 4px; letter-spacing: -.01em; color: var(--ink); }
.project-repo { font-size: 12px; color: var(--ink-3); font-family: var(--mono); }

/* ---- Lane groups ------------------------------------------------------- */
.lane { margin: 0 0 20px; }
.lane-label {
  font-weight: 700;
  font-size: 11px;
  letter-spacing: .04em;
  text-transform: uppercase;
  color: var(--brand-ink);
  opacity: .8;
  margin: 0 0 8px;
}

/* ---- Agent cards ------------------------------------------------------- */
.agent-list { display: flex; flex-direction: column; gap: 8px; }
.agent-card {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  padding: 11px 14px;
  display: grid;
  grid-template-columns: 140px 1fr;
  gap: 8px 14px;
  box-shadow: var(--shadow);
}
.agent-name { font-weight: 700; font-size: 14px; color: var(--ink); }
.agent-model { font-size: 11px; color: var(--ink-2); font-family: var(--mono); }
.agent-desc { font-size: 13px; color: var(--ink-2); grid-column: 2; }
.agent-launch { grid-column: 1 / -1; }
/* Code token gap: ds has no dedicated code-block token; use --surface-2/--ink */
.agent-launch code {
  display: block;
  background: var(--surface-2);
  color: var(--ink);
  padding: 7px 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  font-size: 12px;
  font-family: var(--mono);
  overflow-x: auto;
  white-space: nowrap;
}

/* ---- Autonomous section ------------------------------------------------ */
.autonomous-section { margin-top: 40px; border-top: 2px solid var(--line); padding-top: 20px; }
.autonomous-note { font-size: 13px; color: var(--ink-3); margin: 0 0 16px; }
.empty { color: var(--ink-3); font-size: 14px; padding: 20px 4px; }

/* ---- Responsive -------------------------------------------------------- */
@media (max-width: 640px) {
  .roster-main { padding: 20px 16px 80px; }
  .agent-card { grid-template-columns: 1fr; }
  .agent-desc { grid-column: 1; }
  .agent-launch { grid-column: 1; }
}
"""

# The client-side Roster JS — kept verbatim from the original template.
_ROSTER_JS = r"""
const DATA = JSON.parse(document.getElementById('data').textContent);
function esc(s){ return (s==null?'':String(s)).replace(/[&<>"']/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }

function agentCard(a) {
  // data-search carries the haystack the text filter matches on, lowercased once
  // here rather than recomputed per keystroke.
  const hay = [a.slug, a.title, a.model, a.desc].filter(Boolean).join(' ').toLowerCase();
  const unresolved = a.unresolved ? ' unresolved' : '';
  return `<div class="agent-card${unresolved}" data-search="${esc(hay)}">
    <div>
      <div class="agent-name">${esc(a.title)}</div>
      <div class="agent-model">${esc(a.model)}</div>
    </div>
    <div class="agent-desc">${esc(a.desc)}</div>
    <div class="agent-launch"><code>${esc(a.launch)}</code></div>
  </div>`;
}

const projectsEl = document.getElementById('projects');
if (!DATA.projects.length) {
  projectsEl.innerHTML = '<div class="empty">No projects found.</div>';
} else {
  projectsEl.innerHTML = DATA.projects.map(p => {
    if (!p.lanes.length) return '';
    const lanesHtml = p.lanes.map(lane =>
      `<div class="lane">
         <div class="lane-label">${esc(lane.label)}</div>
         <div class="agent-list">${lane.agents.map(agentCard).join('')}</div>
       </div>`
    ).join('');
    const count = p.lanes.reduce((n, l) => n + l.agents.length, 0);
    return `<div class="project" data-slug="${esc(p.slug)}">
      <div class="project-header">
        <div class="project-name">${esc(p.label)} <span class="project-count">${count}</span></div>
        <div class="project-repo">${esc(p.repo)}</div>
      </div>
      ${lanesHtml}
    </div>`;
  }).join('');
}

// --- filter: project chips + text search -------------------------------------
// The page lists 13 projects and 130+ agents, which is unusable as one long
// scroll. Chips narrow to a project; the search box narrows to matching agents
// across whichever projects are visible. Both are pure show/hide over the
// already-rendered DOM — no re-render, so it stays instant.
(function () {
  const chipsEl = document.getElementById('projectChips');
  const searchEl = document.getElementById('agentSearch');
  const noMatchEl = document.getElementById('noMatch');
  if (!chipsEl || !searchEl) return;
  const withAgents = DATA.projects.filter(p => p.lanes.length);
  if (!withAgents.length) return;

  const total = withAgents.reduce(
    (n, p) => n + p.lanes.reduce((m, l) => m + l.agents.length, 0), 0);
  chipsEl.innerHTML =
    `<button class="chip" data-slug="all" aria-pressed="true">All <span class="n">${total}</span></button>` +
    withAgents.map(p => {
      const c = p.lanes.reduce((n, l) => n + l.agents.length, 0);
      return `<button class="chip" data-slug="${esc(p.slug)}" aria-pressed="false">` +
             `${esc(p.label)} <span class="n">${c}</span></button>`;
    }).join('');

  let activeSlug = 'all';

  function apply() {
    const q = searchEl.value.trim().toLowerCase();
    let visibleAgents = 0;
    document.querySelectorAll('.project').forEach(proj => {
      const inProject = activeSlug === 'all' || proj.dataset.slug === activeSlug;
      let shownHere = 0;
      proj.querySelectorAll('.agent-card').forEach(card => {
        const hit = inProject && (!q || card.dataset.search.includes(q));
        card.hidden = !hit;
        if (hit) shownHere++;
      });
      // A lane whose agents all filtered out shouldn't leave a stranded label.
      proj.querySelectorAll('.lane').forEach(lane => {
        lane.hidden = !lane.querySelector('.agent-card:not([hidden])');
      });
      proj.hidden = shownHere === 0;
      visibleAgents += shownHere;
    });
    noMatchEl.hidden = visibleAgents > 0;
  }

  chipsEl.addEventListener('click', e => {
    const chip = e.target.closest('.chip');
    if (!chip) return;
    chipsEl.querySelectorAll('.chip').forEach(c => c.setAttribute('aria-pressed', 'false'));
    chip.setAttribute('aria-pressed', 'true');
    activeSlug = chip.dataset.slug;
    apply();
  });
  searchEl.addEventListener('input', apply);
  apply();
})();

const autonomousEl = document.getElementById('autonomous');
if (DATA.autonomous.length) {
  const cards = DATA.autonomous.map(a => agentCard(a)).join('');
  autonomousEl.innerHTML = `<div class="autonomous-section">
    <h3 class="project-name">Autonomous / cross-cutting agents</h3>
    <p class="autonomous-note">These agents run on scheduled or independent triggers —
      they are not launched interactively via <code>co</code>. The command below is the
      programmatic form.</p>
    <div class="agent-list">${cards}</div>
  </div>`;
}
"""


def live_html(scope: frozenset[str], whole_fleet: bool) -> str:
    """`scope`/`whole_fleet` (E19·4, issue_01M35K5JQ7Z7MHYZGWRSB5F85M): a
    project whose repo the viewer's scope does not reach carries no card, no
    chip and no entry in the inline JSON — filtered before this page builds
    anything from it, the same filter `crews_build._visible_repos` applies
    to the identical roster/repo identity. `autonomous` is left unfiltered,
    because `load_roster` admits only central agents to it."""
    roster = load_roster()
    if not whole_fleet:
        visible = crew_registry.repos_in_scope(scope)
        roster = {"projects": [p for p in roster["projects"] if p["slug"] in visible],
                 "autonomous": roster["autonomous"]}
    payload = json.dumps(roster, ensure_ascii=False).replace("</", "<\\/")
    body = (
        f'<main class="roster-main" id="main">\n'
        f'  <h2 class="roster-area-title">Agent Roster</h2>\n'
        f'  <p class="roster-intro">Every project and the agents individuated for it, by lane.\n'
        f'    Each card shows the agent\'s role, model alias, and the exact launch command —\n'
        f'    interactive <code>co</code> for daytime and commercial lanes, programmatic\n'
        f'    <code>agentctl spawn</code> for overnight and autonomous agents. Data is read\n'
        f'    live from the Library on every page load.</p>\n'
        f'  <div class="roster-filter" id="rosterFilter">\n'
        f'    <input type="search" id="agentSearch" class="agent-search"\n'
        f'           placeholder="Filter agents by name, model, or description…"\n'
        f'           aria-label="Filter agents">\n'
        f'    <div class="chips" id="projectChips"></div>\n'
        f'  </div>\n'
        f'  <div id="projects"></div>\n'
        f'  <div id="noMatch" class="empty" hidden>No agent matches that filter.</div>\n'
        f'  <div id="autonomous"></div>\n'
        f'</main>\n'
        f'<script id="data" type="application/json">{payload}</script>\n'
        f'<script>\n{_ROSTER_JS}\n</script>'
    )
    return ds.page_shell(
        title="Agent Roster",
        nav_html=ds.nav_component("/engineering/roster", "full"),
        body=body,
        extra_css=_ROSTER_CSS,
    )


def build_static() -> None:
    """Write the static fallback file.

    **Deliberately empty, not `live_html()` of some scope** (E19·4,
    issue_01M35K5JQ7Z7MHYZGWRSB5F85M): this file is served to whichever
    viewer's live render failed, scoped or not, so a snapshot naming every
    project's roster would leak to a scoped viewer — the same reasoning
    `crews_build.build_static` already applies to its own fallback."""
    OUT.mkdir(parents=True, exist_ok=True)
    fallback = ds.page_shell(
        title="Agent Roster",
        nav_html=ds.nav_component("/engineering/roster", "full"),
        body=ds.empty_state("Live view unavailable — reload in a moment."),
        extra_css=_ROSTER_CSS)
    (OUT / "roster.html").write_text(fallback, encoding="utf-8")
    print("Wrote site/roster.html (empty static fallback)")


if __name__ == "__main__":
    build_static()
