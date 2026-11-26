"""What the machine looked like at the instant a Library call timed out
(issue_01M2KW4H2CTXXXM2JKWB6NZG09).

On 2026-09-15 a `library_client` read raised `TimeoutError` for several
minutes. `serve.log` recorded the symptom — the timeout — and nothing about
the machine underneath it, so the cause (memory pressure: 2.45 GB of 3 GB
swap in use, ~75 MB free pages) had to be reconstructed afterwards from
another crew's store, after the fact and from someone else's data. This
module is what `library_client._request` calls on the timeout path only, so
next time the one line already says enough.

**Sampled only on a timeout, never on a successful request.** A healthy read
does none of this — see `library_client._request`'s call site, which invokes
`record_timeout` exclusively from its timeout handlers.

**Every part of the sample is independently best-effort.** `sysctl` or
`vm_stat` failing, hanging, or being absent on a non-Darwin box must not cost
the caller the one field the others still have — each source degrades to
`"unavailable"` on its own rather than taking the whole line down.
`record_timeout` itself never raises: a bug in this module must not replace
the original `TimeoutError` with something worse.

**No live-run count** (CQ·155, issue_01M4ZBBYKE7ZTZAGC42XPEV1PR). The line
used to carry `live=`/`stale=`, counted from `~/Convivy/agent-runs/<date>/run-*`
directories. Orient reads no run directory any more (E23), and the Bosun's
live register reaches Orient only through the Library, which is the service
that just timed out, so asking it here would stall a second time on the same
failure path. The run count for a stall now comes from the Bosun's own
records for that instant.

No sqlalchemy/alembic import here on purpose, matching `owner_only_paths.py`'s
rule for the other lightweight launchd-adjacent scripts — this has to stay
cheap to import on a path that is already failing.
"""
from __future__ import annotations

import datetime as dt
import re
import subprocess
import sys

from logutil import clean_log_field

_SUBPROCESS_TIMEOUT = 2.0

_SWAP_USED_RE = re.compile(r"used\s*=\s*([0-9.]+\w*)")
_FREE_PAGES_RE = re.compile(r"Pages free:\s*(\d+)\.")


def _swap_used() -> str:
    """The `used` field of `sysctl vm.swapusage`, e.g. `"898.38M"` — or
    `"unavailable"` if the subprocess fails, hangs past its timeout, or the
    output doesn't parse."""
    try:
        out = subprocess.run(
            ["sysctl", "vm.swapusage"], capture_output=True, text=True,
            timeout=_SUBPROCESS_TIMEOUT, check=True).stdout
    except Exception:  # noqa: BLE001 — every failure mode degrades the same way
        return "unavailable"
    m = _SWAP_USED_RE.search(out)
    return m.group(1) if m else "unavailable"


def _free_pages() -> str:
    """The `Pages free` count from `vm_stat`, as a string — or
    `"unavailable"` under the same failure modes as `_swap_used`."""
    try:
        out = subprocess.run(
            ["vm_stat"], capture_output=True, text=True,
            timeout=_SUBPROCESS_TIMEOUT, check=True).stdout
    except Exception:  # noqa: BLE001 — every failure mode degrades the same way
        return "unavailable"
    m = _FREE_PAGES_RE.search(out)
    return m.group(1) if m else "unavailable"


def classify_direction(*, method: str | None, json_body: dict | None) -> str:
    """`"read"` for a GET with no body, `"write"` for anything else —
    including a DELETE that carries a JSON body, which is a write even though
    its HTTP verb doesn't create anything."""
    effective = (method or ("POST" if json_body is not None else "GET")).upper()
    return "read" if effective == "GET" else "write"


def sample_machine_state(*, operation: str, direction: str,
                          now: dt.datetime | None = None) -> str:
    """One tab-delimited line describing machine state at a Library-call
    timeout: timestamp, operation, direction, swap used and free pages.

    `operation` is caller-influenced (a request path built from a caller-
    supplied id) and goes through `clean_log_field`, the same rule
    `server.py._log_field` applies to every other caller-influenced field in
    this codebase — an embedded tab or newline could otherwise forge a new
    log line or shift this line's columns.

    Each field is sourced independently and degrades on its own; a failure in
    one does not blank the others. This function does not write anywhere —
    `record_timeout` does that and is what callers outside tests should use.
    """
    ts = (now or dt.datetime.now(dt.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        swap = _swap_used()
    except Exception:  # noqa: BLE001 — one field's bug must not blank the others
        swap = "unavailable"
    try:
        free = _free_pages()
    except Exception:  # noqa: BLE001 — one field's bug must not blank the others
        free = "unavailable"
    fields = [
        ts, "LIBRARY-TIMEOUT", clean_log_field(operation), direction,
        f"swap_used={swap}", f"free_pages={free}",
    ]
    return "\t".join(str(f) for f in fields)


def record_timeout(*, operation: str, direction: str) -> None:
    """Write one `sample_machine_state` line to stderr (`serve.log` under the
    launchd plist). Call this from a Library timeout handler only — see the
    module docstring.

    **Never raises.** A bug here must not cost the caller the `TimeoutError`
    it was already handling; that would replace a real, actionable failure
    with a worse and unrelated one."""
    try:
        print(sample_machine_state(operation=operation, direction=direction),
              file=sys.stderr)
    except Exception:  # noqa: BLE001, S110 — a logging bug must not surface as an error
        pass
