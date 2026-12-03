"""/engineering/agents (agent_model_build.py) — CQ·158, library/specs/
operator-model-settings-at-checkout §2-3.

Covers:
- only an agent on BOTH the catalog (`roster_build.load_agents`) and the
  Library's own roster (`library_client.list_roster`) gets a row;
- the three sources a row can show: an agent-wide Library setting, the
  catalog document's own model (definition default), or neither (unresolved);
- the set/clear control renders only when `can_manage=True`, server-side,
  never merely hidden — the same markup a non-administrator's response
  simply does not carry;
- values from the Library are HTML-escaped;
- Fable is not filtered out of the model picker (the Library's own refusal
  is the rule, not a client-side filter);
- CQ·159: a project setting is listed under its agent for every viewer,
  with its maker shown to an administrator only, and the "Set for a
  project" control and each project's own Clear render for an
  administrator alone.
"""
from __future__ import annotations

import datetime as dt
import json
import shutil
import subprocess

import pytest

import agent_model_build as B
import crew_registry
import library_client
import model_catalog
import roster_build


def _catalog(**agents):
    """`roster_build.load_agents()`'s own shape: {slug: {title, desc, model}}."""
    out = {}
    for slug, model in agents.items():
        out[slug] = {"slug": slug, "title": slug.title(), "desc": f"{slug} does the work.",
                    "model": model}
    return out


def _setting(agent="coder", model="claude-sonnet-5", acting_human="operator@example.com",
            reason=None, set_at=dt.datetime(2026, 11, 20, 18, 0, 0),
            scope="everywhere", project=None):
    return library_client.ModelSetting(
        agent=agent, scope=scope, project=project, model=model, reason=reason,
        acting_human=acting_human, set_by_client="convivy-orient", set_at=set_at)


# A viewer scoped to project alpha alone, which every project setting in
# these tests names unless a test says otherwise.
_ALPHA = frozenset({"alpha"})


@pytest.fixture
def stubbed(monkeypatch):
    """Isolate `live_html` from both of its Library reads, each settable per
    test — the seam this builder actually reads through, matching
    `test_roster_build.py`'s own `_set_projects` helper."""
    state = {"catalog": {}, "roster_names": set(), "settings": []}
    monkeypatch.setattr(roster_build, "load_agents", lambda: state["catalog"])
    monkeypatch.setattr(
        library_client, "list_roster",
        lambda: [library_client.RosterEntry(name=n, source_doc=None) for n in state["roster_names"]])
    monkeypatch.setattr(
        library_client, "list_model_settings",
        lambda **kw: list(state["settings"]))
    return state


def test_only_agents_on_both_lists_get_a_row(stubbed):
    stubbed["catalog"] = _catalog(coder="claude-sonnet-5", scout=None)
    stubbed["roster_names"] = {"coder"}  # scout has a document but no roster row
    html = B.live_html(can_manage=False, scope=_ALPHA)
    assert 'data-agent="coder"' in html
    assert 'data-agent="scout"' not in html


def test_a_setting_shows_a_global_administrator_who_set_it_and_when(stubbed, monkeypatch):
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    stubbed["settings"] = [_setting(agent="coder", model="claude-opus-5-5",
                                    acting_human="operator@example.com")]
    monkeypatch.setattr(model_catalog, "load", lambda: [
        model_catalog.Model(model="claude-opus-5-5", alias="opus", provider="anthropic")])
    html = B.live_html(can_manage=True, scope=_ALPHA)
    assert "claude-opus-5-5" in html
    assert "set by operator@example.com at 2026-11-20 11:00 MST" in html


def test_a_setting_shows_any_other_viewer_only_when(stubbed):
    """Orient's credential receives `acting_human`; a viewer who is not a
    global administrator still never sees it, matching the Library's own
    rule for a caller without `agent.model`."""
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    stubbed["settings"] = [_setting(agent="coder", model="claude-opus-5-5",
                                    acting_human="operator@example.com")]
    html = B.live_html(can_manage=False, scope=_ALPHA)
    assert "claude-opus-5-5" in html
    assert "set at 2026-11-20 11:00 MST" in html
    assert "operator@example.com" not in html


