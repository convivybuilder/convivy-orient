"""Unit tests for library_client.py, the single place Orient talks to the
Library.

Mocks `urllib.request.urlopen` directly rather than standing up a real HTTP
server — these tests are about the client's own contract (the header, the
credential, the timeout, and above all the paging), not about the Library's
implementation, which lives in a separate repo.
"""
from __future__ import annotations

import datetime as dt
import io
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

import library_client


class _FakeResponse:
    def __init__(self, body: dict | bytes):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self._buf = io.BytesIO(raw)

    def read(self):
        return self._buf.read()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _query(url: str) -> dict:
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))


def _issue_row(n: int) -> dict:
    """A minimal-but-complete `item_dict`-shaped row — every key
    `library_client._issue_record` reads, so a fixture missing one would raise
    where the real Library never would."""
    return {
        "id": f"issue_{n:04d}", "url": f"/engineering/issues/issue_{n:04d}",
        "product": "alpha", "title": f"issue {n}", "body": "", "type": "bug",
        "state": "open", "severity": "unset", "needs": None, "maturity": None,
        "parent_id": None, "topics": [], "refs": {}, "specification": None,
        "definition_of_done": None, "resolution": None, "resolved_by": None,
        "outcome_note": None, "claimed_by": None, "claimed_at": None,
        "claim_expires_at": None, "claim_expired": False, "resolved_at": None,
        "created_by": "overnight-orchestrator", "created_by_kind": "agent",
        "created_at": "2026-08-01T00:00:00Z", "run_id": None,
        "park_reason": None, "unpark_condition": None, "parked_at": None,
        "blocked": False, "prerequisites": [], "model_choice": None, "found_during": None,
    }


def _lease_row(n: int, *, dead: bool = False) -> dict:
    """A minimal-but-complete `lease_dict`-shaped row — every key
    `library_client._lease_record` reads. No `product`: the Library scopes a
    lease through its root item, never a denormalized column on the lease."""
    return {
        "id": f"lease_{n:04d}", "root_id": f"issue_{n:04d}",
        "root_url": f"/engineering/issues/issue_{n:04d}", "taken_for": "build it",
        "holder": "coder", "run_id": f"run-{n:04d}",
        "taken_at": "2026-08-01T00:00:00Z", "heartbeat_at": "2026-08-01T00:05:00Z",
        "expires_at": "2026-08-01T00:30:00Z", "dead": dead,
        "released_at": None, "release_reason": None, "released_by": None,
        "note": None,
    }


def _refusal_row(n: int) -> dict:
    return {"id": f"ref_{n:04d}", "at": "2026-08-08 04:37:22.821295",
            "requested_item_id": "issue_wanted", "product": "keel",
            "requester": "session-B", "actor": "ops-mcp", "blocks_by": "ancestor",
            "blocking_lease_id": "lease_1", "blocking_root_id": "issue_root1",
            "blocking_holder": "session-A"}


def _signal_row(n: int) -> dict:
    """A minimal-but-complete `signal_dict`-shaped row — every key
    `library_client._signal_record` reads."""
    return {
        "id": f"sig_{n:04d}", "source": "ci", "stream": "e2e-stage-smoke",
        "kind": "test-result", "actor": "ci-bot", "ingested_by": "ci-bot",
        "product": "alpha", "body": f"run {n}", "refs": {}, "meta": {},
        "privacy_class": "internal", "produced_at": None,
        "ingested_at": "2026-08-01T00:00:00Z",
    }


@pytest.fixture
def token_env(monkeypatch):
    """BOTH credentials, so no test using this fixture depends on a file
    existing on the machine running it.

    The second one was added after a CI failure this fixture caused. With only
    the agent variable set, `test_signal_acks_request` fell through to
    `CLIENT_TOKEN_FILE` and passed on the laptop that had just minted that
    credential while failing on a runner that had not. `conftest`'s autouse
    `_no_real_library_credentials` now makes that fall-through land in an empty
    temp directory rather than on the operator's real token, and this sets the
    value the ack tests actually want.
    """
    monkeypatch.setenv("LIBRARY_CLIENT_TOKEN", "test-token")
    monkeypatch.setenv("LIBRARY_HUMAN_RESERVED_TOKEN", "test-client-token")


@pytest.fixture(autouse=True)
def _agent_credential_already_verified(monkeypatch):
    """Start every test with the once-per-process credential check already
    satisfied, and un-satisfy it in teardown.

    Two separate reasons, and both are about the check being real rather than
    decorative. Every test in this file mocks `urlopen` with a fake shaped for
    the ONE route it is about, so a live check would make each of those fakes
    also have to answer `/whoami` — forty fixtures carrying a detail forty tests
    are not about. And the flag is module state that would otherwise PERSIST: the
    first test to trigger the check would satisfy it for every test after it in
    the same process, so the check's own tests would pass without running it.

    The check's tests set the flag back to False themselves; `monkeypatch`
    restores it either way, so nothing leaks into the next test.
    """
    monkeypatch.setattr(library_client, "_AGENT_CREDENTIAL_VERIFIED", True)


# --- the credential check: Orient reads its own grant and refuses on a wide one
# ---------------------------------------------------------------------------
#
# `signals_build` stopped filtering `privacy_class` when ADR-0022 gave the privacy
# wall to the Library. The capability that decides it is set in a gitignored token
# file no review sees, so nothing in this process could tell a correctly-narrow
# credential from one silently widened — which is the gap `GET /whoami` closes and
# these tests hold shut.


def _whoami_first(capabilities, then, *, kind="agent", actor="orient"):
    """A `urlopen` double answering `/whoami` with `capabilities`, and delegating
    every other path to `then`. Records the paths it saw, in order."""
    seen = []

    def fake_urlopen(req, timeout=None):
        path = urllib.parse.urlsplit(req.full_url).path
        seen.append(path)
        if path == "/whoami":
            return _FakeResponse({"actor": actor, "kind": kind, "products": ["*"],
                                  "capabilities": capabilities})
        return then(req)

    return fake_urlopen, seen


def _one_page_of_issues(req):
    return _FakeResponse({"items": [_issue_row(0)], "count": 1, "total": 1,
                          "offset": 0, "truncated": False})


def test_a_narrow_credential_verifies_and_the_read_proceeds(monkeypatch, token_env):
    monkeypatch.setattr(library_client, "_AGENT_CREDENTIAL_VERIFIED", False)
    fake, seen = _whoami_first(["item.read", "signal.read"], _one_page_of_issues)
    monkeypatch.setattr(urllib.request, "urlopen", fake)

    got = library_client.list_issue_items()

    assert len(got) == 1
    assert seen[0] == "/whoami", "the credential is checked before anything is read"


def test_a_system_credential_makes_orient_refuse_rather_than_leak(
        monkeypatch, token_env):
    """The issue's own done-condition. A token misprovisioned as `kind: "system"`
    resolves to a capability set holding `signal.customer`, which would render
    customer-class rows onto every full-tier page; Orient must refuse to serve
    instead."""
    monkeypatch.setattr(library_client, "_AGENT_CREDENTIAL_VERIFIED", False)
    fake, _ = _whoami_first(["item.read", "signal.read", "signal.customer"],
                            _one_page_of_issues, kind="system")
    monkeypatch.setattr(urllib.request, "urlopen", fake)

    with pytest.raises(RuntimeError) as e:
        library_client.list_issue_items()
    assert "signal.customer" in str(e.value)
    assert "system" in str(e.value), "the message names the kind it resolved to"


def test_an_approved_client_credential_is_refused_the_same_way(
        monkeypatch, token_env):
    """The second way in, and the reason this asserts on the capability rather
    than on `kind`. Orient's agent token registered in the Library's
    `client-tokens.json` resolves as `approved_client`, which is a superset of
    `system` — a check reading `kind != "system"` would wave it straight through.
    """
    monkeypatch.setattr(library_client, "_AGENT_CREDENTIAL_VERIFIED", False)
    fake, _ = _whoami_first(["signal.read", "signal.customer", "decision.decide"],
                            _one_page_of_issues, kind="approved_client")
    monkeypatch.setattr(urllib.request, "urlopen", fake)

    with pytest.raises(RuntimeError):
        library_client.list_issue_items()


def test_a_whoami_without_capabilities_is_a_refusal_not_a_pass(
        monkeypatch, token_env):
    """An answer that cannot be checked must not read as a clean one — otherwise
    a Library serving a stripped `/whoami` disables the wall silently, which is
    the failure this whole check exists to stop."""
    monkeypatch.setattr(library_client, "_AGENT_CREDENTIAL_VERIFIED", False)

    def fake_urlopen(req, timeout=None):
        if urllib.parse.urlsplit(req.full_url).path == "/whoami":
            return _FakeResponse({"actor": "orient", "kind": "agent"})
        return _one_page_of_issues(req)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(RuntimeError) as e:
        library_client.list_issue_items()
    assert "capabilities" in str(e.value)
    assert library_client._AGENT_CREDENTIAL_VERIFIED is False


@pytest.mark.parametrize("value", ["signal.customer", 7, {"signal.read": True}])
def test_a_capabilities_value_that_is_not_a_list_is_a_refusal(
        monkeypatch, token_env, value):
    """**The string case is the dangerous one and the reason this is checked at
    all** (security-reviewer, PR #173). `set("signal.customer")` decomposes the
    string into single characters, so `"signal.customer" in caps` answers False
    and a credential holding it sails through — the wall opens silently, which is
    precisely the failure this check exists to refuse.

    Nothing the Library serves today produces any of these; `whoami()` returns
    `sorted(ident.caps)`. That is the point. The check has to fail closed on an
    answer it was not written for, not only on the ones it was.
    """
    monkeypatch.setattr(library_client, "_AGENT_CREDENTIAL_VERIFIED", False)
    fake, _ = _whoami_first(value, _one_page_of_issues)
    monkeypatch.setattr(urllib.request, "urlopen", fake)

    with pytest.raises(RuntimeError) as e:
        library_client.list_issue_items()
    assert "not a list" in str(e.value)
    assert library_client._AGENT_CREDENTIAL_VERIFIED is False


def test_a_human_reserved_call_does_not_run_the_check(monkeypatch, token_env):
    """`signal_acks` travels under the APPROVED-CLIENT credential, which holds
    `signal.customer` by design (ADR-0038: `approved_client` is `system` ∪
    {signal.ack, decision.decide}). Running the wall against it would refuse a
    correctly-configured deployment on every ack read, breaking the acknowledged
    sections of `waiting_build` and `ops_reports_build`.

    Untested until now, and the suite did not notice: the reviewer removed the
    `if not human_reserved:` guard and all 40 tests still passed, because the
    autouse fixture pre-seeds the flag for every test that does not reset it. So
    this resets it and gives `/whoami` a handler that would FAIL the check —
    the call must succeed anyway, having never asked.
    """
    monkeypatch.setattr(library_client, "_AGENT_CREDENTIAL_VERIFIED", False)
    fake, seen = _whoami_first(["signal.read", "signal.customer"],
                               lambda req: _FakeResponse({"acked": ["sig_1"]}),
                               kind="approved_client")
    monkeypatch.setattr(urllib.request, "urlopen", fake)

    got = library_client.signal_acks(["sig_1", "sig_2"], acting_human="operator@example.com")

    assert got == {"sig_1"}
    assert "/whoami" not in seen, "a human-reserved call must not run the wall"
    assert library_client._AGENT_CREDENTIAL_VERIFIED is False


def test_a_concurrent_reader_waits_for_the_verdict_rather_than_skipping_it(
        monkeypatch, token_env):
    """**"Someone is checking" is not "the credential is safe"** (reviewer,
    PR #173, blocking).

    `server.py`'s route handlers are plain `def`, so Starlette runs them in a
    thread pool and two page requests arriving close together share this
    module's globals across OS threads. An earlier version exempted every caller
    while a check was in flight, not just the checking thread, so a second
    thread's read went straight through the wall during the window — reproduced
    by the reviewer against a `kind: system` credential.

    Here the `/whoami` handler blocks until the second thread has had its chance
    to slip past, so the test fails against that version and passes only when the
    second thread actually waits for the verdict.
    """
    monkeypatch.setattr(library_client, "_AGENT_CREDENTIAL_VERIFIED", False)
    monkeypatch.setattr(library_client, "_AGENT_CREDENTIAL_VERIFYING_THREAD", None)
    monkeypatch.setattr(library_client, "_verify_lock", threading.Lock())
    check_in_flight = threading.Event()
    release_the_check = threading.Event()
    reads_that_went_through = []

    def fake_urlopen(req, timeout=None):
        path = urllib.parse.urlsplit(req.full_url).path
        if path == "/whoami":
            check_in_flight.set()
            # Hold the check open, so the window the second thread could slip
            # through is real rather than a matter of scheduling luck.
            release_the_check.wait(timeout=5)
            return _FakeResponse({"actor": "orient", "kind": "system",
                                  "products": ["*"],
                                  "capabilities": ["signal.read",
                                                   "signal.customer"]})
        reads_that_went_through.append(path)
        return _one_page_of_issues(req)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    errors = []

    def read():
        try:
            library_client.list_issue_items()
        except Exception as exc:  # noqa: BLE001 — the refusal is the outcome
            errors.append(exc)

    checker = threading.Thread(target=read)
    checker.start()
    assert check_in_flight.wait(timeout=5), "the checking thread never asked"
    second = threading.Thread(target=read)
    second.start()
    # The window. Against the flag-only version the second thread returns from
    # the guard immediately and its read lands in `reads_that_went_through`
    # well inside this; against the lock it is still blocked when time is up.
    time.sleep(0.3)
    assert reads_that_went_through == [], (
        "a read reached the Library while the credential was still unverified")
    release_the_check.set()
    checker.join(timeout=10)
    second.join(timeout=10)

    assert reads_that_went_through == [], (
        "a read reached the Library under an unverified credential holding "
        "signal.customer")
    assert len(errors) == 2, "both threads must refuse, not just the checking one"
    assert all(isinstance(e, RuntimeError) for e in errors)


def test_the_credential_is_checked_once_per_process(monkeypatch, token_env):
    """One extra request for the life of the process, not one per read."""
    monkeypatch.setattr(library_client, "_AGENT_CREDENTIAL_VERIFIED", False)
    fake, seen = _whoami_first(["item.read"], _one_page_of_issues)
    monkeypatch.setattr(urllib.request, "urlopen", fake)

    library_client.list_issue_items()
    library_client.list_issue_items()
    library_client.list_issue_items()

    assert seen.count("/whoami") == 1


def test_a_failed_check_does_not_count_as_a_check(monkeypatch, token_env):
    """A `/whoami` that could not be reached leaves the credential UNVERIFIED, so
    the next read tries again. Marking it verified on the way in would let one
    unreachable Library at startup switch the wall off for the whole process."""
    monkeypatch.setattr(library_client, "_AGENT_CREDENTIAL_VERIFIED", False)
    attempts = []

    def fake_urlopen(req, timeout=None):
        attempts.append(urllib.parse.urlsplit(req.full_url).path)
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    for _ in range(2):
        with pytest.raises(urllib.error.URLError):
            library_client.list_issue_items()
    assert attempts == ["/whoami", "/whoami"]
    assert library_client._AGENT_CREDENTIAL_VERIFIED is False


def test_the_check_carries_the_agent_credential_not_the_client_one(
        monkeypatch, token_env):
    """It must verify the credential the READS travel under. Checking the
    approved-client one would assert the wall against a token that legitimately
    holds `signal.customer` and refuse a correctly-configured deployment."""
    monkeypatch.setattr(library_client, "_AGENT_CREDENTIAL_VERIFIED", False)
    auth = {}

    def fake_urlopen(req, timeout=None):
        path = urllib.parse.urlsplit(req.full_url).path
        auth[path] = req.headers["Authorization"]
        if path == "/whoami":
            return _FakeResponse({"actor": "orient", "kind": "agent",
                                  "products": ["*"], "capabilities": ["item.read"]})
        return _one_page_of_issues(req)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.list_issue_items()
    assert auth["/whoami"] == "Bearer test-token"


# --- paging: the invariant the spec calls out as the likeliest way this ships
# broken --------------------------------------------------------------------


def test_list_issue_items_pages_past_the_max_page_clamp(monkeypatch, token_env):
    """748 issue_items exist on the live database and MAX_PAGE clamps a page to
    200; a client that stops after one request silently drops everything past
    row 200 while the page still looks right. This fixture holds MORE than
    MAX_PAGE rows and asserts every single one renders."""
    total = 250
    rows = [_issue_row(n) for n in range(total)]
    requests_made = []

    def fake_urlopen(req, timeout=None):
        requests_made.append(req)
        params = _query(req.full_url)
        offset, limit = int(params["offset"]), int(params["limit"])
        assert limit <= library_client.MAX_PAGE
        page = rows[offset:offset + limit]
        return _FakeResponse({
            "items": page, "count": len(page), "total": total,
            "offset": offset, "truncated": offset + len(page) < total,
        })

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_issue_items()

    assert len(got) == total
    assert {r.id for r in got} == {f"issue_{n:04d}" for n in range(total)}
    # every row past the first MAX_PAGE actually arrived, not just the count
    assert any(r.id == "issue_0000" for r in got)
    assert any(r.id == "issue_0249" for r in got)
    # MAX_PAGE=200 over 250 rows takes exactly two requests — pinning the
    # count catches a client that (wrongly) re-requests the same page forever
    # or that stops one short.
    assert len(requests_made) == 2


def test_list_leases_pages_past_the_max_page_clamp(monkeypatch, token_env):
    total = 250
    rows = [_lease_row(n) for n in range(total)]
    requests_made = []

    def fake_urlopen(req, timeout=None):
        requests_made.append(req)
        params = _query(req.full_url)
        offset, limit = int(params["offset"]), int(params["limit"])
        assert limit <= library_client.MAX_PAGE
        page = rows[offset:offset + limit]
        return _FakeResponse({
            "leases": page, "policy": {}, "count": len(page), "total": total,
            "offset": offset, "truncated": offset + len(page) < total,
        })

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_leases()

    assert len(got.leases) == total
    assert {r.id for r in got.leases} == {f"lease_{n:04d}" for n in range(total)}
    assert any(r.id == "lease_0000" for r in got.leases)
    assert any(r.id == "lease_0249" for r in got.leases)
    assert len(requests_made) == 2


def test_list_leases_defaults_to_state_live(monkeypatch, token_env):
    seen_params = []

    def fake_urlopen(req, timeout=None):
        seen_params.append(_query(req.full_url))
        return _FakeResponse({"leases": [], "policy": {}, "count": 0, "total": 0,
                              "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.list_leases()
    assert seen_params[0]["state"] == "live"

    library_client.list_leases(state="all")
    assert seen_params[1]["state"] == "all"


def test_list_leases_maps_every_field_lease_dict_serves(monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"leases": [_lease_row(1, dead=True)], "policy": {}, "count": 1, "total": 1,
         "offset": 0, "truncated": False}))
    got = library_client.list_leases()
    assert len(got.leases) == 1
    lease = got.leases[0]
    assert lease.id == "lease_0001"
    assert lease.root_id == "issue_0001"
    assert lease.holder == "coder"
    assert lease.dead is True
    assert lease.taken_at is not None and lease.taken_at.year == 2026


def test_list_leases_carries_the_served_policy(monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"leases": [], "policy": {"grace_seconds": 14400, "max_lease_seconds": 86400},
         "count": 0, "total": 0, "offset": 0, "truncated": False}))
    got = library_client.list_leases()
    assert got.policy == library_client.LeasePolicy(
        grace_seconds=14400, max_lease_seconds=86400)


def test_list_leases_policy_is_none_rather_than_a_hardcoded_guess_when_omitted(
        monkeypatch, token_env):
    """The Library omitting `policy` (or serving it malformed) must not make
    this client fabricate 4h/24h from thin air — a caller (`crews_build`)
    treats `None` as license to warn rather than as license to assume either
    tunable."""
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"leases": [], "policy": {}, "count": 0, "total": 0, "offset": 0,
         "truncated": False}))
    got = library_client.list_leases()
    assert got.policy is None


def test_list_leases_policy_is_none_when_served_as_the_wrong_type(monkeypatch, token_env):
    """A truthy, non-dict `policy` (a string here) is exactly the "malformed"
    case `test_list_leases_policy_is_none_rather_than_a_hardcoded_guess_when_omitted`'s
    docstring already claims: it must not reach `.get("grace_seconds")` and
    raise, and must not be treated as usable."""
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"leases": [], "policy": "not-a-dict", "count": 0, "total": 0, "offset": 0,
         "truncated": False}))
    got = library_client.list_leases()
    assert got.policy is None


def test_list_leases_policy_is_none_when_a_subfield_is_absent_or_wrong_typed(monkeypatch, token_env):
    """The third unusable shape, and the one that was untested: a policy that
    IS an object but whose numbers are missing or not integers.

    It survives the `isinstance(raw_policy, dict)` guard and is nulled a step
    later by `list_leases`'s own subfield check. Covered because
    `LeaseListResult`'s docstring now enumerates all three paths, and an
    enumerated claim with an untested member is how this docstring came to
    overclaim twice already."""
    for bad in ({"grace_seconds": "4h", "max_lease_seconds": 86400},   # wrong type
                {"grace_seconds": 14400},                              # absent
                {"grace_seconds": None, "max_lease_seconds": None}):   # null
        monkeypatch.setattr(urllib.request, "urlopen",
                            lambda req, timeout=None, _p=bad: _FakeResponse(
                                {"leases": [], "policy": _p, "count": 0, "total": 0,
                                 "offset": 0, "truncated": False}))
        got = library_client.list_leases()
        assert got.policy is None, f"expected None for policy={bad!r}"


def test_a_single_page_under_the_clamp_makes_one_request(monkeypatch, token_env):
    rows = [_issue_row(n) for n in range(3)]
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(req)
        return _FakeResponse({"items": rows, "count": 3, "total": 3,
                              "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_issue_items()
    assert len(got) == 3
    assert len(calls) == 1


# --- signals: paging, the OR-workaround's two calls, facets, acks -----------


def test_list_lease_refusals_pages_past_the_max_page_clamp(monkeypatch, token_env):
    """Paged to completion rather than capped, matching `list_leases`. A cap
    here would silently drop the oldest collisions, and a repeat collision
    across a long window is exactly what this route exists to make visible."""
    pages = [
        {"refusals": [_refusal_row(i) for i in range(200)], "count": 200,
         "total": 203, "offset": 0, "truncated": True},
        {"refusals": [_refusal_row(i) for i in range(200, 203)], "count": 3,
         "total": 203, "offset": 200, "truncated": False},
    ]
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(req.full_url)
        return _FakeResponse(pages[len(seen) - 1])

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    rows = library_client.list_lease_refusals()
    assert len(rows) == 203
    assert "offset=200" in seen[1]


def test_list_lease_refusals_maps_every_field_the_route_serves(monkeypatch, token_env):
    """Including `blocks_by`, which says whether the fence was found by walking
    UP from what was asked for or DOWN into it.

    It does NOT say whether the two crews wanted the same item — that reading
    was this PR's round-1 error, and leaving it written here would teach the
    next reader the conflation two rounds went into removing (reviewer,
    PR #200). Mapped anyway, because dropping the field would lose the
    direction as well."""
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: _FakeResponse(
                            {"refusals": [_refusal_row(1)], "count": 1, "total": 1,
                             "offset": 0, "truncated": False}))
    row = library_client.list_lease_refusals()[0]
    assert row.id == "ref_0001"
    assert row.product == "keel"
    assert row.requester == "session-B"
    assert row.blocking_holder == "session-A"
    assert row.blocking_root_id == "issue_root1"
    assert row.blocks_by == "ancestor"
    assert row.at == dt.datetime(2026, 8, 8, 4, 37, 22, 821295)


def test_a_withheld_blocker_is_read_as_blocked_rather_than_as_three_nulls(
        monkeypatch, token_env):
    """**The wire has a shape this client would otherwise silently flatten**
    (reviewer, PR #200). When the blocking subtree is outside the caller's
    scope, `lease.refusal_dict` omits `blocking_lease_id`, `blocking_root_id`
    and `blocking_holder` and sends `blocked: true` — so the row still says
    "something held this" rather than "nothing did".

    Reading only the three omitted keys with `.get()` produces three `None`s,
    which is indistinguishable from a parse failure. Orient's credential is
    `products: ["*"]` today so this shape never arrives, and that is a fact
    about one token rather than anything the contract promises."""
    withheld = {"id": "ref_0009", "at": "2026-08-08 04:37:22.821295",
                "requested_item_id": "issue_wanted", "product": "keel",
                "requester": "session-B", "actor": "ops-mcp",
                "blocks_by": "ancestor", "blocked": True}
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: _FakeResponse(
                            {"refusals": [withheld], "count": 1, "total": 1,
                             "offset": 0, "truncated": False}))
    row = library_client.list_lease_refusals()[0]
    assert row.blocked is True
    assert row.blocking_holder is None
    # None rather than False: there is no root to compare, and False would read
    # as a checked negative to a caller that did not look at `blocked` first.
    assert row.fence_was_the_requested_item is None


