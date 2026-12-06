#!/usr/bin/env python3
"""Health check for the automated runs. Writes health.md; exits 1 on a hard problem.

Checks: last successful run of each scheduled workflow, freshness of the
paper records, and the deployed dashboard. If Yahoo is down the runs fail and
alert; missed bars are processed in order once data returns (no gaps).
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = [("update.yml", "FX 毎時更新", 3), ("etf-paper.yml", "ETF 日次記録", 80), ("research.yml", "週次の検証", 24 * 8),
             ("gotobi-paper.yml", "ゴトー日の記録", 80), ("econmom-paper.yml", "経済モメンタムの記録", 80)]
# cron-job.org dispatches tick.yml every 30 minutes with a fine-grained token that
# expires after at most a year. GitHub's own hourly schedule keeps tick going (late)
# without it, so the run checks above would not notice; this one does.
TICK_DISPATCH_MAX_H = 6
ETF_START = "2026-12-02"
GOTOBI_START = "2026-12-04"
ECONMOM_START = "2026-12-03"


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
    # 1b) the external cron still reaches GitHub (any dispatched tick run counts, whatever its outcome)
    try:
        runs = api(f"https://api.github.com/repos/{repo}/actions/workflows/tick.yml/runs?event=workflow_dispatch&per_page=1", token)["workflow_runs"]
        age = (now - parse(runs[0]["created_at"])).total_seconds() / 3600 if runs else float("inf")
        if age > TICK_DISPATCH_MAX_H:
            hard.append(f"外部の cron（cron-job.org）からの tick の起動が {age:.0f} 時間ない（許容 {TICK_DISPATCH_MAX_H} 時間）。"
                        "cron-job.org の実行履歴を確認し、401 ならトークンを作り直して Authorization ヘッダーを差し替える")
    except Exception as e:
        soft.append(f"tick の起動履歴を取得できず {e!r}"[:160])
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
    gt_p = root / "state" / "gotobi_paper.json"
    if gt_p.exists():
        gt = json.loads(gt_p.read_text())
        if gt.get("last_day"):
            age = (today - date.fromisoformat(gt["last_day"])).days
            if age > 6:
                hard.append(f"ゴトー日の記録の最新が {gt['last_day']}（{age} 日前）")
        elif today > date.fromisoformat(GOTOBI_START) + timedelta(days=4):
            hard.append("ゴトー日の記録がまだ始まっていない（開始から4日以上経過）")
    em_p = root / "state" / "econmom_paper.json"
    if em_p.exists():
        em = json.loads(em_p.read_text())
        if em.get("last_date"):
            age = (today - date.fromisoformat(em["last_date"])).days
            if age > 6:
                hard.append(f"経済モメンタムの記録の最新が {em['last_date']}（{age} 日前）")
        elif today > date.fromisoformat(ECONMOM_START) + timedelta(days=5):
            hard.append("経済モメンタムの記録がまだ始まっていない（開始から5日以上経過）")
        pend = em.get("pending")
        if pend and (now - parse(pend["since"])).total_seconds() > 3 * 86400:
            hard.append(f"経済モメンタムの {pend['month']} 月末の判定が3日以上できていない（{pend.get('error', '')[:80]}）")
    # 2b) Alpaca paper trading (M2), once configured
    alp = root / "site" / "research" / "alpaca.json"
    if alp.exists():
        a = json.loads(alp.read_text())
        if a.get("status") == "active":
            age = (now - parse(a["updated_at"])).total_seconds() / 3600
            if age > 80:
                hard.append(f"Alpaca ペーパー口座の記録が {age:.0f} 時間更新されていない")
            handled = set(a.get("unshortable") or {})
            rej = sorted({o["symbol"] for o in a.get("orders", []) if o.get("status") == "rejected" and o.get("signal") == a.get("signal")} - handled)
            if rej:
                soft.append(f"Alpaca で拒否された注文がある（{a.get('signal')} 判定分：{', '.join(rej)}）")
    # 3) the deployed dashboard is fresh
    owner, name = repo.split("/")
    try:
        d = api(f"https://{owner}.github.io/{name}/data/dashboard.json?t={int(now.timestamp())}", None)
        age = (now - parse(d["generated_at"])).total_seconds() / 3600
        if age > 3:
            hard.append(f"公開中のダッシュボードの更新が {age:.1f} 時間前")
    except Exception as e:
        hard.append(f"公開中のダッシュボードを読めない {e!r}"[:160])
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
