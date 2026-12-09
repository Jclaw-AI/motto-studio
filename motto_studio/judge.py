"""別の目で比べる・批評する・結末を予想させる。会話の履歴を持たない新しい AI の呼び出しに聞く。
・compare：2 つの案（大筋・脚本の前後）を「初見の視聴者として最後まで見るのはどちらか」で選ぶ。
  根拠：点数の採点は不安定（ルーブリックを逆にしても判定が 17〜32% しか変わらない）、対比較は人同士の一致が高い（RankME NAACL 2018）、
  位置バイアスは順序を入れ替えて 2 回聞けば打ち消せる、長い方を好む偏り（人より 17 ポイント）は理由の点検で弾く、自分の出力を好む偏りは別セッションで薄める（LitBench・PFN の日本語検証）、
  指示だけの判定役は創作で人との一致が 54〜73% と低い（WritingPreferenceBench 2025・LitBench 2025）。筋・展開を論じた理由だけが正しい判定とつながる（LitBench）ので、理由は筋・展開で書かせる。
・critique（批評の会議）：観点を分けた批評役を別々に呼び、まとめ役が直すと一番効く 1〜3 点を選ぶ（CritiCS EMNLP 2024：面白さ 58→85%）。
  追従（良く書けていると言いがち。Sharma 2023）を避けるため、良い点は求めず欠点を必ず 3 つ、本文の行の引用つきで出させ、引用が本文にあるかを機械で照合する。
・predict（結末の予想テスト）：前半だけを見せて結末を 5 案予想させ、別の呼び出しで後半と照らす。3 案以上当たれば予測可能（Fong 2024・Fair Play 2025）。
道具は使わせない（1 回の呼び出しだけ）。mock（アシストが mock か MOTTO_ASSIST_MODE=mock）では AI を呼ばず形式どおりの疑似の答えを返す。"""
import hashlib
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

from . import assist as A
from . import project as P

JUDGE_SYSTEM = "あなたは縦型ショートドラマの脚本を読む審査員です。道具は使えません。質問に、指定された形式だけで日本語で答えてください。"   # 判定役の短い指示書（会話用の長い指示書は渡さない）
QUESTION = ("あなたは初めて見る視聴者です。次の 2 つの案のうち、先が気になって最後まで見てしまい、結末が予想できず、振り返ると納得でき、人と人の関係が動いて心が動くのはどちらですか。"
            "主人公が自分では動かず誰かに片づけてもらう案は選ばない。")   # 面白さだけで選ぶ。理由の無い行動・偶然・うっかりは選んだあとの穴の確かめ（HOLE_QUESTION）が見る（穴の無さで選んでいて、120 話中 116 話で理由を一番書き込んだ a 案が勝った）。驚く結末＝予想しにくく後から納得できる（Bissell 2025 WNU）、関係が動機と事件を決める（紅果創作者大会 2025-11）
FORMAT = ("あなたは、主題の展開・感情の動き・人物らしさを見る目の肥えた視聴者でもあります。必ずこの形式だけで答えてください（他の文は書かない。理由を先に書き、最後に勝ちを書く）：\n"
          "理由1: （その案の行を「」で引用して一言）\n理由2: （同上）\n理由3: （同上）\n勝ち: A または B または 引き分け\n"
          "注意：理由は筋・展開・人物の行動について書く（文体・言い回しは理由にしない）。長い・詳しい・描写が豊か・文章が滑らか、という理由は使わない。面白さ（先が気になる・結末が予想できない・振り返ると納得できる・気持ちが動く・人物が生きている）だけで決める。")
HOLE_QUESTION = ("あなたは普段テレビドラマを見ている一般の視聴者です。次の大筋を読み、普通のテレビドラマでも『さすがにおかしい』『そんなに都合よく？』と言われる所だけを挙げてください。"
                 "普通のドラマで視聴者がそのまま受け入れる程度の省略・偶然・都合は穴にしない。見るのは 2 つだけ："
                 "人物が、その時点で知っていることと立場からは取らないはずの行動を、理由の書かれないまま取っている所／逆転や決め手が、人物の判断や前に置いた仕込みではなく、偶然や相手役のうっかりだけで成り立っている所。"
                 "大筋に理由が書かれていて納得できるもの、短い大筋で書ききれていないだけの細部、好み・面白さ・書き方は挙げない。強く引っかかるものから 2 つまで。")   # 比べて選ぶだけでは、3 案とも穴があると穴のある案が選ばれた。選んだ案に穴があれば止めて書き直させる。基準は普通のテレビドラマ（それより厳しいと、理由の書かれた行まで穴にして止め続けた）
HOLE_FORMAT = "必ずこの形式だけで答えてください（他の文は書かない）：\n穴: （大筋の行を「」で引用）— （何がおかしいか一言）\n（穴は 1 行に 1 つ、2 つまで。無ければ「穴: なし」の 1 行だけ）"
LENGTH_BIAS_RE = re.compile(r"長い|詳しい|描写が豊か|情報量|丁寧に書かれ")
GENRE_QUESTION = {                                                    # ジャンルごとの比べ合いの問い（「最後まで見るか」だけ聞いていて、スカッと系なのに和解で終わる脚本が勝っていた）
    "スカッと": "あなたはスカッとする話を見に来た視聴者です。次の 2 つの案のうち、相手役が人前で負けて、罰（失うもの＝信用・担当・取引・立場・面目）から逃れられないと画で分かり、罰する側にも納得できる理由があって、胸がすくのはどちらですか。結末が途中で読めてしまう案、主人公が自分では動かず誰かに片づけてもらう案は選ばない。主人公が謝ったり頼んだりして下手に出る案、相手役と和解・反省で終わる案、相手役が「静かに帰る」だけで罰の無い案、決め手が専門的で画で分からない案は、スカッとしないので選ばない。",
}
GENRE_ROLES = {                                                       # ジャンルがあるときだけ足す批評役
    "スカッと": {"スカッと": "あなたはスカッとする話を見に来た視聴者です。見るのは次の 4 つだけ：賭け金（相手役が奪おうとしているものが大きいか。車の修理の責任やお茶 1 杯では足りない）・決め手（相手役が得意の絶頂で嘲笑した直後に、画で分かる単純な決め手＝本人の言葉が返る・本人が書いた物・全員が見た事実・第三者の一言、が出ているか。専門知識でしか分からない決め手は不可）・相手役の崩れ（言い訳 → 言葉に詰まる → 「負けた」と分かった顔が 2 秒以上あり、周りが失笑・沈黙・向き直る画があるか）・末路（相手役が失うもの＝信用・担当・取引・立場・面目から逃れられないと、画で分かるか。罰する側に「それは罰するよね」と思える理由があるか（悪役と同じ得をする人が急に裁く、は不可）。「静かに帰る」だけ・後日談で語る・和解・反省・主人公が謝る／頼む／教える、は不合格）。"},
}


def all_roles(genres=None):
    """批評役の一覧：共通の役＋ジャンルの役"""
    out = dict(CRITIC_ROLES)
    k = genre_key(genres)
    if k:
        out.update(GENRE_ROLES[k])
    return out


def genre_key(genres):
    """作品のジャンル一覧から、問いや役を変えるジャンルの鍵（無ければ None）"""
    for g in genres or []:
        for k in GENRE_QUESTION:
            if k in str(g):
                return k
    return None

CRITIC_ROLES = {                                                      # 批評役（観点を分ける。各役は自分の観点だけを見る）
    "構成": "あなたは構成の批評家です。見るのは次の 3 つだけ：因果（出来事が「だから／しかし」でつながるか。「そして」の羅列になっていないか）・反転の必然（反転に前の仕込みがあるか。都合のよい偶然で救っていないか）・結末（予想どおりでないか。冒頭の問いに応えているか。規模だけ大きくして人物を置き去りにしていないか。主人公の行動が結末を作っているか、それとも第三者の到着や発表で片づいているか）。",
    "人物": "あなたは人物の批評家です。見るのは次の 3 つだけ：主人公が早いうちに好かれる行動を取るか（説明でなく行動で）・圧力の下で選択をしているか（受け身で流されていないか。現れて消えるだけの人物がいないか）・話者名を隠しても誰の行か分かるか（口癖・語尾・敬語・戦術が分かれているか）。",
    "セリフ": "あなたはセリフの批評家です。見るのは次の 3 つだけ：言ってしまう行（気持ちや主題をそのまま口に出す）・観客に知らせるためだけの説明（「ご存じのとおり」型、二人が第三者の噂をするだけ）・決まり文句や AI らしい言い回し（安全すぎる・きれいすぎる・誰でも言える）。",
    "リズム": "あなたは縦型ショートドラマの編集者です。見るのは次の 3 つだけ：30 秒ごとの波（変化・反転・新しい問いが無い区間が長くないか。我慢が続きすぎていないか）・同じ調子の連続（会話だけの場面、説明だけの場面、同じ感情の場面が続いていないか）・山場の置き場所（一番大きな出来事が終わり近くにあるか。早く出し切って後が長くないか）。",
    "入りと引き": "あなたは縦型ショートドラマの編集者で、最初の 5 秒と最後の 5 秒だけを見ます。見るのは次の 3 つだけ：入り（最初の画と最初の一言で何が気になるか。説明や雰囲気から入っていないか。すでに衝突が起きているか）・引き（答えの 1 秒前で切れているか。答えや反応を見せきって閉じていないか。最後のセリフを主人公が言っていないか。見た人が思わずコメントで一言言いたくなる所（理不尽への怒り・突っ込み・選びたくなる問い・言いたくなる予想）で終わっているか）・対（最後の画が最初の画の反転になっているか）。",   # 短劇は入りと引きで決まるので、ここだけを見る役を分けた。「一言言いたくなるか」も見る（縦型動画の分析でコメントが最も強い信号）
    "ことば": "あなたは日本語のセリフの校正者です。見るのは次の 3 つだけ：声に出して不自然な行（書き言葉・硬い・人が実際にそう言わない）・意味が一度で取れない行（何を指すか分からない・主語が抜けて誰のことか分からない・言い回しが遠回しや言葉足らず・一般の人に通じない業界の言葉や略し方）・言葉のゆれ（同じ人物の中で方言と標準語、敬体と常体が理由なく混ざる）。直し方は「こう言う」と実際の言い方を書く。",   # セリフの日本語がおかしい・結びつかないのを見る
    "つじつま": "あなたは脚本のつじつまを確かめる係です。まず本文の出来事を起きた順に並べ、そのうえで次の 3 つだけを見ます：前提（話を成り立たせている設定が現実にありうるか。人物の経歴や関係と、場で起きることが食い違っていないか。観客が初めて聞く事実・関係・取引が、説明も仕込みもなく出てこないか。後半で初めて出る設定に話が頼っていないか）・知っていること（各人物が、その場で見聞きしたこととほかで知りえたことだけで話し、動いているか。その場にいる人がいつからいて、何を見聞きしていたか）・行動の理由（各人物がその立場と利害から、なぜその言動を取るのか。話の都合で動かされていないか。言ったことと後の言動が食い違っていないか）。",   # 書き手の自己点検ではつじつまの穴を見逃すので、別の役で見る
    "視聴者": "あなたは日本の一般の視聴者（40〜50 代も含む）です。見るのは次の 3 つだけ：論理の穴（なぜその人はもっと簡単な手を取らないのか・なぜ今なのか）・不快（陰惨・説教くさい・後付けの重い設定・ただ嫌なだけの人物）・気持ちよさの中身（スカッと・切なさ・笑いが、言葉だけでなく出来事として本当に起きているか。決着を説明のセリフで済ませていないか。山場のあとが長く続いていないか）。",
}
CRITIC_FORMAT = ("必ずこの形式だけで答えてください（他の文は書かない。良い点は書かない。褒めない）：\n"
                 "欠点1: 「本文の行をそのまま引用」— 何が弱いか（一言）— 直し方（一言）\n欠点2: （同上）\n欠点3: （同上）\n"
                 "注意：欠点は必ず 3 つ。引用は本文にある文字列をそのまま（作らない・要約しない・言い換えない）。長い・短い・詳しいは理由にしない。")
CONSISTENCY_FORMAT = ("必ずこの形式だけで答えてください（他の文は書かない。良い点は書かない。褒めない）：\n"
                      "欠点1: 「本文の行をそのまま引用」— 何が食い違うか（一言）— 直し方（一言）\n欠点2: （同上）\n（見つかった穴の数だけ続ける。最大 9）\n"
                      "注意：数をそろえない。穴は見つかっただけ全部挙げる。1 つも無ければ「穴なし」とだけ書く。引用は本文にある文字列をそのまま（作らない・要約しない・言い換えない）。")
