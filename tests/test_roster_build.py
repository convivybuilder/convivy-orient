"""Agent roster page (roster_build.py).

Invariants:
- load_agents() reads the Library's reference documents of kind: agent
  directly (not GET /roster, whose rows carry no source_doc — confirmed
  live, 2026-11-06) and returns a dict keyed by slug with title, desc and
  model.
- discover_projects() reads GET /profiles for which (project, variant)
  activation profiles exist, and maps each project back to a registered
  repo (and that repo's label/path) through the registry; a project the
  registry maps to no repo gets no row.
- load_roster() groups agents by project and lane from the Library's
  resolved activation profiles (GET /profiles/{project}/{variant}), and
  separates autonomous / cross-cutting agents.
- live_html() embeds agent names, models and launch commands in the
  rendered HTML.
- The rendered HTML is safe against </script> injection in the payload.
- The __WHOAMI__ placeholder is present for server.py identity substitution.
- The Engineering sub-strip (nav) shows Roster on /engineering/roster.
- Scope is a security boundary: a project the registry maps to no repo has no
  row to ride along under another repo's slug, and the autonomous list, which
  every scoped viewer sees, holds central agents only.
- No render reads the operator's home directory — every source is the
  Library or the project registry.
"""
import json
from pathlib import Path

import pytest

import library_fake
import roster_build as R


@pytest.fixture(autouse=True)
def _library(monkeypatch):
    """Every data source `load_agents`/`load_roster`/`discover_projects`
    reads is now the Library or the project registry; `library_fake` stands
    in for the Library so a test is hermetic by default."""
    library_fake.patch(monkeypatch)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _seed_agent(*, slug: str, title: str = "", desc: str = "",
                project: str = "agent-platform", model: str | None = None) -> None:
    """Register one `kind: agent` reference document — `load_agents`'s only
    source now (not a roster row plus a document join: `GET /roster`'s rows
    carry no `source_doc`, confirmed live 2026-11-06)."""
    library_fake.seed_reference_doc(
        id=f"{project}/agents/{slug}", kind="agent", project=project,
        title=title or slug, blurb=desc or f"{slug} does the work.", model=model)


def _seed_profile(project: str, variant: str, slugs: list[str]) -> None:
    """Register the resolved document set `GET /profiles/{project}/{variant}`
    answers — each entry's `id` is what `_lane_agent_ids` returns, and its last path
    segment is the slug, not an `audience` field."""
    library_fake.seed_resolved_profile(
        project=project, variant=variant,
        entries=[{"kind": "agent", "id": f"agent-platform/agents/{s}"} for s in slugs])


def _lane_slugs() -> list[str]:
    return [doc_id.rsplit("/", 1)[-1] for doc_id in R._lane_agent_ids("alpha", "daytime")]


def _set_projects(monkeypatch, rows: list[tuple[str, str, str, str, list[str]]]) -> None:
    """Install `rows` (the (kb_project, label, repo_path, repo_slug, variants)
    shape `discover_projects()` returns) as its own return value directly —
    the seam `load_roster()` reads through `discover_projects()`."""
    monkeypatch.setattr(R, "discover_projects", lambda: list(rows))


def _write_registry(tmp_path: Path, monkeypatch, units: dict) -> None:
    path = tmp_path / "projects.json"
    path.write_text(json.dumps(units), encoding="utf-8")
    monkeypatch.setenv("PROJECTS_JSON", str(path))


# ---------------------------------------------------------------------------
# load_agents
# ---------------------------------------------------------------------------

def test_load_agents_reads_kind_agent_documents():
    _seed_agent(slug="coder", title="Coder", desc="You implement features per a spec.",
               model="opus")
    agents = R.load_agents()
    assert "coder" in agents
    a = agents["coder"]
    assert a["title"] == "Coder"
    assert a["desc"] == "You implement features per a spec."
    assert a["model"] == "opus"


def test_load_agents_empty_returns_empty():
    assert R.load_agents() == {}


def test_load_agents_ignores_non_agent_reference_documents():
    library_fake.seed_reference_doc(
        id="agent-platform/agents/not-an-agent", kind="runbook",
        project="agent-platform", title="Not an agent doc")
    assert R.load_agents() == {}


def test_load_agents_slug_is_the_ids_last_path_segment():
    library_fake.seed_reference_doc(
        id="agent-platform/agents/architect", kind="agent",
        project="agent-platform", title="Architect", audience=["architect"])
    agents = R.load_agents()
    assert "architect" in agents
    assert agents["architect"]["title"] == "Architect"


def test_load_agents_duplicate_slug_resolved_deterministically_by_id():
    """svc-architect has a document under both convivy-app-kit and
    convivy-services (the real duplicate, issue_01M6SFV8QTSXH4PCED1EKGSAFF
    point 2). Seeded out of alphabetical order, to prove the pick is by the
    documents' own `id`, not by seed/arrival order."""
    library_fake.seed_reference_doc(
        id="convivy-services/agents/svc-architect", kind="agent",
        project="convivy-services", title="Services Architect")
    library_fake.seed_reference_doc(
        id="convivy-app-kit/agents/svc-architect", kind="agent",
        project="convivy-app-kit", title="Kit Architect")
    agents = R.load_agents()
    assert agents["svc-architect"]["title"] == "Kit Architect"


def test_load_agents_record_carries_no_project_field():
    """The autonomous list and the catalog are rendered unfiltered by scope
    (`live_html`'s own docstring) — a `project` key here would let a scoped
    viewer read an unrelated project's name off an agent card."""
    _seed_agent(slug="coder", title="Coder", desc="d", project="agent-platform")
    agent = R.load_agents()["coder"]
    assert "project" not in agent


# ---------------------------------------------------------------------------
# _lane_agent_ids
# ---------------------------------------------------------------------------

