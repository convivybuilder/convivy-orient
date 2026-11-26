"""Unit tests for machine_sample.py — the best-effort machine-state sample
`library_client` writes on a Library-call timeout
(issue_01M2KW4H2CTXXXM2JKWB6NZG09).
"""
from __future__ import annotations

import datetime as dt
import subprocess


import machine_sample

# --- subprocess-sourced fields degrade independently ------------------------


def test_swap_used_parses_sysctl_output(monkeypatch):
    def fake_run(cmd, **kw):
        return subprocess.CompletedProcess(
            cmd, 0, stdout="vm.swapusage: total = 2048.00M  used = 898.38M  "
                            "free = 1149.62M  (encrypted)\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert machine_sample._swap_used() == "898.38M"


def test_swap_used_is_unavailable_when_the_subprocess_fails(monkeypatch):
    def fake_run(cmd, **kw):
        raise FileNotFoundError("no sysctl")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert machine_sample._swap_used() == "unavailable"


def test_swap_used_is_unavailable_when_the_subprocess_times_out(monkeypatch):
    def fake_run(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert machine_sample._swap_used() == "unavailable"


def test_swap_used_is_unavailable_on_unparsable_output(monkeypatch):
    def fake_run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, stdout="garbage\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert machine_sample._swap_used() == "unavailable"


def test_free_pages_parses_vm_stat_output(monkeypatch):
    def fake_run(cmd, **kw):
        return subprocess.CompletedProcess(
            cmd, 0, stdout="Mach Virtual Memory Statistics: (page size of "
                            "16384 bytes)\nPages free:  4523.\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert machine_sample._free_pages() == "4523"


def test_free_pages_is_unavailable_when_the_subprocess_fails(monkeypatch):
    def fake_run(cmd, **kw):
        raise FileNotFoundError("no vm_stat")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert machine_sample._free_pages() == "unavailable"


# --- read/write classification -----------------------------------------------


def test_classify_direction_a_plain_get_is_a_read():
    assert machine_sample.classify_direction(method=None, json_body=None) == "read"


def test_classify_direction_a_json_body_is_a_write():
    assert machine_sample.classify_direction(method=None, json_body={"a": 1}) == "write"


def test_classify_direction_an_explicit_post_is_a_write():
    assert machine_sample.classify_direction(method="POST", json_body=None) == "write"


def test_classify_direction_an_explicit_delete_is_a_write():
    assert machine_sample.classify_direction(method="DELETE", json_body=None) == "write"


def test_classify_direction_a_delete_with_a_body_is_a_write():
    """The one shape neither a plain GET nor a plain POST covers: the ack-
    withdrawal route sends DELETE with a JSON body."""
    assert machine_sample.classify_direction(
        method="DELETE", json_body={"acting_human": "operator@example.com"}) == "write"


def test_classify_direction_an_explicit_get_is_still_a_read():
    assert machine_sample.classify_direction(method="GET", json_body=None) == "read"


T = dt.datetime(2026, 9, 16, 12, 0, 0, tzinfo=dt.timezone.utc)


# --- the assembled line ------------------------------------------------------


def test_sample_machine_state_shape(monkeypatch):
    monkeypatch.setattr(machine_sample, "_swap_used", lambda: "898.38M")
    monkeypatch.setattr(machine_sample, "_free_pages", lambda: "4523")

    line = machine_sample.sample_machine_state(operation="/items", direction="read", now=T)
    fields = line.split("\t")

    assert fields[0] == "2026-09-16T12:00:00Z"
    assert fields[1] == "LIBRARY-TIMEOUT"
    assert fields[2] == "/items"
    assert fields[3] == "read"
    assert "swap_used=898.38M" in fields
    assert "free_pages=4523" in fields
    assert len(fields) == 6


def test_sample_machine_state_reads_no_run_directory(monkeypatch):
    """CQ·155: the line carries no live-run count and the module keeps no
    run-directory root, so building it reads nothing under `agent-runs`."""
    monkeypatch.setattr(machine_sample, "_swap_used", lambda: "1M")
    monkeypatch.setattr(machine_sample, "_free_pages", lambda: "1")
    line = machine_sample.sample_machine_state(operation="/items", direction="read", now=T)
    assert "live=" not in line and "stale=" not in line
    assert not hasattr(machine_sample, "AGENT_RUNS_ROOT")


def test_sample_machine_state_cleans_a_caller_influenced_operation(monkeypatch):
    """`operation` is built from a caller-supplied id upstream (a request
    path); an embedded tab or newline must not forge a new log line or shift
    this line's columns — the same rule `server.py._log_field` applies."""
    monkeypatch.setattr(machine_sample, "_swap_used", lambda: "unavailable")
    monkeypatch.setattr(machine_sample, "_free_pages", lambda: "unavailable")

    line = machine_sample.sample_machine_state(
        operation="/items/evil\tid\nwith-control-chars", direction="read", now=T)

    assert "\t" not in line.split("\t")[2]
    assert line.count("\n") == 0
    assert len(line.split("\t")) == 6


# --- record_timeout: never raises, writes exactly one line ------------------


def test_record_timeout_writes_one_line_to_stderr(monkeypatch, capsys):
    monkeypatch.setattr(machine_sample, "_swap_used", lambda: "898.38M")
    monkeypatch.setattr(machine_sample, "_free_pages", lambda: "4523")

    machine_sample.record_timeout(operation="/items", direction="read")

    err = capsys.readouterr().err
    lines = [line for line in err.splitlines() if line]
    assert len(lines) == 1
    assert "LIBRARY-TIMEOUT" in lines[0]
    assert "/items" in lines[0]


def test_record_timeout_never_raises_even_if_sample_machine_state_blows_up(monkeypatch):
    def boom(**kw):
        raise RuntimeError("sampler bug")

    monkeypatch.setattr(machine_sample, "sample_machine_state", boom)
    machine_sample.record_timeout(operation="/items", direction="read")  # must not raise
