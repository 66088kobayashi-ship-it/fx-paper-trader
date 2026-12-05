#!/usr/bin/env python3
"""Start scheduled workflows whose latest cron slot has no run yet.

GitHub's `schedule` trigger is best effort: runs can be hours late or never
happen (worst for new repositories). An external cron (cron-job.org, see
README) dispatches tick.yml every 30 minutes; this script then dispatches each
scheduled workflow whose most recent cron slot (read from its own workflow
file) has no run created since. Every target is idempotent, so a duplicate
start only repeats a no-op.

  GITHUB_REPOSITORY=owner/repo GH_TOKEN=... python scripts/tick.py [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGETS = ["update.yml", "etf-paper.yml", "gotobi-paper.yml", "econmom-paper.yml", "health.yml", "research.yml", "shape-fetch.yml"]
GRACE = timedelta(minutes=10)  # give GitHub's own trigger a head start
LOOKBACK = timedelta(days=8)  # covers the weekly research slot
API = "https://api.github.com"


# ------------------------------------------------------------------ cron
def crons(path: Path) -> list[str]:
    return re.findall(r"""cron:\s*["']([^"']+)["']""", path.read_text())


def _field(spec: str, value: int, lo: int, hi: int) -> bool:
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/")
            step = int(s)
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            a, b = (int(x) for x in part.split("-"))
        else:
            a = int(part)
            b = hi if step > 1 else a
        if a <= value <= b and (value - a) % step == 0:
            return True
    return False


def matches(expr: str, t: datetime) -> bool:
    """Standard 5-field cron in UTC (day-of-week 0 or 7 = Sunday)."""
    mi, hr, dom, mon, dow = expr.split()
    wd = (t.weekday() + 1) % 7
    dom_ok = _field(dom, t.day, 1, 31)
    dow_ok = _field(dow, wd, 0, 7) or (wd == 0 and _field(dow, 7, 0, 7))
    day_ok = (dom_ok or dow_ok) if (dom != "*" and dow != "*") else (dom_ok and dow_ok)
    return _field(mi, t.minute, 0, 59) and _field(hr, t.hour, 0, 23) and _field(mon, t.month, 1, 12) and day_ok


def last_slot(exprs: list[str], at: datetime) -> datetime | None:
    """Latest minute <= `at` matched by any of the expressions (within LOOKBACK)."""
    t = at.astimezone(timezone.utc).replace(second=0, microsecond=0)
    stop = t - LOOKBACK
    while t >= stop:
        if any(matches(e, t) for e in exprs):
            return t
        t -= timedelta(minutes=1)
    return None


def parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def is_due(slot: datetime | None, runs: list[dict]) -> bool:
    """Due when the slot exists and no run (any trigger, any outcome) was created since."""
    return slot is not None and not any(parse(r["created_at"]) >= slot for r in runs)


# ------------------------------------------------------------------ GitHub API
def _req(method: str, url: str, token: str | None, body: dict | None = None):
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "fx-paper-trader-tick"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    if data:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read().decode()
        return json.loads(raw) if raw else None


def list_runs(repo: str, wf: str, token: str | None) -> list[dict]:
    return _req("GET", f"{API}/repos/{repo}/actions/workflows/{wf}/runs?per_page=20", token)["workflow_runs"]


def workflow_state(repo: str, wf: str, token: str | None) -> str:
    """"active", or "disabled_manually" etc. (shape-fetch turns itself off when done)."""
    return _req("GET", f"{API}/repos/{repo}/actions/workflows/{wf}", token)["state"]


def dispatch(repo: str, wf: str, token: str | None, ref: str = "main") -> None:
    _req("POST", f"{API}/repos/{repo}/actions/workflows/{wf}/dispatches", token, {"ref": ref})


def run(now: datetime, repo: str, token: str | None, dry: bool = False, runs_of=list_runs, start=dispatch, root: Path = ROOT,
        state_of=workflow_state) -> tuple[list[str], list[str]]:
    started, errors = [], []
    for wf in TARGETS:
        path = root / ".github" / "workflows" / wf
        if not path.exists():
            continue
        slot = last_slot(crons(path), now - GRACE)
        try:
            runs = runs_of(repo, wf, token)
            last = max((r["created_at"] for r in runs), default=None)
            due = is_due(slot, runs)
            print(f"[tick] {wf:<17} slot {slot:%Y-%m-%d %H:%M}Z  last run {last}  -> {'START' if due else 'ok'}" if slot else f"[tick] {wf}: no slot")
            if due and state_of(repo, wf, token) != "active":
                print(f"[tick] {wf}: disabled, skipped")
                continue
            if due:
                if not dry:
                    start(repo, wf, token)
                started.append(wf)
        except Exception as e:
            errors.append(f"{wf}: {e!r}"[:200])
            print(f"[tick] {wf}: error {e!r}")
    return started, errors


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    repo = os.environ.get("GITHUB_REPOSITORY", "66088kobayashi-ship-it/fx-paper-trader")
    started, errors = run(datetime.now(timezone.utc), repo, os.environ.get("GH_TOKEN"), a.dry_run)
    print(f"[tick] started {started or 'nothing'}" + (f"; errors {errors}" if errors else ""))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
