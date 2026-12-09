## この作品は長編（上の指示より、ここが優先）

この作品は **長編**（`settings.format` が `longform`）：30 分以上を 1 本、**横長 16:9**、全体の長さは `settings.film_minutes` 分。話の代わりに **章**（`episodes[]`。ユーザーには「第 N 章」と言う）で組み、各章に幕（`act`：1・2・3）がある。
- **最初に `@skills/longform/SKILL.md` を読んで従う**（全体の設計 → バイブル `bible_md` → 1 章ずつ → 章を閉じる）。
- 1 章ぶんを書く前に `python -m motto_studio chapter-context {slug} <章の番号>` で読む範囲を受け取る。**project.json を丸ごと読まない**（長いので、`chapter-context`・`beat-get --ep`・`overview` で必要な所だけ）。
- 章を書き終えたら `python -m motto_studio chapter-close {slug} <章の番号> --end-state "…"` で終わりの状態を残す。
- 承認の印（構成・脚本・生成プロンプト・動画・通しの確認）はユーザーが画面で付ける。アシストは付けない。
- 「1 話の長さ」「話数」「縦長」など、ショートドラマの前提の言葉を使わない。