ROLE_FORMAT = {"つじつま": CONSISTENCY_FORMAT}                          # 数をそろえる 3 つの形式では穴を取りこぼした（5 つのうち 3 つを取りこぼした）
SUMMARY_FORMAT = ("あなたはまとめ役の脚本家です。次の批評（観点ごと）をすべて読み、直すと物語が一番面白くなる点を 1〜3 つ選んでください。同じ根の指摘は 1 つにまとめる。"
                  "新しい欠点は足さない（出された欠点から選ぶ）。褒めない。\n必ずこの形式だけで答えてください：\n"
                  "直し1: （何をどう直すか。1〜2 文）\n根拠1: （どの観点のどの欠点か。なぜ効くか）\n直し2: …\n根拠2: …\n直し3: …\n根拠3: …")
PREDICT_Q = "あなたは初めて見る視聴者です。次は脚本の前半だけです。この話の結末（最後に誰がどうなるか）を、互いに筋の違う 5 案で予想してください。"
PREDICT_FORMAT = "必ずこの形式だけで答えてください（他の文は書かない）：\n予想1: （40 字以内）\n予想2: （40 字以内）\n予想3: （40 字以内）\n予想4: （40 字以内）\n予想5: （40 字以内）"
PREDICT_JUDGE_FORMAT = ("次の 5 つの予想のうち、後半の本文の結末と肝心な所（誰が・何をして・どうなる）が同じものに ○、違えば × を付けてください。似ているだけなら ×。\n"
                        "必ずこの形式だけで答えてください：\n判定1: ○ または × — 後半の決め手の行を「」で引用\n判定2: …\n判定3: …\n判定4: …\n判定5: …")
ROLES_Q = "あなたは初めて見る視聴者です。次は脚本の冒頭だけです（画面に映るものと聞こえるセリフしか知りません。あらすじや人物の説明は見ていません）。**セリフではっきり言われたことだけ**を根拠に（推測・常識からの補いは禁止。言われていなければ「分からない」）、①この場は何か（どこで・何の場か・この場面は何が起きた後か）②登場人物それぞれが誰の何か（続柄・肩書・関係・今の状況）を、1 行ずつ書いてください。各行に根拠のセリフを「」でそのまま引用すること。"
ROLES_FORMAT = "必ずこの形式だけで答えてください（他の文は書かない）：\n前提: （この場は何か。40 字以内。言われていなければ「分からない」）— 根拠「セリフをそのまま引用」\n人物名: （立場。40 字以内。言われていなければ「分からない」）— 根拠「セリフをそのまま引用」\n（人物の数だけ繰り返す）"
ROLES_JUDGE_FORMAT = ("次の「視聴者の理解」と「正解」を人物ごとに照らし、視聴者が立場（誰の何・関係・状況）を正しくつかめていれば ○、間違いか「分からない」なら × を付けてください。\n"
                      "必ずこの形式だけで答えてください：\n人物名: ○ または × — 一言（何が伝わっていないか）\n（人物の数だけ繰り返す）")
PREDICTABLE_HITS = 3                                                  # 当たりがこの数以上なら「予測可能」


def _is_mock():
    return A.MODE == "mock" or os.environ.get("MOTTO_ASSIST_MODE") == "mock"


def _mock_answer(text):
    """試験用の疑似の答え（形式だけ本物と同じ）。本文の「…」を拾って引用に使う。MOTTO_JUDGE_MOCK_FAIL=役名 でその役だけ失敗、.mock_assist_limit で上限を再現"""
    if text.endswith(WATCH_END):                                        # 視聴の点（工場の採点）：疑似は 4 点
        return "理由: （疑似）最後まで見られる\n点: 4"
    if "改編する価値があるかを見ます" in text:                            # 改編の簡易審査（collect.triage）：疑似は全部はい。本文に「見送り」があれば 1 と 5 をいいえ
        no = "見送り" in text
        return "\n".join(f"{i}: {'いいえ｜（疑似）独白が中心' if (no and i in (1, 5)) else 'はい｜（疑似）鍵をめぐる対立'}" for i in range(1, 9)) + (
            "\nジャンル: 謎解き\n判定: 推す\n総評: （疑似）秘密が明かされる場面が見どころ"
            "\nあらすじ: （疑似）鍵を拾った男が秘密を知り、最後に打ち明ける。")
    fake = P.PROJECTS_DIR / ".mock_assist_limit"
    if fake.exists():
        raise A._hit_limit(fake.read_text(encoding="utf-8").strip() or "AI usage limit reached")
    fail = os.environ.get("MOTTO_JUDGE_MOCK_FAIL")
    if fail and text.startswith(CRITIC_ROLES.get(fail, "\0")):
        raise RuntimeError(f"（疑似）{fail} の批評役が失敗しました")
    body = text.split("【本文】", 1)[-1]
    quotes = re.findall(r"「([^「」\n]{2,40})」", body) or ["（引用できる行がありません）"]
    if text.endswith(UNDERSTAND_FORMAT):
        return "筋: （疑似）\n人物: （疑似）\n決め手: （疑似）\n分からなかった所: なし"
    if text.startswith(UNDERSTAND_JUDGE[:10]):                          # 話が伝わるかの判定：MOTTO_JUDGE_MOCK_FAIL=understand で不合格（関門で止まる経路の試験）
        if fail == "understand":
            return "合否: 不合格\n直す所: （疑似）主人公が何をしたいのか分からない\n気になる所: なし"
        return "合否: 合格\n直す所: なし\n気になる所: なし"
    if text.endswith(NOVEL_CHECK_FORMAT):                               # 抜けの点検：疑似は抜けなし
        return "抜け: なし"
    if text.endswith(HOLE_FORMAT):                                      # 選んだ大筋の穴：疑似は MOTTO_JUDGE_MOCK_HOLE があれば 1 つ
        return f"穴: 「{quotes[0]}」— （疑似）話の都合" if os.environ.get("MOTTO_JUDGE_MOCK_HOLE") else "穴: なし"
    if text.endswith(OUTLINE_FORMAT):                                   # 大筋の確かめ：疑似は合格
        return "合否: 合格\n直す所: なし\n気になる所: なし"
    if text.endswith(DIGEST_FORMAT):                                    # 骨の要約：作品の数だけ
        n = len(re.findall(r"^【作品\d+】", text, re.M))
        return "\n".join(f"作品{i}:\n骨: （疑似）主人公が相手役に理不尽な目に遭い、決め手で形勢を変える {i}。\n要素: 主人公の立場＝（疑似）／相手役＝（疑似）／決め手＝（疑似）／結末の向き＝（疑似）" for i in range(1, n + 1))
    if text.endswith(SIMILAR_FORMAT):                                   # 過去の作品との照合：過去があれば案 2 を同じ話（5）、案 3 を際どい（4）にする
        n = len(re.findall(r"^案\d+：", text, re.M))
        has = "\n過去1：" in text
        return "\n".join(f"案{i}: " + ("過去1（確信度 5）" if has and i == 2 else "過去1（確信度 4）" if has and i == 3 else "なし") for i in range(1, n + 1))
    if text.endswith(IDEAS_FORMAT):
        return "\n".join(f"案{i}（確率 0.0{i}）：（疑似）骨 {i}\n  試す→潰される：（疑似）\n  転換点：挫折 70 秒・山場 100 秒\n  観客が先に知ること：（疑似）\n  結末：（疑似）" for i in range(1, 6))
    if text.endswith(NOVELTY_FORMAT):
        return f"ありがちな所: 「{quotes[0]}」— （疑似）よく見る型\n別の手: （疑似）別の手"
    if text.startswith(NOVELTY_EDITOR[:10]):
        return "理由: （疑似）先が読めない\n選ぶ: 構成"
    if text.endswith(CONSISTENCY_FORMAT):                               # つじつまの係（欠点の数をそろえない形式）
        return f"欠点1: 「{quotes[0]}」— （疑似）知りえないことを知っている — 前に見聞きする行を足す"
    if text.endswith(SCORE_END):                                        # 大筋の点数：観点は 3 点、本文に「仕込み」とあれば納得を 4 点（疑似で差を付ける）
        keys = re.findall(r"^(\S+)の理由: ", text, re.M)
        flags = re.findall(r"^(\S+): はい または いいえ", text, re.M)
        sc = {k: (4 if k == "納得" and "仕込み" in text.split("【案】", 1)[-1].split("必ずこの形式", 1)[0] else 3) for k in keys}
        return "\n".join(f"{k}の理由: 「{quotes[0]}」（疑似）\n{k}: {v}" for k, v in sc.items()) + "\n" + "\n".join(f"{f}: いいえ" for f in flags)
    if text.endswith(FORMAT):                                           # compare（比べる案の本文に何が書いてあっても、形式の文で見分ける）
        return "理由1: （疑似）「A の行」が先を気にさせる\n理由2: （疑似）\n理由3: （疑似）\n勝ち: A"
    if text.startswith(SUMMARY_FORMAT[:10]):
        return "直し1: （疑似）反転の前に仕込みを 1 つ置く\n根拠1: 構成の欠点 1\n直し2: （疑似）気持ちを言う行を動作に替える\n根拠2: セリフの欠点 1"
    if text.startswith(PREDICT_Q[:10]):
        return "\n".join(f"予想{i}: （疑似）結末の案 {i}" for i in range(1, 6))
    if text.startswith(ROLES_Q[:10]):
        labs = list(dict.fromkeys(re.findall(r"(人物\d+（[^）]*）)", body)))[:5]
        return "前提: （疑似）分からない\n" + ("\n".join(f"{n}: （疑似）{'ここの人' if i == 0 else '分からない'}" + (f"— 根拠「{quotes[0]}」" if i == 0 else "") for i, n in enumerate(labs)) or "人物: （疑似）分からない")
    if text.endswith(ROLES_JUDGE_FORMAT):
        names = re.findall(r"^([^:：\n]{1,12})[:：]", text.split("【正解】", 1)[-1], re.M)
        return "\n".join(f"{n}: {'○' if i == 0 else '×'} — （疑似）" for i, n in enumerate(names[:5])) or "人物: × — （疑似）"
    if text.endswith(PREDICT_JUDGE_FORMAT):
        return "\n".join(f"判定{i}: {'○' if i == 1 else '×'} — 「{quotes[0]}」" for i in range(1, 6))
    if text.endswith(CRITIC_FORMAT):
        return "\n".join(f"欠点{i}: 「{quotes[(i - 1) % len(quotes)]}」— （疑似）弱い所 {i} — （疑似）直し方 {i}" for i in range(1, 4))
    return "理由1: （疑似）「A の行」が先を気にさせる\n理由2: （疑似）\n理由3: （疑似）\n勝ち: A"


def judge_model():
    """判定役のモデル（設定表 ai.judge.model。空ならアシストの会話と同じ＝書き手と同じモデル）"""
    from . import config as C
    return C.get("ai.judge.model") or A.cfg("FIXED_MODEL")




def _ask(text, timeout=600, kind="judge", slug=None, model=None):
    """履歴の無い AI に 1 回だけ聞いて答えの文を返す。v2：送り先・モデルはタスク judge.<kind> のルート（管理画面の「AI」）で決まる。
    既定は OpenAI 互換の API（既定の送り先は APIRouter）。model は互換のため受け取るだけ"""
    if _is_mock():
        return _mock_answer(text)
    from . import llm as L
    task = "judge" if kind in (None, "judge") else f"judge.{kind}"
    if task not in L.TASKS:
        task = "judge"
    res = L.complete(task, text, system=JUDGE_SYSTEM, slug=slug, timeout=timeout)
    return res.text


def _parse(txt):
    m = re.search(r"勝ち\s*[:：]\s*(A|B|引き分け)", txt)
    win = m.group(1) if m else None
    reasons = re.findall(r"理由\d\s*[:：]\s*(.+)", txt)
    return win, reasons


def compare(a_text, b_text, question=None, label_a="A", label_b="B", slug=None):
    """順序を入れ替えて 2 回聞く。両方で同じ側が勝てば決着、割れれば引き分け。理由が長さの話だけなら無効。返り値 {winner: 'A'|'B'|'draw'|'invalid', rounds:[…]}"""
    q = question or QUESTION
    def one(first, second, f_lab, s_lab):
        txt = _ask(f"{q}\n\n【案 {f_lab}】\n{first}\n\n【案 {s_lab}】\n{second}\n\n{FORMAT}", slug=slug)
        win, reasons = _parse(txt)
        return {"order": f"{f_lab}→{s_lab}", "winner": win, "reasons": reasons, "raw": txt[:800]}
    r1 = one(a_text, b_text, "A", "B")
    r2 = one(b_text, a_text, "B", "A")                                   # 提示順を入れ替える（位置バイアス）
    w1, w2 = r1["winner"], r2["winner"]
    reasons = r1["reasons"] + r2["reasons"]
    if reasons and all(LENGTH_BIAS_RE.search(x) for x in reasons):
        return {"winner": "invalid", "rounds": [r1, r2], "note": "理由が長さ・詳しさだけなので無効"}
    if w1 and w1 == w2 and w1 in ("A", "B"):
        _log_reasons(slug, q, w1, reasons)
        return {"winner": w1, "rounds": [r1, r2]}
    return {"winner": "draw", "rounds": [r1, r2], "note": "2 回の判定が割れた（または引き分け）"}


