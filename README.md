# fx-paper-trader — 自動ペーパートレードと事前登録の検証

ダッシュボードは4タブ：**まとめ**（3つのフォワード記録の現在地、判定日までの残り日数と基準、月ごとの結果。既定のタブ）／**ETF v2**（60/40＋トレンド20% のフォワードと Alpaca ペーパー口座）／**FX**（ゴトー日の売り・経済モメンタムのフォワードと、USD/JPY の fx_mom_v1。fx_mom_v1 は検証の結果優位性なし・記録のため継続）／**検証**。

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

## これまでの結果（要約）

どれも結果を見る前に `PREREGISTRATION.md` でルールと基準を固定し、1回だけ実行した。詳細はダッシュボードの検証タブ。

| 検証 | 結果 |
|---|---|
| fx_mom_v1（USD/JPY のトレンドフォロー） | 優位性なし。記録のため運用は継続 |
| ETF トレンドフォロー v1（A・B） | 不合格 |
| ETF v2（60/40 80%＋A 20%） | 合格。ただし 2007〜2023年は登録前に結果が見えていた期間なので弱い証拠。1975〜2006年の代用データ（v2-past）でも合格 |
| fx_meta_v1（機械学習フィルター） | 不合格（フィルター後のシャープ −0.04、採用54回） |
| fx_replicate_v1（論文の予測ルール4つ） | 4つとも不合格（論文の期間の後、Holm 補正後） |
| fx_econmom_v1（経済モメンタム） | 合格（2017年4月以降、シャープ 0.44） |
| fx_econmom_rt_v1（当時の公表値でやり直し） | 合格（シャープ 0.56）。合格はデータの改定のせいではない |
| fx_shape_v1（チャートの形でエントリー・損切り・利確） | 不合格（2016年以降の7,477回で1回あたり +0.03R、t 1.69 が基準の 2.0 に届かず。ほかの4条件は満たした） |

フォワード（登録後のデータだけで記録中）。2027-12-31（1年）はどれも途中経過を見るだけで、判断はしない。

| 記録 | 開始 | 2028-12-31（2年） | 2029-12-31（3年） |
|---|---|---|---|
| ETF v2 | 2026-12-02 | シャープが 60/40 より 0.2 以上低い、または最大DD が深い → 採用しない | — |
| gotobi_short_v1（ゴトー日の売り） | 2026-12-04 | 1回あたりの平均 ≤ 0銭 → 中止 | 平均 > 0 かつ片側 p ≤ 0.05 → 合格 |
| fx_econmom_fwd_v1（経済モメンタム） | 2026-12-03 | シャープ < −0.5 → 中止 | シャープ > 0 → 続ける |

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
| スワップ | 米国3ヶ月金利（^IRX）− 日銀政策金利 を日割り計上。業者の取り分0.5%を控除（買いは受取、売りは支払い）。週末は月曜に3日分 |

`breakout_lookback: 0` にするとブレイクアウト条件を外し「SMA200 の向きに常時ポジション＋ATRストップ」になります（ストップ後は反転まで同方向を見送り）。

## 設計上の決め事

- **ルックアヘッドなし**：判定は確定した日足の終値のみ。Yahoo の FX 日足はロンドン時間で日付が切り替わるので、取引所日付が変わるまで当日足は「形成中」として扱い、チャート表示にだけ使う。
- **バックテストとペーパーは同じ関数**（`strategy.process_bar`）。テストで「1回で全期間を回す」と「状態を JSON 保存しながら37分割で回す」の結果が一致することを保証。
- **フォワード記録は書き換えない**：ペーパー口座は処理済みの最終日以降の足だけを進める。`config.json` のパラメータを変えると fingerprint 不一致で実行が止まるので、変えたら `Run workflow` で `reset_paper` にチェックして口座をリセットする（記録が混ざるのを防ぐため）。
- **データ異常**：OHLC の矛盾を修正し、値幅10%超のバーは異常ティックとしてヒゲを丸める。
- **更新停止の検知**：最終更新から3時間以上経つとダッシュボードに警告が出る。スケジュール実行が失敗すると GitHub からメール通知も届く。

