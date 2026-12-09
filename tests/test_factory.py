"""作品の書庫と工場：物語の置き場・点の付け方・工場の段階（作る → 制作 → 点 → 直す → 公開 → 知らせる）"""
import secrets
import tempfile
import unittest
from unittest import mock

from tests.test_db_auth import fresh_dir

from motto_studio import assist as A  # noqa: E402
from motto_studio import auth as AUTH  # noqa: E402
from motto_studio import factory as FAC  # noqa: E402
from motto_studio import generation as F  # noqa: E402
from motto_studio import library as LIB  # noqa: E402
from motto_studio import notify as NT  # noqa: E402
from motto_studio import project as P  # noqa: E402
from motto_studio import publishers as PUB  # noqa: E402
from motto_studio import scoring as SC  # noqa: E402
from motto_studio import server as S  # noqa: E402

TEXT = "昔々、ある村に一人の娘がいた。" * 30


class Library(unittest.TestCase):
    def setUp(self):
        fresh_dir()
        for u in ("amy", "bob", "zed"):
            AUTH.add_user(u, u, "password1")
        AUTH.add_team("org_a", "A 社", None, members=["amy", "bob"])
        AUTH.set_org("amy", "org_a")
        AUTH.set_org("bob", "org_a")

    def test_add_visibility_and_claim(self):
        with self.assertRaises(ValueError):
            LIB.add("amy", "短い", "短すぎる")
        s1 = LIB.add("amy", "一", TEXT)
        s2 = LIB.add("amy", "二（自分だけ）", TEXT, share=False)
        self.assertEqual((s1["org"], s2["org"]), ("org_a", None))
        see = lambda u: [s["title"] for s in LIB.visible(AUTH.get_user(u))]   # noqa: E731
        self.assertEqual((sorted(see("amy")), see("bob"), see("zed")), (["一", "二（自分だけ）"], ["一"], []))
        self.assertTrue(LIB.can_see(s1, AUTH.get_user("bob")) and not LIB.can_edit(s1, AUTH.get_user("bob")))
        self.assertEqual(LIB.claim_next("bob")["title"], "一")                   # 組織で共有された物語を取れる
        self.assertEqual(LIB.claim_next("bob"), None)                            # 自分だけの物語は取れない
        self.assertEqual(LIB.claim_next("amy")["title"], "二（自分だけ）")
        self.assertIsNone(LIB.claim_next("amy"))
        with self.assertRaises(ValueError):
            LIB.delete(s1["id"])                                                 # 作っている最中は消せない

    def test_settings_limits(self):
        self.assertEqual(LIB.settings("amy")["min_score"], 80)
        with self.assertRaises(ValueError):
            LIB.save_settings("amy", {"daily_cap": 99})
        st = LIB.save_settings("amy", {"enabled": True, "daily_cap": 2, "min_score": 85})
        self.assertEqual((st["enabled"], st["daily_cap"], st["min_score"], LIB.enabled_users()), (True, 2, 85, ["amy"]))


class Scoring(unittest.TestCase):
    def test_video_part(self):
        def cut(n, result=None, video=True, status=None):
            v = {"versions": [{"path": "x.mp4", **({"verdict": {"result": result, "reason": f"理由{n}"}} if result else {})}], "selected": 0} if video else {"versions": [], "selected": None}
            if status:
                v["status"] = status
            return {"n": n, "episode": "ep1", "video": v}
        pj = {"cuts": [cut(1, "ok"), cut(2), cut(3, "retry"), cut(4, video=False), cut(5, "ok", status="gave_up")]}
        r = SC.video_part(pj, "ep1")
        self.assertEqual(r["points"], round((1 + 0.8 + 0.3 + 0 + 0) / 5 * 40, 1))
        self.assertEqual([w["n"] for w in r["weak"]], [4, 5, 3])                 # 悪い順（直す候補）
        self.assertEqual(r["weak"][2]["reason"], "理由3")


