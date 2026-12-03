#!/usr/bin/env python3.11
"""`POST /api/agents/{agent}/model` — the Agents page's set/clear control
(CQ·158, library/specs/operator-model-settings-at-checkout §2-3).

Builder 1.0 needs the operator to pin a roster agent's model through Orient
with no pull request. The Library reserves this write (`POST
/agents/{agent}/model`, Library-Protocol 1.6, CQ·290 on the Library side) to
a human acting through an approved client — the same shape `model_override_api.py`
follows for a work item's own model, and the gate here follows it check for
check, with one addition: this write reaches every project's agents at once,
so it is reserved past "holds the capability" to a GLOBAL administrator.

- **A non-human is refused first, with 403**, before the body is read —
  matching `model_override_api.py`: an agent token holding every other
  capability still stops here.
- **Then `same_origin`, then the global-administrator gate**: `authorize(ident,
  "agent.model", None)` (the `agent_model` capability, admin-only — see
  authz.py) AND the viewer's Library-resolved scope covers every registry
  project (`crew_registry.covers_every_project`). Both are required because
  holding the capability says nothing about how much of the fleet a
  product-scoped admin may see, and this write is never scoped to one
  product. Refused with a plain 403 for everyone else — member, product_owner,
  contractor, agent and system identities, and an admin scoped to less than
  every project — rather than the 404 `model_override_api.py`/`ledger_caps_api.py`
  use for a sensitive per-item control: there is no item or project in the
  path whose existence this would disclose, so hiding the route buys nothing
  (the same reasoning `alerts_policy_api.py` gives for its own plain 403).
- **`acting_human` is `ident.actor`**, the Access-verified email, never a
  value from the request body — the rule every write route in this repo
  states for this field. The Library's contract (library-protocol §6.2, 1.6)
  takes the administrator's sign-in email and finds the person itself.
- **Only a model `agentctl models` lists** can be set, matched on its
  resolved id, the same check `model_override_api.py` runs: 400 for
  anything else, an alias included, 503 while the list is unavailable.
  Clearing needs no list. Fable is NOT filtered here — the Library's own
  `fable_default_refused` is the rule for an agent-wide setting, and this
  route shows its wording rather than duplicating the rule client-side.
- **A Library refusal reaches the caller at the Library's own status**,
  carrying its own wording (`library_client.AgentModelRefused`) — unlike
  `model_override_api.py`'s fixed 409, because this route's refusals span
  403 (`fable_default_refused`, `acting_human_not_administrator`), 400
  (a malformed field, or — CQ·159 — `unknown_project`), 404 (an agent with
  no row on the Library's own roster, or a project outside the caller's
  scope) and 503 (CQ·159's own `registry_unavailable`), and collapsing
  those to one code would lose the distinction the page shows the viewer.

- **CQ·159: an optional `"project"` narrows the write to one registry
  slug.** Absent or `null` means everywhere, unchanged from before this
  item. A `project` that is present and not `null` must be a non-empty
  string, checked here and refused with 400 BEFORE the Library is called —
  this route never validates the slug itself against Orient's own
  registry, since the Library resolves it (a known alias comes back as the
  canonical slug) and words every slug-specific refusal itself
  (library-protocol §6.2, 1.6).
"""
from __future__ import annotations

from fastapi import APIRouter, Request

import crew_registry
import library_client
import model_catalog
from api_common import _json, read_json_body, resolve_identity, same_origin
from api_common import api_guard as _api
from authz import authorize

router = APIRouter(prefix="/api")

# The Library caps model at 64 characters and reason at 300 (library/specs/
# operator-model-settings-at-checkout §2); 4 KiB holds both with room for
# JSON escaping, matching model_override_api.py's own cap.
_MAX_BODY = 4096


def _is_global_administrator(ident) -> bool:
    """Whether `ident` may set or clear an agent-wide model: holds the
    `agent_model` capability (admin role only) AND its Library-resolved
    scope covers every registry project — the same "global administrator"
    rule the page build applies to its own control (server.py), checked
    again here because the page's own gate is cosmetic and this route is
    the wall."""
    return (authorize(ident, "agent.model", None)
           and crew_registry.covers_every_project(ident.products))


def _setting_dict(setting: library_client.ModelSetting | None) -> dict | None:
    if setting is None:
        return None
    return {"agent": setting.agent, "scope": setting.scope, "project": setting.project,
            "model": setting.model, "reason": setting.reason,
            "acting_human": setting.acting_human, "set_by_client": setting.set_by_client,
            "set_at": setting.set_at.strftime("%Y-%m-%dT%H:%M:%SZ") if setting.set_at else None}


@router.post("/agents/{agent}/model")
@_api
async def set_agent_model(agent: str, request: Request):
    """Set the model `agent` runs on everywhere, or (CQ·159) on one
    registry project alone, or clear either with `"model": null`, as the
    calling human. Body: `{"model": str | null, "reason": str?,
    "project": str | null?}` — `project` absent or `null` means
    everywhere, unchanged from before CQ·159."""
    ident = resolve_identity(request)
    if ident is None:
        return _json(401, {"error": "unauthorized"})
    if ident.kind != "human":
        return _json(403, {"error": "forbidden: setting an agent's model is a human act"})
    if not same_origin(request):
        return _json(403, {"error": "csrf: origin check failed"})
    if not _is_global_administrator(ident):
        return _json(403, {"error": "forbidden"})

    body, refused = await read_json_body(request, _MAX_BODY)
    if refused is not None:
        return refused
    if "model" not in body:
        return _json(400, {"error": "model is required: a string, or null to clear"})
    model, reason = body["model"], body.get("reason")
    if not (model is None or isinstance(model, str)) or not (reason is None or isinstance(reason, str)):
        return _json(400, {"error": "model must be a string or null, and reason a string"})
    project = body.get("project")
    if not (project is None or (isinstance(project, str) and project.strip())):
        return _json(400, {"error": "project must be a non-empty string, "
                                    "or null/absent to set every project"})
    if isinstance(project, str):
        project = project.strip()

    if model is None:
        try:
            cleared = library_client.clear_agent_model(
                agent, acting_human=ident.actor, reason=reason, project=project)
        except library_client.AgentModelRefused as refusal:
            return _json(refusal.status, {"error": refusal.message})
        return _json(200, {"agent": agent, "setting": None, "cleared": _setting_dict(cleared)})

    catalog = model_catalog.load()
    if not catalog:
        return _json(503, {"error": "the model list is unavailable (agentctl models gave "
                                    "no usable answer), so no model can be set"})
    if model not in {m.model for m in catalog}:
        return _json(400, {"error": "that is not a model agentctl dispatches; "
                                    "choose one from the list"})
    try:
        setting = library_client.set_agent_model(
            agent, model=model, acting_human=ident.actor, reason=reason, project=project)
    except library_client.AgentModelRefused as refusal:
        return _json(refusal.status, {"error": refusal.message})
    return _json(200, {"agent": agent, "setting": _setting_dict(setting)})