def test_lane_agent_ids_resolves_from_the_profile():
    library_fake.seed_resolved_profile(
        project="alpha", variant="daytime",
        entries=[{"kind": "agent", "id": "agent-platform/agents/planner"},
                 {"kind": "agent", "id": "agent-platform/agents/coder"}])
    assert _lane_slugs() == ["planner", "coder"]


def test_lane_agent_ids_slug_is_the_ids_last_segment_not_audience():
    """An entry's `audience` must not be read for the slug — only its own
    `id`'s last path segment (confirmed live, 2026-11-06)."""
    library_fake.seed_resolved_profile(
        project="alpha", variant="daytime",
        entries=[{"kind": "agent", "id": "agent-platform/agents/coder",
                  "audience": ["some-other-name"]}])
    assert _lane_slugs() == ["coder"]


def test_lane_agent_ids_skips_non_agent_entries():
    library_fake.seed_resolved_profile(
        project="alpha", variant="daytime",
        entries=[
            {"kind": "agent", "id": "agent-platform/agents/coder"},
            {"kind": "skill", "id": "agent-platform/skills/coder"},
        ])
    assert _lane_slugs() == ["coder"]


def test_lane_agent_ids_missing_profile_returns_none():
    assert R._lane_agent_ids("alpha", "daytime") is None


# ---------------------------------------------------------------------------
# _registry_project_index (issue_01M6SFV8QTSXH4PCED1EKGSAFF point 3)
# ---------------------------------------------------------------------------

def test_registry_project_index_reads_the_units_own_kb_project_field(tmp_path, monkeypatch):
    """A unit's repo and its KB project name can differ — `convivy-deck`'s
    repo resolves to KB project `deck`, the real shape (tests/conftest.py's
    pinned registry mirror)."""
    _write_registry(tmp_path, monkeypatch, {
        "convivy-deck": {"display": "Deck", "home_dir": "/srv/convivy/convivy-deck",
                         "repos": ["convivy-deck"], "kb_project": "deck"},
    })
    repo_for_kb, label_for_kb, path_for_kb, order = R._registry_project_index()
    assert repo_for_kb == {"deck": "convivy-deck"}
    assert label_for_kb == {"deck": "Deck"}
    assert path_for_kb == {"deck": "/srv/convivy/convivy-deck"}
    assert order == ["deck"]


def test_registry_project_index_no_kb_project_field_defaults_to_the_repos_own_name(tmp_path, monkeypatch):
    _write_registry(tmp_path, monkeypatch, {
        "convivy-orient": {"display": "Orient", "home_dir": "/srv/convivy/convivy-orient",
                           "repos": ["convivy-orient", "www"]},
    })
    repo_for_kb, _, _, order = R._registry_project_index()
    assert repo_for_kb == {"convivy-orient": "convivy-orient", "www": "www"}
    assert order == ["convivy-orient", "www"]


def test_registry_project_index_kb_project_by_repo_overrides_the_unit_default(tmp_path, monkeypatch):
    _write_registry(tmp_path, monkeypatch, {
        "alpha": {"display": "Alpha", "home_dir": "/srv/convivy/alpha",
                  "repos": ["alpha", "alpha-tools"], "kb_project": "alpha",
                  "kb_project_by_repo": {"alpha-tools": {"kb_project": "platform"}}},
    })
    repo_for_kb, _, _, _ = R._registry_project_index()
    assert repo_for_kb["alpha"] == "alpha"
    assert repo_for_kb["platform"] == "alpha-tools"


def test_registry_project_index_kb_scope_exceptions_overrides_kb_project_by_repo(tmp_path, monkeypatch):
    _write_registry(tmp_path, monkeypatch, {
        "alpha": {"display": "Alpha", "home_dir": "/srv/convivy/alpha",
                  "repos": ["alpha-tools"],
                  "kb_project_by_repo": {"alpha-tools": {"kb_project": "alpha"}},
                  "kb_scope_exceptions": {"alpha-tools": {"kb_project": "platform",
                                                          "reason": "narrowed"}}},
    })
    repo_for_kb, _, _, _ = R._registry_project_index()
    assert repo_for_kb == {"platform": "alpha-tools"}


def test_registry_project_index_order_is_the_registrys_own_unit_order(tmp_path, monkeypatch):
    _write_registry(tmp_path, monkeypatch, {
        "gamma": {"display": "Gamma", "home_dir": "/srv/convivy/gamma", "repos": ["gamma"]},
        "alpha": {"display": "Alpha", "home_dir": "/srv/convivy/alpha", "repos": ["alpha"]},
        "beta": {"display": "Beta", "home_dir": "/srv/convivy/beta", "repos": ["beta"]},
    })
    _, _, _, order = R._registry_project_index()
    assert order == ["gamma", "alpha", "beta"]


def test_registry_project_index_first_registry_order_wins_a_kb_project_collision(tmp_path, monkeypatch):
    _write_registry(tmp_path, monkeypatch, {
        "first": {"display": "First", "home_dir": "/srv/convivy/first",
                  "repos": ["first"], "kb_project": "shared"},
        "second": {"display": "Second", "home_dir": "/srv/convivy/second",
                   "repos": ["second"], "kb_project": "shared"},
    })
    repo_for_kb, label_for_kb, _, order = R._registry_project_index()
    assert repo_for_kb["shared"] == "first"
    assert label_for_kb["shared"] == "First"
    assert order == ["shared"]


def test_registry_project_index_unit_with_no_repos_contributes_nothing(tmp_path, monkeypatch):
    _write_registry(tmp_path, monkeypatch, {
        "alpha": {"display": "Alpha"},
    })
    repo_for_kb, _, _, order = R._registry_project_index()
    assert repo_for_kb == {}
    assert order == []


