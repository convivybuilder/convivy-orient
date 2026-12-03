#!/usr/bin/env python3.11
"""/engineering/agents — every roster agent, the model it runs on, and (for a
global administrator only) the control to set or clear it in the Library
(CQ·158, library/specs/operator-model-settings-at-checkout §2-3; CQ·159
adds the project scope below; CQ·218 makes the ~59-row list scannable).

Renders LIVE per request (ARCH-182 pattern): `live_html()` re-reads the
roster, the agent catalog and the Library's own model settings on every
call, so a write made through this page's control — or directly against the
Library — shows on the next load with no restart.

**Full-tier only** (server.py gates `/engineering/agents`, like
`/engineering/roster`); a contractor gets 404.

**The admin control is rendered SERVER-SIDE ONLY, never hidden with CSS.**
`can_manage` is computed by server.py from the viewer's identity before this
is ever called — a global administrator: the `agent_model` capability
(admin role only) AND a Library-resolved scope covering every registry
project. A viewer who is not one gets the exact same markup with the
set/clear section left out entirely, matching
`policy_build._result_html`'s read-dir section for the same reason: hiding a
model picker and a reason field with CSS would still put them in the page
source for every full-tier viewer to read. `agent_model_api.py`'s own gate
is the real wall regardless; this is belt and suspenders on the same rule,
not a substitute for it.

**The agent list is NOT project-scoped.** A roster agent is a role in the
fleet, not one project's data — the same reasoning `roster_build`'s own
`autonomous` section rests on (central, cross-cutting agents are never
filtered by the viewer's scope) — so every full-tier viewer sees the whole
list, whatever their own project scope. Only the CONTROL is gated, on
identity rather than scope-of-data.

**Which agents get a row.** `roster_build.load_agents()` lists every
`kind: agent` reference document; the Library's own model-setting write
accepts an `agent` only when it also has a row on `GET /roster`
(`library_client.list_roster`) — the two lists differ in both directions
(`library_client`'s own comment on `list_roster`). This page shows the
INTERSECTION, so every row it renders is one the Library will actually
accept.

**CQ·159: a project-scoped setting is listed under its agent, for every
viewer, with a per-project Clear and a "One project" control for a global
administrator alone.** `_grouped_settings` reads every row once
(`list_model_settings()`, no filter — both scopes come back together) and
groups it by agent, so the page makes one Library call rather than one per
agent. Who made a project setting and when is shown on the same terms as
the agent-wide row: a global administrator sees the email, anyone else
sees only when (the Library withholds `acting_human` from a caller
without `agent.model`, library-protocol §6.2, and this page applies the
same rule to its own viewer). The project select offered to an
administrator lists every project `crew_registry.units()` returns — the
same list `crew_registry.covers_every_project` iterates, private units
included — because only a global administrator reaches this control at
all; the write itself still gates on the Library's own project registry
(agent_model_api.py), this list is only what the picker offers.

**CQ·218: scanning ~59 rows for an override.** The source column used to be
dim, unlabelled text; it is now a `.pill` naming where the model comes from
("agent-wide", "N projects", "default", "unresolved"), and a one-line
summary above the list gives the fleet-wide count so a reader does not have
to scan every row to answer "how many run on something other than their
definition's default". Every row's admin controls live inside a `<details>`
so a closed row stays one line; opening it reveals two labelled lines
("Every project:" / "One project:") instead of the old unlabelled pair
sitting side by side. The reason field is shared by every control in the
row, same as before CQ·218, and is now visibly labelled rather than a bare
placeholder. The stored `reason` on a setting is shown next to who-and-when,
administrator only, the same withholding `_setting_phrase` already applied
to the email.

An outage (the model catalog or the project registry unavailable) now
renders ONE `ds.error_state` above the list instead of a per-row note,
since every row would otherwise repeat the identical sentence ~59 times;
every row's Clear buttons stay, since clearing needs no list.
"""
from __future__ import annotations

from html import escape

import crew_registry
import design_system as ds
import library_client
import model_catalog
import orient_time
import roster_build