def test_a_setting_with_its_maker_withheld_shows_only_when(stubbed):
    """`GET /model-settings` serves `acting_human: null` to a caller without
    `agent.model` (library-protocol §6.2)."""
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    stubbed["settings"] = [_setting(agent="coder", model="claude-opus-5-5", acting_human=None)]
    html = B.live_html(can_manage=False, scope=_ALPHA)
    assert "set at 2026-11-20 11:00 MST" in html
    assert "set by" not in html
    assert "None" not in html


def test_no_setting_falls_back_to_the_definition_default(stubbed):
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    html = B.live_html(can_manage=False, scope=_ALPHA)
    assert "claude-sonnet-4-6" in html
    assert '<span class="pill">default</span>' in html


def test_neither_a_setting_nor_a_definition_model_is_unresolved(stubbed):
    stubbed["catalog"] = _catalog(coder=None)
    stubbed["roster_names"] = {"coder"}
    html = B.live_html(can_manage=False, scope=_ALPHA)
    assert '<span class="pill">unresolved</span>' in html


def test_an_agent_wide_setting_pills_agent_wide_and_shows_the_default(stubbed, monkeypatch):
    """An overridden model still names its definition default (CQ·218 point
    1), labelled with its alias when the catalog has one (point 6)."""
    stubbed["catalog"] = _catalog(coder="sonnet")
    stubbed["roster_names"] = {"coder"}
    stubbed["settings"] = [_setting(agent="coder", model="claude-opus-5-5")]
    monkeypatch.setattr(model_catalog, "load", lambda: [
        model_catalog.Model(model="claude-sonnet-5", alias="sonnet", provider="anthropic"),
        model_catalog.Model(model="claude-opus-5-5", alias="opus", provider="anthropic")])
    html = B.live_html(can_manage=False, scope=_ALPHA)
    assert '<span class="pill pill-brand">agent-wide</span>' in html
    assert "default: sonnet — claude-sonnet-5" in html


def test_project_settings_alone_pill_n_projects(stubbed):
    """No agent-wide setting, but a project setting on file: the row pills
    "N projects" rather than "default" or "unresolved" (CQ·218 point 1)."""
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    stubbed["settings"] = [_setting(agent="coder", scope="project", project="alpha",
                                    model="claude-opus-5-5")]
    html = B.live_html(can_manage=False, scope=_ALPHA)
    assert '<span class="pill pill-brand">1 project</span>' in html
    assert '<span class="pill">default</span>' not in html


def test_both_agent_wide_and_project_settings_pill_both(stubbed):
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    stubbed["settings"] = [
        _setting(agent="coder", scope="everywhere", model="claude-sonnet-4-6"),
        _setting(agent="coder", scope="project", project="alpha", model="claude-opus-5-5"),
    ]
    html = B.live_html(can_manage=False, scope=_ALPHA)
    assert '<span class="pill pill-brand">agent-wide</span>' in html
    assert '<span class="pill pill-brand">1 project</span>' in html


def test_the_summary_line_counts_agent_wide_and_project_settings(stubbed):
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6", scout="claude-sonnet-4-6",
                                  writer="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder", "scout", "writer"}
    stubbed["settings"] = [
        _setting(agent="coder", scope="everywhere", model="claude-opus-5-5"),
        _setting(agent="scout", scope="project", project="alpha", model="claude-opus-5-5"),
    ]
    html = B.live_html(can_manage=False, scope=_ALPHA)
    assert '<p class="am-summary">1 of 3 run on an agent-wide setting; 1 have project settings.</p>' in html


def test_control_renders_only_for_a_global_administrator(stubbed, monkeypatch):
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    monkeypatch.setattr(model_catalog, "load", lambda: [
        model_catalog.Model(model="claude-opus-5-5", alias="opus", provider="anthropic")])

    viewer_html = B.live_html(can_manage=False, scope=_ALPHA)
    assert '<select class="am-select"' not in viewer_html
    assert 'class="btn am-set"' not in viewer_html
    assert "Only a global administrator" in viewer_html

    admin_html = B.live_html(can_manage=True, scope=_ALPHA)
    assert '<select class="am-select"' in admin_html
    assert 'class="btn am-set"' in admin_html