def test_registry_project_index_unreadable_registry_returns_empty_maps(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECTS_JSON", str(tmp_path / "absent.json"))
    assert R._registry_project_index() == ({}, {}, {}, [])


def test_registry_project_index_no_placeable_home_falls_back_to_the_repo_slug(tmp_path, monkeypatch):
    _write_registry(tmp_path, monkeypatch, {
        "alpha": {"display": "Alpha", "repos": ["alpha"]},
    })
    _, _, path_for_kb, _ = R._registry_project_index()
    assert path_for_kb["alpha"] == "alpha"


# ---------------------------------------------------------------------------
# discover_projects (issue_01M6SFV8QTSXH4PCED1EKGSAFF points 2-3)
# ---------------------------------------------------------------------------

def test_discover_projects_empty_when_no_profiles():
    assert R.discover_projects() == []


def test_discover_projects_maps_a_profile_project_to_its_registered_repo(tmp_path, monkeypatch):
    _write_registry(tmp_path, monkeypatch, {
        "convivy-deck": {"display": "Deck", "home_dir": "/srv/convivy/convivy-deck",
                         "repos": ["convivy-deck"], "kb_project": "deck"},
    })
    library_fake.seed_profile(project="deck", variant="daytime")
    assert R.discover_projects() == [
        ("deck", "Deck", "/srv/convivy/convivy-deck", "convivy-deck", ["daytime"])]


def test_discover_projects_a_project_with_no_registered_repo_gets_no_row(tmp_path, monkeypatch):
    _write_registry(tmp_path, monkeypatch, {
        "alpha": {"display": "Alpha", "home_dir": "/srv/convivy/alpha", "repos": ["alpha"]},
    })
    library_fake.seed_profile(project="unplaced", variant="daytime")
    assert R.discover_projects() == []


def test_discover_projects_variant_order_is_daytime_then_commercial_then_alphabetical(tmp_path, monkeypatch):
    _write_registry(tmp_path, monkeypatch, {
        "alpha": {"display": "Alpha", "home_dir": "/srv/convivy/alpha", "repos": ["alpha"]},
    })
    library_fake.seed_profile(project="alpha", variant="zzz-extra")
    library_fake.seed_profile(project="alpha", variant="commercial")
    library_fake.seed_profile(project="alpha", variant="daytime")
    rows = R.discover_projects()
    assert rows[0][4] == ["daytime", "commercial", "zzz-extra"]


def test_discover_projects_project_order_is_the_registrys_unit_order(tmp_path, monkeypatch):
    _write_registry(tmp_path, monkeypatch, {
        "gamma": {"display": "Gamma", "home_dir": "/srv/convivy/gamma", "repos": ["gamma"]},
        "beta": {"display": "Beta", "home_dir": "/srv/convivy/beta", "repos": ["beta"]},
    })
    library_fake.seed_profile(project="beta", variant="daytime")
    library_fake.seed_profile(project="gamma", variant="daytime")
    assert [r[0] for r in R.discover_projects()] == ["gamma", "beta"]


def test_discover_projects_a_units_several_repos_can_each_resolve_their_own_row(tmp_path, monkeypatch):
    """A unit with more than one repo is no longer limited to a row for its
    FIRST repo only (the old `_registry_rows`' own limit) — every repo GET
    /profiles separately names gets its own row."""
    _write_registry(tmp_path, monkeypatch, {
        "lambda-kit": {"display": "Lambda Kit", "home_dir": "/srv/convivy/convivy-app-kit",
                       "repos": ["convivy-app-kit", "convivy-services"]},
    })
    library_fake.seed_profile(project="convivy-app-kit", variant="daytime")
    library_fake.seed_profile(project="convivy-services", variant="daytime")
    rows = {r[0]: r for r in R.discover_projects()}
    assert rows["convivy-app-kit"][3] == "convivy-app-kit"
    assert rows["convivy-services"][3] == "convivy-services"


def test_two_crews_on_one_profile_project_each_get_their_own_lanes(tmp_path, monkeypatch):
    """The live `platform` shape: EA is confined to `ea-daytime`, and the
    Steward's home takes `daytime`. Dropping the second row took the Steward
    off /crews."""
    _write_registry(tmp_path, monkeypatch, {
        "ea": {"display": "EA", "home_dir": "/srv/convivy/EA", "repos": ["EA"],
               "kb_project": "platform"},
        "steward": {"display": "Steward", "home_dir": "/srv/convivy/substrate",
                    "repos": ["substrate"], "kb_project": "platform"},
    })
    library_fake.seed_profile(project="platform", variant="daytime")
    library_fake.seed_profile(project="platform", variant="ea-daytime")
    assert R.discover_projects() == [
        ("platform", "EA", "/srv/convivy/EA", "EA", ["ea-daytime"]),
        ("platform", "Steward", "/srv/convivy/substrate", "substrate", ["daytime"])]


def test_a_non_home_repo_sharing_a_profile_project_gets_no_second_row(tmp_path, monkeypatch):
    """`selector-backend` shares `selector`, and its runs roll up to Selector's
    row on /crews, so a row of its own would only repeat Selector's lanes."""
    _write_registry(tmp_path, monkeypatch, {
        "selector": {"display": "Selector", "home_dir": "/srv/convivy/selector",
                     "repos": ["selector", "selector-backend"], "kb_project": "selector"},
    })
    library_fake.seed_profile(project="selector", variant="daytime")
    assert [r[3] for r in R.discover_projects()] == ["selector"]


def test_a_non_home_repo_has_its_own_label_and_checkout(tmp_path, monkeypatch):
    """Live on 2026-11-06, `www` read "Orient" and launched from Orient's
    checkout, and four other rows did the same under their units."""
    _write_registry(tmp_path, monkeypatch, {
        "convivy-orient": {
            "display": "Orient", "home_dir": "/srv/convivy/convivy-orient",
            "repos": ["convivy-orient", "www", "landing"],
            "repo_display": {"landing": "Orient Landing"},
        },
    })
    for project in ("convivy-orient", "www", "landing"):
        library_fake.seed_profile(project=project, variant="daytime")
    rows = {r[0]: r for r in R.discover_projects()}
    assert rows["convivy-orient"][1:3] == ("Orient", "/srv/convivy/convivy-orient")
    assert rows["www"][1:3] == ("Www", "/srv/convivy/www")
    assert rows["landing"][1:3] == ("Orient Landing", "/srv/convivy/landing")


# ---------------------------------------------------------------------------
# load_roster
# ---------------------------------------------------------------------------

def _mock_catalog():
    return {
        "coder":    {"slug": "coder",    "title": "Coder",    "desc": "Implements features.", "model": None},
        "reviewer": {"slug": "reviewer", "title": "Reviewer", "desc": "Reviews diffs.", "model": None},
        "curator":  {"slug": "curator",  "title": "Curator",  "desc": "Proposes improvements.", "model": None},
    }


def test_load_roster_groups_agents_by_project_and_lane(monkeypatch):
    monkeypatch.setattr(R, "load_agents", _mock_catalog)
    _seed_profile("alpha", "daytime", ["coder", "reviewer"])

    _set_projects(monkeypatch, [
        ("alpha", "Alpha", "/fake/alpha", "alpha", ["daytime"]),
    ])
    roster = R.load_roster()
    assert len(roster["projects"]) == 1
    proj = roster["projects"][0]
    assert proj["slug"] == "alpha"
    assert len(proj["lanes"]) == 1
    lane = proj["lanes"][0]
    assert lane["name"] == "daytime"
    slugs = [a["slug"] for a in lane["agents"]]
    assert "coder" in slugs and "reviewer" in slugs


def test_load_roster_autonomous_agents_not_in_daytime_profiles(monkeypatch):
    monkeypatch.setattr(R, "load_agents", _mock_catalog)
    _seed_profile("alpha", "daytime", ["coder"])

    _set_projects(monkeypatch, [
        ("alpha", "Alpha", "/fake/alpha", "alpha", ["daytime"]),
    ])
    roster = R.load_roster()
    auto_slugs = [a["slug"] for a in roster["autonomous"]]
    # curator is in the catalog but not in any daytime profile — it's autonomous.
    assert "curator" in auto_slugs
    # coder IS in a daytime profile — it must not appear as autonomous.
    assert "coder" not in auto_slugs


def test_load_roster_missing_profile_silently_skipped(monkeypatch):
    monkeypatch.setattr(R, "load_agents", _mock_catalog)

    _set_projects(monkeypatch, [
        ("alpha", "Alpha", "/fake/alpha", "alpha", ["daytime"]),  # no profile seeded
    ])
    roster = R.load_roster()
    assert roster["projects"][0]["lanes"] == []


def test_load_roster_launch_command_has_repo_path(monkeypatch):
    monkeypatch.setattr(R, "load_agents", _mock_catalog)
    _seed_profile("alpha", "daytime", ["coder"])

    _set_projects(monkeypatch, [
        ("alpha", "Alpha", "/srv/convivy/alpha", "alpha", ["daytime"]),
    ])
    roster = R.load_roster()
    lane = roster["projects"][0]["lanes"][0]
    coder = next(a for a in lane["agents"] if a["slug"] == "coder")
    assert "/srv/convivy/alpha" in coder["launch"]
    assert "co c" in coder["launch"]


def test_overnight_lane_uses_agentctl_spawn(monkeypatch):
    """Agents in the overnight lane get an agentctl spawn command, not a co command."""
    catalog = {
        "overnight-orchestrator": {
            "slug": "overnight-orchestrator",
            "title": "Overnight Orchestrator",
            "desc": "Runs the overnight wave.",
            "model": None,
        },
    }
    monkeypatch.setattr(R, "load_agents", lambda: catalog)
    _seed_profile("alpha", "overnight", ["overnight-orchestrator"])

    _set_projects(monkeypatch, [
        ("alpha", "Alpha", "/srv/convivy/alpha", "alpha", ["overnight"]),
    ])
    roster = R.load_roster()
    lane = roster["projects"][0]["lanes"][0]
    assert lane["name"] == "overnight"
    agent = next(a for a in lane["agents"] if a["slug"] == "overnight-orchestrator")
    assert "agentctl spawn" in agent["launch"]
    assert "co overnight-orchestrator" not in agent["launch"]
    assert "co " not in agent["launch"]


def test_daytime_lane_uses_co_command(monkeypatch):
    """Agents in the daytime lane still get the interactive co command."""
    catalog = {
        "coder": {"slug": "coder", "title": "Coder", "desc": "Implements features.", "model": None},
    }
    monkeypatch.setattr(R, "load_agents", lambda: catalog)
    _seed_profile("alpha", "daytime", ["coder"])

    _set_projects(monkeypatch, [
        ("alpha", "Alpha", "/srv/convivy/alpha", "alpha", ["daytime"]),
    ])
    roster = R.load_roster()
    lane = roster["projects"][0]["lanes"][0]
    assert lane["name"] == "daytime"
    agent = next(a for a in lane["agents"] if a["slug"] == "coder")
    # coder has the alias "co c" — any co-form counts.
    assert "co" in agent["launch"]
    assert "agentctl" not in agent["launch"]
    assert "/srv/convivy/alpha" in agent["launch"]


def test_commercial_lane_uses_co_command(monkeypatch):
    """Agents in the commercial lane still get the interactive co command."""
    catalog = {
        "product-manager": {"slug": "product-manager", "title": "Product Manager",
                            "desc": "Manages the product roadmap.", "model": None},
    }
    monkeypatch.setattr(R, "load_agents", lambda: catalog)
    _seed_profile("alpha", "commercial", ["product-manager"])

    _set_projects(monkeypatch, [
        ("alpha", "Alpha", "/srv/convivy/alpha", "alpha", ["commercial"]),
    ])
    roster = R.load_roster()
    lane = roster["projects"][0]["lanes"][0]
    assert lane["name"] == "commercial"
    agent = next(a for a in lane["agents"] if a["slug"] == "product-manager")
    assert "co" in agent["launch"]
    assert "agentctl" not in agent["launch"]
    assert "/srv/convivy/alpha" in agent["launch"]


def test_overnight_agentctl_command_uses_project_slug(monkeypatch):
    """The agentctl spawn command in the overnight lane uses the product slug, not the repo path."""
    catalog = {
        "refactorer": {"slug": "refactorer", "title": "Refactorer",
                       "desc": "Refactors code for clarity.", "model": None},
    }
    monkeypatch.setattr(R, "load_agents", lambda: catalog)
    _seed_profile("beta", "overnight", ["refactorer"])

    _set_projects(monkeypatch, [
        ("beta", "Beta", "/srv/convivy/beta", "beta", ["overnight"]),
    ])
    roster = R.load_roster()
    lane = roster["projects"][0]["lanes"][0]
    agent = next(a for a in lane["agents"] if a["slug"] == "refactorer")
    assert "agentctl spawn refactorer --on beta" in agent["launch"]


def test_load_roster_autonomous_launch_uses_agentctl(monkeypatch):
    monkeypatch.setattr(R, "load_agents", _mock_catalog)
    # No daytime profile — curator stays autonomous.
    _set_projects(monkeypatch, [])
    roster = R.load_roster()
    auto = {a["slug"]: a for a in roster["autonomous"]}
    assert "agentctl spawn" in auto["curator"]["launch"]


def test_load_roster_commercial_profile_aliases(monkeypatch):
    """example-commercial uses the positioning-strategist default alias.

    The profile is resolved under the project name `discover_projects`
    supplies ('company', the KB project `example-commercial`'s repo maps
    to through the registry), not under 'example-commercial' itself, which
    doesn't exist in the Library, and not under the retired 'convivy' scope
    (issue_01M0VMAZZMN4VCGJF197GASR6Y).
    """
    catalog = {
        "positioning-strategist": {"slug": "positioning-strategist",
                                   "title": "Positioning Strategist",
                                   "desc": "Owns company-level positioning.",
                                   "model": None},
    }
    monkeypatch.setattr(R, "load_agents", lambda: catalog)
    # Profile must resolve under the mapped KB project ("company"), not "example-commercial".
    _seed_profile("company", "commercial", ["positioning-strategist"])

    _set_projects(monkeypatch, [
        ("company", "Example General", "/srv/convivy/example-commercial",
         "example-commercial", ["commercial"]),
    ])
    roster = R.load_roster()
    lane = roster["projects"][0]["lanes"][0]
    agent = lane["agents"][0]
    assert "co" in agent["launch"]
    assert "/srv/convivy/example-commercial" in agent["launch"]


def test_load_roster_example_commercial_resolves_via_the_mapped_kb_project(monkeypatch):
    """example-commercial resolves to the 'company' KB project
    (the registry's `kb_project`/`kb_project_by_repo` mapping,
    `_registry_project_index`), not the retired 'convivy' scope Orient's
    old hand-copy stuck on (issue_01M0VMAZZMN4VCGJF197GASR6Y).

    A resolved profile for "example-commercial"/"commercial" must NOT be
    read (that project doesn't exist in production). The one for
    "company"/"commercial" MUST be.
    """
    catalog = {
        "positioning-strategist": {"slug": "positioning-strategist",
                                   "title": "Positioning Strategist", "desc": "d", "model": None},
        "commercial-writer": {"slug": "commercial-writer",
                              "title": "Commercial Writer", "desc": "d", "model": None},
        "product-analyst": {"slug": "product-analyst",
                            "title": "Product Analyst", "desc": "d", "model": None},
    }
    monkeypatch.setattr(R, "load_agents", lambda: catalog)
    # Seed only under "company" — no "example-commercial" profile in the Library.
    _seed_profile("company", "commercial",
                  ["positioning-strategist", "commercial-writer", "product-analyst"])

    _set_projects(monkeypatch, [
        ("company", "Example General", "/srv/convivy/example-commercial",
         "example-commercial", ["commercial"]),
    ])
    roster = R.load_roster()
    assert len(roster["projects"]) == 1
    proj = roster["projects"][0]
    assert len(proj["lanes"]) == 1
    lane = proj["lanes"][0]
    assert lane["name"] == "commercial"
    slugs = {a["slug"] for a in lane["agents"]}
    assert "positioning-strategist" in slugs
    assert "commercial-writer" in slugs
    assert "product-analyst" in slugs


def test_load_roster_commercial_lane_renders_for_alpha(monkeypatch):
    """The commercial lane renders for a standard product (alpha/commercial)."""
    catalog = {
        "product-manager": {"slug": "product-manager", "title": "Product Manager", "desc": "d", "model": None},
        "product-analyst": {"slug": "product-analyst", "title": "Product Analyst", "desc": "d", "model": None},
    }
    monkeypatch.setattr(R, "load_agents", lambda: catalog)
    _seed_profile("alpha", "commercial", ["product-manager", "product-analyst"])

    _set_projects(monkeypatch, [
        ("alpha", "Alpha", "/srv/convivy/alpha", "alpha", ["commercial"]),
    ])
    roster = R.load_roster()
    proj = roster["projects"][0]
    assert len(proj["lanes"]) == 1
    lane = proj["lanes"][0]
    assert lane["name"] == "commercial"
    slugs = {a["slug"] for a in lane["agents"]}
    assert "product-manager" in slugs
    assert "product-analyst" in slugs


def test_load_roster_commercial_only_agent_not_autonomous(monkeypatch):
    """An agent appearing only in a commercial profile is NOT classified as autonomous.

    This locks the fix for the bug where agents in non-daytime interactive profiles
    (e.g. example-commercial's commercial lane) fell through into the autonomous
    bucket, producing a contradiction: the page showed them with a `co` launch
    command in the commercial lane AND in the autonomous "not launched via co" section.
    """
    catalog = {
        "positioning-strategist": {"slug": "positioning-strategist",
                                   "title": "Positioning Strategist", "desc": "d", "model": None},
        "commercial-writer": {"slug": "commercial-writer",
                              "title": "Commercial Writer", "desc": "d", "model": None},
        "curator": {"slug": "curator", "title": "Curator", "desc": "d", "model": None},
    }
    monkeypatch.setattr(R, "load_agents", lambda: catalog)
    # positioning-strategist and commercial-writer appear only in a commercial profile.
    # curator appears in no profile at all.
    _seed_profile("company", "commercial",
                  ["positioning-strategist", "commercial-writer"])

    _set_projects(monkeypatch, [
        ("company", "Example General", "/srv/convivy/example-commercial",
         "example-commercial", ["commercial"]),
    ])
    roster = R.load_roster()

    auto_slugs = {a["slug"] for a in roster["autonomous"]}
    # Commercial-lane agents must NOT appear in the autonomous section.
    assert "positioning-strategist" not in auto_slugs
    assert "commercial-writer" not in auto_slugs
    # curator is in no profile — it IS autonomous.
    assert "curator" in auto_slugs

    # Confirm they appear in the commercial lane of the project.
    proj = roster["projects"][0]
    assert len(proj["lanes"]) == 1
    lane = proj["lanes"][0]
    assert lane["name"] == "commercial"
    lane_slugs = {a["slug"] for a in lane["agents"]}
    assert "positioning-strategist" in lane_slugs
    assert "commercial-writer" in lane_slugs


def test_profile_slug_missing_everywhere_renders_unresolved_not_dropped(monkeypatch):
    """A profile naming an agent the catalog carries nowhere must render it
    as an explicit placeholder — a stale reference and a deliberately-empty
    lane must not look identical on the page."""
    monkeypatch.setattr(R, "load_agents", lambda: {})
    _seed_profile("alpha", "daytime", ["ghost-agent"])
    _set_projects(monkeypatch, [("alpha", "Alpha", "/fake/alpha", "alpha", ["daytime"])])

    roster = R.load_roster()
    agents = roster["projects"][0]["lanes"][0]["agents"]
    assert [a["slug"] for a in agents] == ["ghost-agent"]
    assert agents[0]["unresolved"] is True
    assert agents[0]["model"] is None


def test_lane_label_falls_back_to_the_variants_own_name(monkeypatch):
    """`ea-daytime` carries no LANE_LABEL literal (the real
    `platform`/`ea-daytime` shape, live facts 2026-11-06) — the lane's
    label is just the variant's own name."""
    monkeypatch.setattr(R, "load_agents", lambda: {
        "coder": {"slug": "coder", "title": "Coder", "desc": "d", "model": None}})
    _seed_profile("platform", "ea-daytime", ["coder"])
    _set_projects(monkeypatch, [("platform", "Platform", "platform", "platform", ["ea-daytime"])])
    roster = R.load_roster()
    lane = roster["projects"][0]["lanes"][0]
    assert lane["name"] == "ea-daytime"
    assert lane["label"] == "ea-daytime"


def test_the_page_renders_lanes_and_agents_from_a_library_stub(tmp_path, monkeypatch):
    """End-to-end: no mocking of `load_agents`, `discover_projects` or
    `_lane_agent_ids` — all three read through to `library_fake`'s
    stand-in for the Library and the real registry, exactly as `live_html`
    would in production."""
    _write_registry(tmp_path, monkeypatch, {
        "alpha": {"display": "Alpha", "home_dir": "/srv/convivy/alpha", "repos": ["alpha"]},
    })
    _seed_agent(slug="coder", title="Coder", desc="Implements features per a spec.")
    library_fake.seed_profile(project="alpha", variant="daytime")
    _seed_profile("alpha", "daytime", ["coder"])

    html = R.live_html(frozenset(), True)
    assert "Coder" in html
    assert "Implements features per a spec." in html
    assert "/srv/convivy/alpha" in html


# ---------------------------------------------------------------------------
# live_html
# ---------------------------------------------------------------------------

def _mock_roster():
    return {
        "projects": [
            {
                "slug": "alpha",
                "label": "Alpha",
                "repo": "/srv/convivy/alpha",
                "lanes": [
                    {
                        "name": "daytime",
                        "label": "Daytime (interactive)",
                        "agents": [
                            {
                                "slug": "coder",
                                "title": "Coder",
                                "desc": "You implement features per a spec.",
                                "model": "opus",
                                "launch": "cd /srv/convivy/alpha && co c",
                            },
                        ],
                    }
                ],
            }
        ],
        "autonomous": [
            {
                "slug": "curator",
                "title": "Curator",
                "desc": "You propose improvements to the agent platform.",
                "model": None,
                "launch": 'agentctl spawn curator --on <repo> --task "<task>"',
            }
        ],
    }


def test_live_html_embeds_agent_names(monkeypatch):
    monkeypatch.setattr(R, "load_roster", _mock_roster)
    html = R.live_html(frozenset(), True)
    assert "Coder" in html
    assert "Curator" in html
    assert "Alpha" in html


def test_live_html_embeds_agent_model(monkeypatch):
    monkeypatch.setattr(R, "load_roster", _mock_roster)
    html = R.live_html(frozenset(), True)
    assert "opus" in html


def test_live_html_embeds_launch_commands(monkeypatch):
    monkeypatch.setattr(R, "load_roster", _mock_roster)
    html = R.live_html(frozenset(), True)
    assert "/srv/convivy/alpha" in html
    assert "agentctl spawn curator" in html


def test_live_html_whoami_placeholder_present(monkeypatch):
    monkeypatch.setattr(R, "load_roster", _mock_roster)
    html = R.live_html(frozenset(), True)
    assert "__WHOAMI__" in html


def test_live_html_escapes_script_injection(monkeypatch):
    """A launch command containing </script> must not break out of the JSON payload."""
    roster = _mock_roster()
    roster["projects"][0]["lanes"][0]["agents"][0]["launch"] = (
        "cd /tmp && echo </script><script>alert(1)</script>")
    monkeypatch.setattr(R, "load_roster", lambda: roster)
    html = R.live_html(frozenset(), True)
    assert "</script><script>alert(1)" not in html
    assert "<\\/script>" in html


def test_live_html_carries_nav_with_engineering_area(monkeypatch):
    monkeypatch.setattr(R, "load_roster", _mock_roster)
    html = R.live_html(frozenset(), True)
    # Engineering (= the roster) is its own single-page area (ARCH-355)
    assert 'href="/engineering/roster" aria-current="page"' in html
    # the KB/briefs live under Documents now, not on this page's sub-strip
    assert 'href="/reference"' in html


def test_live_html_empty_projects_shows_empty_state(monkeypatch):
    monkeypatch.setattr(R, "load_roster", lambda: {"projects": [], "autonomous": []})
    html = R.live_html(frozenset(), True)
    assert "No projects found" in html


# --- scope (E19·4, issue_01M35K5JQ7Z7MHYZGWRSB5F85M) -------------------------


def test_live_html_drops_a_project_whose_repo_is_out_of_scope(tmp_path, monkeypatch):
    """A viewer scoped to one project sees no other project's card, chip or
    inline JSON entry."""
    roster = _mock_roster()
    roster["projects"].append({
        "slug": "delta", "label": "Delta", "repo": "/x",
        "lanes": [{"name": "daytime", "label": "Daytime (interactive)", "agents": [
            {"slug": "del-coder", "title": "Del Coder",
             "desc": "d", "model": None, "launch": "co del-coder"}]}],
    })
    monkeypatch.setattr(R, "load_roster", lambda: roster)
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({
        "alpha": {"crew": "alpha", "lifecycle": "active", "repos": ["alpha"]},
        "delta": {"crew": "delta", "lifecycle": "active", "repos": ["delta"]},
    }))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    html = R.live_html(frozenset({"alpha"}), False)
    assert '"label": "Alpha"' in html
    assert '"label": "Delta"' not in html
    assert "del-coder" not in html