_INTRO_ADMIN = (
    "Every roster agent and the model it runs on, read live from the Library. "
    "Set or clear an agent-wide model here; a model chosen on a work item's "
    "own page overrides this for that item alone. For each run, a work "
    "item's own model choice wins, then the agent's setting for that run's "
    "project, then its agent-wide setting, then its definition."
)
_INTRO_VIEWER = (
    "Every roster agent and the model it runs on, read live from the Library. "
    "Only a global administrator may change these. For each run, a work "
    "item's own model choice wins, then the agent's setting for that run's "
    "project, then its agent-wide setting, then its definition."
)


def _visible_agents() -> tuple[dict[str, dict], list[str]]:
    """The agent catalog (`roster_build.load_agents()`) and the sorted slugs
    of it that are also on the Library's own roster (`list_roster`) — see
    the module docstring on why that intersection, not either list alone, is
    what this page shows a control for."""
    catalog = roster_build.load_agents()
    roster_names = {r.name for r in library_client.list_roster()}
    visible = sorted(slug for slug in catalog if slug in roster_names)
    return catalog, visible


def _grouped_settings(scope: frozenset[str]) -> dict[str, dict]:
    """Every model setting on file (CQ·159: `list_model_settings()` with no
    filter returns both scopes in one call), grouped by agent: the
    agent-wide setting under `"everywhere"` (`None` when there is none),
    and every project setting under `"projects"`, keyed by project slug.

    **A project setting is kept only when the viewer's own scope reaches its
    project.** Orient reads under its approved-client credential, whose
    Library scope is the whole fleet, so the Library returns every project's
    rows. A project name outside the viewer's scope must not reach their
    render, since a row naming a private or unreleased product discloses
    that it exists. A viewer whose scope covers every project sees them all."""
    whole_fleet = crew_registry.covers_every_project(scope)
    out: dict[str, dict] = {}
    for s in library_client.list_model_settings():
        entry = out.setdefault(s.agent, {"everywhere": None, "projects": {}})
        if s.scope == "everywhere":
            entry["everywhere"] = s
        elif s.scope == "project" and s.project and (whole_fleet or s.project in scope):
            entry["projects"][s.project] = s
    return out


def _registry_projects() -> list[str] | None:
    """Every project the registry lists, sorted — the same set
    `crew_registry.covers_every_project` iterates (private units included),
    offered only to a global administrator's own "One project" control.
    `None` when the registry cannot be read, so the page's outage banner
    names it rather than offering an empty, misleadingly-complete picker."""
    try:
        return sorted(crew_registry.units())
    except crew_registry.RegistryUnavailable:
        return None


def _setting_phrase(setting: library_client.ModelSetting, can_manage: bool) -> str:
    """"set by X at Y" to a global administrator, "set at Y" to anyone
    else — shared by the agent-wide row and every project setting listed
    under it, since both carry the same Library-withheld `acting_human`
    (library-protocol §6.2)."""
    when = orient_time.fmt(setting.set_at, assume_utc=True) if setting.set_at else "an unknown time"
    if setting.acting_human is None or not can_manage:
        return f"set at {when}"
    return f"set by {setting.acting_human} at {when}"


def _alias_label(raw: str, model_options: list[model_catalog.Model] | None) -> str:
    """"alias — id" when `model_options` names an entry whose alias matches
    `raw` — a catalog document's own `model:` field holds an alias
    (`sonnet`), not the id `agentctl` resolves it to (`policy_build`'s own
    `_known_values` states the same convention for the roster's field), so
    this looks the alias up the way the model picker already labels its own
    options (CQ·218 point 6). `raw` as written when the catalog has no
    matching alias, or the list is unavailable."""
    for m in model_options or ():
        if m.alias == raw:
            return f"{m.alias} — {m.model}"
    return raw


