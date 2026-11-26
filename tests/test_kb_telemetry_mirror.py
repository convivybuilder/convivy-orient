"""Tests for kb_telemetry_mirror.py — the local mirror of the Library's
per-call kb-query/kb-materialization Archives (CQ·184).

The risk: a sync pass has to stop at the first already-mirrored signal rather
than re-walking the whole kind, keep only the fields kb_build actually reads,
and leave `query_rows()`/`mat_rows()` answering `None` ("never synced")
distinctly from `[]` ("synced, genuinely empty") until the first pass
completes — the same shape `scorecard_mirror.py` (CQ·181) already proves for
the scorecard/judge Archives.
"""
import datetime as dt
import json

import pytest

import library_client
import library_fake
import kb_telemetry_mirror as ktm

_BASE = dt.datetime(2026, 1, 1)


def _seed(n, *, start=0, kind=ktm.QUERY_KIND, prefix="sig", extra=None):
    """Seed `n` signals of `kind`, strictly increasing `ingested_at` so
    "newest first" has no tie to break."""
    for i in range(start, start + n):
        body = {"tool": "kb_search", "empty": False, "ts": f"t{i}"}
        if extra:
            body.update(extra)
        library_fake.seed_signal(
            id=f"{prefix}_{i:04d}", source="mcp-kb", kind=kind,
            actor="mcp-kb", ingested_by="mcp-kb",
            product=ktm.MIRROR_PRODUCT, body=f"{kind} telemetry",
            content=json.dumps(body),
            ingested_at=_BASE + dt.timedelta(seconds=i))


def test_query_rows_is_none_before_the_first_sync(monkeypatch, tmp_path):
    monkeypatch.setattr(ktm, "QUERY_PATH", tmp_path / "query-rows.json")
    assert ktm.query_rows() is None


def test_a_sync_that_finds_nothing_recorded_answers_an_empty_list_not_none(
        monkeypatch, tmp_path):
    library_fake.patch(monkeypatch)
    monkeypatch.setattr(ktm, "QUERY_PATH", tmp_path / "query-rows.json")
    monkeypatch.setattr(ktm, "MAT_PATH", tmp_path / "mat-rows.json")

    ktm.sync_once()

    assert ktm.query_rows() == []
    assert ktm.mat_rows() == []


def test_the_first_pass_fetches_every_row(monkeypatch, tmp_path):
    library_fake.patch(monkeypatch)
    monkeypatch.setattr(ktm, "QUERY_PATH", tmp_path / "query-rows.json")
    monkeypatch.setattr(ktm, "MAT_PATH", tmp_path / "mat-rows.json")
    _seed(5)

    ktm.sync_once()

    rows = ktm.query_rows()
    assert rows is not None
    assert {r["ts"] for r in rows} == {f"t{i}" for i in range(5)}


def test_rows_are_keyed_by_signal_id_not_a_natural_key(monkeypatch, tmp_path):
    """Unlike the scorecard mirror, a kb-query row carries no natural key and
    is never re-recorded — two rows with identical content are two distinct
    entries, keyed by their own signal id."""
    library_fake.patch(monkeypatch)
    monkeypatch.setattr(ktm, "QUERY_PATH", tmp_path / "query-rows.json")
    monkeypatch.setattr(ktm, "MAT_PATH", tmp_path / "mat-rows.json")
    _seed(2, extra={"query": "same query"})

    ktm.sync_once()

    assert len(ktm.query_rows()) == 2


def test_only_the_fields_kb_build_reads_are_kept(monkeypatch, tmp_path):
    """The Bosun's materialization post carries a `rules` array (and a
    kb-query post may carry other fields) neither `kb_build.query_stats()`
    nor `mat_stats()` reads — dropped at sync time so the mirror doesn't
    grow faster than its one reader needs."""
    library_fake.patch(monkeypatch)
    monkeypatch.setattr(ktm, "QUERY_PATH", tmp_path / "query-rows.json")
    monkeypatch.setattr(ktm, "MAT_PATH", tmp_path / "mat-rows.json")
    library_fake.seed_signal(
        id="sig_mat", source="mcp-kb", kind=ktm.MAT_KIND, actor="mcp-kb",
        ingested_by="mcp-kb", product=ktm.MIRROR_PRODUCT, body="mat telemetry",
        content=json.dumps({
            "project": "alpha", "profile": "daytime", "outcome": "ok",
            "agents": 1, "skills": 2, "total_docs": 3, "ts": "t0",
            "rules": [{"big": "blob"}] * 50,
        }),
        ingested_at=_BASE)

    ktm.sync_once()

    rows = ktm.mat_rows()
    assert len(rows) == 1
    assert rows[0] == {"project": "alpha", "profile": "daytime", "outcome": "ok",
                       "agents": 1, "skills": 2, "total_docs": 3, "ts": "t0"}
    assert "rules" not in rows[0]


