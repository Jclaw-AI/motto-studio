# Motto Studio のコンテナ。
# データ（DB・作品・暗号鍵）は /data に置く（ボリュームでつなぐ）。コードはイメージの中の /app。
FROM python:3.12-slim

# ffmpeg：結合・字幕の焼き込み。Noto CJK：字幕（Noto Serif CJK JP）とテロップ・サムネイル（NotoSansCJK-Black／Bold）。
# フォントが無いと日本語が白い四角になるので、入らなかったらイメージを作るのを止める
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg curl ca-certificates tzdata fontconfig fonts-noto-cjk fonts-noto-cjk-extra \
 && rm -rf /var/lib/apt/lists/* \
 && fc-list | grep -q "Noto Serif CJK JP" \
 && test -f /usr/share/fonts/opentype/noto/NotoSansCJK-Black.ttc \
 && test -f /usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PYTHONUNBUFFERED=1 \
    TZ=Asia/Tokyo \
    MOTTO_AUTH_DIR=/data \
    MOTTO_PROJECTS_DIR=/data/projects \
    MOTTO_SERVE_ARGS="--mock"

VOLUME ["/data"]
EXPOSE 8770
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD curl -fsS -o /dev/null http://127.0.0.1:8770/login || exit 1

ENTRYPOINT ["/app/docker/entrypoint.sh"]