def _source_cell_html(setting: library_client.ModelSetting | None, catalog_model: str | None,
                      project_settings: dict[str, library_client.ModelSetting],
                      can_manage: bool, model_options: list[model_catalog.Model] | None,
                      ) -> tuple[str | None, str]:
    """(model to show in `.am-model`, the `.am-source` cell's HTML): a pill
    naming where the model comes from ("agent-wide", "N projects", "default",
    "unresolved" — both of the first two when both apply), a muted
    "default: <alias — id>" note under an overridden model, and — for the
    agent-wide setting alone — who set it and when, with the stored reason
    shown to a global administrator only (CQ·218 point 1 and 3)."""
    has_wide = setting is not None
    n_projects = len(project_settings)
    model = setting.model if has_wide else (
        _alias_label(catalog_model, model_options) if catalog_model else None)

    pills = []
    if has_wide:
        pills.append('<span class="pill pill-brand">agent-wide</span>')
    if n_projects:
        label = f"{n_projects} project" + ("" if n_projects == 1 else "s")
        pills.append(f'<span class="pill pill-brand">{escape(label)}</span>')
    if not pills:
        pills.append(f'<span class="pill">{"default" if model else "unresolved"}</span>')
    elif model is None:
        pills.append('<span class="pill">unresolved</span>')

    default_note = ""
    if has_wide and catalog_model:
        default_note = (f'<div class="am-default-note">default: '
                        f'{escape(_alias_label(catalog_model, model_options))}</div>')

    meta = ""
    if has_wide:
        phrase = _setting_phrase(setting, can_manage)
        reason = f' — reason: {escape(setting.reason)}' if can_manage and setting.reason else ""
        meta = f'<div class="am-meta">{escape(phrase)}{reason}</div>'

    return model, f'<div class="am-pills">{"".join(pills)}</div>{default_note}{meta}'


def _projects_html(project_settings: dict[str, library_client.ModelSetting],
                   can_manage: bool) -> str:
    """Every project setting on file for one agent, under a "Project
    settings" label in the style of `policy_build`'s own `.pol-write h2`
    (CQ·218 point 4), with who/when and — a global administrator only — the
    stored reason (CQ·218 point 3) on the same terms `_source_cell_html`
    applies to the agent-wide row, and (a global administrator only) a
    Clear for each — shown to every viewer, the control withheld the same
    way `_control_html` is (CQ·159)."""
    if not project_settings:
        return ""
    rows = []
    for project in sorted(project_settings):
        setting = project_settings[project]
        reason = f' — reason: {escape(setting.reason)}' if can_manage and setting.reason else ""
        clear_btn = (
            f'<button type="button" class="btn am-proj-clear" '
            f'data-project="{escape(project, quote=True)}">Clear</button>'
        ) if can_manage else ""
        rows.append(
            f'<div class="am-proj-row">'
            f'<span class="am-proj-name">{escape(project)}: {escape(setting.model)}</span>'
            f'<span class="am-proj-source">{escape(_setting_phrase(setting, can_manage))}{reason}</span>'
            f'{clear_btn}'
            f'</div>'
        )
    return (f'<div class="am-projects">'
           f'<div class="am-projects-label">Project settings</div>'
           f'{"".join(rows)}</div>')


def _model_option_html(m: model_catalog.Model) -> str:
    return (f'<option value="{escape(m.model, quote=True)}">'
           f'{escape(f"{m.alias} — {m.model}" if m.alias else m.model)}</option>')


def _edit_lines_html(title: str, setting: library_client.ModelSetting | None,
                     model_options: list[model_catalog.Model] | None,
                     projects: list[str] | None) -> str:
    """The two labelled control lines for one row's `<details>` (CQ·218
    point 2): "Every project:" with a model picker, Set and Clear, and "One
    project:" with a project picker, a model picker and Set — each select
    naming the agent and its own scope, so two rows open at once are still
    unambiguous to a screen reader. Shared by every control in the row is
    one visibly-labelled reason field below both lines (CQ·218 point 3).

    **An outage never shows a message here** (CQ·218 point 4) — the page's
    one `ds.error_state` above the list already says what is unavailable; a
    control that needs the missing list is simply absent, and Clear, which
    needs no list, is never affected."""
    if model_options:
        options = "".join(_model_option_html(m) for m in model_options)
        everywhere_picker = (
            f'<select class="am-select" aria-label="{escape(f"Model for {title}, every project", quote=True)}">'
            f'<option value="">Choose a model</option>{options}</select>')
        everywhere_set_btn = '<button type="button" class="btn am-set">Set</button>'
    else:
        everywhere_picker = ""
        everywhere_set_btn = ""
    everywhere_clear_btn = '<button type="button" class="btn am-clear">Clear</button>' if setting is not None else ""
    everywhere_line = (
        f'<div class="am-edit-line">'
        f'<span class="am-edit-label">Every project:</span>'
        f'{everywhere_picker}{everywhere_set_btn}{everywhere_clear_btn}'
        f'</div>'
    )

    project_note = ""
    if model_options and projects:
        proj_options = "".join(
            f'<option value="{escape(p, quote=True)}">{escape(p)}</option>' for p in projects)
        proj_model_options = "".join(_model_option_html(m) for m in model_options)
        project_picker = (
            f'<select class="am-proj-select" aria-label="{escape(f"Project for {title}", quote=True)}">'
            f'<option value="">Choose a project</option>{proj_options}</select>'
            f'<select class="am-proj-model" aria-label="{escape(f"Model for {title}, one project", quote=True)}">'
            f'<option value="">Choose a model</option>{proj_model_options}</select>')
        project_set_btn = '<button type="button" class="btn am-proj-set">Set</button>'
    else:
        project_picker = ""
        project_set_btn = ""
        if model_options and projects is not None:
            project_note = '<p class="am-empty-note">No project is in the registry.</p>'
    project_line = (
        f'<div class="am-edit-line">'
        f'<span class="am-edit-label">One project:</span>'
        f'{project_picker}{project_set_btn}'
        f'</div>{project_note}'
    )

    reason_label = (
        '<label class="am-reason-label">Reason (recorded with whichever change you make)'
        '<input type="text" class="am-reason" maxlength="300" autocomplete="off"></label>'
    )
    note = '<p class="am-note" role="status" hidden></p>'
    return f'{everywhere_line}{project_line}{reason_label}{note}'


