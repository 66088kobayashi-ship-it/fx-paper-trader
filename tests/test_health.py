"""health: each check raises its alert, and a healthy setup raises none."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import health as H  # noqa: E402

NOW = datetime(2026, 12, 10, 3, 0, tzinfo=timezone.utc)  # Thursday, 12:00 JST
REPO = "owner/repo"


def ago(hours: float) -> str:
    return (NOW - timedelta(hours=hours)).isoformat().replace("+00:00", "Z")


def fake_api(runs_age=None, tick_age=0.5, dash_age=0.5, fail=()):
    """Stand-in for the GitHub API and the Pages site. Ages in hours; None = no run at all."""
    runs_age = runs_age or {}

    def api(url, token=None):
        for key in fail:
            if key in url:
                raise OSError("network down")
        if "github.io" in url:
            return {"generated_at": ago(dash_age)}
        wf = url.split("/workflows/")[1].split("/")[0]
        age = tick_age if wf == "tick.yml" else runs_age.get(wf, 1)
        return {"workflow_runs": [] if age is None else [{"created_at": ago(age), "updated_at": ago(age)}]}

    return api


def make_root(tmp_path: Path, **override) -> Path:
    files = {
        "paper_state.json": {"last_bar": "2026-12-09"},
        "etf_paper.json": {"last_date": "2026-12-09"},
        "gotobi_paper.json": {"last_day": "2026-12-10"},
        "econmom_paper.json": {"last_date": "2026-12-09", "pending": None},
    }
    files.update(override)
    (tmp_path / "state").mkdir(parents=True)
    (tmp_path / "site" / "research").mkdir(parents=True)
    for name, obj in files.items():
        if obj is not None:
            (tmp_path / "state" / name).write_text(json.dumps(obj))
    return tmp_path


def check(tmp_path, api=None, **override):
    return H.run_checks(NOW, REPO, None, api=api or fake_api(), root=make_root(tmp_path, **override))


def test_healthy_setup_raises_nothing(tmp_path):
    assert check(tmp_path) == ([], [])


def test_late_workflow_is_a_problem(tmp_path):
    hard, _ = check(tmp_path, api=fake_api(runs_age={"etf-paper.yml": 81}))
    assert len(hard) == 1 and "etf-paper.yml" in hard[0]
    hard, _ = check(tmp_path / "b", api=fake_api(runs_age={"update.yml": None}))  # never succeeded
    assert len(hard) == 1 and "update.yml" in hard[0]


def test_external_cron_stopped_is_a_problem(tmp_path):
    assert check(tmp_path, api=fake_api(tick_age=5.9))[0] == []
    hard, _ = check(tmp_path / "b", api=fake_api(tick_age=7))
    assert len(hard) == 1 and "cron-job.org" in hard[0]
    hard, _ = check(tmp_path / "c", api=fake_api(tick_age=None))
    assert len(hard) == 1 and "cron-job.org" in hard[0]


def test_api_error_is_only_a_note(tmp_path):
    hard, soft = check(tmp_path, api=fake_api(fail=("update.yml",)))
    assert hard == [] and len(soft) == 1 and "FX 毎時更新" in soft[0]
    hard, soft = check(tmp_path / "b", api=fake_api(fail=("tick.yml",)))
    assert hard == [] and len(soft) == 1 and "tick" in soft[0]


def test_stale_records(tmp_path):
    hard, _ = check(tmp_path, **{"etf_paper.json": {"last_date": "2026-12-03"}})
    assert len(hard) == 1 and "ETF" in hard[0]
    hard, _ = check(tmp_path / "b", **{"gotobi_paper.json": {"last_day": "2026-12-01"}})
    assert len(hard) == 1 and "ゴトー日" in hard[0]


def test_econmom_not_started_and_pending_decision(tmp_path):
    hard, _ = check(tmp_path, **{"econmom_paper.json": {"last_date": None, "pending": None}})  # start 12/03 + 7 days
    assert len(hard) == 1 and "まだ始まっていない" in hard[0]
    late = {"last_date": "2026-12-09", "pending": {"month": "2026-11", "since": ago(80), "error": "OECD 503"}}
    hard, _ = check(tmp_path / "b", **{"econmom_paper.json": late})
    assert len(hard) == 1 and "2026-11" in hard[0] and "OECD 503" in hard[0]
    recent = {"last_date": "2026-12-09", "pending": {"month": "2026-11", "since": ago(10)}}
    assert check(tmp_path / "c", **{"econmom_paper.json": recent})[0] == []


def test_dashboard_not_updated(tmp_path):
    hard, _ = check(tmp_path, api=fake_api(dash_age=4))
    assert len(hard) == 1 and "ダッシュボード" in hard[0]
    hard, _ = check(tmp_path / "b", api=fake_api(fail=("github.io",)))
    assert len(hard) == 1 and "読めない" in hard[0]