def test_a_profile_named_like_a_repo_cannot_ride_along_under_that_repos_scope(tmp_path, monkeypatch):
    """SCOPE IS A SECURITY BOUNDARY: `convivy-deck`'s repo resolves to KB project
    `deck`, so a profile project named `convivy-deck` is not Deck's. Its agents
    must not reach a viewer scoped to Deck."""
    _write_registry(tmp_path, monkeypatch, {
        "convivy-deck": {"display": "Deck", "home_dir": "/srv/convivy/convivy-deck",
                         "repos": ["convivy-deck"], "kb_project": "deck"},
    })
    _seed_agent(slug="deck-coder", title="Deck Coder")
    _seed_agent(slug="stray-coder", title="Stray Coder")
    _seed_profile("deck", "daytime", ["deck-coder"])
    _seed_profile("convivy-deck", "daytime", ["stray-coder"])
    library_fake.seed_profile(project="deck", variant="daytime")
    library_fake.seed_profile(project="convivy-deck", variant="daytime")
    roster_rows = R.discover_projects()
    assert [r[0] for r in roster_rows] == ["deck"]
    assert "stray-coder" not in R.live_html(frozenset({"convivy-deck"}), False).split(
        'id="data"')[1].split('"autonomous"')[0]


def test_a_lane_shows_the_document_its_profile_names(tmp_path, monkeypatch):
    """Live on 2026-11-06, the `convivy-services` lane showed "App Kit Architect"
    for `svc-architect`, because the lane looked its agent up by bare slug."""
    _write_registry(tmp_path, monkeypatch, {
        "svc": {"display": "App Kit", "home_dir": "/srv/convivy/convivy-app-kit",
                "repos": ["convivy-app-kit", "convivy-services"]},
    })
    for project, title in (("convivy-app-kit", "App Kit Architect"),
                           ("convivy-services", "Services Architect")):
        _seed_agent(slug="svc-architect", title=title, desc=f"{title} text.",
                    project=project, model="opus")
        library_fake.seed_profile(project=project, variant="daytime")
        library_fake.seed_resolved_profile(
            project=project, variant="daytime",
            entries=[{"kind": "agent", "id": f"{project}/agents/svc-architect"}])
    roster = R.load_roster()
    shown = {p["slug"]: p["lanes"][0]["agents"][0] for p in roster["projects"]}
    assert shown["convivy-app-kit"]["title"] == "App Kit Architect"
    assert shown["convivy-services"]["title"] == "Services Architect"
    assert shown["convivy-services"]["desc"] == "Services Architect text."
    assert "App Kit Architect" not in json.dumps(shown["convivy-services"])