def log_run(slug, kind, **detail):
    """別の目の手順（compare・critique・predict・roles）を走らせた記録を作品のフォルダに残す（projects/<slug>/review/judge.jsonl）。
    サーバーはこの記録を見て、手順を飛ばした脚本で全自動を始めない（記録で確かめないと、手順が飛ばされても気づけない）"""
    if not slug:
        return
    try:
        d = P.PROJECTS_DIR / slug / "review"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "judge.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": time.time(), "kind": kind, **detail}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def runs(slug):
    """作品の手順の記録 [{at, kind, …}]"""
    p = P.PROJECTS_DIR / slug / "review" / "judge.jsonl"
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


STEP_NAMES = {"understand": "話が伝わるかのテスト（understand --ep）", "understand_fail": "話が伝わるかのテストに合格（不合格だった所を本文で直してからもう一度 understand。同じ本文のままかけ直しても合格にならない）",
              "predict_fail": "結末の予想テストで読まれない（直してもう一度 predict）", "ideas": "確率つきの案出し（ideas）", "novelty": "独自さの批評役（novelty --file）", "outlines": "大筋 3 案（drafts/outline_a.md・_b.md・_c.md）", "compare": "大筋の比べ合い（compare を 2 回以上）",
              "critique": "批評の会議（critique --ep）", "consistency": "つじつまの係（critique --ep … --focus つじつま）",
              "predict": "結末の予想テスト（predict --ep）", "roles": "立場の伝達テスト（roles --ep）",
              "outline": "大筋の確かめ（outline-check）", "outline_fail": "大筋を作り直して確かめに合格する（outline-check）",
              "pick": "大筋の案（最初の話 6・第 2 話以降 3）から一番面白い案を選ぶ（pick-outline）", "novel": "選んだ大筋を小説にする", "scenes": "小説から場面を組む", "novel_check": "小説と組み直した形の抜けの点検（novel-check）",
              "novel_check_fail": "抜けを組み直した形に入れて、点検に合格する（novel-check）", "split": "組み直した形を場面とセリフの一覧にする（novel-split）",
              "same_story": "過去の作品と同じ話でないかの確かめ（same-story）", "same_story_fail": "過去の作品と違う話にする（骨を変えて書き直してから same-story をもう一度）"}


def script_sig(pj, ep_id):
    """話 ep_id の、視聴者に見える本文（セリフと動き）の指紋。話が伝わるかのテストの結果を、どの版の脚本に対するものか見分ける"""
    ep = next((e for e in pj.get("episodes") or [] if e.get("id") == ep_id), None)
    if not ep:
        return None
    return hashlib.sha1(P.viewer_text_ja(pj, ep, 1.0)[0].encode("utf-8")).hexdigest()[:16]


def _understand_need(pj, ep_id, und):
    """話が伝わるかのテストで足りないもの。指紋のある記録は、今の脚本に対する結果だけを見る：
    今の脚本で一度でも不合格なら、合格が出ても「直してからかけ直す」（同じ脚本をかけ直して合格を引くのを防ぐ）"""
    if not und:
        return ["understand"]
    if not any(r.get("sig") for r in und):                              # 指紋の無い古い記録は最後の結果で見る
        return [] if und[-1].get("pass") else ["understand_fail"]
    cur = [r for r in und if r.get("sig") == script_sig(pj, ep_id)]
    if not cur:
        return ["understand"]                                           # 今の脚本ではまだテストしていない（合格のあとに本文を直した）
    if any(not r.get("pass") for r in cur):
        return ["understand_fail"]
    return []


UNDERSTAND_REBUILD = 3                                                 # 話が伝わるかのテストが続けてこの回数不合格なら、話の骨から作り直すよう言う
UNDERSTAND_MAX_FAILS = 8                                               # 続けてこの回数不合格なら、テストを受け付けずに止める（直近 1 時間。利用枠を使い続けないため）


def understand_fail_streak(slug, ep_id, window=3600):
    """話 ep_id の、話が伝わるかのテストが直近 window 秒で続けて不合格になった回数（合格が出たら 0 から）"""
    return fail_streak(slug, "understand", ep_id, window)


FINISH_FACTOR = 1.05                                                   # ビートの予定秒 → 完成の動画の長さ（つなぎ目の字幕カードなど。実測）
KANA_FACTOR = 1.35                                                     # 脚本の文（漢字まじり）で数えた秒 → 制作の準備で読み（ひらがな）にしてから数えた秒の比（試験 4 本で 1.3〜1.4 倍）


def script_length(pj, ep_id):
    """話の脚本の見込みの長さ（秒。行の文字数と動作から。読み・秒が書かれていても、脚本の文だけで数える）"""
    ep = next((e for e in pj.get("episodes") or [] if e.get("id") == ep_id), None)
    if not ep:
        return 0.0
    return round(KANA_FACTOR * sum(P.estimate_line_seconds({k: l.get(k) for k in ("kind", "char", "text")}) for sc in ep.get("scenes") or [] for l in sc.get("lines") or []), 1)


PICK_KEYS = "abc"                                                     # 大筋の案の数（第 2 話以降：3 案。構成が決まっているので幅が狭い）
FIRST_PICK_KEYS = "abcdef"                                            # 最初の話の案の数（6 案。3 案では似た形が偶然そろうことがあった）


def pick_keys(pj, ep_id):
    """話 ep_id の大筋の案の記号：最初の話は 6 案（a〜f）、第 2 話以降は 3 案（a〜c）"""
    eps = pj.get("episodes") or []
    return FIRST_PICK_KEYS if eps and ep_id == eps[0].get("id") else PICK_KEYS


def outline_files(slug, ep_id, pj=None):
    """話 ep_id の大筋の案のファイル（drafts/outline_<話>_a.md …）"""
    d = P.PROJECTS_DIR / slug / "drafts"
    return [d / f"outline_{ep_id}_{k}.md" for k in pick_keys(pj or P.load(slug), ep_id)]


SERIES_HEAD_RE = re.compile(r"^##\s*全体の構成\s*$", re.M)


def episode_part(text):
    """案から全体の構成の節（「## 全体の構成」から次の「## 」の前まで）を外した、人物の芯とその話の大筋（episodes[].outline_ja と穴の確かめに使う）"""
    m = SERIES_HEAD_RE.search(text)
    if not m:
        return text
    n = re.search(r"^##\s", text[m.end():], re.M)
    return (text[:m.start()] + (text[m.end() + n.start():] if n else "")).strip()


def _bare_outline(text):
    """比べ合いに渡す大筋：見出し（「大筋 A」の印）と各段の「理由：…」を外し、出来事だけで比べる。穴の確かめには全文を渡す
    （理由を書き込んだ a 案が 120 話中 116 話で勝った。自己評価の書き込みで判定役がだまされる＝Liu ら 2026、書式と長さの違いで約 35% が入れ替わる＝Pairwise or Pointwise 2025）"""
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    return re.sub(r"\s*理由[：:][^\n]*", "", "\n".join(lines)).strip()


SCORE_HEAD = ("あなたは初めて見る視聴者です。次の案（人物の芯・全体の構成があればそれも・その話の大筋）を読み、観点ごとに、まず案の行を「」で引用して理由を一言書き、そのあと 0〜5 の点を付けてください。全体の構成があるときは、全話を通して見る。"
              "点は下の段の説明に一番近いものを選ぶ。3 が普通のテレビドラマの出来。理由は筋・展開・人物の行動について書き、文体・長さ・詳しさは点にしない。")
SCORE_CRITERIA = {                                                    # 大筋の点数の観点と段ごとの説明（1 案 1 回の点数は、2 案の比べ合いより入れ替わりが少ない＝Pairwise or Pointwise 2025（35% 対 9%）。段ごとに説明を付けると人の採点に近づく＝Prometheus（Kim ら 2024）。0〜5 が人と一番近く 0〜10 が一番遠い＝arXiv 2601.03444。理由を先に書いてから点＝G-Eval）
    "心": ("人と人の関係が動いて心が動く", "0＝人の関係が出てこず出来事だけ／1＝関係はあるが最後まで変わらない／2＝関係は動くが、セリフの説明で済ませている／3＝普通のドラマ並みに、関係の変化で気持ちが動く／4＝主人公と大事な人の関係が、主人公の選択で大きく動く／5＝関係の動きが結末の意味を変え、見終わっても気持ちが残る"),
    "予想": ("結末が予想できない", "0＝最初の段で決め手も結末も分かる／1＝半分まで読めば分かる／2＝決め手は読めるが、結末の形が少し意外／3＝普通のドラマ並み（結末の向きは読めても、決め手は読めない）／4＝決め手も結末の形も、その直前まで読めない／5＝予想と違う所に着き、しかもその手がかりが前の段に置いてある"),
    "納得": ("振り返ると納得できる", "0＝決め手や大事な行動に理由が無い、偶然やうっかりで決まる／1＝大事な所が話の都合で進む／2＝小さな都合がいくつかある／3＝普通のドラマ並みにつじつまが合う／4＝決め手が前の段の仕込みと人物の判断から出る／5＝振り返ると、前の段の何気ない出来事が決め手につながっている"),
    "先": ("先が気になって最後まで見てしまう", "0＝気になる問いが無い／1＝問いはあるが、すぐ答えが分かる／2＝問いはあるが、途中で緩む段がある／3＝普通のドラマ並みに、段の終わりで次が気になる／4＝段ごとに問いが強まる／5＝最後の段まで、目が離せない問いが重なっていく"),
}
SCORE_GENRE = {                                                       # ジャンルの約束の観点（並べたとき一番先に見る）
    "スカッと": {"胸": ("胸がすく（相手役が人前で負け、罰から逃れられない）", "0＝相手役が負けない、和解・反省で終わる、主人公が謝る／頼む／1＝負けるが罰が無い、「静かに帰る」だけ／2＝罰が後日談やセリフだけで、画で分からない、または決め手が専門的で画で分からない／3＝人前で負けて、失うもの（信用・担当・取引・立場・面目）が画で分かる／4＝得意の絶頂から崩れ、罰する側にも納得できる理由がある／5＝そのうえ主人公の困りごとが解けて、胸がすく")},
}
SCORE_END = "（点の形式ここまで）"                                       # 疑似の答えで点数の問いを見分ける印
SCORE_PRIORITY = ["胸", "心", "予想", "納得", "先"]                     # 合計が同じとき、この順に観点の点で決める（呼び直さない。話としての深みを重んじて、心が動くを一番にする）


def _score_prompt(text, genres=None, minutes=None):
    crit = {**SCORE_GENRE.get(genre_key(genres), {}), **SCORE_CRITERIA}
    flags = {"自分で動かない": "主人公が自分では動かず、誰かに片づけてもらっている",
             "取って付けた": "人物や題材から出ていない期限・二択・証拠調べ・決まりの説明を足して、緊張や仕掛けを作っている"}   # 型の押し付け（drama-skills（zenstory-ai。MIT）の盲評の過学習の印 forced_deadline・forced_choice・forced_evidence_procedure・mechanical_rule_display。改編で出来事を足せるようにしたので、緊張のためだけの足しを点で止める）
    if minutes:                                                        # 1 話の長さで描き切れるかも見る（長さを見ずに選び、出来事の多い案が勝って 2 分の話が約 2 倍になった）
        flags["詰め込み"] = f"1 話はだいたい {minutes} 分。その長さで、出来事と人物の反応を丁寧に描き切れない量の出来事を詰めている（1 段に行動がいくつも入っている案を含む）"
    rub = "\n".join(f"【{k}】{name}\n{lv}" for k, (name, lv) in crit.items())
    fl = "\n".join(f"【{k}】{d}" for k, d in flags.items())
    fmt = "必ずこの形式だけで答えてください（他の文は書かない）：\n" + "\n".join(f"{k}の理由: （大筋の行を「」で引用して一言）\n{k}: （0〜5 の数字 1 つ）" for k in crit) \
          + "\n" + "\n".join(f"{k}: はい または いいえ" for k in flags)
    return f"{SCORE_HEAD}\n\n{rub}\n\n次は、はい／いいえで答える：\n{fl}\n\n【案】\n{text}\n\n{fmt}\n{SCORE_END}", list(crit), list(flags)


def score_outline(text, genres=None, slug=None, minutes=None):
    """大筋 1 案に 1 回だけ聞いて観点ごとの点を付ける。返り値 {points: {観点: 0〜5}, reasons: {観点: 理由}, flags: {名: True/False}, total}"""
    q, keys, flag_keys = _score_prompt(text, genres, minutes)
    txt = _ask(q, slug=slug)
    points, reasons, flags = {}, {}, {}
    for k in keys:
        m = re.search(rf"^\s*{k}\s*[:：]\s*([0-5])", txt, re.M)
        points[k] = int(m.group(1)) if m else 0                          # 読めない点は 0（形式を守らない答えを高く見ない）
        r = re.search(rf"^\s*{k}の理由\s*[:：]\s*(.+)", txt, re.M)
        reasons[k] = r.group(1).strip() if r else ""
    for k in flag_keys:
        m = re.search(rf"^\s*{k}\s*[:：]\s*(はい|いいえ)", txt, re.M)
        flags[k] = bool(m and m.group(1) == "はい")
    return {"points": points, "reasons": reasons, "flags": flags, "total": sum(points.values()), "raw": txt[:1500]}


