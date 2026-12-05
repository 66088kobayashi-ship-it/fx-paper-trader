"""Evidence meters over the forward records (evidence_board.py)."""
import json
import subprocess
from datetime import date, timedelta
import sys
from pathlib import Path

import numpy as np
import pytest

import evidence_board as EB
from fxpaper import evidence as EV

ROOT = Path(__file__).resolve().parent.parent


def _write(root: Path, rel: str, obj: dict) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj))


def _records(root: Path, fx_values, gotobi_days, econ_rets):
    _write(root, "state/paper_state.json", {"strategy": "fx_mom_v1", "start": "2026-12-02", "params": {"initial_capital": 1000000},
                                            "equity": [{"time": (date(2026, 12, 3) + timedelta(days=i)).isoformat(), "value": v}
                                                       for i, v in enumerate(fx_values)]})
    _write(root, "state/gotobi_paper.json", {"name": "gotobi_short_v1", "start": "2026-12-04", "days": gotobi_days})
    _write(root, "state/econmom_paper.json", {"name": "fx_econmom_fwd_v1", "start": "2026-12-03",
                                              "days": [{"date": (date(2027, 1, 4) + timedelta(days=i)).isoformat(), "ret": r}
                                                       for i, r in enumerate(econ_rets)]})


def test_meters_use_the_forward_outcomes(tmp_path):
    gotobi = [{"day": "2026-12-04", "gotobi": True, "pips": -20.2}, {"day": "2026-12-07", "gotobi": False, "pips": 50.0},
              {"day": "2026-12-08", "gotobi": False, "missing": True}, {"day": "2026-12-10", "gotobi": True, "pips": 10.0}]
    _records(tmp_path, [1000000, 1003000, 1001500], gotobi, [0.001, -0.0005])
    by = {m["key"]: EB.meter(m, tmp_path) for m in EB.METERS}
    fx = by["fx_mom_v1"]
    assert fx["n"] == 3 and [h["time"] for h in fx["history"]] == ["2026-12-03", "2026-12-04", "2026-12-05"]
    assert fx["value"] == pytest.approx(EV.eprocess([0.0, 3000.0, -1500.0], 1500.0)[-1], abs=1e-4)
    g = by["gotobi_short_v1"]  # only gotobi days count; the other days are a reference in the record
    assert g["n"] == 2 and g["value"] == pytest.approx(EV.eprocess([-20.2, 10.0], 25.0)[-1], abs=1e-4)
    e = by["fx_econmom_fwd_v1"]
    assert e["n"] == 2 and e["value"] == pytest.approx(EV.eprocess([0.001, -0.0005], 0.0014)[-1], abs=1e-4)
    assert all(m["passed_on"] is None for m in by.values())


def test_pass_is_dated_and_kept(tmp_path):
    vals = list(1000000 + np.cumsum([1500.0] * 120))
    vals += [vals[-1] - 3000.0 * k for k in range(1, 40)]  # it falls back afterwards
    _records(tmp_path, vals, [], [])
    fx = EB.meter(EB.METERS[0], tmp_path)
    assert fx["passed_on"] is not None and fx["max"] >= EV.PASS and fx["value"] < fx["max"]


def test_missing_or_foreign_records(tmp_path):
    m = EB.meter(EB.METERS[1], tmp_path)
    assert m["n"] == 0 and m["value"] == 1.0
    _write(tmp_path, "state/gotobi_paper.json", {"name": "something_else", "days": []})
    m = EB.meter(EB.METERS[1], tmp_path)
    assert m["value"] is None and "something_else" in m["note"]


def test_board_file(tmp_path):
    _records(tmp_path, [1000000, 1000500], [{"day": "2026-12-04", "gotobi": True, "pips": 5.0}], [])
    out = tmp_path / "evidence.json"
    run = subprocess.run([sys.executable, str(ROOT / "evidence_board.py"), "--root", str(tmp_path), "--out", str(out)],
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    board = json.loads(out.read_text())
    assert board["pass"] == EV.PASS and [m["key"] for m in board["meters"]] == ["fx_mom_v1", "gotobi_short_v1", "fx_econmom_fwd_v1"]


def test_units_are_the_registered_ones():
    assert {m["key"]: m["unit"] for m in EB.METERS} == {"fx_mom_v1": 1500.0, "gotobi_short_v1": 25.0, "fx_econmom_fwd_v1": 0.0014}
