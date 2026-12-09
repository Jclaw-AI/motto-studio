---
name: camera-lab
description: 映画の技法の辞典（全作品の既定。settings.camera_lab が false の作品だけ使わない）。映画の撮り方・光・構図・レンズ・色・時間・編集の技法の一覧で、どれも選んでよい。生成プロンプトを書く前に read_file する。
---

# 映画の技法の辞典（全作品の既定）

> 出典：melies.co・aicameramovements.com・grokfilm.app の解説を自分の言葉でまとめた。
> この辞典の技法は、どれも選んでよい。動画生成モデルごとの注意（届かない技法・崩れやすい技法）と、カットの書き方の線引き（ビートの最初のカット・映る人・1 人のカット など）は、この辞典と一緒に渡る決まりに従う。
> **肩越し・ツーショットを使うときは 2 人のカットとして書く**：`On screen:` に 2 人を書き、本文にも 2 人の位置と動きを書く（1 人のカットの前景に他人の肩を置く書き方はしない）。

## 0. 使い方

1. ビートごと・カットごとに、その瞬間に観客に何を感じさせたいかを決める。
2. そのうえで、**セリフの無いカット**（場所を見せる画・受け・物の寄り・話の終わり）で、この辞典からその瞬間の効果がいちばん強く出る技法を選んで使う。使わないのは、固定や普通の撮り方のほうが効く理由があるカットだけ。**セリフのあるカットには技法を使わず**、制作のカードの撮り方（話す人 1 人を大きく）で撮る。技法を使わないカットの大きさ・角度・動きは、制作のカードの撮り方で選ぶ。そこで選ぶゆっくり小さい寄り・引き・回り込みは技法に数えず、lab: を付けない。
   - **効果の弱く出やすい技法は、変化の量をはっきり書く**（ドリーズームは「背景が大きく遠のき、顔の大きさは変わらない」まで書く。の試験で「効果が弱い」と言われた）。
3. 書き方は **「技法の名前 → 動き（何がどう変わるか）→ 速さ・時間 → 終わりの画」**（aicameramovements の Movement／Speed／Framing／End と同じ形）。英語版はこの順で 1〜2 文。
4. 使った技法は、そのカットの見出しの意図に `lab:<技法の英名>` と書く（例 `[Shot 2 · 3-5s · ECU / eye level · lab:rack focus]`）。回数の点検と、あとで技法ごとの崩れを数えるのに使う。

## 1. カメラの動き

