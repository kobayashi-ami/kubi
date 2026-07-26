#!/bin/bash
# kubi — 首振りファン ランチャ
#   ./kubi.sh setup   仮想環境と pyserial / psutil を用意
#   ./kubi.sh start    デーモン起動（powermetrics 監視 → 首振り制御）
#   ./kubi.sh monitor  スマホから見るダッシュボードを起動（Web サーバ）
#   ./kubi.sh ports    接続中のシリアルポートを表示
#   ./kubi.sh test [L|R|W|I]  ESP32 に手動でコマンドを送って首の動きを確認
#   ./kubi.sh sudoers  パスワードなし powermetrics の設定手順を表示

set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
VENV="$DIR/.venv"
PY="$VENV/bin/python3"

case "${1:-start}" in
  setup)
    echo "仮想環境を作成: $VENV"
    python3 -m venv "$VENV"
    "$PY" -m pip install --quiet --upgrade pip pyserial psutil
    echo "完了。次は ./kubi.sh sudoers で sudo 設定を確認、その後 ./kubi.sh start"
    echo "スマホから状態を見るなら ./kubi.sh monitor"
    ;;

  ports)
    echo "シリアルポート候補:"
    ls /dev/cu.usbserial* /dev/cu.wchusbserial* /dev/cu.SLAB_USBtoUART* /dev/cu.usbmodem* 2>/dev/null \
      || echo "  (見つからない。ESP32 を USB 接続して。)"
    ;;

  test)
    CMD="${2:-W}"
    PORT=$(ls /dev/cu.usbserial* /dev/cu.wchusbserial* /dev/cu.SLAB_USBtoUART* /dev/cu.usbmodem* 2>/dev/null | head -1)
    [ -z "$PORT" ] && { echo "ESP32 が見つからない。"; exit 1; }
    echo "$PORT に '$CMD' を送信"
    # 115200 に設定して 1 文字送る
    stty -f "$PORT" 115200
    printf '%s\n' "$CMD" > "$PORT"
    ;;

  sudoers)
    cat <<'EOS'
powermetrics は sudo が要る。毎回パスを打たないよう、以下を一度だけ設定:

  sudo visudo -f /etc/sudoers.d/kubi

エディタに次の 1 行を貼って保存（USERNAME は `whoami` の出力）:

  USERNAME ALL=(root) NOPASSWD: /usr/bin/powermetrics

これで ./kubi.sh start がパスワードなしで powermetrics を回せる。
EOS
    ;;

  start)
    [ -x "$PY" ] || { echo "先に ./kubi.sh setup を実行して。"; exit 1; }
    exec "$PY" "$DIR/kubi.py"
    ;;

  monitor)
    # スマホから見るダッシュボード（Web サーバ）。
    # setup 済みなら venv の python（psutil あり）で、無ければ素の python3 で。
    # KUBI_PORT / KUBI_TOKEN 環境変数で待受ポート・アクセストークンを変えられる。
    if [ -x "$PY" ]; then exec "$PY" "$DIR/monitor.py"
    else
      echo "（venv 無し：psutil 未導入のまま起動。精度を上げるなら ./kubi.sh setup）"
      exec python3 "$DIR/monitor.py"
    fi
    ;;

  *)
    echo "使い方: ./kubi.sh {setup|start|monitor|ports|test [L|R|W|I]|sudoers}"
    exit 1
    ;;
esac