def test_the_controls_details_renders_only_for_a_global_administrator(stubbed, monkeypatch):
    """A closed row stays one line until an administrator opens its
    `<details>` (CQ·218 point 1); a viewer, who gets no control at all, gets
    no `<details>` either."""
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    monkeypatch.setattr(model_catalog, "load", lambda: [
        model_catalog.Model(model="claude-opus-5-5", alias="opus", provider="anthropic")])

    viewer_html = B.live_html(can_manage=False, scope=_ALPHA)
    assert "<details" not in viewer_html

    admin_html = B.live_html(can_manage=True, scope=_ALPHA)
    assert '<details class="am-edit"><summary class="am-edit-summary">Change…</summary>' in admin_html


def test_the_two_control_lines_are_labelled_by_scope(stubbed, monkeypatch):
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    monkeypatch.setattr(model_catalog, "load", lambda: [
        model_catalog.Model(model="claude-opus-5-5", alias="opus", provider="anthropic")])
    monkeypatch.setattr(crew_registry, "units", lambda: {"alpha": {}})
    html = B.live_html(can_manage=True, scope=_ALPHA)
    assert '<span class="am-edit-label">Every project:</span>' in html
    assert '<span class="am-edit-label">One project:</span>' in html
    assert 'aria-label="Model for Coder, every project"' in html
    assert 'aria-label="Project for Coder"' in html
    assert 'aria-label="Model for Coder, one project"' in html


def test_the_reason_field_is_labelled_and_shared(stubbed, monkeypatch):
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    monkeypatch.setattr(model_catalog, "load", lambda: [
        model_catalog.Model(model="claude-opus-5-5", alias="opus", provider="anthropic")])
    html = B.live_html(can_manage=True, scope=_ALPHA)
    assert ('<label class="am-reason-label">Reason (recorded with whichever change you make)'
           '<input type="text" class="am-reason"') in html


def test_a_clear_button_renders_only_when_a_setting_exists(stubbed, monkeypatch):
    monkeypatch.setattr(model_catalog, "load", lambda: [
        model_catalog.Model(model="claude-opus-5-5", alias="opus", provider="anthropic")])
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6", scout="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder", "scout"}
    stubbed["settings"] = [_setting(agent="coder")]
    html = B.live_html(can_manage=True, scope=_ALPHA)
    list_html = html.split('id="amList"')[1].split('</main>')[0]
    coder_section = list_html.split('data-agent="coder"')[1].split('data-agent="scout"')[0]
    scout_section = list_html.split('data-agent="scout"')[1]
    assert 'class="btn am-clear"' in coder_section
    assert 'class="btn am-clear"' not in scout_section


def test_project_settings_render_under_their_agent(stubbed):
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6", scout="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder", "scout"}
    stubbed["settings"] = [
        _setting(agent="coder", scope="everywhere", model="claude-sonnet-4-6"),
        _setting(agent="coder", scope="project", project="alpha", model="claude-opus-5-5"),
    ]
    html = B.live_html(can_manage=False, scope=_ALPHA)
    list_html = html.split('id="amList"')[1].split('</main>')[0]
    coder_section = list_html.split('data-agent="coder"')[1].split('data-agent="scout"')[0]
    scout_section = list_html.split('data-agent="scout"')[1]
    assert "alpha: claude-opus-5-5" in coder_section
    assert "alpha: claude-opus-5-5" not in scout_section


def test_a_project_settings_maker_is_shown_to_an_administrator_only(stubbed, monkeypatch):
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    stubbed["settings"] = [
        _setting(agent="coder", scope="project", project="alpha", model="claude-opus-5-5",
                acting_human="operator@example.com"),
    ]
    monkeypatch.setattr(model_catalog, "load", lambda: [
        model_catalog.Model(model="claude-opus-5-5", alias="opus", provider="anthropic")])

    viewer_html = B.live_html(can_manage=False, scope=_ALPHA)
    assert "alpha: claude-opus-5-5" in viewer_html
    assert "set at 2026-11-20 11:00 MST" in viewer_html
    assert "operator@example.com" not in viewer_html

    admin_html = B.live_html(can_manage=True, scope=_ALPHA)
    assert "set by operator@example.com at 2026-11-20 11:00 MST" in admin_html


