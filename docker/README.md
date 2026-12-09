# Docker で動かす

```bash
cp .env.example .env        # API キーなどを書く
docker compose up -d
open http://localhost:8770/
```

- 既定は `--mock`（疑似素材・課金なし）です。本物の API に送るときは `.env` に `MOTTO_SERVE_ARGS=` （空）と書いて起動し直してください。
- 最初の管理者は `.env` の `MOTTO_ADMIN_ID` と `MOTTO_ADMIN_PASSWORD` で作られます（ユーザーが 1 人もいないときだけ）。
- データ（DB・作品・暗号鍵）はボリューム `motto-data` の `/data` にあります。`docker compose down -v` で全部消えます。
- 外から見せるときは、HTTPS のリバースプロキシの後ろに置き、`MOTTO_SERVE_ARGS` に `--proxy` を足してください（ログインの cookie に `Secure` が付き、来た人の IP を `X-Forwarded-For` から取ります）。
- 受け付ける住所とポートは `MOTTO_BIND`（既定 `127.0.0.1`）と `MOTTO_HOST_PORT`（既定 `8770`）で変えられます。