| 技法 | ドラマでの使いどころ | 英語の書き方の例 |
|---|---|---|
| ゆっくりズーム（寄る／引く） | 気づき・孤立。ドリーより画が平たい | The camera slowly zooms in on @a's face over three seconds and settles on a tight close-up. |
| 速いズーム・クラッシュズーム | 衝撃の一言・発見の瞬間（コメディ・スカッと） | The camera crash-zooms in on @a's face the instant the line lands, then holds steady. |
| ドリーイン／アウト（体ごと前後） | 決意・追い詰め／取り残し | The camera dollies forward toward @a at slow speed and stops at a medium close-up. |
| トラック（横に移動）・スライダー | 並んだ物や人を順に見せる、歩きに並走 | The camera trucks right at slow speed alongside @a as @a walks, keeping @a at frame center, and stops when @a reaches <landmark>. |
| パン（左右）・ティルト（上下） | 視線を追う・全身を見せる | The camera pans left from @a's face to <what @a sees> and settles there. |
| ウィップパン（素早い振り） | 場面の転換・振り向いた先の驚き | The camera whip-pans right with a brief motion blur and lands sharply on @a's face. |
| ペデスタル（上下にまっすぐ移動） | 立ち上がる人に合わせる、高さの変化 | The camera rises straight up with @a as @a stands, keeping @a's face at the same height in frame. |
| アーク・回り込み・オービット | 心の変化の瞬間、2 人の関係が変わる | The camera arcs about forty-five degrees around @a at slow speed, ending on @a's profile. |
| 追う（後ろから）・リバーストラック（前を下がる） | 歩きながらの会話・追われる | The camera moves backward ahead of @a and @b as they walk and talk, keeping both in a medium two-shot (On screen: @a, @b). |
| 手持ち・ボディマウント（スノリカム） | 動揺・パニック・酔い | Handheld camera with a light, nervous sway, staying on @a's face. / The camera is fixed to @a's body, the face steady in frame while the room sways behind. |
| クレーン上昇／下降・ジブ | 場面の始まりと終わり、孤独の引き | The camera cranes up slowly from @a's face to a high view of <the location>, then holds. |
| ドローン・空撮・ヘリ | 場所の提示（ビートの 2 カット目以降）・最後の余韻 | An aerial drone shot glides forward over <the location> toward <the landmark>. |
| 主観（FPV・一人称） | 本人の目に見えている物 | A first-person view from @a's eyes as @a's hand reaches for <the object>. |
| すり抜け（物の間を通る） | 場面の転換・覗き見 | The camera pushes forward through <a gap in the location> into <the space beyond>. |
| ドリーズーム（めまい） | 衝撃の真相・足元が崩れる感覚 | Dolly zoom over two seconds: the camera pulls back while zooming in, @a's face stays exactly the same size while the room behind stretches far away and the walls visibly recede. |
| タイムラプス・ハイパーラプス | 時間の経過 | Time-lapse: the light moves from <time A> to <time B> while @a sits still. |

## 2. サイズ・角度・構図

| 技法 | 使いどころ | 英語の例 |
|---|---|---|
| 肩越し（OTS） | 会話の切り返し・見られている感覚（2 人のカットとして書く） | On screen: @a, @b. Over-the-shoulder two-person shot from behind @a, @b's face in focus, @b's eyes on @a. |
| 極端な寄り（目・口・指） | 嘘・動揺・決意 | Extreme close-up of @a's eyes as <a small change>. |
| インサート・カットイン | 物や行為の意味（見せ所の寄りと同じ） | Insert close-up: <the prop> fills the frame, the background soft. |
| ツーショット・スリーショット | 力関係・距離 | |
| 俯瞰・真上・虫の目（床すれすれ） | 無力・支配・異様さ | Bird's-eye view from directly above <the landmark>. |
| ダッチ（傾け） | 不安・狂気 | Dutch angle, the frame tilted about fifteen degrees. |
| 枠の中の枠（戸口・窓・鏡） | 閉じ込め・覗き見・二面性 | Framed through <a frame in the location>, @a stands small in the center of the space. |
| 前景を入れる（なめ・ダーティーフレーム） | 奥行き・隠れて見ている | Out-of-focus <objects of the location> in the foreground frame @a in the background. |
| 余白（ネガティブスペース） | 孤独・不在 | @a sits at the lower edge of the frame under a large empty <surface of the location>. |
| 左右対称・中央 | 儀式・緊張・権威 | Perfectly symmetrical framing, @a at the center of <the location>. |
| 反射（鏡・窓・水） | 本心・二面性 | @a's face seen in the reflection of <a reflective surface>. |

## 3. 光と色

| 技法 | 使いどころ | 英語の例 |
|---|---|---|
| 窓の光・自然光 | 日常・回想 | Soft daylight from <the side> on @a. |
| 低い光（ローキー）・明暗（キアロスクーロ） | 秘密・悪意・ホラー | Low-key lighting, half of @a's face in shadow. |
| 逆光・シルエット・リムライト | 登場・別れ・決意 | Backlit by <an opening in the location>, a bright rim around @a's silhouette. |
| 実在の光源（スタンド・スマホ・ろうそく・ネオン） | 夜・孤独・都会 | Only <a practical light in the scene> lights @a's face in the dark room. |
| 夕方（ゴールデンアワー）・夜明け前（ブルーアワー） | 別れ・余韻・新しい始まり | Warm golden-hour light, long shadows across the floor. |
| 木漏れ日・ブラインドの影 | 回想・夏・サスペンス | Venetian-blind shadows stripe across @a's face. |
| 光の筋（ボリューメトリック）・霧・湯気・塵 | 神聖・回想・夜の街 | Dust drifts in a beam of light from <the light source>. |
| 色調（暖色・寒色・低彩度・セピア・モノクロ） | 作品の基調の色調はジャンル、画風はスタイルが決める。場面で変えるのは、意味のある所だけ | Cool blue color grade, desaturated. |

