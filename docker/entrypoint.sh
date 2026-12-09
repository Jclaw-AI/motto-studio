#!/bin/sh
# Motto Studio のコンテナの起動。
#   MOTTO_ADMIN_ID・MOTTO_ADMIN_PASSWORD があり、まだユーザーが 1 人もいなければ、その管理者を作る（外から使うにはログインが要るため）
#   MOTTO_SERVE_ARGS：serve に足す引数（既定 --mock＝疑似素材・課金なし。本物で動かすときは空にする）
set -e

mkdir -p "${MOTTO_PROJECTS_DIR:-/data/projects}"

if [ -n "$MOTTO_ADMIN_ID" ] && [ -n "$MOTTO_ADMIN_PASSWORD" ]; then
  python - <<'PY'
import os
from motto_studio import auth as AUTH
if not AUTH.enabled():
    AUTH.add_user(os.environ["MOTTO_ADMIN_ID"], os.environ.get("MOTTO_ADMIN_NAME") or "admin", os.environ["MOTTO_ADMIN_PASSWORD"], admin=True)
    print(f"[entrypoint] 最初の管理者 {os.environ['MOTTO_ADMIN_ID']} を作りました", flush=True)
PY
fi

# shellcheck disable=SC2086
exec python -m motto_studio serve --host 0.0.0.0 --port 8770 --no-open $MOTTO_SERVE_ARGS
