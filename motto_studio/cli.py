"""コマンドラインの入口。UI（serve）と各工程のコマンドは同じ関数を呼ぶ"""
import argparse
import os
import hashlib
import json
import re
import sys
from pathlib import Path

from . import project as P
from . import models as M
from . import prompts as PR

USAGE_JA = """Motto Studio — 構想から縦型ショートドラマを 1 本作る制作ツール

  serve      ブラウザの画面を起動する（ふだんはこれだけ使う）
  assist     AI アシスタントに 1 回話しかける（画面と同じ会話の続き）
  new        新しい作品を作る
  validate   project.json を検証する
  cost       見積を表示する
  assets     素材（人物・場所・小道具）の画像を生成する
  edit       素材画像を微修正する（指示文で @id を参照できる）
  angle      場所を別の向きから見た画像を作り、参照に加える
  boards     絵コンテ画像を生成する
  video      カット動画を生成する
  review     進み具合と費用を表示する
  all        assets → boards → video を順に実行する
"""


def _common(sp):
    sp.add_argument("--dry-run", action="store_true", help="API に送らず内容と見積だけ表示する")
    sp.add_argument("--mock", action="store_true", help="疑似素材で動かす（課金なし）")
    sp.add_argument("--yes", action="store_true", help="予算超過の確認を省略する")
    sp.add_argument("--force", action="store_true", help="生成済みでも作り直す")


PICK_REJECT_MAX = 2                       # 選んだ大筋に穴があって書き直させる回数の上限（超えたら一番ましな案で進み、穴を小説で解消させる）
BEAT_GET_MAX_CHARS = 24000                # beat-get の出力の上限（AI の道具が長い出力を切ることがあるため。超える分は続きのコマンドを案内）