## 検証タブ（research.py）

週1回（月曜朝）と関連ファイルの push 時に `research` ワークフローが実行し、`site/research/research.json` を commit します。

- 現行ルールのスワップあり/なし、買いのみ、USD/JPY 1倍買い持ち（スワップあり/なし）の比較
- 現行ルールの買い・売り別の損益（値幅とスワップに分解）
- SMA(100/150/200/250) × ATR倍率(2〜4) × ブレイク期間(なし/10/20/40/55) × 方向(両方/買いのみ) の200通り
- 期間を前半/後半に分け、前半で良かった設定が後半も良いか（順位相関）

- 8通貨ペア（USD/JPY, EUR/JPY, EUR/USD, GBP/USD, AUD/USD, NZD/USD, USD/CAD, USD/CHF）に同じルールを適用したポートフォリオ（各ペアにリスク1%、損益は円換算、スワップは除外）と、その100通りの総当たり

- キャリー戦略（2005〜、2008年を含む）：8通貨を政策金利（BIS）で順位付けし、上位k通貨買い・下位k通貨売り（または円で調達）。入れ替え頻度・モメンタムフィルターを含む72通りと、円売りバスケットとの比較、金利収入と為替損益の分解、年別リターン

比較はシャープレシオで見ます。リスク1%運用と1倍買い持ちでは値動きの大きさが違うので、年率リターンを直接比べても意味がありません。

## ETFトレンドフォロー（事前登録）

`PREREGISTRATION.md` にルール・期間・合格基準を**検証前に**固定してから `research_etf.py` を実行した。ルールを変えるときは v2 として新しく登録し、v1 の結果は残す。

### v2-past（1975〜2006 の未使用期間）

`research_past.py`（`past` ワークフローを手動実行。まず `check` でデータの単位・接続・欠損だけを確認し、そのあと `run` を1回）。指数・BIS為替・Yahoo利回り・Shiller配当で代用。結果は `site/research/past.json`。

### fx_meta_v1（fx_mom_v1 ＋ 機械学習フィルター）

`research_ml.py`（`ml` ワークフローを手動実行。まず `check` で候補数だけを確認し、`PREREGISTRATION.md` の fx_meta_v1 の節を確定して commit してから `run` を1回）。fx_mom_v1 のエントリー候補ごとに LightGBM が「取る／見送る」だけを決め、損切り・決済・サイズは変えない。

- ラベル：候補日から実際にエンジンで入って決済したときの R（`fxpaper/meta.py` の `trade_from`）
- 学習：毎年1月1日に作り直し、その時点で**決済済み**の候補だけを使う（ラベルの未来漏れなし）
- 比較：フィルターなし、同じ採用率のランダムフィルター100回
- 結果は `site/research/ml.json`。LightGBM は `requirements-research.txt`（研究用。毎時の update には入れていない）

### fx_shape_v1（チャートの形から日中のエントリー・損切り・利確を選ぶ）

`research_shape.py`（`shape` ワークフローを手動実行）。15分足の直近32本の形（ATR で正規化）と時刻から、12通りの行動（買い／売り × 損切り1・2 ATR × 利確1・2・3 ATR）それぞれの R を LightGBM で予測し、最大の予測が 0.10R を超えたときだけその行動を取る。ポジションは同時に1つ、NY 16:45 までに必ず決済。

