"""tick: start a scheduled workflow only when its latest cron slot has no run."""
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import tick  # noqa: E402


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def test_cron_matching():
    assert tick.matches("7 * * * *", utc(2026, 12, 3, 4, 7))
    assert not tick.matches("7 * * * *", utc(2026, 12, 3, 4, 8))
    assert tick.matches("47 1,4 * * 1-5", utc(2026, 12, 3, 4, 47))  # Thursday
    assert not tick.matches("47 1,4 * * 1-5", utc(2026, 12, 5, 4, 47))  # Saturday
    assert tick.matches("23 */3 * * *", utc(2026, 12, 3, 6, 23))
    assert not tick.matches("23 */3 * * *", utc(2026, 12, 3, 7, 23))
    assert tick.matches("37 21 * * 0", utc(2026, 12, 6, 21, 37))  # Sunday
    assert tick.matches("37 21 * * 7", utc(2026, 12, 6, 21, 37))


def test_last_slot():
    assert tick.last_slot(["41 22 * * 1-5"], utc(2026, 12, 3, 4, 10)) == utc(2026, 12, 2, 22, 41)
    assert tick.last_slot(["41 22 * * 1-5"], utc(2026, 12, 7, 4, 10)) == utc(2026, 12, 4, 22, 41)  # Mon -> Fri
    assert tick.last_slot(["7 * * * *"], utc(2026, 12, 3, 4, 3)) == utc(2026, 12, 3, 3, 7)


def test_reads_cron_from_the_workflow_files():
    root = Path(__file__).resolve().parent.parent
    for wf in tick.TARGETS:
        assert tick.crons(root / ".github" / "workflows" / wf), wf


def _runs(*ts):
    return [{"created_at": t} for t in ts]


def test_is_due_counts_any_run_after_the_slot():
    slot = utc(2026, 12, 2, 22, 41)
    assert tick.is_due(slot, _runs("2026-12-02T09:00:00Z"))
    assert not tick.is_due(slot, _runs("2026-12-02T09:00:00Z", "2026-12-03T04:21:34Z"))
    assert tick.is_due(slot, [])
    assert not tick.is_due(None, [])


def test_run_starts_only_overdue_workflows(tmp_path):
    wfdir = tmp_path / ".github" / "workflows"
    wfdir.mkdir(parents=True)
    (wfdir / "update.yml").write_text('on:\n  schedule:\n    - cron: "7 * * * *"\n')
    (wfdir / "etf-paper.yml").write_text('on:\n  schedule:\n    - cron: "41 22 * * 1-5"\n')
    now = utc(2026, 12, 3, 4, 20)
    history = {
        "update.yml": _runs("2026-12-03T04:08:00Z"),  # this hour's run happened
        "etf-paper.yml": _runs("2026-12-02T09:00:00Z"),  # last night's 22:41 slot was dropped
    }
    started_calls = []
    started, errors = tick.run(now, "o/r", None, runs_of=lambda repo, wf, tok: history[wf],
                               start=lambda repo, wf, tok: started_calls.append(wf), root=tmp_path, state_of=_active)
    assert started == ["etf-paper.yml"] == started_calls and errors == []
    # within the grace period GitHub's own trigger gets a chance first
    started, _ = tick.run(utc(2026, 12, 3, 5, 12), "o/r", None, runs_of=lambda repo, wf, tok: history[wf],
                          start=lambda *a: None, root=tmp_path, state_of=_active)
    assert "update.yml" not in started


def _active(*a):
    return "active"


def test_disabled_workflow_is_skipped(tmp_path):
    wfdir = tmp_path / ".github" / "workflows"
    wfdir.mkdir(parents=True)
    (wfdir / "shape-fetch.yml").write_text('on:\n  schedule:\n    - cron: "17 */2 * * *"\n')
    calls = []
    started, errors = tick.run(utc(2026, 12, 3, 4, 40), "o/r", None, runs_of=lambda *a: [],
                               start=lambda repo, wf, tok: calls.append(wf), root=tmp_path,
                               state_of=lambda repo, wf, tok: "disabled_manually")
    assert started == [] == calls and errors == []


def test_api_error_is_reported_not_raised(tmp_path):
    wfdir = tmp_path / ".github" / "workflows"
    wfdir.mkdir(parents=True)
    (wfdir / "update.yml").write_text('cron: "7 * * * *"\n')

    def boom(*a):
        raise OSError("api down")

    started, errors = tick.run(utc(2026, 12, 3, 4, 20), "o/r", None, runs_of=boom, start=boom, root=tmp_path)
    assert started == [] and len(errors) == 1
