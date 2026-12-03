"""`POST /api/agents/{agent}/model` — the Agents page's set/clear control
(CQ·158, library/specs/operator-model-settings-at-checkout §2-3).

The gate follows `model_override_api`/`ledger_caps_api`: each check is its
own failure shape. The Library call is stubbed; `set_agent_model`/
`clear_agent_model`'s own request shape and credential are pinned in
`test_library_client.py`.
"""
from __future__ import annotations

import datetime as dt
import json

import pytest
from fastapi.testclient import TestClient

import access_identity
import api_common
import authz
import crew_registry
import library_client
import model_catalog
import server as srv

_AGENT = "coder"

_CATALOG = [
    model_catalog.Model(model="claude-opus-5-5", alias="opus", provider="anthropic"),
    model_catalog.Model(model="claude-sonnet-4-6", alias=None, provider="anthropic"),
]


@pytest.fixture
def client(tmp_path, monkeypatch):
    # The registry below defines exactly "alpha" and "beta". `covers_every_
    # project` compares the viewer's resolved scope against that REAL set —
    # the literal wildcard string "*" would not satisfy it (it checks set
    # coverage, not a sentinel) — so `operator@example.com`'s own scope is
    # written out as both real slugs, not "*", to be the positive control
    # for the global-administrator gate this route adds on top of
    # `authorize()`.
    roles = tmp_path / "roles.json"
    roles.write_text(json.dumps({
        "operator@example.com": {"role": "admin", "products": ["alpha", "beta"]},
        "mem@example.com": {"role": "member", "products": ["alpha", "beta"]},
        "owner@example.com": {"role": "product_owner", "products": ["alpha", "beta"]},
        "scoped-admin@example.com": {"role": "admin", "products": ["alpha"]},
    }))
    monkeypatch.setattr(authz, "ROLES", roles)
    # Project scope comes from the Library (E19·1), re-read from the same
    # roles.json file on every call, matching test_ledger_caps_api.py's own
    # fixture.
    monkeypatch.setattr(
        library_client, "person_scope",
        lambda email: frozenset(
            json.loads(authz.ROLES.read_text()).get(email, {}).get("products", [])))
    tiers = tmp_path / "tiers.json"
    tiers.write_text(json.dumps({"full": [
        "operator@example.com", "mem@example.com", "owner@example.com",
        "scoped-admin@example.com"]}))
    monkeypatch.setattr(access_identity, "TIERS", tiers)
    jwtc = tmp_path / "jwt.json"
    jwtc.write_text(json.dumps({"enforce": False}))
    monkeypatch.setattr(access_identity, "JWT_CONFIG", jwtc)
    toks = tmp_path / "api-tokens.json"
    toks.write_text(json.dumps({
        "agent-secret": {"name": "an-agent", "products": ["*"]},
        "system-secret": {"name": "a-job", "products": ["*"], "kind": "system"},
    }))
    monkeypatch.setattr(api_common, "API_TOKENS", toks)
    # "*" covers every project the registry lists — the global-administrator
    # half of the gate that a bare `authorize()` call cannot express.
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps({"alpha": {}, "beta": {}}))
    monkeypatch.setenv("PROJECTS_JSON", str(registry))
    crew_registry.clear_cache()
    monkeypatch.setattr(model_catalog, "load", lambda: list(_CATALOG))
    with TestClient(srv.app, follow_redirects=False) as c:
        yield c
    crew_registry.clear_cache()


@pytest.fixture
def written(monkeypatch):
    """Record what reached `library_client.set_agent_model`/
    `clear_agent_model`, and answer with the Library's own response shape."""
    seen = {}

    def fake_set(agent, *, model, acting_human, reason=None, project=None):
        seen.update(op="set", agent=agent, model=model, acting_human=acting_human,
                    reason=reason, project=project)
        return library_client.ModelSetting(
            agent=agent, scope="project" if project else "everywhere", project=project,
            model=model, reason=reason, acting_human=acting_human,
            set_by_client="convivy-orient", set_at=dt.datetime(2026, 11, 20, 18, 0, 0))

    def fake_clear(agent, *, acting_human, reason=None, project=None):
        seen.update(op="clear", agent=agent, acting_human=acting_human,
                    reason=reason, project=project)
        return library_client.ModelSetting(
            agent=agent, scope="project" if project else "everywhere", project=project,
            model="claude-sonnet-4-6", reason=None, acting_human=acting_human,
            set_by_client="convivy-orient", set_at=dt.datetime(2026, 11, 1, 0, 0, 0))

    monkeypatch.setattr(library_client, "set_agent_model", fake_set)
    monkeypatch.setattr(library_client, "clear_agent_model", fake_clear)
    return seen


def _human(email, origin="http://testserver"):
    return {srv.EMAIL_HEADER: email, "Origin": origin}


def _post(client, headers, body=None, agent=_AGENT):
    return client.post(f"/api/agents/{agent}/model", headers=headers,
                       json={"model": "claude-opus-5-5"} if body is None else body)