1. `fetch`：Dukascopy の1分足（2012〜）を取得。`shape-fetch` ワークフローが2時間ごとに自動で続きを取り（1回あたり最大約100分、Actions のキャッシュで引き継ぐ）、そろったら `check` を起動して自分を無効化する。接続が時々タイムアウトするため、失敗した月は5分おいて再試行し、3回続けて失敗したらその回は止める
2. `check`：データの範囲、1時間足ファイルとの突き合わせ、判断の数、2016年より前のラベルの統計だけを表示（モデルも主期間の成績も計算しない）
3. `PREREGISTRATION.md` の fx_shape_v1 を確定して commit（2026-12-05 確定）
4. `run` を1回 → `site/research/shape.json`

- ラベル：判断した足の次の足の始値で入り、損切り・利確・時間切れのどれに先に当たったかの R（トリプルバリア、スプレッド・スリッページ込み、同じ足で両方なら損切り）。実装は `fxpaper/barrier.py`。ベクトル化した計算が1本ずつのループと一致することをテストで確認
- 学習：毎年1月1日に作り直し、時間切れの時刻がその日より前の判断だけを使う（ラベルの未来漏れなし）
- 比較：同じ取引率・同じ行動の割合で、タイミングだけ無作為にした100回
- オフライン：`python research_shape.py --bars-csv m15.csv --now 2026-12-04T00:00:00Z`（合成データは `scripts/make_synthetic_intraday.py`）

### 証拠メーター（フォワード記録の参考表示）

`evidence_board.py`（`update` ワークフローで毎回計算 → `site/data/evidence.json` → FX タブの先頭）。fx_mom_v1・ゴトー日・経済モメンタムのフォワード記録だけを使い、「優位性がある」側に一定の割合を賭け続けたときの資金（賭けによる検定）を表示する。優位性がない戦略が一度でも20倍に届く確率は5%以下で、毎日見てもこの保証は崩れない。1単位と計算方法は `PREREGISTRATION.md`（証拠メーター）。

### フィキシング前後のドル（ふるい分けで見送り）

`research_fix.py`（`fix` ワークフロー）。Krohn・Mueller・Whelan（2024）のフィキシング前後のドルの反転を、日本の業者のスプレッドが狭い時間に合わせて4通り比べた。2012〜2019年はコスト込みでもはっきり残っていたが、2020年以降は最良でも +0.4bp/日（t 0.5）で、事前に決めた基準（t ≥ 1）に届かず、フォワード記録は始めていない → `site/research/fix_screen.json`

### fx_round_v1（ドル円のキリ番：2026-12-05 判定、両方不合格）

`research_round.py`（`round` ワークフローを手動実行。`check` → `PREREGISTRATION.md` の fx_round_v1 を確定して commit → `run` を1回）。プロのやり方の調査で残った候補。USD/JPY の1分足（fx_shape_v1 のキャッシュ）で、2つのルールを論文・本のとおりに検証する。

- H1 抜けの順張り（Osler 2003、2005）：xx.00・xx.50 を抜けたら乗り、120分で決済
- H2 手前の逆張り（Lien 2005「Fading the Double Zeros」）：15分足で移動平均から大きく離れて xx.00 に向かってきたら、5pips 越えたところで逆張り
- キリ番からずらした「誰も見ていない水準」にも同じルールを当てはめ、キリ番の方が良いことを合格条件に含める
- 実装は `fxpaper/roundnum.py`、結果は `site/research/round.json`
- 結果：H1 は 4,960回で平均 −0.39pips（t −1.05）、比較用の水準との差 +0.06pips（t 0.18）。H2 は 2,604回で平均 −2.24pips（t −4.5）で、比較用の水準より 1.39pips 悪い（t −2.7）。キリ番での逆張りはむしろ不利で、抜けに乗っても利益は出なかった。キリ番の研究はここで終える

### fx_search_v1（単純な時間帯ルールの総当たり探索：2026-12-06 判定、10個とも不合格）

`research_search.py`（`search` ワークフローを手動実行。`fetch` → `PREREGISTRATION.md` の fx_search_v1 を確定して commit → `search` → `judge` を1回）。「入る時刻 × 曜日 × 方向の決め方 × 持つ時間」の 4,608個のルールを、4ペアの 2004〜2019年で総当たりし、上位10個を機械的に選ぶ。判定は、一度も使っていない USD/CHF・USD/CAD・NZD/USD の 2020〜2026年で1回だけ（10個試す分、t ≥ 2.576）。