def test_an_agent_wide_reason_is_shown_to_an_administrator_only(stubbed, monkeypatch):
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    stubbed["settings"] = [_setting(agent="coder", model="claude-opus-5-5",
                                    reason="cheaper for this crew")]
    monkeypatch.setattr(model_catalog, "load", lambda: [
        model_catalog.Model(model="claude-opus-5-5", alias="opus", provider="anthropic")])

    viewer_html = B.live_html(can_manage=False, scope=_ALPHA)
    assert "cheaper for this crew" not in viewer_html

    admin_html = B.live_html(can_manage=True, scope=_ALPHA)
    assert "set by operator@example.com at 2026-11-20 11:00 MST — reason: cheaper for this crew" in admin_html


def test_a_project_settings_reason_is_shown_to_an_administrator_only(stubbed, monkeypatch):
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    stubbed["settings"] = [_setting(agent="coder", scope="project", project="alpha",
                                    model="claude-opus-5-5", reason="cheaper for alpha")]
    monkeypatch.setattr(model_catalog, "load", lambda: [
        model_catalog.Model(model="claude-opus-5-5", alias="opus", provider="anthropic")])

    viewer_html = B.live_html(can_manage=False, scope=_ALPHA)
    assert "cheaper for alpha" not in viewer_html

    admin_html = B.live_html(can_manage=True, scope=_ALPHA)
    assert "set by operator@example.com at 2026-11-20 11:00 MST — reason: cheaper for alpha" in admin_html


def test_project_controls_appear_for_an_administrator_only(stubbed, monkeypatch):
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    monkeypatch.setattr(model_catalog, "load", lambda: [
        model_catalog.Model(model="claude-opus-5-5", alias="opus", provider="anthropic")])
    monkeypatch.setattr(crew_registry, "units", lambda: {"alpha": {}, "beta": {}})

    viewer_html = B.live_html(can_manage=False, scope=_ALPHA)
    assert '<select class="am-proj-select"' not in viewer_html
    assert 'class="btn am-proj-set"' not in viewer_html

    admin_html = B.live_html(can_manage=True, scope=_ALPHA)
    assert '<select class="am-proj-select"' in admin_html
    assert '<option value="alpha">alpha</option>' in admin_html
    assert '<option value="beta">beta</option>' in admin_html
    assert 'class="btn am-proj-set"' in admin_html


def test_a_project_clear_button_renders_for_an_administrator_only(stubbed, monkeypatch):
    monkeypatch.setattr(model_catalog, "load", lambda: [
        model_catalog.Model(model="claude-opus-5-5", alias="opus", provider="anthropic")])
    monkeypatch.setattr(crew_registry, "units", lambda: {"alpha": {}, "beta": {}})
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    stubbed["settings"] = [_setting(agent="coder", scope="project", project="alpha")]

    viewer_html = B.live_html(can_manage=False, scope=_ALPHA)
    assert "alpha:" in viewer_html
    assert 'class="btn am-proj-clear"' not in viewer_html

    admin_html = B.live_html(can_manage=True, scope=_ALPHA)
    assert 'class="btn am-proj-clear" data-project="alpha"' in admin_html


def test_the_project_registry_being_unreadable_shows_one_error_state(stubbed, monkeypatch):
    """One `ds.error_state` above the list names the outage (CQ·218 point
    4); no per-row note repeats it, and the row's own Clear (needing no
    list) is unaffected."""
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    stubbed["settings"] = [_setting(agent="coder")]
    monkeypatch.setattr(model_catalog, "load", lambda: [
        model_catalog.Model(model="claude-opus-5-5", alias="opus", provider="anthropic")])

    def raise_unavailable():
        raise crew_registry.RegistryUnavailable("down")

    monkeypatch.setattr(crew_registry, "units", raise_unavailable)
    html = B.live_html(can_manage=True, scope=_ALPHA)
    assert html.count('class="error-state"') == 1
    assert "the project registry" in html
    assert '<select class="am-proj-select"' not in html
    assert 'class="btn am-clear"' in html