def test_a_later_sync_only_fetches_blobs_recorded_since_the_last_pass(monkeypatch, tmp_path):
    library_fake.patch(monkeypatch)
    monkeypatch.setattr(ktm, "QUERY_PATH", tmp_path / "query-rows.json")
    monkeypatch.setattr(ktm, "MAT_PATH", tmp_path / "mat-rows.json")
    _seed(5)
    ktm.sync_once()

    calls = []
    real_blob = library_client.get_signal_blob

    def counting_blob(sid, **kw):
        calls.append(sid)
        return real_blob(sid, **kw)

    monkeypatch.setattr(library_client, "get_signal_blob", counting_blob)

    _seed(1, start=5)  # one new row, newer than every already-mirrored one
    ktm.sync_once()

    assert calls == ["sig_0005"]
    rows = ktm.query_rows()
    assert {r["ts"] for r in rows} == {f"t{i}" for i in range(6)}


def test_a_sync_pass_with_more_new_rows_than_one_page_still_stops_at_the_known_id(
        monkeypatch, tmp_path):
    library_fake.patch(monkeypatch)
    monkeypatch.setattr(ktm, "QUERY_PATH", tmp_path / "query-rows.json")
    monkeypatch.setattr(ktm, "MAT_PATH", tmp_path / "mat-rows.json")
    _seed(5)
    ktm.sync_once()
    assert ktm.query_rows() is not None and len(ktm.query_rows()) == 5

    calls = []
    real_blob = library_client.get_signal_blob

    def counting_blob(sid, **kw):
        calls.append(sid)
        return real_blob(sid, **kw)

    monkeypatch.setattr(library_client, "get_signal_blob", counting_blob)

    new_count = ktm._INITIAL_PAGE + 50  # forces at least one page-size doubling
    _seed(new_count, start=5)
    ktm.sync_once()

    assert len(calls) == new_count  # only the new rows' blobs were fetched
    rows = ktm.query_rows()
    assert {r["ts"] for r in rows} == {f"t{i}" for i in range(5 + new_count)}


def test_sync_leaves_no_temp_file_behind(monkeypatch, tmp_path):
    library_fake.patch(monkeypatch)
    monkeypatch.setattr(ktm, "QUERY_PATH", tmp_path / "query-rows.json")
    monkeypatch.setattr(ktm, "MAT_PATH", tmp_path / "mat-rows.json")
    _seed(3)

    ktm.sync_once()

    assert sorted(p.name for p in tmp_path.iterdir()) == ["mat-rows.json", "query-rows.json"]


def test_a_memory_with_no_readable_blob_fails_the_pass_without_advancing(monkeypatch, tmp_path):
    library_fake.patch(monkeypatch)
    monkeypatch.setattr(ktm, "QUERY_PATH", tmp_path / "query-rows.json")
    monkeypatch.setattr(ktm, "MAT_PATH", tmp_path / "mat-rows.json")
    _seed(3)
    real_blob = library_client.get_signal_blob
    monkeypatch.setattr(library_client, "get_signal_blob",
                        lambda sid, **kw: None if sid == "sig_0001" else real_blob(sid, **kw))

    with pytest.raises(RuntimeError, match="sig_0001"):
        ktm.sync_once()
    assert ktm.query_rows() is None

    monkeypatch.setattr(library_client, "get_signal_blob", real_blob)
    ktm.sync_once()
    assert {r["ts"] for r in ktm.query_rows()} == {"t0", "t1", "t2"}


# --- the background sync loop (mirrors scorecard_mirror's own tests) -------


def test_sync_forever_backs_off_on_repeated_failure(monkeypatch):
    import asyncio
    import contextlib

    sleeps = []

    async def _fake_sleep(d):
        sleeps.append(d)
        if len(sleeps) >= 4:
            raise asyncio.CancelledError

    def _boom():
        raise RuntimeError("the Library is down")

    monkeypatch.setattr(ktm, "sync_once", _boom)
    monkeypatch.setattr(ktm.asyncio, "sleep", _fake_sleep)

    async def _run():
        with contextlib.suppress(asyncio.CancelledError):
            await ktm.sync_forever()

    asyncio.run(_run())
    assert sleeps == sorted(sleeps) and sleeps[0] < sleeps[-1], (
        f"the interval did not widen under repeated failure: {sleeps}")
    assert max(sleeps) <= ktm._SYNC_MAX_BACKOFF


def test_sync_forever_resets_the_interval_after_a_success(monkeypatch):
    import asyncio
    import contextlib

    calls = []
    sleeps = []

    def _flaky():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("the Library is down")

    async def _fake_sleep(d):
        sleeps.append(d)
        if len(sleeps) >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(ktm, "sync_once", _flaky)
    monkeypatch.setattr(ktm.asyncio, "sleep", _fake_sleep)

    async def _run():
        with contextlib.suppress(asyncio.CancelledError):
            await ktm.sync_forever()

    asyncio.run(_run())
    assert sleeps[0] > ktm._SYNC_EVERY  # backed off after the first failure
    assert sleeps[1] == ktm._SYNC_EVERY  # reset after the second call succeeded
