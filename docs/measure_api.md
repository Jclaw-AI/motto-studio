# 測るサービスの API（Motto Studio ↔ 客観の物差し）

Motto Studio は、口の動きとセリフの合い方（lipsync）、同じ人物の声が前後のビートでそろっているか（voice）、
セリフが割り当てた時間に収まっているか（speech）を、外の小さな HTTP サービス（「測るサービス」）に測らせることができます。

SyncNet・ECAPA・Whisper のような物差しは PyTorch と GPU が要るので、Motto Studio（標準ライブラリだけで動く）の中では動かしません。
測るサービスは **動画を 1 本ずつ測って返すだけ** で、状態を持ちません。ビートをまたいだ比べ（同じ人物の声が前後で同じか）は Motto Studio が行います。

設定は任意です。管理画面の「① 供給元とモデル」で「測るサービス」を足し、住所（`MEASURE_URL`）とキー（`MEASURE_KEY`）を入れると使われます。
設定しなければ、今までどおり測らずに動きます。②モデルの割り当てで `measure.objective` を「測らない」にしても止められます。

実装：`motto_studio/measure.py`。この約束どおりに答える試験用のサービス：`tools/fake_measure.py`。

## 認証

すべてのリクエストに `Authorization: Bearer <key>` を付けます。キーは 8 文字以上・空白なし。

## GET /health

```json
{"ok": true, "metrics": ["lipsync", "voice", "speech", "face"], "version": "measure-0.1 syncnet-v1 ecapa-voxceleb"}
```

- `ok`：届いて動いているか。管理画面の「確かめる」と監視がこれを見ます。
- `metrics`：測れる項目。
- `version`：サービスの版。測った結果ごとに記録されます（モデルやしきい値を変えたとき、新旧の数字を見分けるため）。Motto Studio は 5 分ごとに読み直します。

## POST /v1/measure

リクエスト（JSON）：

```json
{
  "metrics": ["lipsync", "voice", "speech"],
  "lang": "ja",
  "video": {"name": "cut_03_v2.mp4", "data_b64": "<mp4 の base64>"},
  "lines": [
    {"text": "ぎじのせりふいち。", "speaker": "hero", "start": 2.0, "end": 8.0, "mouth": true}
  ]
}
```

- `metrics`：測ってほしい項目。今の Motto Studio は `lipsync`・`voice`・`speech` を頼みます。
- `lang`：作品の言語（既定 `ja`）。
- `video`：そのビートの採用中の版の動画（ふつう 4〜15 秒、480p〜720p、数 MB）。
- `lines`：そのビートのセリフ。`start`／`end` は脚本がそのセリフに割り当てた時間（動画の頭からの秒。ト書きの秒も足して数える）。
  `text` は読み（かながあればかな）、`speaker` は人物の素材 id。
  `mouth` が `false` の行（心の声・電話・録音など）は口を動かさないので、口の合い方の判定に使わなくてかまいません。

レスポンス（JSON）。測らなかった項目は省いてかまいません：

```json
{
  "version": "measure-0.1",
  "lipsync": {"score": 0.82, "raw": {"conf": 7.4, "dist": 6.9, "offset": 0}},
  "voice":   {"speakers": [{"speaker": "hero", "embedding": [0.01, -0.12, 0.33], "sec": 3.1}]},
  "speech":  {"spoken_sec": 5.6, "start": 2.2, "end": 7.8, "text": "ぎじのせりふいち"},
  "face":    {"smile": 0.3, "raw": {}}
}
```

| 項目 | 返す値 | Motto Studio での使い方 |
|---|---|---|
| `lipsync.score` | 0〜1、大きいほど良い。生の値（SyncNet の conf・dist など）は `raw` にそのまま。換算のしかたは `version` に書く | 口を動かして話す行があるビートで `LIP_MIN`（0.5）未満なら「口の動きとセリフが合っていません」として直す候補に入れる |
| `voice.speakers[].embedding` | 話者の埋め込みベクトル（例：ECAPA の 192 次元）。その話者の区間だけから計算する | 人物ごとにほかのビートの平均（中心）を出し、cos の近さで比べる。`VOICE_MIN`（0.55）未満、またはほかの人物の中心のほうが近ければ「声が違う」と記録する。作り直しでは直りにくいので、**作り直しはしない** |
| `speech.spoken_sec` | 実際に話した長さの合計（秒。頭と終わりの無音を除く） | 割り当てた秒の `SPEECH_OVER`（1.25）倍を超える、または `SPEECH_UNDER`（0.5）倍未満でその差が 1 秒を超えるなら「セリフが時間に収まっていません」 |
| `speech.text` | 聞こえた文（文字起こし。任意） | 版ができたときに脚本のセリフと比べ、違うことを言っている・繰り返している・抜けている版は確認を待たずに作り直す。返さなければこの確認はしない |
| `face` | 表情など（次の段） | 記録するだけで、点には使わない |

しきい値は `motto_studio/measure.py` の頭にまとめてあります。

## エラーと時間

- エラーは HTTP 4xx／5xx で返してください（本文に `{"error": "..."}` を付けてもよい）。
- 1 本を測る上限は 180 秒。届かないときは、その回の残りは次に回します。
- 工場の 1 歩で測るのは最大 12 本です（ほかの人を長く待たせないため）。

## 結果の置き場

- 測った結果は `project.json` の `cuts[].video.versions[i].measure` に残ります（`path`・`at`・`version` と各項目）。採用中の版が変わると、新しい版を測り直します。
- 工場の点（`scoring.video_part`）は、結果があればビートの点を下げ、理由を直す一覧に入れます。声の違いは別に挙げます。

## 試験用のサービス

```bash
python3 tools/fake_measure.py 8794     # キーは test-key
```

動画の名前に `badlip` があれば口の合い方 0.2、`othervoice` があれば別人の声の埋め込みを返します。