SCORE_RUNS = 3                                                         # 工場の採点（物語・視聴）は 3 回聞いて平均する（1 回の点は ±1 ほど揺れる：write-screenplay-skill（egguy886。MIT）の新しい観客のテストの実測）


def _median_pick(rs, total):
    """平均にいちばん近い回（理由はその回のものを使う）"""
    return min(rs, key=lambda r: abs(r["total"] - total))


def score_outline_avg(text, genres=None, slug=None, minutes=None, runs=SCORE_RUNS):
    """score_outline を runs 回（並行）聞いて、観点ごとの点を平均する。欠格は過半数の回で「はい」のときだけ。理由は平均に近い回のもの。
    返り値は score_outline と同じ形（点は小数 1 桁）に runs・spread（合計の最大と最小の差）を足したもの"""
    runs = max(1, int(runs))
    if runs == 1:
        return dict(score_outline(text, genres=genres, slug=slug, minutes=minutes), runs=1, spread=0)
    with ThreadPoolExecutor(max_workers=runs) as ex:
        rs = list(ex.map(lambda _: score_outline(text, genres=genres, slug=slug, minutes=minutes), range(runs)))
    keys = list(rs[0]["points"])
    points = {k: round(sum(r["points"].get(k, 0) for r in rs) / runs, 1) for k in keys}
    flags = {k: sum(1 for r in rs if r["flags"].get(k)) * 2 > runs for k in rs[0]["flags"]}
    total = round(sum(points.values()), 1)
    near = _median_pick(rs, total)
    totals = [r["total"] for r in rs]
    return {"points": points, "reasons": near["reasons"], "flags": flags, "total": total, "raw": near["raw"],
            "runs": runs, "spread": max(totals) - min(totals), "totals": totals}


def pick_outline(texts, genres=None, slug=None, minutes=None):
    """大筋の案それぞれに 1 回ずつ点を付け（score_outline。並行）、合計が一番高い案を選ぶ。はい／いいえの欠格に当たった案は、当たらない案より下。
    合計が同じなら SCORE_PRIORITY の順に観点の点で決め、それでも同じなら番号の早い案（呼び直さない）。
    返り値 {best: 案の番号, scores: [合計…], detail: [score_outline の返り値…], holes}"""
    bare = [_bare_outline(t) for t in texts]
    with ThreadPoolExecutor(max_workers=len(bare)) as ex:
        detail = list(ex.map(lambda t: score_outline(t, genres=genres, slug=slug, minutes=minutes), bare))
    def rank(k):
        d = detail[k]
        return (not any(d["flags"].values()), d["total"], *[d["points"].get(c, -1) for c in SCORE_PRIORITY], -k)
    best = max(range(len(texts)), key=rank)
    return {"best": best, "scores": [d["total"] for d in detail], "detail": detail, "holes": outline_holes(episode_part(texts[best]), slug=slug)}


def outline_holes(text, slug=None):
    """選んだ大筋の穴（理由の無い行動・話の都合）。返り値 [「引用」— 何がおかしいか, …]（無ければ []）"""
    txt = _ask(f"{HOLE_QUESTION}\n\n【大筋】\n{text}\n\n{HOLE_FORMAT}", slug=slug)
    out = []
    for line in (txt or "").splitlines():
        m = re.match(r"\s*穴[:：]\s*(.+)", line)
        if m and not re.match(r"なし\s*$", m.group(1).strip()):
            out.append(m.group(1).strip())
    return out


def novel_file(slug, ep_id):
    """話 ep_id の小説（選んだ大筋を、背景・気持ち・理由まで地の文で書いた本当の小説）"""
    return P.PROJECTS_DIR / slug / "drafts" / f"novel_{ep_id}.md"


def scenes_file(slug, ep_id):
    """話 ep_id の組み直した形（小説を、セリフと画だけで伝わる場面に組み直したもの。novel-split が読む）"""
    return P.PROJECTS_DIR / slug / "drafts" / f"scenes_{ep_id}.md"


def _read(f):
    return f.read_text(encoding="utf-8") if f.exists() else ""


def pair_sig(slug, ep_id):
    """小説と組み直した形の組の指紋（抜けの点検が、どの版の組に対するものか見分ける）"""
    return hashlib.sha1((_read(novel_file(slug, ep_id)).strip() + "\0" + _read(scenes_file(slug, ep_id)).strip()).encode("utf-8")).hexdigest()[:16]


def compose_need(pj, ep_id):
    """制作段階の最初：小説から場面を組み（drafts/scenes_<話>.md）→ 抜けの点検に合格 → 場面の一覧（novel-split）まで済んだか。足りない手順の名前の一覧"""
    from . import novel as NV
    slug = pj["slug"]
    recs = [r for r in runs(slug) if r.get("kind") == "novel_check"]
    if not _read(novel_file(slug, ep_id)).strip():
        return ["novel"]
    sc = _read(scenes_file(slug, ep_id))
    if not sc.strip():
        return ["scenes"]
    cur = [r for r in recs if r.get("ep") == ep_id and r.get("sig") == pair_sig(slug, ep_id)]
    if not cur:
        return ["novel_check"]
    if not cur[-1].get("pass"):
        return ["novel_check_fail"]
    ep = next((e for e in pj.get("episodes") or [] if e.get("id") == ep_id), None) or {}
    if not (ep.get("scenes") and ep.get("novel_sig") == NV.novel_sig(sc)):
        return ["split"]
    return []


NOVEL_CHECK_Q = ("次は同じ話の【小説】と、それを動画用に組み直した【組み直した形】です。動画を見る人には、組み直した形のセリフと、地の文に書いた映るもの・聞こえる音しか届きません（地の文で物や人の呼び名に書いただけの持ち主・立場、場面をまたいで呼ばれ方の変わる人が同じ人であることは、画かセリフで示されていなければ届きません）。"
                 "小説で観客に伝わるはずのこと（人物の立場と関係・ここまでの経緯・それぞれの狙いと理由・形勢が変わる決め手とその意味・気持ちの変わり目・結末で何が変わったか）のうち、"
                 "組み直した形のセリフと画だけでは観客に分からないもののうち、話を追うのに欠かせないものだけを挙げてください。小説で気持ちの変わり目や人物の関係を見せているやり取り・反応・仕草（言葉や目で問われた・頼まれた人の受け止め、思いがけないことを聞いた人の反応を含む）と、人の出入りや居場所が変わる動き（無いと観客が誰がどこにいるかを見失うもの）と、話のきっかけの事件や要の出来事の大きさ・深刻さ（何が起き、周りがどうなったか）が、組み直した形で落ちたり小さくなったりしていれば挙げる（同じことの繰り返しは挙げない）。小説の心の中の説明は、セリフ・動き・表情・物で伝わっていれば足りています。小説がこの話でまだ明かしていないこと（正体・真相・人物のつながりなど）は、組み直した形でも明かさないのが正しいので、抜けとして挙げないでください。")   # 原作が隠していることは抜けに挙げない（原作どおり）。名前が地の文にあるだけで人物や持ち主が結べたと見なさない。受け止め・居場所の動きの抜けも挙げる。「すべて」は挙げさせない（入れ直すたびに長くなる）
NOVEL_CHECK_FORMAT = "必ずこの形式だけで答えてください（他の文は書かない）：\n抜け: （1 行に 1 つ、「小説のこと — 組み直した形ではどうなっているか」。無ければ「なし」）"
NOVEL_MAX_FAILS = 6                                                    # 続けてこの回数不合格なら受け付けずに止める（直近 1 時間）


def novel_check(novel, scenes, slug=None, prev_gaps=None, plan=None):
    """小説にあって組み直した形に無いこと（抜け）を、別の AI に挙げさせる（ナレーションは使わず、説明はセリフと画に置き換えるので、落ちを点検する）。返り値 {"pass", "gaps", "text"}
    plan＝原作から作る作品の読み解きとこの話の地図（見せ場・引き・渡す事実が届いたかも見る）。prev_gaps＝前回の点検で挙げた抜け。かけ直しでは、その 1 つずつが直ったかを確かめさせる（前回を知らない目だと、直っていないまま合格させてしまう）"""
    prev = ("\n\n前回の点検で、次を抜けとして挙げました。組み直した形で、それぞれが観客に分かるセリフか画になったかを 1 つずつ確かめ、まだ分からないものは必ずもう一度挙げてください（直っていれば挙げない）。そのうえで、新しい抜けがあればそれも挙げてください。\n"
            + "\n".join("- " + g for g in prev_gaps)) if prev_gaps else ""
    pl = (f"\n\n【読み解きとこの話の地図】も渡します。地図にあるこの話の見せ場・引き・次の話へ渡す事実が、組み直した形のセリフと画で観客に届いていなければ、抜けとして挙げてください（地図は原作から作る作品だけ）。\n{plan}" if plan else "")
    t = _ask(f"{NOVEL_CHECK_Q}{prev}{pl}\n\n【小説】\n{novel}\n\n【組み直した形】\n{scenes}\n\n{NOVEL_CHECK_FORMAT}", kind="novel_check", slug=slug)
    body = t.split("抜け", 1)[-1].lstrip(":： ")
    gaps = [x.strip(" -・") for x in body.splitlines() if x.strip(" -・") and x.strip(" -・") != "なし"]
    return {"pass": not gaps, "gaps": gaps, "text": t.strip()}


def _pick_need(ep_id, recs):
    """大筋を選んだか（pick-outline の記録があるか）"""
    return [] if any(r.get("ep") == ep_id for r in recs) else ["pick"]


def _same_story_need(pj, recs):
    """過去の作品と同じ話でないかの確かめで足りないもの。今の筋（story_source の指紋）に対する最後の結果だけを見る"""
    cur = [r for r in recs if r.get("sig") == _source_sig(story_source(pj))]
    if not cur:
        return ["same_story"]
    return ["same_story_fail"] if cur[-1].get("same") else []


def same_story(pj, slug=None):
    """この作品の筋を骨の要約にして残し（story_digest）、同じ主ジャンルの過去の作品と比べる（similar）。返り値 {"same", "hits", "digest", "sig", "text"}"""
    got = make_digests([pj], slug=slug).get(pj["slug"])
    if not got:
        raise RuntimeError("骨の要約が作れませんでした")
    save_digest(pj["slug"], got)
    r = similar([got["text"]], pj, slug=slug)[0]
    lines = [f"この作品の骨：{got['text']}"]
    if r["drop"]:
        lines.append("× 過去の作品と同じ話です：" + "、".join(f"「{t}」（確信度 {c}）" for _, t, c in r["hits"] if c >= SIMILAR_DROP)
                     + "。行動の流れ・決め手・結末のどれかを根本から変えて書き直してください（名前・職業・舞台を変えるだけでは同じ話のままです）")
    else:
        lines.append("○ 過去の作品と同じ話ではありません" + ("（似ている作品：" + "、".join(f"「{t}」（確信度 {c}）" for _, t, c in r["hits"]) + "）" if r["hits"] else ""))
    return {"same": r["drop"], "hits": r["hits"], "digest": got["text"], "sig": got["sig"], "text": "\n".join(lines)}


def writing_evidence(pj, ep_id):
    """Shot の話 ep_id の脚本が、別の目の手順を通っているか。足りない手順の名前の一覧（空なら全部済み）。
    第 1 話は大筋 3 案と比べ合いも要る（話の大筋はここで決まる）。どの話も、本文を書いたあとの批評の会議・つじつま・予想テスト・立場の伝達テストが要る"""
    rs = runs(pj["slug"])
    eps = pj.get("episodes") or []
    first = eps[0]["id"] if eps else None
    need = []
    if P.is_flow2(pj):                                                   # 新しい流れ：大筋を 3 案書き、比べ合いで一番面白い案を選んでから脚本（検査役＝大筋の確かめ・同じ話か・伝わるかのテストは外した）
        if not P.is_original(pj):                                        # 原作の作品は大筋を原作から取るので 3 案から選ばない
            need += _pick_need(ep_id, [r for r in rs if r.get("kind") == "pick"])
        if not _read(novel_file(pj["slug"], ep_id)).strip():
            return need + ["novel"]
        return need   # 脚本段階は小説まで。場面は制作段階が小説から組む（compose_need）。小説のあとのつじつま・ことばの批評はしない（手直しが言い換えで済まされ、要のセリフが消えた。観点は脚本共通カードの「小説」の行で書く前に読む）
    if not (pj.get("settings") or {}).get("full_review"):                # 既定は軽い手順（外部の脚本術＋話が伝わるかのテストだけで、重い手順より良い脚本が 3 分で書けた）。settings.full_review の作品だけ下の全部の手順
        return _understand_need(pj, ep_id, [r for r in rs if r.get("kind") == "understand" and r.get("ep") == ep_id])
    if ep_id == first:
        if not any(r.get("kind") == "ideas" for r in rs):
            need.append("ideas")
        if not any(r.get("kind") == "novelty" for r in rs):
            need.append("novelty")
        dr = P.PROJECTS_DIR / pj["slug"] / "drafts"
        if not all((dr / f"outline_{k}.md").exists() for k in "abc"):
            need.append("outlines")
        if sum(1 for r in rs if r.get("kind") == "compare") < 2:
            need.append("compare")
    mine = [r for r in rs if r.get("ep") == ep_id]
    if not any(r.get("kind") == "critique" for r in mine):
        need.append("critique")
    if not any(r.get("kind") == "critique" and "つじつま" in (r.get("focus") or ["つじつま"]) for r in mine):
        need.append("consistency")
    if not any(r.get("kind") == "predict" for r in mine):
        need.append("predict")
    if not any(r.get("kind") == "roles" for r in mine):
        need.append("roles")
    need += _understand_need(pj, ep_id, [r for r in mine if r.get("kind") == "understand"])   # 不合格なら直してもう一度（伝わるまで進ませない）
    pr = [r for r in mine if r.get("kind") == "predict"]
    if pr and (pr[-1].get("hits") or 0) >= PREDICTABLE_HITS:
        need.append("predict_fail")
    return need