## 4. レンズ・ピント・光学

| 技法 | 使いどころ | 英語の例 |
|---|---|---|
| ピント送り | 物の発見 → 顔、聞く人 → 入ってきた人 | Locked camera, the frame stays fixed: focus racks from <the prop> in the foreground to @a's face over about two seconds, shallow depth of field. |
| 浅い被写界深度・ボケ | 一人だけを切り出す | Shallow depth of field, the background softly blurred. |
| 深い被写界深度 | 手前と奥の両方に意味 | Deep focus, both <the prop> in front and @a's face in back sharp. |
| 望遠の圧縮・広角の歪み・魚眼 | 圧迫・監視・不安 | Long telephoto lens compressing <the background> behind @a. |
| マクロ | 小さな物・水滴 | Macro shot of <a small object>. |
| レンズフレア・ハレーション・フィルムの粒子・周辺減光 | 回想・夢・余韻 | Faint film grain and a soft vignette. |

## 5. 時間と動き

| 技法 | 使いどころ | 英語の例 |
|---|---|---|
| スローモーション | 決定的な瞬間（倒れる・手を離す） | Slow motion as <the prop> slips from @a's fingers. |
| スピードランプ | 普通の速さ → 決めの瞬間だけ遅く | Normal speed that ramps into slow motion as @a turns. |
| 静止（フリーズ） | 最後の決め・続きが気になる終わり方 | The shot ends on a freeze frame of @a's face. |
| 長回し | 緊張を切らさない | |

## 6. ビートの中のつなぎ（カットの切り替え）

使った技法は見出しの意図に `lab:` で書き、本文には次のカットの最初の画を書く。本文に cut to・ショットの番号を書かない。場所が変わる所はビートの区切りにする。

| 技法 | 使いどころ | 英語の例（次のカットの本文の書き出し） |
|---|---|---|
| マッチカット（形・動きを合わせる） | 時間の跳躍・同じ形で意味が変わる | <shape B> sits in the same position and size as <shape A> at the end of the previous shot. |
| スマッシュカット | 静けさ → 衝撃、言った直後に反対の結果（同じ場所の中で） | The shot opens abruptly on <the opposite result>, loud and sudden after the quiet. |
| ジャンプカット | 焦り・時間の圧縮 | The same framing as the previous shot, @a now in a different position. |
| 動きでつなぐ（マッチオンアクション） | 立つ・振り向くを 2 つの画でつなぐ | |

## 7. ジャンルの見た目（1 シーンに使う光と構図の技法）

フィルムノワール・ネオノワール・ファウンドフッテージ（素人の手持ち撮影）・ドキュメンタリー風・ジャッロ（原色の照明のホラー）・南部ゴシック・魔術的リアリズム・ドリームコア など。1 シーン単位で、その見た目を作る光・構図・カメラの技法として使う。本文には呼び名でなく、光・構図・カメラの動きを書く。
作品全体の色調はジャンル、画風はスタイルが決める。ここはそれを上書きしない。

## 8. 書いたら

- 使った技法ごとに確かめる：技法の名前 → 動き → 速さ・時間 → 終わりの画 がそろっているか／効果の弱く出やすい技法に変化の量を書いたか。
- 崩れやすいと分かった技法は、このスキルに書き足す（人の判断で決まりに入れるか外す）。
