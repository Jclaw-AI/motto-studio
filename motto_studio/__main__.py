import os
import re
from pathlib import Path


def _load_env_file():
    """リポジトリの .env を環境変数に読む（すでにある環境変数は上書きしない）。
    作品の置き場所などは読み込みのときに決まるので、ほかのモジュールを読む前に済ませる"""
    f = Path(__file__).resolve().parent.parent / ".env"
    if not f.is_file():
        return
    for line in f.read_text(encoding="utf-8-sig").splitlines():
        m = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", line)
        if not m or line.lstrip().startswith("#"):
            continue
        val = m.group(2).strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        if val and not os.environ.get(m.group(1)):
            os.environ[m.group(1)] = val


_load_env_file()

from .cli import main  # noqa: E402  サブコマンドの入口（.env を読んだあとで読む）

main()