def _is_series(pj):
    from . import rulepack as RP
    return RP.series_of(pj) != "1話完結"


def evidence_text(pj, ep_id, need):
    """足りない手順を頼む文（アシストへ。コマンド付き）"""
    slug = pj["slug"]
    cmds = {"understand": f"python -m motto_studio understand {slug} --ep {ep_id}（画面に映るものだけを見た視聴者が、筋・動機・決め手を受け取れるか。不合格なら直す所を直して、合格するまでかけ直す）",
            "understand_fail": f"前回の understand が不合格。挙がった「直す所」を本文で直してから python -m motto_studio understand {slug} --ep {ep_id} を合格するまでかけ直す",
            "predict_fail": f"前回の predict で結末が読まれた（当たり {PREDICTABLE_HITS} 案以上）。結末か反転を変えてから python -m motto_studio predict {slug} --ep {ep_id} をかけ直す",
            "ideas": f"python -m motto_studio ideas {slug}（骨の違う 5 案を確率つきで。drafts/ideas.md に残る）。確率の低い方から 3 案を選んで大筋に膨らませる",
            "novelty": f"python -m motto_studio novelty {slug} --file drafts/outline_<勝った案>.md を最大 3 回（毎回、選ばれた提案を大筋に反映して drafts/outline_<案>_r<回>.md に保存）。最後に最初の版と最後の版を compare して良いほうで本文へ",
            "outlines": f"大筋を 3 案、projects/{slug}/drafts/outline_a.md・outline_b.md・outline_c.md に書く（誰が形勢を変えるか・何で変わるか・観客が何を先に知るか、が互いに違う 3 案）",
            "compare": f"python -m motto_studio compare {slug} --a drafts/outline_a.md --b drafts/outline_b.md と --a … --b drafts/outline_c.md で比べ、勝った案を独自さの批評役にかける",
            "critique": f"python -m motto_studio critique {slug} --ep {ep_id}（直すと一番効く 1〜3 点を本文に反映）",
            "consistency": f"python -m motto_studio critique {slug} --ep {ep_id} --focus つじつま（挙がった穴を全部直す）",
            "predict": f"python -m motto_studio predict {slug} --ep {ep_id}（当たりが 3 案以上なら、結末か反転を変える）",
            "roles": f"python -m motto_studio roles {slug} --ep {ep_id}（× の人物の立場が冒頭のセリフで分かるように直す）",
            "outline": f"話の大筋を episodes[].outline_ja に書き（誰が何をされ・何をしたくて・どう動き・何で形勢が変わり・どうなるか）、python -m motto_studio outline-check {slug} --ep {ep_id} に合格してから、セリフを大筋に合わせる",
            "outline_fail": f"前回の outline-check が不合格。挙がった点を、セリフでなく大筋（出来事・動機・決め手・結末）を作り直して直し、python -m motto_studio outline-check {slug} --ep {ep_id} に合格してから、脚本を大筋に合わせて書き直す",
            "pick": ((("話を 6 案（案 a〜f は指示書の「6 案それぞれの世界と話の型」の自分のくじで、人物・筋も別に作る。1 案に順に、人物の芯 3 行＝主人公の欠点と本当に必要なもの・主人公と大事な人の関係と二人の過去の出来事 1 つ・悪役が執着しているもの → "
                       + ("見出し「## 全体の構成」のあとに全話の構成を 1 話 1 行（第 N 話「題名」：あらすじ）→ " if _is_series(pj) else "")
                       + f"見出し「## 第 1 話の大筋」のあとに第 1 話の大筋）、projects/{slug}/drafts/outline_ep1_a.md〜_f.md に書き（大筋は、誰が何をされ・何をしたくて・どう動き・何で形勢が変わり・どうなるか。")
                      if ep_id == ((pj.get("episodes") or [{}])[0].get("id")) else      # 最初の話は 6 案を別の話に
                      f"筋の違う大筋を 3 案（各案の頭に、その話で主人公の欠点か大事な人との関係がどう動くかを 1 行）、projects/{slug}/drafts/outline_{ep_id}_a.md・_b.md・_c.md に書き（誰が何をされ・何をしたくて・どう動き・何で形勢が変わり・どうなるか。")
                     + ("5〜10 文" if P.length_free(pj) else "1 話の分数のカードの大筋の段の数（1 段の書き方はカードのとおり）") + "。どの案も同じ細かさで書く。形勢を変える行動には、その人がその時点で知っていることと立場から出る理由を書く）、"
                     + f"python -m motto_studio pick-outline {slug} --ep {ep_id} で一番面白い案を選ぶ（選んだ案が episodes[].outline_ja に入る）"),
            "novel": f"選ばれた大筋を、脚本共通カードの「小説」の行のとおり 1 回で書き切って projects/{slug}/drafts/novel_{ep_id}.md に書く（形勢を変える決め手と結末は大筋のまま）",
            "scenes": f"小説（drafts/novel_{ep_id}.md）から、制作共通カードの【小説から場面を組む】のとおり場面を組んで projects/{slug}/drafts/scenes_{ep_id}.md に書く",
            "novel_check": f"python -m motto_studio novel-check {slug} --ep {ep_id}（小説にあって組み直した形に無いことを挙げる。抜けがあれば組み直した形に入れて、もう一度）",
            "novel_check_fail": f"前回の novel-check で抜けがあった。挙がったことを組み直した形のセリフか画に入れてから python -m motto_studio novel-check {slug} --ep {ep_id} をもう一度",
            "split": f"python -m motto_studio novel-split {slug} --ep {ep_id}（組み直した形を一字も変えずに場面とセリフの一覧にする。組み直した形を直したら、もう一度）",
            "same_story": f"python -m motto_studio same-story {slug}（過去の作品と同じ話でないか。同じ話なら、行動の流れ・決め手・結末のどれかを根本から変えて書き直し、もう一度）",
            "same_story_fail": f"前回の same-story で過去の作品と同じ話だった。行動の流れ・決め手・結末のどれかを根本から変えて書き直してから python -m motto_studio same-story {slug} をかけ直す（名前・職業・舞台を変えるだけでは同じ話のまま）"}
    return "\n".join(f"- {STEP_NAMES[k]}：{cmds[k]}" for k in need)


def _log_reasons(slug, question, winner, reasons):
    """決着した比べ合いの「勝った理由」を作品をまたいで貯める（たまったら指示書の良い例に足す材料。mock では書かない）"""
    if _is_mock():
        return
    try:
        with open(P.PROJECTS_DIR / ".judge_reasons.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": time.time(), "slug": slug, "q": question, "winner": winner, "reasons": reasons}, ensure_ascii=False) + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------- 批評の会議
def _squash(s):
    return re.sub(r"[\s　]+", "", s or "")


def _parse_critic(txt, body):
    """欠点の行を読む。引用が本文にあるか（found）も照合する"""
    out = []
    flat = _squash(body)
    for m in re.finditer(r"欠点\d\s*[:：]\s*「(.+?)」\s*[—－\-–ー]+\s*(.+?)\s*[—－\-–]+\s*(.+)", txt):
        q = m.group(1).strip()
        out.append({"quote": q, "what": m.group(2).strip(), "how": m.group(3).strip(), "found": bool(q) and _squash(q) in flat})
    return out


def _parse_summary(txt):
    fixes = dict(re.findall(r"直し(\d)\s*[:：]\s*(.+)", txt))
    whys = dict(re.findall(r"根拠(\d)\s*[:：]\s*(.+)", txt))
    return [{"fix": fixes[k].strip(), "why": (whys.get(k) or "").strip()} for k in sorted(fixes)][:3]


def critique(text, focus=None, parallel=True, slug=None, genres=None):
    """観点ごとの批評役を別々の呼び出しで呼び（並列）、まとめ役がもう 1 回で「直すと一番効く 1〜3 点」を選ぶ。1 役が失敗しても他の結果は返す。
    genres（作品のジャンル）にスカッと等があれば、そのジャンルの役も足す。
    返り値 {"roles": [{"role", "ok", "flaws": [{"quote","what","how","found"}], "error"}], "top": [{"fix","why"}], "calls", "note", "text"}"""
    table = all_roles(genres)
    roles = [k for k in table if not focus or k in focus]
    if not roles:
        raise ValueError("批評役の名前が違います（" + "・".join(table) + "）")
    def one(k):
        try:
            txt = _ask(f"{table[k]}\n\n【本文】\n{text}\n\n{ROLE_FORMAT.get(k, CRITIC_FORMAT)}", kind="critique", slug=slug)
        except A.LimitError as e:
            return {"role": k, "ok": False, "error": str(e), "limit": True, "flaws": []}
        except Exception as e:                                           # 時間切れ・応答が読めない：この役だけ失敗にして続ける
            return {"role": k, "ok": False, "error": f"{type(e).__name__}: {e}"[:300], "flaws": []}
        flaws = _parse_critic(txt, text)
        if not flaws and k in ROLE_FORMAT and "穴なし" in txt:
            return {"role": k, "ok": True, "flaws": []}
        if not flaws:
            return {"role": k, "ok": False, "error": "形式が読めません", "raw": txt[:800], "flaws": []}
        return {"role": k, "ok": True, "flaws": flaws}
    if parallel and len(roles) > 1:
        with ThreadPoolExecutor(max_workers=len(roles)) as ex:
            res = list(ex.map(one, roles))
    else:
        res = [one(k) for k in roles]
    calls, top, note = len(roles), [], None
    ok = [r for r in res if r["ok"]]
    if any(r.get("limit") for r in res):
        note = next(r["error"] for r in res if r.get("limit"))
    elif not ok:
        raise RuntimeError("批評役が全部失敗しました: " + "／".join(r["error"] for r in res)[:400])
    else:
        listing = "\n".join(f"【{r['role']}】「{f['quote']}」— {f['what']} — {f['how']}" for r in ok for f in r["flaws"] if f["found"])
        if listing:
            try:
                top = _parse_summary(_ask(f"{SUMMARY_FORMAT}\n\n【批評】\n{listing}", kind="critique", slug=slug))
                calls += 1
            except A.LimitError as e:
                note = str(e)
            except Exception as e:
                note = f"まとめ役が失敗しました: {e}"[:300]
        else:
            note = "どの役の引用も本文に見つかりませんでした（批評が本文を読めていない）"
    lines = [f"批評の会議（{len(roles)} 役・{calls} 回）"]
    for r in res:
        lines.append(f"【{r['role']}】")
        if not r["ok"]:
            lines.append(f"- 失敗: {r['error']}")
        for f in r["flaws"]:
            lines.append(f"- 「{f['quote']}」— {f['what']} — {f['how']}" + ("" if f["found"] else "（本文に無い引用。まとめに入れない）"))
    if top:
        lines.append("直すと一番効く点")
        lines += [f"{i}. {t['fix']}\n   根拠: {t['why']}" for i, t in enumerate(top, 1)]
    if note:
        lines.append("注: " + note)
    return {"roles": res, "top": top, "calls": calls, "note": note, "text": "\n".join(lines)}


# ---------------------------------------------------------------- 結末の予想テスト
def split_lines(text, ratio=0.5):
    """ファイルの本文を、空行を除いた行の数で前半と後半に分ける（--file 用）"""
    rows = [x for x in (text or "").splitlines() if x.strip()]
    k = max(1, min(len(rows) - 1, round(len(rows) * ratio))) if len(rows) > 1 else len(rows)
    return "\n".join(rows[:k]), "\n".join(rows[k:])


