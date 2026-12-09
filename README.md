<p align="center">
  <img src="docs/brand/hero.png" alt="Motto Studio — 小説や構想から、AI で縦型ショートドラマを作るブラウザのツールです。" width="100%">
</p>

<p align="center"><b>小説や構想から、AI で縦型ショートドラマを作るブラウザのツールです。</b></p>

<p align="center">
  <a href="https://github.com/Jclaw-AI/motto-studio/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/Jclaw-AI/motto-studio/ci.yml?branch=main&style=for-the-badge&label=CI&labelColor=0A0D14&color=00D2FF"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/badge/License-Apache_2.0-2E5BFF?style=for-the-badge&labelColor=0A0D14"></a>
  <a href="https://apirouter.jp/register?utm_source=github&utm_medium=readme&utm_campaign=motto-studio"><img alt="Powered by APIRouter" src="https://img.shields.io/badge/Powered_by-APIRouter-2E5BFF?style=for-the-badge&labelColor=0A0D14"></a>
  <a href="https://jclawai.net"><img alt="JClawAI" src="https://img.shields.io/badge/JClawAI-open_source-00D2FF?style=for-the-badge&labelColor=0A0D14"></a>
</p>

<p align="center"><b>日本語</b> · <a href="README.en.md">English</a> · <a href="#クイックスタート">クイックスタート</a> · <a href="https://jclawai.net">jclawai.net</a></p>

## 実際の作品