def test_catalog_fields_never_reach_the_page(tmp_path, monkeypatch):
    _write_registry(tmp_path, monkeypatch, {
        "alpha": {"display": "Alpha", "home_dir": "/srv/convivy/alpha", "repos": ["alpha"]},
    })
    _seed_agent(slug="coder", title="Coder")
    _seed_agent(slug="curator", title="Curator")
    _seed_profile("alpha", "daytime", ["coder"])
    library_fake.seed_profile(project="alpha", variant="daytime")
    roster = R.load_roster()
    for record in [*roster["projects"][0]["lanes"][0]["agents"], *roster["autonomous"]]:
        assert not {"documents", "project_specific"} & set(record)


def test_a_products_agent_in_no_lane_stays_off_the_list_every_viewer_sees(tmp_path, monkeypatch):
    """Main's catalog held only `agent-platform`'s generic roles. A product's own
    document names that product, so in no lane it must not reach the autonomous
    list, which no scope filters. `/policy` suggests from the same list."""
    _write_registry(tmp_path, monkeypatch, {
        "alpha": {"display": "Alpha", "home_dir": "/srv/convivy/alpha", "repos": ["alpha"]},
    })
    _seed_agent(slug="secret-coder", title="Secret Product Coder", project="secret-product")
    _seed_agent(slug="curator", title="Curator")
    roster = R.load_roster()
    assert [a["slug"] for a in roster["autonomous"]] == ["curator"]
    html = R.live_html(frozenset({"alpha"}), False)
    assert "Curator" in html
    assert "Secret Product" not in html


