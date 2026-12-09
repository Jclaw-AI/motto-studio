#!/usr/bin/env bash
# Motto Studio をダブルクリックで起動する（Linux のデスクトップ用。install.sh で登録する）。
# 端末ウィンドウを開いて、その中でサーバーを動かす（終了案内やエラーが見えるように端末は必ず表示する）。

DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
# 使う Python を決める。デスクトップから起動すると端末の設定（conda・venv）が読まれないので、
# 環境変数 MOTTO_PYTHON → install.sh が記録した .python → PATH の python3 → よくある場所 の順に「Pillow を import できるもの」を探す
pick_python() {
  local cands=()
  [ -n "$MOTTO_PYTHON" ] && cands+=("$MOTTO_PYTHON")
  [ -f "$DIR/.python" ] && cands+=("$(cat "$DIR/.python")")
  cands+=("$(command -v python3 2>/dev/null)")
  local c
  for c in "$DIR"/.venv/bin/python "$HOME"/.venv/bin/python "$HOME"/miniconda3/bin/python "$HOME"/anaconda3/bin/python; do
    [ -x "$c" ] && cands+=("$c")
  done
  for c in "${cands[@]}"; do
    [ -n "$c" ] && [ -x "$c" ] && "$c" -c "import PIL" >/dev/null 2>&1 && { echo "$c"; return; }
  done
  echo "${cands[0]:-python3}"
}
PY="$(pick_python)"

# まだ端末の外にいるときは、端末を開いて自分自身をもう一度呼ぶ（環境変数は端末に引き継がれないことがあるので引数で判定する）
if [ "$1" != "--in-terminal" ]; then
  TITLE="Motto Studio"
  if command -v gnome-terminal >/dev/null 2>&1; then
    exec gnome-terminal --title="$TITLE" -- bash "$0" --in-terminal
  elif command -v x-terminal-emulator >/dev/null 2>&1; then
    exec x-terminal-emulator -T "$TITLE" -e bash "$0" --in-terminal
  fi
fi

[ "$1" = "--in-terminal" ] && shift

cd "$DIR" || exit 1
echo "=========================================="
echo " Motto Studio — AI ショートドラマ制作"
echo "=========================================="
echo

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo " ffmpeg が見つかりません。入れてから、もう一度起動してください（例：sudo apt install ffmpeg）。"
  read -r -p "Enter キーを押すと閉じます " _
  exit 1
fi
if ! "$PY" -c "import PIL" >/dev/null 2>&1; then
  echo " 注意: 必要なライブラリが入っていません。次を実行してください。"
  echo "     $PY -m pip install -r requirements.txt"
  echo
fi
if [ ! -f "$DIR/.env" ]; then
  echo " 注意: .env がありません。.env.example を写して API キーを書くと本番の生成ができます（画面は開けます）。"
  echo
fi

echo " Python: $PY"
echo "▶ サーバーを起動します。ブラウザが自動で開きます。"
echo
trap ':' INT                    # Ctrl+C はこのスクリプトでは無視し、Python 側で受け止める（'' だと無視が Python にも引き継がれる）
"$PY" -m motto_studio serve "$@"
status=$?
trap - INT
echo
if [ $status -ne 0 ]; then
  echo "エラーで終了しました（終了コード $status）。上の表示を確認してください。"
else
  echo "Motto Studio を終了しました。"
fi
read -r -p "Enter キーを押すと、このウィンドウを閉じます " _