Motto Studio は、ショートドラマ配信サービス **[motto](https://mottoplay.com/?utm_source=github&utm_medium=readme&utm_campaign=motto-studio)** の制作現場で使っているツールです。ここで作った作品を、motto で配信しています。

- **会員 1 万人以上**、**累計再生 100 万回以上**
- 恋愛・サスペンス・時代劇・ホラー・青春など、幅広いジャンルの作品を配信

<a href="https://mottoplay.com/?utm_source=github&utm_medium=readme&utm_campaign=motto-studio"><img src="docs/showcase.jpg" alt="motto で配信中の作品（週間ランキング上位）" width="100%"></a>

<p align="center"><a href="https://mottoplay.com/?utm_source=github&utm_medium=readme&utm_campaign=motto-studio"><b>▶ motto で作品を観る — mottoplay.com</b></a></p>

## できること

- **原作から 1 話ずつ作る**：小説の本文（.txt・.md・青空文庫の .zip）を渡すと、AI が話に分けて脚本を書き、人物と舞台の画像、ビートごとの動画、字幕・BGM・場面転換をつないだ 1 本まで作ります。
- **見て直す**：再生を止めて「ここを直す」と書くと、そのビートだけ作り直して新しい「回」として積みます。前の回もそのまま残ります。
- **AI が確かめてから進む**：動画ができるたびに AI が脚本と照らして確かめ、だめなら文を直して作り直します。人の評価（★）との一致率も見られます。
- **フレームワークで作り方を差し替える**：脚本から動画の依頼文までの段の並びと依頼文を「フレームワーク」としてパッケージにしています。版を選んで作り、自分の版を書いて上げることもできます（[docs/フレームワークの作り方.md](docs/フレームワークの作り方.md)）。
- **まとめて作る**：原作ライブラリに入れた作品を「制作ライン」で順に自動で作り、合格したものを発行先に渡せます。
- **AI アシストと相談**：作品の画面で AI と壁打ちしながら、脚本や設定を直せます。
- **チームで使う**：ログイン、チーム、作品の変更履歴、費用の集計、管理画面（AI のアカウント、動画の送り先、使えるモデル）があります。
- **MCP サーバー**：`python -m motto_studio mcp` で、ほかの AI ツールから作品を操作できます。

## 技術的なポイント

- **API は差し替え自由**：言語モデルは OpenAI 互換・Anthropic 互換の API、画像は OpenAI 互換の Images API、動画は OpenAI Videos API の形で呼びます。既定の送り先は APIRouter ですが、`base_url` を変えれば公式 API や自前のサーバーにもつながります。
- **動画のバックエンドはプラグイン**：送り先は endpoint の頭（`openai:` など）で選びます。`submit` と `poll` を持つ Python ファイルを `MOTTO_BACKENDS` に書けば、独自の API や自分の GPU の推論サーバーをつなげます。
- **順番待ちは送り先ごとの同時数で**：動画は `MOTTO_VIDEO_PARALLEL` 本ずつ送り、管理者の優先の依頼が先に回ります。まとめて作る依頼は作品ごとに順番に回すので、1 作品が枠を占めません。
- **失敗を記録して直す**：内容の審査で断られた・届かない・時間切れを分けて扱います。断られたら文を直し、届かなければ待って送り直します。失敗はすべて記録に残り、総覧で理由ごとに数えられます。
- **疑似モードで全部の流れを試せる**：`--mock` では API に送らず疑似素材で最後まで流れます。テストも疑似の送り先で動くので、キーもネットワークも要りません。
- **秘密は暗号化して保存**：管理画面で入れた API キーは DB に暗号化して保存し、画面には末尾だけを出します。

## クイックスタート

必要なもの：Python 3.11 以上、[ffmpeg](https://ffmpeg.org/)、日本語フォント（Noto Sans CJK・Noto Serif CJK。字幕とテロップに使います）

```bash
git clone https://github.com/Jclaw-AI/motto-studio.git
cd motto-studio
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # OPENAI_API_KEY などを書く
python -m motto_studio serve
```

ブラウザで http://127.0.0.1:8770/ が開きます。

API キーなしで流れだけ試すときは疑似モードを使います（作品は `projects_mock/` に分けて保存されます）。

```bash
python -m motto_studio serve --mock
```

### Docker

```bash
cp .env.example .env
docker compose up -d          # http://localhost:8770/
```

詳しくは [docker/README.md](docker/README.md) をご覧ください。

## API の設定

`.env` に書くか、管理画面の「AI」「供給元とモデル」で入れます（管理画面の値が優先です）。主な項目は次のとおりです。全部は [.env.example](.env.example) にあります。

| 変数 | 説明 | 既定値 |
|---|---|---|
| `OPENAI_API_KEY` / `OPENAI_BASE_URL` | OpenAI 互換 API のキーと送り先（言語モデル・画像・動画） | `https://apirouter.jp/v1` |
| `ANTHROPIC_API_KEY` / `ANTHROPIC_BASE_URL` | Anthropic 互換 API のキーと送り先 | `https://apirouter.jp` |
| `MOTTO_AI_PROVIDER` | 言語モデルの既定の送り先（`openai` か `anthropic`） | `openai` |
| `MOTTO_ASSIST_MODEL` ほか | 役割ごとのモデル（アシスト・脚本・依頼文・確認・判定・画像） | 管理画面の既定 |
| `MOTTO_VIDEO_BASE_URL` / `MOTTO_VIDEO_API_KEY` | 動画だけ別の送り先にするとき | OpenAI 互換のアカウントと同じ |
| `MOTTO_VIDEO_PARALLEL` | 同時に作る動画の本数 | `4` |
| `MOTTO_BACKENDS` | 自作の動画バックエンド（モジュール名か .py。カンマ区切り） | なし |

使う API：

- 言語モデル：`POST /chat/completions`（OpenAI 互換）または `POST /v1/messages`（Anthropic 互換）
- 画像：`POST /images/generations`、`POST /images/edits`
- 動画：`POST /videos`、`GET /videos/{id}`、`GET /videos/{id}/content`

動画モデルは Seedance 2.0 Fast・Kling 3.0・Wan 2.7 を登録しています。モデルごとに依頼文の書き方（参照画像の呼び方・セリフの書き方）を変えています。`MOTTO_VIDEO_MODELS` で足せます。

## Powered by APIRouter

このリポジトリの開発・テスト・デモで使っている AI API は、すべて [APIRouter](https://apirouter.jp/register?utm_source=github&utm_medium=readme&utm_campaign=motto-studio) が提供しています。言語モデル、画像の生成と編集、動画の生成を、1 つのキーでまとめて呼び出せます。

APIRouter は JClawAI を運営するチームが提供しているサービスです。Motto Studio 自体は OpenAI / Anthropic 互換の API ならどれでも動くので、公式 API やほかの互換サービスもそのまま使えます。

## 動画のバックエンド

### 自前の推論サーバーをつなぐ

推論サーバーが OpenAI Videos API と同じ 3 つの口を持っていれば、`.env` に住所とキーを書くだけで使えます。

```bash
MOTTO_VIDEO_BASE_URL=http://127.0.0.1:9000/v1
MOTTO_VIDEO_API_KEY=
```

| 口 | 受け取るもの | 返すもの |
|---|---|---|
| `POST /videos` | multipart：`model`、`prompt`、`seconds`、`size`（例 `720x1280`）、`input_reference`（絵コンテや参照画像） | `{"id": "...", "status": "queued"}` |
| `GET /videos/{id}` | — | `{"status": "queued" / "in_progress" / "completed" / "failed", "progress": 0〜100, "error": ...}` |
| `GET /videos/{id}/content` | — | 完成した mp4 |

参照画像は既定で 1 枚（先頭）だけ送ります。複数枚を受け取れる送り先なら、管理画面の設定 `video.extra_refs` をオンにしてください。

### 独自の API につなぐ（プラグイン）

形の違う API は、次を持つ Python ファイル 1 つでつなげます。

```python
PREFIX = "mine:"          # この頭の endpoint をこのバックエンドに送る
RID_PREFIX = "mine-"      # 依頼 ID の頭

def submit(endpoint, args):   # args: prompt, duration, aspect_ratio, resolution, reference_images（ローカルのパス）
    return "mine-123"         # 依頼 ID

def poll(endpoint, rid):      # まだなら None、できたら {"video": {"url": ...}}
    ...
```

```bash
MOTTO_BACKENDS=/path/to/mine.py
```

`download`・`cancel`・`configured` などは任意です。キーや Cookie などの秘密の値はファイルに書かず、環境変数から読んでください。ほかのサービスにつなぐときは、そのサービスの利用規約を守ってください。

## 発行先と Webhook

- **発行先**：できた話をどこへ渡すかを選べます。組み込みは `local`（作品フォルダの `publish/` に書き出す）と `webhook`（`MOTTO_PUBLISH_WEBHOOK` へ POST）です。自作の発行先は `MOTTO_PUBLISHERS` で読み込みます。
- **進み具合の Webhook**：`MOTTO_PROGRESS_WEBHOOK` を設定すると、順番待ちが変わるたびに JSON を POST します。`MOTTO_PROGRESS_WEBHOOK_SECRET` があれば `X-Motto-Signature`（HMAC-SHA256）を付けます。

## 料金について

画像・動画・言語モデルは API の従量課金です。1 話（2〜3 分）でビートが 15〜25 本ほどあり、作り直しの分も費用がかかります。まず `--mock` で流れを確かめ、次に 1 話だけ作って結果を見てから続けるのがおすすめです。管理画面の「費用の集計」で、作品・人ごとの使った額を見られます（単価は管理画面の「価格」で入れます）。

## 既知の制限

- 動画モデルによって、選べる秒数・サイズ・参照画像の枚数が違います。送り先が受け取れない値は断られます。
- 人物の一貫性は参照画像と依頼文で保つ仕組みです。完全には揃わないことがあります。気になるビートは「ここを直す」で作り直してください。
- 字幕の焼き込みには libass 付きの ffmpeg と日本語フォントが必要です。
- 話の終わりの動画（エンドカード）とサムネイルのバッジ画像は同梱していません。使うときは自分の素材を用意し、`.env` の `MOTTO_ENDCARD` と `MOTTO_BADGE_DIR` で指定してください（無ければ付けません）。
- 外に公開するときは、ユーザーを作ってログインを有効にし、HTTPS のリバースプロキシの後ろで `--proxy` を付けて動かしてください。
- 実在の人物・作品・ブランドを使った動画や、他人の映像の複製は作らないでください。生成物の扱いは、各 API の利用規約に従ってください。原作は著作権の切れた作品か、権利を持っている作品を使ってください。

## テスト

```bash
pip install pytest
python -m pytest -q
```

## コントリビュート

Issue や Pull Request を歓迎します。[CONTRIBUTING.md](CONTRIBUTING.md) をご覧ください。
質問や雑談は [JClawAI コミュニティ](https://jclawai.net) へどうぞ。

## ライセンス

[Apache-2.0](LICENSE)。同梱しているサードパーティのファイルのライセンスは [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) にまとめています。

---

<a href="https://jclawai.net">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/logotype-dark-bg.svg">
    <img alt="JClawAI" src="docs/brand/logotype.svg" width="140">
  </picture>
</a>

JClawAI は、日本の AI 開発者とアプリ開発者のためのオープンソースコミュニティです。現場で使っているツールを、そのまま公開しています。 → [jclawai.net](https://jclawai.net)