- 実装は `fxpaper/rulesearch.py`、結果は `site/research/search.json`（探索）と `site/research/search_judge.json`（判定）
- 判定の前に修正：BID だけだと NY 17時の日替わりのスプレッド拡大が偽の値動きになるので、BID と ASK の両方で約定させる形に変えて探索をやり直す（BID だけの探索結果は `site/research/search_v0_bidonly.json`）
- 結果：実際の買値・売値で計算し直すと、探索期間でも t ≥ 2 は6個（偶然なら約34個）、t ≥ 3 は0個、一番良いルールも偶然で説明できる（SPA 検定 p 0.89）。BID だけのときに見えた t 6.7 などは、日替わりのスプレッド拡大による偽の値動きだった。選んだ10個は未使用の3ペア（2020〜2026年）で10個とも不合格（8個は平均マイナス）。4,608個すべてでも t ≥ 2 は1個だけ。この形の単純な時間帯ルールでは、コストを上回る優位性は見つからなかった

### fx_monthend_v1（月末のロンドン16時フィックス×株価の差：2026-12-06 判定、不合格）

`research_monthend.py`（`monthend` ワークフローを手動実行。`check` → `PREREGISTRATION.md` の fx_monthend_v1 を確定して commit → `run` を1回）。Melvin & Prins（2015）：海外株の為替ヘッジは月末のロンドン16時フィックスで調整されるので、その月に株が相対的に上がった国の通貨は、月末の15時〜16時に売られる。

- USD/JPY・EUR/USD・GBP/USD・AUD/USD。外国の株価指数と S&P500 の月初来リターンの差が1%以上の月だけ、15時〜16時に売買
- 判定は論文のデータ期間の後（2013〜2026年）。論文の期間（2004〜2012年）は実装の確認用
- 実装は `fxpaper/monthend.py`、結果は `site/research/monthend.json`
- 結果：論文の期間（2004〜2012年）では傾き −1.36bp/1%（t −2.4）で論文（−1.42）を再現できたが、判定期間（2013〜2026年）は493回で平均 +0.37bp（t 0.23）、傾き −0.63（t −1.6）、2020年以降は平均 −2.1bp。論文の発表後に効果が半分以下になり、2020年以降は見えない。この仮説はここで終える

### fx_shape_v2（開発中：USD/JPY で開発し、未見の3ペアで判定）

v1 の不合格を受けて、USD/JPY（v1 で主期間まで見たデータ）を開発用にして改善案を比べる。

- `shape` を mode=export で実行すると、USD/JPY の15分足が `dev-data` ブランチに置かれる
- `python research_shape_dev.py --bars-csv usdjpy_m15.csv.gz [--variants v1,h1_ctx2_s]` → `site/research/shape_dev.json`
- 選んだ方法（`h1_ctx2_s`：1時間足、文脈の特徴量12個、日本時間 9:00〜翌3:00 のみ）を `PREREGISTRATION.md` に登録。判定は EUR/USD・GBP/USD・AUD/USD で1回だけ
- 判定：`shape-v2` ワークフロー（`research_shape_v2.py`）を `fetch`（Dukascopy の1時間足、月ごとのファイル）→ `check` → 事前登録の確定 → `run` の順に実行 → `site/research/shape_v2.json`

### fx_replicate_v1（論文の予測ルールを論文の期間の後で検証）

`research_replicate.py`（`replicate` ワークフローを手動実行。`check` → `PREREGISTRATION.md` の fx_replicate_v1 を確定して commit → `run` を1回）。ドルキャリー・FOMC 発表日のドル売り・通貨バリュー・ゴトー日の仲値の4つを、論文のルールを変えずに論文のデータ期間より後で検証し、Holm 法で補正して判定する。

