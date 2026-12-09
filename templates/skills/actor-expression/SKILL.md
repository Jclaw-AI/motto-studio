---
name: actor-expression
description: 顔の演技（細かい表情）を足す手順。ユーザーが「表情を足して」「/actor-expression」と言ったとき、指定のビートのセリフごとの face_en（表情）と、生成プロンプトの表情の書き方を、場面の感情に合わせて細かくする。先に確認カードを見せてから書く。
---

# 表情を細かく足す

## 手順
1. 対象のビートを `python -m motto_studio beat-get <slug> --cut <番号>` で読む（複数ならまとめて）。
2. **先に確認カードを見せる（書かない）**：ビートごとに次の 5 項目を短く。
   - 場面：何が起きているか（1 行）
   - 起こす感情：見る人に何を感じさせるか
   - 話す人の内心：言っていることと思っていることの差
   - 聞く人の受け：話さない人がどう反応するか
   - 変わり目：表情が切り替わる瞬間（どのセリフの前後か）
3. ユーザーの OK のあと、各行の `face_en` を書き換え、生成プロンプトの表情の文を合わせる（`beat-set`）。

## 書き方
- 表情は**見える形**で書く：眉・まぶた・視線・口元・あご・息（`her brows draw together, her lips press tight, she swallows before answering`）。感情の名前だけ（sad, angry）で終えない。
- **強い感情語を使わない**（frantic, ecstatic, crazed, extreme shock）＝目が光る・顔が崩れる。普通の語＋顔の形で。
- 1 つのセリフに表情の変化は 1 つまで（`starts with a polite smile that fades as she finishes`）。
- 話さない人は**口を動かさず**、目・眉・あご・肩で受ける。
- 笑顔は笑う場面だけ（作品の演出の好み）。
- 演技の欄の他の項目（`voice_en`・`to`・`gaze`）と矛盾させない。
- 直したら `python -m motto_studio validate <slug>` のエラー 0 を確かめる。