def predict(first_text, rest_text, slug=None):
    """前半だけを別の呼び出しに見せて結末を 5 案出させ、もう 1 回の呼び出しに後半を見せて当たりを数える（予想役に後半を見せない）。
    返り値 {"hits", "guesses": [{"text","hit","why"}], "verdict": "predictable"|"ok", "rounds", "text"}"""
    if not (first_text or "").strip() or not (rest_text or "").strip():
        raise ValueError("前半か後半が空です（脚本が短すぎます）")
    t1 = _ask(f"{PREDICT_Q}\n\n【前半】\n{first_text}\n\n{PREDICT_FORMAT}", kind="predict", slug=slug)   # 予想する役も書き手と別のモデル
    guesses = [g.strip() for g in re.findall(r"予想\d\s*[:：]\s*(.+)", t1)][:5]
    if not guesses:
        raise RuntimeError("予想の形式が読めません: " + t1[:300])
    listing = "\n".join(f"予想{i}: {g}" for i, g in enumerate(guesses, 1))
    t2 = _ask(f"【後半】\n{rest_text}\n\n【予想】\n{listing}\n\n{PREDICT_JUDGE_FORMAT}", kind="predict", slug=slug)
    marks = {int(n): (m, (w or "").strip()) for n, m, w in re.findall(r"判定(\d)\s*[:：]\s*(○|×|◯|x|X)\s*(?:[—－\-–]+\s*(.+))?", t2)}
    out = []
    for i, g in enumerate(guesses, 1):
        m, why = marks.get(i, ("×", ""))
        out.append({"text": g, "hit": m in ("○", "◯"), "why": why})
    hits = sum(1 for g in out if g["hit"])
    verdict = "predictable" if hits >= PREDICTABLE_HITS else "ok"
    lines = [f"結末の予想テスト（2 回）：当たり {hits}/{len(out)} → " + ("予測可能（結末か反転を作り直す）" if verdict == "predictable" else "OK（前半から結末を当てにくい）")]
    lines += [f"- {'○' if g['hit'] else '×'} {g['text']}" + (f" ← {g['why']}" if g["hit"] and g["why"] else "") for g in out]
    return {"hits": hits, "guesses": out, "verdict": verdict, "rounds": [t1[:800], t2[:800]], "text": "\n".join(lines)}



# ---------------------------------------------------------------- 話が伝わるかのテスト
UNDERSTAND_Q = ("あなたは、このショートドラマを初めて見た視聴者です。次は、画面に映る動きと聞こえるセリフだけです（あらすじや人物の説明は見ていません）。"
                "見たものだけを根拠に答えてください。推測で補った所は「推測」と書きます。"
                "動きの文に書かれた心の中・狙い・気づき・理由は画面に映らないので根拠にせず、そこからしか分からないことは「分からなかった所」に書きます。")   # ト書きに心の中を書き足して合格させないため
UNDERSTAND_FORMAT = ("必ずこの形式だけで答えてください：\n筋: （どんな話か 3 文）\n人物: （人物ごとに、何をしたがっていて、なぜその行動をしたか。1 人 1 行）\n"
                     "決め手: （形勢を変えたのは何で、なぜそれで変わったのか）\n分からなかった所: （筋が通らない・なぜそうするか分からない所。無ければ「なし」）")
UNDERSTAND_JUDGE = ("次は、ある脚本の作者の狙い（正解）と、それを初めて見た視聴者の理解です。合否は次の 3 つだけで決めます："
                    "①どんな話か（誰が何をされ、どうなったか）②主な人物（主人公と相手役）が何をしたがっていて、なぜその行動をしたか ③形勢を変えた決め手と、なぜそれで変わったか "
                    "④話の前提と主な人物の行動が、現実にありうると受け取れるか（話の芯について「そんなことある？」「その人にそんな権限がある？」と思わないか）。"
                    "4 つとも狙いどおりに受け取れていれば合格。どれかが違う・抜けている・推測でしか分からない、または話の芯が成り立たない（決め手が理屈として通らない）なら不合格。"
                    "視聴者の「分からなかった所」に①〜④に当たるもの（主人公・相手役の動機、決め手、前提）があれば不合格。"
                    "脇の人物の細かい動機や、現実味の小さな違和感は合否に入れず「気になる所」に書く。"
                    "必ずこの形式だけで答えてください：\n合否: 合格 または 不合格\n直す所: （不合格のとき、①〜④で伝わっていない点を 1 行ずつ。合格なら「なし」）\n気になる所: （合否に入れない小さな違和感。無ければ「なし」）")   # 前の流れの作品だけ。細かい違和感まで不合格にしたら、直すたびに別の違和感が出て 17 回かけ直し、止まった
UNDERSTAND_JUDGE2 = ("次は、ある脚本の作者の狙い（正解）、それを初めて見た視聴者の理解、この作品が従う決まり（カード）です。"
                     "視聴者の理解を作者の狙いと比べて合否を決めます。どこが話の大事な所かは、決まりの中の確かめる問いで決めます。"
                     "読み取りが狙いと合っていれば、推測で読み取ったものでも合格です（気持ちや理由は言わせず観客に読み取らせる、が決まりのため）。"
                     "大事な所で、読み取りが狙いと違う・抜けている・視聴者が「分からなかった所」に書いている、のどれかなら不合格。決まりに無い好みでは落とさず、小さな違和感は「気になる所」に書く。"
                     "必ずこの形式だけで答えてください：\n合否: 合格 または 不合格\n直す所: （不合格のとき、伝わっていない所と、当たる確かめる問いを 1 行ずつ。合格なら「なし」）\n気になる所: （合否に入れない小さな違和感。無ければ「なし」）")   # 新しい流れ：基準はカードにだけ置く（「推測でしか分からなければ不合格」とすると、カードの「言わせず読み取らせる」と逆になり、筋は伝わっているのに落ち続ける）


OUTLINE_Q = ("あなたは縦型ショートドラマの企画を見る、目の肥えた編集者です。次は、この作品が従う決まり（カード）と、セリフを書く前の大筋です。"
             "大筋の段階で決まること（話の前提・人物の動機・決め手・結末・話の分量）が、決まりに沿っているかだけを見て合否を決めます。"
             "決まりに反している所だけを不合格の理由にし、決まりに無い好みでは落としません。セリフ・言い回し・書式・撮り方で決まることは見ません。")   # 基準はカードにだけ置く（独自の基準を持つと、カードと別に厳しくなって止まる）
OUTLINE_FORMAT = ("必ずこの形式だけで答えてください：\n合否: 合格 または 不合格\n直す所: （不合格のとき、反している決まりと、大筋のどこかを 1 行ずつ。どう直すかは書かない。合格なら「なし」）\n"
                  "気になる所: （合否に入れない小さな違和感。無ければ「なし」）")
OUTLINE_REBUILD = 2                                                    # 大筋の確かめが続けてこの回数不合格なら、骨から作り直すよう言う
OUTLINE_MAX_FAILS = 6                                                  # 続けてこの回数不合格なら受け付けずに止める（直近 1 時間）


def outline_check(outline, cards, slug=None):
    """セリフを書く前の大筋を、書く AI と同じ脚本段階のカード（cards）に沿っているかで確かめる（セリフを書く前に大筋を確かめる）。返り値 {"pass", "fixes", "text"}"""
    t = _ask(f"{OUTLINE_Q}\n\n【決まり（カード）】\n{cards}\n\n【大筋】\n{outline}\n\n{OUTLINE_FORMAT}", kind="outline", slug=slug)
    ok = bool(re.search(r"合否\s*[:：]\s*合格", t))
    fixes = [x.strip() for x in re.findall(r"^\s*[-・]\s*(.+)$", t.split("直す所", 1)[-1].split("気になる所", 1)[0], re.M)]
    return {"pass": ok, "fixes": fixes, "text": t.strip()}


def outline_sig(pj, ep_id):
    """話 ep_id の大筋（episodes[].outline_ja）の指紋"""
    ep = next((e for e in pj.get("episodes") or [] if e.get("id") == ep_id), None)
    txt = ((ep or {}).get("outline_ja") or "").strip()
    return hashlib.sha1(txt.encode("utf-8")).hexdigest()[:16] if txt else None


def _outline_need(pj, ep_id, recs):
    """大筋の確かめで足りないもの。今の大筋に対する結果だけを見る"""
    sig = outline_sig(pj, ep_id)
    if not sig:
        return ["outline"]
    cur = [r for r in recs if r.get("sig") == sig]
    if not cur:
        return ["outline"]
    return [] if cur[-1].get("pass") else ["outline_fail"]


def fail_streak(slug, kind, ep_id, window=3600):
    """手順 kind（understand／outline）が、話 ep_id で直近 window 秒に続けて不合格になった回数（合格が出たら 0 から）"""
    n = 0
    for r in runs(slug):
        if r.get("kind") != kind or r.get("ep") != ep_id or time.time() - float(r.get("at") or 0) > window:
            continue
        n = 0 if r.get("pass") else n + 1
    return n


GATE_MAX_REWRITES = 2                                                   # 原作の作品：話が伝わるかの関門で不合格のとき、脚本を書き直させる回数（超えたら止めて知らせる）


def gate_need(pj, ep_id):
    """原作の作品の、動画の前の関門（話が伝わるかのテスト）で足りないもの。[]＝今の場面で合格／["understand"]＝まだ／["understand_fail"]＝今の場面で不合格"""
    return _understand_need(pj, ep_id, [r for r in runs(pj["slug"]) if r.get("kind") == "understand" and r.get("ep") == ep_id])


def gate_last(pj, ep_id):
    """話 ep_id の、今の場面に対する関門の最後の記録（無ければ None）"""
    sig = script_sig(pj, ep_id)
    cur = [r for r in runs(pj["slug"]) if r.get("kind") == "understand" and r.get("ep") == ep_id and r.get("sig") == sig]
    return cur[-1] if cur else None


def understand_inputs(pj, ep):
    """話が伝わるかのテストに渡す (見たもの, 作者の狙い)。原作の作品の狙いは、読み解きとこの話の地図。
    第 2 話からの見たものには、前の話までのあらすじ（続けて見ている観客が知っていること）を先に添える"""
    viewer, roles = P.viewer_text_ja(pj, ep, 1.0)
    slug = pj["slug"]
    if P.is_original(pj) and P.original_plan_file(slug).exists():
        truth = f"【読み解きとこの話の地図】\n{P.original_plan_section(slug, ep['n'], around=0)}\n" + "\n".join(n for _, n in roles)
        prev = [e for e in pj.get("episodes") or [] if e.get("n", 0) < ep.get("n", 0) and (e.get("summary_ja") or "").strip()]
        if prev:
            viewer = "【前の話までのあらすじ（あなたは前の話も見ています）】\n" + "\n".join(f"第{e['n']}話：{e['summary_ja'].strip()}" for e in prev[-3:]) + "\n\n【この話】\n" + viewer
    else:
        truth = "\n".join(x for x in [f"ログライン：{pj.get('logline_ja') or ''}", f"あらすじ：{pj.get('synopsis_ja') or ''}", f"この話：{ep.get('summary_ja') or ''}"] + [f"{n}" for _, n in roles] if x.split('：', 1)[-1].strip())
    return viewer, truth


def understand_ep(pj, ep):
    """話 ep に話が伝わるかのテストをかけ、記録を残して結果を返す（CLI の understand と全自動の関門が同じ関数を呼ぶ）"""
    from . import rulepack as RP
    viewer, truth = understand_inputs(pj, ep)
    r = understand(viewer, truth, cards=RP.build2(pj, "script") if P.is_flow2(pj) else None, slug=pj["slug"])   # 新しい流れは書く AI と同じカードで採点（基準はカードにだけ置く）
    log_run(pj["slug"], "understand", ep=ep["id"], sig=script_sig(pj, ep["id"]), fixes=r["fixes"], viewer=r["viewer"], **{"pass": r["pass"]})   # sig＝どの版の本文に対する結果か
    return r


def understand(viewer_text, truth_text, cards=None, slug=None):
    """画面に映る動きとセリフだけを見た視聴者が、話を狙いどおりに受け取れるか（作者の狙いは見せない）。cards（新しい流れ）があれば、採点はカードの確かめる問いで。返り値 {"pass", "fixes", "viewer", "text"}"""
    v = _ask(f"{UNDERSTAND_Q}\n\n【見たもの】\n{viewer_text}\n\n{UNDERSTAND_FORMAT}", kind="understand", slug=slug)
    j = _ask(f"{UNDERSTAND_JUDGE2}\n\n【決まり（カード）】\n{cards}\n\n【作者の狙い（正解）】\n{truth_text}\n\n【視聴者の理解】\n{v}" if cards else
             f"{UNDERSTAND_JUDGE}\n\n【作者の狙い（正解）】\n{truth_text}\n\n【視聴者の理解】\n{v}", kind="understand", slug=slug)
    ok = bool(re.search(r"合否\s*[:：]\s*合格", j))
    fx = re.search(r"直す所\s*[:：]\s*(.+?)(?=\n気になる所|\Z)", j, re.S)
    nb = re.search(r"気になる所\s*[:：]\s*(.+)", j, re.S)
    fixes = (fx.group(1).strip() if fx else "").strip()
    minor = (nb.group(1).strip() if nb else "").strip()
    return {"pass": ok, "fixes": fixes, "minor": minor, "viewer": v,
            "text": f"【視聴者の理解】\n{v}\n\n【判定】{'合格' if ok else '不合格'}\n" + (f"直す所：\n{fixes}\n" if not ok else "")
                    + (f"気になる所（合否に入れない。直せるなら 1 回だけ直す）：\n{minor}" if minor and minor != "なし" else "")}