def test_unauthenticated_is_401(client, written):
    assert client.post(f"/api/agents/{_AGENT}/model", json={"model": "m"}).status_code == 401
    assert not written


def test_an_agent_is_refused_even_holding_every_capability(client, monkeypatch, written):
    every_cap = frozenset().union(*authz.ROLE_CAPS.values()) | {"agent_model"}
    monkeypatch.setitem(authz.ROLE_CAPS, "agent", every_cap)
    r = _post(client, {"Authorization": "Bearer agent-secret"})
    assert r.status_code == 403, r.text
    assert "human" in r.json()["error"]
    assert not written


def test_a_system_identity_is_refused(client, written):
    r = _post(client, {"Authorization": "Bearer system-secret"})
    assert r.status_code == 403, r.text
    assert not written


def test_a_cross_site_post_is_refused(client, written):
    r = _post(client, _human("operator@example.com", origin="https://evil.example"))
    assert r.status_code == 403, r.text
    assert "csrf" in r.json()["error"]
    assert not written


def test_a_global_administrator_sets_a_model(client, written):
    r = _post(client, _human("operator@example.com"),
              {"model": "claude-opus-5-5", "reason": "needs frontier judgment"})
    assert r.status_code == 200, r.text
    assert written == {"op": "set", "agent": _AGENT, "model": "claude-opus-5-5",
                       "acting_human": "operator@example.com", "reason": "needs frontier judgment",
                       "project": None}
    assert r.json()["setting"]["model"] == "claude-opus-5-5"


def test_a_global_administrator_clears_a_model(client, written):
    r = _post(client, _human("operator@example.com"), {"model": None})
    assert r.status_code == 200, r.text
    assert written["op"] == "clear"
    assert r.json()["setting"] is None
    assert r.json()["cleared"]["model"] == "claude-sonnet-4-6"


def test_acting_human_is_the_verified_email_not_a_body_value(client, written):
    r = _post(client, _human("operator@example.com"),
              {"model": "claude-opus-5-5", "acting_human": "someone-else@example.com"})
    assert r.status_code == 200, r.text
    assert written["acting_human"] == "operator@example.com"


# --- everyone the task names as refused -------------------------------------


def test_a_member_is_refused_with_403(client, written):
    assert _post(client, _human("mem@example.com")).status_code == 403
    assert not written


def test_a_product_owner_is_refused_with_403(client, written):
    """`agent_model` is admin-only; `epic_approve` does not carry it."""
    assert _post(client, _human("owner@example.com")).status_code == 403
    assert not written


def test_a_contractor_tier_viewer_with_no_roles_entry_is_refused_with_403(client, written):
    assert _post(client, _human("nobody@example.com")).status_code == 403
    assert not written


def test_an_admin_scoped_to_less_than_every_project_is_refused(client, written):
    """Holding `agent_model` is not enough — the viewer's Library-resolved
    scope must also cover every registry project, because this write
    reaches every project's agents at once."""
    assert _post(client, _human("scoped-admin@example.com")).status_code == 403
    assert not written


# --- only a model agentctl dispatches ---------------------------------------


def test_an_unknown_model_is_refused_before_the_library_is_called(client, written):
    r = _post(client, _human("operator@example.com"), {"model": "claude-opus"})
    assert r.status_code == 400, r.text
    assert "not a model agentctl dispatches" in r.json()["error"]
    assert not written


def test_every_set_is_503_while_the_model_list_is_unavailable(client, written, monkeypatch):
    monkeypatch.setattr(model_catalog, "load", lambda: None)
    r = _post(client, _human("operator@example.com"), {"model": "claude-opus-5-5"})
    assert r.status_code == 503, r.text
    assert "unavailable" in r.json()["error"]
    assert not written


def test_clearing_needs_no_model_list(client, written, monkeypatch):
    monkeypatch.setattr(model_catalog, "load", lambda: None)
    r = _post(client, _human("operator@example.com"), {"model": None})
    assert r.status_code == 200, r.text
    assert written["op"] == "clear"


@pytest.mark.parametrize("body", [{}, {"model": 5}, {"model": "m", "reason": 5}, []])
def test_a_malformed_body_is_400(client, written, body):
    assert _post(client, _human("operator@example.com"), body).status_code == 400
    assert not written


# --- the Library's own refusal, in its own wording and status --------------


def test_a_fable_default_refusal_reaches_the_caller_at_403_with_its_wording(
        client, monkeypatch):
    """Fable is in `agentctl models`' own list — Orient does not filter it —
    so this exercises the Library's refusal, not Orient's catalog check."""
    monkeypatch.setattr(model_catalog, "load", lambda: list(_CATALOG) + [
        model_catalog.Model(model="claude-fable-5-2", alias="fable", provider="anthropic")])

    def refuse(agent, *, model, acting_human, reason=None, project=None):
        raise library_client.AgentModelRefused(
            403, "an agent-wide setting may not name claude-fable-5-2")

    monkeypatch.setattr(library_client, "set_agent_model", refuse)
    r = _post(client, _human("operator@example.com"), {"model": "claude-fable-5-2"})
    assert r.status_code == 403, r.text
    assert "claude-fable-5-2" in r.json()["error"]