- データ：既存の8ペアの日足と BIS の政策金利に加えて、BIS の実質実効為替レート（月次）、`rates/fomc_dates.csv`（FRB のサイトから作成）、yfinance のドル円1時間足（直近約2年）
- 実装は `fxpaper/replicate.py`。H1〜H3 は `carry.simulate` で損益を計算する
- 結果は `site/research/replicate.json`

### fx_econmom_v1（経済モメンタムを論文の期間の後で検証）

`research_econmom.py`（`econmom` ワークフローを手動実行。手順は fx_replicate_v1 と同じ）。OECD の主要短期経済指標（鉱工業生産・小売販売・失業率・消費者物価）の1〜60か月のトレンドで8通貨を毎月並べ、強い半分を買い・弱い半分を売る120個のポートフォリオを、ボラティリティの逆数で合成する（Dahlquist & Hasseltoft 2020）。論文のデータ期間の後（2017年4月以降）だけで判定する。

- 実装は `fxpaper/econmom.py`、結果は `site/research/econmom.json`
- fx_econmom_rt_v1：景気の指標を当時の公表値（OECD の改定履歴の各月の版）に置き換えたやり直し。`research_econmom_rt.py`（`econmom-rt` ワークフロー）、結果は `site/research/econmom_rt.json`

### ゴトー日の長期の推移（記述的な集計）

`research_gotobi_history.py`（`gotobi-history` ワークフローを手動実行）。Dukascopy の公開データ（ドル円の1時間足）で、2003年以降の毎年、ゴトー日とそれ以外の営業日の日本時間4時→10時の値動きを集計する。どこから逆向きになったかを見るためのもので、gotobi_short_v1 の判定には使わない。

- 実装は `fxpaper/dukascopy.py`、結果は `site/research/gotobi_history.json`
- 結果（2003年5月〜2026年11月、ゴトー日1,690回）：論文の期間（〜2019年6月）のゴトー日の平均は +5.0銭（t 6.9。ほかの営業日は +1.1銭）。論文の後も2023年までは続き（2022〜2023年 +5.1銭）、2024年以降は −1.9銭（t −0.8、209回）と逆向き。累積のピークは2024年7月。逆向きの大きさは、まだ偶然と区別できない
- yfinance（fx_replicate_v1）との突き合わせでは、月曜以外は値動きが一致した（相関 1.0）。月曜は yfinance の売買の時刻が遅く、そこで差が出る

### 定期実行の補強（tick）

GitHub Actions の `schedule` は保証されない（混雑時は数時間遅れたり、実行されないことがある。新しいリポジトリでは特に起きやすい）。そのため `tick` ワークフローが、各ワークフローの cron（ワークフローファイルから読む）の最新の時刻以降に実行がないものだけを起動する（`scripts/tick.py`）。どのワークフローも同じ処理を2回しても結果は変わらないので、重複して起動しても問題ない。

`tick` 自身も GitHub の schedule に頼ると同じ問題があるので、外部の cron から30分ごとに起動する：