def _control_html(title: str, setting: library_client.ModelSetting | None,
                  model_options: list[model_catalog.Model] | None,
                  projects: list[str] | None) -> str:
    """The set/clear control for one row — rendered only when the caller is
    a global administrator (see `_row_html`) — wrapped in a `<details>` so a
    row with nothing to change stays one line until an administrator opens
    it (CQ·218 point 1)."""
    lines = _edit_lines_html(title, setting, model_options, projects)
    return f'<details class="am-edit"><summary class="am-edit-summary">Change…</summary>{lines}</details>'


def _row_html(slug: str, record: dict, setting: library_client.ModelSetting | None,
             project_settings: dict[str, library_client.ModelSetting],
             model_options: list[model_catalog.Model] | None, projects: list[str] | None,
             can_manage: bool) -> str:
    title = record.get("title") or slug
    model, source_html = _source_cell_html(setting, record.get("model"), project_settings,
                                           can_manage, model_options)
    control = _control_html(title, setting, model_options, projects) if can_manage else ""
    return (
        f'<div class="am-row" data-agent="{escape(slug, quote=True)}">'
        f'<div class="am-row-main">'
        f'<div class="am-name">{escape(title)}</div>'
        f'<div class="am-model">{escape(model) if model else "—"}</div>'
        f'<div class="am-source">{source_html}</div>'
        f'</div>'
        f'{_projects_html(project_settings, can_manage)}'
        f'{control}'
        f'</div>'
    )


def live_html(can_manage: bool = False, scope: frozenset[str] = frozenset()) -> str:
    """Render /engineering/agents. `can_manage` is computed by server.py from
    the viewer's identity — see the module docstring. `scope` is the viewer's
    Library-resolved project scope, which decides which project settings the
    page lists (`_grouped_settings`); the default lists none.

    The model catalog is read for every viewer (CQ·218 point 6: a
    definition default renders with its alias, not only for an
    administrator), but the project registry is read only for a global
    administrator, since nothing else on the page needs it. When either is
    unavailable and an administrator is looking, one `ds.error_state` names
    what's missing above the list instead of a per-row note (CQ·218 point
    4); every row's Clear buttons are unaffected, since clearing needs no
    list."""
    catalog, visible = _visible_agents()
    grouped = _grouped_settings(scope)
    model_options = model_catalog.load()
    projects = _registry_projects() if can_manage else None

    missing = []
    if can_manage and not model_options:
        missing.append("the model list (agentctl models gave no usable answer)")
    if can_manage and projects is None:
        missing.append("the project registry")
    outage_html = ds.error_state("Unavailable: " + "; ".join(missing) + ".") if missing else ""

    rows_html = "".join(
        _row_html(slug, catalog[slug],
                 grouped.get(slug, {}).get("everywhere"),
                 grouped.get(slug, {}).get("projects", {}),
                 model_options, projects, can_manage)
        for slug in visible)
    if rows_html:
        n_wide = sum(1 for slug in visible if grouped.get(slug, {}).get("everywhere") is not None)
        n_proj = sum(1 for slug in visible if grouped.get(slug, {}).get("projects"))
        summary = (f'<p class="am-summary">{n_wide} of {len(visible)} run on an agent-wide '
                  f'setting; {n_proj} have project settings.</p>')
        list_html = f'{summary}{outage_html}<div class="am-list" id="amList">{rows_html}</div>'
    else:
        list_html = ds.empty_state("No roster agent carries a document the Library recognizes.")
    body = (
        f'<main class="am-main" id="main">\n'
        f'  <h2 class="am-title">Agents</h2>\n'
        f'  <p class="am-intro">{escape(_INTRO_ADMIN if can_manage else _INTRO_VIEWER)}</p>\n'
        f'  {list_html}\n'
        f'</main>\n'
        f'<script>{_JS}</script>'
    )
    return ds.page_shell(
        title="Agents",
        nav_html=ds.nav_component("/engineering/agents", "full"),
        body=body,
        extra_css=_CSS,
    )


