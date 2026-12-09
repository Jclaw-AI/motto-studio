#!/usr/bin/env bash
# デスクトップとアプリ一覧に Motto Studio のアイコンを登録する（Linux）
#   使い方:  bash install.sh
# フォルダを移動したあとに実行し直せば、リンク先が今の場所に直る。
set -e
APP_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
LAUNCHER="$APP_DIR/motto-studio.sh"
ICON="$APP_DIR/icon.svg"
chmod +x "$LAUNCHER"
PYBIN="$(command -v python3 2>/dev/null)"                 # いま端末で使っている Python（conda 環境など）を記録し、アイコン起動でも同じものを使う
if [ -n "$PYBIN" ] && "$PYBIN" -c "import PIL" >/dev/null 2>&1; then
  echo "$PYBIN" > "$APP_DIR/.python"; echo "Python を記録しました: $PYBIN"
else
  echo "注意: この端末の python3（$PYBIN）には Pillow が入っていません。python3 -m pip install -r requirements.txt を実行してください。"
fi

make_desktop_file() {
  cat > "$1" <<EOD
[Desktop Entry]
Version=1.0
Type=Application
Name=Motto Studio
GenericName=AI ショートドラマ制作
Comment=構想から縦型ショートドラマを 1 本作る
Exec="$LAUNCHER"
Icon=$ICON
Path=$APP_DIR
Terminal=false
StartupNotify=true
Categories=AudioVideo;Video;
Keywords=drama;video;AI;ドラマ;動画;
EOD
  chmod +x "$1"
}

APPS_DIR="$HOME/.local/share/applications"
mkdir -p "$APPS_DIR"
make_desktop_file "$APPS_DIR/motto-studio.desktop"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPS_DIR" || true
echo "アプリ一覧に登録しました: $APPS_DIR/motto-studio.desktop"

DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
[ -d "$DESKTOP_DIR" ] || DESKTOP_DIR="$HOME/Desktop"
if [ -d "$DESKTOP_DIR" ]; then
  TARGET="$DESKTOP_DIR/motto-studio.desktop"
  make_desktop_file "$TARGET"
  command -v gio >/dev/null 2>&1 && gio set "$TARGET" metadata::trusted true 2>/dev/null || true   # ダブルクリック起動の許可
  touch "$TARGET"
  echo "デスクトップに置きました: $TARGET"
fi
echo "完了しました。デスクトップの「Motto Studio」をダブルクリックすると起動します。"