def test_no_project_in_the_registry_is_not_an_outage(stubbed, monkeypatch):
    """An empty, readable registry is a legitimate state, not an outage —
    it gets its own small note, never the error banner."""
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    monkeypatch.setattr(model_catalog, "load", lambda: [
        model_catalog.Model(model="claude-opus-5-5", alias="opus", provider="anthropic")])
    monkeypatch.setattr(crew_registry, "units", lambda: {})
    html = B.live_html(can_manage=True, scope=_ALPHA)
    assert 'class="error-state"' not in html
    assert '<p class="am-empty-note">No project is in the registry.</p>' in html


def test_project_setting_values_are_escaped(stubbed, monkeypatch):
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    stubbed["settings"] = [_setting(agent="coder", scope="project", project="alpha",
                                    acting_human='<script>alert(1)</script>')]
    monkeypatch.setattr(model_catalog, "load", lambda: [
        model_catalog.Model(model="claude-opus-5-5", alias="opus", provider="anthropic")])
    html = B.live_html(can_manage=True, scope=_ALPHA)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_fable_is_not_filtered_from_the_model_picker(stubbed, monkeypatch):
    """The Library's own refusal (`fable_default_refused`) is the rule — this
    page must not duplicate it client-side by omitting Fable from the
    picker."""
    monkeypatch.setattr(model_catalog, "load", lambda: [
        model_catalog.Model(model="claude-fable-5-2", alias="fable", provider="anthropic"),
        model_catalog.Model(model="claude-opus-5-5", alias="opus", provider="anthropic"),
    ])
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    html = B.live_html(can_manage=True, scope=_ALPHA)
    assert "claude-fable-5-2" in html


def test_values_from_the_library_are_escaped(stubbed, monkeypatch):
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    stubbed["settings"] = [_setting(agent="coder", acting_human='<script>alert(1)</script>')]
    monkeypatch.setattr(model_catalog, "load", lambda: [
        model_catalog.Model(model="claude-opus-5-5", alias="opus", provider="anthropic")])
    # A global administrator's render, the only one that shows `acting_human`.
    html = B.live_html(can_manage=True, scope=_ALPHA)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_an_unavailable_model_list_shows_one_error_state_and_keeps_clear(stubbed, monkeypatch):
    """One `ds.error_state` above the list names the outage (CQ·218 point
    4), not a note on every row; the Clear button, which needs no list,
    still renders for a row with a setting on file."""
    monkeypatch.setattr(model_catalog, "load", lambda: None)
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6", scout="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder", "scout"}
    stubbed["settings"] = [_setting(agent="coder")]
    html = B.live_html(can_manage=True, scope=_ALPHA)
    assert html.count('class="error-state"') == 1
    assert "the model list" in html
    assert '<select class="am-select"' not in html
    assert 'class="am-unavailable"' not in html
    assert 'class="btn am-clear"' in html


def test_an_alias_is_rendered_as_alias_and_id(stubbed, monkeypatch):
    """A definition's `model:` field holds an alias (`sonnet`), not the id
    it resolves to — rendered as "alias — id" (CQ·218 point 6), the way the
    picker already labels its own options."""
    stubbed["catalog"] = _catalog(coder="sonnet")
    stubbed["roster_names"] = {"coder"}
    monkeypatch.setattr(model_catalog, "load", lambda: [
        model_catalog.Model(model="claude-sonnet-5", alias="sonnet", provider="anthropic")])
    html = B.live_html(can_manage=False, scope=_ALPHA)
    assert "sonnet — claude-sonnet-5" in html


def test_no_visible_agent_renders_the_empty_state(stubbed):
    html = B.live_html(can_manage=False, scope=_ALPHA)
    assert "empty-state" in html


def test_the_nav_highlights_agents(stubbed):
    import design_system as ds
    html = ds.nav_component("/engineering/agents", "full")
    assert 'href="/engineering/agents" aria-current="page"' in html


