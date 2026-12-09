# プロンプト作法（drama-write スキルと手動編集の共通ルール）

## 全体
- `prompt_en` は **英語の現在形**が基本（AI が書くときは英語）。ユーザーが画面で日本語に書き換えても動く（Seedance・Kling・Wan は日本語にも対応）。人物・場所・小道具は **`@id`** で書く（例：`@misaki`）。生成直前に説明文と参照画像に展開される。
- 構成：［誰（@id）＋動作＋表情］＋［カメラ（push-in / handheld / close-up など）］＋［光・空気感］。
- 文字・看板・スマホ画面の「読める表示」は書かない（動画モデルが文字を崩すため）。`style.negative_en` が末尾に自動で付く。
- 暴力・流血・未成年・実在の人物/ブランド・性的表現は避ける（モデレーションで 422 になる）。「怒鳴る」「威圧する」程度は可だが、殴る・掴む・血は避ける。

## 秒数（seconds）
- カットごとに 3〜30 秒で決める。掴み・反応は 4〜6 秒、セリフ 2 つの山場や余韻は 9〜12 秒。全部 8 秒にしない（テンポが機械的になる）。
- 1 本の秒の範囲はモデルごとに違う（Seedance 2.0 Fast は 4〜15 秒、Kling 3.0・Wan 2.7 は 5〜10 秒。`validate` の 1 行目に出る）。
- テロップの `end` は秒数を超えないこと。セリフは 1 秒 4.5 文字＋間 0.5 秒が目安（秒数を余らせると話しが遅く間延びする）。

## 場所の参照画像は複数アングルにする
- 場所の参照が 1 枚（1 方向）だけだと、カメラの向きが変わるカットで家具や背景の見た目が毎回変わる。代表画像から「別アングルを生成」（`python -m motto_studio angle <slug> <id> "<向き>"`）で 2〜3 枚作ると、その画像も参照として一緒に渡され、家具が揃う。
- 場所の `description_en` には、その場面の主な**家具・設備の見た目**も書く（コンビニならカウンターとレジ、オフィスなら机と窓、居間ならソファとテーブル。例：`a checkout counter with a light oak front and a white laminate top, a white POS register at one end`）。参照に写っていない角度では説明文が頼りになる。

## 配置（locations[].staging_en）
- 場所ごとに **場面のどこに誰・何がいるか** を英語 1〜2 文で固定する。画面の左右ではなく、場面の中の位置（机の奥／手前、窓ぎわ、入口のそば）で書く（コンビニの例：`The checkout counter stands near the glass entrance door. The staff stay behind the counter at the register; the customer stands in front of the counter in the aisle; shelves line the back wall`）。この場所の全カットの絵コンテ・動画プロンプトに自動で付き、カメラの向きが変わっても人と物の場所が動かないよう指示する。
- 各カットの `prompt_en` でも `@a behind the desk` / `@b in front of it near the door` / `@c comes in from the hallway` のように、場面内の位置と移動を書く。
- 絵コンテは既定で「同じ場所の直前の絵コンテ」も参照して配置を引き継ぐ（`settings.board_continuity`、設定画面で切れる）。**カット 1 の絵コンテが基準**になるので、まずカット 1 を納得いくまで作り直してから残りを一括生成するとよい。

## カメラ（cuts[].camera_en）
- カットごとに **ショットサイズ・アングル・動き** を英語で書く（例：`low angle from floor level beside the fallen lunch box, looking up at @customer` / `close-up on @misaki's face from across the counter, shallow depth of field, slow push-in` / `over-the-shoulder from behind @manager, the tablet in the foreground`）。
- **連続するカットでは、ショットサイズかアングルを必ず変える**（引き → 寄り → 肩越し → ローアングル…）。配置（staging_en）は動かさず、カメラだけ動かすのがドラマの基本。同じカメラが続くと `validate` が警告する。
- `prompt_en` にはカメラの文を書かず、人物の動作・表情・光だけを書く（カメラは camera_en に分けたほうが確実に効く）。
- **肩越し（over-the-shoulder）は注意**：手前の人物の背中で画面が埋まると、2 人の間の仕切り（カウンター・机・テーブルなど）が消えて同じ側に並べられやすい。仕切りが要る場面では、仕切りが画面に写る構図（横からの 2 人ショット、俯瞰、ローアングル）を選ぶ。肩越しにするなら `the edge of the desk clearly in frame between them` のように仕切りを必ず添える。

