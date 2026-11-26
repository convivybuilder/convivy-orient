"""Tests for scorecard_mirror.py — the local mirror of the Library's
per-row scorecard/judge Archives (CQ·181).

The risk: a sync pass has to key on `run_id` with newest-`ingested_at`-wins,
stop at the first already-mirrored signal rather than re-walking the whole
~6,500-row kind, and leave `scorecard_rows()`/`judge_rows()` answering `None`
("never synced") distinctly from `[]` ("synced, genuinely empty") until the
first pass completes.
"""
import datetime as dt
import json

import pytest

import library_client
import library_fake
import scorecard_mirror as sm

_BASE = dt.datetime(2026, 1, 1)


def _seed(n, *, start=0, kind=sm.SCORECARD_KIND, prefix="sig"):
    """Seed `n` signals of `kind`, one distinct run each, strictly
    increasing `ingested_at` so "newest first" has no tie to break."""
    for i in range(start, start + n):
        library_fake.seed_signal(
            id=f"{prefix}_{i:04d}", source="model-scorecard", kind=kind,
            actor="model-scorecard", ingested_by="model-scorecard",
            product=sm.MIRROR_PRODUCT, body=f"{kind} from model-scorecard",
            content=json.dumps({"run_id": f"run-{i}", "cost_usd": 1.0}),
            ingested_at=_BASE + dt.timedelta(seconds=i))


def test_scorecard_rows_is_none_before_the_first_sync(monkeypatch, tmp_path):
    monkeypatch.setattr(sm, "SCORECARD_PATH", tmp_path / "scorecard-rows.json")
    assert sm.scorecard_rows() is None


def test_a_sync_that_finds_nothing_recorded_answers_an_empty_list_not_none(
        monkeypatch, tmp_path):
    """Distinguishes "never synced" from "synced, genuinely empty" — a
    caller must render the first as unavailable and the second as an
    ordinary empty dashboard (`dashboard_build.normalize`'s own contract)."""
    library_fake.patch(monkeypatch)
    monkeypatch.setattr(sm, "SCORECARD_PATH", tmp_path / "scorecard-rows.json")
    monkeypatch.setattr(sm, "JUDGE_PATH", tmp_path / "judge-rows.json")

    sm.sync_once()

    assert sm.scorecard_rows() == []
    assert sm.judge_rows() == []


def test_the_first_pass_fetches_every_row(monkeypatch, tmp_path):
    library_fake.patch(monkeypatch)
    monkeypatch.setattr(sm, "SCORECARD_PATH", tmp_path / "scorecard-rows.json")
    monkeypatch.setattr(sm, "JUDGE_PATH", tmp_path / "judge-rows.json")
    _seed(5)

    sm.sync_once()

    rows = sm.scorecard_rows()
    assert rows is not None
    assert {r["run_id"] for r in rows} == {f"run-{i}" for i in range(5)}


def test_a_row_re_recorded_after_its_fields_change_keeps_the_newest(monkeypatch, tmp_path):
    """A row can be re-recorded as a second, newer memory (e.g. a PR
    merging after its scorecard row was first written) — newest
    `ingested_at` wins, keyed on `run_id`."""
    library_fake.patch(monkeypatch)
    monkeypatch.setattr(sm, "SCORECARD_PATH", tmp_path / "scorecard-rows.json")
    monkeypatch.setattr(sm, "JUDGE_PATH", tmp_path / "judge-rows.json")

    library_fake.seed_signal(
        id="sig_old", source="model-scorecard", kind=sm.SCORECARD_KIND,
        actor="model-scorecard", ingested_by="model-scorecard",
        product=sm.MIRROR_PRODUCT, body="scorecard-record from model-scorecard",
        content=json.dumps({"run_id": "run-x", "cost_usd": 1.0, "merged": False}),
        ingested_at=_BASE)
    sm.sync_once()
    assert sm.scorecard_rows() == [{"run_id": "run-x", "cost_usd": 1.0, "merged": False}]

    library_fake.seed_signal(
        id="sig_new", source="model-scorecard", kind=sm.SCORECARD_KIND,
        actor="model-scorecard", ingested_by="model-scorecard",
        product=sm.MIRROR_PRODUCT, body="scorecard-record from model-scorecard",
        content=json.dumps({"run_id": "run-x", "cost_usd": 1.0, "merged": True}),
        ingested_at=_BASE + dt.timedelta(hours=1))
    sm.sync_once()

    rows = sm.scorecard_rows()
    assert len(rows) == 1
    assert rows[0] == {"run_id": "run-x", "cost_usd": 1.0, "merged": True}