class Factory(unittest.TestCase):
    """工場の段階を、制作と採点と公開を差し替えて通しで確かめる"""

    def setUp(self):
        fresh_dir()
        self._old = (P.PROJECTS_DIR, A.MODE, F.MODE, FAC._client, S._short_view, SC.work_score, SC.story_part, S._short_fix_begin, S._short_fix_busy, S.stop_make_rest, PUB.configured, PUB.start, PUB.publishable, S._short_fix_queue, FAC._publish_ready_eps)
        FAC._publish_ready_eps = lambda run, story, st: None           # 話ごとの公開は専用の試験で（ほかの試験は全部の話ができてからの流れを見る）
        kick = mock.patch.object(FAC, "kick")                          # 裏の 1 歩を起こさない：retry_run などの裏の糸が次の試験の途中で 1 歩進め、134 で落ちた。歩みは試験が step_user で進める
        kick.start()
        self.addCleanup(kick.stop)
        P.PROJECTS_DIR = P.Path(tempfile.mkdtemp())
        A.set_mode("mock")
        F.set_mode("mock")
        AUTH.add_user("amy", "Amy", "password1")
        self.calls = {"fix": [], "pub": []}
        self.done = {"eps": True}
        self.scores = [70, 86]
        test = self

        class FakeClient:
            def call(self, method, path, body=None, timeout=60, query=None):
                import secrets
                if path.endswith("/autopilot"):
                    test.calls.setdefault("restart", []).append(body)
                    test.done["eps"] = "restarted"
                    return {}
                test.calls.setdefault("create", []).append(body)               # 作品を作る依頼（送った設定を試験で見る）
                pj = P.new_project("f" + secrets.token_hex(4), body["title"], "c", owner="amy")
                pj["settings"]["studio"] = "short"
                pj["settings"]["aspect_ratio"] = ((body or {}).get("settings") or {}).get("aspect_ratio") or "9:16"
                pj["episodes"] = [{"id": "ep1", "n": 1}]
                P.save(pj)
                return {"slug": pj["slug"], "pipeline": {"ok": True}}
        FAC._client = lambda uid: FakeClient()
        S._short_view = lambda pj: {"eps": [{"id": "ep1", "phase": {True: "done", False: "video"}.get(test.done["eps"], test.done["eps"])}], "busy": False}
        def work_score(pj, slug=None, cache=None):
            if test.ep_scores:                                        # 話ごとの点を決めた試験（[{ep: 点}, …] を 1 回ずつ）
                cur = test.ep_scores.pop(0) if len(test.ep_scores) > 1 else test.ep_scores[0]
                eps = [{"episode": ep, "n": i + 1, "total": v, "story": {"points": 30}, "video": {"points": 30, "weak": [{"n": 3 + i * 10, "score": 0.3, "reason": "余計な人が映る"}]}, "watch": {"points": 12}}
                       for i, (ep, v) in enumerate(cur.items())]
                return {"total": min(e["total"] for e in eps), "episodes": eps}
            t = test.scores.pop(0) if len(test.scores) > 1 else test.scores[0]
            return {"total": t, "episodes": [{"episode": "ep1", "n": 1, "total": t, "story": {"points": 30}, "video": {"points": 30, "weak": [{"n": 3, "score": 0.3, "reason": "余計な人が映る"}]}, "watch": {"points": 12}}]}
        self.ep_scores = []
        SC.work_score = work_score
        self.story = 30.0
        SC.story_part = lambda pj, ep, slug=None, cache=None: (cache.__setitem__(ep["id"], {"sig": "s", "story": {"points": test.story}}) if cache is not None else None) or {"points": test.story, "detail": {"心": 4}, "reasons": {}}
        S._short_fix_busy = lambda pj: False
        S.stop_make_rest = lambda slug: test.calls.setdefault("stop", []).append(slug)
        S._short_fix_begin = lambda slug, items, uid: test.calls["fix"].append(items)
        S._short_fix_queue = lambda slug, items, uid: test.calls.setdefault("queued", []).append(items)
        PUB.configured = lambda tid, pj: True                       # 発行先の設定がそろっている
        PUB.JOBS.clear()
        LIB.save_settings("amy", {"publish": True})                 # 新しい人の既定は「公開しない」なので、公開の流れを見る試験では入れる

        def start_work(slug, target=None, user=None, only=None):
            test.calls["pub"].append(slug if only is None else (slug, sorted(only)))
            PUB.JOBS[slug] = {"status": "done"}
            return {"total": 1}
        PUB.start = start_work

    def tearDown(self):
        (P.PROJECTS_DIR, ma, mf, FAC._client, S._short_view, SC.work_score, SC.story_part, S._short_fix_begin, S._short_fix_busy, S.stop_make_rest, PUB.configured, PUB.start, PUB.publishable, S._short_fix_queue, FAC._publish_ready_eps) = self._old
        A.set_mode(ma)
        F.set_mode(mf)

    def _steps(self, n=10):
        states = []
        for _ in range(n):
            r = FAC.step_user("amy")
            if r is None:
                break
            states.append(r["state"])
            if r["state"] in ("published", "stuck"):
                break
        return states

    def test_full_path_fix_then_publish_and_notify(self):
        s = LIB.add("amy", "夜勤", TEXT)
        self.assertIsNone(FAC.step_user("amy"))                                   # 止まっている間は何もしない
        LIB.save_settings("amy", {"enabled": True, "min_score": 80, "max_rounds": 2})
        NT.since("amy")
        states = self._steps()
        self.assertEqual(states, ["producing", "scoring", "fixing", "scoring", "publishing", "publishing", "published"])   # 公開は「送り始める」と「終わりを確かめる」の 2 歩
        self.assertEqual(self.calls["fix"], [[{"n": 3, "text": "余計な人が映る", "presets": ["no_extra"]}]])  # 70 点 → 点検の理由を添えて直す
        run = LIB.runs_for("amy")[0]
        self.assertEqual((run["score"], run["rounds"], len(self.calls["pub"])), (86, 1, 1))
        self.assertEqual(LIB.get(s["id"])["status"], "published")
        kinds = [n["kind"] for n in NT.since("amy", 0)["items"]]
        self.assertIn("factory_published", kinds)

    def test_stuck_when_score_never_reaches(self):
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True, "min_score": 80, "max_rounds": 1})
        self.scores = [60, 65, 65]
        states = self._steps()
        self.assertEqual(states[-1], "stuck")
        run = LIB.runs_for("amy")[0]
        self.assertIn("合格点 80 に届かない", run["reason"])
        self.assertEqual(len(self.calls["pub"]), 0)                               # 合格しなければ公開しない
        self.assertIn("factory_stuck", [n["kind"] for n in NT.since("amy", 0)["items"]])

    def test_story_gate_stops_before_video(self):
        LIB.add("amy", "弱い話", TEXT)
        LIB.add("amy", "次の話", TEXT)
        LIB.save_settings("amy", {"enabled": True, "min_score": 80})
        self.story = 15.0                                                         # 15 + 40 + 20 = 75 < 80：動画を作っても届かない
        self.assertEqual(self._steps()[-1], "stuck")
        run = LIB.runs_for("amy")[0]
        self.assertIn("動画を作る前に止めました", run["reason"])
        self.assertEqual(len(self.calls.get("stop", [])), 1)
        self.assertEqual(len(self.calls["fix"]), 0)
        self.assertEqual(LIB.count_started_today("amy"), 0)                       # 動画の前で止めた物語は 1 日の上限に数えない
        self.assertEqual(FAC.step_user("amy")["state"], "producing")             # すぐ次の物語へ

    def test_fix_same_beat_at_most_twice(self):
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True, "min_score": 80, "max_rounds": 5})
        self.scores = [70, 72, 74, 76]                                            # 点は上がり続けるが、直す候補は同じビート
        states = self._steps(20)
        self.assertEqual(states[-1], "stuck")
        self.assertEqual(len(self.calls["fix"]), 2)                               # ビート 3 は 2 回まで
        self.assertIn("どれも 2 回直しました", LIB.runs_for("amy")[0]["reason"])

    def test_fixes_every_failing_episode_and_marks_accepted(self):
        """合格点に届かない話は全部直す（1 つ目を始め、残りは順番待ち）。合格した話は直さず、その最新の回に「合格版」の印"""
        from motto_studio import shot as SH
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True, "min_score": 80, "max_rounds": 3})
        marks = []
        old = SH.mark_scores
        SH.mark_scores = lambda slug, sc, pm: marks.append((dict(sc), pm)) or {}
        try:
            self.ep_scores = [{"ep1": 60, "ep2": 70, "ep3": 85}, {"ep1": 82, "ep2": 81, "ep3": 85}]
            states = self._steps(20)
        finally:
            SH.mark_scores = old
        self.assertEqual(states[-1], "published")
        self.assertEqual(self.calls["fix"], [[{"n": 3, "text": "余計な人が映る", "presets": ["no_extra"]}]])            # 第 1 話を始める
        self.assertEqual(self.calls["queued"], [[{"n": 13, "text": "余計な人が映る", "presets": ["no_extra"]}]])        # 第 2 話は順番待ち。第 3 話（合格）は直さない
        self.assertEqual(marks[0], ({"ep1": 60, "ep2": 70, "ep3": 85}, 80))
        run = LIB.runs_for("amy")[0]
        self.assertEqual((run["rounds"], run["score"]), (1, 81))

    def test_mark_scores_one_accepted_per_episode(self):
        from motto_studio import shot as SH
        pj = P.new_project("fm" + secrets.token_hex(3), "t", "c", owner="amy")
        pj["episodes"] = [{"id": "ep1", "n": 1}, {"id": "ep2", "n": 2}]
        pj["short_rounds"] = [{"n": 1, "ep": "ep1"}, {"n": 2, "ep": "ep2"}, {"n": 3, "ep": "ep1"}]
        P.save(pj)
        SH.mark_scores(pj["slug"], {"ep1": 70, "ep2": 85}, 80)
        rs = {r["n"]: r for r in P.load(pj["slug"])["short_rounds"]}
        self.assertEqual((rs[3]["score"], rs[3].get("accepted")), (70, None))   # 最新の回に点。届かないので印なし
        self.assertEqual(rs[2]["accepted"]["score"], 85)
        P.update_fresh(pj["slug"], lambda p2: p2["short_rounds"].append({"n": 4, "ep": "ep2"}))
        SH.mark_scores(pj["slug"], {"ep2": 90}, 80)
        rs = {r["n"]: r for r in P.load(pj["slug"])["short_rounds"]}
        self.assertNotIn("accepted", rs[2])                                    # 1 話に 1 つ
        self.assertEqual(rs[4]["accepted"]["score"], 90)

    def test_stop_when_a_round_does_not_raise_the_score(self):
        """直しの回で点が上がらなければ、上限の回数まで回さずに止める（本物の試験：70→73→72→72 で 2・3 回目が空回り）"""
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True, "min_score": 80, "max_rounds": 5})
        self.scores = [70, 73, 72]
        states = self._steps(20)
        self.assertEqual(states[-1], "stuck")
        run = LIB.runs_for("amy")[0]
        self.assertEqual(run["rounds"], 2)                                        # 1 回目で上がった → 2 回目 → 下がったので止める
        self.assertIn("点が上がりませんでした", run["reason"])
        self.assertEqual(run["detail"]["round_scores"], [70, 73, 72])

    def test_stopped_restarts_with_backoff_then_stuck(self):
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True})
        self.done["eps"] = "stopped"
        self.assertEqual(FAC.step_user("amy")["state"], "producing")             # 物語を取って作り始める
        self.assertEqual(FAC.step_user("amy")["state"], "producing")             # 止まった → 1 回目はすぐ始め直す
        self.assertEqual(self.calls["restart"], [{"op": "start", "eps": ["ep1"]}])
        self.done["eps"] = "stopped"                                              # また止まった → 2 回目は 5 分待つ
        self.assertEqual(FAC.step_user("amy")["state"], "producing")
        self.assertEqual(FAC.step_user("amy")["state"], "producing")
        self.assertEqual(len(self.calls["restart"]), 1)                           # 待っている間は始め直さない
        run = LIB.runs_for("amy")[0]
        LIB.update_run(run["id"], detail=dict(run["detail"], stopped_seen=0))     # 5 分たったことにする
        FAC.step_user("amy")
        self.assertEqual(len(self.calls["restart"]), 2)
        for _ in range(FAC.RESTARTS_MAX):                                         # 上限まで止まり続けたら人の判断待ち
            self.done["eps"] = "stopped"
            FAC.step_user("amy")
            run = LIB.runs_for("amy")[0]
            if run["state"] == "stuck":
                break
            LIB.update_run(run["id"], detail=dict(run["detail"], stopped_seen=0))
            FAC.step_user("amy")
        self.assertEqual(LIB.runs_for("amy")[0]["state"], "stuck")
        self.assertEqual(len(self.calls["restart"]), FAC.RESTARTS_MAX)

    def test_continues_remaining_episodes_when_idle(self):
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True})
        self.done["eps"] = False                                                  # 話は「video」の段のまま、一括生成は動いていない
        FAC.step_user("amy")
        FAC.step_user("amy")                                                      # 空いているのを 1 回見る
        self.assertNotIn("restart", self.calls)
        run = LIB.runs_for("amy")[0]
        LIB.update_run(run["id"], detail=dict(run["detail"], idle_seen=1))        # 45 秒たったことにする
        FAC.step_user("amy")
        self.assertEqual(self.calls["restart"], [{"op": "start", "eps": ["ep1"]}])   # 残りの話を自分で頼む
        self.assertEqual(LIB.runs_for("amy")[0]["detail"]["continues"], 1)

    def test_refused_restart_keeps_reason(self):
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True})
        FAC.step_user("amy")
        orig = FAC._client

        class Refuse:
            def call(self, *a, **k):
                raise RuntimeError("その話はまだ確かめを通っていません\n- 詳しい手順")
        FAC._client = lambda uid: Refuse()
        try:
            self.done["eps"] = "stopped"
            self.assertEqual(FAC.step_user("amy")["state"], "stuck")
        finally:
            FAC._client = orig
        run = LIB.runs_for("amy")[0]
        self.assertEqual(run["reason"], "制作が止まりました")
        self.assertIn("始め直せませんでした：その話はまだ確かめを通っていません", [x["text"] for x in run["log"]])

    def test_concurrent_steps_make_one_project(self):
        import threading
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True})
        self.done["eps"] = False
        ths = [threading.Thread(target=FAC.step_user, args=("amy",)) for _ in range(4)]
        for th in ths:
            th.start()
        for th in ths:
            th.join()
        self.assertEqual(len(LIB.runs_for("amy")), 1)
        self.assertEqual(len([d for d in P.PROJECTS_DIR.iterdir() if d.is_dir()]), 1)   # 重なっても作品は 1 つ

    def test_stall_is_reported(self):
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True})
        self.done["eps"] = False
        FAC.step_user("amy")                                                      # 作り始める
        FAC.step_user("amy")                                                      # 進みを覚える
        run = LIB.runs_for("amy")[0]
        LIB.update_run(run["id"], detail=dict(run["detail"], progress=dict(run["detail"]["progress"], at=0)))
        self.assertEqual(FAC.step_user("amy")["state"], "stuck")
        self.assertIn("制作が進んでいません", LIB.runs_for("amy")[0]["reason"])

    def test_exports_episodes_before_publish(self):
        import tempfile as TF
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True})
        self.scores = [90]
        out = P.Path(TF.mkdtemp()) / "ep1_joined.mp4"
        old = (S._join_inputs, S._join_target, S._short_autojoin, FAC._srv)
        joins = []
        S._join_inputs = lambda pj, ep: (["a.mp4"], None, None)
        S._join_target = lambda pj, ep, files: out
        S._short_autojoin = lambda slug, ep_id=None: joins.append(ep_id)
        import motto_studio.shot as SHM
        old_sync = SHM.sync_round
        SHM.sync_round = lambda pj, o, files, note, ep=None: joins.append(("round", ep))
        try:
            states = [FAC.step_user("amy")["state"] for _ in range(4)]
            self.assertEqual(states, ["producing", "scoring", "publishing", "publishing"])
            self.assertEqual((joins[:1], self.calls["pub"]), (["ep1"], []))         # 書き出しが終わるまで公開しない
            out.write_bytes(b"x")
            self.assertEqual(self._steps()[-1], "published")
            self.assertIn(("round", "ep1"), joins)                                    # 回として記録してから公開
        finally:
            S._join_inputs, S._join_target, S._short_autojoin, FAC._srv = old
            SHM.sync_round = old_sync

    def test_publish_judged_by_saved_record(self):
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True})
        self.scores = [90]
        left = [[(1, 1)]]
        old = PUB.publishable
        PUB.publishable = lambda pj, target=None: left[0]
        PUB.start = lambda slug, target, user: self.calls["pub"].append(slug) or {}  # 進み具合を残さない（別のプロセスが送った・再起動した）
        try:
            for _ in range(5):
                FAC.step_user("amy")
            run = LIB.runs_for("amy")[0]
            self.assertEqual(run["state"], "publishing")                           # 送り終えた記録が無いので「公開済み」にしない
            self.assertIn("出し直します", run["log"][-1]["text"])
            left[0] = []
            self.assertEqual(self._steps()[-1], "published")
        finally:
            PUB.publishable = old

    def test_publishes_each_episode_when_done_and_passed(self):
        """話ごとの公開：できて合格した話から順に上げる。合格しない話で止まり、後ろの話は先に上げない。全部上げ終えていれば公開の段で送り直さない"""
        import motto_studio.measure as ME
        import motto_studio.shot as SHM
        FAC._publish_ready_eps = self._old[-1]
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True})
        phases = {"ep1": "done", "ep2": "done", "ep3": "video"}
        pts = {"ep1": 85, "ep2": 60, "ep3": 90}
        sent = {}
        test = self

        class Client:
            def call(self, method, path, body=None, timeout=60, query=None):
                pj = P.new_project("f" + secrets.token_hex(4), body["title"], "c", owner="amy")
                pj["episodes"] = [{"id": e, "n": i + 1} for i, e in enumerate(phases)]
                P.save(pj)
                return {"slug": pj["slug"], "pipeline": {"ok": True}}
        FAC._client = lambda uid: Client()
        S._short_view = lambda pj: {"eps": [{"id": e, "phase": p} for e, p in phases.items()], "busy": False}
        ep_score = lambda pj, ep_id, slug=None, cache=None: {"episode": ep_id, "n": int(ep_id[2:]), "total": pts[ep_id], "story": {"points": 30}, "video": {"points": 30}, "watch": {"points": 12}}   # noqa: E731

        def start_work(slug, target=None, user=None, only=None):
            test.calls["pub"].append(sorted(only or []))
            for n in only or []:
                sent[str(n)] = {"n": 1}
            P.update_fresh(slug, lambda p2: p2.__setitem__("publish", {"eps": dict(sent)}))
            return {}
        PUB.start = start_work
        with mock.patch.object(SC, "episode_score", ep_score), mock.patch.object(ME, "ensure", lambda slug, ep_id=None: {"left": 0}), \
             mock.patch.object(FAC, "_ensure_rounds", lambda run, story, eps=None: []), mock.patch.object(SHM, "mark_scores", lambda *a: {}):
            for _ in range(3):
                FAC.step_user("amy")
            self.assertEqual(self.calls["pub"], [[1]])                     # 第 1 話は合格で上げた。第 2 話は合格しないので、第 3 話より先には進まない
            run = LIB.runs_for("amy")[0]
            self.assertEqual(run["state"], "producing")
            self.assertTrue(any("第 2 話ができました：60 点" in x["text"] for x in run["log"]))
            pts["ep2"] = 88                                                # 直して合格した後、全部の話ができた
            phases["ep3"] = "done"
            with mock.patch.object(PUB, "publishable", lambda pj, target=None: [(e, 1) for e in (2, 3) if str(e) not in sent]):
                SC.work_score = lambda pj, slug=None, cache=None: {"total": 85, "episodes": [{"episode": "ep1", "n": 1, "total": 85, "story": {"points": 30}, "video": {"points": 30, "weak": []}, "watch": {"points": 12}}]}
                PUB.start = lambda slug, target, user, only=None: test.calls["pub"].append(("all", only)) or sent.update({"2": {"n": 1}, "3": {"n": 1}}) or PUB.JOBS.__setitem__(slug, {"status": "done"}) or {}
                self.assertEqual(self._steps()[-1], "published")
            self.assertEqual(self.calls["pub"][-1], ("all", None))         # 残りの話は全体の公開でまとめて送る

    def test_failing_episode_is_fixed_early_then_published(self):
        """合格しない話は全部できるのを待たずにすぐ直し、直し終えたら点を付け直して上げる"""
        import motto_studio.measure as ME
        import motto_studio.shot as SHM
        FAC._publish_ready_eps = self._old[-1]
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True, "min_score": 70})
        phases = {"ep1": "done", "ep2": "done", "ep3": "done"}
        pts = {"ep1": 75, "ep2": 66, "ep3": 80}
        sent, fixes = {}, []
        test = self

        class Client:
            def call(self, method, path, body=None, timeout=60, query=None):
                pj = P.new_project("f" + secrets.token_hex(4), body["title"], "c", owner="amy")
                pj["episodes"] = [{"id": e, "n": i + 1} for i, e in enumerate(phases)]
                P.save(pj)
                return {"slug": pj["slug"], "pipeline": {"ok": True}}
        FAC._client = lambda uid: Client()
        S._short_view = lambda pj: {"eps": [{"id": e, "phase": p} for e, p in phases.items()], "busy": True}
        ep_score = lambda pj, ep_id, slug=None, cache=None: {"episode": ep_id, "n": int(ep_id[2:]), "total": pts[ep_id], "story": {"points": 30}, "watch": {"points": 12},   # noqa: E731
                                                             "video": {"points": 30, "weak": [{"n": 12, "score": 0.3, "reason": "余計な人が映る"}]}}

        def start_work(slug, target=None, user=None, only=None):
            test.calls["pub"].append(sorted(only or []))
            for n in only or []:
                sent[str(n)] = {"n": 1}
            P.update_fresh(slug, lambda p2: p2.__setitem__("publish", {"eps": dict(sent)}))
            return {}
        PUB.start = start_work
        S._short_fix_begin = lambda slug, items, uid: fixes.append(("begin", [i["n"] for i in items])) or P.update_fresh(slug, lambda p2: p2.__setitem__("short_fix", {"active": True}))
        S._short_fix_queue = lambda slug, items, uid: fixes.append(("queue", [i["n"] for i in items]))
        with mock.patch.object(SC, "episode_score", ep_score), mock.patch.object(ME, "ensure", lambda slug, ep_id=None: {"left": 0}), \
             mock.patch.object(FAC, "_ensure_rounds", lambda run, story, eps=None: []), mock.patch.object(SHM, "mark_scores", lambda *a: {}):
            for _ in range(3):
                FAC.step_user("amy")
            self.assertEqual(self.calls["pub"], [[1]])                           # 第 1 話だけ上げ、第 2 話はすぐ直しに
            self.assertEqual(fixes, [("begin", [12])])
            run = LIB.runs_for("amy")[0]
            self.assertTrue(run["detail"]["ep_pub"]["ep2"]["fixing"])
            FAC.step_user("amy")
            self.assertEqual(len(fixes), 1)                                      # 直しの途中は待つ（二重に頼まない）
            pts["ep2"] = 74                                                      # 直し終えた
            P.update_fresh(run["slug"], lambda p2: p2.__setitem__("short_fix", {"active": False}))
            FAC.step_user("amy")
            self.assertEqual(self.calls["pub"][-1], [2, 3])                      # 付け直して合格 → 後ろの話といっしょに上げる

    def test_pause_keeps_project_and_resume_continues(self):
        """止める：一括生成を止めて回を paused に（工場は進めない）。続ける：止めた所から（同じ作品のまま）"""
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True})
        self.done["eps"] = "video"
        FAC.step_user("amy")
        run = LIB.runs_for("amy")[0]
        self.assertEqual(run["state"], "producing")
        slug = run["slug"]
        FAC.pause_run(run["id"], by="amy")
        self.assertIn(slug, self.calls["stop"])
        run = LIB.get_run(run["id"])
        self.assertEqual(run["state"], "paused")
        self.assertEqual(FAC.step_user("amy"), None)                          # 止めた回は工場が進めない
        with self.assertRaises(ValueError):
            FAC.pause_run(run["id"])
        self.done["eps"] = "stopped"                                          # 止めたので全自動は止まっている
        LIB.update_run(run["id"], detail=dict(LIB.get_run(run["id"])["detail"], progress={"sig": "x", "at": 0}))   # 止める前の「進み」の記録が古い
        FAC.resume_run(run["id"], by="amy")
        self.assertNotIn("progress", LIB.get_run(run["id"])["detail"])       # 続けたら数え直す（止めていた間は進んでいないに数えない）
        run = LIB.get_run(run["id"])
        self.assertEqual((run["state"], run["slug"]), ("producing", slug))   # 同じ作品のまま
        FAC.step_user("amy")
        self.assertTrue(self.calls.get("restart"))                            # 止まった話から始め直す

    def test_factory_projects_get_factory_budget(self):
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True})
        FAC.step_user("amy")
        run = LIB.runs_for("amy")[0]
        self.assertEqual(P.load(run["slug"])["settings"]["budget_usd"], FAC.FACTORY_BUDGET_USD)

    def test_factory_projects_use_latest_framework(self):
        """工場は作り始める欄の既定と同じ版（隠していない元からある版のうち一番新しい版）で作る。隠した版は使わない"""
        from motto_studio import framework as FW
        latest = FW.default_for("short")["id"]
        self.assertEqual(latest, FW.list_frameworks()[0]["id"])                 # 画面の既定（先頭）と同じ
        FW.set_hidden(latest, True)
        try:
            if FW.default_for("short") is None:                                   # 同梱の版が 1 つだけ：隠すと版なしで作る
                LIB.add("amy", "夜勤", TEXT)
                LIB.save_settings("amy", {"enabled": True})
                FAC.step_user("amy")
                self.assertNotIn("framework", self.calls["create"][0]["settings"])
                return
            LIB.add("amy", "夜勤", TEXT)
            LIB.save_settings("amy", {"enabled": True})
            FAC.step_user("amy")
            got = self.calls["create"][0]["settings"]["framework"]
            self.assertNotEqual(got, latest)
            self.assertEqual(got, FW.default_for("short")["id"])
        finally:
            FW.set_hidden(latest, False)

    def test_pause_all_and_resume_all(self):
        """一括で止める：工場を切り、動いている制作をすべて止める。一括で続ける：全部戻して工場を入れる"""
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True})
        self.done["eps"] = "video"
        FAC.step_user("amy")
        r = FAC.pause_all("amy")
        self.assertEqual((r["paused"], LIB.settings("amy")["enabled"], len(LIB.active_runs("amy")), len(LIB.paused_runs("amy"))), (1, False, 0, 1))
        r = FAC.resume_all("amy")
        self.assertEqual((r["resumed"], LIB.settings("amy")["enabled"], len(LIB.active_runs("amy"))), (1, True, 1))

    def test_script_review_failures_are_fixed_automatically(self):
        """評審に続けて通らない話は、人に渡す前に 1 時間待ってアシストに抜けを渡して直させ、止めた話から続ける（2 回まで）"""
        import time as T
        from motto_studio import judge as JG
        from motto_studio import assist as A
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True})
        self.done["eps"] = "script"
        sent = []
        test = self

        class Client:
            def call(self, method, path, body=None, timeout=60, query=None):
                if path.endswith("/assist/send"):
                    sent.append(body["text"])
                    return {}
                if path.endswith("/autopilot"):
                    test.calls.setdefault("restart", []).append(body)
                    return {}
                pj = P.new_project("f" + secrets.token_hex(4), body["title"], "c", owner="amy")
                pj["episodes"] = [{"id": "ep1", "n": 1}]
                P.save(pj)
                return {"slug": pj["slug"], "pipeline": {"ok": True}}
        FAC._client = lambda uid: Client()
        last = {"kind": "novel_check", "ep": "ep1", "at": T.time() - 4000, "gaps": ["お駒がなぜ部屋にいたか", "金吾が誰か"]}
        with mock.patch.object(JG, "fail_streak", return_value=6), mock.patch.object(JG, "runs", return_value=[last]), mock.patch.object(A, "running", return_value=False):
            FAC.step_user("amy")                                           # 作る
            r = FAC.step_user("amy")                                       # 評審 6 回 → 待つ（もう 1 時間たっている）
            self.assertEqual((r["state"], r["detail"]["resume"]), ("waiting", "script_fix"))
            self.assertEqual(FAC.step_user("amy")["state"], "script_fix")  # 待ち終わり → 直しへ
            FAC.step_user("amy")                                           # アシストに頼む
            self.assertTrue(sent and "お駒がなぜ部屋にいたか" in sent[0] and "金吾が誰か" in sent[0])
            run = LIB.runs_for("amy")[0]
            LIB.update_run(run["id"], detail=dict(run["detail"], script_fix_sent=T.time() - 120))
            r = FAC.step_user("amy")                                       # アシストが終えた → 制作へ
            self.assertEqual((r["state"], r["detail"]["script_fix"]), ("producing", {"ep1": 1}))
            r = FAC.step_user("amy")                                       # まだ通らない → 2 回目の直し
            self.assertEqual(r["detail"].get("resume"), "script_fix")
            run = LIB.runs_for("amy")[0]
            LIB.update_run(run["id"], state="producing", detail=dict(run["detail"], script_fix={"ep1": 2}))
            r = FAC.step_user("amy")                                       # 2 回直しても通らない → 人に渡す
            self.assertEqual(r["state"], "stuck")

    def test_within_grace_after_fixes_is_published(self):
        """直しを使い切っても合格点に届かないが、あと 5 点以内なら上げる。5 点より離れていれば今までどおり人に渡す"""
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True, "min_score": 80, "max_rounds": 1})
        self.scores = [74, 76, 76]
        states = self._steps()
        self.assertEqual(states[-1], "published")
        run = LIB.runs_for("amy")[0]
        self.assertTrue(any("5 点以内なので上げます" in x["text"] for x in run["log"]))
        self.assertEqual(len(self.calls["pub"]), 1)

    def test_failing_episode_within_grace_after_early_fixes_is_published(self):
        """話ごと：早めの直しを使い切って合格点まであと 5 点以内なら上げ、後ろの話も続けて上げる"""
        import motto_studio.measure as ME
        import motto_studio.shot as SHM
        FAC._publish_ready_eps = self._old[-1]
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True, "min_score": 70})
        phases = {"ep1": "done", "ep2": "done"}
        pts = {"ep1": 75, "ep2": 67}
        sent = {}
        test = self

        class Client:
            def call(self, method, path, body=None, timeout=60, query=None):
                pj = P.new_project("f" + secrets.token_hex(4), body["title"], "c", owner="amy")
                pj["episodes"] = [{"id": e, "n": i + 1} for i, e in enumerate(phases)]
                P.save(pj)
                return {"slug": pj["slug"], "pipeline": {"ok": True}}
        FAC._client = lambda uid: Client()
        S._short_view = lambda pj: {"eps": [{"id": e, "phase": p} for e, p in phases.items()], "busy": True}
        ep_score = lambda pj, ep_id, slug=None, cache=None: {"episode": ep_id, "n": int(ep_id[2:]), "total": pts[ep_id], "story": {"points": 30}, "watch": {"points": 12}, "video": {"points": 30, "weak": []}}   # noqa: E731

        def start_work(slug, target=None, user=None, only=None):
            test.calls["pub"].append(sorted(only or []))
            for n in only or []:
                sent[str(n)] = {"n": 1}
            P.update_fresh(slug, lambda p2: p2.__setitem__("publish", {"eps": dict(sent)}))
            return {}
        PUB.start = start_work
        with mock.patch.object(SC, "episode_score", ep_score), mock.patch.object(ME, "ensure", lambda slug, ep_id=None: {"left": 0}), \
             mock.patch.object(FAC, "_ensure_rounds", lambda run, story, eps=None: []), mock.patch.object(SHM, "mark_scores", lambda *a: {}):
            for _ in range(4):
                FAC.step_user("amy")
        self.assertEqual(self.calls["pub"][-1], [2])                         # 直す所が無い（nofix）・67 点は 70 まであと 3 点 → 上げる

    def test_trial_episodes_hold_then_continue(self):
        """試しに先の数話だけ作って止め、人が「あと N 話」か「最後まで」を選ぶ"""
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True, "trial_eps": 2})
        phases = {"ep1": "done", "ep2": "done", "ep3": "video", "ep4": "script"}
        test = self

        class Client:
            def call(self, method, path, body=None, timeout=60, query=None):
                if path.endswith("/autopilot"):
                    test.calls.setdefault("restart", []).append(body)
                    return {}
                pj = P.new_project("f" + secrets.token_hex(4), body["title"], "c", owner="amy")
                pj["episodes"] = [{"id": e, "n": i + 1} for i, e in enumerate(phases)]
                P.save(pj)
                return {"slug": pj["slug"], "pipeline": {"ok": True}}
        FAC._client = lambda uid: Client()
        S._short_view = lambda pj: {"eps": [{"id": e, "phase": p} for e, p in phases.items()], "busy": True}
        FAC.step_user("amy")
        r = FAC.step_user("amy")
        self.assertEqual(r["state"], "trial_hold")                          # 2 話できた → 止めて待つ
        self.assertIn(r["slug"], self.calls["stop"])
        self.assertIn("factory_trial", [n["kind"] for n in NT.since("amy", 0)["items"]])
        self.assertEqual(FAC.step_user("amy")["state"], "trial_hold")       # 待っている間は進めない
        FAC.continue_trial(r["id"], more=1)                                 # あと 1 話
        self.assertEqual(LIB.get_run(r["id"])["state"], "producing")
        phases["ep3"] = "done"
        self.assertEqual(FAC.step_user("amy")["state"], "trial_hold")       # 3 話でまた止まる
        FAC.continue_trial(r["id"])                                         # 最後まで
        phases["ep4"] = "video"
        self.assertEqual(FAC.step_user("amy")["state"], "producing")        # もう止めない

    def test_hold_cancels_pending_video_requests(self):
        """試し・第 n 話で止めたら、先の話のために後端へ出した動画の依頼も取り消す。できた話のビートは残す"""
        pj = P.new_project("f" + secrets.token_hex(4), "t", "c", owner="amy")
        pj["episodes"] = [{"id": "ep1", "n": 1}, {"id": "ep2", "n": 2}]
        pj["cuts"] = [{"n": 1, "episode": "ep1", "video": {"pending": [{"request_id": "openai:a"}]}},
                      {"n": 2, "episode": "ep2", "video": {"pending": [{"request_id": "openai:b"}]}}]
        P.save(pj)
        gone = []
        with mock.patch.object(F, "cancel", lambda rid: gone.append(rid) or True), mock.patch.object(S, "stop_make_rest", lambda slug: None):
            self.assertEqual(FAC._stop_generation(pj["slug"], keep_eps={"ep1"}), 1)
        self.assertEqual(gone, ["openai:b"])
        P.update_fresh(pj["slug"], lambda p2: p2.__setitem__("short_fix", {"active": True, "ep": "ep1"}))
        stopped = []
        with mock.patch.object(F, "cancel", lambda rid: True), mock.patch.object(S, "stop_make_rest", lambda slug: stopped.append(slug)):
            FAC._stop_generation(pj["slug"], keep_eps={"ep1"})
        self.assertEqual(stopped, [])                                         # できた話の直しの最中は止めない

    def test_later_episodes_scored_while_first_blocked(self):
        """前の話が合格しなくても、できた後ろの話も点を付けて直す。上げるのは話の順のまま"""
        import motto_studio.measure as ME
        import motto_studio.shot as SHM
        FAC._publish_ready_eps = self._old[-1]
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True, "min_score": 70, "max_rounds": 2})
        phases = {"ep1": "done", "ep2": "done", "ep3": "done"}
        pts = {"ep1": 61, "ep2": 75, "ep3": 60}
        fixes = []

        class Client:
            def call(self, method, path, body=None, timeout=60, query=None):
                pj = P.new_project("f" + secrets.token_hex(4), body["title"], "c", owner="amy")
                pj["episodes"] = [{"id": e, "n": i + 1} for i, e in enumerate(phases)]
                P.save(pj)
                return {"slug": pj["slug"], "pipeline": {"ok": True}}
        FAC._client = lambda uid: Client()
        S._short_view = lambda pj: {"eps": [{"id": e, "phase": p} for e, p in phases.items()], "busy": True}
        ep_score = lambda pj, ep_id, slug=None, cache=None: {"episode": ep_id, "n": int(ep_id[2:]), "total": pts[ep_id], "story": {"points": 30}, "watch": {"points": 12},   # noqa: E731
                                                             "video": {"points": 30, "weak": [{"n": int(ep_id[2:]) * 10, "score": 0.3, "reason": "余計な人が映る"}]}}
        PUB.start = lambda slug, target, user, only=None: self.calls["pub"].append(sorted(only or [])) or {}
        S._short_fix_begin = lambda slug, items, uid: fixes.append([i["n"] for i in items]) or P.update_fresh(slug, lambda p2: p2.__setitem__("short_fix", {"active": True, "ep": "ep%d" % (items[0]["n"] // 10)}))
        S._short_fix_queue = lambda slug, items, uid: fixes.append(("queue", [i["n"] for i in items]))
        r = FAC.step_user("amy")
        LIB.update_run(r["id"], detail=dict(LIB.get_run(r["id"])["detail"], ep_pub={"ep1": {"total": 61, "fix_round": 2}}))   # 第 1 話は直しを使い切った
        with mock.patch.object(SC, "episode_score", ep_score), mock.patch.object(ME, "ensure", lambda slug, ep_id=None: {"left": 0}), \
             mock.patch.object(FAC, "_ensure_rounds", lambda run, story, eps=None: []), mock.patch.object(SHM, "mark_scores", lambda *a: {}):
            FAC.step_user("amy")
        rec = LIB.get_run(r["id"])["detail"]["ep_pub"]
        self.assertEqual(rec["ep2"]["total"], 75)                                # 後ろの話にも点を付ける
        self.assertEqual(rec["ep3"]["total"], 60)
        self.assertEqual(fixes, [[30]])                                          # 合格しない第 3 話を直す（1 話ずつ）
        self.assertEqual(self.calls["pub"], [])                                  # 第 1 話が上がるまで、第 2 話は上げない

    def test_fix_again(self):
        """自動の直しの回数は工場の設定に合わせ、使い切っても「もう一度直す」で直せる"""
        self.assertEqual(FAC._early_limit({"max_rounds": 3}, {}), 3)
        self.assertEqual(FAC._early_limit({"max_rounds": 1}, {"extra": 1}), FAC.EARLY_FIX_ROUNDS + 1)
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True})

        class Client:
            def call(self, method, path, body=None, timeout=60, query=None):
                if path.endswith("/autopilot"):
                    return {}
                pj = P.new_project("f" + secrets.token_hex(4), body["title"], "c", owner="amy")
                pj["episodes"] = [{"id": "ep1", "n": 1}, {"id": "ep2", "n": 2}]
                pj["cuts"] = [{"n": 1, "episode": "ep1"}, {"n": 2, "episode": "ep2"}]
                P.save(pj)
                return {"slug": pj["slug"], "pipeline": {"ok": True}}
        FAC._client = lambda uid: Client()
        S._short_view = lambda pj: {"eps": [{"id": "ep1", "phase": "done"}, {"id": "ep2", "phase": "script"}], "busy": True}
        r = FAC.step_user("amy")
        LIB.update_run(r["id"], detail=dict(LIB.get_run(r["id"])["detail"], ep_pub={"ep1": {"total": 61, "fix_round": 3, "nofix": True}}, fix_attempts={"1": 2, "2": 1}))
        FAC.fix_again(r["id"], by="amy")
        d = LIB.get_run(r["id"])["detail"]
        self.assertEqual(d["ep_pub"]["ep1"]["extra"], 1)
        self.assertNotIn("nofix", d["ep_pub"]["ep1"])
        self.assertEqual(d["fix_attempts"], {"2": 1})                        # 第 1 話のビートだけ数え直す
        LIB.update_run(r["id"], detail=dict(d, ep_pub={"ep1": {"total": 61, "fixing": True}}))
        with self.assertRaises(ValueError):
            FAC.fix_again(r["id"])                                            # 直している最中は頼めない

    def test_stop_at_episode(self):
        """生産中の作品を「第 n 話で止める」"""
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True})
        phases = {"ep1": "done", "ep2": "video", "ep3": "script"}

        class Client:
            def call(self, method, path, body=None, timeout=60, query=None):
                if path.endswith("/autopilot"):
                    return {}
                pj = P.new_project("f" + secrets.token_hex(4), body["title"], "c", owner="amy")
                pj["episodes"] = [{"id": e, "n": i + 1} for i, e in enumerate(phases)]
                P.save(pj)
                return {"slug": pj["slug"], "pipeline": {"ok": True}}
        FAC._client = lambda uid: Client()
        S._short_view = lambda pj: {"eps": [{"id": e, "phase": p} for e, p in phases.items()], "busy": True}
        r = FAC.step_user("amy")
        self.assertEqual(r["state"], "producing")                           # 止める話が無ければ続ける
        FAC.set_stop_at(r["id"], 2)
        self.assertEqual(FAC.step_user("amy")["state"], "producing")        # 第 2 話がまだ
        phases["ep2"] = "done"
        r = FAC.step_user("amy")
        self.assertEqual(r["state"], "trial_hold")
        self.assertIn("指定の第 2 話", r["reason"])
        self.assertEqual(LIB.category(r), "trial")
        FAC.continue_trial(r["id"])
        self.assertNotIn("stop_at", LIB.get_run(r["id"])["detail"])
        r2 = LIB.get_run(r["id"])
        FAC.set_stop_at(r2["id"], 0)                                        # 外す
        self.assertTrue(LIB.get_run(r2["id"])["detail"]["trial_off"])
        LIB.update_run(r2["id"], state="stuck", reason="x")
        with self.assertRaises(ValueError):
            FAC.set_stop_at(r2["id"], 3)                                    # 要対応の作品には付けない

    def test_target_eps(self):
        """試しの作品は、今作る話を試しの数で数える（総覧の「21 集」→ 3 部×3 集＝9）"""
        run = {"user": "amy", "detail": {}}
        self.assertEqual(FAC.target_eps(run, 7, {"trial_eps": 3}), 3)
        self.assertEqual(FAC.target_eps(run, 2, {"trial_eps": 3}), 2)
        self.assertEqual(FAC.target_eps(run, 7, {"trial_eps": 0}), 7)
        self.assertEqual(FAC.target_eps({"user": "amy", "detail": {"trial_until": 5}}, 7, {"trial_eps": 3}), 5)
        self.assertEqual(FAC.target_eps({"user": "amy", "detail": {"trial_off": True}}, 7, {"trial_eps": 3}), 7)

    def test_categories(self):
        """工場の制作の分け方"""
        c = lambda st, reason="": LIB.category({"state": st, "reason": reason})   # noqa: E731
        self.assertEqual([c("producing"), c("waiting"), c("script_fix"), c("trial_hold"), c("paused"), c("published"), c("withdrawn")],
                         ["running", "running", "running", "trial", "paused", "done", "withdrawn"])
        self.assertEqual(c("stuck", "3 回直しても…"), "attention")
        self.assertEqual(c("stuck", "合格しました（公開しない設定です）"), "done")

    def test_story_landscape(self):
        """物語ごとに向きを決められる。横 16:9 の作品は作品も 16:9 で作り、公開も同じ設定に従う"""
        a = LIB.add("amy", "横の話", TEXT)
        LIB.set_aspect(a["id"], "16:9")
        LIB.save_settings("amy", {"enabled": True})
        r = FAC.step_user("amy")
        self.assertEqual(r["detail"]["aspect"], "16:9")
        self.assertEqual(P.aspect_of(P.load(r["slug"])), "16:9")
        seen = {}
        with mock.patch.dict(FAC.STEPS, {"producing": lambda run, story, st: seen.update(st)}):
            FAC.step_user("amy")
        self.assertTrue(seen["publish"])                                      # 横の作品も工場の設定どおり公開する
        with self.assertRaises(ValueError):
            LIB.set_aspect(a["id"], "9:16")                                   # 作り始めた物語は変えられない
        self.assertEqual(LIB.aspect_of(LIB.add("amy", "縦の話", TEXT)), "9:16")

    def test_retry_stuck_and_pause_all_skips_trial(self):
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True})
        self.done["eps"] = "video"
        r = FAC.step_user("amy")
        LIB.update_run(r["id"], state="stuck", reason="3 回直しても届きません")
        FAC.retry_run(r["id"])
        self.assertEqual(LIB.get_run(r["id"])["state"], "producing")
        with self.assertRaises(ValueError):
            FAC.retry_run(r["id"])                                            # 生産中はもう一度にできない
        LIB.update_run(r["id"], state="trial_hold")
        self.assertEqual(FAC.pause_all("amy")["paused"], 0)                   # 試しで止めている回は全部止めるに入れない
        self.assertEqual(LIB.get_run(r["id"])["state"], "trial_hold")

    def test_presets_for(self):
        self.assertEqual(SC.presets_for("カメラ目線になっている"), ["no_lens"])
        self.assertEqual(SC.fix_items([{"n": 1, "reason": "x"}, {"n": 2, "reason": "y"}], {"1": 2}), [{"n": 2, "text": "y", "presets": []}])

    def test_continuous_no_daily_cap(self):
        """数を決めず、ずっと作る：1 日の上限の設定は使わない"""
        for i in range(3):
            LIB.add("amy", f"話{i}", TEXT)
        LIB.save_settings("amy", {"enabled": True, "daily_cap": 1})
        self.scores = [90, 90, 90]
        for _ in range(3):
            self._steps()
        self.assertEqual(len(self.calls["pub"]), 3)

    def test_no_video_model_means_no_start(self):
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True})
        F.set_mode("real")
        try:
            self.assertIsNone(FAC.step_user("amy"))                               # 動画モデルが無いと物語を取らない
        finally:
            F.set_mode("mock")
        self.assertEqual(LIB.visible(AUTH.get_user("amy"))[0]["status"], "new")

    def _run_story(self, title):
        s = LIB.add("amy", title, TEXT)
        LIB.save_settings("amy", {"enabled": True})
        r = FAC.step_user("amy")
        self.assertEqual(r["state"], "producing")
        return s, r

    def test_script_review_returns_after_three_fails(self):
        """脚本の評審に続けて通らない話は、まず自動で直させ、自動の直しを使い切っても通らなければ物語を戻す（書庫に入れない）"""
        from motto_studio import judge as JG
        self.done["eps"] = False
        s, r = self._run_story("戻す話")
        for i in range(FAC.SCRIPT_REVIEW_ROUNDS):
            JG.log_run(r["slug"], "novel_check", ep="ep1", sig="x", gaps=[f"抜け{i}"], **{"pass": False})
        r = FAC.step_user("amy")
        self.assertEqual((r["state"], r["detail"]["resume"]), ("waiting", "script_fix"))   # まず自動で直す
        LIB.update_run(r["id"], state="producing", detail=dict(r["detail"], script_fix={"ep1": FAC.SCRIPT_FIX_CYCLES}))
        r = FAC.step_user("amy")
        self.assertEqual(r["state"], "stuck")
        self.assertIn("審査で戻しました", r["reason"])
        self.assertEqual(LIB.get(s["id"])["status"], "returned")
        self.assertTrue(self.calls.get("stop"))

    def test_waits_for_resources_and_resumes(self):
        """資源が足りなくて止まったら、人を待たずに待ち、戻ったら止まった話から続ける"""
        self.done["eps"] = False
        s, r = self._run_story("待つ話")
        blocked = {"why": "Claude の利用枠の上限（11-12 20:00 に回復）"}
        old = FAC._blocked
        FAC._blocked = lambda uid: blocked["why"]
        try:
            self.done["eps"] = "stopped"
            r = FAC.step_user("amy")
            self.assertEqual(r["state"], "waiting")
            self.assertEqual(r["detail"]["resume"], "producing")
            self.assertEqual(FAC.step_user("amy")["state"], "waiting")             # まだ足りない
            blocked["why"] = None
            r = FAC.step_user("amy")
            self.assertEqual(r["state"], "producing")
            self.assertTrue(self.calls.get("restart"))                            # 止まった話から始め直す
            self.assertEqual(r["detail"]["restarts"], 0)                           # 待った分は始め直しの回数に数えない
        finally:
            FAC._blocked = old

    def test_second_story_starts_when_first_reaches_video(self):
        """流水線：動いている回が動画の段階に入ったら、次の物語の脚本を書き始める（同時に PARALLEL_MAX 本まで）"""
        self.done["eps"] = False
        LIB.add("amy", "一", TEXT)
        LIB.add("amy", "二", TEXT)
        LIB.add("amy", "三", TEXT)
        LIB.save_settings("amy", {"enabled": True})
        FAC.step_user("amy")                                                       # 一を取る
        self.assertEqual(len(LIB.active_runs("amy")), 1)
        FAC.step_user("amy")                                                       # 一が動画の段階 → 二を取る
        FAC.step_user("amy")
        self.assertEqual(len(LIB.active_runs("amy")), FAC.PARALLEL_MAX)
        self.assertEqual(sorted(LIB.get(r["story"])["title"] for r in LIB.active_runs("amy")), ["一", "二"])

    def test_candidates_are_not_used_until_picked(self):
        LIB.add("amy", "池の話", TEXT, status="candidate")
        LIB.save_settings("amy", {"enabled": True})
        self.assertIsNone(FAC.step_user("amy"))
        sid = LIB.visible(AUTH.get_user("amy"))[0]["id"]
        LIB.set_status(sid, "new")
        self.assertEqual(FAC.step_user("amy")["state"], "producing")

    def test_parallel_cap_and_video_backend(self):
        """資源は動画の後端 1 つだけ。使えれば PARALLEL_MAX 本まで、使えなければ新しく取らない"""
        run = {"slug": None, "detail": {}}
        with mock.patch.object(FAC, "_video_open", return_value=True):
            self.assertTrue(FAC._has_slot([]))
            self.assertTrue(FAC._has_slot([run] * (FAC.PARALLEL_MAX - 1)))
            self.assertFalse(FAC._has_slot([run] * FAC.PARALLEL_MAX))
        with mock.patch.object(FAC, "_video_open", return_value=False):
            self.assertFalse(FAC._has_slot([]))

    def test_new_drama_is_shot_without_resource_choice(self):
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True})
        sent = {}
        old = FAC._client

        class Spy:
            def call(self, method, path, body=None, timeout=60, query=None):
                if path == "/api/v1/projects":
                    sent.update(body["settings"])
                return old("amy").call(method, path, body, timeout, query)
        FAC._client = lambda uid: Spy()
        try:
            r = FAC.step_user("amy")
        finally:
            FAC._client = old
        self.assertEqual(sent.get("studio"), "short")
        self.assertNotIn("no_h3_fallback", sent)
        self.assertNotIn("studio", r["detail"])

    def test_progress_webhook_events(self):
        """節目（始めた・完成した・公開した）を進み具合の Webhook へ送る"""
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True})
        self.scores = [90]
        events = []
        from motto_studio import webhook as WH
        with mock.patch.object(WH, "push", lambda ev, payload: events.append((ev, payload.get("title")))):
            self._steps()
        self.assertEqual([e for e, _ in events], ["started", "completed", "published"])
        self.assertEqual(events[0][1], "夜勤")

    def test_stuck_sends_event_and_publish_off_by_default(self):
        """新しい人の既定は公開しない。止まったら stuck を送る"""
        self.assertFalse(LIB.DEFAULTS["publish"])
        self.assertFalse(LIB.settings("nobody")["publish"])
        self.assertEqual(LIB.settings("nobody")["publisher"], "local")
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True, "publish": False})
        self.scores = [90]
        events = []
        from motto_studio import webhook as WH
        with mock.patch.object(WH, "push", lambda ev, payload: events.append(ev)):
            states = self._steps()
        self.assertEqual(states[-1], "stuck")                                 # 合格したが公開しない設定
        self.assertEqual(self.calls["pub"], [])
        self.assertEqual(events, ["started", "completed"])

    def test_missing_publisher_config_is_stuck(self):
        LIB.add("amy", "夜勤", TEXT)
        LIB.save_settings("amy", {"enabled": True, "publisher": "webhook"})
        self.scores = [90]
        PUB.configured = self._old[10]                                         # 本物の判定（MOTTO_PUBLISH_WEBHOOK が無い）
        with mock.patch.dict("os.environ", {"MOTTO_PUBLISH_WEBHOOK": ""}):
            states = self._steps()
        self.assertEqual(states[-1], "stuck")
        self.assertIn("設定がそろっていない", LIB.runs_for("amy")[0]["reason"])
        with self.assertRaises(ValueError):
            LIB.save_settings("amy", {"publisher": "nope"})

