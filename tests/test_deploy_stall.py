"""Tests for deploy_stall.py (CQ·196, issue_01M71XY9RXSYKP0F7V09MSADFK).

`evaluate` is the pure core — a stall begin/end decision over one poll's
observation plus the in-process `Tracker` carried from prior polls — tested
directly across the two trigger shapes (stale `checked_at`, a persisting
`main_tip`/served-commit difference) and the one ending shape (a fresh check
with nothing outstanding). `read_state` and `poll_once` are impure (file +
Library IO) and tested through monkeypatched seams, same as deploy_watch.py.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import deploy_stall as ds_stall
import deploy_watch
import library_client


def _state(checked_at, main_tip, deployed_commit="dep0", last_refusal=None):
    return ds_stall.DeployState(checked_at=checked_at, main_tip=main_tip,
                                deployed_commit=deployed_commit, last_refusal=last_refusal)


_T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)


# --- evaluate: trigger 1 — a stale checked_at --------------------------------


def test_stale_checked_at_begins_a_stall_even_when_the_tip_already_matches():
    tracker = ds_stall.Tracker()
    now = _T0
    state = _state(checked_at=now - timedelta(minutes=31), main_tip="abc")
    assert ds_stall.evaluate(tracker, now, state, served_commit="abc") is True
    assert tracker.stalled_since == now


def test_a_checked_at_under_thirty_minutes_old_is_not_stale():
    tracker = ds_stall.Tracker()
    now = _T0
    state = _state(checked_at=now - timedelta(minutes=29), main_tip="abc")
    assert ds_stall.evaluate(tracker, now, state, served_commit="abc") is False
    assert tracker.stalled_since is None


# --- evaluate: trigger 2 — main_tip differing from the served commit --------


def test_a_differing_tip_under_thirty_minutes_is_not_yet_a_stall():
    tracker = ds_stall.Tracker()
    ds_stall.evaluate(tracker, _T0, _state(_T0, main_tip="def"), served_commit="abc")
    later = _T0 + timedelta(minutes=29)
    result = ds_stall.evaluate(tracker, later, _state(later, main_tip="def"), served_commit="abc")
    assert result is False
    assert tracker.stalled_since is None


def test_a_differing_tip_over_thirty_minutes_begins_a_stall():
    tracker = ds_stall.Tracker()
    ds_stall.evaluate(tracker, _T0, _state(_T0, main_tip="def"), served_commit="abc")
    later = _T0 + timedelta(minutes=31)
    result = ds_stall.evaluate(tracker, later, _state(later, main_tip="def"), served_commit="abc")
    assert result is True
    assert tracker.stalled_since == later


# --- one signal across many checks of one stall, and a second for a second --


def test_one_signal_across_many_checks_of_one_continuing_stall():
    tracker = ds_stall.Tracker()
    ds_stall.evaluate(tracker, _T0, _state(_T0, main_tip="def"), served_commit="abc")
    began = _T0 + timedelta(minutes=31)
    assert ds_stall.evaluate(tracker, began, _state(began, main_tip="def"),
                             served_commit="abc") is True
    for extra_minutes in (5, 30, 120):
        t = began + timedelta(minutes=extra_minutes)
        result = ds_stall.evaluate(tracker, t, _state(t, main_tip="def"), served_commit="abc")
        assert result is False, f"re-signalled {extra_minutes}m into the same stall"


def test_a_second_stall_after_the_first_ends_signals_again():
    tracker = ds_stall.Tracker()
    ds_stall.evaluate(tracker, _T0, _state(_T0, main_tip="def"), served_commit="abc")
    began = _T0 + timedelta(minutes=31)
    assert ds_stall.evaluate(tracker, began, _state(began, main_tip="def"),
                             served_commit="abc") is True

    # Ends: a fresh check where the served commit has caught up to main_tip.
    ended = began + timedelta(minutes=5)
    assert ds_stall.evaluate(tracker, ended, _state(ended, main_tip="abc"),
                             served_commit="abc") is False
    assert tracker.stalled_since is None

    # A later, independent divergence that again persists past the window.
    restart = ended + timedelta(minutes=1)
    ds_stall.evaluate(tracker, restart, _state(restart, main_tip="ghi"), served_commit="abc")
    began_again = restart + timedelta(minutes=31)
    assert ds_stall.evaluate(tracker, began_again, _state(began_again, main_tip="ghi"),
                             served_commit="abc") is True


def test_a_stale_check_does_not_end_a_stall_even_when_the_tip_already_matches():
    """Ending requires a FRESH check — recovering staleness alone, with the
    frozen tip happening to already equal the served commit, must not be
    read as the convergence that ends a stall."""
    tracker = ds_stall.Tracker()
    ds_stall.evaluate(tracker, _T0, _state(_T0, main_tip="def"), served_commit="abc")
    began = _T0 + timedelta(minutes=31)
    assert ds_stall.evaluate(tracker, began, _state(began, main_tip="def"),
                             served_commit="abc") is True

    # checked_at frozen at _T0 — far more than 30m stale relative to `later` —
    # even though main_tip now reads "abc", matching the served commit.
    later = began + timedelta(minutes=1)
    result = ds_stall.evaluate(tracker, later, _state(_T0, main_tip="abc"), served_commit="abc")
    assert result is False
    assert tracker.stalled_since is not None  # still flagged


# --- no state file means no check at all -------------------------------------


def test_no_state_file_is_a_complete_no_op():
    tracker = ds_stall.Tracker()
    assert ds_stall.evaluate(tracker, _T0, None, served_commit="abc") is False
    assert tracker.stalled_since is None
    assert tracker.divergence_since is None


def test_no_state_file_does_not_disturb_a_running_stall():
    tracker = ds_stall.Tracker()
    ds_stall.evaluate(tracker, _T0, _state(_T0, main_tip="def"), served_commit="abc")
    began = _T0 + timedelta(minutes=31)
    ds_stall.evaluate(tracker, began, _state(began, main_tip="def"), served_commit="abc")
    later = began + timedelta(minutes=5)
    assert ds_stall.evaluate(tracker, later, None, served_commit="abc") is False
    assert tracker.stalled_since == began  # untouched


# --- read_state ---------------------------------------------------------------


def test_read_state_is_none_when_the_file_does_not_exist(tmp_path, monkeypatch):
    monkeypatch.setattr(ds_stall, "STATE_FILE", tmp_path / "missing" / "state.json")
    assert ds_stall.read_state() is None


def test_read_state_parses_the_four_proposed_field_names(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({
        "checked_at": "2026-11-01T12:00:00Z",
        "main_tip": "abc123",
        "deployed_commit": "def456",
        "last_refusal": None,
    }))
    monkeypatch.setattr(ds_stall, "STATE_FILE", path)

    state = ds_stall.read_state()

    assert state.checked_at == datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
    assert state.main_tip == "abc123"
    assert state.deployed_commit == "def456"
    assert state.last_refusal is None


def test_read_state_parses_a_last_refusal(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({
        "checked_at": "2026-11-01T12:00:00Z",
        "main_tip": "abc123",
        "deployed_commit": "def456",
        "last_refusal": "diverged history",
    }))
    monkeypatch.setattr(ds_stall, "STATE_FILE", path)

    state = ds_stall.read_state()

    assert state.last_refusal == "diverged history"


# --- poll_once: the wiring between read_state/served-commit/evaluate/signal -


def test_poll_once_posts_a_deploy_stall_signal_when_a_stall_begins(monkeypatch):
    calls = []
    state = _state(_T0, main_tip="def", deployed_commit="x", last_refusal="diverged")
    monkeypatch.setattr(ds_stall, "read_state", lambda: state)
    monkeypatch.setattr(deploy_watch, "read_served_commit", lambda: "abc")
    monkeypatch.setattr(ds_stall, "evaluate", lambda tracker, now, st, served: True)
    monkeypatch.setattr(library_client, "create_signal",
                        lambda **kw: calls.append(kw) or ("sig_1", False, None))

    ds_stall.poll_once()

    assert len(calls) == 1
    kw = calls[0]
    assert kw["source"] == "orient"
    assert kw["kind"] == "deploy_stall"
    assert kw["product"] == "convivy-orient"
    assert kw["privacy_class"] == "internal"
    # the agent credential, never human_reserved (issue's own instruction)
    assert kw.get("acting_human") is None
    assert kw.get("human_reserved", False) is False
    assert kw["refs"]["main_tip"] == "def"
    assert kw["refs"]["served_commit"] == "abc"
    assert kw["refs"]["deployed_commit"] == "x"
    assert kw["refs"]["last_refusal"] == "diverged"


def test_poll_once_posts_nothing_when_evaluate_says_no_stall(monkeypatch):
    calls = []
    monkeypatch.setattr(ds_stall, "read_state", lambda: _state(_T0, main_tip="abc"))
    monkeypatch.setattr(deploy_watch, "read_served_commit", lambda: "abc")
    monkeypatch.setattr(ds_stall, "evaluate", lambda tracker, now, st, served: False)
    monkeypatch.setattr(library_client, "create_signal",
                        lambda **kw: calls.append(kw) or ("sig_1", False, None))

    ds_stall.poll_once()

    assert calls == []


def test_poll_once_with_no_state_file_posts_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(ds_stall, "STATE_FILE", tmp_path / "missing" / "state.json")
    monkeypatch.setattr(ds_stall, "_tracker", ds_stall.Tracker())
    calls = []
    monkeypatch.setattr(deploy_watch, "read_served_commit", lambda: "abc")
    monkeypatch.setattr(library_client, "create_signal",
                        lambda **kw: calls.append(kw) or ("sig_1", False, None))

    ds_stall.poll_once()

    assert calls == []


# --- freshness(): the health page's banner, shown and cleared ---------------


def test_freshness_is_clear_with_no_stall(monkeypatch):
    monkeypatch.setattr(ds_stall, "_tracker", ds_stall.Tracker())
    fresh = ds_stall.freshness()
    assert fresh.stalled is False


def test_freshness_reports_a_running_stall(monkeypatch):
    tracker = ds_stall.Tracker()
    tracker.stalled_since = _T0
    monkeypatch.setattr(ds_stall, "_tracker", tracker)

    fresh = ds_stall.freshness()

    assert fresh.stalled is True
    assert fresh.cadence == ds_stall._STALL_CADENCE
    assert fresh.text  # names when the stall began


def test_freshness_clears_once_the_tracker_s_stall_ends(monkeypatch):
    tracker = ds_stall.Tracker()
    tracker.stalled_since = _T0
    monkeypatch.setattr(ds_stall, "_tracker", tracker)
    assert ds_stall.freshness().stalled is True

    tracker.stalled_since = None
    assert ds_stall.freshness().stalled is False