def test_build_static_seeds_an_empty_fallback_not_real_data(tmp_path, monkeypatch):
    """roster.html is served to ANY viewer's failed render, scoped or not
    (E19·4, issue_01M35K5JQ7Z7MHYZGWRSB5F85M) — a snapshot naming a real
    project's roster would leak to a scoped viewer."""
    monkeypatch.setattr(R, "load_roster", _mock_roster)
    monkeypatch.setattr(R, "OUT", tmp_path)
    R.build_static()
    html = (tmp_path / "roster.html").read_text(encoding="utf-8")
    assert "Coder" not in html
    assert "Curator" not in html
    assert "Live view unavailable" in html


def test_live_html_keeps_autonomous_agents_unfiltered(tmp_path, monkeypatch):
    """`autonomous` names agent slugs and models, never a project, so it is
    not scope-filtered at all."""
    monkeypatch.setattr(R, "load_roster", _mock_roster)
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    html = R.live_html(frozenset(), False)
    assert "Curator" in html
    assert "Alpha" not in html


def test_page_renders_filter_controls(monkeypatch):
    """The page lists 130+ agents; without a filter it's an unusable scroll."""
    monkeypatch.setattr(R, "load_agents", lambda: {
        "coder": {"slug": "coder", "title": "Coder", "desc": "d", "model": None}})
    _seed_profile("alpha", "daytime", ["coder"])
    _set_projects(monkeypatch, [("alpha", "Alpha", "/srv/convivy/alpha", "alpha", ["daytime"])])
    html = R.live_html(frozenset(), True)
    assert 'id="projectChips"' in html
    assert 'id="agentSearch"' in html
    assert 'data-search=' in html
    # [hidden] must beat the display rules, or filtering silently does nothing
    assert "[hidden] { display: none !important; }" in html