if __name__ == "__main__":
    unittest.main()


class OriginalStory(unittest.TestCase):
    """原作から作る作品：物語の点は原作の全文で 1 回（話ごとに採点しない）"""

    def test_one_score_for_all_episodes(self):
        fresh_dir()
        old = (P.PROJECTS_DIR, SC.JG.score_outline_avg)
        P.PROJECTS_DIR = P.Path(tempfile.mkdtemp())
        calls = []
        SC.JG.score_outline_avg = lambda text, genres=None, slug=None, **k: calls.append(text) or {"points": {"心": 4, "予想": 3, "納得": 4, "先": 3}, "flags": {}, "reasons": {}, "total": 14}
        try:
            pj = P.new_project("orig9", "題", "c")
            pj["settings"].update(from_original=True, studio="short")
            pj["episodes"] = [{"id": "ep1", "n": 1}, {"id": "ep1_2", "n": 2}]
            P.save(pj)
            f = P.PROJECTS_DIR / "orig9" / P.ORIGINAL_FILE
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("原作の本文。" * 50, encoding="utf-8")
            pj = P.load("orig9")
            self.assertTrue(P.is_original(pj))
            cache = {}
            a = SC.story_part(pj, pj["episodes"][0], "orig9", cache)
            b = SC.story_part(pj, pj["episodes"][1], "orig9", cache)
            self.assertEqual((a["points"], b["points"], a["source"], len(calls)), (28.0, 28.0, "original", 1))
            self.assertIn("原作の本文。", calls[0])
        finally:
            P.PROJECTS_DIR, SC.JG.score_outline_avg = old
