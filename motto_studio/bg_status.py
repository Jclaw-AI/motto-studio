"""接続先の様子見（届くか）を、画面の返事と切り離して裏で行う
（接続先の名前を引くのに数十秒かかることがある。様子見を画面の 2 秒ごとの問い合わせ・作品を開く処理の中で行うと、
その間、来た人の数だけ画面が止まる）。

呼ぶ側には覚えている値をすぐ返す。古くなっていれば裏で 1 本だけ取り直す（同時に何本も走らせない）"""
import threading
import time


class Background:
    def __init__(self, fetch, ttl=30, first_wait=2.0, pending=None):
        self._fetch = fetch                                             # 取り直す関数（遅くてよい・例外は自分で値にする）
        self._ttl = ttl                                                 # この秒数を過ぎたら古い
        self._first_wait = first_wait                                   # まだ一度も取れていないときだけ、この秒数は待つ
        self._pending = pending or {"configured": True, "reachable": None, "checking": True}   # 一度も取れていない間に返す値
        self._lock = threading.Lock()
        self._value = None
        self._at = 0.0
        self._done = threading.Event()                                  # 取り直しが終わったら立つ
        self._done.set()

    def _start(self):
        """取り直しを 1 本だけ始める（走っていれば何もしない）。_lock を持って呼ぶ"""
        if not self._done.is_set():
            return
        self._done.clear()
        threading.Thread(target=self._run, daemon=True, name="bg-status").start()

    def _run(self):
        try:
            val = self._fetch()
        except Exception as e:                                          # 取り直しの失敗は「届かない」として覚える
            val = {"configured": True, "reachable": False, "error": str(e)[:160]}
        with self._lock:
            self._value, self._at = val, time.time()
        self._done.set()

    def get(self, force=False, wait=None):
        """覚えている値。force=True は取り直しを待つ（状況画面の「更新」。最大 wait 秒、既定 15 秒。過ぎたら覚えている値）"""
        with self._lock:
            fresh = self._value is not None and time.time() - self._at < self._ttl
            if fresh and not force:
                return self._value
            self._start()
            first = self._value is None
        if force or first:
            self._done.wait(wait if wait is not None else (15 if force else self._first_wait))
        with self._lock:
            if self._value is None:                                     # 初回の取り直しが待ち時間内に終わらない：「確かめ中」を古い値として覚え、次からは待たずに返す
                self._value, self._at = dict(self._pending), 0.0
            return self._value

    def reset(self):
        """次の get で取り直す"""
        with self._lock:
            self._at = 0.0
