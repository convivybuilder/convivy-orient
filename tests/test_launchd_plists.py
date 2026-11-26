"""launchd/*.plist must be well-formed XML (issue_01M08YADC32YYE5S0K2N033AES).

`plistlib` is stricter than `launchctl`, which tolerated a bare `--` inside an
XML comment in one of the capture plists for who knows how long — nothing
caught it until someone tried to parse the file rather than load it.
This is exactly the kind of defect a parser catches for free and a reader
does not, so it is pinned here rather than left to be found again by hand.
"""
from __future__ import annotations

import plistlib
from pathlib import Path

import pytest

LAUNCHD_DIR = Path(__file__).resolve().parent.parent / "launchd"


def _plists():
    return sorted(LAUNCHD_DIR.glob("*.plist"))


def test_launchd_dir_is_not_empty():
    assert _plists(), f"no .plist files found in {LAUNCHD_DIR} — the glob is looking in the wrong place"


@pytest.mark.parametrize("path", _plists(), ids=lambda p: p.name)
def test_plist_is_well_formed(path):
    with path.open("rb") as f:
        plistlib.load(f)  # raises on malformed XML; the assertion is that it doesn't


# --- the repo copy must describe what is actually deployed ---------------------
#
# The other half of issue_01M08YADC32YYE5S0K2N033AES: a vault_plane capture
# job's deployed plist must pin VAULTS_ON_LIBRARY=1, and a repo copy that
# silently drifted to carry no such key would roll the write cutover back if
# ever reinstalled. com.convivy.orient-market-digest.plist retired with
# /market (the operator, 2026-08-26); com.convivy.orient-deploy-watch.plist,
# the last such job, retired 2026-11-18 (CQ·203). No plist in this repo runs
# a vault_plane capture job today, so there is nothing left to parametrize
# this check over.


# --- ADR-0059 deploy-area cutover (bin/install-orient) -----------------------
#
# Of the jobs bin/install-orient installs, all three move their
# Program/WorkingDirectory to the deploy area it stages (`_CUTOVER_JOBS`
# below). com.convivy.kb-observability.plist left this set when /kb moved
# onto the Library's own kb-eval-report/kb-telemetry-post jobs (CQ·184);
# com.convivy.orient-deploy-watch.plist left it, plist and all, when the
# deploy watcher retired 2026-11-18 (CQ·203).
DEPLOY_DIR = "__HOME__/.local/deploy/convivy-orient"
PRIMARY_CHECKOUT = "__HOME__/Convivy/convivy-orient"

_CUTOVER_JOBS = {
    "com.convivy.orient.plist",
    "com.convivy.orient-dashboard.plist",
    "com.convivy.code-health.plist",
}


@pytest.mark.parametrize("name", sorted(_CUTOVER_JOBS))
def test_cutover_job_points_at_the_deploy_area_not_the_checkout(name):
    path = LAUNCHD_DIR / name
    with path.open("rb") as f:
        plist = plistlib.load(f)

    working_dir = plist.get("WorkingDirectory", "")
    assert working_dir == DEPLOY_DIR, (
        f"{name}'s WorkingDirectory is {working_dir!r}, not the deploy area — "
        f"ADR-0059 rule 1")

    program_args = plist.get("ProgramArguments", [])
    joined = " ".join(program_args)
    assert PRIMARY_CHECKOUT not in joined, (
        f"{name}'s ProgramArguments still names the development checkout: {program_args!r}")
    assert DEPLOY_DIR in joined, (
        f"{name}'s ProgramArguments never names the deploy area: {program_args!r}")


# com.convivy.orient itself execs /bin/sh serve.sh, not the venv directly —
# serve.sh resolves its own PY from $DIR/.venv/bin/python internally (asserted
# in test_serve_check.py), so it is excluded from the direct-interpreter check
# below rather than given a special-cased assertion here.
_DIRECT_INTERPRETER_JOBS = _CUTOVER_JOBS - {"com.convivy.orient.plist"}


@pytest.mark.parametrize("name", sorted(_DIRECT_INTERPRETER_JOBS))
def test_cutover_job_runs_the_deploy_areas_own_venv_not_the_shared_one(name):
    """rule 4: the interpreter travels with the code. No cutover job may exec
    the machine-wide ~/.local/venv-orient (three jobs did) or the bare system
    interpreter (three others did, a live divergence this migration closes)."""
    path = LAUNCHD_DIR / name
    with path.open("rb") as f:
        plist = plistlib.load(f)

    interpreter = plist.get("ProgramArguments", [""])[0]
    assert interpreter == f"{DEPLOY_DIR}/.venv/bin/python", (
        f"{name} execs {interpreter!r}, not the deploy area's own venv")


def test_orient_plist_execs_serve_sh_in_the_deploy_area():
    path = LAUNCHD_DIR / "com.convivy.orient.plist"
    with path.open("rb") as f:
        plist = plistlib.load(f)
    program_args = plist.get("ProgramArguments", [])
    assert program_args == ["/bin/sh", f"{DEPLOY_DIR}/serve.sh"]


@pytest.mark.parametrize("name", sorted(_CUTOVER_JOBS))
def test_cutover_job_pins_config_and_state_root_to_the_primary_checkout(name):
    """rule 3: config/credentials and state/output stay in the primary
    checkout, explicitly pinned rather than left to paths.py's default — a
    process running from the deploy area with these unset would default both
    roots to the deploy area itself, exactly the leak rule 3 forbids."""
    path = LAUNCHD_DIR / name
    with path.open("rb") as f:
        plist = plistlib.load(f)
    env = plist.get("EnvironmentVariables", {})
    assert env.get("ORIENT_CONFIG_ROOT") == PRIMARY_CHECKOUT, (
        f"{name} does not pin ORIENT_CONFIG_ROOT to the primary checkout")
    assert env.get("ORIENT_STATE_ROOT") == PRIMARY_CHECKOUT, (
        f"{name} does not pin ORIENT_STATE_ROOT to the primary checkout")