def build_parser():
    ap = argparse.ArgumentParser(prog="python -m motto_studio", description=USAGE_JA, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", metavar="コマンド")

    s = sub.add_parser("serve", help="ブラウザの画面を起動")
    s.add_argument("--port", type=int, default=8770)
    s.add_argument("--no-open", action="store_true")
    s.add_argument("--real-assist", action="store_true", help="--mock でも AI アシストだけは本物の AI（API）を使う（AI の利用料がかかります）")
    s.add_argument("--host", default="127.0.0.1", help="受け付けるアドレス。ほかの PC からも使うなら 0.0.0.0（ユーザー登録が必須）")
    s.add_argument("--tls", action="store_true", help="HTTPS で動かす（python -m motto_studio cert で作った証明書を使う）")
    s.add_argument("--proxy", action="store_true", help="Cloudflare Tunnel や Caddy の後ろで動かす（HTTPS は前段が担当。ログイン必須）")
    _common(s)

    s = sub.add_parser("mcp", help="MCP（AI ツールから Motto Studio を使う口）を標準入出力で動かす")
    s.add_argument("--url", default=None, help="Motto Studio の住所（既定は環境変数 MOTTO_URL か http://127.0.0.1:8770）")
    s.add_argument("--token", default=None, help="API トークン（既定は環境変数 MOTTO_TOKEN。アカウント画面で作る）")

    s = sub.add_parser("user", help="ユーザー管理（add / list / passwd / del / admin）")
    s.add_argument("op", choices=["add", "list", "passwd", "del", "admin"])
    s.add_argument("id", nargs="?", help="ユーザー ID（英小文字・数字・_）")
    s.add_argument("--name", default="", help="表示名")
    s.add_argument("--password", default="", help="パスワード（省略すると入力を求める）")
    s.add_argument("--admin", action="store_true", help="管理者にする（add／admin）")
    s.add_argument("--off", action="store_true", help="admin: 管理者をやめる")

    s = sub.add_parser("team", help="チーム（add / list / rename / member / del）")
    s.add_argument("op", choices=["add", "list", "rename", "member", "del"])
    s.add_argument("id", nargs="?", help="チーム ID（英小文字・数字・_）")
    s.add_argument("--name", default="", help="チーム名")
    s.add_argument("--user", default="", help="member: 出し入れするユーザー ID")
    s.add_argument("--remove", action="store_true", help="member: 外す")
    s.add_argument("--members", default="", help="add: 最初のメンバー（カンマ区切り）")

    s = sub.add_parser("feedback", help="使っている人からの報告（不具合・改善）を見る／状態を変える")
    s.add_argument("op", choices=["list", "done", "doing", "open"], nargs="?", default="list")
    s.add_argument("id", nargs="?", help="done/doing/open: 報告の id")
    s.add_argument("--reply", default="", help="返事（画面でその人に見える）")
    s.add_argument("--all", action="store_true", help="list: 対応済みも含めて全部")

    s = sub.add_parser("activity", help="作品の変更の履歴（誰が・いつ・何を）を新しい順に出す")
    s.add_argument("slug"); s.add_argument("--limit", type=int, default=50); s.add_argument("--user", default="", help="この人の分だけ")

    s = sub.add_parser("bgm-set", help="作品の BGM のそろい（16 の役目）を BGM の書庫から選ぶ。曲の無い役目だけ。--respec で全部選び直す")
    s.add_argument("slug"); s.add_argument("--respec", action="store_true", help="今の曲を外して全部選び直す")
    s.add_argument("--mock", action="store_true", help=argparse.SUPPRESS)
    s = sub.add_parser("bgm-library", help="BGM の書庫：list＝役目ごとの曲の数")
    s.add_argument("op", choices=["list"])
    s = sub.add_parser("bgm-assign", help="その話のビートの区間ごとに、作品の BGM のそろいの曲を当てる（アシストが選ぶ）")
    s.add_argument("slug"); s.add_argument("--ep", "--episode", dest="ep", help="話の id（省略で第 1 話）"); s.add_argument("--mock", action="store_true", help=argparse.SUPPRESS)

    s = sub.add_parser("archive", help="作品をアーカイブにする（トップの一覧から隠す。中身は消さない）／--undo で戻す")
    s.add_argument("slugs", nargs="+"); s.add_argument("--undo", action="store_true", help="アーカイブから戻す")

    s = sub.add_parser("framework-pack", help="フレームワークの作業用（templates/frameworks_draft/<名前>/）を版のパッケージ（templates/frameworks/<名前>_v<版>/）に固める。版は変化の度合いで自動（段が変わる＝大・依頼文だけ＝小）")
    s.add_argument("name", help="作業用のフォルダの名前（例 gpt-6.1-sol）"); s.add_argument("--note", default="", help="この版で何を変えたか（一言）")
    s.add_argument("--version", default=None, help="版を決めて固める（最初の 1 回など。例 3.0）")

    s = sub.add_parser("framework-draft", help="固めた版を写して、新しいフレームワークの作業用（templates/frameworks_draft/<名前>/）を作る")
    s.add_argument("name", help="新しい作業用の名前（英数字・.・-・_。例 my-fw）"); s.add_argument("--from", dest="src", required=True, help="もとにする固めた版の id（例 gpt-6.1-sol_v6.0）")

    s = sub.add_parser("framework-check", help="フレームワークが規格どおりか確かめる（固める前・PR の前。お金を使わない）：段の並び・受け口・入力・依頼文の点検と、試しの答えを全部の段に流す適合試験")
    s.add_argument("name", help="作業用のフォルダの名前（例 gpt-6.1-sol）か、固めた版の id（例 gpt-6.1-sol_v6.0）")

    s = sub.add_parser("cert", help="HTTPS 用の自己署名証明書を cert/ に作る（openssl が必要）")
    s.add_argument("--host", default="", help="証明書に入れる追加のホスト名や IP（カンマ区切り）")

    s = sub.add_parser("assist", help="AI アシスタントに話しかける")
    s.add_argument("slug")
    s.add_argument("message", nargs="?", default="", help="送る文（省略すると会話の履歴を表示）")
    s.add_argument("--reset", action="store_true", help="会話を新しく始める")
    s.add_argument("--stage", choices=("script", "finish"), help="Shot のルールパックの段階（省略で script。試験用）")
    s.add_argument("--mock", action="store_true", help="疑似応答（ログイン不要）")

    s = sub.add_parser("new", help="新しい作品を作る")
    s.add_argument("slug")
    s.add_argument("--title", default="")
    s.add_argument("--concept", default="")
    s.add_argument("--from-template", action="store_true", help="雛形（3 カットのサンプル）を丸ごとコピーする")

    for name, help_ in (("validate", "検証"), ("cost", "見積"), ("review", "進み具合")):
        s = sub.add_parser(name, help=help_)
        s.add_argument("slug")

    s = sub.add_parser("check-video", help="生成した動画をアシストが見て直せるように、コマ並べ・音声解析・文字起こしの報告を作る（課金なし）")
    s.add_argument("slug"); s.add_argument("--cut", type=int, required=True, help="ビート番号（cuts[].n）"); s.add_argument("--ver", type=int, help="版の番号（1 始まり。省略で採用中）")
    s.add_argument("--no-transcribe", action="store_true", help="文字起こしを省く（速い）")
    s.add_argument("--scope", choices=["lite", "full"], default=None, help="確認の範囲：lite＝映る人・崩れ・セリフだけの軽い報告／full＝11 観点の全部（省略で作品の設定 review_scope。既定 full）")
    s.add_argument("--no-gemini", action="store_true", help=argparse.SUPPRESS)                    # 互換用（今は何もしない）
    s = sub.add_parser("compare", help="別の目で 2 案を比べる（大筋・脚本の前後）：会話の履歴を持たない別の AI に、順序を入れ替えて 2 回「初見の視聴者として最後まで見るのはどちらか」を聞く。AI の利用料がかかります")
    s.add_argument("slug"); s.add_argument("--a", required=True, help="案 A のファイル（projects/<slug>/ 配下）"); s.add_argument("--b", required=True, help="案 B のファイル"); s.add_argument("--q", default=None, help="問い（省略で「最後まで見るのはどちらか」）")
    s.add_argument("--genre", default=None, help="ジャンル（例 スカッと）。作品の設定にまだ無いとき（大筋の段階）に、ジャンルの問いで比べる")
    s.add_argument("--mock", action="store_true", help=argparse.SUPPRESS)
    s = sub.add_parser("understand", help="話が伝わるかのテスト：画面に映る動きと聞こえるセリフだけ（名前・説明は隠す）を別の AI に見せ、筋・各人物の動機・決め手を答えさせ、作者の狙いと照らして合否を出す。不合格なら直す所を出す")
    s.add_argument("slug"); s.add_argument("--ep", "--episode", dest="ep", help="話の id（省略で第 1 話）"); s.add_argument("--mock", action="store_true", help=argparse.SUPPRESS)
    s = sub.add_parser("ideas", help="大筋の案出し：骨の違う 5 案を、ありがちでない確率つきで別の AI に出させ（Verbalized Sampling。最近の同じジャンルの作品の骨と違うものを頼む）、過去の作品の骨の要約と比べて同じ話の案に「使わない」の印を付け、drafts/ideas.md に残す（全部が同じ話なら 1 回だけ出し直す）")
    s.add_argument("slug"); s.add_argument("--mock", action="store_true", help=argparse.SUPPRESS)
    s = sub.add_parser("outline-check", help="大筋の確かめ（新しい流れの脚本段階・セリフを書く前）：episodes[].outline_ja を別の AI に見せ、伝わるか・無理がないか・決め手が主人公の行動から生まれるか・結末の釣り合いで合否を出す")
    s.add_argument("slug"); s.add_argument("--ep", "--episode", dest="ep", help="話の id（省略で第 1 話）"); s.add_argument("--mock", action="store_true", help=argparse.SUPPRESS)
    s = sub.add_parser("pick-outline", help="大筋を選ぶ（新しい流れの脚本段階・セリフを書く前）：drafts/outline_<話>_a.md … の案（最初の話 6・第 2 話以降 3）に別の AI が 1 案 1 回ずつ観点ごとの点を付け、合計が一番高い案を episodes[].outline_ja に入れる（最初の話は、その案のくじを作品の世界と話の型にする）")
    s.add_argument("slug"); s.add_argument("--ep", "--episode", dest="ep", help="話の id（省略で第 1 話）"); s.add_argument("--mock", action="store_true", help=argparse.SUPPRESS)
    s = sub.add_parser("collect-aozora", help="青空文庫から日本で著作権の切れた小説を収集し、改編の簡易審査に合格したものを制作リストに入れる（--user の物語として。組織で共有）")
    s.add_argument("--user", required=True, help="物語の持ち主（ユーザー ID）")
    s.add_argument("--n", type=int, default=5, help="入れる本数")
    s.add_argument("--origin", choices=["jp", "all"], default="jp", help="jp＝日本の小説・児童文学だけ／all＝外国の小説の翻訳も")
    s.add_argument("--kana", choices=["new", "any"], default="new", help="new＝新字新仮名だけ／any＝新字旧仮名も")
    s.add_argument("--min-chars", type=int, default=3000)
    s.add_argument("--max-chars", type=int, default=60000)
    s.add_argument("--dry", action="store_true", help="候補の数を見るだけ（本文を取らない・入れない）")
    s.add_argument("--retriage", action="store_true", help="収集済みで問いごとの理由が無い物語の簡易審査をやり直して、理由・総評・あらすじを足す（状態は変えない）")
    s = sub.add_parser("novel-check", help="抜けの点検：小説（drafts/novel_<話>.md）にあって、組み直した形（drafts/scenes_<話>.md）のセリフと画では観客に分からないことを、別の AI に挙げさせる。抜けが無ければ合格")
    s.add_argument("slug"); s.add_argument("--ep", "--episode", dest="ep", help="話の id（省略で第 1 話）"); s.add_argument("--mock", action="store_true", help=argparse.SUPPRESS)
    s = sub.add_parser("measure", help="客観の物差し：採用中の版の口の合い方・声・セリフの長さを、測るサービスで測って版に残す（工場の点と同じ関数。docs/measure_api.md）")
    s.add_argument("slug"); s.add_argument("--ep", "--episode", dest="ep", help="話の id（省略で全部の話）")
    s = sub.add_parser("original-range", help="原作から作る作品：原作の、この話の範囲（--start の文から --end の文まで）を一字も変えずに取り出して、その話の小説（drafts/novel_<話>.md）にする")
    s.add_argument("slug"); s.add_argument("--ep", "--episode", dest="ep", required=True, help="話の id")
    s.add_argument("--start", required=True, help="範囲の最初の文（原作のまま）"); s.add_argument("--end", required=True, help="範囲の最後の文（原作のまま）")
    s = sub.add_parser("adapt-check", help="核抽出の原作の作品：改編の大綱（drafts/original_outline.json）を点検する（核・原作の文の引用・削る線・人物の格と人数・見せ場の間隔・話ごとのあらすじと引き・崩れやすいもの）。問題 0 で終わる")
    s.add_argument("slug")
    s = sub.add_parser("original-divide", help="原作から作る作品：組んだ場面が 1 話の長さを大きく超えた話を、見せ場と引きの所で割って話を増やす（場面とセリフは一字も変えない）。--file に割り方（drafts/divide_<話>.json）、割らないときは --keep に理由")
    s.add_argument("slug"); s.add_argument("--ep", "--episode", dest="ep", required=True, help="話の id")
    s.add_argument("--file", help="割り方の JSON（作品のフォルダからの道）"); s.add_argument("--keep", help="割らない理由（引きにできる所が無いときだけ）")
    s = sub.add_parser("original-merge", help="原作から作る作品：組んだ場面が 1 話の長さに大きく届かない話を、次の話と合わせて 1 話にする（合わせた話は場面を組む所からやり直す）。--file に合わせた話の題と地図の JSON、合わせないときは --keep に理由")
    s.add_argument("slug"); s.add_argument("--ep", "--episode", dest="ep", required=True, help="話の id")
    s.add_argument("--file", help="合わせた話の題・変わること・地図の JSON（作品のフォルダからの道）"); s.add_argument("--keep", help="合わせない理由（この話だけで見せ場と引きが立っている）")
    s = sub.add_parser("novel-split", help="組み直した形（drafts/scenes_<話>.md）を、一字も変えずに場面・セリフ・ト書きの一覧（episodes[].scenes）にする。人物・舞台・小道具の名前が assets に無いなどの誤りがあれば書き込まずに一覧を出す")
    s.add_argument("slug"); s.add_argument("--ep", "--episode", dest="ep", help="話の id（省略で第 1 話）")
    s = sub.add_parser("same-story", help="過去の作品と同じ話でないかの確かめ：この作品の筋を骨の要約（名前・舞台を抜いた筋）にして残し、同じ主ジャンルの過去の作品と比べる。同じ話なら × と、似ている作品を出す（新しい流れの脚本段階で使う）")
    s.add_argument("slug"); s.add_argument("--mock", action="store_true", help=argparse.SUPPRESS)
    s = sub.add_parser("digest", help="骨の要約（名前・舞台を抜いた行動の流れ・決め手・結末）を作り、project.json の story_digest に残す。ideas が新しい案を過去の作品と比べて同じ話を落とすときに使う。--all は要約が無い・古い作品をまとめて作る（10 本で 1 回。AI の利用料がかかります）")
    s.add_argument("slug", nargs="?"); s.add_argument("--all", action="store_true", help="全作品（要約が無いか、本文が変わった作品だけ）")
    s.add_argument("--force", action="store_true", help="今の本文から作った要約でも作り直す"); s.add_argument("--limit", type=int, default=0, help="--all で作る本数の上限")
    s.add_argument("--mock", action="store_true", help=argparse.SUPPRESS)
    s = sub.add_parser("novelty", help="独自さの批評役：主題と舞台・構成・結末の新しさを 1 観点ずつ見る 3 人が別の手を出し、編集長（別のモデル）が 1 つ選ぶ（CritiCS）。大筋に最大 3 回かける")
    s.add_argument("slug"); s.add_argument("--file", required=True, help="大筋のファイル（projects/<slug>/ 配下）"); s.add_argument("--mock", action="store_true", help=argparse.SUPPRESS)
    s = sub.add_parser("critique", help="批評の会議：観点ごとの批評役（構成・人物・セリフ・リズム・入りと引き・ことば・つじつま・視聴者）を別々の AI に聞き、まとめ役が直すと一番効く 1〜3 点を選ぶ。AI の利用料がかかります（最大 7 回）")
    s.add_argument("slug"); s.add_argument("--file", help="本文のファイル（projects/<slug>/ 配下。大筋の案など）"); s.add_argument("--ep", "--episode", dest="ep", help="話の id（脚本を批評する。--file も無ければ第 1 話）")
    s.add_argument("--focus", help="役を絞る（構成,人物,セリフ,リズム,入りと引き,ことば,つじつま,視聴者 をカンマ区切り）"); s.add_argument("--json", action="store_true", help="結果を JSON で出す")
    s.add_argument("--genre", default=None, help="ジャンル（例 スカッと）。作品の設定にまだ無いとき（大筋の段階）に、そのジャンルの批評役も足す")
    s.add_argument("--serial", action="store_true", help=argparse.SUPPRESS); s.add_argument("--mock", action="store_true", help=argparse.SUPPRESS)
    s = sub.add_parser("predict", help="結末の予想テスト：脚本の前半だけを別の AI に見せて結末を 5 案出させ、後半と照らして当たりを数える。3 案以上当たれば「予測可能」（結末か反転を作り直す）。AI の利用料がかかります（2 回）")
    s.add_argument("slug"); s.add_argument("--file", help="本文のファイル（projects/<slug>/ 配下）"); s.add_argument("--ep", "--episode", dest="ep", help="話の id（--file も無ければ第 1 話）")
    s.add_argument("--upto", default="50%", help="前半として見せる割合（既定 50%%）"); s.add_argument("--json", action="store_true", help="結果を JSON で出す")
    s.add_argument("--mock", action="store_true", help=argparse.SUPPRESS)
    s = sub.add_parser("roles", help="立場の伝達テスト：脚本の冒頭（既定 25%%）だけを別の AI に見せて各人物の立場を言わせ、役どころと照らす。× の人物は冒頭のセリフで立場を言わせる（2 回。AI の利用料がかかります）")
    s.add_argument("slug"); s.add_argument("--ep", "--episode", dest="ep", help="話の id（省略で第 1 話）")
    s.add_argument("--upto", default="25%", help="冒頭として見せる割合（既定 25%%）"); s.add_argument("--json", action="store_true", help="結果を JSON で出す")
    s.add_argument("--mock", action="store_true", help=argparse.SUPPRESS); s.add_argument("--file", default=None, help=argparse.SUPPRESS)
    s = sub.add_parser("review-stats", help="版の判定を日付で前後に分け、作り直し理由の分類ごとの件数と OK 率を出す（改善の前後比較。課金なし）")
    s.add_argument("slug", nargs="*", help="作品（省略で全部）"); s.add_argument("--since", default="2026-09-29", help="この日付以降を「後」にする（既定 2026-09-29）")
    s = sub.add_parser("keyframe", help="最初の 1 コマ（開始フレーム）を OpenAI 互換の画像 API で作り、そのビートの参照の先頭に入れる（第 4 段の試験。--off で使わない・--on で戻す・--show で文だけ）")
    s.add_argument("slug"); s.add_argument("--cut", type=int, required=True); s.add_argument("--off", action="store_true"); s.add_argument("--on", action="store_true"); s.add_argument("--show", action="store_true")
    s = sub.add_parser("check-script", help="脚本の独立検査：相手（to）の有無・退場者・場の表・3 人以上の呼びかけ・取り違え候補を、行を引用して列挙する（課金なし）")
    s.add_argument("slug"); s.add_argument("--ep", default=None, help="話の id（省略で全話）")
    s = sub.add_parser("check-episode", help="1 話の採用版を通しで確認するためのコマ並べ（各ビートの最初と最後のコマ）と報告を作る（課金なし）")
    s.add_argument("slug"); s.add_argument("--ep", default=None, help="話の id（省略で第 1 話）")
    s = sub.add_parser("ack", help="妥当と判断した警告を承知済みにして表示から消す（本文が変われば自動で戻る。課金なし）")
    s.add_argument("slug"); s.add_argument("--cut", type=int, default=None, help="ビート番号（cuts[].n）。省略するとシーン・行・話の警告も含めて探す"); s.add_argument("text", nargs="+", help="警告の文（validate の表示のまま、先頭の一部でよい。何個でも並べられる）")
    s.add_argument("--undo", action="store_true", help="承知を取り消す")
    s = sub.add_parser("review-accuracy", help="確認の精度：人の★（1＝使えない、2＝使える、3＝良い）とアシストの判定の一致率を出す（課金なし）")
    s.add_argument("slugs", nargs="*", help="作品フォルダ名（省略で全作品）")
    s = sub.add_parser("verdict", help="全ビート一括動画生成：版を確認した結果をサーバーに伝える（--good＝良い（この版で確定）／--ok＝使える（この版で確定）／--retry＝直したので作り直す／--through-done＝通し確認を終えた。課金なし）")
    s.add_argument("slug"); s.add_argument("--cut", type=int, help="ビート番号（cuts[].n）。--through-done のときは不要"); s.add_argument("--ver", type=int, help="版の番号（1 始まり）")
    g = s.add_mutually_exclusive_group(required=True); g.add_argument("--good", action="store_true", help="良い：人が見て直す所が無い"); g.add_argument("--ok", action="store_true", help="使える：△はあるが出せる"); g.add_argument("--retry", action="store_true"); g.add_argument("--through-done", dest="through_done", action="store_true", help="通し確認を終えた（食い違いのビートには先に --retry を出す）")
    s.add_argument("--trim-head", dest="trim_head", action="store_true", help="冒頭の短い混入（計画に無い画が 1.5 秒以内・セリフ無し）を切り落とした新しい版で --good／--ok を記録する（作り直さない）")
    s.add_argument("reason", nargs="?", default="", help="理由（20 字ほど）")
    s = sub.add_parser("autopilot", help="全自動で動画まで：プロンプトを書かせて、全ビート一括動画生成まで画面のサーバーが続けて進める（AI と動画の生成の利用料がかかります）。全自動モードで脚本を書き終えたら実行する")
    s.add_argument("slug"); s.add_argument("--ep", action="append", help="話の id（複数可。省略で脚本のある話すべて）"); s.add_argument("--stop", action="store_true", help="止める")
    s = sub.add_parser("seconds", help="脚本の各行に秒数の目安を書き込み、ビートの秒数を揃える（課金なし）。既定は秒の無い行だけ、--force で全行。ビートの一覧と「直す所」も出す")
    s.add_argument("slug"); s.add_argument("--ep", help="エピソード id（省略で全話）"); s.add_argument("--force", action="store_true", help="書いてある秒も目安で上書きする")
    s = sub.add_parser("script", help="脚本を読みやすく出す：ビートごとの秒数・無言の割合・直す所と、行番号付きの本文（project.json を読む代わりに。課金なし）")
    s.add_argument("slug"); s.add_argument("--ep", help="話の id（省略で第 1 話）"); s.add_argument("--no-lines", dest="no_lines", action="store_true", help="行を出さずビートの一覧だけ")
    s = sub.add_parser("breaks", help="シーンのビートの区切り（shot_breaks）を置き換える：script の行番号で指定（JSON を直接編集しない。課金なし）")
    s.add_argument("slug"); s.add_argument("--scene", required=True, help="シーン id（例 s1）"); s.add_argument("--at", required=True, help="区切る行番号（カンマ区切り。例 3,7。空文字で区切りなし）"); s.add_argument("--ep", help="話の id（省略で第 1 話）")
    s = sub.add_parser("efficiency", help="管理者用：作業の効率（作品ごとの手間・出来上がり・作業時間の推定・費用、全体）。画面の「作業の効率」と同じ集計")
    s.add_argument("--json", action="store_true", help="JSON で出す")
    s = sub.add_parser("split-scenes", help="話の中の場面を、1 つずつ別の話（Film Studio のシーン）に分ける（ビート・動画はそのまま。課金なし）")
    s.add_argument("slug"); s.add_argument("--ep", default="ep1", help="分ける話の id（既定 ep1）")
    s = sub.add_parser("sync-cuts", help="脚本（シーン・ビート）から動画制作のビート（cuts）を作る／更新する（課金なし）")
    s.add_argument("slug")
    s.add_argument("--ep", default=None, help="エピソード id（省略時は全話）")

    s = sub.add_parser("beat-get", help="指定ビートの脚本の行・シーンの表（場の表・配置・連続性表）・人物の呼び名と作法カード・演出表・生成プロンプトをまとめて JSON で出す（課金なし）")
    s.add_argument("slug"); s.add_argument("--cut", default=None, help="ビート番号（cuts[].n）。例 1-6,9")
    s.add_argument("--ep", default=None, help="エピソード id（--cut が無ければその話の全ビート）")
    s.add_argument("--fields", default=None, help="ビートの項目を絞る（カンマ区切り。例 lines,plan,prompt_ja）")
    s = sub.add_parser("line-set", help="脚本の行を、行の文（validate の警告の「…」）で探してまとめて直し、その話の validate の結果を出す（Grep・Read・Edit をせずに 1 回で。課金なし）")
    s.add_argument("slug"); s.add_argument("--file", required=True, help='JSON ファイル（projects/<slug>/ 配下）。{"ep": "ep1", "lines": [{"find": "行の文の一部", "set": {"tactic": "…", "face_en": "…"}}]}')
    s = sub.add_parser("prompt-fix", help="1 ビートの生成プロンプトを、今の文の一部を置き換えて直す（Read・Edit をせずに 1 回で。直したビートの validate の結果も出す。課金なし）")
    s.add_argument("slug"); s.add_argument("--cut", type=int, required=True, help="ビート番号（cuts[].n）")
    s.add_argument("--ja", nargs=2, action="append", metavar=("OLD", "NEW"), default=[], help="日本語版 prompt_ja の OLD（今の文にそのまま 1 か所だけある部分）を NEW に置き換える。何度でも付けられる")
    s.add_argument("--en", nargs=2, action="append", metavar=("OLD", "NEW"), default=[], help="英語版 prompt_en の OLD を NEW に置き換える。何度でも付けられる")
    s = sub.add_parser("beat-set", help="複数ビートの prompt_ja・prompt_en・plan とシーンの continuity_md を JSON ファイルからまとめて書き、そのビートの validate の結果を出す（課金なし）")
    s.add_argument("slug"); s.add_argument("--file", required=True, help='JSON ファイル（projects/<slug>/ 配下）。{"cuts": [{"n": 3, "prompt_ja": …}], "scenes": [{"ep": "ep1", "id": "s2", "continuity_md": …}]}')

    s = sub.add_parser("propose-route", help="アシスト用：ビートを別の動画モデルで作るよう提案する（理由つき。管理者が承認するまで効かない。課金なし）")
    s.add_argument("slug"); s.add_argument("--cut", type=int, required=True)
    s.add_argument("--route", required=True, help="動画モデルのキー")
    s.add_argument("--reason", required=True, help="理由（ユーザーの役割分担の表のどれに当たるか）")

    s = sub.add_parser("canvas", help="Film Studio：キャンバスの札（id・種類・中身の要約・画像のファイル）と線と Timeline を出す（課金なし）")
    s.add_argument("slug")
    s = sub.add_parser("canvas-text", help="Film Studio：キャンバスにテキストの札を足す（話の下書き・分析の表など。課金なし）")
    s.add_argument("slug"); s.add_argument("--title", required=True); s.add_argument("--text", default=None); s.add_argument("--file", default=None, help="本文のファイル（projects/<slug>/ 配下）")
    s = sub.add_parser("canvas-image", help="Film Studio：画像の札を足して生成プロンプトを入れる（生成はしない。ユーザーが「生成」を押す。課金なし）")
    s.add_argument("slug"); s.add_argument("--title", required=True); s.add_argument("--prompt", required=True); s.add_argument("--from", dest="src", default=None, help="参照につなぐ札の id か @素材（カンマ区切り）")
    s = sub.add_parser("overview", help="長編の全体図（章ごとの尺・ビート・残り時間・香盤表。課金なし）")
    s.add_argument("slug")
    s = sub.add_parser("chapter-context", help="長編：その章を書くときに読む範囲（バイブル・前の章の要約と終わりの状態・この章・次の章の要約。課金なし）")
    s.add_argument("slug"); s.add_argument("n", type=int, help="章の番号")
    s = sub.add_parser("chapter-close", help="長編：章を閉じる（終わりの状態と要約を残す。次の章はこれを読んで始める。課金なし）")
    s.add_argument("slug"); s.add_argument("n", type=int, help="章の番号")
    s.add_argument("--end-state", required=True, help="章の終わりの状態（服・持ち物・けが・感情・誰が何を知っているか）")
    s.add_argument("--summary", default=None, help="章の要約（あらすじを書き直すとき）")
    s = sub.add_parser("gate", help="長編：章の承認の印を付ける／外す（人の操作。アシストは使わない）")
    s.add_argument("slug"); s.add_argument("n", type=int); s.add_argument("stage", choices=["structure", "script", "prompts", "videos", "review"])
    s.add_argument("--off", action="store_true", help="外す（後ろの段階も外れる）")

    s = sub.add_parser("camera-lab", help="映画の技法の辞典（禁止なし。全作品の既定）をこの作品でオン／オフにする。off で今までのカメラの決まりに戻る（人の操作。アシストは使わない）")
    s.add_argument("slug"); s.add_argument("state", choices=["on", "off"])

    s = sub.add_parser("route", help="ビートだけ別の動画モデルで作る（--set にモデルのキー、main で作品のモデルに戻す。管理者の操作）")
    s.add_argument("slug"); s.add_argument("--cut", type=int, required=True)
    s.add_argument("--set", dest="route_set", help="動画モデルのキー（main＝作品のモデル）")
    s.add_argument("--approve", action="store_true", help="アシストの提案を承認する"); s.add_argument("--reject", action="store_true", help="提案を見送る")

    s = sub.add_parser("beat", help="ビートを足す／消す（脚本と動画制作のビートを同時に直す。課金なし）")
    s.add_argument("slug")
    s.add_argument("action", choices=["insert", "delete"])
    s.add_argument("--ep", default=None, help="エピソード id（省略時は第 1 話）")
    s.add_argument("--after", type=int, default=None, help="insert: このビート番号（cuts[].n）の後ろに足す。省略時は先頭")
    s.add_argument("--n", type=int, default=None, help="delete: 消すビート番号（cuts[].n）")
    s.add_argument("--seconds", type=float, default=5, help="insert: 新しいビートの秒数")

    s = sub.add_parser("import-asset", help="別の作品の素材（人物の外観・画像など）をこの作品にコピーする（課金なし）")
    s.add_argument("slug")
    s.add_argument("--from", dest="src", required=True, help="コピー元の作品 slug")
    s.add_argument("--id", required=True, help="コピー元の素材 id")
    s.add_argument("--as", dest="new_id", default=None, help="この作品での id（省略時は同じ id）")
    s.add_argument("--into", default=None, help="この作品にすでにある人物 id。指定するとその人物に見た目（外見・画像・別の外見）だけを当て、名前・役どころ・性格は残す")

    s = sub.add_parser("assets", help="素材画像を生成")
    s.add_argument("slug")
    s.add_argument("--id", action="append", help="この素材だけ（複数可）")
    _common(s)

    s = sub.add_parser("edit", help="素材画像を微修正（指示文に @id を書くとその素材を参照する）")
    s.add_argument("slug")
    s.add_argument("id", help="素材の id（@ は付けても付けなくてもよい）")
    s.add_argument("instruction", help="直したいところ（例: \"@manager と同じ服装にする\"）")
    s.add_argument("--base", type=int, default=None, help="元にする画像の番号（省略時は代表画像）")
    _common(s)

    s = sub.add_parser("angle", help="素材（場所）を別の向きから見た画像を作り、参照に加える")
    s.add_argument("slug")
    s.add_argument("id", help="素材の id")
    s.add_argument("angle_en", help="向き（英語。例: \"from the opposite side of the room\"、\"from high above looking down\"）")
    s.add_argument("--base", type=int, default=None, help="元にする画像の番号（省略時は代表画像）")
    _common(s)

    s = sub.add_parser("boards", help="絵コンテ画像を生成")
    s.add_argument("slug")
    s.add_argument("--cut", type=int, action="append", help="このカットだけ（複数可）")
    _common(s)

    s = sub.add_parser("video", help="カット動画を生成")
    s.add_argument("slug")
    s.add_argument("--cut", type=int, action="append")
    s.add_argument("--model", help="動画モデルのキー（設定を一時的に上書き）")
    _common(s)

    s = sub.add_parser("failures", help="生成できなかった記録を数える（理由別・どこで別・あきらめたビート。記録は projects/_gen_failures.jsonl）")
    s.add_argument("--days", type=int, default=7, help="直近何日分か（既定 7）")
    s = sub.add_parser("cutin-sound", help="Shot：作品の話の最後のカットインの音を置く（音のファイルの頭 1 秒を projects/<slug>/cutin_sound.wav に。--clear で外して既定の「ふぉん！」に戻す）")
    s.add_argument("slug"); s.add_argument("file", nargs="?", help="音のファイル（wav・mp3 など）"); s.add_argument("--clear", action="store_true", help="作品の音を外す")
    s = sub.add_parser("work-info", help="プロジェクト概要（題名・ひとこと・あらすじ・ジャンル・タグ・人物・舞台）を gpt-6.1-terra が原作から書いて残す（画面のプロジェクト概要のタブと同じ。--show は残っている分を出すだけ）")
    s.add_argument("slug")
    s.add_argument("--show", action="store_true")
    s = sub.add_parser("human-review", help="人の審査（FW が review.human を入れた作品。画面の「人の審査」と同じ motto_studio/human_review.py）：show 状態／put 判定／regen 作り直しを頼む／trim 切る／exit 出口／finish 終える")
    s.add_argument("slug"); s.add_argument("op", choices=["show", "put", "regen", "trim", "exit", "finish"])
    s.add_argument("--ep", help="話の id（省略で第 1 話）"); s.add_argument("--cut", type=int, help="ビート番号（cuts[].n）")
    s.add_argument("--kind", help="put：keep・trim・post_fix・suggest_regen・must_regen・edit_restore（空で消す）"); s.add_argument("--t", type=float, help="put：崩れの秒")
    s.add_argument("--note", default="", help="put：メモ（作り直しは必須。作り直しの指示になる）")
    s.add_argument("--a", type=float, help="trim：残す入りの秒"); s.add_argument("--b", type=float, help="trim：残す出の秒")
    s.add_argument("--how", help="exit：use（今の版を使う）・neighbor（隣のビートで見せる）・drop（削る）・undrop（削るのをやめる）")
    s = sub.add_parser("reedit", help="Shot：回を今の編集（場面の変わり目の遷移・回想の見え方）でつなぎ直す（画面の「編集し直す」と同じ shot.reedit。字幕はそのまま。課金なし）")
    s.add_argument("slug"); s.add_argument("--round", type=int, required=True, help="回の番号（short_rounds[].n）")
    s = sub.add_parser("voice", help="人物の声の見本を AI で作る（画面の人物カードの「AI で作る」と同じ voice_sample.generate）")
    s.add_argument("slug"); s.add_argument("--id", help="人物の id（省略で、声の見本の無い人物すべて）")
    s.add_argument("--mock", action="store_true", help=argparse.SUPPRESS)
    s = sub.add_parser("shots", help="版の実際のカットの帯（場面検出で測った切れ目・声のある所・切り落とせるか・作り直せるか）を出す（課金なし）")
    s.add_argument("slug"); s.add_argument("--cut", type=int, required=True, help="ビート番号（cuts[].n）"); s.add_argument("--ver", type=int, help="版の番号（1 始まり。省略で採用中）")
    s.add_argument("--mock", action="store_true", help=argparse.SUPPRESS)
    s = sub.add_parser("fix-cut", help="版の 1 つのカットだけを直して新しい版にする：--trim＝切り落とす（すぐ・生成なし）／それ以外＝そのカットだけ作り直して差し込む（順番待ちへ）")
    s.add_argument("slug"); s.add_argument("--cut", type=int, required=True, help="ビート番号（cuts[].n）"); s.add_argument("--ver", type=int, help="版の番号（1 始まり。省略で採用中）")
    s.add_argument("--shot", type=int, required=True, help="直すカットの番号（shots の表示と同じ 1 始まり）")
    s.add_argument("--shot-to", dest="shot_to", type=int, help="続いたカットをまとめて直すときの最後のカット番号（省略で --shot だけ）")
    s.add_argument("--trim", action="store_true", help="切り落とす（先頭か末尾のカットだけ）")
    s.add_argument("--force", action="store_true", help="声と重なるカットでも切り落とす")
    s.add_argument("--text", default="", help="作り直しの指示（日本語のまま文に足す）")
    s.add_argument("--preset", action="append", default=[], help="定型の直し（" + "・".join(f"{k}＝{ja}" for k, (ja, _) in PR.FIX_PRESETS.items()) + "。複数可）")
    s.add_argument("--image", help="参照に足す画像 1 枚のパス")
    s.add_argument("--mock", action="store_true", help=argparse.SUPPRESS)

    s = sub.add_parser("all", help="全工程を順に実行")
    s.add_argument("slug")
    _common(s)
    return ap


def _read_in_project(slug, rel):
    """作品のフォルダの中のファイルを読む（外は拒否。compare・critique・predict 共通）"""
    from . import project as P
    root = P.PROJECTS_DIR / slug
    q = (root / rel) if not str(rel).startswith("/") else Path(rel)
    if root.resolve() not in q.resolve().parents:
        raise SystemExit("ファイルは projects/<slug>/ の中に置いてください")
    return q.read_text(encoding="utf-8")


def _genres(slug):
    """作品のジャンル一覧（判定の問いと批評役をジャンルに合わせるため。読めなければ空）"""
    from . import project as P
    try:
        return list((P.load(slug).get("settings") or {}).get("genres") or [])
    except Exception:
        return []


def _first_ep_id(slug):
    from . import project as P
    eps = P.load(slug).get("episodes") or []
    return eps[0]["id"] if eps else None


def _judge_text(args, ratio=0.5):
    """批評・予想にかける本文：--file ならそのファイル、なければ話（--ep、省略で第 1 話）の脚本の日本語。戻り値 (全文, 前半, 後半)"""
    from . import project as P, judge as JG
    if args.file and args.ep:
        raise SystemExit("--file と --ep はどちらか 1 つにしてください")
    if args.file:
        text = _read_in_project(args.slug, args.file)
        return (text,) + JG.split_lines(text, ratio)
    pj = P.load(args.slug)
    eps = pj.get("episodes") or []
    ep = next((e for e in eps if e.get("id") == args.ep), None) if args.ep else (eps[0] if eps else None)
    if not ep:
        raise SystemExit(f"話が見つかりません: {args.ep or '（話がありません）'}")
    text = P.script_text_ja(pj, ep)
    if not any(sc.get("lines") for sc in ep.get("scenes") or []):
        raise SystemExit("この話にはまだ脚本の行がありません")
    return (text,) + P.split_script_ja(pj, ep, ratio)


def _set_mode(args):
    from . import generation, assist, project as P
    if getattr(args, "mock", False):
        generation.set_mode("mock")
        if not getattr(args, "real_assist", False):
            assist.set_mode("mock")
            os.environ["MOTTO_ASSIST_MODE"] = "mock"                  # アシストが実行する compare・critique・predict（子プロセス）も疑似の答えにする
        if not os.environ.get("MOTTO_PROJECTS_DIR"):                  # mock は本物の作品と別のフォルダ（疑似応答が本物の脚本を壊さないように）
            P.PROJECTS_DIR = P.ROOT / "projects_mock"
            P.PROJECTS_DIR.mkdir(exist_ok=True)
            os.environ["MOTTO_PROJECTS_DIR"] = str(P.PROJECTS_DIR)   # アシストが実行するコマンド（子プロセス）も同じフォルダを見る（--real-assist で「作品が見つからない」にならないように）
        print(f"[mock] 作品の保存先: {P.PROJECTS_DIR}（本物の projects/ は触りません。本物を見るなら MOTTO_PROJECTS_DIR=projects）", flush=True)
        if not os.environ.get("MOTTO_BGM_LIBRARY"):                   # mock は BGM の書庫も本物と別（試しの曲を本物の書庫に混ぜない）
            from . import bgm_library as BL
            BL.DIR = P.ROOT / "bgm_library_mock"
            os.environ["MOTTO_BGM_LIBRARY"] = str(BL.DIR)
    elif getattr(args, "dry_run", False):
        generation.set_mode("dry")


def cmd_fix_cut(args):
    from . import video
    import shutil, uuid
    pj = P.load(args.slug)
    cut = P.get_cut(pj, args.cut)
    k = args.ver or ((cut["video"].get("selected") or 0) + 1)
    if args.cmd == "shots":
        info = video.shots_of(pj, args.cut, k)
        print(f"{P.beat_label(pj, args.cut)}（番号 {args.cut}）v{k}　長さ {info['duration']:.2f} 秒" + ("　※ この版のあとでプロンプトが変わっています" if info["plan_stale"] else ""))
        for sh in info["shots"]:
            plan = f"計画のカット {sh['plan'] + 1}" if sh["plan"] is not None else ("計画のカット " + "・".join(str(x + 1) for x in sh["plans"]) if sh["plans"] else "計画に無いカット")
            print(f"  カット {sh['i'] + 1}: {sh['start']:.2f}〜{sh['end']:.2f} 秒　{plan}　{sh['label']}　映る: {', '.join(sh['on_screen']) or '—'}　声 {'あり' if sh['has_speech'] else 'なし'}")
            print(f"    切り落とし: {'できる' if sh['can_trim'] else '不可（' + sh['why_trim'] + '）'}{'（' + sh['warn'] + '）' if sh['warn'] else ''}　作り直し: {'できる' if sh['can_recut'] else '不可（' + sh['why_recut'] + '）'}")
        return 0
    i = args.shot - 1
    j = (args.shot_to or args.shot) - 1
    if args.trim:
        kk = video.trim_version(pj, args.cut, k, i, j, force=args.force, report=_report)
        print(f"新しい版 v{kk} を足しました（採用中）")
        return 0
    image = None
    if args.image:
        src = Path(args.image)
        dest = P.paths(pj)["clips"] / "frames" / f"fix_{uuid.uuid4().hex[:8]}{src.suffix.lower()}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, dest)
        image = str(dest.relative_to(P.PROJECTS_DIR / args.slug))
    eid = video.enqueue_fix(pj, args.cut, k, i, text_ja=args.text, presets=args.preset, image=image, j=j, report=_report)
    from . import server as SV
    if SV.watcher_alive():                                              # サーバーが動いていれば、その順番待ちが空きを見て送る
        print("順番待ち（優先の段）に入れました。サーバーが空きを見て送り、できたら元の版に差し込んだ新しい版になります")
        return 0
    video.generate(P.load(args.slug), cuts=[args.cut], yes=True, report=_report, waiting_ids={eid})   # サーバーが止まっている：この場で送って待つ
    return 0


def cmd_assist(args):
    from . import assist
    if args.mock:
        assist.set_mode("mock")
    if args.reset:
        assist.reset(args.slug)
        print("会話を新しく始めます")
    if not args.message:
        for m in assist.messages(args.slug):
            print(f"[{m['role']}] {m['text']}")
        return 0
    run = assist.send(args.slug, args.message, on_message=lambda m: print(f"[{m['role']}] {m['text']}", flush=True), stage=getattr(args, "stage", None))   # --stage（試験用）
    assist.wait(run)
    if run.status != "done":
        print(f"エラー: {run.error or run.status}", file=sys.stderr)
        return 1
    return 0


def _report(msg, done=None, total=None):
    prefix = f"[{done}/{total}] " if done is not None and total else ""
    print(prefix + msg, flush=True)


def cmd_validate(slug):
    pj = P.load(slug)
    m = M.video_model(pj)
    c = M.constraints_ja(pj)
    print(f"モデル: {c['video_model_name_ja']}（秒数 {c['seconds_text']}、{c['refs_text']}）／ 画像: {c['image_model_name_ja']}")
    errors, warnings = P.validate(pj, model_max_refs=m.max_refs, allowed_seconds=c["allowed_seconds"], board_only_model=c["board_only"], japanese_prompt_ok=m.japanese_prompt_ok)
    warnings, acked = P.split_acked(pj, warnings)
    warnings, errors = P.relabel_warnings(pj, warnings), P.relabel_warnings(pj, errors)   # 「第 N 話のビート M（番号 n）」で表示
    for w in warnings:
        print("警告: " + w)
    for e in errors:
        print("エラー: " + e)
    if acked:
        print(f"承知済みの警告 {len(acked)} 件（表示しません。python -m motto_studio ack <slug> --cut N --undo で戻せます）")
    if errors:
        print(f"\nエラー {len(errors)} 件。project.json を直してから再実行してください。")
        return 1
    print(f"OK（警告 {len(warnings)} 件）: カット {len(pj['cuts'])} 本")
    return 0


def cmd_cost(slug):
    pj = P.load(slug)
    est = M.estimate_project(pj)
    print(f"動画モデル: {est['model_name_ja']} / {est['resolution']} / 合計 {est['total_seconds']} 秒")
    print(f"  動画   {est['videos']:>3} 本（カット別: " + ", ".join(f"{n}:${v:.2f}" for n, v in est['per_cut'].items()) + f"）= ${est['videos_usd']:.2f}")
    ip = M.image_price(pj)
    print(f"  絵コンテ {est['boards']:>3} 枚 × ${ip:.3f} = ${est['boards_usd']:.2f}（{M.image_family(pj)['name_ja']}）")
    print(f"  素材   {est['assets']:>3} 枚 × ${ip:.3f} = ${est['assets_usd']:.2f}")
    print(f"  合計（未生成分）: ${est['total_usd']:.2f}（約 {est['total_jpy']:,} 円）")
    from . import generation
    spent = generation.spent_usd(pj)
    print(f"  これまでの実績: ${spent:.2f} / 予算 ${pj['settings'].get('budget_usd', 0)}")
    return 0


def cmd_review(slug):
    pj = P.load(slug)
    from . import generation
    print(f"作品: {pj.get('title_ja')} ({slug})  段階: {P.stage(pj)}")
    for k in P.ASSET_KINDS:
        for a in pj["assets"].get(k, []):
            print(f"  素材 {a['id']:<12} 画像 {len(a['images'])} 枚  {a['status']}")
    print(f"  {'No':>3} {'予定秒':>5} {'絵コンテ':<8} {'動画':<10} {'実測秒':>6} {'試行':>4} 備考")
    for c in pj["cuts"]:
        b = "v%d" % (c["board"]["selected"] + 1) if c["board"]["selected"] is not None else "-"
        v = c["video"]
        vv = P.selected_version(c, "video")
        dur = f"{vv['duration']:.1f}" if vv and vv.get("duration") else "-"
        note = v.get("error") or ""
        if v.get("dirty") or c["board"].get("dirty"):
            note = "作り直しが必要 " + note
        print(f"  {c['n']:>3} {str(c.get('seconds') or pj['settings'].get('cut_seconds', 8)):>5} {b:<8} {v['status']:<10} {dur:>6} {v.get('attempts',0):>4} {note[:60]}")
    print(f"  実績: ${generation.spent_usd(pj):.2f}")
    return 0


def _print_beat_checks(pj, ns):
    """書いたビートの分だけ validate の結果を出す（beat-set・prompt-fix。作品全体は validate で）"""
    m = M.video_model(pj)
    c = M.constraints_ja(pj)
    errors, warnings = P.validate(pj, model_max_refs=m.max_refs, allowed_seconds=c["allowed_seconds"], board_only_model=c["board_only"], japanese_prompt_ok=m.japanese_prompt_ok)
    warnings, _ = P.split_acked(pj, warnings)
    mine = lambda xs: [x for x in xs if (mm := re.match(r"カット (\d+): ", x)) and int(mm.group(1)) in ns]
    for w in P.relabel_warnings(pj, mine(warnings)):
        print("警告: " + w)
    for e in P.relabel_warnings(pj, mine(errors)):
        print("エラー: " + e)
    print(f"書いたビートのエラー {len(mine(errors))} 件・警告 {len(mine(warnings))} 件（作品全体ではエラー {len(errors)} 件・警告 {len(warnings)} 件）")


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 0
    try:
        if args.cmd == "serve":
            _set_mode(args)
            from .server import serve
            return serve(port=args.port, open_browser=not args.no_open, host=args.host, tls=args.tls, proxy=args.proxy)
        if args.cmd == "mcp":                                              # AI ツール（MCP クライアント）から使う MCP の口
            from . import mcp as MCP
            MCP.serve_stdio(args.url, args.token)
            return 0
        if args.cmd == "cutin-sound":                                        # 作品のカットインの音（画面と同じ shot.set_cutin_sound）
            from . import shot as SH
            if not args.clear and not args.file:
                sys.exit("音のファイルか --clear を指定してください")
            out = SH.set_cutin_sound(args.slug, None if args.clear else args.file)
            print(f"{args.slug}：カットインの音を" + (f"置きました（{out}）" if out else "外しました（既定の「ふぉん！」に戻します）"))
            return 0
        if args.cmd == "work-info":                                        # プロジェクト概要（画面と同じ work_info.generate）
            from . import work_info as WI
            if not args.show:
                WI.generate(args.slug, report=print)
            w = WI.state(P.load(args.slug))
            print(json.dumps({k: w.get(k) for k in WI.FIELDS}, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "human-review":                                     # 人の審査（画面と同じ human_review の関数）
            from . import human_review as HR
            pj = P.load(args.slug)
            if not HR.on(pj):
                sys.exit("この作品のフレームワークは人の審査を使いません")
            ep_id = args.ep or (pj.get("episodes") or [{}])[0].get("id")
            try:
                if args.op == "put":
                    HR.put(args.slug, args.cut, args.kind or None, args.t, args.note)
                elif args.op == "regen":
                    print("作り直しを頼んだビート：", HR.regen(args.slug, ep_id))
                elif args.op == "trim":
                    print(f"新しい版 v{HR.trim(args.slug, args.cut, args.a, args.b)}")
                elif args.op == "exit":
                    HR.choose_exit(args.slug, args.cut, args.how)
                elif args.op == "finish":
                    print("次の話へ進めました" if HR.finish(args.slug, ep_id) else "審査を終えました")
            except (ValueError, IndexError, FileNotFoundError) as e:
                sys.exit(str(e))
            v = HR.view(P.load(args.slug), ep_id)
            print(json.dumps({k: v[k] for k in ("status", "todo", "ask", "busy", "can_finish")}, ensure_ascii=False))
            for b in v["beats"]:
                print(f"{b['label']} v{b['ver']}：{HR.KINDS.get(b['kind'], '未判定')}" + (f"（{b['time']} 秒）" if b["time"] is not None else "") + (f" {b['note']}" if b["note"] else "")
                      + (f"　自動：{b['auto']}" if b["auto"] else "") + ("　削った" if b["skip"] else "") + ("　出口を選べる" if b["exits"] else ""))
            return 0
        if args.cmd == "voice":                                            # 人物の声の見本を AI で作る（画面と同じ voice_sample）
            _set_mode(args)
            from . import voice_sample as VS
            pj = P.load(args.slug)
            if args.id:
                a = VS.generate(pj, args.id, report=print)
                print(f"{a.get('name_ja') or a['id']}：{a['voice']['path']}（{a['voice']['seconds']} 秒）")
                return 0
            r = VS.generate_missing(pj, report=print)
            print(f"作った：{len(r['made'])} 人" + (f"　作れなかった：{'、'.join(r['failed'])}" if r["failed"] else ""))
            return 1 if r["failed"] else 0
        if args.cmd == "reedit":                                           # 回を編集し直す（画面と同じ shot.reedit）
            from . import shot as SH
            if not any(x["n"] == args.round for x in SH.rounds(P.load(args.slug))):
                sys.exit(f"第 {args.round} 回がありません")
            if not SH.reedit(args.slug, args.round, wait=True):
                sys.exit("この回を編集し直している途中です")
            r = next(x for x in SH.rounds(P.load(args.slug)) if x["n"] == args.round)
            if r.get("reedit_error"):
                sys.exit("編集し直せませんでした：" + r["reedit_error"])
            print(f"{args.slug}：第 {args.round} 回を編集し直しました（{r['file']}）")
            return 0
        if args.cmd == "failures":                                         # 生成できなかった記録（以降の改善に役立てるため）
            from . import failures as FL
            r = FL.summary(args.days)
            print(f"直近 {r['days']} 日：失敗 {r['failed']} 回、あきらめ {len(r['gave_up'])} ビート（記録 {FL._file()}）")
            print("理由別：" + ("、".join(f"{k} {v}" for k, v in r["by_reason"]) or "なし"))
            print("どこで：" + ("、".join(f"{k} {v}" for k, v in r["by_machine"]) or "なし"))
            for g in r["gave_up"]:
                print(f"  あきらめ {g['at']} {g['title'] or g['slug']} {g['beat']}：{g['reason']}")
            return 0
        if args.cmd == "user":
            from . import auth as AUTH
            import getpass
            if args.op == "list":
                users = AUTH.list_users()
                print("ユーザーがいません（認証なしで動きます）" if not users else "\n".join(f"{u['id']:<16} {u['name']:<16} {'管理者' if u['admin'] else ''}" for u in users))
                return 0
            if not args.id:
                raise SystemExit("ユーザー ID を指定してください")
            if args.op in ("add", "passwd"):
                pw = args.password or getpass.getpass("パスワード（8 文字以上）: ")
                if not args.password and pw != getpass.getpass("もう一度: "):
                    raise SystemExit("パスワードが一致しません")
                if args.op == "add":
                    u = AUTH.add_user(args.id, args.name, pw, admin=args.admin)
                    print(f"追加しました: {u['id']}（{u['name']}{'・管理者' if u['admin'] else ''}）。ログインが有効になりました")
                else:
                    AUTH.set_password(args.id, pw); print("パスワードを変えました（そのユーザーのログイン状態は解除）")
            elif args.op == "del":
                AUTH.delete_user(args.id); print(f"削除しました: {args.id}")
            elif args.op == "admin":
                AUTH.set_admin(args.id, not args.off); print(f"{args.id} を{'管理者にしました' if not args.off else '一般ユーザーにしました'}")
            return 0
        if args.cmd == "team":
            from . import auth as AUTH
            if args.op == "list":
                names = AUTH.user_names()
                ts = AUTH.list_teams()
                print("チームがありません" if not ts else "\n".join(f"{t['id']:<16} {t['name']:<16} 作成: {t.get('created_by') or '-'}  メンバー: " + "、".join(names.get(m, m) for m in t.get("members", [])) for t in ts))
                return 0
            if not args.id:
                raise SystemExit("チーム ID を指定してください")
            if args.op == "add":
                t = AUTH.add_team(args.id, args.name, None, members=[x.strip() for x in args.members.split(",") if x.strip()])
                print(f"作りました: {t['id']}（{t['name']}）メンバー {len(t['members'])} 人")
            elif args.op == "rename":
                AUTH.rename_team(args.id, args.name); print("名前を変えました")
            elif args.op == "member":
                if not args.user:
                    raise SystemExit("--user を指定してください")
                t = AUTH.set_member(args.id, args.user, not args.remove); print(("外しました" if args.remove else "入れました") + f": {args.user}（メンバー {len(t['members'])} 人）")
            elif args.op == "del":
                AUTH.delete_team(args.id); print(f"削除しました: {args.id}")
            return 0
        if args.cmd == "feedback":
            from . import feedback as FB
            if args.op == "list":
                rows = FB.list_rows(all_users=True)
                rows = rows if args.all else [r for r in rows if r.get("status") != "done"]
                if not rows:
                    print("報告はありません"); return 0
                for r in rows:
                    print(f"[{r['id']}] {(r.get('at') or '')[:16].replace('T', ' ')}  {r.get('name') or r.get('user') or '?'}  {FB.KINDS.get(r['kind'], r['kind'])}  {FB.STATUS.get(r['status'], r['status'])}")
                    print("    " + r["text"].replace("\n", "\n    "))
                    ctx = r.get("context") or {}
                    if ctx:
                        print("    ▸ " + "、".join(f"{k}={v}" for k, v in ctx.items() if k in ("slug", "view", "beat", "error")))
                    if r.get("image"):
                        print(f"    ▸ 画像: {FB.DIR / r['image']}")
                    if r.get("reply"):
                        print(f"    ↩ {r['reply']}")
                return 0
            if not args.id:
                raise SystemExit("報告の id を指定してください")
            r = FB.update(args.id, status=args.op, reply=(args.reply or None))
            print(f"{r['id']} を「{FB.STATUS[r['status']]}」にしました" + (f"（返事: {args.reply}）" if args.reply else ""))
            return 0
        if args.cmd == "activity":
            rows = P.read_activity(args.slug, limit=args.limit, user=args.user or None)
            if not rows:
                print("履歴がありません"); return 0
            for r in rows:
                print(f"{(r.get('at') or '')[:19].replace('T', ' ')}  {(r.get('name') or r.get('user') or '（コマンド）'):<10} [{r.get('source', '')}] {r.get('action', '')}  {r.get('detail', '')}")
            return 0
        if args.cmd == "bgm-library":
            from . import bgm_library as BL
            from . import music as MU
            ts = BL.tracks()
            print(f"書庫：{BL.DIR}　{len(ts)} 曲（使える {sum(1 for t in ts.values() if BL.usable(t))}）")
            for r, ja in MU.ROLES:
                direct = sum(1 for t in ts.values() if BL.usable(t) and r in (t.get("roles") or []))
                print(f"  {ja}：{direct} 曲" + ("" if direct else f"（直接の曲なし。候補は{'近い役目の' if BL.NEAR.get(r) else '書庫全体の'} {len(BL.candidates(r))} 曲）"))
            return 0
        if args.cmd in ("bgm-set", "bgm-assign"):
            from . import music as MU
            _set_mode(args)
            if args.cmd == "bgm-set":
                r = MU.build(args.slug, report=lambda m, **k: print(m, flush=True), respec=args.respec)
                return 0 if not r["failed"] and MU.ready(P.load(args.slug)) else 1
            pj = P.load(args.slug)
            ep = args.ep or (pj.get("episodes") or [{}])[0].get("id")
            MU.assign(args.slug, ep)
            rj = dict(MU.roles_of(P.load(args.slug)))                    # 作品の役目（FW の bgm.roles。書かなければ 16）
            for x in MU.state(P.load(args.slug), ep)["auto"] or []:
                print(f"ビート {x['from']}{'〜' + x['to'] if x['to'] != x['from'] else ''}：{rj.get(x['role'], '音楽なし')}　{x['title']}")
            return 0
        if args.cmd == "archive":
            for slug in args.slugs:
                P.set_archived(slug, not args.undo, source="コマンド")
            print(f"{len(args.slugs)} 件を" + ("アーカイブから戻しました" if args.undo else "アーカイブにしました"))
            return 0
        if args.cmd == "framework-pack":
            from . import framework as FW
            try:
                r = FW.pack(args.name, note=args.note, version=args.version)
            except ValueError as ex:
                raise SystemExit(str(ex))
            print(f"{r['id']} に固めました（v{r['version']}・{ {'major': '大きい変更', 'minor': '小さい変更', 'first': '最初の版'}[r['level']] }）")
            for c in r["changes"]:
                print("  - " + c)
            return 0
        if args.cmd == "framework-draft":
            from . import framework as FW
            try:
                FW.draft_from(args.src, args.name)
            except ValueError as ex:
                raise SystemExit(str(ex))
            print(f"作業用を作りました：{FW.DRAFTS / args.name}（{args.src} の写し）")
            return 0
        if args.cmd == "framework-check":
            from . import framework as FW
            try:
                r = FW.conformance(args.name)
            except ValueError as ex:
                raise SystemExit(str(ex))
            print(f"{r['where']}（{r['title']}）")
            for st in r["steps"]:
                print(f"  {st['id']}（{st['name']}）：{st['when']}" + (f" → 受け口「{st['socket']}」" if st["socket"] else ""))
            if r["problems"]:
                print("規格に合わない所：")
                for x in r["problems"]:
                    print("  - " + x)
                return 1
            print("点検：規格どおり")
            for eng, res in r["runs"].items():
                if res.get("error"):
                    print(f"適合試験（{eng}）：止まりました：{res['error']}")
                else:
                    print(f"適合試験（{eng}）：話 {res['episodes']}・素材 {res['assets']}・場面 {res['scenes']}・ビート {res['beats']}・生成プロンプト {res['prompts']}"
                          + ("・審査あり" if res["review"] else "・審査なし（版は確かめない）") + ("・プロンプトの点検あり" if res["prompt_fix"] else "") + ("・編集表あり" if res.get("edit") else "・編集表なし（編集は本体の自動）")
                          + ("・BGM の曲の指定あり" if res.get("bgm") else "・BGM の曲の指定なし（BGM を作らない）") + ("・素材の文の直しあり" if res.get("asset_fix") else "・素材の文の直しなし")
                          + ("・会話の設定あり" if res.get("chat") else "・会話の設定なし（画面の会話は使えない）"))
            return 1 if any(x.get("error") for x in r["runs"].values()) else 0
        if args.cmd == "cert":
            import shutil as _sh, subprocess as _sp, socket as _so
            from .server import CERT_DIR, lan_ip
            if not _sh.which("openssl"):
                raise SystemExit("openssl が見つかりません（sudo apt install openssl）")
            CERT_DIR.mkdir(exist_ok=True)
            hosts = ["localhost", _so.gethostname(), lan_ip()] + [h.strip() for h in args.host.split(",") if h.strip()]
            san = ",".join(("IP:" + h) if h.replace(".", "").isdigit() else ("DNS:" + h) for h in dict.fromkeys(hosts))
            _sp.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650", "-subj", "/CN=Motto Studio",
                     "-addext", f"subjectAltName={san}", "-keyout", str(CERT_DIR / "motto.key"), "-out", str(CERT_DIR / "motto.crt")], check=True)
            os.chmod(CERT_DIR / "motto.key", 0o600)
            print(f"作りました: {CERT_DIR}/motto.crt, motto.key（対象: {san}）。自己署名なので、各自のブラウザで最初に「安全でない」の警告を 1 回許可します")
            return 0
        if args.cmd == "new":
            pj = P.new_from_template(args.slug) if args.from_template else P.new_project(args.slug, args.title, args.concept)
            print(f"作成しました: {P.project_path(args.slug)}")
            return 0
        if args.cmd == "assist":
            return cmd_assist(args)
        if args.cmd == "beat-get":
            pj = P.load(args.slug)
            if not args.cut and not args.ep:
                raise SystemExit("--cut（例 1-6）か --ep を指定してください")
            fields = [f.strip() for f in args.fields.split(",") if f.strip()] if args.fields else None
            v = P.beat_view(pj, P.parse_cut_range(args.cut) if args.cut else None, ep_id=args.ep, fields=fields)
            js = lambda x: json.dumps(x, ensure_ascii=False, separators=(",", ":"))
            out = [f"scene {k}: {js(x)}" for k, x in v["scenes"].items()] + [f"person {k}: {js(x)}" for k, x in v["people"].items()] + [f"place {k}: {js(x)}" for k, x in v["places"].items()]
            size, rest = sum(len(s) for s in out), []
            for b in v["beats"]:                                           # AI の道具はコマンドの出力が長いと切ることがあるので 2.4 万字で止めて続きを案内する
                s = f"beat {b['n']}: {js(b)}"
                if rest or (size + len(s) > BEAT_GET_MAX_CHARS and len(out) > len(v["scenes"]) + len(v["people"]) + len(v["places"])):
                    rest.append(b["n"])
                    continue
                out.append(s); size += len(s)
            print("\n".join(out))
            if rest:
                print(f"（長いのでここまで。残りのビート {P.format_cut_range(rest)} は python -m motto_studio beat-get {args.slug} --cut {P.format_cut_range(rest)} で）")
            return 0
        if args.cmd == "propose-route":                                     # ビートだけ別の動画モデルで作る提案（管理者が承認するまで効かない）
            try:
                P.update_fresh(args.slug, lambda pj: P.propose_route(pj, args.cut, args.route, args.reason))
            except ValueError as e:
                sys.exit(str(e))
            mname = M.VIDEO_MODELS[args.route].name_ja
            P.log_activity(args.slug, "振り分けを提案した", f"{P.beat_label(P.load(args.slug), args.cut)} → {mname}：{args.reason[:60]}", None, "アシスト")
            print(f"ビート {args.cut} を {mname} で作る提案を出しました（管理者の承認待ち）")
            return 0
        if args.cmd in ("canvas", "canvas-text", "canvas-image"):          # Film Studio
            from . import film as FS
            if args.cmd == "canvas":
                pj = P.load(args.slug)
                cv = FS.canvas(pj)
                for n in cv["nodes"]:
                    d = n.get("data") or {}
                    f = FS.node_image_path(pj, n)
                    body = (d.get("text") or d.get("prompt") or "")[:120].replace("\n", " ")
                    cut = next((c for c in pj.get("cuts") or [] if c.get("id") == n.get("ref")), None) if n["type"] in ("scene", "storyboard", "video") else None
                    print(f"{n['id']} {n['type']}" + (f" ref={n['ref']}" if n.get("ref") else "") + (f" ビート{cut.get('label') or cut['n']}（番号 {cut['n']}）" if cut else "") + (f" 「{n.get('title')}」" if n.get("title") else "")
                          + (f" 画像={f.relative_to(P.PROJECTS_DIR / args.slug)}" if f else "") + (f" {body}" if body else ""))
                for e in cv["edges"]:
                    print(f"線 {e['from']} → {e['to']}")
                tl = FS.timeline(pj)
                print(f"Timeline：映像 1 {sum(c['track'] == 'v1' for c in tl['clips'])} 本・映像 2 {sum(c['track'] == 'v2' for c in tl['clips'])} 本・音 {sum(c['track'] == 'a1' for c in tl['clips'])} 本")
                return 0
            if args.cmd == "canvas-text":
                text = args.text
                if args.file:
                    f = (P.PROJECTS_DIR / args.slug / args.file).resolve() if not Path(args.file).is_absolute() else Path(args.file).resolve()
                    if P.PROJECTS_DIR.resolve() / args.slug not in f.parents:
                        raise ValueError("ファイルは projects/<slug>/ の中に置いてください")
                    text = f.read_text(encoding="utf-8")
                pj = P.update_fresh(args.slug, lambda pj: FS.add_node(pj, "text", None, None, {"text": text or ""}, args.title))
                print(f"テキストの札を足しました（{FS.canvas(pj)['nodes'][-1]['id']}）")
                return 0
            def mk(pj):
                n = FS.add_node(pj, "image", None, None, {"prompt": args.prompt}, args.title)
                for ref in [x.strip() for x in (args.src or "").split(",") if x.strip()]:
                    src = next((m for m in FS.canvas(pj)["nodes"] if m["id"] == ref or (ref.startswith("@") and m.get("ref") == ref[1:])), None)
                    if src is None:
                        raise ValueError(f"つなぐ札 '{ref}' がありません")
                    FS.add_edge(pj, src["id"], n["id"])
                return n
            pj = P.update_fresh(args.slug, mk)
            print(f"画像の札を足しました（{FS.canvas(pj)['nodes'][-1]['id']}）。生成は画面の「生成」で")
            return 0
        if args.cmd == "camera-lab":
            def _lab(pj):
                pj.setdefault("settings", {})["camera_lab"] = args.state == "on"
            P.update_fresh(args.slug, _lab)
            P.log_activity(args.slug, "映画の技法の辞典", "使う" if args.state == "on" else "使わない", None, "コマンド")
            print(f"映画の技法の辞典を{'使います（次に書く生成プロンプトから。全作品の既定）' if args.state == 'on' else '使いません（この作品だけ、今までのカメラの決まりに戻ります）'}")
            return 0
        if args.cmd in ("overview", "chapter-context", "chapter-close", "gate"):   # 長編
            from . import longform as LF
            if args.cmd == "chapter-close":
                LF.chapter_close(args.slug, args.n, args.end_state, args.summary)
                P.log_activity(args.slug, "章を閉じた", f"第 {args.n} 章", None, "アシスト")
                print(f"第 {args.n} 章を閉じました（終わりの状態を残しました）")
                return 0
            if args.cmd == "gate":
                LF.set_gate(args.slug, args.n, args.stage, on=not args.off)
                print(f"第 {args.n} 章：{dict(LF.GATES)[args.stage]} の承認を{'外しました' if args.off else '付けました'}")
                return 0
            pj = P.load(args.slug)
            if args.cmd == "chapter-context":
                print(LF.chapter_context(pj, args.n))
                return 0
            o = LF.overview(pj)
            print(f"全体 {o['total_seconds'] // 60} 分 {o['total_seconds'] % 60} 秒" + (f"（目標 {o['target_seconds'] // 60} 分）" if o["target_seconds"] else "")
                  + f"・ビート {o['beats_done']}/{o['beats']}・残りの費用の目安 ${o['usd_left']}")
            for r in o["chapters"]:
                g = "".join("o" if r["gates"][k] else "-" for k in LF.GATE_KEYS)
                print(f"第 {r['n']} 章 [幕 {r['act'] or '-'}] {r['title_ja'][:16]:<16} {r['seconds'] // 60}:{r['seconds'] % 60:02d} シーン {r['scenes']} ビート {r['beats_done']}/{r['beats']} 承認 {g}{' 閉' if r['end_state'] else ''}")
            return 0
        if args.cmd == "route":
            if args.route_set:
                P.update_fresh(args.slug, lambda pj: P.set_route(pj, args.cut, args.route_set))
            elif args.approve or args.reject:
                P.update_fresh(args.slug, lambda pj: P.decide_route(pj, args.cut, bool(args.approve)))
            c = P.get_cut(P.load(args.slug), args.cut)
            name = lambda k: M.VIDEO_MODELS[k].name_ja if k in M.VIDEO_MODELS else M.ROUTES["main"]   # noqa: E731
            print(f"ビート {args.cut}: {name(M.route_of(c))}" + (f"（提案: {name(c['route_proposal']['route'])}・{c['route_proposal']['status']}）" if c.get("route_proposal") else ""))
            return 0
        if args.cmd == "prompt-fix":                                          # 版の確認で作り直すときの最小限の直し（トークンを減らすため、Grep → Read → Edit ×2 → validate の 6 往復を 1 回に）
            if not args.ja and not args.en:
                raise SystemExit("--ja か --en を付けてください（例：--en \"OLD\" \"NEW\"）")
            pj = P.load(args.slug)
            try:
                c = P.get_cut(pj, args.cut)
            except Exception:
                raise SystemExit(f"ビート {args.cut} がありません")
            patch = {"n": args.cut}
            for key, pairs in (("prompt_ja", args.ja), ("prompt_en", args.en)):
                if not pairs:
                    continue
                text = c.get(key) or ""
                for old, new in pairs:
                    k = text.count(old) if old else 0
                    if k != 1:
                        raise SystemExit(f"{key} に「{old[:60]}」が{'見つかりません' if not k else f' {k} か所あります'}（今の文からそのまま 1 か所だけの部分を引いてください）。何も書いていません")
                    text = text.replace(old, new, 1)
                patch[key] = text
            done = {}
            try:
                pj = P.update_fresh(args.slug, lambda p2: done.update(P.apply_beat_patch(p2, {"cuts": [patch]})))
            except ValueError as e:
                raise SystemExit(f"{e}。何も書いていません")
            print(f"直しました: {P.beat_label(pj, args.cut)}（番号 {args.cut}）の" + "・".join({"prompt_ja": "日本語版", "prompt_en": "英語版"}[k] for k in patch if k != "n"))
            _print_beat_checks(pj, done["cuts"])
            return 0
        if args.cmd == "beat-set":
            root = (P.PROJECTS_DIR / args.slug).resolve()
            q = Path(args.file) if str(args.file).startswith("/") else (P.ROOT / args.file)
            if not q.exists() and not str(args.file).startswith("/"):
                q = root / args.file                                       # projects/<slug>/ からの相対でも受ける
            if root not in q.resolve().parents:
                raise SystemExit("ファイルは projects/<slug>/ の中に置いてください")
            try:
                patch = json.loads(q.read_text(encoding="utf-8"))
            except json.JSONDecodeError as e:
                raise SystemExit(f"JSON の書き方が違います（{e.lineno} 行目 {e.colno} 文字目: {e.msg}）。何も書いていません")
            done = {}
            def _apply(pj):
                done.update(P.apply_beat_patch(pj, patch))
            try:
                pj = P.update_fresh(args.slug, _apply)
            except ValueError as e:
                raise SystemExit(f"{e}。何も書いていません")
            print("書きました: " + "、".join([P.beat_label(pj, n) + f"（番号 {n}）" for n in done["cuts"]] + [f"シーン {k} の連続性表" for k in done["scenes"]]))
            _print_beat_checks(pj, done["cuts"])
            return 0
        if args.cmd == "beat":
            pj = P.load(args.slug)
            ep_id = args.ep or (pj.get("episodes") or [{}])[0].get("id")
            if args.action == "insert":
                n = P.insert_beat(pj, ep_id, args.after, args.seconds)
                P.save(pj); print(f"ビートを追加しました：cuts[].n = {n}（脚本に「{P.NEW_BEAT_TEXT}」の行を足しました。本文・読み・演技・プロンプトを書いてください）")
            else:
                if args.n is None:
                    raise SystemExit("--n を指定してください")
                P.delete_beat(pj, ep_id, args.n)
                P.save(pj); print(f"ビート {args.n} を削除しました（脚本の行も消しました。番号は詰め直されます）")
            return 0
        if args.cmd == "ack":                                                 # シーン・行の警告も・何個でもまとめて
            res = {"ok": [], "ng": []}
            def _ack(pj):
                for t in args.text:
                    w = P.ack_warning(pj, args.cut, t, undo=args.undo)
                    (res["ok"] if w else res["ng"]).append(w or t)
            P.update_fresh(args.slug, _ack)
            pj = P.load(args.slug)
            for w in res["ok"]:
                print(("承知を取り消しました: " if args.undo else "承知済みにしました: ") + P.relabel_warnings(pj, [w])[0])
            for t in res["ng"]:
                print(f"見つかりません: {t[:60]}（validate の表示の文を、そのまま先頭から書いてください）")
            return 1 if res["ng"] else 0
        if args.cmd == "line-set":                                            # 脚本の行をまとめて直す（脚本と生成プロンプトのトークンを節約するため）
            root = (P.PROJECTS_DIR / args.slug).resolve()
            q = Path(args.file) if str(args.file).startswith("/") else (root / args.file)
            if root not in q.resolve().parents:
                raise SystemExit("ファイルは projects/<slug>/ の中に置いてください")
            try:
                patch = json.loads(q.read_text(encoding="utf-8"))
            except FileNotFoundError:
                raise SystemExit(f"ファイルがありません: {args.file}")
            except json.JSONDecodeError as e:
                raise SystemExit(f"JSON の書き方が違います（{e.lineno} 行目 {e.colno} 文字目: {e.msg}）。何も書いていません")
            done = {}
            try:
                pj = P.update_fresh(args.slug, lambda p2: done.update(P.apply_line_patch(p2, patch)))
            except ValueError as e:
                raise SystemExit(f"{e}。何も書いていません")
            print(f"{done['lines']} 行を直しました" + ("。秒数か姿（look）を変えたので python -m motto_studio sync-cuts " + args.slug + (" --ep " + patch["ep"] if patch.get("ep") else "") + " でビートに反映してください（セリフの文と読みは、もうビートにも写しました）" if done["spoken"] else ""))
            m = M.video_model(pj)
            c = M.constraints_ja(pj)
            errors, warnings = P.validate(pj, model_max_refs=m.max_refs, allowed_seconds=c["allowed_seconds"], board_only_model=c["board_only"], japanese_prompt_ok=m.japanese_prompt_ok)
            warnings, _ = P.split_acked(pj, warnings)
            ep = next((e for e in pj.get("episodes") or [] if e.get("id") == patch.get("ep")), None)
            pre = f"第 {ep.get('n')} 話" if ep else ""
            mine = lambda xs: [x for x in P.relabel_warnings(pj, xs) if not pre or x.startswith(pre + " ") or x.startswith(pre + "の")]
            for w in mine(warnings):
                print("警告: " + w)
            for e in mine(errors):
                print("エラー: " + e)
            print(f"{pre or '作品'}のエラー {len(mine(errors))} 件・警告 {len(mine(warnings))} 件")
            return 0
        if args.cmd == "review-accuracy":
            from . import review as RV
            r = RV.accuracy(args.slugs or None)
            n = r["compared"]
            print(f"比べられた版: {n}（人の★とアシストの判定の両方がある版）")
            if n:
                print(f"一致: {r['agree']}（{r['agree'] / n * 100:.0f}%）　見逃し（人はダメ・自動は OK）: {len(r['miss'])}（{len(r['miss']) / n * 100:.0f}%）　厳しすぎ（人は使える・自動は作り直し）: {len(r['over'])}（{len(r['over']) / n * 100:.0f}%）")
                for label, items in (("見逃し", r["miss"]), ("厳しすぎ", r["over"])):
                    for x in items:
                        print(f"  {label}: {x['title']} {x['beat']}（番号 {x['n']}）v{x['ver']} ★{x['stars']} 自動={x['auto']}「{x['reason']}」")
            pend = r["pending"]
            if pend:
                by = {}
                for x in pend:
                    by.setdefault(x["title"], []).append(x)
                print(f"\n★待ち（アシストは判定したが人の★が無い版）: {len(pend)}")
                for t, items in by.items():
                    print(f"  {t}: {len(items)} 版（" + "、".join(f"{x['beat']} v{x['ver']}" for x in items[:6]) + ("…" if len(items) > 6 else "") + "）")
            return 0
        if args.cmd == "autopilot":                                           # 全自動で動画まで。進めるのはサーバーの見張り（_autopilot_step）
            from . import server as SV
            if args.stop:
                P.update_fresh(args.slug, lambda pj: (pj.get("autopilot") or {}).update(active=False, stage="stopped", reason="コマンドで止めた"))
                print("全自動（動画まで）を止めました")
                return 0
            if not SV.watcher_alive():                                        # 進めるサーバーが止まっていると、全自動は始まったまま何も進まない
                raise SystemExit(f"エラー: 全自動を進めるサーバーが動いていません（{P.PROJECTS_DIR} を見張る Motto Studio serve が無い）。サーバーを起動してからやり直してください")
            res = {}
            P.update_fresh(args.slug, lambda pj2: res.update(r=SV.autopilot_start(pj2, args.ep, user=pj2.get("owner"))))
            if res.get("r") != "start":
                print("全自動（動画まで）はすでに動いています" + ("。指定の話を順番待ちに足しました" if res.get("r") == "queued" else ""))
                return 0
            P.log_activity(args.slug, "全自動（動画まで）を始めた", "アシストが脚本を書き終えたので", user=None, source="アシスト")
            print("全自動（動画まで）を始めました：画面のサーバーがプロンプトの仕上げ → 素材の画像の確認 → 全ビート一括動画生成 の順に進めます。あなたはここで報告して止まってください（プロンプトの依頼は別に届きます）")
            return 0
        if args.cmd == "verdict":
            if args.through_done:                                                 # 通し確認を終えた
                def _td(pj):
                    th = (pj.get("unattended") or {}).get("through")
                    if th is not None:
                        th.update(stage="done", note=(args.reason or "")[:200])
                P.update_fresh(args.slug, _td)
                print("通し確認を終えました" + (f"（{args.reason}）" if args.reason else ""))
                return 0
            if args.cut is None:
                print("--cut が必要です"); return 2
            if args.trim_head:                                                    # 冒頭の短い混入は作り直さず切り落とす
                if args.retry or not args.ver:
                    print("--trim-head は --good か --ok、--ver と一緒に使います"); return 2
                from . import video as V
                try:
                    newk = V.trim_head(P.load(args.slug), args.cut, args.ver)
                except (ValueError, FileNotFoundError) as e:
                    print(f"冒頭を切り落とせませんでした：{e}。作り直すなら --retry で記録してください"); return 2
                print(f"v{args.ver} の冒頭を切り落として v{newk} を作りました")
                args.ver, args.reason = newk, "冒頭を切り落とした：" + (args.reason or "")
            v = {"result": "retry" if args.retry else "ok", "grade": ("good" if args.good else "usable") if not args.retry else None,
                 "ver": args.ver, "reason": (args.reason or "")[:200], "at": P.now_iso()}   # grade：good＝良い／usable＝使える
            def _fn(pj):
                c = P.get_cut(pj, args.cut)
                if args.ver and 0 < args.ver <= len(c["video"].get("versions") or []):
                    c["video"]["versions"][args.ver - 1]["verdict"] = v          # 履歴（版に残す）
                u = pj.get("unattended") or {}
                st = next((x for x in (u.get("cuts") or {}).values() if x.get("cid") and x.get("cid") == c.get("id")), None) \
                    or (u.get("cuts") or {}).get(str(args.cut))                   # 番号が付け直される前でも同じビートに届くよう、固定の id で探す
                if st is not None:
                    st["verdict"] = v                                             # 全ビート一括動画生成の見張りが読む（正本）
            P.update_fresh(args.slug, _fn)
            pj = P.load(args.slug)
            u = pj.get("unattended") or {}
            batch = bool(u.get("active")) and str(args.cut) in (u.get("cuts") or {})   # 一括生成の対象なら、判定でサーバーが次へ進む
            if batch:
                head = "良い: この版で確定します" if args.good else ("使える: この版で確定します" if args.ok else "作り直します（使える版があればその版で確定）")
            else:
                head = "判定を記録しました（良い）" if args.good else ("判定を記録しました（使える）" if args.ok else "判定を記録しました（作り直しが必要。生成は人が押す）")
            print(head + (f"（{args.reason}）" if args.reason else "") + f"：{P.beat_label(pj, args.cut)}（番号 {args.cut}）" + (f" v{args.ver}" if args.ver else ""))
            return 0
        if args.cmd == "check-video":
            from . import review as RV
            pj = P.load(args.slug)
            print(RV.check_video(pj, args.cut, ver_idx=(args.ver - 1) if args.ver else None, scope=args.scope, transcribe=not args.no_transcribe)["text"])
            return 0
        if args.cmd == "compare":
            from . import judge as JG
            _set_mode(args)
            q = args.q or JG.GENRE_QUESTION.get(JG.genre_key([args.genre] if args.genre else _genres(args.slug)))      # 問いの省略時はジャンルの問い（スカッと等）、無ければ共通の問い
            r = JG.compare(_read_in_project(args.slug, args.a), _read_in_project(args.slug, args.b), question=q, slug=args.slug)
            JG.log_run(args.slug, "compare", a=args.a, b=args.b, winner=r["winner"])
            ja = {"A": "A の勝ち", "B": "B の勝ち", "draw": "引き分け（2 回の判定が割れた）", "invalid": "無効（理由が長さ・詳しさだけ）"}[r["winner"]]
            print(f"判定: {ja}")
            for rd in r["rounds"]:
                print(f"- 提示順 {rd['order']}：{rd['winner'] or '?'}　" + "／".join(rd["reasons"][:3]))
            if r.get("note"):
                print("注: " + r["note"])
            return 0
        if args.cmd == "understand":
            from . import judge as JG, assist as AS
            _set_mode(args)
            pj = P.load(args.slug)
            eps = pj.get("episodes") or []
            ep = next((e for e in eps if e.get("id") == args.ep), None) if args.ep else (eps[0] if eps else None)
            if not ep or not any(sc.get("lines") for sc in ep.get("scenes") or []):
                raise SystemExit("脚本の行がある話が見つかりません")
            fails = JG.understand_fail_streak(args.slug, ep["id"])         # 続けて不合格の回数（直近 1 時間。言い回しだけ直してかけ直し続けると、AI の利用料がかさむ）
            if fails >= JG.UNDERSTAND_MAX_FAILS:
                print(f"話が伝わるかのテストが {fails} 回続けて不合格のため、これ以上かけ直しません。直すのをやめ、返事を「済み」の 1 行にして止まってください（サーバーが使う人に知らせます）")
                return 1
            print("画面に映るものだけを見せて、話が伝わるか試しています（1〜2 分）", flush=True)
            try:
                r = JG.understand_ep(pj, ep)                                   # 全自動の関門と同じ関数
            except AS.LimitError as e:
                print(str(e)); return 1
            print(r["text"])
            fails = 0 if r["pass"] else fails + 1
            if not r["pass"]:
                print("\n直し方：伝わっていない所は、人物に気持ち・願い・理由を口で説明させて埋めない。前の場面の仕込み・動作・物・相手の反応で伝わるようにする（脚本共通カードの【分かりやすさ】【セリフ】）。前提や決め手が成り立たないときは、言い回しでなく出来事を直す")
            if fails >= JG.UNDERSTAND_REBUILD:
                print(f"\n※ {fails} 回続けて不合格です。セリフの言い回しやト書きの足し引きでは直りません。指摘された前提・動機・決め手を、話の骨から作り直してください"
                      "（出来事を入れ替える・人物の立場や関係を変える・決め手を別のものにする）。" + (f"あと {JG.UNDERSTAND_MAX_FAILS - fails} 回不合格なら止まります。" if fails < JG.UNDERSTAND_MAX_FAILS else "これ以上はかけ直せません。「済み」と返して止まってください。"))
            return 0
        if args.cmd == "outline-check":
            from . import judge as JG, assist as AS, rulepack as RP
            _set_mode(args)
            pj = P.load(args.slug)
            eps = pj.get("episodes") or []
            ep = next((e for e in eps if e.get("id") == args.ep), None) if args.ep else (eps[0] if eps else None)
            if not ep or not (ep.get("outline_ja") or "").strip():
                print("大筋がありません。先に episodes[].outline_ja に大筋を書いてください"); return 2
            fails = JG.fail_streak(args.slug, "outline", ep["id"])
            if fails >= JG.OUTLINE_MAX_FAILS:
                print(f"大筋の確かめが {fails} 回続けて不合格のため、これ以上かけ直しません。返事を「済み」の 1 行にして止まってください（サーバーが使う人に知らせます）")
                return 1
            outline = (f"（全 {len(eps)} 話のうち第 {ep.get('n')} 話）\n" if len(eps) > 1 else "") + ep["outline_ja"].strip()
            print("セリフを書く前の大筋を確かめています（1 分ほど）", flush=True)
            try:
                r = JG.outline_check(outline, RP.build2(pj, "script"), slug=args.slug)   # 書く AI と同じカードで見る（基準はカードにだけ置く）
            except AS.LimitError as e:
                print(str(e)); return 1
            JG.log_run(args.slug, "outline", ep=ep["id"], sig=JG.outline_sig(pj, ep["id"]), **{"pass": r["pass"]})
            print(r["text"])
            fails = 0 if r["pass"] else fails + 1
            if r["pass"]:
                print("\n合格です。セリフはこの大筋に沿って書いてください（大筋を変えたら、もう一度 outline-check）")
            elif fails >= JG.OUTLINE_REBUILD:
                print(f"\n※ {fails} 回続けて不合格です。言い回しを変えるのでなく、出来事・動機・決め手・結末のどれかを根本から作り直してください。" + (f"あと {JG.OUTLINE_MAX_FAILS - fails} 回不合格なら止まります。" if fails < JG.OUTLINE_MAX_FAILS else "これ以上はかけ直せません。「済み」と返して止まってください。"))
            return 0
        if args.cmd == "pick-outline":
            from . import judge as JG, assist as AS, rulepack as RP
            _set_mode(args)
            pj = P.load(args.slug)
            eps = pj.get("episodes") or []
            ep = next((e for e in eps if e.get("id") == args.ep), None) if args.ep else (eps[0] if eps else None)
            if not ep:
                print("話がありません"); return 2
            files = JG.outline_files(args.slug, ep["id"], pj)
            have = [(f, f.read_text(encoding="utf-8").strip()) for f in files if f.exists() and f.read_text(encoding="utf-8").strip()]
            if len(have) < len(files):
                print("大筋の案が足りません。先に " + "・".join(f"drafts/{f.name}" for f in files) + " に、筋の違う案を 1 つずつ書いてください"); return 2
            last_rej = [x for x in JG.runs(args.slug) if x.get("kind") == "pick_rejected" and x.get("ep") == ep["id"]]
            sigs = [hashlib.sha1(t.encode("utf-8")).hexdigest()[:12] for _, t in have]
            labs = [f.stem.rsplit("_", 1)[-1].upper() for f, _ in have]
            lr = last_rej[-1] if last_rej else None
            bi = labs.index(lr["best"]) if lr and lr.get("best") in labs else None
            if bi is not None and sigs[bi] in (lr.get("sigs") or []):   # 止めたあと、穴のあった案を直していない
                print(f"前に止めたときから、穴のあった案 {labs[bi]}（drafts/{have[bi][0].name}）を直していません。挙がった穴を埋めて書き直してから、もう一度 pick-outline を実行してください")
                return 3
            others_same = bi is not None and all(sg in (lr.get("sigs") or []) for k, sg in enumerate(sigs) if k != bi)
            try:
                if others_same:                                         # ほかの案は前の比べ合いで負けたまま。直した案の穴だけを確かめる（比べ直しと 2 案の書き直しは時間と判定の回数の無駄）
                    print(f"直した案 {labs[bi]} の穴を確かめています（1 分ほど）", flush=True)
                    r = {"best": bi, "scores": lr.get("scores") or [0] * len(have), "detail": lr.get("detail") or [], "holes": JG.outline_holes(JG.episode_part(have[bi][1]), slug=args.slug)}
                else:
                    print(f"大筋 {len(have)} 案に点を付けています（1〜2 分）", flush=True)
                    r = JG.pick_outline([t for _, t in have], genres=RP.genres_of(pj), slug=args.slug, minutes=None if P.length_free(pj) else RP.minutes_of(pj))
            except AS.LimitError as e:
                print(str(e)); return 1
            best = JG.episode_part(have[r["best"]][1])                    # outline_ja に入れるのは人物の芯とその話の大筋（全体の構成は episodes に書く）
            holes = r.get("holes") or []
            rejected = sum(1 for x in JG.runs(args.slug) if x.get("kind") == "pick_rejected" and x.get("ep") == ep["id"])
            if holes and rejected < PICK_REJECT_MAX:                    # 選んだ案に穴：入れずに書き直させる（そもそも穴のある大筋を出さないため）
                JG.log_run(args.slug, "pick_rejected", ep=ep["id"], best=labs[r["best"]], holes=holes, sigs=sigs, scores=r["scores"], detail=r["detail"])   # 点は、直した案だけを確かめるときに使い回す
                print(f"一番良かった案 {labs[r['best']]} にも、見る人が「なぜ？」と思う穴がありました：")
                for h in holes:
                    print(f"- {h}")
                left = PICK_REJECT_MAX - rejected - 1
                print(f"\nこの大筋はまだ使いません。案 {labs[r['best']]}（drafts/{have[r['best']][0].name}）だけを、挙がった穴を埋めて書き直して（穴を埋めるためなら決め手を変えてもよい。ほかの案は直さない）、"
                      "必ずもう一度 pick-outline を実行してから小説を書いてください（ほかの案が前のままなら比べ直さず、直した案の穴だけを確かめます）。形勢を変える行動には、その人がその時点で知っていることと立場から出る理由を書く。大筋の段の数は 1 話の分数のカードの数のまま変えない。まず挙がった穴が本当に穴かを大筋で確かめ、理由がもう書いてあれば直さない。直すときは足さずに置き換える：穴のある行動か決め手を、説明の要らない別の行動か、前の段に置いた仕込みに替える（理由の文やセリフを足して埋めない。1 段の書き方はカードのまま）。"
                      + (f"（このあと止められるのは残り {left} 回）" if left > 0 else "（次の pick-outline では、穴が残っても一番ましな案を選び、穴を添えて小説に進みます）"))
                return 3
            def put(p):
                e2 = next(x for x in p["episodes"] if x["id"] == ep["id"])
                e2["outline_ja"] = best
            P.update_fresh(args.slug, put)
            if ep["id"] == eps[0].get("id"):                            # 最初の話：選ばれた案のくじを作品の世界と話の型にする（案ごとに別のくじ）
                RP.adopt_option(args.slug, labs[r["best"]].lower())
            JG.log_run(args.slug, "pick", ep=ep["id"], best=labs[r["best"]], scores=dict(zip(labs, r["scores"])), detail=[{k: v for k, v in d.items() if k != "raw"} for d in r["detail"]])
            for l, d in zip(labs, r["detail"]):
                bad = [k for k, v in d["flags"].items() if v]
                print(f"- 案 {l}：{d['total']} 点（" + "・".join(f"{k} {v}" for k, v in d["points"].items()) + "）" + (f"　欠格：{'・'.join(bad)}" if bad else ""))
                for k, why in d["reasons"].items():
                    if why:
                        print(f"    {k}：{why}")
            if holes:                                                   # 書き直しの上限まで穴が残った：一番ましな案で進め、穴を小説で解消させる
                print(f"\n案 {labs[r['best']]} を選び、episodes[].outline_ja に入れました。書き直しても穴が残ったので、小説では、この大筋の決め手と結末はそのままにして、次の穴を、その人がその時点で知っていることと理由が通る出来事に変えて埋めてください：\n"
                      + "\n".join(f"- {h}" for h in holes) + f"\n\n{best}")
            else:
                print(f"\n案 {labs[r['best']]} を選び、episodes[].outline_ja に入れました。脚本はこの大筋に沿って書いてください：\n{best}")
            if ep["id"] == eps[0].get("id") and JG.SERIES_HEAD_RE.search(have[r["best"]][1]):   # シリーズ：選ばれた案の構成を episodes へ
                print(f"\n全体の構成は、案 {labs[r['best']]}（drafts/{have[r['best']][0].name}）の「## 全体の構成」のとおりに episodes を頼まれた話数ちょうど書いてください（summary_ja は構成のあらすじのまま。twist も書く）")
            return 0
        if args.cmd == "collect-aozora":
            from . import collect as COL
            if args.dry:
                print(f"候補 {len(COL.candidates(COL.load_index(), args.origin, args.kana)):,} 作品"); return 0
            if args.retriage:
                from . import db as DB, library as LIB
                rows = DB.q("SELECT id, title, author, text, status, skip_reason FROM stories WHERE source LIKE 'aozora:%' AND (triage IS NULL OR (status='candidate' AND triage NOT LIKE '%\"recommend\"%'))")
                for r in rows:
                    t = COL.triage(r["title"], r["author"], r["text"], slug=r["id"])
                    LIB.set_triage(r["id"], COL.triage_record(t), t["intro_ja"], t["intro_zh"], fit_note=(t["note"] if t["pass"] else t["reason"]))
                    new = r["status"]
                    if r["status"] == "candidate" and not t["pass"]:      # 候補にあるのに見送りの判定：理由と食い違うので「使わない」へ（人が下げた・加えた物語は変えない）
                        new = "skipped"
                        LIB.set_status(r["id"], new)
                    print(f"{r['title']}：{t['fit']}/8 {'推す' if t['pass'] else '見送り'}（状態 {r['status']} → {new}）")
                return 0
            r = COL.collect(args.user, n=args.n, origin=args.origin, kana=args.kana, min_chars=args.min_chars, max_chars=args.max_chars)
            print(f"入れた {len(r['added'])} 本・見送り {len(r['skipped'])} 本（{r['looked']} 作品を見ました）")
            return 0
        if args.cmd == "novel-check":
            from . import judge as JG, assist as AS
            _set_mode(args)
            pj = P.load(args.slug)
            eps = pj.get("episodes") or []
            ep = next((e for e in eps if e.get("id") == args.ep), None) if args.ep else (eps[0] if eps else None)
            if not ep:
                print("話がありません"); return 2
            nv, sc = JG.novel_file(args.slug, ep["id"]), JG.scenes_file(args.slug, ep["id"])
            if not (nv.exists() and nv.read_text(encoding="utf-8").strip() and sc.exists() and sc.read_text(encoding="utf-8").strip()):
                print(f"小説（drafts/{nv.name}）と組み直した形（drafts/{sc.name}）の両方を先に書いてください"); return 2
            fails = JG.fail_streak(args.slug, "novel_check", ep["id"])
            if fails >= JG.NOVEL_MAX_FAILS:
                print(f"抜けの点検が {fails} 回続けて不合格のため、これ以上かけ直しません。返事を「済み」の 1 行にして止まってください（サーバーが使う人に知らせます）"); return 1
            from . import gates as GT
            g = GT.check(pj, ep, sc.read_text(encoding="utf-8"))           # 先にプログラムだけの硬い点検（AI を呼ばない）
            if not g["pass"]:
                JG.log_run(args.slug, "novel_check", ep=ep["id"], sig=JG.pair_sig(args.slug, ep["id"]), **{"pass": False}, gaps=g["items"], gate=True)
                print("硬い点検で不合格（プログラムの点検。AI の点検はまだしていません）：\n" + "\n".join("- " + x for x in g["items"]))
                print("\nどれも組み直した形（drafts/" + sc.name + "）を直してから、もう一度 novel-check")
                return 0
            print("小説と組み直した形を照らし合わせています（1〜2 分）", flush=True)
            try:
                last = next((x for x in reversed(JG.runs(args.slug)) if x.get("kind") == "novel_check" and x.get("ep") == ep["id"] and not x.get("gate")), None)
                r = JG.novel_check(nv.read_text(encoding="utf-8"), sc.read_text(encoding="utf-8"), slug=args.slug,
                                   prev_gaps=(last.get("gaps") if last and not last.get("pass") else None),   # かけ直しは前回の抜けが直ったかを確かめる
                                   plan=(P.original_plan_section(args.slug, ep.get("n"), around=0) or None) if P.is_original(pj) else None)   # 原作の作品：この話の地図も照らす
            except AS.LimitError as e:
                print(str(e)); return 1
            JG.log_run(args.slug, "novel_check", ep=ep["id"], sig=JG.pair_sig(args.slug, ep["id"]), **{"pass": r["pass"]}, gaps=r["gaps"])
            if r["pass"]:
                print("抜けはありません。次は python -m motto_studio novel-split " + args.slug + " --ep " + ep["id"])
            else:
                print("組み直した形で観客に伝わらないこと（小説にはある）：\n" + "\n".join("- " + g for g in r["gaps"]))
                print("\nどれも、組み直した形のセリフか画（映る動き・物）に入れてから、もう一度 novel-check")
            return 0
        if args.cmd == "measure":
            from . import measure as ME, scoring as SC
            r = ME.ensure(args.slug, args.ep, limit=10_000, report=print)
            if r.get("skipped"):
                print("測るサービスが設定されていません（管理画面の「基盤」→ モデルの供給元 → 測るサービス）"); return 2
            for e in r["errors"]:
                print("測れませんでした：" + e)
            pj = P.load(args.slug)
            for ep in pj.get("episodes") or []:
                if args.ep and ep["id"] != args.ep:
                    continue
                v = SC.video_part(pj, ep["id"])
                print(f"第 {ep['n']} 話：測った {v['measure']['measured']} / {v['measure']['beats']} ビート・口の合い方の平均 {v['measure']['lipsync']}")
                for w in v["weak"]:
                    if w.get("metrics"):
                        print(f"  ビート {w['n']}：{w['reason']}")
                for x in v["voice_off"]:
                    print(f"  ビート {x['n']}：{x['reason']}")
            return 1 if r["errors"] else 0
        if args.cmd == "adapt-check":
            from . import outline as OL
            o = OL.load(args.slug)
            if o is None:
                print(f"大綱 {OL.OUTLINE_FILE} がありません（JSON として読めません）"); return 1
            fails = OL.check(o, P.original_text(args.slug))
            for x in fails:
                print("✗ " + x)
            d = OL.decisions(o)
            print(f"{'問題 0（合格）' if not fails else f'問題 {len(fails)}'}：全 {d['eps']} 話・大きな見せ場は第 {'・'.join(map(str, d['major'])) or '—'} 話・削った線 {len(d['cut'])}・合わせた人物 {len(d['merge'])}")
            return 1 if fails else 0
        if args.cmd == "original-range":
            pj = P.load(args.slug)
            if not P.is_original(pj):
                print("原作から作る作品ではありません"); return 2
            if any(c.get("episode") == args.ep for c in pj.get("cuts") or []):
                print("この話はもうビートがあります（制作段階）。範囲を取り直すことはできません"); return 2
            try:
                r = P.original_range(args.slug, args.ep, args.start, args.end)
            except ValueError as e:
                print(str(e)); return 1
            print(f"原作の {r['chars']:,} 字を drafts/novel_{args.ep}.md にしました（一字も変えていません）。")
            if r["skipped"]:
                print(f"注意：前の話の終わりとこの範囲の間に、原作の {len(r['skipped']):,} 字が入っていません（冒頭：{r['skipped'][:40]}）。"
                      + ("改編の大綱で削った線ならこのままでよい。そうでなければ範囲を取り直してください" if P.is_adapted(pj) else "題名や章の番号でなければ、範囲を取り直してください"))
            return 0
        if args.cmd == "novel-split":
            from . import judge as JG, novel as NV
            pj = P.load(args.slug)
            eps = pj.get("episodes") or []
            ep = next((e for e in eps if e.get("id") == args.ep), None) if args.ep else (eps[0] if eps else None)
            if not ep:
                print("話がありません"); return 2
            if any(c.get("episode") == ep["id"] for c in pj.get("cuts") or []):
                print("この話はもうビートがあります（制作段階）。小説から作り直すことはできません"); return 2
            f = JG.scenes_file(args.slug, ep["id"])
            text = f.read_text(encoding="utf-8") if f.exists() else ""
            if not text.strip():
                print(f"組み直した形がありません。先に drafts/{f.name} に書いてください"); return 2
            scenes, errors = NV.split(pj, text, ep.get("n"))
            if errors:
                print("組み直した形を場面に分けられませんでした（書き込んでいません）。組み直した形か assets の名前を直して、もう一度 novel-split：")
                print("\n".join("- " + e for e in errors)); return 1
            sig = NV.novel_sig(text)
            def put(p):
                e2 = next(x for x in p["episodes"] if x["id"] == ep["id"])
                e2["scenes"] = scenes
                e2["novel_sig"] = sig
            P.update_fresh(args.slug, put)
            n_line = sum(1 for sc in scenes for l in sc["lines"] if l["kind"] == "line")
            n_act = sum(1 for sc in scenes for l in sc["lines"] if l["kind"] == "action")
            print(f"{len(scenes)} 場面・セリフ {n_line} 行・ト書き {n_act} 行にしました（言葉は組み直した形のまま）。次は validate")
            pj2 = P.load(args.slug)
            over = P.divide_need(pj2, next(x for x in pj2["episodes"] if x["id"] == ep["id"]))   # 原作の作品：組んだ場面が長ければ、ここで話を割る
            if over:
                print("\n" + NV.divide_text(pj2, ep, *over))
            short = None if over else P.merge_need(pj2, next(x for x in pj2["episodes"] if x["id"] == ep["id"]))   # 短ければ、次の話と合わせるかを決める
            if short:
                print("\n" + NV.merge_text(pj2, ep, *short))
            return 0
        if args.cmd == "original-merge":
            from . import novel as NV
            try:
                if args.keep:
                    NV.keep_short(args.slug, args.ep, args.keep)
                    print("この話は次の話と合わせずに進めます。"); return 0
                if not args.file:
                    print("--file に合わせた話の題と地図の JSON、または --keep に合わせない理由を指定してください"); return 2
                f = P.PROJECTS_DIR / args.slug / args.file
                if not f.exists():
                    print(f"{args.file} がありません"); return 2
                try:
                    spec = json.loads(f.read_text(encoding="utf-8"))
                except ValueError as e:
                    print(f"{args.file} が JSON として読めません：{e}"); return 1
                r = NV.merge(args.slug, args.ep, spec)
            except ValueError as e:
                print(str(e)); return 1
            pj = P.load(args.slug)
            print(f"{P.ep_name(pj, r['n'])}に次の話を合わせました（原作の範囲を広げ、後ろの話の番号と地図も合わせました）。ここで終えてください（合わせた話は、場面を組む所からもう一度頼まれます）")
            return 0
        if args.cmd == "original-divide":
            from . import novel as NV
            try:
                if args.keep:
                    NV.keep_whole(args.slug, args.ep, args.keep)
                    print("この話は割らずに進めます。"); return 0
                if not args.file:
                    print("--file に割り方の JSON、または --keep に割らない理由を指定してください"); return 2
                f = P.PROJECTS_DIR / args.slug / args.file
                if not f.exists():
                    print(f"{args.file} がありません"); return 2
                try:
                    spec = json.loads(f.read_text(encoding="utf-8"))
                except ValueError as e:
                    print(f"{args.file} が JSON として読めません：{e}"); return 1
                made = NV.divide(args.slug, args.ep, spec)
            except ValueError as e:
                print(str(e)); return 1
            pj = P.load(args.slug)
            print(f"{len(made)} 話に割りました（場面とセリフは一字も変えていません）：" + "・".join(f"{P.ep_name(pj, m['n'])} 約 {m['seconds']:.0f} 秒" for m in made))
            print("後ろの話の番号と地図（drafts/original_plan.md）も合わせました。ここで終えてください（割った話の制作の準備は、話ごとに頼まれます）")
            return 0
        if args.cmd == "same-story":
            from . import judge as JG, assist as AS
            _set_mode(args)
            pj = P.load(args.slug)
            print("この作品の筋を、過去の作品と比べています（1〜2 分）", flush=True)
            try:
                r = JG.same_story(pj, slug=args.slug)
            except AS.LimitError as e:
                print(str(e)); return 1
            JG.log_run(args.slug, "same_story", sig=r["sig"], same=r["same"], hits=[[s2, c] for s2, _, c in r["hits"]])
            print(r["text"])
            return 0
        if args.cmd == "digest":
            from . import judge as JG, assist as AS
            _set_mode(args)
            if not args.all and not args.slug:
                print("作品の ID か --all を指定してください"); return 2
            names = sorted(f.parent.name for f in P.PROJECTS_DIR.glob("*/project.json") if not f.parent.name.startswith("_")) if args.all else [args.slug]
            need = []
            for n in names:
                try:
                    q = P.load(n)
                except Exception:
                    continue
                has = (q.get("logline_ja") or q.get("synopsis_ja") or "").strip() or any(P.script_text_ja(q, e).strip() for e in (q.get("episodes") or [])[:1])
                if has and (args.force or not JG.digest_fresh(q)):
                    need.append(q)
            if args.limit:
                need = need[:args.limit]
            if not need:
                print("作り直す要約はありません（どれも今の本文から作ったもの）"); return 0
            print(f"{len(need)} 本の骨の要約を作ります（AI に {-(-len(need) // JG.DIGEST_BATCH)} 回聞きます）", flush=True)
            try:
                got = JG.make_digests(need, slug=None if args.all else args.slug)
            except AS.LimitError as e:
                print(str(e)); return 1
            for n, d in got.items():
                JG.save_digest(n, d)
            if not args.all and args.slug in got:
                print(got[args.slug]["text"]); print("要素：" + got[args.slug]["elements"])
            else:
                print(f"{len(got)} 本の要約を残しました" + (f"（読めなかった作品 {len(need) - len(got)} 本）" if len(got) < len(need) else ""))
            return 0
        if args.cmd in ("ideas", "novelty"):
            from . import judge as JG, assist as AS
            _set_mode(args)
            try:
                if args.cmd == "ideas":
                    pj = P.load(args.slug)
                    print("骨の違う 5 案を出させています（1〜2 分）", flush=True)
                    r = JG.ideas(pj, slug=args.slug)
                    d = P.PROJECTS_DIR / args.slug / "drafts"
                    d.mkdir(parents=True, exist_ok=True)
                    (d / "ideas.md").write_text(r["text"] + "\n", encoding="utf-8")
                    JG.log_run(args.slug, "ideas", n=len(r["items"]), probs=[x["p"] for x in r["items"]], dropped=sum(1 for x in r["items"] if x.get("drop")))
                else:
                    print("独自さの批評役 3 人と編集長に聞いています（2〜3 分）", flush=True)
                    r = JG.novelty(_read_in_project(args.slug, args.file), slug=args.slug)
                    JG.log_run(args.slug, "novelty", file=args.file, pick=r["pick"])
            except AS.LimitError as e:
                print(str(e)); return 1
            print(r["text"])
            return 0
        if args.cmd in ("critique", "predict", "roles"):
            from . import judge as JG, assist as AS
            _set_mode(args)
            try:
                if args.cmd == "critique":
                    focus = [x.strip() for x in args.focus.split(",") if x.strip()] if args.focus else None
                    genres = [args.genre] if getattr(args, "genre", None) else _genres(args.slug)
                    table = JG.all_roles(genres)
                    if focus and any(f not in table for f in focus):
                        raise SystemExit("--focus の名前が違います（" + ",".join(table) + "）")
                    text = _judge_text(args)[0]
                    if not args.json:
                        print(f"批評役 {len(focus or table)} 人に聞いています（数分かかります）", flush=True)
                    r = JG.critique(text, focus=focus, parallel=not args.serial, slug=args.slug, genres=genres)
                    JG.log_run(args.slug, "critique", ep=(None if args.file else (args.ep or _first_ep_id(args.slug))), file=args.file, focus=focus or list(table))
                elif args.cmd == "roles":
                    v = float(str(args.upto).rstrip("%"))
                    ratio = min(0.6, max(0.1, v / 100 if v > 1 else v))
                    pj = P.load(args.slug)
                    eps = pj.get("episodes") or []
                    ep = next((e for e in eps if e.get("id") == args.ep), None) if args.ep else (eps[0] if eps else None)
                    if not ep:
                        raise SystemExit(f"話が見つかりません: {args.ep or '（話がありません）'}")
                    first, truth = P.viewer_text_ja(pj, ep, ratio)              # 名前・続柄・ト書きの説明を隠した「視聴者が受け取る情報」だけ
                    if not args.json:
                        print(f"冒頭 {round(ratio * 100)}% だけを見せて、{len(truth)} 人の立場が伝わるか試しています（1〜2 分）", flush=True)
                    r = JG.roles_test(first, truth, slug=args.slug, premise=(pj.get("logline_ja") or "").strip() or None)
                    JG.log_run(args.slug, "roles", ep=ep["id"], misses=len(r.get("misses") or []))
                else:
                    v = float(str(args.upto).rstrip("%"))
                    ratio = min(0.8, max(0.2, v / 100 if v > 1 else v))           # 「50%」「50」「0.5」のどれでも
                    _, first, rest = _judge_text(args, ratio)
                    if not args.json:
                        print(f"前半 {round(ratio * 100)}% だけを見せて結末を予想させています（1〜2 分）", flush=True)
                    r = JG.predict(first, rest, slug=args.slug)
                    JG.log_run(args.slug, "predict", ep=(None if args.file else (args.ep or _first_ep_id(args.slug))), file=args.file, hits=r.get("hits"))
            except AS.LimitError as e:
                print(str(e)); return 1
            print(json.dumps(r, ensure_ascii=False, indent=2) if args.json else r["text"])
            return 0
        if args.cmd == "review-stats":
            from . import review as RV
            print(RV.reason_stats(args.slug or None, since=args.since)["text"])
            return 0
        if args.cmd == "keyframe":
            from . import prompts as PR, openai_image as OI
            pj = P.load(args.slug)
            c = P.get_cut(pj, args.cut)
            if args.off or args.on:
                P.update_fresh(args.slug, lambda p2: P.get_cut(p2, args.cut).update(keyframe_on=bool(args.on)))
                print(f"ビート {args.cut} の最初の 1 コマを{'使う' if args.on else '使わない'}にしました"); return 0
            prompt, refs = PR.keyframe_prompt(pj, c)
            print(prompt); print("参照:", [str(r) for r in refs])
            if args.show:
                return 0
            dest = P.paths(pj)["boards"]
            if not OI.image_ok():
                sys.exit("画像を作る OpenAI 互換のアカウントがありません（管理画面の「AI」で登録し、「基盤」で画像の作り先に選ぶ）")
            outs, _usd = OI.generate_image(OI.engine_model(), prompt, refs, dest / "_tmp", aspect=P.aspect_of(pj), report=_report)
            k = len([x for x in dest.glob(f"key_{P.cut_file_stem(c)}_*.png")]) + 1
            final = dest / f"key_{P.cut_file_stem(c)}_{k}.png"
            import shutil; shutil.move(str(outs[0]), final)
            rel = str(final.relative_to(P.PROJECTS_DIR / args.slug))
            P.update_fresh(args.slug, lambda p2: P.get_cut(p2, args.cut).update(keyframe={"path": rel, "at": P.now_iso(), "prompt": prompt}, keyframe_on=True))
            print(f"作りました: projects/{args.slug}/{rel}（このビートの参照の先頭に入ります。使わないときは --off）")
            return 0
        if args.cmd == "check-script":
            pj = P.load(args.slug)
            print(P.check_script(pj, args.ep)["text"])
            return 0
        if args.cmd == "check-episode":
            from . import review as RV
            pj = P.load(args.slug)
            ep_id = args.ep or ((pj.get("episodes") or [{}])[0].get("id"))
            r = RV.through_sheets(pj, ep_id)
            print(r["text"])
            print(f"\n報告: projects/{args.slug}/{r['report']}")
            for sp in r["sheets"]:
                print(f"コマ並べ: projects/{args.slug}/{sp}")
            return 0
        if args.cmd == "seconds":
            pj = P.load(args.slug)
            if P.is_flow2(pj):                                          # 読み（speech）の無いセリフは漢字の字数で数えてしまい、秒が短くなる（セリフの秒が足りないと、声が途中で切れる）
                _no = [l for e in pj.get("episodes", []) if not args.ep or e["id"] == args.ep for sc in e.get("scenes", []) for l in sc.get("lines", [])
                       if l.get("kind") == "line" and l.get("char") != "テロップ" and (l.get("text") or "").strip() and not (l.get("speech") or "").strip()]
                if _no:
                    raise SystemExit(f"セリフ {len(_no)} 行に読み（speech）がありません（例「{(_no[0].get('text') or '')[:14]}」）。秒は読みの長さで数えるので、先に line-set で読みを入れてから seconds を実行してください")
            done, total = P.fill_line_seconds(pj, ep_id=args.ep, force=args.force)
            for ep in pj.get("episodes", []):
                if args.ep and ep["id"] != args.ep:
                    continue
                P.sync_cuts_from_scenes(pj, ep["id"])
                print(f"第 {ep.get('n')} 話:")
                print(P.beat_sheet_ja(pj, ep, with_lines=False))          # ビートごとの秒数・無言・直す所（1 周で直せるように）
            P.save(pj)
            print(f"行 {done}/{total} に秒数を{'上書き' if args.force else '補い'}、ビートの秒数を更新しました")
            return 0
        if args.cmd in ("script", "breaks"):
            pj = P.load(args.slug)
            eps = pj.get("episodes") or []
            ep = next((e for e in eps if e.get("id") == args.ep), None) if args.ep else (eps[0] if eps else None)
            if not ep:
                raise SystemExit(f"話が見つかりません: {args.ep or '（話がありません）'}")
            if args.cmd == "breaks":
                at = [int(x) for x in re.split(r"[,\s]+", args.at.strip()) if x]
                try:
                    P.set_shot_breaks(pj, ep["id"], args.scene, at)
                except ValueError as e:
                    raise SystemExit(str(e))
                P.save(pj)
                print(f"{args.scene} の区切りを {at} にしました（`seconds --force` でビートの秒数を更新してください）")
            print(P.beat_sheet_ja(pj, ep, with_lines=not getattr(args, "no_lines", False) and args.cmd == "script"))
            return 0
        if args.cmd == "efficiency":                                     # 画面の「作業の効率」と同じ関数
            from . import efficiency as EF
            s = EF.summary()
            if args.json:
                print(json.dumps(s, ensure_ascii=False, indent=1, default=list))
                return 0
            t = s["totals"]
            print(f"作品 {t['projects']}・完成 {t['done']}/{t['beats']} ビート（{t['finished_sec'] / 60:.1f} 分）・動画 {t['videos']} 本（作り直しの倍率 {t['rework']}）・"
                  f"依頼 {t['assists']}・手作業 {t['manual']}・作業 {t['work_min'] / 60:.1f} 時間・${t['usd']}・完成 1 分あたり {t['min_per_finished_min']} 分")
            for r in s["projects"]:
                if "error" in r:
                    print(f"  {r['slug']}：読めません（{r['error']}）")
                    continue
                print(f"  {r['title'][:20]:<20} {r['studio']:<5} 完成 {r['done']}/{r['beats']}・{r['finished_sec']:.0f} 秒・動画 {r['videos']}（×{r['rework']}）・依頼 {r['assists']}・作業 {r['work_min']:.0f} 分")
            return 0
        if args.cmd == "split-scenes":                                   # 画面の「場面ごとにシーンに分ける」と同じ関数
            k = P.update_fresh(args.slug, lambda pj: P.split_scenes_to_episodes(pj, args.ep))
            pj = P.load(args.slug)
            print(f"{len(pj['episodes'])} 個に分けました：" + "、".join(f"{P.ep_name(pj, e['n'])}「{e.get('title_ja') or ''}」（ビート {sum(c.get('episode') == e['id'] for c in pj['cuts'])}）" for e in pj["episodes"]))
            return 0
        if args.cmd == "sync-cuts":
            pj = P.load(args.slug)
            for ep in pj.get("episodes", []):
                if args.ep and ep["id"] != args.ep:
                    continue
                if P.is_short(pj) and P.is_flow2(pj) and not any(c.get("episode") == ep["id"] for c in pj.get("cuts") or []):
                    from . import judge as JG
                    need = JG.compose_need(pj, ep["id"])               # 小説から組んだ場面が、抜けの点検に合格して一覧になっていなければビートを作らない
                    if need:
                        print(f"第 {ep.get('n')} 話: まだビートを作れません。先に次を済ませてください：\n" + JG.evidence_text(pj, ep["id"], need))
                        if args.ep:
                            return 1
                        continue                                          # 話を指定しないときは、作れない話を飛ばしてほかの話を更新し、最後に保存する（途中の話で止まると保存されず、ほかの話のビートのセリフが古いまま残るため）
                    over = P.divide_need(pj, ep)                       # 原作の作品：組んだ場面が長いままビートを作らない（先に話を割る）
                    if over:
                        from . import novel as NV
                        print(f"第 {ep.get('n')} 話: まだビートを作れません。\n" + NV.divide_text(pj, ep, *over))
                        if args.ep:
                            return 1
                        continue
                    short = P.merge_need(pj, ep)                       # 短い話は、次の話と合わせるかを決めてからビートを作る
                    if short:
                        from . import novel as NV
                        print(f"第 {ep.get('n')} 話: まだビートを作れません。\n" + NV.merge_text(pj, ep, *short))
                        if args.ep:
                            return 1
                        continue
                made, updated, dropped = P.sync_cuts_from_scenes(pj, ep["id"])
                print(f"第 {ep.get('n')} 話: ビート {made} 作成・{updated} 更新・{dropped} 削除")
            P.save(pj)
            return 0
        if args.cmd == "import-asset":
            from . import images as _im
            a = _im.import_from_project(P.load(args.slug), args.src, args.id, args.new_id, into=args.into)
            if args.into:
                keep = "名前・役どころ・性格・声" if a.get("role_ja") is not None or "personality_ja" in a else "名前"
                print(f"@{a['id']}（{a.get('name_ja','')}）に見た目を当てました：画像 {len(a.get('images', []))} 枚、別の外見 {len(a.get('looks', []) or [])} 件。{keep}はそのままです")
            else:
                print(f"取り込みました: @{a['id']}（{a.get('name_ja','')}、画像 {len(a.get('images', []))} 枚、別の外見 {len(a.get('looks', []) or [])} 件）。役どころ・性格は空なので今の物語に合わせて書いてください")
            return 0
        if args.cmd == "validate":
            return cmd_validate(args.slug)
        if args.cmd == "cost":
            return cmd_cost(args.slug)
        if args.cmd == "review":
            return cmd_review(args.slug)
        _set_mode(args)
        if args.cmd in ("shots", "fix-cut"):                            # ビートの一部だけを直す（部分差し替え。画面の API と同じ関数）
            return cmd_fix_cut(args)
        if args.cmd == "assets":
            from . import images
            pj = P.load(args.slug)
            images.generate_missing(pj, ids=args.id, force=args.force, report=_report)
            return 0
        if args.cmd == "edit":
            from . import images
            pj = P.load(args.slug)
            found = P.find_asset(pj, args.id)
            if not found:
                raise KeyError(f"素材 '{args.id}' がありません")
            images.edit_asset(pj, found[0], found[1]["id"], args.instruction, args.base, report=_report)
            return 0
        if args.cmd == "angle":
            from . import images
            pj = P.load(args.slug)
            found = P.find_asset(pj, args.id)
            if not found:
                raise KeyError(f"素材 '{args.id}' がありません")
            images.angle_asset(pj, found[0], found[1]["id"], args.angle_en, args.base, report=_report)
            return 0
        if args.cmd == "boards":
            from . import images
            pj = P.load(args.slug)
            images.make_boards(pj, cuts=args.cut, force=args.force, report=_report)
            return 0
        if args.cmd == "video":
            from . import video
            pj = P.load(args.slug)
            return video.generate(pj, cuts=args.cut, model_key=args.model, force=args.force, yes=args.yes, report=_report)
        if args.cmd == "all":
            from . import images, video
            pj = P.load(args.slug)
            images.generate_missing(pj, report=_report)
            images.make_boards(pj, report=_report)
            rc = video.generate(pj, yes=args.yes, force=args.force, report=_report)
            if rc:
                return rc
            return 0
    except (FileNotFoundError, FileExistsError, ValueError, KeyError, RuntimeError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
