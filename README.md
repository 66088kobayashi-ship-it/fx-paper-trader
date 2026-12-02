# fx-paper-trader — USD/JPY 自動ペーパートレード（fx_mom_v1）

yfinance の日足で `fx_mom_v1` を毎時実行し、仮想口座を積み上げて GitHub Pages のダッシュボードに出します。手作業ゼロ、サーバー不要。

```
GitHub Actions (毎時)
  └ run.py
     ├ yfinance: USDJPY=X 日足 + 15分足の最新値
     ├ バックテスト   … backtest_start 〜 ペーパー開始前日（毎回再計算）
     ├ ペーパー口座   … state/paper_state.json を読み、新しく確定した日足だけ処理して保存（追記のみ）
     └ site/data/dashboard.json を生成
  ├ state/ を commit（新しい日足が確定した時だけ差分が出る）
  └ site/ を Pages にデプロイ
```

## セットアップ（5分）

1. このフォルダを **public** リポジトリとして push（private で Pages を使うには有料プランが必要）
2. Settings → Pages → Build and deployment → Source を **GitHub Actions** に変更
3. Actions タブ → `update` → **Run workflow**
4. 完了後 `https://<user>.github.io/<repo>/` をスマホで開き、ホーム画面に追加

初回実行の日がペーパー口座の開始日になります（`config.json` の `"paper_start": "auto"`）。日付を固定したい場合は `"2026-12-01"` のように指定。

## 売買ルール（fx_mom_v1）

| 項目 | 内容 |
|---|---|
| トレンド | 終値 > SMA200 なら上昇、< なら下降 |
| エントリー | トレンド方向に直近20日の高値/安値を**終値で**ブレイク → **翌日始値**で約定 |
| 決済 | ATR(14)×3 のシャンデリア型トレーリングストップ（含み益方向にのみ移動、日中の高安でヒット判定、窓開けは始値約定）／終値が SMA200 を逆方向に抜けたら翌日始値 |
| サイズ | 1トレードの損失 = 資金の1%（ストップ幅 = 3ATR）、1,000通貨単位、最大10倍 |
| コスト | スプレッド 0.3pips、ストップ時スリッページ 0.2pips |

`breakout_lookback: 0` にするとブレイクアウト条件を外し「SMA200 の向きに常時ポジション＋ATRストップ」になります（ストップ後は反転まで同方向を見送り）。

## 設計上の決め事

- **ルックアヘッドなし**：判定は確定した日足の終値のみ。Yahoo の FX 日足はロンドン時間で日付が切り替わるので、取引所日付が変わるまで当日足は「形成中」として扱い、チャート表示にだけ使う。
- **バックテストとペーパーは同じ関数**（`strategy.process_bar`）。テストで「1回で全期間を回す」と「状態を JSON 保存しながら37分割で回す」の結果が一致することを保証。
- **フォワード記録は書き換えない**：ペーパー口座は処理済みの最終日以降の足だけを進める。`config.json` のパラメータを変えると fingerprint 不一致で実行が止まるので、変えたら `Run workflow` で `reset_paper` にチェックして口座をリセットする（記録が混ざるのを防ぐため）。
- **データ異常**：OHLC の矛盾を修正し、値幅10%超のバーは異常ティックとしてヒゲを丸める。
- **更新停止の検知**：最終更新から3時間以上経つとダッシュボードに警告が出る。スケジュール実行が失敗すると GitHub からメール通知も届く。

## ローカル実行

```bash
pip install -r requirements.txt
python -m pytest -q
python run.py                       # 実データ（yfinance）
python scripts/make_synthetic.py /tmp/syn.csv
python run.py --csv /tmp/syn.csv --now 2026-12-02T01:00:00Z --state /tmp/s.json   # オフライン
cd site && python -m http.server 8000
```

## 構成

```
config.json            パラメータ（変更したら reset_paper）
run.py                 エントリーポイント
fxpaper/strategy.py    エンジン本体（バー単位・状態はJSON）
fxpaper/indicators.py  SMA / Wilder ATR / 直近高安
fxpaper/data.py        yfinance取得・クリーニング・確定足判定
fxpaper/metrics.py     成績指標
fxpaper/report.py      dashboard.json 生成
site/                  ダッシュボード（Lightweight Charts v5.3.0 同梱）
state/                 ペーパー口座の状態（Actions が commit）
tests/                 pytest
```

## 制約

- スワップポイント未計上。USD/JPY の買いは長期保有でスワップ益が大きいので、買い持ち比較・ロング成績はどちらも実際より低めに出る。
- yfinance は非公式 API。Actions の IP で一時的にレート制限されることがあり、その回は失敗→次の回で回復する（取得はバックオフ付きでリトライ）。
- GitHub のスケジュール実行は混雑時に数十分遅れることがある。
- 日足ベースなので「リアルタイム」は表示（現在値・含み損益）の話で、判定は1日1回。