# ---------------------------------------------------------------------------
# No render reads the operator's home directory (issue_01M6SFV8QTSXH4PCED1EKGSAFF
# point 5) — every source is now the Library or the project registry.
# ---------------------------------------------------------------------------

def test_no_render_reads_the_home_directory(monkeypatch):
    def _boom():
        raise AssertionError("roster_build read the operator's home directory")
    monkeypatch.setattr(Path, "home", staticmethod(_boom))

    _seed_agent(slug="coder", title="Coder", desc="Implements features.")
    _seed_profile("alpha", "daytime", ["coder"])
    # An absolute home_dir, so crew_registry.resolve_home_dir's own
    # `<root>/` form — which legitimately calls Path.home() for a different,
    # unrelated reason — never enters the picture; only roster_build's own
    # (now-deleted) direct uses would trip this.
    _set_projects(monkeypatch, [("alpha", "Alpha", "/srv/convivy/alpha", "alpha", ["daytime"])])

    roster = R.load_roster()
    assert roster["projects"][0]["slug"] == "alpha"


def test_roster_build_no_longer_imports_pathlib():
    assert not hasattr(R, "Path"), "roster_build no longer needs a filesystem path type"


# ---------------------------------------------------------------------------
# The company-level commercial workspace's launch alias (CQ-171 slice 6,
# replacing _COMMERCIAL_SLUG)
# ---------------------------------------------------------------------------