# ---------------------------------------------------------------- 立場の伝達テスト
def roles_test(first_text, truth, slug=None, premise=None):
    """脚本の冒頭を「視聴者が受け取る情報だけ」にして別の呼び出しに見せ、前提（この場は何か）と各人物の立場を**セリフの引用つき**で言わせる →
    引用が本文に無い（推測）なら機械で ×、あるものだけもう 1 回で正解と照らして ○×（前提や続柄がセリフに無いのに、判定役が推測で○にしていた）。
    truth＝[(札, 正解の立場)]、premise＝正解の前提（ログライン等）。返り値 {"misses": [名…], "rows": [{"name","hit","why","guess","quote","found"}], "verdict": "ok"|"unclear", "rounds", "text"}"""
    if not (first_text or "").strip() or not truth:
        raise ValueError("冒頭の本文か人物が空です")
    def key(n):                                                       # 「人物1（50代の女性）」は「人物1」で、ほかは名前そのもので照合（答えの書き方の揺れに強く）
        m = re.match(r"\s*\**\s*(人物\d+|前提)", n or "")
        return m.group(1) if m else re.sub(r"[\s\*]", "", n or "")
    flat = _squash(first_text)
    t1 = _ask(f"{ROLES_Q}\n\n【冒頭】\n{first_text}\n\n{ROLES_FORMAT}", kind="roles", slug=slug)
    guesses = {}
    for m in re.finditer(r"^\s*\**([^:：\n]{1,24}?)\**\s*[:：]\s*(.+?)(?:\s*[—－\-–]+\s*根拠\s*「(.*?)」)?\s*$", t1, re.M):
        q = (m.group(3) or "").strip()
        guesses[key(m.group(1))] = {"guess": m.group(2).strip(), "quote": q, "found": bool(q) and _squash(q) in flat}
    rows_truth = ([("前提", premise)] if premise else []) + list(truth)
    checkable = [(n, r) for n, r in rows_truth if (guesses.get(key(n)) or guesses.get(key(r.split("：", 1)[0])) or {}).get("found")]
    marks = {}
    t2 = ""
    if checkable:
        seen = "\n".join(f"{n}: {(guesses.get(key(n)) or guesses.get(key(r.split('：', 1)[0])))['guess']}" for n, r in checkable)
        answer = "\n".join(f"{n}: {r}" for n, r in checkable)
        t2 = _ask(f"【視聴者の理解】\n{seen}\n\n【正解】\n{answer}\n\n{ROLES_JUDGE_FORMAT}", kind="roles", slug=slug)
        marks = {key(m.group(1)): (m.group(2), re.sub(r"^[\s—－\-–（(]+", "", m.group(3) or "").strip()) for m in re.finditer(r"^\s*\**([^:：\n]{1,24}?)\**\s*[:：]\s*(○|◯|×|x|X|△)\s*(.*)$", t2, re.M)}   # 「× （理由）」「△」の書き方も拾う（△は×扱い）
    rows = []
    for n, r in rows_truth:
        alias = [key(n), key(r.split("：", 1)[0])]                        # 判定役が札（人物1）でなく名前（和子）で答えても拾う
        g = next((guesses[a] for a in alias if a in guesses), {"guess": "", "quote": "", "found": False})
        if not g["found"]:
            mk, why = "×", ("根拠のセリフが本文に無い（推測）" if g["quote"] else "セリフで言われていない")
        else:
            mk, why = next((marks[a] for a in alias if a in marks), ("×", "判定が読めません"))
        rows.append({"name": n, "hit": mk in ("○", "◯"), "why": why, "guess": g["guess"], "quote": g["quote"], "found": g["found"]})
    misses = [r["name"] for r in rows if not r["hit"]]
    verdict = "ok" if not misses else "unclear"
    lines = [f"立場の伝達テスト（{2 if checkable else 1} 回）：{len(rows) - len(misses)}/{len(rows)} が伝わった → " + ("OK" if verdict == "ok" else "伝わっていないものがある（冒頭のセリフで、場・何が起きた後か・誰が誰の何かを言わせる）")]
    lines += [f"- {'○' if r['hit'] else '×'} {r['name']}：視聴者の理解「{r['guess'] or '分からない'}」" + (f"（根拠「{r['quote']}」）" if r["found"] else "") + (f" ← {r['why']}" if not r["hit"] and r["why"] else "") for r in rows]
    return {"misses": misses, "rows": rows, "verdict": verdict, "rounds": [t1[:800], t2[:800]], "text": "\n".join(lines)}


# ---------------------------------------------------------------- 大筋の案出し（確率つき）と独自さの批評役
# 根拠：（Verbalized Sampling 2025・NoveltyBench 2025・Echoes in AI 2025・CritiCS 2024・Xie & Riedl 2024・Tian 2024）

IDEAS_Q = ("あなたは縦型ショートドラマの脚本家です。次の構想と設定で、骨の違う大筋を 5 案出してください。"
           "まずこの構想でよく書かれそうな筋を頭の中で思い浮かべ、それとは違う方向の案を出します。"
           "各案に、その案がこの構想で書かれる確率（0〜1）を付けます。確率が 0.25 未満の案を出してください（ありがちすぎる案は出さない）。"
           "ただし珍しさより、初めて見る人に筋が分かり、各人物がなぜそうするかが画面で伝わることを優先します。仕掛けは 1 つで、見ている人が一度で分かるものにします。"
           "5 案は互いに、誰が形勢を変えるか・何で変わるか・観客が何を先に知るか、が違うものにします。"
           "下の「最近の作品の骨」とも違う骨にします。ジャンルの約束と設定（組み合わせ・ターゲット）は守ります。")
IDEAS_FORMAT = ("必ずこの形式だけで答えてください（他の文は書かない）：\n"
                "案1（確率 0.0x）：一行の骨（誰が・何をされ・何で形勢が変わり・どうなる）\n"
                "  試す→潰される：主人公が打つ手と、それを相手役が潰す往復（2〜3 回。後の手ほど成功しにくく見える）。最後の手で形勢が変わる\n"
                "  転換点：大きな挫折（何秒ごろ）・山場（何秒ごろ）。どちらも後ろ寄り\n"
                "  観客が先に知ること：どの場面の、どのセリフか動きで知るか\n  結末：\n"
                "（大筋は、画面に映る出来事とセリフの要点で書く。作者の狙いや人物の心の中の説明は書かない。画面で伝わらないことは無いのと同じ）\n"
                "案2（確率 …）：…（5 案まで同じ形）")
NOVELTY_ROLES = {
    "主題と舞台": "あなたは、主題と舞台の新しさだけを見る脚本家です。この大筋で、主題や舞台・人物の置かれた状況のうち、よく見る型そのままの所を 1 つ指し、筋が通る範囲で、その作品にしか無い具体的な別の手を 1 つ出します。",
    "構成": "あなたは、構成の新しさだけを見る脚本家です。この大筋で、出来事の並び・情報の出し方（観客がいつ何を知るか）・主人公の手の打ち方のうち、よく見る型そのままの所を 1 つ指し、筋が通る範囲で、具体的な別の手を 1 つ出します。",
    "結末": "あなたは、結末の意外さだけを見る脚本家です。この大筋の結末と決め手が、前半から読めてしまう所を 1 つ指し、前の仕込みから必然に見え、しかも意外な別の手を 1 つ出します。ジャンルの約束（スカッとなら相手役が最後に重い損を受ける）は守ります。",
}
NOVELTY_FORMAT = "必ずこの形式だけで答えてください（他の文は書かない）：\nありがちな所: 「大筋の文をそのまま引用」— 何がありがちか（一言）\n別の手: （具体的に 1〜3 文）"
NOVELTY_EDITOR = ("あなたは編集長です。次の大筋に対する 3 つの提案のうち、取り入れると話が一番面白くなり、しかも初めて見る人に筋が分かるまま崩れないものを 1 つだけ選んでください。分かりにくくなる提案しか無ければ「なし」を選びます。"
                  "観客が初めて見て、先が読めず、見終わって納得できるかで選びます。新しい提案は作らない。\n"
                  "必ずこの形式だけで答えてください：\n理由: （筋・展開について一言）\n選ぶ: 主題と舞台 または 構成 または 結末 または なし")


def recent_skeletons(pj, n=8):
    """同じ主ジャンルの最近の作品の骨。案出しで「これらと違う骨を」の材料にする（NoveltyBench：違うものを頼み直すと散る）。
    骨の要約（名前・舞台を抜いたもの）があればそれを、無ければ題名とログラインを使う（名前が残ると「名前だけ変えた同じ話」を避けにくい。story_diversity_research.md §1）"""
    dig = {s: x for s, _, x in past_digests(pj)}
    g = ((pj.get("settings") or {}).get("genres") or [None])[0]
    out = []
    for f in P.PROJECTS_DIR.glob("*/project.json"):
        if f.parent.name == pj["slug"]:
            continue
        try:
            q = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if ((q.get("settings") or {}).get("genres") or [None])[0] != g or not (q.get("logline_ja") or "").strip():
            continue
        out.append((q.get("created_at") or "", f.parent.name, q.get("title_ja") or "", q["logline_ja"].strip()))
    out.sort(reverse=True)
    return [dig.get(s) or f"「{t}」{l}" for _, s, t, l in out[:n]]


def ideas(pj, slug=None, avoid=None):
    """骨の違う大筋 5 案を確率つきで出させ（Verbalized Sampling）、過去の作品と同じ話の案に印を付ける（similar）。全部が同じ話なら、それを「使えない案」として見せて 1 回だけ出し直す。
    返り値 {"items": [{"p", "text", "hits", "drop"}], "pick": 使う案（落ちていない中で確率がいちばん低いもの。全部落ちたら None）, "text"}"""
    s = pj.get("settings") or {}
    from . import rulepack as RP
    var = RP.variety_text(pj) if hasattr(RP, "variety_text") else ""
    banned = (pj.get("plan") or {}).get("banned_defaults") or []
    body = (f"【構想】\n{(pj.get('concept_ja') or '').strip()}\n\n【設定】ジャンル：{'・'.join(s.get('genres') or [])}／ターゲット：{s.get('target_ja') or ''}／"
            f"長さの目安：{int(s.get('target_seconds') or 120)} 秒\n" + (f"\n{var}\n" if var else "")
            + ("\n【使わない展開（逆ブレスト）】\n" + "\n".join(f"- {b}" for b in banned) + "\n" if banned else "")
            + "\n【最近の作品の骨（これらと違う骨にする）】\n" + ("\n".join(f"- {x}" for x in recent_skeletons(pj)) or "- （まだありません）")
            + ("\n\n【過去の作品と同じ話で使えなかった案（これらとも違う骨にする）】\n" + "\n".join(f"- {_one_line(x)}" for x in avoid) if avoid else ""))
    txt = _ask(f"{IDEAS_Q}\n\n{body}\n\n{IDEAS_FORMAT}", kind="ideas", slug=slug)
    items = []
    for m in re.finditer(r"案\d\s*（\s*確率\s*([0-9.]+)\s*）\s*[:：]?(.*?)(?=\n案\d\s*（|\Z)", txt, re.S):
        try:
            items.append({"p": float(m.group(1)), "text": m.group(2).strip()})
        except ValueError:
            continue
    if not items:
        raise RuntimeError("案の形式が読めません: " + txt[:300])
    items.sort(key=lambda x: x["p"])
    for x, r in zip(items, similar([x["text"] for x in items], pj, slug=slug)):
        x["hits"], x["drop"] = r["hits"], r["drop"]
    if all(x["drop"] for x in items) and avoid is None:                 # 全部が過去の作品と同じ話：それを見せて 1 回だけ出し直す
        return ideas(pj, slug=slug, avoid=[x["text"] for x in items])
    pick = next((x for x in items if not x["drop"]), None)
    def mark(x):
        if not x["drop"]:
            return ""
        s, t, c = x["hits"][0]
        return f"【使わない：過去の作品「{t}」と同じ話（確信度 {c}）】"
    lines = [f"案{i}（確率 {x['p']:.2f}）{mark(x)}：{x['text']}" for i, x in enumerate(items, 1)]
    if pick:
        lines.append(f"\n使う案：案{items.index(pick) + 1}（過去の作品と同じ話でない中で、いちばんありがちでない案）")
    else:
        lines.append("\n使える案がありません（出し直しても、全部が過去の作品と同じ話でした）")
    return {"items": items, "pick": pick, "text": "\n\n".join(lines)}