def test_an_acting_human_not_administrator_refusal_reaches_the_caller_at_403(
        client, monkeypatch):
    def refuse(agent, *, model, acting_human, reason=None, project=None):
        raise library_client.AgentModelRefused(403, "acting_human is not an administrator")

    monkeypatch.setattr(library_client, "set_agent_model", refuse)
    r = _post(client, _human("operator@example.com"))
    assert r.status_code == 403, r.text
    assert "administrator" in r.json()["error"]


def test_an_unknown_roster_agent_refusal_reaches_the_caller_at_404(client, monkeypatch):
    def refuse(agent, *, model, acting_human, reason=None, project=None):
        raise library_client.AgentModelRefused(404, "no such roster agent")

    monkeypatch.setattr(library_client, "set_agent_model", refuse)
    r = _post(client, _human("operator@example.com"))
    assert r.status_code == 404, r.text
    assert "no such roster agent" in r.json()["error"]


def test_a_library_fault_is_not_dressed_up_as_a_refusal(client, monkeypatch):
    def boom(agent, *, model, acting_human, reason=None, project=None):
        raise RuntimeError("Library unreachable")

    monkeypatch.setattr(library_client, "set_agent_model", boom)
    r = _post(client, _human("operator@example.com"))
    assert r.status_code >= 500, r.text


# --- CQ·159: narrowing the write to one project -----------------------------


def test_a_global_administrator_sets_a_model_for_one_project(client, written):
    r = _post(client, _human("operator@example.com"),
              {"model": "claude-opus-5-5", "project": "alpha", "reason": "cheaper here"})
    assert r.status_code == 200, r.text
    assert written == {"op": "set", "agent": _AGENT, "model": "claude-opus-5-5",
                       "acting_human": "operator@example.com", "reason": "cheaper here",
                       "project": "alpha"}
    assert r.json()["setting"]["project"] == "alpha"


def test_a_global_administrator_clears_a_model_for_one_project(client, written):
    r = _post(client, _human("operator@example.com"), {"model": None, "project": "alpha"})
    assert r.status_code == 200, r.text
    assert written == {"op": "clear", "agent": _AGENT,
                       "acting_human": "operator@example.com", "reason": None,
                       "project": "alpha"}


@pytest.mark.parametrize("project", ["", "   ", 5, [], {}])
def test_a_malformed_project_is_400_before_the_library_is_called(client, written, project):
    r = _post(client, _human("operator@example.com"),
              {"model": "claude-opus-5-5", "project": project})
    assert r.status_code == 400, r.text
    assert "project" in r.json()["error"]
    assert not written


def test_project_is_trimmed_before_it_is_sent(client, written):
    r = _post(client, _human("operator@example.com"),
              {"model": "claude-opus-5-5", "project": "  alpha  "})
    assert r.status_code == 200, r.text
    assert written["project"] == "alpha"


def test_a_non_administrator_is_still_refused_when_a_project_is_named(client, written):
    """The global-administrator gate runs before the body, `project`
    included, is ever read."""
    r = _post(client, _human("mem@example.com"), {"model": "claude-opus-5-5", "project": "alpha"})
    assert r.status_code == 403, r.text
    assert not written


def test_a_library_unknown_project_refusal_reaches_the_caller_at_400_with_its_wording(
        client, monkeypatch):
    def refuse(agent, *, model, acting_human, reason=None, project=None):
        raise library_client.AgentModelRefused(
            400, 'unknown project "nope"; known: alpha, beta')

    monkeypatch.setattr(library_client, "set_agent_model", refuse)
    r = _post(client, _human("operator@example.com"),
              {"model": "claude-opus-5-5", "project": "nope"})
    assert r.status_code == 400, r.text
    assert "unknown project" in r.json()["error"]


def test_a_library_registry_unavailable_refusal_reaches_the_caller_at_503(client, monkeypatch):
    def refuse(agent, *, model, acting_human, reason=None, project=None):
        raise library_client.AgentModelRefused(
            503, "the project registry is unavailable")

    monkeypatch.setattr(library_client, "set_agent_model", refuse)
    r = _post(client, _human("operator@example.com"),
              {"model": "claude-opus-5-5", "project": "alpha"})
    assert r.status_code == 503, r.text
    assert "registry is unavailable" in r.json()["error"]


def test_a_library_out_of_scope_project_refusal_reaches_the_caller_at_404(client, monkeypatch):
    def refuse(agent, *, acting_human, reason=None, project=None):
        raise library_client.AgentModelRefused(404, "not found")

    monkeypatch.setattr(library_client, "clear_agent_model", refuse)
    r = _post(client, _human("operator@example.com"), {"model": None, "project": "alpha"})
    assert r.status_code == 404, r.text