def test_a_later_sync_only_fetches_blobs_recorded_since_the_last_pass(monkeypatch, tmp_path):
    """A sync stops at the first signal id already mirrored, so a steady-
    state pass fetches only the new rows' blobs — not the whole kind."""
    library_fake.patch(monkeypatch)
    monkeypatch.setattr(sm, "SCORECARD_PATH", tmp_path / "scorecard-rows.json")
    monkeypatch.setattr(sm, "JUDGE_PATH", tmp_path / "judge-rows.json")
    _seed(5)
    sm.sync_once()

    calls = []
    real_blob = library_client.get_signal_blob

    def counting_blob(sid, **kw):
        calls.append(sid)
        return real_blob(sid, **kw)

    monkeypatch.setattr(library_client, "get_signal_blob", counting_blob)

    _seed(1, start=5)  # one new row, newer than every already-mirrored one
    sm.sync_once()

    assert calls == ["sig_0005"]
    rows = sm.scorecard_rows()
    assert {r["run_id"] for r in rows} == {f"run-{i}" for i in range(6)}


def test_a_sync_pass_with_more_new_rows_than_one_page_still_stops_at_the_known_id(
        monkeypatch, tmp_path):
    """A pass walks newest-first in growing pages (`_list_new_signals`'s
    doubling) rather than one fixed-size page — exercised here with more new
    rows than the initial page size, so the first page is truncated before
    the stop id is found and a second, larger page is needed."""
    library_fake.patch(monkeypatch)
    monkeypatch.setattr(sm, "SCORECARD_PATH", tmp_path / "scorecard-rows.json")
    monkeypatch.setattr(sm, "JUDGE_PATH", tmp_path / "judge-rows.json")
    _seed(5)
    sm.sync_once()
    assert sm.scorecard_rows() is not None and len(sm.scorecard_rows()) == 5

    calls = []
    real_blob = library_client.get_signal_blob

    def counting_blob(sid, **kw):
        calls.append(sid)
        return real_blob(sid, **kw)

    monkeypatch.setattr(library_client, "get_signal_blob", counting_blob)

    new_count = sm._INITIAL_PAGE + 50  # forces at least one page-size doubling
    _seed(new_count, start=5)
    sm.sync_once()

    assert len(calls) == new_count  # only the new rows' blobs were fetched
    rows = sm.scorecard_rows()
    assert {r["run_id"] for r in rows} == {f"run-{i}" for i in range(5 + new_count)}


def test_sync_leaves_no_temp_file_behind(monkeypatch, tmp_path):
    """`_write_state` writes through a temp file and `os.replace`s it into
    place — the mirror directory holds only the final file afterward."""
    library_fake.patch(monkeypatch)
    monkeypatch.setattr(sm, "SCORECARD_PATH", tmp_path / "scorecard-rows.json")
    monkeypatch.setattr(sm, "JUDGE_PATH", tmp_path / "judge-rows.json")
    _seed(3)

    sm.sync_once()

    assert sorted(p.name for p in tmp_path.iterdir()) == ["judge-rows.json", "scorecard-rows.json"]


# --- the background sync loop (mirrors server.py's merge-queue warmer tests) -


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

    monkeypatch.setattr(sm, "sync_once", _boom)
    monkeypatch.setattr(sm.asyncio, "sleep", _fake_sleep)

    async def _run():
        with contextlib.suppress(asyncio.CancelledError):
            await sm.sync_forever()

    asyncio.run(_run())
    assert sleeps == sorted(sleeps) and sleeps[0] < sleeps[-1], (
        f"the interval did not widen under repeated failure: {sleeps}")
    assert max(sleeps) <= sm._SYNC_MAX_BACKOFF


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

    monkeypatch.setattr(sm, "sync_once", _flaky)
    monkeypatch.setattr(sm.asyncio, "sleep", _fake_sleep)

    async def _run():
        with contextlib.suppress(asyncio.CancelledError):
            await sm.sync_forever()

    asyncio.run(_run())
    assert sleeps[0] > sm._SYNC_EVERY  # backed off after the first failure
    assert sleeps[1] == sm._SYNC_EVERY  # reset after the second call succeeded


def test_a_memory_with_no_readable_blob_fails_the_pass_without_advancing(monkeypatch, tmp_path):
    """Advancing `newest_signal_id` past a row that could not be read would
    lose that row for good, so the pass fails and the next one retries it."""
    library_fake.patch(monkeypatch)
    monkeypatch.setattr(sm, "SCORECARD_PATH", tmp_path / "scorecard-rows.json")
    monkeypatch.setattr(sm, "JUDGE_PATH", tmp_path / "judge-rows.json")
    _seed(3)
    real_blob = library_client.get_signal_blob
    monkeypatch.setattr(library_client, "get_signal_blob",
                        lambda sid, **kw: None if sid == "sig_0001" else real_blob(sid, **kw))

    with pytest.raises(RuntimeError, match="sig_0001"):
        sm.sync_once()
    assert sm.scorecard_rows() is None

    monkeypatch.setattr(library_client, "get_signal_blob", real_blob)
    sm.sync_once()
    assert {r["run_id"] for r in sm.scorecard_rows()} == {"run-0", "run-1", "run-2"}