def _run_page_js(button: str, reason: str, *, project: str = "alpha",
                 model: str = "claude-opus-5-5", fetch_ok: bool = True,
                 fetch_status: int = 200, fetch_error: str | None = None,
                 ) -> tuple[str, dict, str]:
    """Run the page's real script in node with a stub DOM, click the row's
    `button` (`am-set`, `am-clear`, or CQ·159's `am-proj-set`/
    `am-proj-clear`) with `reason` typed in the row's shared reason field,
    `project` chosen in the project select (and carried on the
    `am-proj-clear` stub button's own `dataset.project`, matching the real
    button's `data-project`) and `model` chosen in the project model select,
    and return the URL and JSON body it posted plus the `.am-note` text the
    script ends up setting. The harness follows
    `test_policy_build._run_write_js`.

    `fetch_ok`/`fetch_status`/`fetch_error` (CQ·218 point 7) let a caller
    make the stubbed `fetch` resolve to a refusal — `ok: false`, the given
    `status`, and a body carrying `{error: fetch_error}` when given, `{}`
    (no `error` field) otherwise — to exercise the "Couldn't set: "/
    "Couldn't clear: " prefix and the "HTTP <status>" fallback."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available to exercise the agents page JS")
    fetch_body = {} if fetch_error is None else {"error": fetch_error}
    stub = """
const posted = [];
const note = { className: "", textContent: "", hidden: true };
const fields = {
  ".am-select": { value: "claude-opus-5-5" },
  ".am-proj-select": { value: __PROJECT__ },
  ".am-proj-model": { value: __MODEL__ },
  ".am-reason": { value: __REASON__ },
  ".am-note": note,
};
const row = { dataset: { agent: "coder" }, querySelector(sel) { return fields[sel] || null; } };
function button(cls, dataset) {
  return { disabled: false, dataset: dataset || {},
          closest(sel) { return sel === "." + cls ? this : (sel === ".am-row" ? row : null); } };
}
const btns = {
  "am-set": button("am-set"), "am-clear": button("am-clear"),
  "am-proj-set": button("am-proj-set"),
  "am-proj-clear": button("am-proj-clear", { project: __PROJECT__ }),
};
const list = { _h: null, addEventListener(ev, h) { this._h = h; } };
global.document = { getElementById(id) { return id === "amList" ? list : null; } };
global.location = { reload() {} };
global.fetch = function(url, opts) {
  posted.push({ url: url, body: JSON.parse(opts.body) });
  return Promise.resolve({
    ok: __FETCH_OK__, status: __FETCH_STATUS__,
    json: () => Promise.resolve(__FETCH_BODY__),
  });
};
""".replace("__REASON__", json.dumps(reason)) \
   .replace("__PROJECT__", json.dumps(project)) \
   .replace("__MODEL__", json.dumps(model)) \
   .replace("__FETCH_OK__", json.dumps(fetch_ok)) \
   .replace("__FETCH_STATUS__", json.dumps(fetch_status)) \
   .replace("__FETCH_BODY__", json.dumps(fetch_body))
    driver = """
const target = btns[__BUTTON__];
list._h({ target: { closest(sel) { return target.closest(sel) === target ? target : null; } } });
setTimeout(() => console.log(JSON.stringify({
  url: posted[0] && posted[0].url, body: posted[0] && posted[0].body,
  note: note.textContent,
})), 0);
""".replace("__BUTTON__", json.dumps(button))
    full = f"'use strict';\n{stub}\n{B._JS}\n{driver}"
    r = subprocess.run([node, "-e", full], capture_output=True, text=True, timeout=10)
    assert r.returncode == 0, r.stderr
    sent = json.loads(r.stdout.strip().splitlines()[-1])
    return sent["url"], sent["body"], sent["note"]


def test_the_set_button_posts_the_chosen_model_and_the_typed_reason():
    url, body, _ = _run_page_js("am-set", "  cheaper for this crew  ")
    assert url == "/api/agents/coder/model"
    assert body == {"model": "claude-opus-5-5", "reason": "cheaper for this crew"}


def test_the_clear_button_posts_the_typed_reason():
    """The contract records a clear's reason (library-protocol §6.2), so the
    reason the administrator typed must travel with a clear too."""
    url, body, _ = _run_page_js("am-clear", "back to the definition's model")
    assert url == "/api/agents/coder/model"
    assert body == {"model": None, "reason": "back to the definition's model"}


def test_a_clear_with_no_reason_sends_null():
    _, body, _ = _run_page_js("am-clear", "   ")
    assert body == {"model": None, "reason": None}


def test_the_project_set_button_posts_the_chosen_project_model_and_reason():
    url, body, _ = _run_page_js("am-proj-set", "  cheaper for alpha  ",
                                project="alpha", model="claude-opus-5-5")
    assert url == "/api/agents/coder/model"
    assert body == {"model": "claude-opus-5-5", "reason": "cheaper for alpha", "project": "alpha"}


def test_the_project_clear_button_posts_the_clicked_rows_project_and_the_typed_reason():
    """The Clear next to a project setting's own listing clears THAT
    project, carried on the button's own `data-project` rather than a
    select — the reason field is the row's shared one."""
    url, body, _ = _run_page_js("am-proj-clear", "back to the agent-wide setting", project="beta")
    assert url == "/api/agents/coder/model"
    assert body == {"model": None, "reason": "back to the agent-wide setting", "project": "beta"}