def test_a_visible_blocker_is_not_marked_blocked(monkeypatch, token_env):
    """The ordinary shape carries no `blocked` key at all, so the flag has to
    default False rather than inheriting whatever `.get()` returns."""
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: _FakeResponse(
                            {"refusals": [_refusal_row(1)], "count": 1, "total": 1,
                             "offset": 0, "truncated": False}))
    assert library_client.list_lease_refusals()[0].blocked is False


def test_the_fence_property_says_where_the_fence_sat_not_who_wanted_what(
        monkeypatch, token_env):
    """`blocks_by` is `"ancestor"` for both rows below, because
    `lease.live_conflicts` walks `[root_id, *ancestor_ids(root_id)]` and tags
    every one that way. So the enum alone cannot say where the fence was.

    `fence_was_the_requested_item` can, and that is ALL it says. It is
    deliberately not "the two crews wanted the same item": `root_id_for` makes a
    leaf lease its parent, so a genuine race for one leaf answers False here
    (reviewer, PR #200). The third row pins exactly that, since reading False as
    "not the same work" is the error this property is named to prevent."""
    fence_on_it = {**_refusal_row(1), "requested_item_id": "issue_x",
                   "blocking_root_id": "issue_x"}
    fence_above = {**_refusal_row(2), "requested_item_id": "issue_child",
                   "blocking_root_id": "issue_epic"}
    race_for_one_leaf = {**_refusal_row(3), "requested_item_id": "issue_leaf_L",
                         "blocking_root_id": "issue_epic_E"}
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: _FakeResponse(
                            {"refusals": [fence_on_it, fence_above,
                                          race_for_one_leaf],
                             "count": 3, "total": 3,
                             "offset": 0, "truncated": False}))
    rows = library_client.list_lease_refusals()
    assert rows[0].fence_was_the_requested_item is True
    assert rows[1].fence_was_the_requested_item is False
    # A real race for one leaf, indistinguishable here from the row above it.
    assert rows[2].fence_was_the_requested_item is False
    assert {r.blocks_by for r in rows} == {"ancestor"}


def test_list_lease_refusals_passes_product_through_only_when_given(
        monkeypatch, token_env):
    """The Library narrows WITHIN this credential's scope and can never widen
    it, so sending the parameter is a filter rather than an escalation — but an
    absent product must not travel as an empty string, which the route would
    read as a product named ''."""
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(req.full_url)
        return _FakeResponse({"refusals": [], "count": 0, "total": 0,
                              "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.list_lease_refusals()
    assert "product=" not in seen[0]
    library_client.list_lease_refusals(product="alpha")
    assert "product=alpha" in seen[1]


def _live_run_row(n: int, **overrides) -> dict:
    row = {"run_id": f"run-{n:04d}", "agent": "orient-coder", "task": "a task",
          "started_at": "2026-09-02T20:00:00Z", "repo": "agent-platform",
          "worktree": "/x", "pid": 1000 + n, "parent_run": None, "holds": []}
    row.update(overrides)
    return row


def test_list_live_runs_maps_every_field_the_route_serves(monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"runs": [_live_run_row(1)], "available": True, "reason": None,
         "generated_at": "2026-09-02T20:31:00Z", "stale_after_seconds": 60.0, "count": 1}))
    got = library_client.list_live_runs()
    assert got.available is True
    assert got.reason is None
    assert got.generated_at is not None and got.generated_at.year == 2026
    assert got.stale_after_seconds == 60.0
    assert got.count == 1
    run = got.runs[0]
    assert run.run_id == "run-0001"
    assert run.agent == "orient-coder"
    assert run.repo == "agent-platform"
    assert run.pid == 1001


def test_list_live_runs_is_degraded_when_available_is_false(monkeypatch, token_env):
    """A degraded answer is a 200 whose body says `available: False` with a
    `reason` — this must not raise, and the reason must survive to the
    caller rather than being dropped."""
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"runs": [], "available": False, "reason": "bosun unreachable",
         "generated_at": None, "stale_after_seconds": None, "count": 0}))
    got = library_client.list_live_runs()
    assert got.available is False
    assert got.reason == "bosun unreachable"
    assert got.runs == []


def test_list_live_runs_generated_at_is_none_when_the_payload_simply_omits_it(
        monkeypatch, token_env):
    """`generated_at` is null on every degraded answer AND on a successful
    one whose payload happens to omit the key — a caller must null-check it
    regardless of `available`, per this route's own contract."""
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"runs": [_live_run_row(1)], "available": True, "count": 1}))
    got = library_client.list_live_runs()
    assert got.available is True
    assert got.generated_at is None
    assert got.stale_after_seconds is None


def test_list_signals_pages_past_the_max_page_clamp(monkeypatch, token_env):
    """18,455 signals exist on the live database; a cap-less call (the whole
    matching set) must page to completion exactly like `list_issue_items`."""
    total = 250
    rows = [_signal_row(n) for n in range(total)]

    def fake_urlopen(req, timeout=None):
        params = _query(req.full_url)
        offset, limit = int(params["offset"]), int(params["limit"])
        assert limit <= library_client.MAX_PAGE
        page = rows[offset:offset + limit]
        return _FakeResponse({
            "signals": page, "count": len(page), "total": total,
            "offset": offset, "truncated": offset + len(page) < total,
        })

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_signals()

    assert len(got) == total
    assert {r.id for r in got} == {f"sig_{n:04d}" for n in range(total)}


def test_list_signals_walks_past_the_offset_ceiling_by_cursor(monkeypatch, token_env):
    """**The regression this whole change exists for, asserted at the far end of
    the walk rather than on the loop's shape** (issue_01M06Y897250HGZHFQH2VP1YZS).

    The old loop counted an offset upward, the Library refuses one above 10,000,
    and the walk died partway with an `HTTPError`. Nothing failed visibly:
    `signals_build` caught it and wrote the last static build, so `/archives`
    rendered stale data and every test stayed green. So this fake refuses a deep
    offset exactly as the Library does, and the assertion is that the LAST row
    arrives — a test that merely checks a cursor was sent would pass against a
    walk that still stopped at 10,000.
    """
    total = 10_400  # past MAX_OFFSET, which is the only interesting size here
    rows = [_signal_row(n) for n in range(total)]
    at = {row["id"]: n for n, row in enumerate(rows)}

    def fake_urlopen(req, timeout=None):
        params = _query(req.full_url)
        # The route refuses both rather than silently honouring one, and it
        # tests for the parameter's PRESENCE, so a transitional client sending
        # `offset=0` beside a cursor would 400 in production. Pin it here.
        assert not ("cursor" in params and "offset" in params)
        limit = int(params["limit"])
        if "cursor" in params:
            start = at[params["cursor"]] + 1
        else:
            start = int(params["offset"])
            if start > 10_000:
                raise urllib.error.HTTPError(
                    req.full_url, 400, "offset may be at most 10000", {}, None)
        page = rows[start:start + limit]
        remaining = total - start
        truncated = len(page) < remaining
        return _FakeResponse({
            "signals": page, "count": len(page), "total": remaining,
            "truncated": truncated,
            # Served on every listing, not only on a cursor page, which is what
            # lets the walk switch over after its first offset request.
            "next_cursor": page[-1]["id"] if page and truncated else None,
        })

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_signals()

    assert len(got) == total
    assert got[-1].id == f"sig_{total - 1:04d}"
    assert len({r.id for r in got}) == total  # no row read twice, none skipped


def test_list_signals_does_not_re_read_a_page_if_the_cursor_reverts_mid_walk(
        monkeypatch, token_env):
    """**Both reviewers found this independently on PR #192, and the reviewer
    reproduced it: 800 rows returned for a 600-row table, 200 of them duplicates,
    with no error.**

    The first version kept its own `offset` counter and advanced it only on the
    branch that read it, so a walk that took even one cursor page left it frozen
    behind the real position. Falling back to offset after that re-issued a page
    already in hand, and the caller received duplicates silently — the exact
    shape of silent corruption this change exists to remove, reintroduced at a
    different boundary.

    Today's Library decides cursor-walkability once per ORDER, so a mid-walk
    reversion means it has broken that contract. The client should still come
    back with a correct list rather than a quietly wrong one, because "the
    server broke its contract" is not something a page render can notice.
    """
    total = 600
    rows = [_signal_row(n) for n in range(total)]
    at = {row["id"]: n for n, row in enumerate(rows)}

    def fake_urlopen(req, timeout=None):
        params = _query(req.full_url)
        assert not ("cursor" in params and "offset" in params)
        limit = int(params["limit"])
        start = at[params["cursor"]] + 1 if "cursor" in params else int(params["offset"])
        page = rows[start:start + limit]
        remaining = total - start
        truncated = len(page) < remaining
        # THE ANOMALY: the second request answers `truncated` with no cursor,
        # after the first already handed one over.
        withhold = start == 200
        return _FakeResponse({
            "signals": page, "count": len(page), "total": remaining,
            "truncated": truncated,
            "next_cursor": None if withhold else (
                page[-1]["id"] if page and truncated else None),
        })

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_signals()

    assert [r.id for r in got] == [f"sig_{n:04d}" for n in range(total)]


@pytest.mark.parametrize("value", [["tok"], {"cursor": "tok"}, 7, ""])
def test_list_signals_treats_a_non_string_cursor_as_no_cursor(
        monkeypatch, token_env, value):
    """A list or dict reaching `urlencode(..., doseq=True)` would be ITERATED
    into several `cursor=` parameters rather than refused, which is a stranger
    failure than the offset walk this falls back to. Same discipline
    `_check_agent_credential` applies to a `capabilities` value that is present
    but not a list: an answer this code was not written for is refused rather
    than decomposed. Nothing the Library serves produces one of these, which is
    the point — the check has to hold for answers it was not written for."""
    total = 300
    rows = [_signal_row(n) for n in range(total)]

    def fake_urlopen(req, timeout=None):
        params = _query(req.full_url)
        assert "cursor" not in params  # never composed from a malformed value
        offset, limit = int(params["offset"]), int(params["limit"])
        page = rows[offset:offset + limit]
        return _FakeResponse({
            "signals": page, "count": len(page), "total": total,
            "offset": offset, "truncated": offset + len(page) < total,
            "next_cursor": value,
        })

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_signals()

    assert len(got) == total


def test_list_signals_still_walks_by_offset_when_no_cursor_is_offered(
        monkeypatch, token_env):
    """`next_cursor` comes back `None` for `order=produced_at`: that key spans a
    nullable column, and the Library refuses to keyset-walk it rather than guess
    a predicate across the NULL boundary. The walk must fall back to offset
    rather than stopping, which would silently drop every row past the first
    page — the failure `_page_all`'s own docstring exists to prevent."""
    total = 450
    rows = [_signal_row(n) for n in range(total)]
    offsets_seen = []

    def fake_urlopen(req, timeout=None):
        params = _query(req.full_url)
        assert "cursor" not in params
        offset, limit = int(params["offset"]), int(params["limit"])
        offsets_seen.append(offset)
        page = rows[offset:offset + limit]
        return _FakeResponse({
            "signals": page, "count": len(page), "total": total,
            "offset": offset, "truncated": offset + len(page) < total,
            "next_cursor": None,
        })

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_signals(order="produced_at")

    assert len(got) == total
    assert offsets_seen == [0, 200, 400]


def test_list_signals_cap_stops_before_the_whole_table(monkeypatch, token_env):
    """Every signal-reading builder wants a bounded top-N, not the whole table
    — `cap` must stop at the requested size in ONE request rather than paging
    to completion and slicing client-side, which would cost a full scan for a
    60-row browse page."""
    total = 250
    rows = [_signal_row(n) for n in range(total)]
    requests_made = []

    def fake_urlopen(req, timeout=None):
        requests_made.append(req)
        params = _query(req.full_url)
        offset, limit = int(params["offset"]), int(params["limit"])
        page = rows[offset:offset + limit]
        return _FakeResponse({
            "signals": page, "count": len(page), "total": total,
            "offset": offset, "truncated": offset + len(page) < total,
        })

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_signals(cap=60)

    assert len(got) == 60
    assert len(requests_made) == 1
    assert int(_query(requests_made[0].full_url)["limit"]) == 60


def test_list_signals_cap_above_max_page_still_pages(monkeypatch, token_env):
    """e2e's cap (400) exceeds MAX_PAGE (200) — the exact case
    issue_01KZFTHZP4FAHRHWTR9MF9AHV3 calls out — so it must take two requests,
    not stop after the first page's 200 rows."""
    total = 250
    rows = [_signal_row(n) for n in range(total)]
    requests_made = []

    def fake_urlopen(req, timeout=None):
        requests_made.append(req)
        params = _query(req.full_url)
        offset, limit = int(params["offset"]), int(params["limit"])
        assert limit <= library_client.MAX_PAGE
        page = rows[offset:offset + limit]
        return _FakeResponse({
            "signals": page, "count": len(page), "total": total,
            "offset": offset, "truncated": offset + len(page) < total,
        })

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_signals(cap=400)

    assert len(got) == total   # every row past MAX_PAGE actually arrived
    assert len(requests_made) == 2