## モデレーション（content_policy_violation）
- 「顔にカメラを向けて録画する」「脅す」「掴む」「dread」「threat」など、嫌がらせ・盗撮・脅迫・暴力に読める語は画像モデルでブロックされる。「holds up his smartphone as if taking a photo」「leans toward」「tense」程度に言い換える。

## カメラ（camera_sel）
- 各カットの `camera_sel` は `{"size": ..., "angle": ..., "move": ..., "mood": ...}`（キーは `motto_studio/camera.py`）。アップ系は `camera_who` に焦点の人物 `@id`。補足は `camera_extra_en`。
- 連続するカットでサイズかアングルを必ず変える（引き → ロー → 寄り → 肩越し → 俯瞰…）。
- 空気感（mood）は場面の感情に合わせる：緊張 tense／威圧 oppress／静かな不穏 quiet／反撃 turn／解放 relief／余韻 warm。

## 避けたいもの（ネガティブ）
- `style.negative_en`（作品全体）が全プロンプトの末尾に付く。既定文はコマ割り・文字・余計な人物・人物の重複・崩れた手や顔・アニメ調・低画質を禁止している。
- カット固有に避けたいものは `cuts[].negative_en`（例：`no smartphone, no third person`）。画面のカット編集「このカットで避けたいもの」と同じ。
- 画像モデルには専用のネガティブ欄が無いので、文章として「no …」を書く。動画モデルも同じ扱い。
- 絵コンテのプロンプトでは **「storyboard」という語を使わない**（複数コマの絵コンテ画像になる）。「ONE single photographic film frame」と書く。

## セリフ（dialogue）
- セリフが無いカットは自動で「NO DIALOGUE（誰も喋らない・環境音のみ）」が付く。無言の間を作りたいときは dialogue を空にすればよい。セリフがあるカットには「上記以外は喋らない」が付く。
- 1 カット **話者 2 人まで**、1 人 **1 行**、**15 文字以内**が目安（20 文字が上限）。8 秒に収まる長さ。
- 自然な話し言葉。難読漢字は避け、ひらがな・カタカナ多めに（音声モデルの誤読対策）。
- 話者は `@id` で指定し、その人物は同じカットの `characters` に入っていること。

## テロップ（telop）
- ナレーションや心の声など「映像に無い情報」だけに使う。18 文字以内、1 件 3 秒程度。
- `start`/`end` はカット内の秒（0〜8）。重ならないように。

## 人物（characters）
- `description_en`：年齢・髪型・服装・体格・雰囲気を 1 文で固定。**全カットで逐語で使い回す**（一貫性の要）。
- `voice_en`：声の指定（例：`soft, slightly nervous young female Japanese voice`）。
- `short_en`：2 回目以降の言及に使う短い呼び名（例：`the young clerk`）。

## 立ち位置（anchors / placements）
- 場所の `anchors` に定位置を 2〜6 か所（`{id, ja, en}`）。`en` は完全な位置の文（「behind the checkout counter, in front of the register」）。短い記号（`slot_1`）にしない。
- カットの `placements = {"@id": anchor_id}`。止まっている間は同じアンカーを使い回し、移動のカットは指定しない。

## 演技（acting）
- `cuts[].acting` は `{"@id": "表情・姿勢・視線・小さな動き"}`。見た目（素材）と演技（カット）を分けることで、同じ人物を全カットで使い回せる。
- 「悲しい」ではなく「目が潤み、唇をかみ、視線を落とす」のように**見える形**で書く。日本語でも可。

## 微修正（extra_ja）
- 日本語で可。生成時に `Additional direction:` として末尾に付く。
- 素材の微修正（「3. 素材」の指示文）でも `@id` が使える。`[Image1]` = 元画像、`[Image2]`… = 指示文に書いた `@id` の代表画像の順で渡される（例：`@manager と同じ服装にする`）。参照した `@id` は「[ImageN] に映っている人物／物／場所」とだけ展開され、説明文は入らない（入れると、その人物そのものが生成されるため）。

## モデル別の補足
- Seedance：セリフは `says in Japanese: "…"` の形。
- 参照画像の枚数の上限はモデルごとに違う。上限を超える素材は送られない（画面で「省く」の印が付く）。
- 送る文の形はモデルの書き方（`style`：seedance／kling／wan）に合わせて Motto Studio が組み立てる。
