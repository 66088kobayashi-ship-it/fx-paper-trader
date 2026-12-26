# Discordまとめ（スマホ版）

スマホのDiscordの中で動く、自分専用のまとめアプリ（Discord Activity）です。
登録したチャンネルの直近の投稿から、予定・タスク・お知らせを一覧にします。サーバーへのボット招待は要りません。

## 最初の設定（スマホのブラウザだけでできます）

1. https://discord.com/developers/applications で **New Application** を押し、名前を付けて作る（以前のアプリとは別に作る）
2. **OAuth2** → Redirects に `https://127.0.0.1` を追加して保存
3. **Activities → URL Mappings** → Root Mapping（`/`）の TARGET に、このフォルダの公開アドレスを `https://` と最後の `/` を付けずに入れて保存
   例: `66088kobayashi-ship-it.github.io/fx-paper-trader/discord-matome`
4. **Activities → Settings** → Enable Activities をON、Supported Platforms の Android にチェックして保存
5. スマホのDiscordの設定で「開発者モード」をON

## 使い方

1. 自分だけのサーバーのテキストチャンネルで、アプリ一覧からこのアプリを起動し「認証」を押す
2. 読みたいチャンネルの投稿を1つ、起動したチャンネルへ「転送」する。または、チャンネルのリンクを貼る
3. 次からは起動するだけで、登録したチャンネルを読み直す。「コピーしてClaudeを開く」で、Claudeに整理を頼める

起動すると、そのチャンネルに起動の通知が出ます。他の人がいるサーバーではなく、自分だけのサーバーで起動してください。

## できないこと

- 1回に読めるのは、1チャンネルにつき直近の約30件。読むたびに端末内に貯まる（60日で消える）
- フォーラムとDMは読めない。登録は60チャンネルまで
- サーバーのチャンネル一覧は取得できないので、読むチャンネルは自分で登録する

## データの扱い

投稿はこの端末のDiscord内にだけ保存し、どこにも送りません。通信先はDiscordだけです。
ログイン用のトークンは保存せず、秘密キー（Client Secret）も使いません。

## ファイル

`app.js` 接続と画面 ／ `lib.js` 日付の解釈と抽出 ／ `index.html`・`style.css`
更新したときは、`index.html` と `app.js` の `?v=1` の数字を上げてください（Discord側に古いファイルが残るのを防ぐため）。