def test_a_project_clear_with_no_reason_sends_null():
    _, body, _ = _run_page_js("am-proj-clear", "   ", project="alpha")
    assert body == {"model": None, "reason": None, "project": "alpha"}


def test_a_set_refusal_is_prefixed_with_couldnt_set():
    _, _, note = _run_page_js("am-set", "", fetch_ok=False, fetch_status=403,
                              fetch_error="Fable is not an allowed default.")
    assert note == "Couldn't set: Fable is not an allowed default."


def test_a_clear_refusal_is_prefixed_with_couldnt_clear():
    _, _, note = _run_page_js("am-clear", "", fetch_ok=False, fetch_status=403,
                              fetch_error="not a global administrator")
    assert note == "Couldn't clear: not a global administrator"


def test_a_project_set_refusal_is_prefixed_with_couldnt_set():
    _, _, note = _run_page_js("am-proj-set", "", fetch_ok=False, fetch_status=404,
                              fetch_error="no such project")
    assert note == "Couldn't set: no such project"


def test_a_project_clear_refusal_is_prefixed_with_couldnt_clear():
    _, _, note = _run_page_js("am-proj-clear", "", fetch_ok=False, fetch_status=409,
                              fetch_error="another holder")
    assert note == "Couldn't clear: another holder"


def test_a_refusal_with_no_error_body_falls_back_to_http_status():
    """`policy_build`'s own write scripts fall back to "HTTP <status>",
    never the generic "HTTP error" this page used to send (CQ·218 point
    7)."""
    _, _, note = _run_page_js("am-set", "", fetch_ok=False, fetch_status=500)
    assert note == "Couldn't set: HTTP 500"


def test_a_project_setting_outside_the_viewers_scope_is_not_listed(stubbed, monkeypatch):
    """Orient reads every project's settings under its own credential, so the
    page must drop a project the viewer's scope does not reach: a row naming
    it would disclose that the project exists."""
    monkeypatch.setattr(B.crew_registry, "covers_every_project", lambda scope: False)
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    stubbed["settings"] = [
        _setting(agent="coder", scope="project", project="alpha", model="claude-opus-5-5"),
        _setting(agent="coder", scope="project", project="hidden-product", model="claude-opus-5-5"),
    ]
    html = B.live_html(can_manage=False, scope=frozenset({"alpha"}))
    assert "alpha: claude-opus-5-5" in html
    assert "hidden-product" not in html


def test_a_whole_fleet_viewer_sees_every_project_setting(stubbed, monkeypatch):
    monkeypatch.setattr(B.crew_registry, "covers_every_project", lambda scope: True)
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    stubbed["settings"] = [
        _setting(agent="coder", scope="project", project="hidden-product", model="claude-opus-5-5"),
    ]
    html = B.live_html(can_manage=False, scope=frozenset({"alpha"}))
    assert "hidden-product: claude-opus-5-5" in html


def test_no_scope_lists_no_project_setting(stubbed, monkeypatch):
    monkeypatch.setattr(B.crew_registry, "covers_every_project", lambda scope: False)
    stubbed["catalog"] = _catalog(coder="claude-sonnet-4-6")
    stubbed["roster_names"] = {"coder"}
    stubbed["settings"] = [
        _setting(agent="coder", scope="project", project="alpha", model="claude-opus-5-5"),
    ]
    assert "alpha: claude-opus-5-5" not in B.live_html(can_manage=False)
