"""関数の中の import の置き場所の点検（if の枝の中だけで import した名前をほかの枝で使うと UnboundLocalError になり、
その関数が丸ごと止まる）。
関数の中で「ある枝の中だけ」で import した名前を、その枝の外で使っていれば失敗にする（関数の頭で import すれば通る）。"""
import ast
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent / "Motto Studio"


def _problems(src, fname):
    tree = ast.parse(src)
    out = []
    for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        top_imports = set()
        for st in fn.body:                                            # 関数の頭（どの枝にも入っていない文）での import
            if isinstance(st, (ast.Import, ast.ImportFrom)):
                top_imports |= {(a.asname or a.name).split(".")[0] for a in st.names}
        nested = {}                                                   # 名前 → それを import した枝の文（関数の body の直下の文）
        for st in fn.body:
            if isinstance(st, (ast.Import, ast.ImportFrom)):
                continue
            if isinstance(st, ast.Try) and any(isinstance(x, (ast.Import, ast.ImportFrom)) for x in st.body):
                continue                                              # try: import X / except ImportError: return …（入っていなければ先へ進まない形）は通す
            for sub in ast.walk(st):
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) and sub is not st:
                    continue
                if isinstance(sub, (ast.Import, ast.ImportFrom)):
                    for a in sub.names:
                        nm = (a.asname or a.name).split(".")[0]
                        if nm not in top_imports:
                            nested.setdefault(nm, []).append(sub)
        if not nested:
            continue
        for nm, imps in nested.items():
            # その名前を読む所が、import した文と同じ「枝」（同じ if／try の本体）に入っているか
            blocks = []
            for imp in imps:
                for node in ast.walk(fn):
                    for field in ("body", "orelse", "finalbody", "handlers"):
                        seq = getattr(node, field, None)
                        if isinstance(seq, list) and imp in seq:
                            blocks.append(seq)
            loads = [n for n in ast.walk(fn) if isinstance(n, ast.Name) and n.id == nm and isinstance(n.ctx, ast.Load)]
            for ld in loads:
                inside = any(any(ld in list(ast.walk(s)) for s in seq) for seq in blocks)
                if not inside:
                    out.append(f"{fname}:{ld.lineno} {fn.name}() で '{nm}' を、import した枝の外で使っています（関数の頭で import してください）")
    return out


class LocalImports(unittest.TestCase):
    def test_no_branch_only_imports_used_elsewhere(self):
        bad = []
        for f in sorted(ROOT.rglob("*.py")):
            bad += _problems(f.read_text(encoding="utf-8"), str(f.relative_to(ROOT.parent)))
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