1. GitHub → Settings → Developer settings → Fine-grained tokens で、このリポジトリだけ・権限は **Actions: Read and write** だけのトークンを作る
2. [cron-job.org](https://cron-job.org) で30分ごとに次のリクエストを送るジョブを作る（Advanced で設定）
   - URL：`https://api.github.com/repos/66088kobayashi-ship-it/fx-paper-trader/actions/workflows/tick.yml/dispatches`
   - メソッド：POST、本文：`{"ref":"main"}`
   - ヘッダー：`Authorization: Bearer <トークン>`、`Accept: application/vnd.github+json`、`X-GitHub-Api-Version: 2022-11-28`
   - テスト実行で 204 が返れば成功
3. トークンの有効期限は最長1年。切れると cron-job.org の実行が 401 になる（GitHub 自身の schedule で動き続けるが、遅れやすい）。期限の前にトークンを作り直し、cron-job.org の Authorization ヘッダーを差し替える。外部からの起動が6時間ないと、ヘルスチェックが異常として通知する

### gotobi_short_v1（ゴトー日の売りのフォワード）

fx_replicate_v1 でゴトー日の朝のドル円が論文と逆に下がっていたため、それを結果を見たあとの仮説として事前登録し、**登録後のデータだけ**で記録する。`paper_gotobi.py` が平日の10:47と13:47ごろ（`gotobi-paper` ワークフロー）に、ゴトー日の日本時間4時にドル円を売って10時に買い戻した結果を追記する（2026-12-04 開始、過去は書き換えない）。ゴトー日以外の営業日も同じ時間帯を参考として記録する。評価は 2028-12-31（中止の判断）と 2029-12-31（合否）。ダッシュボードの FX タブに表示。

### fx_econmom_fwd_v1（経済モメンタムのフォワード）

fx_econmom_v1 に合格したため、同じルールを**その時点で公表されているデータだけ**で記録する。`paper_econmom.py` が平日の10:53ごろ（`econmom-paper` ワークフロー）に、確定した日足の損益（為替の値動き＋政策金利の差−コスト）を追記し、月の最後の平日が過ぎたあとの最初の実行で OECD のデータを取得して新しい配分を決める（配分はその日の終値から適用。過去は書き換えない）。データが取れない日は前の配分のまま、次の実行でやり直す。2026-12-03 開始、評価は 2028-12-31（中止の判断）と 2029-12-31（続けるかどうか）。ダッシュボードの FX タブに表示。

### v2（60/40 80%＋A 20%）のフォワード

`paper_etf.py` が平日の米国市場終了後（`etf-paper` ワークフロー、日本時間 朝7:41ごろ）に、月末に決めたAの比率を記録し、ブレンドと60/40の基準価額を積み上げる（追記のみ）。開始は 2026-12-02 の終値、評価は 2027-12-31 と 2028-12-31。ダッシュボードの ETF v2 タブに表示。

## 監視と通知（M1）

- **データの自動検証**（`fxpaper/validate.py`）：新しい足の欠損・桁違い・あり得ない値動きを記録の前に検査。重大なら何も記録せずに失敗、軽微なら「⚠ データ警告」の Issue。
- **失敗の通知**：各ワークフローが失敗すると「⚠ ○○ が失敗」の Issue を作成（GitHub アプリに通知）。同じ内容は Issue が閉じるまで1回だけ。
- **ヘルスチェック**（`health` ワークフロー、3時間ごと。`scripts/health.py`）：各ワークフローの最後の成功時刻、外部 cron からの tick の起動（6時間ないとトークン切れの可能性）、FX・ETF・ゴトー日・経済モメンタムの記録の鮮度、経済モメンタムの月末判定の遅れ（3日以上）、公開中のダッシュボードの更新時刻を確認。異常なら Issue、正常に戻れば自動でクローズ。
- **データ源が止まったとき**：Yahoo が止まると実行は失敗して通知する。記録は追記型なので、復旧後に未処理の足を順番どおりまとめて処理し、記録は欠けない（「1本ずつ」と「まとめて」の結果が一致することをテストで確認）。米国3か月金利だけは前回の取得値（`state/usd_rate.csv`）で継続し、警告を出す。キーなしで使える代替の日足データ源は見つからなかった（Stooq は自動取得不可）。
- **依存の固定**：`requirements.txt` はバージョン固定。Dependabot が毎週土曜に更新 PR を作り、`ci` ワークフローでテストする。
- 通知のテスト：Actions → `update` → Run workflow で `alert_test` にチェック（データは変更しない）。

## M2：Alpaca ペーパー口座への自動発注

`trade_etf.py` が `etf-paper` ワークフローの中で、平日の米国市場終了後に v2 の目標配分（最新の月末判定）どおり **Alpaca のペーパー口座**へ成行注文を出す（翌営業日の寄り付きで約定）。

- 接続先はペーパー専用 URL に固定（本番口座には発注できない）。キーは GitHub Secrets の `ALPACA_API_KEY_ID` / `ALPACA_API_SECRET_KEY`。未設定なら何もしない。
- 目標株数は判定ごとに一度だけ決め（現金2%を残す・整数株）、届くまで毎日差分を出す。売り⇔買いの反転は2日に分ける。未約定の注文がある銘柄は触らない。
- 約定価格と判定日の終値の差（コスト）、口座残高、理論値（v2 フォワード）との差を `site/research/alpaca.json` に記録し、ETF v2 タブに表示。
- 止めるとき：`state/TRADING_DISABLED` を作成。試運転：`etf-paper` を `dry_run` 付きで手動実行（注文を表示するだけ）。

## 日銀の金利表の更新

日銀が政策金利を変えたら `rates/boj_policy_rate.csv` に1行追加して push してください。戦略パラメータではないので、ペーパー口座はリセットされません。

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
fxpaper/rates.py       金利差（スワップ）
fxpaper/carry.py       キャリー戦略（BIS政策金利・通貨バスケット）
research.py            検証（パラメータ総当たり）
research_etf.py        ETFトレンドフォローの事前登録検証（v1・v2）
paper_etf.py           v2 のフォワード（ペーパー）運用
paper_gotobi.py        gotobi_short_v1 のフォワード（ゴトー日の売り、1時間足）
paper_econmom.py       fx_econmom_fwd_v1 のフォワード（経済モメンタム、月1回の入れ替え）
scripts/tick.py        遅れた・抜けた定期実行を起動する（tick ワークフロー）
scripts/health.py      ヘルスチェック（health ワークフロー）
trade_etf.py           v2 を Alpaca ペーパー口座に自動発注（M2）
fxpaper/broker.py      Alpaca クライアント（ペーパー専用）
research_past.py       v2 を 1975〜2006 の代用データで検証（v2-past）
fxpaper/pastdata.py    過去期間の代用データ（指数・合成国債・BIS為替）
fxpaper/tsmom.py       ETFトレンドフォローのエンジン
research_ml.py         fx_meta_v1 の事前登録検証（機械学習フィルター）
fxpaper/meta.py        候補・特徴量・ラベル・ウォークフォワード・フィルター付きエンジン
research_replicate.py  fx_replicate_v1 の事前登録検証（論文の予測ルール4つ）
fxpaper/replicate.py   ドルキャリー・FOMC・通貨バリュー・ゴトー日のルールと統計
research_econmom.py    fx_econmom_v1 の事前登録検証（経済モメンタム）
fxpaper/econmom.py     OECD の経済指標・トレンド・120個のポートフォリオの合成
research_econmom_rt.py fx_econmom_rt_v1（当時の公表値でのやり直し）
research_gotobi_history.py  ゴトー日の長期の集計（記述的）
fxpaper/dukascopy.py   Dukascopy の1時間足の取得と読み込み
rates/                 日銀政策金利の履歴
site/                  ダッシュボード（Lightweight Charts v5.3.0 同梱）
state/                 ペーパー口座の状態（Actions が commit）
tests/                 pytest
```

## 制約

- スワップは金利差からの推定値。実際の業者のスワップとは日々ずれる。
- 8ペアのポートフォリオ検証はスワップを含まない（各国の短期金利の履歴を揃えていないため）。高金利通貨の買いが多い期間は実際より不利、売りが多い期間は有利に出る。
- yfinance は非公式 API。Actions の IP で一時的にレート制限されることがあり、その回は失敗→次の回で回復する（取得はバックオフ付きでリトライ）。
- GitHub のスケジュール実行は混雑時に数十分遅れることがある。
- 日足ベースなので「リアルタイム」は表示（現在値・含み損益）の話で、判定は1日1回。
