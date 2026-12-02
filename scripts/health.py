#!/usr/bin/env python3
"""Health check for the automated runs. Writes health.md; exits 1 on a hard problem.

Checks: last successful run of each scheduled workflow, freshness of the
paper records, the deployed dashboard, and the fallback data source (soft).
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = [("update.yml", "FX 毎時更新", 3), ("etf-paper.yml", "ETF 日次記録", 80), ("research.yml", "週次の検証", 24 * 8)]
ETF_START = "2026-12-02"


def http_json(url: str, token: str | None = None, timeout: int = 30):
    req = urllib.request.Request(url, headers={"User-Agent": "fx-paper-trader-health", **({"Authorization": f"Bearer {token}"} if token else {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def http_ok(url: str, timeout: int = 20) -> tuple[bool, str]:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (fx-paper-trader-health)"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(400).decode(errors="replace")
            return ("Close" in body or "close" in body), body[:60].replace("\n", " ")
    except Exception as e:
        return False, repr(e)[:80]


def parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def run_checks(now: datetime, repo: str, token: str | None, api=http_json, probe=http_ok, root: Path = ROOT) -> tuple[list, list]:
    hard, soft = [], []
    # 1) scheduled workflows succeeded recently
    for wf, label, max_h in WORKFLOWS:
        try:
            runs = api(f"https://api.github.com/repos/{repo}/actions/workflows/{wf}/runs?status=success&per_page=1", token)["workflow_runs"]
            age = (now - parse(runs[0]["updated_at"])).total_seconds() / 3600 if runs else float("inf")
            if age > max_h:
                hard.append(f"{label}（{wf}）の最後の成功が {age:.0f} 時間前（許容 {max_h} 時間）")
        except Exception as e:
            soft.append(f"{label}: GitHub API で実行履歴を取得できず {e!r}"[:160])
    # 2) paper records are moving
    today = now.date()
    fx = json.loads((root / "state" / "paper_state.json").read_text()) if (root / "state" / "paper_state.json").exists() else None
    if fx and fx.get("last_bar"):
        age = (today - date.fromisoformat(fx["last_bar"])).days
        if age > 5:
            hard.append(f"FX ペーパーの最新の足が {fx['last_bar']}（{age} 日前）")
    etf_p = root / "state" / "etf_paper.json"
    if etf_p.exists():
        etf = json.loads(etf_p.read_text())
        if etf.get("last_date"):
            age = (today - date.fromisoformat(etf["last_date"])).days
            if age > 6:
                hard.append(f"ETF フォワードの最新の終値が {etf['last_date']}（{age} 日前）")
        elif today > date.fromisoformat(ETF_START) + timedelta(days=4):
            hard.append("ETF フォワードの記録がまだ始まっていない（開始から4日以上経過）")
    # 3) the deployed dashboard is fresh
    owner, name = repo.split("/")
    try:
        d = api(f"https://{owner}.github.io/{name}/data/dashboard.json?t={int(now.timestamp())}", None)
        age = (now - parse(d["generated_at"])).total_seconds() / 3600
        if age > 3:
            hard.append(f"公開中のダッシュボードの更新が {age:.1f} 時間前")
    except Exception as e:
        hard.append(f"公開中のダッシュボードを読めない {e!r}"[:160])
    # 4) fallback data source alive (soft)
    for code in ("usdjpy", "spy.us"):
        ok, info = probe(f"https://stooq.com/q/d/l/?s={code}&i=d")
        if not ok:
            soft.append(f"代替データ源（Stooq {code}）が使えない：{info}")
    return hard, soft


def main() -> int:
    repo = os.environ.get("GITHUB_REPOSITORY", "66088kobayashi-ship-it/fx-paper-trader")
    token = os.environ.get("GH_TOKEN")
    now = datetime.now(timezone.utc)
    hard, soft = run_checks(now, repo, token)
    lines = [f"ヘルスチェック {now.astimezone(timezone(timedelta(hours=9))):%Y-%m-%d %H:%M} JST", ""]
    lines += ["**異常**"] + [f"- {x}" for x in hard] + [""] if hard else ["異常なし", ""]
    if soft:
        lines += ["**注意**"] + [f"- {x}" for x in soft]
    Path("health.md").write_text("\n".join(lines) + "\n")
    if soft:
        Path("health_soft.md").write_text("\n".join(["**注意（自動運用は継続中）**"] + [f"- {x}" for x in soft]) + "\n")
    print("\n".join(lines))
    return 1 if hard else 0


if __name__ == "__main__":
    sys.exit(main())