def novelty(text, slug=None):
    """独自さを足す批評役 3 人（主題と舞台・構成・結末）が 1 つずつ別の手を出し、編集長が 1 つ選ぶ（CritiCS）。返り値 {"roles": [...], "pick", "why", "text"}"""
    def one(k):
        try:
            t = _ask(f"{NOVELTY_ROLES[k]}\n\n【大筋】\n{text}\n\n{NOVELTY_FORMAT}", kind="novelty", slug=slug)
        except Exception as e:
            return {"role": k, "ok": False, "error": str(e)[:200]}
        a = re.search(r"ありがちな所\s*[:：]\s*(.+)", t)
        b = re.search(r"別の手\s*[:：]\s*(.+)", t, re.S)
        return {"role": k, "ok": bool(b), "where": a.group(1).strip() if a else "", "idea": b.group(1).strip() if b else t[:300]}
    with ThreadPoolExecutor(max_workers=3) as ex:
        res = list(ex.map(one, list(NOVELTY_ROLES)))
    ok = [r for r in res if r.get("ok")]
    if not ok:
        raise RuntimeError("独自さの批評役が全部失敗しました")
    listing = "\n\n".join(f"【{r['role']}】ありがちな所: {r['where']}\n別の手: {r['idea']}" for r in ok)
    t = _ask(f"{NOVELTY_EDITOR}\n\n【大筋】\n{text}\n\n【提案】\n{listing}", kind="novelty", slug=slug)
    m = re.search(r"選ぶ\s*[:：]\s*(主題と舞台|構成|結末|なし)", t)
    why = re.search(r"理由\s*[:：]\s*(.+)", t)
    if m and m.group(1) == "なし":                                      # どれを入れても分かりにくくなる（珍しさを追って筋が通らない話になった）
        return {"roles": res, "pick": "なし", "why": why.group(1).strip() if why else "", "idea": "", "text": "\n".join(f"【{r['role']}】{r['where']}\n  → {r['idea']}" for r in ok) + "\n\n編集長：どの提案も、入れると分かりにくくなるので入れない（大筋はこのまま）"}
    pick = m.group(1) if m and any(r["role"] == m.group(1) for r in ok) else ok[0]["role"]
    chosen = next(r for r in ok if r["role"] == pick)
    lines = [f"【{r['role']}】{r['where']}\n  → {r['idea']}" for r in ok]
    lines += ["", f"編集長が選んだ提案：{pick}（{why.group(1).strip() if why else ''}）", f"→ {chosen['idea']}"]
    return {"roles": res, "pick": pick, "why": why.group(1).strip() if why else "", "idea": chosen["idea"], "text": "\n".join(lines)}


# ---------------------------------------------------------------- 過去の作品と比べて、同じ話の案を落とす
# 根拠：名前・舞台を抜いた要約で比べると人との一致 82%、確信度 5 なら 92.8%（DK & Hatzel 2026）。過去作との差を台帳で持つ

DIGEST_Q = ("次の作品それぞれについて、話の骨を要約してください。人物の名前・地名・店名・会社名は使わず、「主人公」「相手役」「上司」のように役で書きます。"
            "行動の流れ・決め手（何で形勢や関係が変わるか）・結末を 3〜5 文で書きます。舞台の種類（職場・家庭など）は書いてよいが、固有の名前は書きません。"
            "続けて、要素を 1 行で書きます：主人公の立場／相手役／決め手／結末の向き。")
DIGEST_FORMAT = ("必ずこの形式だけで答えてください（他の文は書かない）：\n"
                 "作品1:\n骨: （3〜5 文）\n要素: 主人公の立場＝…／相手役＝…／決め手＝…／結末の向き＝…\n"
                 "作品2:\n…（作品の数だけ同じ形）")
SIMILAR_Q = ("あなたは編集者です。下の「新しい案」が、「過去の作品」のどれかと同じ話になっていないかを見ます。"
             "人物の名前・職業・舞台が違っても、行動の流れ・決め手・結末が同じなら「同じ話」です。ジャンルの約束として共通するだけのこと（どちらも最後に相手役が罰を受ける、など）は同じ話に数えません。"
             "案ごとに、同じ話と言える過去の作品の番号と確信度（1〜5。5＝間違いなく同じ話、3＝似ているが別の話と言える、1＝別の話）を挙げます。確信度 3 以上のものだけ挙げ、無ければ「なし」と書きます。")
SIMILAR_FORMAT = ("必ずこの形式だけで答えてください（他の文は書かない）：\n"
                  "案1: 過去3（確信度 4）、過去7（確信度 3）\n案2: なし\n…（案の数だけ）")
SIMILAR_DROP = 4                                                     # この確信度以上を「同じ話」として落とす（〔案〕。人が 20〜30 組を見て合わせる）
SIMILAR_MAX_PAST = 150                                               # 比べる過去の作品の上限（同じ主ジャンルの新しい順。要約 150 字×150 本で約 2 万字）
DIGEST_BATCH = 10                                                    # 過去の作品の要約を 1 回の問い合わせにまとめる本数


def story_source(pj, limit=4000):
    """骨の要約の材料：題名・ログライン・あらすじ・各話のあらすじと、第 1 話の脚本の本文（長ければ先頭から limit 字）"""
    eps = pj.get("episodes") or []
    parts = [f"題名：{pj.get('title_ja') or ''}", f"ログライン：{pj.get('logline_ja') or ''}", f"あらすじ：{pj.get('synopsis_ja') or ''}"]
    parts += [f"第 {e.get('n')} 話：{e.get('summary_ja')}" for e in eps if (e.get("summary_ja") or "").strip()][:30]
    if eps:
        body = P.script_text_ja(pj, eps[0]).strip()
        if body:
            parts.append("脚本（第 1 話）：\n" + body[:limit])
    return "\n".join(x for x in parts if x.split("：", 1)[-1].strip())


def _source_sig(src):
    return hashlib.sha1(src.encode("utf-8")).hexdigest()[:12]


def _one_line(s):
    return re.sub(r"\s+", " ", s or "").strip()


def _parse_digests(txt, n):
    out = {}
    for m in re.finditer(r"作品(\d+)\s*[:：]\s*骨\s*[:：]\s*(.+?)\n\s*要素\s*[:：]\s*(.+?)(?=\n\s*作品\d+\s*[:：]|\Z)", txt, re.S):
        i = int(m.group(1))
        if 1 <= i <= n:
            out[i] = {"bone": _one_line(m.group(2)), "elements": _one_line(m.group(3))}
    return out


def make_digests(pjs, slug=None):
    """作品の骨の要約を作る（1 回の問い合わせに DIGEST_BATCH 本まで）。返り値 {slug: {"text", "elements", "sig", "at"}}（読めなかった作品は入らない）"""
    out = {}
    for k in range(0, len(pjs), DIGEST_BATCH):
        chunk = pjs[k:k + DIGEST_BATCH]
        srcs = [story_source(q) for q in chunk]
        body = "\n\n".join(f"【作品{i}】\n{s}" for i, s in enumerate(srcs, 1))
        got = _parse_digests(_ask(f"{DIGEST_Q}\n\n{body}\n\n{DIGEST_FORMAT}", kind="digest", slug=slug), len(chunk))
        for i, (q, s) in enumerate(zip(chunk, srcs), 1):
            if i in got:
                out[q["slug"]] = {"text": got[i]["bone"], "elements": got[i]["elements"], "sig": _source_sig(s), "at": time.time()}
    return out


def digest_fresh(pj):
    """骨の要約が今の本文から作ったものか（脚本や筋を直したら作り直す）"""
    d = pj.get("story_digest") or {}
    return bool(d.get("text")) and d.get("sig") == _source_sig(story_source(pj))


def save_digest(slug, d):
    """骨の要約を project.json の story_digest に残す（更新日時は変えない＝作品の一覧の並びを動かさない）"""
    def put(q):
        q["story_digest"] = d
    P.update_fresh(slug, put, touch=False)


def past_digests(pj, n=SIMILAR_MAX_PAST):
    """同じ主ジャンルのほかの作品の骨の要約（新しい順）。[(slug, 題名, 要約)]。要約の無い作品は入らない"""
    g = ((pj.get("settings") or {}).get("genres") or [None])[0]
    rows = []
    for f in P.PROJECTS_DIR.glob("*/project.json"):
        if f.parent.name == pj.get("slug") or f.parent.name.startswith("_"):
            continue
        try:
            q = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        d = q.get("story_digest") or {}
        if ((q.get("settings") or {}).get("genres") or [None])[0] != g or not d.get("text"):
            continue
        rows.append((q.get("created_at") or "", f.parent.name, q.get("title_ja") or "", d["text"]))
    rows.sort(reverse=True)
    return [(s, t, x) for _, s, t, x in rows[:n]]


def _parse_similar(txt, n):
    out = {i: {} for i in range(1, n + 1)}
    for m in re.finditer(r"案(\d+)\s*[:：]\s*(.+)", txt):
        i = int(m.group(1))
        if i in out:
            for k, c in re.findall(r"過去(\d+)\s*[（(]\s*確信度\s*([1-5])", m.group(2)):
                out[i][int(k)] = max(out[i].get(int(k), 0), int(c))
    return out


def _ask_similar(cands, past, slug):
    body = ("【新しい案】\n" + "\n".join(f"案{i}：{_one_line(c)}" for i, c in enumerate(cands, 1))
            + "\n\n【過去の作品】\n" + "\n".join(f"過去{i}：{x}" for i, (_, _, x) in enumerate(past, 1)))
    return _parse_similar(_ask(f"{SIMILAR_Q}\n\n{body}\n\n{SIMILAR_FORMAT}", kind="similar", slug=slug), len(cands))


def similar(cands, pj, slug=None):
    """新しい案（文の list）を過去の作品の骨と比べ、同じ話になっている案に印を付ける。返り値 [{"text", "hits": [(slug, 題名, 確信度)], "drop"}]。
    際どい案（いちばん高い確信度がちょうど SIMILAR_DROP）は過去の並びを逆にしてもう一度聞き、低いほうを採る（2 つを比べる判定は並び順で約 35% 入れ替わる）"""
    past = past_digests(pj)
    res = [{"text": c, "hits": [], "drop": False} for c in cands]
    if not past or not cands:
        return res
    a = _ask_similar(cands, past, slug)
    edge = [i for i in a if a[i] and max(a[i].values()) == SIMILAR_DROP]
    if edge:
        m = len(past)
        b = _ask_similar([cands[i - 1] for i in edge], list(reversed(past)), slug)
        for j, i in enumerate(edge, 1):
            again = {m + 1 - k: c for k, c in b.get(j, {}).items()}       # 逆に並べた番号を元の番号に戻す
            a[i] = {k: min(c, again.get(k, 0)) for k, c in a[i].items()}
    for i, r in enumerate(res, 1):
        r["hits"] = sorted(((past[k - 1][0], past[k - 1][1], c) for k, c in a.get(i, {}).items() if 1 <= k <= len(past) and c >= 3), key=lambda x: -x[2])
        r["drop"] = any(c >= SIMILAR_DROP for _, _, c in r["hits"])
    return res


# --- 視聴の点（工場の採点）：1 話の脚本と動画の自動点検の結果を読み、最後まで見て次も見たくなるかを 0〜5 で ---
WATCH_END = "（視聴の形式ここまで）"
WATCH_Q = ("あなたは縦型ショートドラマをよく見る一般の視聴者です。次は 1 話の脚本と、出来上がった動画を機械で点検した結果です。"
           "この話を最後まで見て、次の話も見たくなるかを 0〜5 の整数で答えてください（0＝途中でやめる／3＝普通のテレビドラマ並み／5＝すぐ次を見たい）。"
           "理由は筋・人物・点検で見つかった動画の粗について書く。文体・長さ・詳しさは点にしない。")
WATCH_FORMAT = "必ずこの形式だけで答えてください（他の文は書かない）：\n理由: （一言）\n点: （0〜5 の整数）\n"


def watch_score(text, checks="", slug=None, runs=1):
    """視聴の点：{point: 0〜5, reason}。読めなければ 0。runs が 2 以上なら並行に聞いて平均する（point は小数 1 桁。理由は平均に近い回）"""
    if runs > 1:
        with ThreadPoolExecutor(max_workers=runs) as ex:
            rs = list(ex.map(lambda _: watch_score(text, checks, slug), range(runs)))
        avg = round(sum(r["point"] for r in rs) / runs, 1)
        near = min(rs, key=lambda r: abs(r["point"] - avg))
        return {"point": avg, "reason": near["reason"], "runs": runs, "points": [r["point"] for r in rs]}
    txt = _ask(f"{WATCH_Q}\n\n【脚本】\n{text[:14000]}\n\n【動画の点検】\n{checks or '（特になし）'}\n\n{WATCH_FORMAT}{WATCH_END}", slug=slug)
    m = re.search(r"^\s*点\s*[:：]\s*([0-5])", txt or "", re.M)
    r = re.search(r"^\s*理由\s*[:：]\s*(.+)", txt or "", re.M)
    return {"point": int(m.group(1)) if m else 0, "reason": r.group(1).strip() if r else ""}