def test_launch_command_applies_commercial_aliases_to_the_company_workspace(tmp_path, monkeypatch):
    _write_registry(tmp_path, monkeypatch, {
        "example-commercial": {"repos": ["example-commercial"], "company_workspace": True},
    })
    launch = R._launch_command("positioning-strategist", "/srv/convivy/example-commercial",
                               "example-commercial")
    assert launch == "cd /srv/convivy/example-commercial && co"


def test_launch_command_does_not_apply_commercial_aliases_to_a_per_product_workspace(tmp_path, monkeypatch):
    """A per-product `<product>-commercial` workspace carries no
    `company_workspace` field, so it uses the ordinary product aliases
    (none of which name `positioning-strategist`), not the company-wide
    commercial alias set."""
    _write_registry(tmp_path, monkeypatch, {
        "example-commercial": {"repos": ["example-commercial"], "company_workspace": True},
        "alpha": {"repos": ["alpha", "alpha-commercial"]},
    })
    launch = R._launch_command("positioning-strategist", "/srv/convivy/alpha-commercial",
                               "alpha-commercial")
    assert launch == "cd /srv/convivy/alpha-commercial && co positioning-strategist"


def test_launch_command_applies_no_commercial_alias_with_no_company_workspace_marked(tmp_path, monkeypatch):
    """Fails closed: with no unit marked `company_workspace`, nothing gets
    the company-wide alias set, even a repo spelled like the historical
    literal."""
    _write_registry(tmp_path, monkeypatch, {
        "example-commercial": {"repos": ["example-commercial"]},
    })
    launch = R._launch_command("positioning-strategist", "/srv/convivy/example-commercial",
                               "example-commercial")
    assert launch == "cd /srv/convivy/example-commercial && co positioning-strategist"


def test_launch_command_applies_no_commercial_alias_with_more_than_one_company_workspace_marked(tmp_path, monkeypatch):
    """Fails closed: two units marked `company_workspace` is ambiguous, so
    neither gets the company-wide alias set."""
    _write_registry(tmp_path, monkeypatch, {
        "example-commercial": {"repos": ["example-commercial"], "company_workspace": True},
        "alpha": {"repos": ["alpha"], "company_workspace": True},
    })
    launch = R._launch_command("positioning-strategist", "/srv/convivy/example-commercial",
                               "example-commercial")
    assert launch == "cd /srv/convivy/example-commercial && co positioning-strategist"