# The set/clear control's click handler, delegated off the list container so
# it applies to every row without a per-row listener — the same shape
# `policy_build._READ_DIRS_JS` uses for its own add/remove pair. A success
# reloads, so what the page then shows is the Library's record rather than
# what the browser sent. CQ·159's project Set/Clear (`am-proj-set`,
# `am-proj-clear`) share the row's own `.am-reason` field with the
# agent-wide pair, and post the same shape plus `project`. CQ·218 prefixes a
# refusal with "Couldn't set: " or "Couldn't clear: " depending which button
# was pressed, and falls back to "HTTP <status>" rather than "HTTP error"
# when the Library's own response carries no `error` field, matching
# `policy_build`'s own write scripts.
_JS = r"""
(function(){
  var list = document.getElementById('amList');
  if (!list) return;
  function setNote(row, cls, text){
    var n = row.querySelector('.am-note');
    if (!n) return;
    n.className = 'am-note ' + cls;
    n.textContent = text;
    n.hidden = false;
  }
  function post(row, body, btn, failPrefix){
    var agent = row.dataset.agent;
    btn.disabled = true;
    fetch('/api/agents/' + encodeURIComponent(agent) + '/model', {
      method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body),
    }).then(function(r){
      return r.json().catch(function(){return {};}).then(function(j){
        return {ok: r.ok, status: r.status, body: j};
      });
    }).then(function(res){
      btn.disabled = false;
      if (res.ok) { location.reload(); return; }
      var msg = (res.body && res.body.error) || ('HTTP ' + res.status);
      setNote(row, 'err', failPrefix + msg);
    }).catch(function(){
      btn.disabled = false;
      setNote(row, 'err', "Couldn't reach the server.");
    });
  }
  function send(row, model, reason, btn, failPrefix){
    post(row, {model: model, reason: reason || null}, btn, failPrefix);
  }
  function sendProject(row, project, model, reason, btn, failPrefix){
    post(row, {model: model, reason: reason || null, project: project}, btn, failPrefix);
  }
  list.addEventListener('click', function(ev){
    var setBtn = ev.target.closest('.am-set');
    if (setBtn) {
      var row = setBtn.closest('.am-row');
      var select = row.querySelector('.am-select');
      var reason = row.querySelector('.am-reason');
      if (!select.value) { setNote(row, 'err', 'Choose a model first.'); return; }
      send(row, select.value, reason ? reason.value.trim() : '', setBtn, "Couldn't set: ");
      return;
    }
    var clearBtn = ev.target.closest('.am-clear');
    if (clearBtn) {
      var row2 = clearBtn.closest('.am-row');
      var reason2 = row2.querySelector('.am-reason');
      send(row2, null, reason2 ? reason2.value.trim() : '', clearBtn, "Couldn't clear: ");
      return;
    }
    var projSetBtn = ev.target.closest('.am-proj-set');
    if (projSetBtn) {
      var row3 = projSetBtn.closest('.am-row');
      var projSelect = row3.querySelector('.am-proj-select');
      var modelSelect = row3.querySelector('.am-proj-model');
      var reason3 = row3.querySelector('.am-reason');
      if (!projSelect.value) { setNote(row3, 'err', 'Choose a project first.'); return; }
      if (!modelSelect.value) { setNote(row3, 'err', 'Choose a model first.'); return; }
      sendProject(row3, projSelect.value, modelSelect.value, reason3 ? reason3.value.trim() : '',
                 projSetBtn, "Couldn't set: ");
      return;
    }
    var projClearBtn = ev.target.closest('.am-proj-clear');
    if (projClearBtn) {
      var row4 = projClearBtn.closest('.am-row');
      var reason4 = row4.querySelector('.am-reason');
      sendProject(row4, projClearBtn.dataset.project, null, reason4 ? reason4.value.trim() : '',
                 projClearBtn, "Couldn't clear: ");
    }
  });
})();
"""

