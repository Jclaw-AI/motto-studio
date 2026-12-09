---
name: drama-produce
description: 画面（ブラウザ UI）を使わずにコマンドで Motto Studio の生成工程（検証→見積→素材→絵コンテ→動画→書き出し）を進めるときの手順案内。人が端末で進めるときの手順書（アシストは課金のあるコマンドを実行しない）。
---

# drama-produce — コマンドで制作を進める

ふだんはブラウザの画面を使う。このスキルは、人が端末のコマンドで進めたい場合の手順書。**各工程の前に必ず見積を見せ、了解を得てから実行する。**

1. 前提確認：`.env`（または管理画面）に、動画生成の API（`MOTTO_VIDEO_BASE_URL`・`MOTTO_VIDEO_API_KEY`）と AI・画像の API（`OPENAI_API_KEY` など）が入っているか（中身は表示しない）。無ければ `README.md` の準備手順を案内して止まる。
2. `python -m motto_studio validate <slug>` → エラーがあれば脚本を直す。
3. `python -m motto_studio cost <slug>` → 見積を提示し了解を得る（単価は管理画面で入れた値）。
4. `python -m motto_studio assets <slug>` → 生成された PNG のパスを示し、見てもらう。作り直しは `--id <素材id> --force`。
5. `python -m motto_studio boards <slug>` → 絵コンテ PNG を確認してもらう。作り直しは `--cut N`。
6. まず `python -m motto_studio video <slug> --cut 1 --cut 2 --cut 3` で 3 本だけ作り、`python -m motto_studio review <slug>` で状態と費用を見せる。問題なければ `python -m motto_studio video <slug>` で残りを生成。
7. 画面の動画制作「エクスポート」で、ビートごとの zip か、つないだ 1 本の mp4 を書き出す。
8. 失敗・ブロックがあれば `review` の備考を読み、そのビートの生成プロンプトを直してから `video --cut N --force`。

動作確認だけなら各コマンドに `--mock`（課金なし・疑似素材）を付ける。
