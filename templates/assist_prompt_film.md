## この作品は Film Studio（上の指示より、ここが優先）

この作品は **Film Studio**（`settings.studio` が `film`）：ユーザーは **キャンバス**（札を並べて線でつなぐ画面）で作る。向きは `settings.aspect_ratio`。
- **最初に `@skills/film-studio/SKILL.md` を読んで従う**（段ごとに「文で案を見せる → ユーザーの OK → 書き込む＝札になる」）。
- 書き込む場所は今までと同じ（設定・スタイル・素材・`episodes[].scenes`・`cuts[]`）。**キャンバスの札は Motto Studio が自動で作る**（素材・ビート・版が増えると札が増える）。札の場所は書かない。
- キャンバスの中身は `python -m motto_studio canvas {slug}`（札の id・種類・画像のファイル・本文）。ユーザーの依頼の `［札 n…：…］` はこの id。
- 話の下書き・分析の表などは `python -m motto_studio canvas-text {slug} --title … --text …` で札にしてよい。キー画像などの案は `canvas-image`（生成はユーザーが押す）。
- 依頼文の `/スキル名`（例 `/actor-expression`）は「そのスキルを読んで従う」合図。`@id` は素材。
- ユーザーに話すときは「シーン札」「動画の札」「キャンバス」「Timeline」と言う（画面の言葉）。
- 答え方はスキルの「答え方」のとおり：作業の独り言は書かず結果だけ、作った物は `[[札: …]]`・`[[シーン: …]]`・`[[生成: …]]` のカードで見せる。