_CSS = r"""
.am-main { max-width: 900px; margin: 0 auto; padding: 32px 32px 120px; }
.am-title { font-size: 1.5em; font-weight: 700; letter-spacing: -.01em; margin: 0 0 6px; color: var(--ink); }
.am-intro { color: var(--ink-3); font-size: 13.5px; max-width: 640px; margin: 0 0 20px; }
.am-summary { color: var(--ink-2); font-size: 13.5px; margin: 0 0 12px; }
.am-list { border: 1px solid var(--line); border-radius: 10px; overflow: hidden; }
.am-row {
  padding: 11px 14px; border-bottom: 1px solid var(--line);
  font-size: 13px; background: var(--surface);
}
.am-row:last-child { border-bottom: none; }
.am-row-main {
  display: grid; grid-template-columns: 1fr 1fr 1.4fr; gap: 10px 14px; align-items: start;
}
.am-name { font-weight: 700; color: var(--ink); align-self: center; }
.am-model { font-family: var(--mono); color: var(--ink-2); align-self: center; }
.am-pills { display: flex; flex-wrap: wrap; gap: 6px; }
.pill-brand { background: var(--brand-wash); color: var(--brand-ink); }
.am-default-note, .am-meta { color: var(--ink-3); font-size: 12px; margin-top: 4px; }
.am-projects { grid-column: 1 / -1; margin-top: 10px; padding-top: 10px; border-top: 1px solid var(--line); }
.am-projects-label { font-size: 11px; font-weight: 700; color: var(--ink-3);
  text-transform: uppercase; letter-spacing: .03em; margin: 0 0 6px; }
.am-proj-row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; font-size: 12.5px;
  margin-left: 14px; margin-bottom: 4px; }
.am-proj-name { font-family: var(--mono); color: var(--ink-2); }
.am-proj-source { color: var(--ink-3); }
.am-proj-clear, .am-clear {
  font-family: var(--sans); font-size: 12px; font-weight: 600; color: var(--err);
  background: var(--err-wash); border: none; border-radius: 6px; padding: 5px 10px;
  cursor: pointer;
}
.am-edit { grid-column: 1 / -1; margin-top: 10px; }
.am-edit-summary { cursor: pointer; font-size: 12.5px; font-weight: 600; color: var(--brand-ink); }
.am-edit-line {
  display: flex; flex-wrap: wrap; gap: 10px; align-items: center;
  margin-top: 10px;
}
.am-edit-label { font-size: 12px; font-weight: 650; color: var(--ink-3); min-width: 92px; }
.am-select, .am-proj-select, .am-proj-model {
  font-family: var(--mono); font-size: 13px; color: var(--ink); background: var(--bg);
  border: 1px solid var(--line); border-radius: 7px; padding: 7px 9px; min-width: 220px;
}
.am-empty-note { color: var(--ink-3); font-size: 12.5px; margin: 2px 0 0 102px; }
.am-reason-label {
  display: block; font-size: 12px; font-weight: 600; color: var(--ink-3); margin-top: 12px;
}
.am-reason {
  display: block; margin-top: 4px; font-family: var(--sans); font-size: 13px; color: var(--ink);
  background: var(--bg); border: 1px solid var(--line); border-radius: 7px; padding: 7px 9px;
  min-width: 260px; max-width: 420px;
}
.am-set, .am-proj-set {
  font-family: var(--sans); font-size: 13px; font-weight: 600; color: var(--bg);
  background: var(--ink); border: none; border-radius: 7px; padding: 8px 16px; cursor: pointer;
}
.am-note { margin: 10px 0 0; font-size: 12.5px; }
.am-note.ok { color: var(--ok); }
.am-note.err { color: var(--err); }
@media (max-width: 640px) {
  .am-main { padding: 20px 16px 80px; }
  .am-row-main { grid-template-columns: 1fr; }
}
"""