def test_iter_signals_stops_requesting_once_the_caller_stops_consuming(monkeypatch, token_env):
    """`activity_build.session_nodes`'s use case (issue_01M6DZKVJTMB9EDTQZYX284DDV):
    walk a kind newest-first for one matching row and stop. Three pages exist;
    the caller breaks after finding its match on the SECOND page, and the
    third page (cursor "c2") must never be requested — `list_signals` would
    page to completion first and ask for all three regardless of where the
    match was."""
    pages = {
        None: [_signal_row(n) for n in range(3)],
        "c1": [_signal_row(n) for n in range(3, 6)],
        "c2": [_signal_row(n) for n in range(6, 9)],
    }
    nxt = {None: "c1", "c1": "c2", "c2": "c3"}
    asked = []

    def fake_urlopen(req, timeout=None):
        cursor = _query(req.full_url).get("cursor")
        asked.append(cursor)
        rows = pages[cursor]
        return _FakeResponse({"signals": rows, "count": len(rows), "truncated": True,
                              "next_cursor": nxt[cursor]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    found = None
    for sig in library_client.iter_signals(kind=["activity-session-tree"]):
        if sig.id == "sig_0004":  # the second of six rows across the first two pages
            found = sig
            break

    assert found is not None
    assert asked == [None, "c1"]


def test_iter_signals_stops_cleanly_when_nothing_matches_and_the_kind_is_exhausted(
        monkeypatch, token_env):
    """The mirror of the test above: when the caller never finds a match, the
    generator still ends on its own once the kind's last page is read,
    without re-reading anything past `truncated: False`."""
    rows = [_signal_row(n) for n in range(2)]

    def fake_urlopen(req, timeout=None):
        return _FakeResponse({"signals": rows, "count": len(rows), "truncated": False,
                              "next_cursor": None})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = list(library_client.iter_signals(kind=["activity-session-tree"], product="platform"))
    assert [r.id for r in got] == ["sig_0000", "sig_0001"]


def test_list_signals_repeats_source_and_kind_and_carries_order(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["params"] = urllib.parse.parse_qsl(urllib.parse.urlsplit(req.full_url).query)
        return _FakeResponse({"signals": [], "count": 0, "total": 0,
                              "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.list_signals(source=["slack", "ci"], kind=["alert"],
                                order="produced_at", cap=10)
    params = seen["params"]
    assert ("source", "slack") in params and ("source", "ci") in params
    assert ("kind", "alert") in params
    assert ("order", "produced_at") in params


def test_list_signals_stream_filter_returns_the_audit_control_signals(monkeypatch, token_env):
    """Positive control for the kb-audit read (issue_01M1MRC8RJ66XPHYDZYD0KK28M).

    The two audit signals below are the ones the issue names, a digest and an
    alert. The fake honours `stream` the way the Library does, so a client that
    drops the parameter returns the decoy as well and fails here."""
    def row(sid, kind, stream):
        return {**_signal_row(0), "id": sid, "source": "platform", "stream": stream,
                "kind": kind, "product": "substrate", "body": "audit"}

    rows = [
        row("sig_01M19AY72THFGSXMSBG68RA64P", "digest", "kb-audit"),
        row("sig_01M0QA5GJA4Q0FYXFA9TPCE1GN", "alert", "kb-audit"),
        row("sig_decoy", "digest", "release-notes"),
    ]
    seen = {}

    def fake_urlopen(req, timeout=None):
        wanted = urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query).get("stream")
        seen["stream"] = wanted
        page = [r for r in rows if wanted is None or r["stream"] in wanted]
        return _FakeResponse({"signals": page, "count": len(page), "total": len(page),
                              "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_signals(stream=["kb-audit"])

    assert seen["stream"] == ["kb-audit"]
    assert {r.id for r in got} == {"sig_01M19AY72THFGSXMSBG68RA64P", "sig_01M0QA5GJA4Q0FYXFA9TPCE1GN"}
    assert {r.stream for r in got} == {"kb-audit"}


def test_list_signals_passes_product_through_only_when_given(monkeypatch, token_env):
    """Absent `product` must not travel as an empty string, the same
    `list_lease_refusals` rule — the route would read `product=''` as a
    product literally named the empty string, not as "no filter"."""
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(req.full_url)
        return _FakeResponse({"signals": [], "count": 0, "total": 0,
                              "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.list_signals()
    assert "product=" not in seen[0]
    library_client.list_signals(product="alpha")
    assert ("product", "alpha") in _query(seen[1]).items() or "product=alpha" in seen[1]


def test_list_signals_product_filter_is_a_pre_filter_not_client_side(monkeypatch, token_env):
    """`product` must reach the Library on every page of a walk, not just the
    first request — `_page_signals` reuses the same `params` dict across pages,
    but a regression that built it once and mutated it per-page could drop the
    filter after page 1. This is also the discriminating check against
    `/signals/search`'s known bug: search POST-filters a retrieved page (5
    requested can come back as 1 matching row); this fake server filters
    BEFORE paging, like `GET /signals` actually does, so every row this test
    hands back already matches `product`."""
    all_rows = [{**_signal_row(n), "product": "alpha" if n % 2 == 0 else "beta"}
                for n in range(6)]
    requests_made = []

    def fake_urlopen(req, timeout=None):
        requests_made.append(req)
        params = _query(req.full_url)
        assert params.get("product") == "alpha"          # every page must carry it
        matching = [r for r in all_rows if r["product"] == "alpha"]
        offset, limit = int(params["offset"]), int(params["limit"])
        page = matching[offset:offset + limit]
        return _FakeResponse({
            "signals": page, "count": len(page), "total": len(matching),
            "offset": offset, "truncated": offset + len(page) < len(matching),
        })

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(library_client, "MAX_PAGE", 2)   # force >1 request
    got = library_client.list_signals(product="alpha", cap=10)

    assert len(requests_made) > 1                        # the walk actually paged
    assert len(got) == 3                                 # all 3 alpha rows, none dropped
    assert {sig.product for sig in got} == {"alpha"}


def test_signal_facets_request(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        return _FakeResponse({"total": 18455, "embedded": 12000,
                              "by_source": [["github_review", 9000], ["slack", 5000]],
                              "products": ["beta", "alpha"]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    facets = library_client.signal_facets(kind=["changelog"])

    assert facets.total == 18455
    assert facets.embedded == 12000
    assert facets.by_source == [("github_review", 9000), ("slack", 5000)]
    assert facets.products == ["beta", "alpha"]


def test_search_signals_request_and_response_shape(monkeypatch, token_env):
    """Shape measured against the live Library 2026-08-27: `signals` (each row
    a full `signal_dict` plus `distance`), `count`, `truncated` — and, unlike
    `GET /signals`, no `total`."""
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["params"] = urllib.parse.parse_qsl(urllib.parse.urlsplit(req.full_url).query)
        row = {**_signal_row(1), "distance": 0.7464}
        return _FakeResponse({"signals": [row], "count": 1, "offset": 0,
                              "truncated": True, "query": "deploy"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    resp = library_client.search_signals("deploy", source=["deploy_watch"],
                                         product="alpha", cap=20)

    assert ("q", "deploy") in seen["params"]
    assert ("source", "deploy_watch") in seen["params"]
    assert ("product", "alpha") in seen["params"]
    assert ("limit", "20") in seen["params"]
    assert "kind" not in dict(seen["params"])

    assert resp.count == 1
    assert resp.truncated is True
    assert len(resp.results) == 1
    assert resp.results[0].distance == 0.7464
    assert resp.results[0].signal.id == "sig_0001"
    assert not hasattr(resp, "total")


def test_search_signals_omits_absent_filters(monkeypatch, token_env):
    """`source`/`product`/`cap` must not travel as empty/zero values — the
    same `list_signals` rule (`product=''` would be a literal filter, not
    "no filter")."""
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(req.full_url)
        return _FakeResponse({"signals": [], "count": 0, "offset": 0,
                              "truncated": False, "query": "x"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.search_signals("x")
    assert "source=" not in seen[0]
    assert "product=" not in seen[0]
    assert "limit=" not in seen[0]
    assert ("q", "x") in _query(seen[0]).items()


def test_search_signals_distance_defaults_to_none_when_absent(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        return _FakeResponse({"signals": [_signal_row(1)], "count": 1, "offset": 0,
                              "truncated": False, "query": "x"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    resp = library_client.search_signals("x")
    assert resp.results[0].distance is None


def test_signal_acks_request(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["params"] = urllib.parse.parse_qsl(urllib.parse.urlsplit(req.full_url).query)
        return _FakeResponse({"acked": ["sig_0001", "sig_0002"]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    acked = library_client.signal_acks(
        ["sig_0001", "sig_0002", "sig_0003"], acting_human="operator@example.com")

    assert acked == {"sig_0001", "sig_0002"}
    assert ("signal_id", "sig_0001") in seen["params"]
    assert ("signal_id", "sig_0003") in seen["params"]
    assert ("acting_human", "operator@example.com") in seen["params"]


def test_signal_acks_empty_input_makes_no_request(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise AssertionError("should not be called for an empty id list")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.signal_acks([], acting_human="operator@example.com") == set()


def test_get_signal_404_is_none_not_an_exception(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.get_signal("sig_missing") is None


def test_get_signal_found(monkeypatch, token_env):
    row = _signal_row(1)

    def fake_urlopen(req, timeout=None):
        return _FakeResponse(row)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    sig = library_client.get_signal("sig_0001")
    assert sig is not None
    assert sig.id == "sig_0001"
    assert sig.source == "ci"


# --- the agentctl-review stamp: stripped once, for every SignalRecord --------
#
# `agentctl-review` writes this stamp as the leading block of a `pr_comment`
# or `changelog` body it captures from a review. `signals_build`'s detail page
# stripped it for itself; three more render sites read the identical body
# through this same client and rendered it unstripped (convivy-orient#254
# round 2: archives_build.py's PR-comment, PR-description and changelog cards,
# plus signal_search_api.py's browse/search JSON). These tests pin the strip
# to `_signal_record` — the one place every one of `get_signal`/`list_signals`/
# `search_signals` builds a `SignalRecord` — so a caller reading `sig.body`
# gets the stripped body with nothing left to remember at the call site.

_REVIEW_STAMP = (
    "<!-- agentctl-review\n"
    "v: 1\n"
    "pr: 320\n"
    "repo: knowledge\n"
    "reviewed-commit: 7842af3bf82cb74fa1522af\n"
    "verdict: APPROVE\n"
    "agent: reviewer\n"
    "run-id: run_9f8e7d\n"
    "-->\n"
)


def test_get_signal_strips_a_leading_review_stamp(monkeypatch, token_env):
    row = {**_signal_row(1), "body": _REVIEW_STAMP + "LGTM, ship it."}

    def fake_urlopen(req, timeout=None):
        return _FakeResponse(row)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    sig = library_client.get_signal("sig_0001")
    assert sig.body == "LGTM, ship it."
    assert "agentctl-review" not in sig.body
    assert sig.stamp_only is False


def test_get_signal_marks_a_stamp_only_body_via_stamp_only_rather_than_leaving_it_in_the_body(
        monkeypatch, token_env):
    row = {**_signal_row(1), "body": _REVIEW_STAMP}

    def fake_urlopen(req, timeout=None):
        return _FakeResponse(row)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    sig = library_client.get_signal("sig_0001")
    assert sig.body == ""
    assert sig.stamp_only is True


def test_get_signal_leaves_a_body_with_no_leading_stamp_unchanged(monkeypatch, token_env):
    row = {**_signal_row(1), "body": "plain prose, no stamp at all"}

    def fake_urlopen(req, timeout=None):
        return _FakeResponse(row)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    sig = library_client.get_signal("sig_0001")
    assert sig.body == "plain prose, no stamp at all"
    assert sig.stamp_only is False


def test_get_signal_preserves_a_genuine_html_comment_later_in_the_body(monkeypatch, token_env):
    # The strip is anchored to a LEADING agentctl-review block, not a blind
    # "remove every HTML comment" — a comment further into real content stays.
    body = "some real prose\n\n<!-- a genuine inline note -->\nmore prose after it"
    row = {**_signal_row(1), "body": body}

    def fake_urlopen(req, timeout=None):
        return _FakeResponse(row)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    sig = library_client.get_signal("sig_0001")
    assert sig.body == body
    assert sig.stamp_only is False


def test_list_signals_strips_a_leading_review_stamp_from_every_row(monkeypatch, token_env):
    rows = [{**_signal_row(0), "body": _REVIEW_STAMP + "first"},
           {**_signal_row(1), "body": "second, no stamp"}]

    def fake_urlopen(req, timeout=None):
        return _FakeResponse({"signals": rows, "count": 2, "total": 2,
                              "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = {r.id: r.body for r in library_client.list_signals()}
    assert got == {"sig_0000": "first", "sig_0001": "second, no stamp"}


def test_search_signals_strips_a_leading_review_stamp(monkeypatch, token_env):
    row = {**_signal_row(1), "body": _REVIEW_STAMP + "ship it"}

    def fake_urlopen(req, timeout=None):
        return _FakeResponse({"signals": [row], "count": 1, "offset": 0,
                              "truncated": False, "query": "ship"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    resp = library_client.search_signals("ship")
    assert resp.results[0].signal.body == "ship it"


def test_a_signal_library_outage_raises_rather_than_returning_an_empty_list(monkeypatch, token_env):
    """Same rule `list_issue_items` follows — see that test's docstring."""
    def fake_urlopen(req, timeout=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.URLError):
        library_client.list_signals()


# --- list_finished_runs / cost_rollup_by_project (CQ·154, finished-run cost) -


def _resolution_row(n, *, product="convivy-orient", produced_at, ingested_at=None,
                    cost_usd=1.0, repo=None, model_resolved="claude-sonnet-5",
                    exit_status="completed"):
    """A minimal-but-complete `model_resolution` signal row — every key
    `library_client._finished_run` reads out of `meta`."""
    return {
        "id": f"res_{n:04d}", "source": "agentctl", "stream": None,
        "kind": "model_resolution", "actor": "agentctl", "ingested_by": None,
        "product": product, "body": "", "refs": {},
        "meta": {"run": f"run-{n:04d}", "persona": "coder", "repo": repo or product,
                 "work_item": "issue_0001", "model": "claude-sonnet-5",
                 "model_resolved": model_resolved,
                 "cost": {"usd": cost_usd, "tokens": 12345, "by_model": [{"model": "claude-sonnet-5", "cost": cost_usd}]},
                 "outcome": {"exit_status": exit_status, "terminal_reason": None}},
        "privacy_class": "internal", "produced_at": produced_at,
        "ingested_at": ingested_at or produced_at or "2026-10-15T00:00:00Z",
    }


def test_list_finished_runs_asks_for_the_model_resolution_kind(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["params"] = urllib.parse.parse_qsl(urllib.parse.urlsplit(req.full_url).query)
        return _FakeResponse({"signals": [], "count": 0, "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.list_finished_runs(dt.datetime(2026, 10, 1))
    assert ("kind", "model_resolution") in seen["params"]


def test_list_finished_runs_parses_every_field_the_epic_names(monkeypatch, token_env):
    row = _resolution_row(0, product="convivy-orient", produced_at="2026-10-15T10:00:00Z",
                          cost_usd=3.25, repo="convivy-orient")

    def fake_urlopen(req, timeout=None):
        return _FakeResponse({"signals": [row], "count": 1, "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_finished_runs(dt.datetime(2026, 10, 1), until=dt.datetime(2026, 10, 16))

    assert len(got) == 1
    run = got[0]
    assert run.product == "convivy-orient"
    assert run.run == "run-0000"
    assert run.persona == "coder"
    assert run.repo == "convivy-orient"
    assert run.work_item == "issue_0001"
    assert run.model == "claude-sonnet-5"
    assert run.model_resolved == "claude-sonnet-5"
    assert run.outcome == {"exit_status": "completed", "terminal_reason": None}
    assert run.exit_status == "completed"
    assert run.cost.usd == 3.25
    assert run.cost.tokens == 12345
    assert run.cost.by_model == [{"model": "claude-sonnet-5", "cost": 3.25}]


def test_list_finished_runs_exit_status_is_none_when_outcome_is_not_a_dict(monkeypatch, token_env):
    """`exit_status` is pulled out of `outcome`'s dict shape (CQ·156); a run
    whose `outcome` is absent or some other shape has no exit status to
    report, rather than raising."""
    row = _resolution_row(0, produced_at="2026-10-15T10:00:00Z")
    row["meta"]["outcome"] = None

    def fake_urlopen(req, timeout=None):
        return _FakeResponse({"signals": [row], "count": 1, "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_finished_runs(dt.datetime(2026, 10, 1), until=dt.datetime(2026, 10, 16))
    assert got[0].exit_status is None


def test_list_finished_runs_a_run_with_no_cost_still_has_a_record(monkeypatch, token_env):
    """An in-flight or cost-unknown run must still be countable (`runs`),
    distinct from a run whose cost is a real zero — matching the
    cost.json-absent-is-meaningful convention `crews_build` already applies."""
    row = _resolution_row(0, produced_at="2026-10-15T10:00:00Z")
    row["meta"]["cost"] = None

    def fake_urlopen(req, timeout=None):
        return _FakeResponse({"signals": [row], "count": 1, "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_finished_runs(dt.datetime(2026, 10, 1), until=dt.datetime(2026, 10, 16))
    assert got[0].cost is None


def test_list_finished_runs_falls_back_to_ingested_at_when_produced_at_is_absent(
        monkeypatch, token_env):
    row = _resolution_row(0, produced_at=None, ingested_at="2026-10-15T09:00:00Z")

    def fake_urlopen(req, timeout=None):
        return _FakeResponse({"signals": [row], "count": 1, "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    kept = library_client.list_finished_runs(
        dt.datetime(2026, 10, 15, 8), until=dt.datetime(2026, 10, 15, 10))
    assert len(kept) == 1
    dropped = library_client.list_finished_runs(
        dt.datetime(2026, 10, 15, 9, 30), until=dt.datetime(2026, 10, 15, 10))
    assert dropped == []


def test_list_finished_runs_stops_at_the_window_edge_without_a_full_scan(
        monkeypatch, token_env):
    """Walks newest-first and must stop the moment a row falls before
    `since` — a 5,000-row table with a 51-row window must take exactly one
    request, not the ~25 a full scan at MAX_PAGE would need."""
    total = 5000
    base = dt.datetime(2026, 10, 15, 12, 0, 0)
    rows = [_resolution_row(n, produced_at=(base - dt.timedelta(minutes=n)).isoformat() + "Z")
            for n in range(total)]
    requests_made = []

    def fake_urlopen(req, timeout=None):
        requests_made.append(req)
        params = _query(req.full_url)
        offset, limit = int(params["offset"]), int(params["limit"])
        page = rows[offset:offset + limit]
        return _FakeResponse({"signals": page, "count": len(page), "total": total,
                              "offset": offset, "truncated": offset + len(page) < total})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    since = base - dt.timedelta(minutes=50)
    got = library_client.list_finished_runs(since, until=base)

    assert len(got) == 51  # minutes 0..50 inclusive
    assert len(requests_made) == 1


def test_list_finished_runs_a_late_ingested_old_record_does_not_end_the_walk(
        monkeypatch, token_env):
    """The walk is ordered by `ingested_at` and stops on it. A record
    produced before the window but ingested inside it, first in the walk,
    is skipped, and the in-window rows behind it are still read."""
    base = dt.datetime(2026, 10, 15, 12, 0, 0)
    late = _resolution_row(1, produced_at="2026-10-14T01:00:00Z",
                           ingested_at=(base + dt.timedelta(minutes=5)).isoformat() + "Z")
    in_window = [_resolution_row(10 + n, produced_at=(base - dt.timedelta(minutes=n)).isoformat() + "Z")
                 for n in range(3)]
    older = _resolution_row(99, produced_at="2026-10-13T00:00:00Z")

    def fake_urlopen(req, timeout=None):
        rows = [late, *in_window, older]
        return _FakeResponse({"signals": rows, "count": len(rows), "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_finished_runs(base - dt.timedelta(hours=1),
                                            until=base + dt.timedelta(hours=1))
    assert sorted(r.run for r in got) == ["run-0010", "run-0011", "run-0012"]


def test_list_finished_runs_follows_the_cursor_and_stops_partway(monkeypatch, token_env):
    """Pages after the first are fetched by `next_cursor`, and the walk stops
    on the page where the window's start falls."""
    base = dt.datetime(2026, 10, 15, 12, 0, 0)
    pages = {
        None: [_resolution_row(n, produced_at=(base - dt.timedelta(minutes=n)).isoformat() + "Z")
               for n in range(3)],
        "c1": [_resolution_row(n, produced_at=(base - dt.timedelta(minutes=n)).isoformat() + "Z")
               for n in range(3, 6)],
        "c2": [_resolution_row(n, produced_at=(base - dt.timedelta(minutes=n)).isoformat() + "Z")
               for n in range(6, 9)],
    }
    nxt = {None: "c1", "c1": "c2", "c2": "c3"}
    asked = []

    def fake_urlopen(req, timeout=None):
        cursor = _query(req.full_url).get("cursor")
        asked.append(cursor)
        rows = pages[cursor]
        return _FakeResponse({"signals": rows, "count": len(rows), "offset": 0,
                              "truncated": True, "next_cursor": nxt[cursor]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_finished_runs(base - dt.timedelta(minutes=4), until=base)
    assert sorted(r.run for r in got) == [f"run-{n:04d}" for n in range(5)]
    assert asked == [None, "c1"]


def test_list_finished_runs_offset_fallback_counts_rows_seen_not_rows_kept(
        monkeypatch, token_env):
    """A row newer than `until` is read but dropped; the NEXT page's offset
    must still account for it. Counting only rows KEPT (as `len(out)`) would
    re-read the same page forever once any row got filtered out of it —
    `list_signals`' own `_page_signals` makes the identical distinction for
    its count-capped walk."""
    base = dt.datetime(2026, 10, 15, 12, 0, 0)
    newer = [_resolution_row(n, produced_at=(base + dt.timedelta(minutes=n + 1)).isoformat() + "Z")
            for n in range(library_client.MAX_PAGE)]
    in_window = [_resolution_row(9999, produced_at=base.isoformat() + "Z")]
    rows = newer + in_window
    requests_made = []

    def fake_urlopen(req, timeout=None):
        requests_made.append(req)
        params = _query(req.full_url)
        assert "cursor" not in params
        offset, limit = int(params["offset"]), int(params["limit"])
        page = rows[offset:offset + limit]
        return _FakeResponse({"signals": page, "count": len(page), "total": len(rows),
                              "offset": offset, "truncated": offset + len(page) < len(rows),
                              "next_cursor": None})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_finished_runs(base, until=base)

    offsets = [int(_query(r.full_url)["offset"]) for r in requests_made]
    assert offsets == [0, library_client.MAX_PAGE]
    assert len(got) == 1


def test_list_finished_runs_raises_on_a_library_outage(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.URLError):
        library_client.list_finished_runs(dt.datetime(2026, 10, 1))


def test_list_finished_runs_parses_the_cq153_fields_from_a_post_1107_record(
        monkeypatch, token_env):
    """crew, purpose, started_at, ended_at, duration_s and trial, added to
    `meta` by the Bosun's agent-platform#1107."""
    row = _resolution_row(0, produced_at="2026-10-15T10:00:00Z")
    row["meta"]["crew"] = "vivy"
    row["meta"]["purpose"] = "build"
    row["meta"]["started_at"] = "2026-11-03T23:16:00Z"
    row["meta"]["ended_at"] = "2026-11-03T23:19:25Z"
    row["meta"]["duration_s"] = 205.0
    row["meta"]["trial"] = "t1"

    def fake_urlopen(req, timeout=None):
        return _FakeResponse({"signals": [row], "count": 1, "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_finished_runs(dt.datetime(2026, 10, 1), until=dt.datetime(2026, 11, 4))[0]
    assert got.crew == "vivy"
    assert got.purpose == "build"
    assert got.started_at == dt.datetime(2026, 11, 3, 23, 16, 0)
    assert got.ended_at == dt.datetime(2026, 11, 3, 23, 19, 25)
    assert got.duration_s == 205.0
    assert got.trial == "t1"


def test_list_finished_runs_a_pre_1107_record_leaves_the_new_fields_none(monkeypatch, token_env):
    row = _resolution_row(0, produced_at="2026-10-15T10:00:00Z")

    def fake_urlopen(req, timeout=None):
        return _FakeResponse({"signals": [row], "count": 1, "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_finished_runs(dt.datetime(2026, 10, 1), until=dt.datetime(2026, 10, 16))[0]
    assert got.crew is None
    assert got.purpose is None
    assert got.started_at is None
    assert got.ended_at is None
    assert got.duration_s is None
    assert got.trial is None


def test_list_finished_runs_duration_s_rejects_bool_and_non_numbers(monkeypatch, token_env):
    row = _resolution_row(0, produced_at="2026-10-15T10:00:00Z")
    row["meta"]["duration_s"] = True

    def fake_urlopen(req, timeout=None):
        return _FakeResponse({"signals": [row], "count": 1, "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_finished_runs(dt.datetime(2026, 10, 1), until=dt.datetime(2026, 10, 16))[0]
    assert got.duration_s is None

    row["meta"]["duration_s"] = "205"
    got = library_client.list_finished_runs(dt.datetime(2026, 10, 1), until=dt.datetime(2026, 10, 16))[0]
    assert got.duration_s is None


def test_list_finished_runs_sends_repo_as_a_query_param(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["params"] = urllib.parse.parse_qsl(urllib.parse.urlsplit(req.full_url).query)
        return _FakeResponse({"signals": [], "count": 0, "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.list_finished_runs(dt.datetime(2026, 10, 1), repo="convivy-orient")
    assert ("repo", "convivy-orient") in seen["params"]


def test_list_finished_runs_repeats_repo_for_a_list(monkeypatch, token_env):
    seen = {}

    def _fake(path, params=None, **kw):
        seen["params"] = params
        return {"signals": [], "truncated": False}
    monkeypatch.setattr(library_client, "_request", _fake)
    library_client.list_finished_runs(dt.datetime(2026, 10, 1), repo=["library", "knowledge"])
    assert seen["params"]["repo"] == ["library", "knowledge"]


def test_cost_rollup_by_project_sums_usd_and_counts_every_run_including_unknown_cost():
    """A fixture where projects' costs differ (CQ·154's own DoD language),
    plus a run whose cost is unknown — it must still count toward `runs`
    without moving `cost_usd`."""
    def run(product, cost_usd):
        cost = None if cost_usd is None else library_client.FinishedRunCost(
            usd=cost_usd, tokens=None, by_model=None)
        return library_client.FinishedRun(
            signal_id=f"{product}-{cost_usd}", product=product, run="r", persona=None,
            repo=product, work_item=None, model="m", cost=cost, outcome=None,
            produced_at=None, ingested_at=dt.datetime(2026, 10, 15))

    rollup = library_client.cost_rollup_by_project([
        run("alpha", 1.5), run("alpha", 2.5), run("alpha", None), run("beta", 3.0),
    ])
    assert rollup["alpha"] == {"cost_usd": 4.0, "runs": 3}
    assert rollup["beta"] == {"cost_usd": 3.0, "runs": 1}


# --- the protocol header, the credential, the timeout ------------------------


def test_every_request_carries_the_protocol_header_and_bearer_token(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["headers"] = dict(req.headers)
        seen["timeout"] = timeout
        return _FakeResponse({"items": [], "count": 0, "total": 0,
                              "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.list_issue_items()

    assert seen["headers"]["Library-protocol"] == str(library_client.PROTOCOL_VERSION)
    assert seen["headers"]["Authorization"] == "Bearer test-token"
    assert seen["timeout"] == library_client.TIMEOUT


def test_credential_falls_back_to_the_token_file(monkeypatch, tmp_path):
    monkeypatch.delenv("LIBRARY_CLIENT_TOKEN", raising=False)
    token_file = tmp_path / "library-token"
    token_file.write_text("from-the-file\n")
    monkeypatch.setattr(library_client, "TOKEN_FILE", token_file)

    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["auth"] = req.headers["Authorization"]
        return _FakeResponse({"items": [], "count": 0, "total": 0,
                              "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.list_issue_items()
    assert seen["auth"] == "Bearer from-the-file"


# --- failure propagates rather than being swallowed into an empty result ----


def test_a_library_outage_raises_rather_than_returning_an_empty_list(monkeypatch, token_env):
    """The one outcome the spec calls out as worse than a 500: a page silently
    rendering "no open issues" because the Library never answered. This must
    raise, so the render path that already falls back to a static page
    (server.py's `except Exception`) is the thing that catches it — never a
    quiet empty list here."""
    def fake_urlopen(req, timeout=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.URLError):
        library_client.list_issue_items()


def test_a_timeout_raises_too(monkeypatch, token_env):
    import socket

    def fake_urlopen(req, timeout=None):
        raise socket.timeout("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(socket.timeout):
        library_client.list_issue_items()


def test_a_non_404_error_on_get_propagates(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 500, "boom", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.HTTPError):
        library_client.get_issue_item("issue_0001")


# --- signal writes: create (agent) / ack / unack (approved-client) ----------


def test_create_signal_posts_and_returns_the_id(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["method"] = req.get_method()
        seen["url"] = req.full_url
        seen["auth"] = req.headers["Authorization"]
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"id": "sig_new1"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    sid, idempotent, existing = library_client.create_signal(
        source="room", kind="room-grant-denied", actor="operator@example.com",
        product="shared", privacy_class="internal", body="wanted: X")

    assert sid == "sig_new1"
    assert idempotent is False   # no "idempotent" key in the response → False
    assert existing is None      # only populated on an idempotent hit
    assert seen["method"] == "POST"
    assert seen["url"].endswith("/signals")
    assert seen["auth"] == "Bearer test-token"  # the agent credential, not the client one
    assert seen["body"] == {"source": "room", "kind": "room-grant-denied",
                            "actor": "operator@example.com", "product": "shared",
                            "body": "wanted: X", "privacy_class": "internal"}


def test_create_signal_with_an_acting_human_carries_the_client_credential(
        both_creds, monkeypatch):
    """The whole of the fix. The Library's `attested_human` refuses
    `acting_human` from anything but an approved client, so sending the field
    under the agent credential is a 403 rather than a recorded capture — which
    is what every attempt would have been, since the field could not be sent at
    all before this.

    Both halves are asserted together on purpose: the field without the
    credential is refused, and the credential without the field records nobody,
    so either one alone is the bug.
    """
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["auth"] = req.headers["Authorization"]
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"id": "sig_att1"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    sid, idempotent, existing = library_client.create_signal(
        source="email", kind="inbound_email", actor="alice@bigco.example",
        product="commercial", privacy_class="customer",
        acting_human="operator@example.com")

    assert sid == "sig_att1"
    assert idempotent is False
    assert existing is None
    assert seen["auth"] == "Bearer CLIENT-CRED"
    assert seen["body"]["acting_human"] == "operator@example.com"


def test_create_signal_without_an_acting_human_sends_no_such_key(
        both_creds, monkeypatch):
    """Absent means absent — not an explicit null. The Library treats the key's
    PRESENCE as the request to attest (`payload.get("acting_human") is not
    None` guards its whole attestation branch), so a null would be inert today
    and is one refactor away from being read as a claim. The agent credential
    stays, which is what keeps the four capture jobs working."""
    seen = _capture(monkeypatch, {"id": "sig_plain"})
    library_client.create_signal(source="room", kind="room-grant-denied",
                                 actor="operator@example.com", product="shared")
    posts = [(url, auth) for url, auth in seen if url.endswith("/signals")]
    assert [auth for _, auth in posts] == ["Bearer AGENT-CRED"]


def test_an_empty_acting_human_raises_rather_than_travelling(both_creds, monkeypatch):
    """A caller that passed one believed it knew the person. Sending an empty
    string earns a 403 that reads as a permission problem, and dropping it
    silently records the capture as unattested with nothing saying so — so
    neither happens, and no request goes out at all."""
    def fake_urlopen(req, timeout=None):
        pytest.fail("a request was sent with an empty acting_human")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(ValueError, match="acting_human"):
        library_client.create_signal(source="note", kind="market",
                                     actor="operator@example.com", product="alpha",
                                     acting_human="   ")


def test_create_signal_surfaces_an_idempotent_dedup_hit_as_success(monkeypatch, token_env):
    """A dedup_key collision the caller could have created is the Library's
    own 200 (not an error), carrying `idempotent: true` and the EXISTING row's
    full record. Collapsing this to a bare id would make it indistinguishable
    from a fresh 201 — the regression a round of review caught in
    signal_capture_api.py, which broke github_capture.py's created-vs-
    duplicate tally and the capture form's own double-submit guard."""
    existing_row = {**_signal_row(1), "id": "sig_existing", "product": "beta",
                    "idempotent": True}

    def fake_urlopen(req, timeout=None):
        return _FakeResponse(existing_row)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    sid, idempotent, existing = library_client.create_signal(
        source="gh", kind="review_comment", actor="reviewer", product="alpha",
        dedup_key="gh:alpha:pr1:review:1")
    assert sid == "sig_existing"
    assert idempotent is True
    # existing is parsed from THIS SAME response — no second request — and
    # carries the row's REAL product, which may differ from the product the
    # caller declared (here: alpha declared, beta actual). A caller
    # checking authz against `existing.product` rather than the declared one
    # is exactly what closes the round-5 cross-product disclosure.
    assert existing is not None
    assert existing.id == "sig_existing"
    assert existing.product == "beta"


def test_create_signal_sends_content_and_produced_at_only_when_given(monkeypatch, token_env):
    """Both are sent only when the caller passes one — an existing caller
    that predates these two parameters (the four `vault_plane` capture jobs)
    must see the exact same payload it always has."""
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"id": "sig_new1"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.create_signal(source="ci", kind="test-result", actor="ci-bot",
                                 product="alpha", body="ran fine")
    assert seen["body"] == {"source": "ci", "kind": "test-result", "actor": "ci-bot",
                            "product": "alpha", "body": "ran fine"}

    library_client.create_signal(
        source="blog_migration", kind="post", actor="author@example.com",
        product="company", stream="a-post", content="full markdown text",
        produced_at="2026-01-01T00:00:00Z")
    assert seen["body"]["content"] == "full markdown text"
    assert seen["body"]["produced_at"] == "2026-01-01T00:00:00Z"


def test_create_signal_with_human_reserved_and_no_acting_human_uses_the_client_token(
        both_creds, monkeypatch):
    """`human_reserved=True` with no `acting_human` is the shape
    `bin/copy_posts_to_archives.py` writes a `post_draft` row under — an
    automated migration, not a session a human drove — and it must still
    carry the approved-client credential while sending no `acting_human`
    key at all."""
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["auth"] = req.headers["Authorization"]
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"id": "sig_draft1"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.create_signal(
        source="blog_migration", kind="post_draft", actor="author@example.com",
        product="company", stream="a-post", human_reserved=True)

    assert seen["auth"] == "Bearer CLIENT-CRED"
    assert "acting_human" not in seen["body"]


def test_get_signal_blob_requests_the_blob_route_under_each_credential(
        both_creds, monkeypatch):
    """`GET /signals/{id}/blob`, under the agent credential by default and
    the approved-client one when a `post_draft` row's blob needs
    `human_reserved=True` to be read back at all (ADR-0038). The Library
    answers this route with a `PlainTextResponse`, the stored text itself,
    so the body is returned verbatim rather than parsed as JSON."""
    seen = {}
    text = "# A Post\n\nThe full text, ünïcode included.\n"

    def fake_urlopen(req, timeout=None):
        seen["method"] = req.get_method()
        seen["url"] = req.full_url
        seen["auth"] = req.headers["Authorization"]
        return _FakeResponse(text.encode("utf-8"))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    blob = library_client.get_signal_blob("sig_0001")
    assert blob == text
    assert seen["method"] == "GET"
    assert seen["url"].endswith("/signals/sig_0001/blob")
    assert seen["auth"] == "Bearer AGENT-CRED"

    blob = library_client.get_signal_blob("sig_0002", human_reserved=True)
    assert blob == text
    assert seen["url"].endswith("/signals/sig_0002/blob")
    assert seen["auth"] == "Bearer CLIENT-CRED"


def test_latest_platform_report_reads_the_newest_signals_blob(token_env, monkeypatch):
    """CQ-183: the shared read behind security_build/warrant_build/
    velocity_build's `load()` — `GET /signals?kind=...&product=platform`
    for the newest row, then its blob, parsed as JSON."""
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        if "/blob" in req.full_url:
            return _FakeResponse(json.dumps({"overall": {"prs_reviewed": 9}}).encode("utf-8"))
        return _FakeResponse({"signals": [
            {"id": "sig_1", "source": "security-scorecard", "stream": None,
             "kind": "security-report", "actor": "security-scorecard",
             "ingested_by": "bosun-agent", "product": "platform", "body": "",
             "refs": {}, "meta": {}, "privacy_class": "internal",
             "produced_at": None, "ingested_at": "2026-07-02T12:00:00Z"},
        ], "count": 1, "total": 1, "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    data = library_client.latest_platform_report("security-report")
    assert data == {"overall": {"prs_reviewed": 9}}
    assert _query(calls[0])["kind"] == "security-report"
    assert _query(calls[0])["product"] == "platform"
    assert _query(calls[0])["limit"] == "1"
    assert calls[1].endswith("/signals/sig_1/blob")


def test_latest_platform_report_answers_none_with_nothing_recorded(token_env, monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"signals": [], "count": 0, "total": 0, "offset": 0, "truncated": False}))
    assert library_client.latest_platform_report("security-report") is None


def test_latest_platform_report_raises_on_a_library_failure(token_env, monkeypatch):
    def _raise(req, timeout=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", _raise)
    with pytest.raises(urllib.error.URLError):
        library_client.latest_platform_report("security-report")


def test_list_signals_passes_human_reserved_through(both_creds, monkeypatch):
    """`human_reserved=True` reads a `kind: post_draft` row back under the
    approved-client credential, the one caller being `--verify` reading
    back a draft revision written under it — the default stays on the
    agent credential, matching every other caller."""
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(req.headers["Authorization"])
        return _FakeResponse({"signals": [], "count": 0, "total": 0,
                              "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.list_signals()
    library_client.list_signals(human_reserved=True)

    assert seen == ["Bearer AGENT-CRED", "Bearer CLIENT-CRED"]


def test_ack_signal_posts_under_the_client_credential_and_returns_true(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["method"] = req.get_method()
        seen["url"] = req.full_url
        seen["auth"] = req.headers["Authorization"]
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"signal_id": "sig_0001", "acknowledged": True})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.ack_signal("sig_0001", acting_human="operator@example.com") is True
    assert seen["method"] == "POST"
    assert seen["url"].endswith("/signals/sig_0001/ack")
    assert seen["auth"] == "Bearer test-client-token"
    assert seen["body"] == {"acting_human": "operator@example.com"}


def test_ack_signal_404_returns_false_rather_than_raising(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.ack_signal("sig_missing", acting_human="operator@example.com") is False


def test_ack_signal_non_404_error_propagates(monkeypatch, token_env):
    """A 403 (a widened-then-narrowed credential, say) must surface loudly, not
    collapse into the same False a missing signal returns — the proxy above
    this function tells the two apart (404 vs. a 5xx it lets bubble)."""
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 403, "forbidden", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.HTTPError):
        library_client.ack_signal("sig_0001", acting_human="operator@example.com")


def test_unack_signal_uses_delete_and_the_client_credential(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["method"] = req.get_method()
        seen["auth"] = req.headers["Authorization"]
        return _FakeResponse({"signal_id": "sig_0001", "acknowledged": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.unack_signal("sig_0001", acting_human="operator@example.com") is True
    assert seen["method"] == "DELETE"
    assert seen["auth"] == "Bearer test-client-token"


def test_unack_signal_404_returns_false(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.unack_signal("sig_missing", acting_human="operator@example.com") is False


# --- not-found is a real answer, not a failure -------------------------------


def test_get_issue_item_404_is_none_not_an_exception(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.get_issue_item("issue_missing") is None


def test_get_issue_item_carries_its_thread(monkeypatch, token_env):
    row = _issue_row(1)
    row["comments"] = [{"id": "c1", "actor": "bug-investigator", "kind": "diagnosis",
                        "body": "root cause: X", "run_id": None,
                        "at": "2026-08-01T01:00:00Z"}]

    def fake_urlopen(req, timeout=None):
        return _FakeResponse(row)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    item = library_client.get_issue_item("issue_0001")
    assert item is not None
    assert len(item.comments) == 1
    assert item.comments[0].kind == "diagnosis"
    assert item.comments[0].body == "root cause: X"


def test_a_list_row_carries_no_comments(monkeypatch, token_env):
    """The list route does not inline a thread on every row — only the
    single-item route does (library_client.IssueRecord's docstring)."""
    def fake_urlopen(req, timeout=None):
        return _FakeResponse({"items": [_issue_row(1)], "count": 1, "total": 1,
                              "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_issue_items()
    assert got[0].comments == []


# --- Courses (issue_01M0TKX6DW2E1TXGN9QT6K61J5 step 2) ----------------------


def _course_row(n: int, *, entries=None) -> dict:
    """A minimal-but-complete `/courses` list-route row — every key
    `library_client._course_record` reads. `entries` defaults to bare issue id
    strings, matching what the list route actually serves (no per-entry
    detail; see `_course_detail_row` for the `/courses/{id}` shape, which adds
    `items`)."""
    return {
        "id": f"course_{n:04d}", "product": "alpha", "title": f"course {n}",
        "status": "live", "version": 1,
        "entries": entries if entries is not None else ["issue_0001", "issue_0002"],
        "created_by": "ops-mcp", "created_at": "2026-08-01T00:00:00Z",
        "updated_by": "ops-mcp", "updated_at": "2026-08-02T00:00:00Z",
    }


def _course_detail_row(n: int, *, items=None) -> dict:
    """A minimal-but-complete `/courses/{id}` row — the list row plus `items`,
    each entry's issue resolved to its full record (only `id`/`title`/`state`
    matter to `_course_record`'s resolution, but a real Library row carries
    every `IssueRecord` field)."""
    row = _course_row(n)
    default_items = [
        {"id": "issue_0001", "title": "first entry", "state": "fixed",
         "resolved_at": "2026-09-10T12:00:00Z"},
        {"id": "issue_0002", "title": "second entry", "state": "open", "maturity": "approved",
         "specification": "the plan for entry two"},
    ]
    row["entries"] = [it["id"] for it in (items if items is not None else default_items)]
    row["items"] = items if items is not None else default_items
    return row


def test_list_courses_pages_past_the_max_page_clamp(monkeypatch, token_env):
    total = 250
    rows = [_course_row(n) for n in range(total)]
    requests_made = []

    def fake_urlopen(req, timeout=None):
        requests_made.append(req)
        params = _query(req.full_url)
        offset, limit = int(params["offset"]), int(params["limit"])
        assert limit <= library_client.MAX_PAGE
        page = rows[offset:offset + limit]
        return _FakeResponse({
            "courses": page, "count": len(page), "total": total,
            "offset": offset, "truncated": offset + len(page) < total,
        })

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_courses()

    assert len(got) == total
    assert {r.id for r in got} == {f"course_{n:04d}" for n in range(total)}
    assert len(requests_made) == 2


def test_list_courses_defaults_to_status_live_and_no_product_filter(monkeypatch, token_env):
    seen_params = []

    def fake_urlopen(req, timeout=None):
        seen_params.append(_query(req.full_url))
        return _FakeResponse({"courses": [], "count": 0, "total": 0,
                              "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.list_courses()
    assert seen_params[0]["status"] == "live"
    assert "product" not in seen_params[0]

    library_client.list_courses(product="alpha", status="all")
    assert seen_params[1]["status"] == "all"
    assert seen_params[1]["product"] == "alpha"


def test_list_courses_entries_carry_ids_only_no_state_or_title(monkeypatch, token_env):
    """The list route does not resolve entries — only `get_course` does. A
    caller reading `CourseEntry.state` off a `list_courses()` row must find
    `None` there rather than a stale or wrong guess."""
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"courses": [_course_row(1)], "count": 1, "total": 1,
         "offset": 0, "truncated": False}))
    got = library_client.list_courses()
    assert [e.issue_id for e in got[0].entries] == ["issue_0001", "issue_0002"]
    assert all(e.state is None and e.title is None and e.maturity is None
               and e.resolved_at is None
               for e in got[0].entries)


def test_get_course_resolves_every_entry_to_its_state_and_title(monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        _course_detail_row(1)))
    course = library_client.get_course("course_0001")
    assert course is not None
    assert course.id == "course_0001"
    assert [e.issue_id for e in course.entries] == ["issue_0001", "issue_0002"]
    assert [e.state for e in course.entries] == ["fixed", "open"]
    assert [e.title for e in course.entries] == ["first entry", "second entry"]
    assert [e.maturity for e in course.entries] == [None, "approved"]
    assert [e.specification for e in course.entries] == [None, "the plan for entry two"]
    # `resolved_at` is the same field `IssueRecord.resolved_at` already parses off
    # `store.item_dict` — resolved here for the entry the Library marked resolved,
    # `None` for the one still open.
    assert course.entries[0].resolved_at == dt.datetime(2026, 9, 10, 12, 0, 0)
    assert course.entries[1].resolved_at is None


def test_get_course_404_is_none_not_an_exception(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.get_course("course_missing") is None


# --- base URL and timestamp parsing ------------------------------------------


def test_base_url_defaults_to_loopback_8100():
    assert library_client.BASE_URL == "http://127.0.0.1:8100"


@pytest.mark.parametrize("loopback", [
    "http://127.0.0.1:8100",
    "http://localhost:8100",
    "http://[::1]:8100",
])
def test_resolve_base_url_allows_plain_http_on_loopback(loopback):
    assert library_client._resolve_base_url(loopback) == loopback


def test_resolve_base_url_allows_https_on_a_remote_host():
    remote = "https://library.internal.example.com"
    assert library_client._resolve_base_url(remote) == remote


@pytest.mark.parametrize("remote_http", [
    "http://library.internal.example.com",
    "http://library.internal.example.com:8100",
    "http://203.0.113.10:8100",
])
def test_resolve_base_url_refuses_plain_http_on_a_remote_host(remote_http):
    """Nothing else enforces the loopback assumption TIMEOUT is sized for, so a
    misconfigured LIBRARY_BASE_URL would otherwise send the bearer token in
    cleartext over the network on every request. Refuse at startup rather than
    silently downgrading."""
    with pytest.raises(RuntimeError, match="cleartext"):
        library_client._resolve_base_url(remote_http)


def test_timestamps_parse_to_naive_utc(monkeypatch, token_env):
    row = _issue_row(1)
    row["created_at"] = "2026-08-08T20:09:32Z"
    row["claimed_at"] = "2026-08-08T21:00:00Z"

    def fake_urlopen(req, timeout=None):
        return _FakeResponse({"items": [row], "count": 1, "total": 1,
                              "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_issue_items()[0]
    assert got.created_at.isoformat() == "2026-08-08T20:09:32"
    assert got.created_at.tzinfo is None


# --- the two credentials, and the wall that depends on keeping them apart ----
#
# ADR-0038: `approved_client` is `system` ∪ {signal.ack, decision.decide}, and
# `system` holds `signal.customer`. So the approved-client credential is not a
# strictly-better token to reach for — sending an ordinary read under it opens
# the customer wall on every page this client feeds. `overnight_build._alerts`
# and `waiting_build._unacked_alerts` deleted their own privacy filters on the
# strength of Orient's credential NOT holding that capability, which is what
# makes this an enforceable boundary rather than a preference.


@pytest.fixture
def both_creds(monkeypatch, tmp_path):
    monkeypatch.delenv("LIBRARY_CLIENT_TOKEN", raising=False)
    monkeypatch.delenv("LIBRARY_HUMAN_RESERVED_TOKEN", raising=False)
    agent = tmp_path / "library-token"
    agent.write_text("AGENT-CRED\n")
    client = tmp_path / "library-client-token"
    client.write_text("CLIENT-CRED\n")
    monkeypatch.setattr(library_client, "TOKEN_FILE", agent)
    monkeypatch.setattr(library_client, "CLIENT_TOKEN_FILE", client)
    yield


def _capture(monkeypatch, body):
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append((req.full_url, req.headers["Authorization"]))
        return _FakeResponse(body)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return seen


def test_the_ack_read_is_the_only_call_that_carries_the_client_credential(
        both_creds, monkeypatch):
    """Enumerated over the client's whole read surface rather than spot-checked.

    A test that named two or three readers would go quiet the day a fourth is
    added, and a new reader written against the wrong credential is precisely
    the regression this exists to catch — it would not fail, it would silently
    widen the customer wall.
    """
    ordinary = [
        ("list_issue_items", lambda: library_client.list_issue_items(),
         {"items": [], "count": 0, "total": 0, "offset": 0, "truncated": False}),
        ("get_issue_item", lambda: library_client.get_issue_item("issue_0001"),
         _issue_row(1)),
        ("list_leases", lambda: library_client.list_leases(),
         {"leases": [], "policy": {}, "count": 0, "total": 0, "offset": 0, "truncated": False}),
        ("list_signals", lambda: library_client.list_signals(),
         {"signals": [], "count": 0, "total": 0, "offset": 0, "truncated": False}),
        ("get_signal", lambda: library_client.get_signal("sig_0001"), _signal_row(1)),
        ("signal_facets", lambda: library_client.signal_facets(),
         {"total": 0, "embedded": 0, "by_source": [], "products": []}),
    ]
    for name, call, body in ordinary:
        seen = _capture(monkeypatch, body)
        call()
        assert seen, f"{name} made no request"
        for url, auth in seen:
            assert auth == "Bearer AGENT-CRED", (
                f"{name} carried the APPROVED-CLIENT credential on an ordinary "
                f"read ({url}) — that opens signal.customer on every page fed "
                f"by this call")

    seen = _capture(monkeypatch, {"acked": []})
    library_client.signal_acks(["sig_0001"], acting_human="operator@example.com")
    assert [auth for _, auth in seen] == ["Bearer CLIENT-CRED"], (
        "the ack read must carry the approved-client credential; the agent one "
        "cannot hold signal.ack and the Library refuses it")


def test_a_missing_client_credential_names_itself_rather_than_falling_back(
        monkeypatch, tmp_path):
    """The fallback that is NOT there. Reaching for the agent token here would
    turn a missing credential into a bare 403 from the Library, with nothing
    saying which of the two was wrong."""
    monkeypatch.delenv("LIBRARY_CLIENT_TOKEN", raising=False)
    monkeypatch.delenv("LIBRARY_HUMAN_RESERVED_TOKEN", raising=False)
    agent = tmp_path / "library-token"
    agent.write_text("AGENT-CRED\n")
    monkeypatch.setattr(library_client, "TOKEN_FILE", agent)
    monkeypatch.setattr(library_client, "CLIENT_TOKEN_FILE", tmp_path / "absent")

    def fake_urlopen(req, timeout=None):
        pytest.fail("a request was sent with no approved-client credential")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(RuntimeError, match="no approved-client credential"):
        library_client.signal_acks(["sig_0001"], acting_human="operator@example.com")


# --- probe_route: the never-raising status check backing awaiting_state -----
#
# `design_system.awaiting_state` calls this at render time to re-verify a
# "waiting on the Library" claim rather than trusting a date that can silently
# go stale — two of Orient's three placeholders did exactly that. A probe
# failure must degrade the placeholder, never take the page down with it.


class _FakeStatusResponse:
    """A `urlopen` response double carrying only what `probe_route` reads —
    `.status`, not a JSON body; the paging tests above have their own fake for
    that shape."""

    def __init__(self, status: int):
        self.status = status

    def read(self):
        return b"{}"

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture(autouse=True)
def _clear_probe_cache():
    """The cache is a plain module-level dict, not reset between tests on its
    own — without this, whichever test runs first would decide every later
    test's cache hit/miss."""
    library_client._probe_cache.clear()
    yield
    library_client._probe_cache.clear()


def test_probe_route_returns_the_status(monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: _FakeStatusResponse(200))
    assert library_client.probe_route("/courses") == 200


def test_probe_route_returns_an_http_errors_status_rather_than_raising(
        monkeypatch, token_env):
    """A 404 is an answer a probe needs to be able to NAME — it is exactly
    what confirms Bosun's genuine gap (`GET /runs`) — not a failure to
    swallow into None."""
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.probe_route("/runs") == 404


def test_probe_route_returns_none_rather_than_raising_when_unreachable(
        monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.probe_route("/runs") is None


def test_probe_route_returns_none_rather_than_raising_with_no_credential(monkeypatch):
    # No token_env fixture here: conftest's autouse fixture points both
    # credential files at an empty temp dir, so _token() raises
    # FileNotFoundError before any request would even be built.
    def fake_urlopen(req, timeout=None):
        pytest.fail("a request must not be sent with no credential to sign it")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.probe_route("/runs") is None


def test_probe_route_runs_the_agent_credential_wall_like_every_other_call(
        monkeypatch, token_env):
    """The wall applies here too — no carve-out (PR #202 security review).

    `probe_route` skips `_request` because it has no use for a paged, parsed
    body, and the first version skipped `_verify_agent_credential` along with
    it. That left the module's one check that Orient's credential is not
    wider than it is written for with a documented permanent exception, in the
    one function nothing constrains to stay status-only. It is called inside
    the same `try` as everything else, so the never-raises contract is
    untouched — see the test below."""
    called = []
    monkeypatch.setattr(library_client, "_verify_agent_credential",
                        lambda: called.append(True))
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: _FakeStatusResponse(200))
    assert library_client.probe_route("/runs") == 200
    assert called == [True]


def test_probe_route_degrades_to_none_when_the_credential_wall_raises(
        monkeypatch, token_env):
    """Running the wall must not hand a placeholder the power to blank a page.

    A credential wider than Orient is written for is exactly the failure a
    probe must not inherit, so the raise lands in the same handler as a
    refused connection: the placeholder reads "unverified" and the page
    renders."""
    def boom():
        raise RuntimeError("credential wider than Orient is written for")

    monkeypatch.setattr(library_client, "_verify_agent_credential", boom)
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: _FakeStatusResponse(200))
    assert library_client.probe_route("/runs") is None


def test_probe_route_accepts_a_list_valued_param_without_raising(
        monkeypatch, token_env):
    """A list is the multi-valued shape `_request` takes for `source` and
    `kind`, and the first version of this function built its cache key
    BEFORE the `try` — so `probe_route("/signals", params={"source": [...]})`
    raised `TypeError: unhashable type: 'list'` past the handler that exists
    to make this never raise (PR #202 review). The key normalises lists to
    tuples, and `doseq=True` still sends the query the way `_request` does."""
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(req.full_url)
        return _FakeStatusResponse(200)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.probe_route(
        "/signals", params={"source": ["ci", "test"]}) == 200
    assert "source=ci" in seen[0] and "source=test" in seen[0]


def test_probe_route_degrades_rather_than_raising_on_an_unhashable_param(
        monkeypatch, token_env):
    """Every other unhashable value degrades to None instead of raising, on
    the WRITE as well as the read.

    A set builds a cache-key tuple happily and only fails when hashed, so
    guarding the read alone left the cache write to raise outside the `try` —
    the same escape as the original finding, one line further down. Nothing
    is cached under a key that never proved hashable."""
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: _FakeStatusResponse(200))
    assert library_client.probe_route(
        "/signals", params={"kind": {"a", "b"}}) is None
    assert library_client._probe_cache == {}


def test_probe_route_caches_within_the_ttl_and_makes_one_request(monkeypatch, token_env):
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        return _FakeStatusResponse(200)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.probe_route("/courses") == 200
    assert library_client.probe_route("/courses") == 200
    assert len(calls) == 1


def test_probe_route_caches_a_none_result_too(monkeypatch, token_env):
    """A down Library must not be re-probed on every render of every page
    carrying a placeholder."""
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.probe_route("/runs") is None
    assert library_client.probe_route("/runs") is None
    assert len(calls) == 1


def test_probe_route_cache_key_includes_params(monkeypatch, token_env):
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        return _FakeStatusResponse(200)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.probe_route("/signals/search", params={"q": "a"})
    library_client.probe_route("/signals/search", params={"q": "b"})
    assert len(calls) == 2, "different params must not share a cache entry"


def test_probe_route_expires_after_the_ttl(monkeypatch, token_env):
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        return _FakeStatusResponse(200)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    fake_clock = [1000.0]
    monkeypatch.setattr(library_client.time, "monotonic", lambda: fake_clock[0])
    library_client.probe_route("/courses")
    fake_clock[0] += library_client._PROBE_CACHE_TTL + 1
    library_client.probe_route("/courses")
    assert len(calls) == 2


# --- Reference documents (issue_01M08YBCDTEFJ6N9S798ERF89P step 3) ----------


def _reference_row(n: int, *, audience=None) -> dict:
    """A minimal-but-complete `/reference/documents` list-row — every key
    `library_client._reference_document` reads from the listing shape
    (confirmed against the live Library 2026-08-24: no `body`, no `snippet`,
    no `score` on this route)."""
    return {
        "id": f"proj/kind/doc-{n:04d}", "source_ref": f"projects/proj/kind/doc-{n:04d}.md",
        "kind": "reference", "project": "proj", "title": f"doc {n}",
        "status": "current", "topics": ["a", "b"],
        "audience": audience if audience is not None else ["team"],
        "last_reviewed": "2026-08-01", "updated_at": "2026-08-02T00:00:00Z",
    }


def _reference_detail_row(n: int, *, body: str = "body text", audience=None) -> dict:
    """A minimal-but-complete `/reference/documents/{id}` row — the listing
    row plus `body`, which only this route serves."""
    row = _reference_row(n, audience=audience)
    row["body"] = body
    return row


def _reference_search_row(n: int, *, snippet: str = "…snippet…", score: float = 4.2) -> dict:
    """A minimal-but-complete `/reference/search` row — the listing row plus
    `snippet` and `score`, which only this route serves."""
    row = _reference_row(n)
    row["snippet"] = snippet
    row["score"] = score
    return row


def test_list_reference_documents_pages_past_the_max_page_clamp(monkeypatch, token_env):
    total = 250
    rows = [_reference_row(n) for n in range(total)]
    requests_made = []

    def fake_urlopen(req, timeout=None):
        requests_made.append(req)
        params = _query(req.full_url)
        offset, limit = int(params["offset"]), int(params["limit"])
        assert limit <= library_client.MAX_PAGE
        page = rows[offset:offset + limit]
        return _FakeResponse({
            "documents": page, "count": len(page), "total": total,
            "offset": offset, "truncated": offset + len(page) < total,
        })

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_reference_documents(audience="team")

    assert len(got) == total
    assert {r.id for r in got} == {f"proj/kind/doc-{n:04d}" for n in range(total)}
    assert len(requests_made) == 2


def test_a_listing_row_decodes_blurb_and_body_len(monkeypatch, token_env):
    """**The `.get`-versus-strict decode is the design point, and it had no
    direct test** (review, PR #280). `tests/library_fake.py` builds a
    `ReferenceDocument` itself and never calls `_reference_document`, so these
    two lines were exercised nowhere — including in the direction of proving the
    correct case."""
    row = dict(_reference_row(1), blurb="A one-line extract.", body_len=8321)
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"documents": [row], "count": 1, "total": 1, "offset": 0, "truncated": False}))
    got = library_client.list_reference_documents(audience="team")
    assert got[0].blurb == "A one-line extract."
    assert got[0].body_len == 8321


def test_a_row_without_blurb_or_body_len_decodes_to_none(monkeypatch, token_env):
    """`/reference/search` serves neither field, so the decode has to tolerate
    their absence — a strict read would break search. This pins the tolerance as
    intentional rather than incidental, and pins what a caller sees if the
    listing ever stopped serving them: `None`, which
    `engineering_build.load_docs` renders as an empty blurb and a zero length
    rather than failing. Nothing today would notice that; this test at least
    makes the behaviour a stated one."""
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"documents": [_reference_row(1)], "count": 1, "total": 1,
         "offset": 0, "truncated": False}))
    got = library_client.list_reference_documents(audience="team")
    assert got[0].blurb is None
    assert got[0].body_len is None


def test_list_reference_documents_carries_no_body(monkeypatch, token_env):
    """The listing route deliberately omits the body — verified against the
    live Library, not assumed — so a row read off it must not fabricate one."""
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"documents": [_reference_row(1)], "count": 1, "total": 1,
         "offset": 0, "truncated": False}))
    got = library_client.list_reference_documents(audience="team")
    assert got[0].body is None
    assert got[0].snippet is None
    assert got[0].score is None


# --- the audience gate, which lives here rather than in each page -----------
#
# The Library serves the WHOLE reference corpus unfiltered — 359 of its 702
# documents are not team-audience. Before PR #205's review the entitlement check
# lived only in `reference_doc_build`, so the next page built on these functions
# would have had to know to rebuild it, and a page that forgot would have listed
# ids, titles, projects and topics for every restricted document. It is one
# function now and `audience` is a required keyword on all three readers.


def test_get_reference_document_gates_on_audience(monkeypatch, token_env):
    """A document the caller may not read is None — the SAME answer as no such
    document, so a guessed id cannot confirm one exists."""
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        _reference_detail_row(1, audience=["orient-coder"])))
    assert library_client.get_reference_document(
        "proj/kind/doc-0001", audience="team") is None


@pytest.mark.parametrize("audience", [
    [],                 # entitled to nothing
    "team",             # a bare STRING, not a list — see the bypass note below
    "teamwork",         # `"team" in "teamwork"` is True without the isinstance
    "steam-team",       # substring in the middle, same bypass
    ["Team"],           # case must match exactly
    ["teamwork"],       # a longer value this one is a prefix of
    0,                  # not a collection at all
])
def test_the_audience_gate_fails_closed_on_every_odd_shape(
        monkeypatch, token_env, audience):
    """Fail closed on anything that is not a list containing the exact value.

    An empty list, a bare string rather than a list, a different case, a value
    this one is a prefix of, and a non-collection must all be refused. The
    Library reshaping this field must never widen who can read a document.

    The bare-string cases are the ones with teeth. `_reference_document`'s
    `or []` default catches only FALSY values, so a truthy string survives to
    `_entitled` — and without its `isinstance` guard `audience in aud` becomes
    a substring test, under which `"teamwork"` and `"steam-team"` both grant
    `"team"` access. A bypass rather than a tidiness point, which is why the
    guard carries a comment saying so.

    (The missing-key and explicit-null cases are the test below — this
    fixture's `audience=None` means "use the default", so passing it here would
    be testing the fixture rather than the gate.)"""
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        _reference_detail_row(1, audience=audience)))
    assert library_client.get_reference_document(
        "proj/kind/doc-0001", audience="team") is None


@pytest.mark.parametrize("mutate", [
    lambda row: row.pop("audience"),          # key absent entirely
    lambda row: row.update(audience=None),    # key present, null
])
def test_the_audience_gate_fails_closed_when_the_field_is_absent_or_null(
        monkeypatch, token_env, mutate):
    """A Library response that omits `audience` must block, not allow. This is
    the shape a protocol change could introduce silently, so it is worth its
    own test rather than an assumption about `_reference_document`'s default."""
    row = _reference_detail_row(1)
    mutate(row)
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: _FakeResponse(row))
    assert library_client.get_reference_document(
        "proj/kind/doc-0001", audience="team") is None


def test_list_reference_documents_drops_what_the_audience_may_not_see(
        monkeypatch, token_env):
    rows = [_reference_row(1), _reference_row(2, audience=["orient-coder"]),
            _reference_row(3, audience=[]), _reference_row(4)]
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"documents": rows, "count": len(rows), "total": len(rows),
         "offset": 0, "truncated": False}))
    got = library_client.list_reference_documents(audience="team")
    assert [d.id for d in got] == ["proj/kind/doc-0001", "proj/kind/doc-0004"]


def test_search_reference_drops_what_the_audience_may_not_see(
        monkeypatch, token_env):
    """This one matters more than the listing: a search row carries a SNIPPET,
    so an unfiltered result set leaks document text rather than only metadata."""
    rows = [_reference_search_row(1), _reference_search_row(2)]
    rows[1]["audience"] = ["orient-coder"]
    rows[1]["snippet"] = "…secret agent instructions…"
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"documents": rows, "count": len(rows), "total": len(rows),
         "offset": 0, "truncated": False, "query": "x"}))
    got = library_client.search_reference("x", audience="team")
    assert [d.id for d in got] == ["proj/kind/doc-0001"]
    assert all("secret" not in (d.snippet or "") for d in got)


@pytest.mark.parametrize("call", [
    lambda: library_client.list_reference_documents(),
    lambda: library_client.get_reference_document("proj/kind/doc-0001"),
    lambda: library_client.search_reference("x"),
])
def test_audience_cannot_be_omitted(call):
    """There is deliberately no default. An optional entitlement parameter is
    the one a caller forgets, and forgetting it here is the leak."""
    with pytest.raises(TypeError):
        call()


def test_get_reference_document_carries_the_body(monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        _reference_detail_row(1, body="# Title\n\nsome text")))
    doc = library_client.get_reference_document("proj/kind/doc-0001", audience="team")
    assert doc is not None
    assert doc.id == "proj/kind/doc-0001"
    assert doc.body == "# Title\n\nsome text"


def test_get_reference_document_url_quotes_a_slash_bearing_id(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["path"] = urllib.parse.urlsplit(req.full_url).path
        return _FakeResponse(_reference_detail_row(1))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.get_reference_document("proj/kind/doc-0001", audience="team")
    assert seen["path"] == "/reference/documents/proj%2Fkind%2Fdoc-0001"


def test_get_reference_document_404_is_none_not_an_exception(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.get_reference_document("proj/kind/missing", audience="team") is None


def test_search_reference_carries_snippet_and_score(monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"documents": [_reference_search_row(1)], "count": 1, "total": 1,
         "offset": 0, "truncated": False, "query": "orient"}))
    got = library_client.search_reference("orient", audience="team")
    assert got[0].snippet == "…snippet…"
    assert got[0].score == 4.2


def test_search_reference_cap_stops_early_without_paging_past_it(monkeypatch, token_env):
    rows = [_reference_search_row(n) for n in range(50)]
    requests_made = []

    def fake_urlopen(req, timeout=None):
        requests_made.append(req)
        params = _query(req.full_url)
        offset, limit = int(params["offset"]), int(params["limit"])
        page = rows[offset:offset + limit]
        return _FakeResponse({
            "documents": page, "count": len(page), "total": len(rows),
            "offset": offset, "truncated": offset + len(page) < len(rows),
            "query": "orient",
        })

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.search_reference("orient", audience="team", cap=5)
    assert len(got) == 5
    assert len(requests_made) == 1
    seen_limit = int(_query(requests_made[0].full_url)["limit"])
    assert seen_limit == 5


def test_list_reference_topics_reads_the_unpaginated_shape(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        return _FakeResponse({"topics": [{"topic": "keel", "documents": 30},
                                         {"topic": "security", "documents": 26}],
                              "count": 2})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_reference_topics()
    assert [(t.topic, t.documents) for t in got] == [("keel", 30), ("security", 26)]


# --- knowledge-commit history (CQ·165, issue_01M57NS8PJRTWJ9H6ZHHYB3BFN) -----


def _history_row(*, commit="abc1234", committed_at="2026-10-18T12:00:00Z",
                 doc_id="proj/kind/doc-1", title="A doc", status="modified",
                 subject="Update the thing", source_ref=None) -> dict:
    return {"commit": commit, "committed_at": committed_at, "doc_id": doc_id,
            "title": title, "status": status, "subject": subject,
            "source_ref": source_ref}


def test_list_knowledge_history_reads_params_and_rows(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["params"] = _query(req.full_url)
        return _FakeResponse({"history": [_history_row()]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_knowledge_history("convivy-orient", limit=8)
    assert seen["params"] == {"project": "convivy-orient", "limit": "8"}
    assert len(got) == 1
    row = got[0]
    assert row.commit == "abc1234"
    assert row.committed_at == dt.datetime(2026, 10, 18, 12, 0, 0)
    assert row.doc_id == "proj/kind/doc-1"
    assert row.title == "A doc"
    assert row.status == "modified"
    assert row.subject == "Update the thing"
    assert row.source_ref is None


def test_list_knowledge_history_several_documents_in_one_commit(monkeypatch, token_env):
    """One commit touching several documents returns several rows — the
    shape a caller groups by `commit` to render, per the route's contract."""
    rows = [
        _history_row(commit="c1", doc_id="proj/kind/a", title="A", subject="Big commit"),
        _history_row(commit="c1", doc_id="proj/kind/b", title="B", subject="Big commit"),
        _history_row(commit="c0", doc_id="proj/kind/c", title="C", subject="Earlier commit"),
    ]
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: _FakeResponse({"history": rows}))
    got = library_client.list_knowledge_history("convivy-orient", limit=8)
    assert [r.commit for r in got] == ["c1", "c1", "c0"]
    assert [r.doc_id for r in got] == ["proj/kind/a", "proj/kind/b", "proj/kind/c"]


def test_list_knowledge_history_null_doc_id_carries_source_ref(monkeypatch, token_env):
    """A path with no index row (a deleted document, the old half of a
    rename, or a kind the index never holds, such as a profile YAML) arrives
    with `doc_id: null` and `source_ref` set — measured on the live route,
    2026-10-18 (issue thread note)."""
    row = _history_row(doc_id=None, title=None,
                       source_ref="projects/convivy-orient/profiles/daytime.yaml",
                       status="modified")
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: _FakeResponse({"history": [row]}))
    got = library_client.list_knowledge_history("convivy-orient", limit=8)
    assert len(got) == 1
    assert got[0].doc_id is None
    assert got[0].source_ref == "projects/convivy-orient/profiles/daytime.yaml"
    assert got[0].status == "modified"


def test_list_knowledge_history_400_is_an_empty_list(monkeypatch, token_env):
    """A 400 — an unknown project, or (given Orient's unbound token) one out
    of this call's own scope — collapses into an empty list, the same
    not-found/out-of-scope collapse `get_issue_item` makes, rather than
    raising. The caller cannot and must not tell the two apart."""
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 400, "unknown project", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.list_knowledge_history("not-a-project", limit=8) == []


def test_list_knowledge_history_503_raises(monkeypatch, token_env):
    """A git failure on the Library's side (503) must read as "unavailable",
    never as an empty list — this module's "failure is not caught" rule
    applies here exactly as everywhere else in it."""
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 503, "git failure", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.HTTPError):
        library_client.list_knowledge_history("convivy-orient", limit=8)


# --- reference-document coordination (issue_01M0TKX6DW2E1TXGN9QT6K61J5 §4) ---


def _checkout_row(*, doc_id="proj/kind/doc-1", holder="operator@example.com",
                  expires_at="2026-08-25T18:00:00Z"):
    return {"id": "chk_0001", "doc_id": doc_id, "holder": holder, "run_id": None,
            "taken_at": "2026-08-25T17:00:00Z", "heartbeat_at": "2026-08-25T17:00:00Z",
            "expires_at": expires_at, "released_at": None, "release_reason": None,
            "released_by": None}


def _http_error(status: int, body: dict) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "http://x", status, "refused", {}, io.BytesIO(json.dumps(body).encode()))


def test_get_reference_checkout_reads_a_live_lock(monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"doc_id": "proj/kind/doc-1", "checkout": _checkout_row(), "policy": {}}))
    got = library_client.get_reference_checkout("proj/kind/doc-1")
    assert got.holder == "operator@example.com"


def test_get_reference_checkout_is_none_when_free(monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"doc_id": "proj/kind/doc-1", "checkout": None, "policy": {}}))
    assert library_client.get_reference_checkout("proj/kind/doc-1") is None


def test_get_reference_checkout_404_is_none(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.get_reference_checkout("proj/kind/missing") is None


def test_checkout_reference_document_sends_owner_as_holder(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["path"] = urllib.parse.urlsplit(req.full_url).path
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"checkout": _checkout_row(), "policy": {}})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.checkout_reference_document(
        "proj/kind/doc-1", holder="operator@example.com")
    assert seen["path"] == "/reference/documents/proj%2Fkind%2Fdoc-1/checkout"
    assert seen["body"] == {"owner": "operator@example.com"}
    assert got.holder == "operator@example.com"


def test_checkout_reference_document_conflict_carries_the_holder(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise _http_error(409, {
            "error": "already checked out",
            "checkout": _checkout_row(holder="someone-else@example.com"),
            "hint": "an agent may reclaim a checkout whose holder is gone",
        })

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(library_client.ReferenceCheckoutConflict) as exc:
        library_client.checkout_reference_document("proj/kind/doc-1", holder="operator@example.com")
    assert exc.value.checkout.holder == "someone-else@example.com"


def test_checkout_reference_document_503_is_writes_not_enabled(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise _http_error(503, {"error": "the Library is not the write path yet",
                                "hint": "read-only shadow"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(library_client.ReferenceWritesNotEnabled):
        library_client.checkout_reference_document("proj/kind/doc-1", holder="operator@example.com")


def test_checkout_reference_document_other_failure_raises_plain(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.HTTPError):
        library_client.checkout_reference_document("proj/kind/missing", holder="operator@example.com")


def test_heartbeat_reference_checkout_refreshes(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["path"] = urllib.parse.urlsplit(req.full_url).path
        return _FakeResponse({"checkout": _checkout_row(), "policy": {}})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.heartbeat_reference_checkout("proj/kind/doc-1", holder="operator@example.com")
    assert seen["path"] == "/reference/documents/proj%2Fkind%2Fdoc-1/heartbeat"
    assert got.holder == "operator@example.com"


def test_heartbeat_reference_checkout_404_is_none(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise _http_error(404, {"error": "holds no live checkout"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.heartbeat_reference_checkout(
        "proj/kind/doc-1", holder="operator@example.com") is None


def test_heartbeat_reference_checkout_503_is_writes_not_enabled(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise _http_error(503, {"error": "the Library is not the write path yet"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(library_client.ReferenceWritesNotEnabled):
        library_client.heartbeat_reference_checkout("proj/kind/doc-1", holder="operator@example.com")


def test_checkin_reference_document_releases(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["path"] = urllib.parse.urlsplit(req.full_url).path
        return _FakeResponse({"checkout": _checkout_row()})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.checkin_reference_document("proj/kind/doc-1", holder="operator@example.com")
    assert seen["path"] == "/reference/documents/proj%2Fkind%2Fdoc-1/checkin"
    assert got.holder == "operator@example.com"


def test_checkin_reference_document_409_is_none(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise _http_error(409, {"error": "not checked out"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.checkin_reference_document(
        "proj/kind/doc-1", holder="operator@example.com") is None


def test_checkin_reference_document_503_is_writes_not_enabled(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise _http_error(503, {"error": "the Library is not the write path yet"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(library_client.ReferenceWritesNotEnabled):
        library_client.checkin_reference_document("proj/kind/doc-1", holder="operator@example.com")


def test_check_reference_admission_reports_frontmatter_errors(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["path"] = urllib.parse.urlsplit(req.full_url).path
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"may_land": False, "errors": ["missing required field: title"]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.check_reference_admission({"id": "proj/kind/doc-1"},
                                                   owner="operator@example.com")
    assert seen["path"] == "/reference/admission"
    assert seen["body"] == {"frontmatter": {"id": "proj/kind/doc-1"},
                            "owner": "operator@example.com"}
    assert got.may_land is False
    assert got.errors == ["missing required field: title"]


def test_check_reference_admission_passing_frontmatter(monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"may_land": True, "errors": []}))
    got = library_client.check_reference_admission({"id": "proj/kind/doc-1"},
                                                   owner="operator@example.com")
    assert got.may_land is True
    assert got.errors == []


def test_check_reference_admission_cannot_be_called_without_an_owner():
    """Once the Library makes its checkout clause unconditional
    (issue_01M19QW42CFK7TDZCKWK18ECY5), a request with no `owner` is refused, so
    every KB-editor save would fail. A keyword with no default turns an omitted
    owner into a TypeError at the call site instead of a refused save in
    production."""
    with pytest.raises(TypeError):
        library_client.check_reference_admission({"id": "proj/kind/doc-1"})


# --- Tool policy (ADR-0048) — read half (issue_01M1F1DT9SM5V17BF4AV8FTTN2) --


def _policy_row(*, explicit=None, connectors=None, builtins=None, default="allow",
                version=0, agent="scout", crew="test", model="claude-sonnet-5"):
    """A minimal-but-complete `GET /policy/resolve`-shaped row, measured
    against the running Library 2026-09-02 (zero rows in the policy table:
    `explicit` empty, `default` "allow")."""
    return {
        "agent": agent, "crew": crew, "model": model,
        "explicit": explicit if explicit is not None else {},
        "connector_servers": connectors if connectors is not None else [
            "claude_ai_Gmail", "claude_ai_Google_Calendar", "claude_ai_Google_Drive",
            "claude_ai_Notion", "claude_ai_Resy", "claude_ai_Slack",
            "claude_ai_Spotify", "claude_ai_Uber_Eats"],
        "exfiltration_builtins": builtins if builtins is not None else [
            "DesignSync", "RemoteTrigger", "WebFetch"],
        "default": default, "version": version,
    }


def test_resolve_policy_request_and_response_shape(monkeypatch, token_env):
    """Shape measured against the running Library 2026-09-02: eight connector
    servers, three exfiltration built-ins, an empty `explicit` map and
    `default: "allow"` — the live policy table holds zero rows."""
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["path"] = urllib.parse.urlsplit(req.full_url).path
        seen["params"] = _query(req.full_url)
        return _FakeResponse(_policy_row())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.resolve_policy("scout", "test", "claude-sonnet-5")

    assert seen["path"] == "/policy/resolve"
    assert seen["params"] == {"agent": "scout", "crew": "test", "model": "claude-sonnet-5"}
    assert got.agent == "scout"
    assert got.crew == "test"
    assert got.model == "claude-sonnet-5"
    assert got.explicit == {}
    assert got.connector_servers == [
        "claude_ai_Gmail", "claude_ai_Google_Calendar", "claude_ai_Google_Drive",
        "claude_ai_Notion", "claude_ai_Resy", "claude_ai_Slack",
        "claude_ai_Spotify", "claude_ai_Uber_Eats"]
    assert got.exfiltration_builtins == ["DesignSync", "RemoteTrigger", "WebFetch"]
    assert got.default == "allow"
    assert got.version == 0


def test_resolve_policy_strips_whitespace_before_sending(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["params"] = _query(req.full_url)
        return _FakeResponse(_policy_row())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.resolve_policy(" scout ", "test\t", "\nclaude-sonnet-5")

    assert seen["params"] == {"agent": "scout", "crew": "test", "model": "claude-sonnet-5"}


@pytest.mark.parametrize("field", ["agent", "crew", "model"])
def test_resolve_policy_raises_locally_on_empty_after_strip(field, monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise AssertionError("must not make a request for a value empty after stripping")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    kwargs = {"agent": "scout", "crew": "test", "model": "claude-sonnet-5"}
    kwargs[field] = "   "
    with pytest.raises(ValueError, match=field):
        library_client.resolve_policy(**kwargs)


def test_policy_resolution_decision_prefers_an_explicit_override(monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        _policy_row(explicit={"WebFetch": "allow"})))
    got = library_client.resolve_policy("scout", "test", "claude-sonnet-5")
    assert got.decision("WebFetch") == "allow"


def test_policy_resolution_decision_denies_an_unlisted_connector_server(monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        _policy_row()))
    got = library_client.resolve_policy("scout", "test", "claude-sonnet-5")
    assert got.decision("claude_ai_Gmail") == "deny"


def test_policy_resolution_decision_denies_an_unlisted_exfiltration_builtin(
        monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        _policy_row()))
    got = library_client.resolve_policy("scout", "test", "claude-sonnet-5")
    assert got.decision("WebFetch") == "deny"


def test_policy_resolution_decision_falls_back_to_default_otherwise(monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        _policy_row(default="allow")))
    got = library_client.resolve_policy("scout", "test", "claude-sonnet-5")
    assert got.decision("kb") == "allow"


def test_policy_resolution_decision_falls_back_to_a_non_default_default(monkeypatch, token_env):
    """`default` rides the wire rather than being hardcoded `"allow"` here —
    this proves `.decision` reads it rather than assuming it."""
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        _policy_row(default="deny")))
    got = library_client.resolve_policy("scout", "test", "claude-sonnet-5")
    assert got.decision("kb") == "deny"


# --- Tool policy (ADR-0048) — write half (issue_01M1F1ENN8P6RD4W3SJJ04HR45) --


def _write_response(**over):
    base = {"agent": "scout", "crew": "test", "model": "claude-sonnet-5",
            "target": "WebFetch", "decision": "deny", "acting_human": "operator@example.com",
            "attested_by": "orient", "version": 1}
    base.update(over)
    return base


def test_write_policy_puts_under_the_client_credential(monkeypatch, token_env):
    """`PUT /policy`, not POST — and the APPROVED-CLIENT credential, matching
    every other route the Library reserves for a verified human
    (`ack_signal`, `create_signal(acting_human=...)`)."""
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["method"] = req.get_method()
        seen["url"] = req.full_url
        seen["auth"] = req.headers["Authorization"]
        seen["body"] = json.loads(req.data)
        return _FakeResponse(_write_response())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.write_policy(
        agent="scout", crew="test", model="claude-sonnet-5", target="WebFetch",
        decision="deny", acting_human="operator@example.com")

    assert seen["method"] == "PUT"
    assert seen["url"].endswith("/policy")
    assert seen["auth"] == "Bearer test-client-token"
    assert seen["body"] == {
        "agent": "scout", "crew": "test", "model": "claude-sonnet-5",
        "target": "WebFetch", "decision": "deny", "acting_human": "operator@example.com"}
    assert got == _write_response()


@pytest.mark.parametrize("field", ["agent", "crew", "model", "target", "decision", "acting_human"])
def test_write_policy_raises_locally_on_an_empty_field(field, monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise AssertionError("must not make a request for a field empty after stripping")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    kwargs = {"agent": "scout", "crew": "test", "model": "claude-sonnet-5",
              "target": "WebFetch", "decision": "deny", "acting_human": "operator@example.com"}
    kwargs[field] = "   "
    with pytest.raises(ValueError, match=field):
        library_client.write_policy(**kwargs)


def test_write_policy_does_not_run_the_agent_credential_check(monkeypatch, token_env):
    """`human_reserved=True` skips `_verify_agent_credential` — the same
    property `test_a_human_reserved_call_does_not_run_the_check` pins for the
    signal-ack pair, and pinned the same way: `/whoami` is given an answer
    that would FAIL the check (`signal.customer` present), so if the write
    path ever asked it, this test would see a raised `RuntimeError` rather
    than silently passing."""
    monkeypatch.setattr(library_client, "_AGENT_CREDENTIAL_VERIFIED", False)
    fake, seen = _whoami_first(["signal.read", "signal.customer"],
                               lambda req: _FakeResponse(_write_response()),
                               kind="approved_client")
    monkeypatch.setattr(urllib.request, "urlopen", fake)

    library_client.write_policy(
        agent="scout", crew="test", model="claude-sonnet-5", target="WebFetch",
        decision="deny", acting_human="operator@example.com")
    assert seen == ["/policy"]  # the write only — no /whoami check


# --- extra read-dir grants (Library-Protocol 1.5, CQ·211,
# issue_01M8CHG5M26XAYPH4B1828B537) ------------------------------------------


def _read_dir_row(n: int, agent="scout", crew="photo-captioner"):
    return {"agent": agent, "crew": crew, "path": f"/srv/archive/box-{n}",
            "created_by": "operator@example.com", "created_at": "2026-11-01T00:00:00Z"}


def test_list_read_dirs_sends_protocol_1_5_and_narrows_by_agent_and_crew(
        monkeypatch, token_env):
    """Read under the APPROVED-CLIENT credential: the Library gates `GET
    /policy/read-dirs` like a write (`policy.write` plus `kind ==
    "approved_client"`, library#399), so the agent credential is refused 403."""
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["auth"] = req.headers["Authorization"]
        seen["protocol"] = req.headers["Library-protocol"]
        seen["params"] = _query(req.full_url)
        return _FakeResponse({"rows": [_read_dir_row(0)], "count": 1, "total": 1,
                              "offset": 0, "truncated": False, "version": 1})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_read_dirs(agent="scout", crew="photo-captioner")

    assert seen["auth"] == "Bearer test-client-token"
    assert seen["protocol"] == "1.5"
    assert seen["params"]["agent"] == "scout"
    assert seen["params"]["crew"] == "photo-captioner"
    assert len(got) == 1
    assert got[0].path == "/srv/archive/box-0"
    assert got[0].created_by == "operator@example.com"


def test_list_read_dirs_pages_to_completion(monkeypatch, token_env):
    """A page rendering one pair's grants must not silently drop rows past
    the Library's own 200-row page cap — the same concern `_page_all` exists
    for, walked by hand here because this route needs the 1.5 override."""
    pages = [
        {"rows": [_read_dir_row(0)], "count": 1, "total": 2, "offset": 0,
         "truncated": True, "version": 3},
        {"rows": [_read_dir_row(1)], "count": 1, "total": 2, "offset": 1,
         "truncated": False, "version": 3},
    ]

    def fake_urlopen(req, timeout=None):
        return _FakeResponse(pages.pop(0))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_read_dirs(agent="scout", crew="photo-captioner")
    assert [g.path for g in got] == ["/srv/archive/box-0", "/srv/archive/box-1"]


@pytest.mark.parametrize("field", ["agent", "crew"])
def test_list_read_dirs_raises_locally_on_empty_after_strip(field, monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise AssertionError("must not make a request for a value empty after stripping")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    kwargs = {"agent": "scout", "crew": "photo-captioner"}
    kwargs[field] = "   "
    with pytest.raises(ValueError, match=field):
        library_client.list_read_dirs(**kwargs)


def _read_dir_write_response(**over):
    base = {"agent": "scout", "crew": "photo-captioner", "path": "/srv/archive/box-0",
            "created_by": "operator@example.com", "created_at": "2026-11-01T00:00:00Z",
            "acting_human": "operator@example.com", "attested_by": "orient", "version": 2}
    base.update(over)
    return base


def test_add_read_dir_puts_under_the_client_credential_at_protocol_1_5(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["method"] = req.get_method()
        seen["url"] = req.full_url
        seen["auth"] = req.headers["Authorization"]
        seen["protocol"] = req.headers["Library-protocol"]
        seen["body"] = json.loads(req.data)
        return _FakeResponse(_read_dir_write_response())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.add_read_dir(
        agent="scout", crew="photo-captioner", path="/srv/archive/box-0",
        acting_human="operator@example.com")

    assert seen["method"] == "PUT"
    assert seen["url"].endswith("/policy/read-dirs")
    assert seen["auth"] == "Bearer test-client-token"
    assert seen["protocol"] == "1.5"
    assert seen["body"] == {
        "agent": "scout", "crew": "photo-captioner", "path": "/srv/archive/box-0",
        "acting_human": "operator@example.com"}
    assert got == _read_dir_write_response()


@pytest.mark.parametrize("field", ["agent", "crew", "acting_human"])
def test_add_read_dir_raises_locally_on_an_empty_field(field, monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise AssertionError("must not make a request for a field empty after stripping")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    kwargs = {"agent": "scout", "crew": "photo-captioner", "path": "/srv/archive/box-0",
              "acting_human": "operator@example.com"}
    kwargs[field] = "   "
    with pytest.raises(ValueError, match=field):
        library_client.add_read_dir(**kwargs)


@pytest.mark.parametrize("func, method", [("add_read_dir", "PUT"), ("remove_read_dir", "DELETE")])
@pytest.mark.parametrize("path", [None, 123, "   "])
def test_a_missing_non_string_or_blank_path_is_sent_for_the_library_to_word(
        func, method, path, monkeypatch, token_env):
    """Every path rule, "not a string" and "empty" included, is the Library's
    to enforce and word (Library-Protocol 1.5). A local `.strip()` on a
    non-string used to raise AttributeError, which the API route reported as
    "the Library was unreachable" (review of PR 468)."""
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["method"] = req.get_method()
        seen["body"] = json.loads(req.data)
        raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {},
                                     io.BytesIO(b'{"detail": "path is not a string"}'))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(library_client.ReadDirRefused):
        getattr(library_client, func)(agent="scout", crew="photo-captioner", path=path,
                                      acting_human="operator@example.com")
    assert seen["method"] == method
    assert seen["body"]["path"] == path


def test_add_read_dir_400_raises_read_dir_refused_with_the_librarys_wording(
        monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise _raw_http_error(400, json.dumps(
            {"error": "path must have at least three components"}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(library_client.ReadDirRefused) as caught:
        library_client.add_read_dir(
            agent="scout", crew="photo-captioner", path="/x",
            acting_human="operator@example.com")
    assert caught.value.status == 400
    assert "three components" in caught.value.message


def test_add_read_dir_403_is_not_dressed_up_as_a_refusal(monkeypatch, token_env):
    """A stale approved-client credential must surface loudly, not collapse
    into the same shape a malformed path produces — `policy_api.py` treats a
    403 here as a deployment fault, never a caller refusal, the same split
    `write_policy`'s own 403 gets."""
    def fake_urlopen(req, timeout=None):
        raise _raw_http_error(403, b"forbidden")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.HTTPError):
        library_client.add_read_dir(
            agent="scout", crew="photo-captioner", path="/srv/archive/box-0",
            acting_human="operator@example.com")


def test_add_read_dir_does_not_run_the_agent_credential_check(monkeypatch, token_env):
    monkeypatch.setattr(library_client, "_AGENT_CREDENTIAL_VERIFIED", False)
    fake, seen = _whoami_first(["signal.read", "signal.customer"],
                               lambda req: _FakeResponse(_read_dir_write_response()),
                               kind="approved_client")
    monkeypatch.setattr(urllib.request, "urlopen", fake)

    library_client.add_read_dir(
        agent="scout", crew="photo-captioner", path="/srv/archive/box-0",
        acting_human="operator@example.com")
    assert seen == ["/policy/read-dirs"]  # the write only — no /whoami check


def test_remove_read_dir_deletes_under_the_client_credential_at_protocol_1_5(
        monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["method"] = req.get_method()
        seen["protocol"] = req.headers["Library-protocol"]
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"agent": "scout", "crew": "photo-captioner",
                              "path": "/srv/archive/box-0",
                              "acting_human": "operator@example.com", "version": 3})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.remove_read_dir(
        agent="scout", crew="photo-captioner", path="/srv/archive/box-0",
        acting_human="operator@example.com")

    assert seen["method"] == "DELETE"
    assert seen["protocol"] == "1.5"
    assert seen["body"] == {
        "agent": "scout", "crew": "photo-captioner", "path": "/srv/archive/box-0",
        "acting_human": "operator@example.com"}
    assert got["version"] == 3


def test_remove_read_dir_404_returns_none(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.remove_read_dir(
        agent="scout", crew="photo-captioner", path="/srv/archive/box-0",
        acting_human="operator@example.com") is None


def test_remove_read_dir_400_raises_read_dir_refused(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise _raw_http_error(400, json.dumps({"error": "path is relative"}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(library_client.ReadDirRefused) as caught:
        library_client.remove_read_dir(
            agent="scout", crew="photo-captioner", path="x",
            acting_human="operator@example.com")
    assert "relative" in caught.value.message


@pytest.mark.parametrize("field", ["agent", "crew", "acting_human"])
def test_remove_read_dir_raises_locally_on_an_empty_field(field, monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise AssertionError("must not make a request for a field empty after stripping")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    kwargs = {"agent": "scout", "crew": "photo-captioner", "path": "/srv/archive/box-0",
              "acting_human": "operator@example.com"}
    kwargs[field] = "   "
    with pytest.raises(ValueError, match=field):
        library_client.remove_read_dir(**kwargs)


# --- the Library's own roster (CQ·158) --------------------------------------


def _roster_row(name: str, source_doc=None):
    return {"name": name, "source_doc": source_doc}


def test_list_roster_reads_one_unpaged_response_with_no_params(monkeypatch, token_env):
    """The Library's `GET /roster` answers `{"agents": [...], "count": n}` and
    refuses any query parameter, so the client sends none and reads `agents`."""
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(req.full_url)
        return _FakeResponse({"agents": [
            _roster_row("coder"),
            _roster_row("scout", source_doc="agent-platform/agents/scout")], "count": 2})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_roster()
    assert len(seen) == 1 and seen[0].endswith("/roster")
    assert [r.name for r in got] == ["coder", "scout"]
    assert got[0].source_doc is None
    assert got[1].source_doc == "agent-platform/agents/scout"


def test_list_roster_reads_on_the_agent_credential(monkeypatch, token_env):
    """An ordinary read, not one of the human-reserved writes — matching
    `list_profiles`."""
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["auth"] = req.headers["Authorization"]
        return _FakeResponse({"agents": [_roster_row("coder")], "count": 1})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.list_roster()
    assert seen["auth"] == "Bearer test-token"


# --- an agent-wide model setting (Library-Protocol 1.6, CQ·158) ------------


def _setting_row(agent="coder", model="claude-sonnet-5", acting_human="operator@example.com",
                 reason=None, set_at="2026-11-20T18:00:00Z"):
    return {"agent": agent, "scope": "everywhere", "project": None, "model": model,
            "reason": reason, "acting_human": acting_human, "set_by_client": "convivy-orient",
            "set_at": set_at}


def test_set_agent_model_posts_project_null_under_the_client_credential_at_protocol_1_6(
        monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["method"] = req.get_method()
        seen["url"] = req.full_url
        seen["auth"] = req.headers["Authorization"]
        seen["protocol"] = req.headers["Library-protocol"]
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"setting": _setting_row()})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.set_agent_model(
        "coder", model="claude-sonnet-5", acting_human="operator@example.com",
        reason="the usual")

    assert seen["method"] == "POST"
    assert seen["url"].endswith("/agents/coder/model")
    assert seen["auth"] == "Bearer test-client-token"
    assert seen["protocol"] == "1.6"
    assert seen["body"] == {"project": None, "model": "claude-sonnet-5",
                            "acting_human": "operator@example.com", "reason": "the usual"}
    assert got.agent == "coder"
    assert got.scope == "everywhere"
    assert got.model == "claude-sonnet-5"


def test_clear_agent_model_sends_model_null(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"setting": None, "cleared": _setting_row()})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.clear_agent_model("coder", acting_human="operator@example.com")

    assert seen["body"] == {"project": None, "model": None, "acting_human": "operator@example.com"}
    assert got.agent == "coder"


def test_clear_agent_model_404_no_setting_returns_none(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise _raw_http_error(404, json.dumps({"reason": "no_setting"}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.clear_agent_model("coder", acting_human="operator@example.com") is None


def test_clear_agent_model_404_unknown_agent_raises_agent_model_refused(monkeypatch, token_env):
    """A 404 is not always `no_setting` — an agent with no row on the
    Library's own roster also answers 404, and that one must raise rather
    than read as an idempotent clear."""
    def fake_urlopen(req, timeout=None):
        raise _raw_http_error(404, json.dumps({"reason": "unknown_agent",
                                               "error": "no such roster agent"}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(library_client.AgentModelRefused) as caught:
        library_client.clear_agent_model("coder", acting_human="operator@example.com")
    assert caught.value.status == 404
    assert "no such roster agent" in caught.value.message


def test_set_agent_model_403_raises_agent_model_refused_with_the_librarys_wording(
        monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise _raw_http_error(403, json.dumps(
            {"reason": "fable_default_refused",
             "error": "an agent-wide setting may not name claude-fable-5-2"}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(library_client.AgentModelRefused) as caught:
        library_client.set_agent_model(
            "coder", model="claude-fable-5-2", acting_human="operator@example.com")
    assert caught.value.status == 403
    assert "claude-fable-5-2" in caught.value.message


def test_set_agent_model_500_propagates_as_the_fault_it_is(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise _raw_http_error(500, b"internal error")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.HTTPError):
        library_client.set_agent_model(
            "coder", model="claude-sonnet-5", acting_human="operator@example.com")


# --- CQ·159: narrowing an agent model setting to one project ---------------


def test_set_agent_model_sends_the_given_project_slug(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"setting": _setting_row()})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.set_agent_model(
        "coder", model="claude-sonnet-5", acting_human="operator@example.com", project="alpha")
    assert seen["body"] == {"project": "alpha", "model": "claude-sonnet-5",
                            "acting_human": "operator@example.com"}


def test_set_agent_model_defaults_project_to_null(monkeypatch, token_env):
    """Unchanged from before CQ·159: a caller naming no `project` still
    narrows nothing."""
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"setting": _setting_row()})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.set_agent_model(
        "coder", model="claude-sonnet-5", acting_human="operator@example.com")
    assert seen["body"]["project"] is None


def test_clear_agent_model_sends_the_given_project_slug(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"setting": None, "cleared": _setting_row()})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.clear_agent_model(
        "coder", acting_human="operator@example.com", project="beta")
    assert seen["body"] == {"project": "beta", "model": None, "acting_human": "operator@example.com"}


def test_a_project_unknown_project_refusal_raises_agent_model_refused_at_400(
        monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise _raw_http_error(400, json.dumps(
            {"reason": "unknown_project",
             "error": 'unknown project "nope"; known: alpha, beta'}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(library_client.AgentModelRefused) as caught:
        library_client.set_agent_model(
            "coder", model="claude-sonnet-5", acting_human="operator@example.com", project="nope")
    assert caught.value.status == 400
    assert "unknown project" in caught.value.message


def test_a_registry_unavailable_refusal_raises_agent_model_refused_at_503_not_propagating(
        monkeypatch, token_env):
    """A 503 here is a refusal, not the fault a bare 5xx would be
    (`_agent_model_post`'s own docstring) — the Library's project registry
    being unreadable is a condition `agent_model_api.py` carries to the
    caller rather than letting propagate as a 500."""
    def fake_urlopen(req, timeout=None):
        raise _raw_http_error(503, json.dumps(
            {"reason": "registry_unavailable",
             "error": "the project registry is unavailable"}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(library_client.AgentModelRefused) as caught:
        library_client.set_agent_model(
            "coder", model="claude-sonnet-5", acting_human="operator@example.com", project="alpha")
    assert caught.value.status == 503
    assert "registry is unavailable" in caught.value.message


def test_list_model_settings_pages_to_completion_under_the_client_credential(
        monkeypatch, token_env):
    pages = [
        {"rows": [_setting_row(agent="coder")], "count": 1, "total": 2, "offset": 0,
         "truncated": True},
        {"rows": [_setting_row(agent="scout")], "count": 1, "total": 2, "offset": 1,
         "truncated": False},
    ]
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["auth"] = req.headers["Authorization"]
        seen["protocol"] = req.headers["Library-protocol"]
        return _FakeResponse(pages.pop(0))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_model_settings(project="*")
    assert [s.agent for s in got] == ["coder", "scout"]
    assert seen["auth"] == "Bearer test-client-token"
    assert seen["protocol"] == "1.6"


def test_list_model_settings_sends_the_project_star_sentinel_unchanged(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["params"] = _query(req.full_url)
        return _FakeResponse({"rows": [], "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.list_model_settings(project="*")
    assert seen["params"]["project"] == "*"
    assert "agent" not in seen["params"]


def test_list_model_settings_narrows_by_agent(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["params"] = _query(req.full_url)
        return _FakeResponse({"rows": [], "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.list_model_settings(agent="coder")
    assert seen["params"]["agent"] == "coder"
    assert "project" not in seen["params"]


# --- machine-state sample on a Library timeout (issue_01M2KW4H2CTXXXM2JKWB6NZG09) ---


def test_a_successful_request_samples_nothing(monkeypatch, token_env):
    """The sampler must fire only on the failure path. Written so it fails if
    that call is ever moved (or added) to the success path: a future
    `record_timeout()` call on a normal 200 would trip this assertion."""
    calls = []
    monkeypatch.setattr(library_client.machine_sample, "record_timeout",
                        lambda **kw: calls.append(kw))

    def fake_urlopen(req, timeout=None):
        return _FakeResponse({"items": [], "count": 0, "total": 0,
                              "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.list_issue_items()
    assert calls == []


def test_a_timeout_error_samples_and_still_raises(monkeypatch, token_env):
    calls = []
    monkeypatch.setattr(library_client.machine_sample, "record_timeout",
                        lambda **kw: calls.append(kw))

    def fake_urlopen(req, timeout=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(TimeoutError):
        library_client.list_issue_items()

    assert len(calls) == 1
    assert calls[0]["operation"] == "/items"
    assert calls[0]["direction"] == "read"


def test_a_urlerror_wrapping_a_timeout_samples_and_still_raises(monkeypatch, token_env):
    """`urlopen` can surface a connect-level timeout as `URLError` whose
    `.reason` is the underlying `TimeoutError` rather than raising
    `TimeoutError` directly — both shapes must be sampled."""
    calls = []
    monkeypatch.setattr(library_client.machine_sample, "record_timeout",
                        lambda **kw: calls.append(kw))

    def fake_urlopen(req, timeout=None):
        raise urllib.error.URLError(TimeoutError("timed out"))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.URLError):
        library_client.list_issue_items()

    assert len(calls) == 1


def test_an_ordinary_urlerror_does_not_sample(monkeypatch, token_env):
    """Connection refused is not a timeout and must not be sampled — only a
    `URLError` whose `.reason` is actually a `TimeoutError` qualifies."""
    calls = []
    monkeypatch.setattr(library_client.machine_sample, "record_timeout",
                        lambda **kw: calls.append(kw))

    def fake_urlopen(req, timeout=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.URLError):
        library_client.list_issue_items()

    assert calls == []


def test_an_http_error_does_not_sample(monkeypatch, token_env):
    """A 4xx/5xx is the Library answering, not stalling — this is explicitly
    not the failure this item covers, and must never be sampled as one."""
    calls = []
    monkeypatch.setattr(library_client.machine_sample, "record_timeout",
                        lambda **kw: calls.append(kw))

    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 500, "boom", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.HTTPError):
        library_client.list_issue_items()

    assert calls == []


def test_a_sampler_that_raises_does_not_block_the_timeout_from_propagating(
        monkeypatch, token_env):
    """`library_client._log_timeout` wraps the sampler in its own `try`, on
    top of `machine_sample.record_timeout`'s own — belt and suspenders. This
    test breaks the inner belt (patches `record_timeout` itself to raise) to
    prove the outer suspenders still hold."""
    monkeypatch.setattr(library_client.machine_sample, "record_timeout",
                        lambda **kw: (_ for _ in ()).throw(RuntimeError("boom")))

    def fake_urlopen(req, timeout=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(TimeoutError):
        library_client.list_issue_items()


def test_write_operations_are_sampled_as_write(monkeypatch, token_env):
    calls = []
    monkeypatch.setattr(library_client.machine_sample, "record_timeout",
                        lambda **kw: calls.append(kw))

    def fake_urlopen(req, timeout=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(TimeoutError):
        library_client.create_signal(source="ci", kind="test-result", actor="ci-bot",
                                     product="alpha")

    assert len(calls) == 1
    assert calls[0]["direction"] == "write"


def test_delete_with_a_body_is_sampled_as_write(monkeypatch, token_env):
    """The one shape neither GET-no-body nor plain POST covers: a DELETE
    carrying a JSON body (the ack-withdrawal route)."""
    calls = []
    monkeypatch.setattr(library_client.machine_sample, "record_timeout",
                        lambda **kw: calls.append(kw))

    def fake_urlopen(req, timeout=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(TimeoutError):
        library_client.unack_signal("sig_0001", acting_human="operator@example.com")

    assert len(calls) == 1
    assert calls[0]["direction"] == "write"


# --- approving an epic (issue_01M32CB6A9T04NVYPARGDT2GWQ) --------------------
#
# The client layer of the approve route, missing from this file when PR #316
# was first reviewed while `test_approve_api.py` claimed it lived here. The
# route-level tests stub `approve_epic` wholesale, so without these the
# `human_reserved=True` wiring — the credential requirement that is the whole
# point of the fix — and `_refusal_message`'s malformed-body fallback were
# exercised nowhere.


def test_approve_epic_carries_the_client_credential_and_the_acting_human(
        both_creds, monkeypatch):
    """**The credential is the authorization and the human is the record.**
    `epic.approve` resolves only on the approved-client credential — Orient's
    agent credential does not hold it, confirmed against the live Library — so
    sending this under the agent token would be refused outright. Asserted
    together with the body, because the credential without the field records
    nobody and the field without the credential is a 403; either alone is the
    bug."""
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        seen["auth"] = req.headers["Authorization"]
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"item": {"id": "issue_1"},
                              "approval": {"approved_by": "orient",
                                           "acting_human": "operator@example.com",
                                           "course_id": "course_1",
                                           "position": 3}})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    approval = library_client.approve_epic("issue_1", acting_human="operator@example.com")

    assert seen["auth"] == "Bearer CLIENT-CRED"
    assert seen["url"].endswith("/items/issue_1/approve")
    assert seen["body"] == {"acting_human": "operator@example.com"}
    assert approval.approved_by == "orient"
    assert approval.acting_human == "operator@example.com"
    assert approval.course_id == "course_1"
    assert approval.position == 3


def test_approve_epic_quotes_an_id_containing_a_slash(both_creds, monkeypatch):
    """The route's path parameter is a `:path` converter, so an id may carry
    slashes. Quoted with `safe=''` so it cannot address a different Library
    route."""
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        return _FakeResponse({"approval": {}})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.approve_epic("a/b/../c", acting_human="operator@example.com")
    assert "/items/a%2Fb%2F..%2Fc/approve" in seen["url"]


def test_approve_epic_passes_owner_only_when_given(both_creds, monkeypatch):
    """The Library treats the approval as a checked-out write. An absent
    `owner` and an empty one are different requests, so the key is omitted
    rather than sent as null."""
    bodies = []

    def fake_urlopen(req, timeout=None):
        bodies.append(json.loads(req.data))
        return _FakeResponse({"approval": {}})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.approve_epic("issue_1", acting_human="operator@example.com")
    library_client.approve_epic("issue_1", acting_human="operator@example.com", owner="co-x")
    assert "owner" not in bodies[0]
    assert bodies[1]["owner"] == "co-x"


def _raw_http_error(code: int, payload: bytes):
    """An HTTPError over RAW BYTES, which the sibling helper 560 lines up
    cannot give: that one takes a dict and always produces valid JSON, and the
    malformed-body case below needs a body that is not JSON at all.

    Named distinctly rather than overloading it — an earlier draft of this
    block called it `_http_error` too, and since Python binds the later
    definition, every reference-document test above it started passing a dict
    to a function expecting bytes. The suite caught it; a reader would not
    have."""
    return urllib.error.HTTPError(
        "http://library/items/issue_1/approve", code, "refused", {},
        io.BytesIO(payload))


def test_a_4xx_becomes_a_refusal_carrying_the_librarys_own_wording(
        both_creds, monkeypatch):
    """The page names what was refused, and the causes — no specification, no
    live Course for the product, held by another session — are several
    different 409s that a status code cannot tell apart."""
    def fake_urlopen(req, timeout=None):
        raise _raw_http_error(409, json.dumps(
            {"error": "an epic needs a specification before it can be approved"}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(library_client.EpicApprovalRefused) as caught:
        library_client.approve_epic("issue_1", acting_human="operator@example.com")
    assert caught.value.status == 409
    assert "specification" in caught.value.message


def test_a_5xx_is_not_dressed_up_as_a_refusal(both_creds, monkeypatch):
    """A fault is not a rejection. Reporting one as a refusal would tell the
    human their epic was turned down when the Library fell over, and they would
    go and edit an epic that was fine."""
    def fake_urlopen(req, timeout=None):
        raise _raw_http_error(500, b"upstream exploded")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.HTTPError):
        library_client.approve_epic("issue_1", acting_human="operator@example.com")


def test_a_refusal_with_an_unreadable_body_still_names_something(
        both_creds, monkeypatch):
    """**The case `_refusal_message`'s own docstring calls "exactly the
    malformed cases nobody tests."** A refusal that arrives without readable
    JSON must still produce something the page can show, or the "renders
    naming what was refused" requirement fails on the one shape no happy-path
    test covers."""
    for payload in (b"", b"<html>502 Bad Gateway</html>", b'{"error": ""}',
                    b'["not", "a", "dict"]'):
        def fake_urlopen(req, timeout=None, _p=payload):
            raise _raw_http_error(409, _p)

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        with pytest.raises(library_client.EpicApprovalRefused) as caught:
            library_client.approve_epic("issue_1", acting_human="operator@example.com")
        assert caught.value.message.strip(), f"empty message for payload {payload!r}"
        assert "409" in caught.value.message, (
            f"the fallback must name the status for payload {payload!r}")


def test_a_refusal_prefers_detail_or_message_when_error_is_absent(
        both_creds, monkeypatch):
    """Three keys are read because the Library's own error shapes are not
    uniform across its routes; the fallback below them is the status."""
    for key in ("error", "detail", "message"):
        def fake_urlopen(req, timeout=None, _k=key):
            raise _raw_http_error(409, json.dumps({_k: f"refused via {_k}"}).encode())

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        with pytest.raises(library_client.EpicApprovalRefused) as caught:
            library_client.approve_epic("issue_1", acting_human="operator@example.com")
        assert caught.value.message == f"refused via {key}"


# --- declining and reproposing an epic (library#300, merged 2026-10-20) ------
#
# Gated and recorded exactly like `approve_epic`: the approved-client
# credential, the attested `acting_human`, and `EpicApprovalRefused` for a
# 4xx. The route-level tests in `test_approve_api.py` stub these wholesale, so
# the credential and request shapes are pinned here, the same reason the
# `approve_epic` block above exists.


def test_decline_epic_carries_the_client_credential_the_human_and_the_reason(
        both_creds, monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        seen["auth"] = req.headers["Authorization"]
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"item": {"id": "issue_1"},
                              "decline": {"declined_by": "orient",
                                          "acting_human": "operator@example.com",
                                          "reason": "nobody will build this",
                                          "children_resolved": ["issue_2"],
                                          "epics_declined": ["issue_3"]}})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    decline = library_client.decline_epic(
        "issue_1", acting_human="operator@example.com", reason="nobody will build this")

    assert seen["auth"] == "Bearer CLIENT-CRED"
    assert seen["url"].endswith("/items/issue_1/decline")
    assert seen["body"] == {"acting_human": "operator@example.com",
                            "reason": "nobody will build this"}
    assert decline.declined_by == "orient"
    assert decline.acting_human == "operator@example.com"
    assert decline.reason == "nobody will build this"
    assert decline.children_resolved == ["issue_2"]
    assert decline.epics_declined == ["issue_3"]


def test_decline_epic_omits_an_absent_reason(both_creds, monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"decline": {}})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.decline_epic("issue_1", acting_human="operator@example.com")
    assert seen["body"] == {"acting_human": "operator@example.com"}


def test_decline_epic_quotes_an_id_containing_a_slash(both_creds, monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        return _FakeResponse({"decline": {}})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.decline_epic("a/b/../c", acting_human="operator@example.com")
    assert "/items/a%2Fb%2F..%2Fc/decline" in seen["url"]


def test_decline_epic_raises_the_librarys_wording_on_a_refusal(both_creds, monkeypatch):
    """An approved epic refuses a decline (library/decisions/0005 rule 4), and
    the page has to show that specific cause rather than a bare 409."""
    def refuse(req, timeout=None):
        raise _raw_http_error(409, json.dumps(
            {"error": "issue_1 is approved; an approved epic is not declined "
                      "directly"}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    with pytest.raises(library_client.EpicApprovalRefused) as caught:
        library_client.decline_epic("issue_1", acting_human="operator@example.com")
    assert caught.value.status == 409
    assert "approved" in caught.value.message


def test_decline_epic_lets_a_fault_propagate(both_creds, monkeypatch):
    def boom(req, timeout=None):
        raise _raw_http_error(503, b"down")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(urllib.error.HTTPError):
        library_client.decline_epic("issue_1", acting_human="operator@example.com")


def test_repropose_epic_carries_the_client_credential_and_the_human(
        both_creds, monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        seen["auth"] = req.headers["Authorization"]
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"item": {"id": "issue_1"},
                              "repropose": {"reproposed_by": "orient",
                                            "acting_human": "operator@example.com",
                                            "from_maturity": "declined"}})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    repropose = library_client.repropose_epic("issue_1", acting_human="operator@example.com")

    assert seen["auth"] == "Bearer CLIENT-CRED"
    assert seen["url"].endswith("/items/issue_1/repropose")
    assert seen["body"] == {"acting_human": "operator@example.com"}
    assert repropose.reproposed_by == "orient"
    assert repropose.acting_human == "operator@example.com"
    assert repropose.from_maturity == "declined"


def test_repropose_epic_raises_the_librarys_wording_on_a_refusal(both_creds, monkeypatch):
    def refuse(req, timeout=None):
        raise _raw_http_error(409, json.dumps(
            {"error": "only an approved or declined epic is reproposed, and "
                      "issue_1 is proposed"}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    with pytest.raises(library_client.EpicApprovalRefused) as caught:
        library_client.repropose_epic("issue_1", acting_human="operator@example.com")
    assert caught.value.status == 409
    assert "proposed" in caught.value.message


def test_repropose_epic_lets_a_fault_propagate(both_creds, monkeypatch):
    def boom(req, timeout=None):
        raise _raw_http_error(503, b"down")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(urllib.error.HTTPError):
        library_client.repropose_epic("issue_1", acting_human="operator@example.com")


# --- revising an epic's text (the epic editor) --------------------------------
#
# The three calls `epic_revise_api` makes in one request. The route-level tests
# stub them wholesale, so the credential and request shapes are pinned here.


@pytest.mark.parametrize("call,action,kwargs,body", [
    (library_client.checkout_item, "checkout", {"owner": "operator@example.com"},
     {"owner": "operator@example.com"}),
    (library_client.revise_item, "revision",
     {"owner": "operator@example.com", "fields": {"specification": "new"}},
     {"owner": "operator@example.com", "specification": "new"}),
    (library_client.release_item, "release", {"owner": "operator@example.com"},
     {"owner": "operator@example.com"}),
])
def test_the_edit_calls_go_under_the_agent_credential(
        both_creds, monkeypatch, call, action, kwargs, body):
    """`/revision` checks `item.resolve`, which the AGENT credential holds and
    which is not a human-reserved act, so these must not borrow the approved
    client's credential: that one exists for the acts the Library reserves for
    a verified human, and widening what it is used for widens what it signs."""
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        seen["auth"] = req.headers["Authorization"]
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"item": {"id": "issue_1"}})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    call("a/b", **kwargs)
    assert seen["auth"] == "Bearer AGENT-CRED"
    assert seen["url"].endswith(f"/items/a%2Fb/{action}")
    assert seen["body"] == body


def test_an_edit_refusal_carries_the_librarys_wording_and_names_the_act(
        both_creds, monkeypatch):
    """Another session's lease is the refusal a human editing an epic will
    actually meet, and the page has to say whose. The fallback names the act,
    so an unreadable refusal does not read as a refused approval."""
    def held(req, timeout=None):
        raise _raw_http_error(409, json.dumps(
            {"error": "held by co-delta until 18:00"}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", held)
    with pytest.raises(library_client.ItemWriteRefused) as caught:
        library_client.checkout_item("issue_1", owner="operator@example.com")
    assert caught.value.message == "held by co-delta until 18:00"

    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: (_ for _ in ()).throw(_raw_http_error(400, b"")))
    with pytest.raises(library_client.ItemWriteRefused) as caught:
        library_client.revise_item("issue_1", owner="o", fields={"specification": "x"})
    assert caught.value.message == "the Library refused the edit (HTTP 400)"


def test_an_edit_fault_is_not_dressed_up_as_a_refusal(both_creds, monkeypatch):
    def boom(req, timeout=None):
        raise _raw_http_error(503, b"down")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(urllib.error.HTTPError):
        library_client.release_item("issue_1", owner="o")


# --- the issue queue's resolve and filing (issue_01M3J6D09C38T4AT0SGZ20XHDW) --


def test_a_resolve_goes_under_the_agent_credential_with_the_person_as_owner(
        both_creds, monkeypatch):
    """`/resolve` checks `item.resolve`, which the agent credential holds, so it
    must not borrow the approved client's credential."""
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen.update(url=req.full_url, auth=req.headers["Authorization"],
                    body=json.loads(req.data))
        return _FakeResponse({"id": "issue_1", "state": "duplicate"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.resolve_item("a/b", owner="operator@example.com", resolution="duplicate",
                                outcome_note="same as issue_2",
                                refs={"duplicate_of": "issue_2"})
    assert seen["auth"] == "Bearer AGENT-CRED"
    assert seen["url"].endswith("/items/a%2Fb/resolve")
    assert seen["body"] == {"owner": "operator@example.com", "resolution": "duplicate",
                            "outcome_note": "same as issue_2",
                            "refs": {"duplicate_of": "issue_2"}}


def test_a_resolve_omits_an_empty_note_and_refs(both_creds, monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["body"] = json.loads(req.data)
        return _FakeResponse({})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.resolve_item("issue_1", owner="o", resolution="fixed")
    assert seen["body"] == {"owner": "o", "resolution": "fixed"}


def test_a_filing_goes_under_the_agent_credential(both_creds, monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen.update(url=req.full_url, auth=req.headers["Authorization"],
                    body=json.loads(req.data))
        return _FakeResponse({"id": "issue_new", "product": "convivy-orient"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    row = library_client.create_item(product="orient", title="T", body="B",
                                     severity="low")
    assert seen["auth"] == "Bearer AGENT-CRED"
    assert seen["url"].endswith("/items")
    assert seen["body"] == {"product": "orient", "title": "T", "body": "B",
                            "severity": "low"}
    assert row["id"] == "issue_new"


def test_a_filing_refusal_carries_the_librarys_wording(both_creds, monkeypatch):
    def refuse(req, timeout=None):
        raise _raw_http_error(400, json.dumps({"error": "unknown product 'nope'"}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    with pytest.raises(library_client.ItemWriteRefused) as caught:
        library_client.create_item(product="nope", title="T")
    assert caught.value.status == 400
    assert caught.value.message == "unknown product 'nope'"


# --- an item's model choice (issue_01M38WVA7XHEDN1NFNPP8KDM0C) ---------------


def test_an_item_record_carries_its_model_choice():
    """`model_choice` is on every item record (library-protocol §6.2): null when
    none is set, otherwise the model, the reason, the client that wrote it, the
    person that client named, and when."""
    assert library_client._issue_record(_issue_row(1)).model_choice is None
    row = {**_issue_row(2), "model_choice": {
        "model": "claude-opus-5-5", "reason": "needs frontier judgment",
        "set_by_client": "convivy-orient", "acting_human": "operator@example.com",
        "set_at": "2026-09-27T19:00:00Z"}}
    choice = library_client._issue_record(row).model_choice
    assert choice.model == "claude-opus-5-5"
    assert choice.reason == "needs frontier judgment"
    assert choice.set_by_client == "convivy-orient"
    assert choice.acting_human == "operator@example.com"
    assert choice.set_at is not None


def test_set_item_model_carries_the_client_credential_and_the_acting_human(
        both_creds, monkeypatch):
    """`item.model` resolves only on the approved-client credential, as
    `epic.approve` does, so the agent token would be refused outright."""
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        seen["auth"] = req.headers["Authorization"]
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"item": {**_issue_row(1), "model_choice": {
            "model": "claude-opus-5-5", "reason": None, "set_by_client": "convivy-orient",
            "acting_human": "operator@example.com", "set_at": "2026-09-27T19:00:00Z"}}})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    item = library_client.set_item_model("a/b", model="claude-opus-5-5",
                                         acting_human="operator@example.com")
    assert seen["auth"] == "Bearer CLIENT-CRED"
    assert seen["url"].endswith("/items/a%2Fb/model")
    assert seen["body"] == {"model": "claude-opus-5-5", "acting_human": "operator@example.com"}
    assert item.model_choice.model == "claude-opus-5-5"


def test_clearing_sends_a_null_model_and_the_reason(both_creds, monkeypatch):
    """A clear is the same route with `model: null`; the key is sent, since a
    body without `model` is a 400 at the Library."""
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"item": _issue_row(1)})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    item = library_client.set_item_model("issue_1", model=None,
                                         acting_human="operator@example.com", reason="back to roster")
    assert seen["body"] == {"model": None, "acting_human": "operator@example.com",
                            "reason": "back to roster"}
    assert item.model_choice is None


def test_set_item_model_raises_the_librarys_wording_on_a_refusal(both_creds, monkeypatch):
    def refuse(req, timeout=None):
        raise _raw_http_error(409, b'{"error": "the item is fixed"}')

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    with pytest.raises(library_client.ItemModelRefused, match="the item is fixed"):
        library_client.set_item_model("issue_1", model="m", acting_human="operator@example.com")


def test_set_item_model_lets_a_fault_propagate(both_creds, monkeypatch):
    def boom(req, timeout=None):
        raise _raw_http_error(503, b"down")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(urllib.error.HTTPError):
        library_client.set_item_model("issue_1", model="m", acting_human="operator@example.com")


# --- the spend ledger (issue_01M38TF7S5RXVKB1JG6P4VT9JW) ---------------------


def _entry_row(n: int, *, product="alpha", usd=1.25, voided=False) -> dict:
    """Every key `ledger_entry_dict` serves, so a missing one raises here
    where the real Library never would."""
    return {"id": f"le_{n:04d}", "ledger_id": "led_1", "day": "2026-09-27", "usd": usd,
            "at": "2026-09-27T12:00:00Z", "ingested_at": "2026-09-27T12:00:01Z",
            "source": "gateway", "product": product, "run_id": f"run-{n}", "agent": "coder",
            "model": "claude-sonnet-5", "item_id": None, "reported_by": "gateway",
            "voided_at": "2026-09-27T13:00:00Z" if voided else None}


def _cursor_ledger_fake(ledger, asked, page_size=2):
    """GET /ledger-entries at protocol 1.3, the way the Library serves it: a
    `product` filter, `next_cursor` on every page and null on the last, and a
    400 for a request carrying both `cursor` and `offset`."""
    def fake_urlopen(req, timeout=None):
        q = _query(req.full_url)
        asked.append((q, req.get_header("Library-protocol")))
        if "cursor" in q and "offset" in q:
            raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(
                b'{"error":"pass a cursor or an offset, not both"}'))
        rows = [r for r in ledger if q.get("product", r["product"]) == r["product"]]
        # An offset is honoured as the route honours it, so a reader that
        # regresses to offset paging fails these tests rather than loops.
        start = int(q["cursor"]) if "cursor" in q else int(q.get("offset", 0))
        page = rows[start:start + page_size]
        nxt = start + len(page)
        return _FakeResponse({"entries": page, "count": len(page), "total": len(rows),
                              "offset": 0, "truncated": nxt < len(rows),
                              "next_cursor": str(nxt) if nxt < len(rows) else None})
    return fake_urlopen


def test_list_ledger_entries_walks_the_cursor_and_keeps_the_filter(monkeypatch, token_env):
    """The route does no grouping, so a total over a short page set
    under-reports silently. Every page is read by passing back the previous
    page's `next_cursor`, the product filter rides on every page, and every
    request asks for protocol 1.3, where the cursor is served."""
    ledger = [_entry_row(n, product="alpha" if n % 2 else "beta") for n in range(1, 12)]
    asked = []
    monkeypatch.setattr(urllib.request, "urlopen", _cursor_ledger_fake(ledger, asked))
    entries = library_client.list_ledger_entries(product="alpha")
    assert [e.id for e in entries] == [r["id"] for r in ledger if r["product"] == "alpha"]
    assert [q.get("cursor") for q, _ in asked] == [None, "2", "4"]
    assert all(q["product"] == "alpha" for q, _ in asked)
    assert all(q["limit"] == str(library_client.MAX_PAGE) for q, _ in asked)
    assert all(ver == "1.3" for _, ver in asked)


def test_list_ledger_entries_never_sends_an_offset(monkeypatch, token_env):
    """The Library refuses a cursor sent with an offset, and an offset walk
    stops at its 10,000-row cap; on 2026-11-19 a ledger day of 10,404 entries
    stopped the Spending page rendering (CQ·206)."""
    ledger = [_entry_row(n) for n in range(1, 8)]
    asked = []
    monkeypatch.setattr(urllib.request, "urlopen", _cursor_ledger_fake(ledger, asked))
    entries = library_client.list_ledger_entries()
    assert len(entries) == len(ledger)
    assert not any("offset" in q for q, _ in asked)


def test_list_ledger_entries_stops_at_a_null_cursor(monkeypatch, token_env):
    """A single page whose `next_cursor` is null ends the walk after one request."""
    asked = []
    monkeypatch.setattr(urllib.request, "urlopen",
                        _cursor_ledger_fake([_entry_row(1)], asked, page_size=200))
    assert [e.id for e in library_client.list_ledger_entries()] == ["le_0001"]
    assert len(asked) == 1


@pytest.mark.parametrize("cursor", [None, "", 7, ["a"]])
def test_list_ledger_entries_refuses_a_truncated_page_with_no_usable_cursor(monkeypatch, token_env, cursor):
    """A page that says more entries remain but serves no usable cursor, as
    a Library from before the cursor route would, must not end the walk short:
    the Spending page would total the first page as the whole ledger."""
    asked = []

    def fake_urlopen(req, timeout=None):
        asked.append(_query(req.full_url))
        return _FakeResponse({"entries": [_entry_row(1), _entry_row(2)], "count": 2, "total": 5,
                              "offset": 0, "truncated": True, "next_cursor": cursor})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(RuntimeError, match="more entries remain after 2"):
        library_client.list_ledger_entries()
    assert len(asked) == 1


def test_only_the_ledger_route_asks_for_protocol_1_3(monkeypatch, token_env):
    """Every other request keeps the version this client is written against."""
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(req.get_header("Library-protocol"))
        return _FakeResponse({"ledgers": [], "count": 0, "total": 0, "offset": 0,
                              "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.list_ledgers()
    assert seen and all(v == str(library_client.PROTOCOL_VERSION) for v in seen)


def test_a_ledger_entry_carries_its_void(monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"entries": [_entry_row(1, voided=True)], "count": 1, "total": 1, "offset": 0,
         "truncated": False}))
    (entry,) = library_client.list_ledger_entries()
    assert entry.voided_at is not None
    assert entry.usd == 1.25 and entry.model == "claude-sonnet-5"


def test_list_ledgers_reads_todays_total_and_caps(monkeypatch, token_env):
    """`caps` here carries no `per_run_cap_usd` key at all — the shape a
    Library predating library#225 serves — and `list_ledgers` must still read
    the other three rather than raising `KeyError`."""
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"ledgers": [{"id": "led_1", "scope_kind": "project", "scope_id": "alpha",
                      "day": "2026-09-27", "total_usd": 3.5,
                      "caps": {"warn_usd": 5.0, "soft_cap_usd": None, "hard_cap_usd": 10.0},
                      "state": "ok", "granted_by": "operator", "updated_at": "2026-09-27T00:00:00Z"}],
         "day": "2026-09-27", "count": 1, "total": 1, "offset": 0, "truncated": False}))
    (lg,) = library_client.list_ledgers()
    assert (lg.scope_id, lg.total_usd, lg.hard_cap_usd, lg.soft_cap_usd) == ("alpha", 3.5, 10.0, None)
    assert lg.per_run_cap_usd is None
    assert lg.lanes is None


def test_list_ledgers_reads_per_run_cap_usd_when_the_library_serves_it(monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"ledgers": [{"id": "led_1", "scope_kind": "project", "scope_id": "alpha",
                      "day": "2026-09-27", "total_usd": 3.5,
                      "caps": {"warn_usd": None, "soft_cap_usd": None, "hard_cap_usd": None,
                              "per_run_cap_usd": 2.5},
                      "state": "uncapped", "granted_by": "operator",
                      "updated_at": "2026-09-27T00:00:00Z"}],
         "day": "2026-09-27", "count": 1, "total": 1, "offset": 0, "truncated": False}))
    (lg,) = library_client.list_ledgers()
    assert lg.per_run_cap_usd == 2.5


def test_list_ledgers_reads_each_lanes_total_beside_the_gateway_total(monkeypatch, token_env):
    """`total_usd` is the gateway lane alone; subscription spend arrives only
    in `lanes`, so a reader that dropped it showed $0.00 for a day of
    subscription spend. The first test above covers a Library serving no
    `lanes`, which leaves the field None."""
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"ledgers": [{"id": "led_1", "scope_kind": "project", "scope_id": "alpha",
                      "day": "2026-10-21", "total_usd": 0.0,
                      "lanes": {"gateway": 0.0, "subscription": 200.25,
                                "openai-subscription": 0.0},
                      "caps": {"warn_usd": None, "soft_cap_usd": None, "hard_cap_usd": None,
                              "per_run_cap_usd": None},
                      "state": "uncapped", "granted_by": "operator",
                      "updated_at": "2026-10-21T00:00:00Z"}],
         "day": "2026-10-21", "count": 1, "total": 1, "offset": 0, "truncated": False}))
    (lg,) = library_client.list_ledgers()
    assert lg.total_usd == 0.0
    assert lg.lanes == {"gateway": 0.0, "subscription": 200.25, "openai-subscription": 0.0}


# --- setting a project's cap set (issue_01M4BH8KSSMC8XBKB2C2CX9QTF) ----------
#
# `PUT /ledgers`, under the approved-client credential. Follows
# `test_approve_epic_*`'s shape above: the credential and the body together,
# a refusal carrying the Library's own wording, and a 5xx left to propagate.


def test_set_ledger_caps_puts_all_four_under_the_client_credential(both_creds, monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        seen["method"] = req.get_method()
        seen["auth"] = req.headers["Authorization"]
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"id": "led_1", "scope_kind": "project", "scope_id": "alpha",
                              "caps": {"warn_usd": 1.0, "soft_cap_usd": 2.0,
                                      "hard_cap_usd": 3.0, "per_run_cap_usd": 0.5},
                              "acting_human": "operator@example.com",
                              "attested_by": "convivy-orient"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = library_client.set_ledger_caps(
        "alpha", warn_usd=1.0, soft_cap_usd=2.0, hard_cap_usd=3.0, per_run_cap_usd=0.5,
        acting_human="operator@example.com")

    assert seen["method"] == "PUT"
    assert seen["auth"] == "Bearer CLIENT-CRED"
    assert seen["url"].endswith("/ledgers")
    assert seen["body"] == {
        "scope_kind": "project", "scope_id": "alpha",
        "warn_usd": 1.0, "soft_cap_usd": 2.0, "hard_cap_usd": 3.0, "per_run_cap_usd": 0.5,
        "acting_human": "operator@example.com"}
    assert result["caps"]["hard_cap_usd"] == 3.0


def test_set_ledger_caps_sends_an_omitted_cap_as_null(both_creds, monkeypatch):
    """A cap the caller leaves unset is sent as `null`, which the Library
    reads as "clear it" rather than "leave it as it was" — the whole reason
    the form must resend every field, not only the one a human changed."""
    bodies = []

    def fake_urlopen(req, timeout=None):
        bodies.append(json.loads(req.data))
        return _FakeResponse({"caps": {}})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.set_ledger_caps(
        "alpha", warn_usd=None, soft_cap_usd=None, hard_cap_usd=None, per_run_cap_usd=None,
        acting_human="operator@example.com")
    assert bodies[0]["warn_usd"] is None
    assert bodies[0]["per_run_cap_usd"] is None


def test_set_ledger_caps_refusal_carries_the_librarys_own_wording(both_creds, monkeypatch):
    def fake_urlopen(req, timeout=None):
        raise _raw_http_error(400, json.dumps(
            {"error": "caps must be non-decreasing: warn_usd_micro <= soft_cap_usd_micro "
                      "<= hard_cap_usd_micro"}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(library_client.LedgerCapsRefused) as caught:
        library_client.set_ledger_caps(
            "alpha", warn_usd=10.0, soft_cap_usd=1.0, hard_cap_usd=5.0, per_run_cap_usd=None,
            acting_human="operator@example.com")
    assert caught.value.status == 400
    assert "non-decreasing" in caught.value.message


def test_set_ledger_caps_5xx_is_not_dressed_up_as_a_refusal(both_creds, monkeypatch):
    def fake_urlopen(req, timeout=None):
        raise _raw_http_error(500, b"upstream exploded")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.HTTPError):
        library_client.set_ledger_caps(
            "alpha", warn_usd=None, soft_cap_usd=None, hard_cap_usd=None, per_run_cap_usd=None,
            acting_human="operator@example.com")


# --- corrections queues (library/specs/one-home-per-work-item) ------------------


def test_corrections_queue_ids_keeps_a_200_drops_a_404_and_asks_once(monkeypatch, token_env):
    """A 404 is "not a queue", which is also what the Library answers for every
    id before the route ships. A hit is cached, so a page that renders the same
    queue on every request asks the Library once per process."""
    monkeypatch.setattr(library_client, "_corrections_queue_ids", set())
    asked = []

    def fake_urlopen(req, timeout=None):
        asked.append(req.full_url)
        if req.full_url.endswith("/corrections-queues/cq_alpha"):
            return _FakeResponse({"id": "cq_alpha", "product": "alpha"})
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.corrections_queue_ids({"cq_alpha", "issue_epic"}) == {"cq_alpha"}
    lookups = [u for u in asked if "/corrections-queues/" in u]
    assert len(lookups) == 2
    assert library_client.corrections_queue_ids({"cq_alpha"}) == {"cq_alpha"}
    assert [u for u in asked if "/corrections-queues/" in u] == lookups


def test_corrections_queue_ids_raises_on_a_library_error(monkeypatch, token_env):
    monkeypatch.setattr(library_client, "_corrections_queue_ids", set())

    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 500, "boom", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.HTTPError):
        library_client.corrections_queue_ids({"cq_alpha"})


# --- per-person project scope (E19·1, issue_01M35K54QHJYYPXWS28YWEHJP3) ------


def test_person_scope_carries_the_client_credential_and_the_email_in_the_body(
        both_creds, monkeypatch):
    """The email travels in the JSON body, never a path or query string, so it
    stays out of access logs — and this is the one call the Library reserves
    for a verified human, so it must carry the APPROVED-CLIENT credential,
    never Orient's agent one."""
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        seen["auth"] = req.headers["Authorization"]
        seen["body"] = json.loads(req.data)
        return _FakeResponse({"count": 2, "projects": ["alpha", "beta"]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    scope = library_client.person_scope("admin@example.com")

    assert seen["auth"] == "Bearer CLIENT-CRED"
    assert seen["url"].endswith("/people/by-email/projects")
    assert "admin@example.com" not in seen["url"]  # never a path or query string
    assert seen["body"] == {"email": "admin@example.com"}
    assert scope == frozenset({"alpha", "beta"})


def test_person_scope_administrator_is_the_full_registry_the_library_returns(
        both_creds, monkeypatch):
    """An administrator's scope is simply whatever the Library answers for
    them — this client draws no distinction and must never branch on an
    admin role or flag. Modelled here as a large registry rather than a
    special "*" value, matching the real route's shape (library#260)."""
    registry = frozenset({f"project-{n}" for n in range(23)})

    def fake_urlopen(req, timeout=None):
        return _FakeResponse({"count": len(registry), "projects": sorted(registry)})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.person_scope("admin@example.com") == registry


def test_person_scope_unknown_email_is_the_empty_set(both_creds, monkeypatch):
    """An email the Library cannot resolve to a person answers like a person
    with no grants — the empty set, never "every project"."""
    def fake_urlopen(req, timeout=None):
        return _FakeResponse({"count": 0, "projects": []})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.person_scope("stranger@example.com") == frozenset()


def test_person_scope_raises_on_a_library_failure(both_creds, monkeypatch):
    """Like every read in this module: a Library outage must refuse the
    caller's request, never read as "this person has no projects" (the
    module docstring's reasoning, applied to scope the same way as to an
    issue or signal read)."""
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 503, "unavailable", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.HTTPError):
        library_client.person_scope("admin@example.com")


def test_list_live_sessions_reads_the_contracts_nine_fields(monkeypatch):
    raw = {"sessions": [{
        "session": "co-library", "crew": "library", "state": "working", "alive": True,
        "progressing": True, "last_event_age": 12.5, "ctx_pct": 40, "agent_run_count": 2,
        "working_on": {"text": "building", "age": 3, "since": 1, "stale": False},
        "cwd": "/should/not/matter"}],
        "available": True, "reason": None, "generated_at": "2026-11-02T15:00:00Z"}
    monkeypatch.setattr(library_client, "_request", lambda path, **k: raw)
    got = library_client.list_live_sessions()
    assert got.available is True
    s = got.sessions[0]
    assert (s.session, s.crew, s.state, s.alive, s.agent_run_count) == (
        "co-library", "library", "working", True, 2)
    assert s.working_on_text == "building"
    assert not hasattr(s, "cwd")


def test_list_live_sessions_passes_an_unavailable_register_through(monkeypatch):
    monkeypatch.setattr(library_client, "_request", lambda path, **k: {
        "sessions": [], "available": False, "reason": "no run register", "generated_at": None})
    got = library_client.list_live_sessions()
    assert got.available is False
    assert got.reason == "no run register"
    assert got.sessions == []


def test_list_live_sessions_tolerates_a_malformed_row(monkeypatch):
    monkeypatch.setattr(library_client, "_request", lambda path, **k: {
        "sessions": [{"session": "co-x", "agent_run_count": True, "working_on": "text"}],
        "available": True})
    s = library_client.list_live_sessions().sessions[0]
    assert s.agent_run_count == 0
    assert s.working_on_text is None


# --- CQ·180: GitHub read surface (pr-state, ci-workflow-runs, pr-merged-
# counts, coverage) --------------------------------------------------------


def _pr_state_raw(n: int, **kw) -> dict:
    """A minimal-but-complete `GET /signals/pr-state` row — every key
    `library_client._pr_state_row` reads."""
    base = {
        "repo": "convivy/alpha", "number": n, "title": f"pr {n}", "author": "u",
        "draft": False, "head_sha": "abc123", "state": "OPEN",
        "produced_at": "2026-11-02T00:00:00Z", "ingested_at": "2026-11-02T00:05:00Z",
        "mergeable": "clean", "review_decision": None,
        "created_at": "2026-11-01T00:00:00Z", "merged_at": None,
        "ci_conclusion": "success", "ci_workflow": "ci.yml",
        "ci_run_url": "https://github.com/convivy/alpha/actions/runs/1",
        "ci_captured": True, "ci_last_captured_at": "2026-11-02T00:05:00Z",
        "ci_capture_stale": False,
    }
    base.update(kw)
    return base


def test_list_pr_state_pages_past_the_max_page_clamp(monkeypatch, token_env):
    total = 250
    rows = [_pr_state_raw(n) for n in range(total)]
    requests_made = []

    def fake_urlopen(req, timeout=None):
        requests_made.append(req)
        params = _query(req.full_url)
        offset, limit = int(params["offset"]), int(params["limit"])
        assert limit <= library_client.MAX_PAGE
        page = rows[offset:offset + limit]
        return _FakeResponse({
            "prs": page, "count": len(page), "total": total,
            "offset": offset, "truncated": offset + len(page) < total,
        })

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_pr_state(closed_within_days=0)
    assert len(got) == total
    assert {r.number for r in got} == set(range(total))
    assert len(requests_made) == 2  # 250 rows at MAX_PAGE (200) each


def test_list_pr_state_sends_repeatable_repo_and_closed_within_days(monkeypatch, token_env):
    seen_urls = []

    def fake_urlopen(req, timeout=None):
        seen_urls.append(req.full_url)
        return _FakeResponse({"prs": [], "count": 0, "total": 0,
                              "offset": 0, "truncated": False})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.list_pr_state(repo=["convivy/alpha", "convivy/beta"], closed_within_days=30)
    # `_query` collapses a repeated param to its last value (plain dict()),
    # so this reads the raw pairs instead to see both `repo` values survive
    # `urlencode(doseq=True)`.
    pairs = urllib.parse.parse_qsl(urllib.parse.urlsplit(seen_urls[0]).query)
    repos = [v for k, v in pairs if k == "repo"]
    assert repos == ["convivy/alpha", "convivy/beta"]
    assert ("closed_within_days", "30") in pairs


def test_list_pr_state_maps_mergeable_and_ci_fields(monkeypatch, token_env):
    """`mergeable` carries REST's vocabulary through unchanged — "dirty" and
    "blocked" are both real, distinct answers a caller (`merge_queue_build.
    _classify`) has to tell apart, so this client must not normalize or
    drop either."""
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"prs": [
            _pr_state_raw(1, mergeable="dirty"),
            _pr_state_raw(2, mergeable="blocked"),
            _pr_state_raw(3, mergeable=None),
        ], "count": 3, "total": 3, "offset": 0, "truncated": False}))
    got = {r.number: r for r in library_client.list_pr_state(closed_within_days=0)}
    assert got[1].mergeable == "dirty"
    assert got[2].mergeable == "blocked"
    assert got[3].mergeable is None


def test_list_pr_state_maps_the_additive_ci_capture_fields(monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"prs": [_pr_state_raw(1, ci_conclusion=None, ci_captured=True,
                                    ci_capture_stale=True, ci_last_captured_at=None)],
         "count": 1, "total": 1, "offset": 0, "truncated": False}))
    row = library_client.list_pr_state(closed_within_days=0)[0]
    assert row.ci_conclusion is None
    assert row.ci_captured is True
    assert row.ci_capture_stale is True
    assert row.ci_last_captured_at is None


def test_list_pr_state_raises_on_a_library_outage(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(library_client.LIBRARY_READ_ERRORS):
        library_client.list_pr_state(closed_within_days=0)


def test_list_ci_workflow_runs_maps_fields_and_sends_params(monkeypatch, token_env):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen.update(_query(req.full_url))
        return _FakeResponse({"runs": [{
            "run_id": 42, "branch": "main", "head_sha": "abc123", "event": "push",
            "status": "completed", "conclusion": "success",
            "created_at": "2026-11-02T00:00:00Z", "updated_at": "2026-11-02T00:10:00Z",
        }]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    got = library_client.list_ci_workflow_runs(repo=["convivy/alpha"], branch=["main"], count=20)
    assert seen["count"] == "100" and seen["branch"] == "main"
    assert len(got) == 1
    assert got[0].run_id == 42 and got[0].conclusion == "success"


def test_list_ci_workflow_runs_counts_runs_and_keeps_each_runs_newest_capture(monkeypatch, token_env):
    """The route serves one row per capture, newest first, so a run seen queued
    and then completed arrives twice. Rows taken as runs read a run's stale
    capture as its result and cover fewer runs than the window asks for."""
    def row(run_id, status, conclusion):
        return {"run_id": run_id, "branch": "main", "head_sha": "abc", "event": "push",
                "status": status, "conclusion": conclusion,
                "created_at": "2026-11-02T00:00:00Z", "updated_at": "2026-11-02T00:10:00Z"}

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse({"runs": [
        row(3, "completed", "failure"), row(3, "queued", None),
        row(2, "completed", "success"), row(2, "in_progress", None), row(2, "queued", None),
        row(1, "completed", "success"),
    ]}))
    got = library_client.list_ci_workflow_runs(repo=["convivy/alpha"], count=2)
    assert [(r.run_id, r.conclusion) for r in got] == [(3, "failure"), (2, "success")]


def test_list_pr_merged_counts_maps_rows(monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"merged_counts": [{"repo": "convivy/alpha", "count": 63}]}))
    got = library_client.list_pr_merged_counts(window_days=30)
    assert got == [library_client.PrMergedCount(repo="convivy/alpha", count=63)]


def test_list_coverage_maps_a_null_percent_with_a_reason(monkeypatch, token_env):
    """`percent: None` with a `reason` is a real, distinct answer — not a
    failure this client collapses to an empty list."""
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"coverage": [{
            "repo": "convivy/alpha", "percent": None, "source": None,
            "workflow_run_id": None, "head_sha": None, "branch": None,
            "artifact_created_at": None, "reason": "no qualifying artifact",
        }]}))
    got = library_client.list_coverage()
    assert len(got) == 1
    assert got[0].percent is None
    assert got[0].reason == "no qualifying artifact"


def test_list_coverage_maps_a_real_percent(monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"coverage": [{
            "repo": "convivy/alpha", "percent": 92.69, "source": "totals.percent_covered",
            "workflow_run_id": 5, "head_sha": "abc123", "branch": "main",
            "artifact_created_at": "2026-11-02T00:00:00Z", "reason": None,
        }]}))
    got = library_client.list_coverage()
    assert got[0].percent == 92.69
    assert got[0].branch == "main"


# --- one review record by id (CQ·212, GET /review-records/{id}) -------------


def _review_record_row(n: int, *, product: str | None = "alpha") -> dict:
    """A minimal-but-complete `GET /review-records/{id}`-shaped row — every
    key `library_client._review_record` reads, plus two the route serves and
    this client ignores (`version`, `content_sha`), matching the shape
    `test_the_client_reads_the_route_by_repo_identity_and_pr` (in
    test_issue_build.py) already pins for the list route's own rows, minus
    `identity_key`/`paths`/`doc_ids`/`item_ids`/`signal_id` since this test
    only has to show those are safe to ignore, not that every one exists."""
    return {
        "id": f"rev_{n:04d}", "repo_identity": "github:convivy/alpha", "pr": 350,
        "reviewed_ref": "b" * 40, "role": "reviewer", "run_id": "run-1",
        "verdict": "APPROVE", "findings": [], "prose": "ok",
        "auth": "run-verified", "auth_reason": None, "product": product,
        "created_at": "2026-09-30T15:00:00Z", "updated_at": "2026-09-30T15:00:00Z",
        "version": 1, "content_sha": "x",
    }


def test_get_review_record_returns_the_record(monkeypatch, token_env):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        _review_record_row(1)))
    rec = library_client.get_review_record("rev_0001")
    assert rec is not None
    assert rec.id == "rev_0001" and rec.role == "reviewer" and rec.product == "alpha"
    assert rec.created_at == dt.datetime(2026, 9, 30, 15, 0)


def test_get_review_record_null_product_reads_as_none(monkeypatch, token_env):
    """A record the Library could not attribute to a project — `server.py`'s
    route treats this as out of scope for anyone but a whole-fleet viewer."""
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        _review_record_row(2, product=None)))
    assert library_client.get_review_record("rev_0002").product is None


def test_get_review_record_url_quotes_a_slash_bearing_id(monkeypatch, token_env):
    """The id is quoted into the path, matching `get_reference_document`'s own
    rule, so a slash or a query string embedded in it cannot redirect the
    request to a different route."""
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["path"] = urllib.parse.urlsplit(req.full_url).path
        return _FakeResponse(_review_record_row(1))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    library_client.get_review_record("rev/0001?x=1")
    assert seen["path"] == "/review-records/rev%2F0001%3Fx%3D1"


def test_get_review_record_404_is_none_not_an_exception(monkeypatch, token_env):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert library_client.get_review_record("rev_missing") is None


def test_get_review_record_other_failure_raises(monkeypatch, token_env):
    """Every failure but a 404 must raise, never collapse to None — this
    module's rule for every read (module docstring)."""
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 500, "boom", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.HTTPError):
        library_client.get_review_record("rev_0001")


def test_list_review_records_still_works_with_no_product_key(monkeypatch, token_env):
    """The list route's own rows carry no `product` key at all (only the
    single-record route does) — `ReviewRecord.product` must default rather
    than raise a KeyError, so `list_review_records` keeps working unchanged."""
    row = _review_record_row(3)
    del row["product"]
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResponse(
        {"review_records": [row], "truncated": False}))
    [rec] = library_client.list_review_records("github:convivy/alpha", 350)
    assert rec.product is None
