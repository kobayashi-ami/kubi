#!/usr/bin/env python3
"""
kubi — 首振りファン制御デーモン

powermetrics を常時ストリーム読みして CPU% / GPU% を分類し、
熱の重心（サーベイの熱地図）に合わせて ESP32 に「首の向き」を送る。

  CPU 律速  → E・R・3・4（左）   : 'L'
  GPU 律速  → T・Y・6（右奥）    : 'R'
  複合      → 全面（左右スイープ）: 'W'
  アイドル  → 中央・ファン低速   : 'I'

Mac 側で「質」を判定し、ESP32 は「動き」を担当する二層設計。
"""

import glob
import json
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

try:
    import serial  # pyserial
except ImportError:
    print("pyserial が無い。 `./kubi.sh setup` を先に実行して。", file=sys.stderr)
    sys.exit(1)

# ---- 設定（しきい値は powermetrics 実測で調整可）------------------------
CPU_HI = 55.0   # これ以上で「CPU 負荷が高い」
GPU_HI = 40.0   # これ以上で「GPU 負荷が高い」
IDLE   = 15.0   # 両方これ以下ならアイドル
INTERVAL_MS = 1000  # powermetrics サンプリング間隔

# rusuが覗きに来るための状態ファイル。kubiは誰も見ていなくても
# 気にせずここに今の向きを置いていくだけ（rusu側の都合は知らない）。
STATE_PATH = Path(__file__).parent / "state.json"

LABELS = {"L": "CPU→左", "R": "GPU→右奥", "W": "複合→スイープ", "I": "アイドル→中央"}

# ---- powermetrics 出力パーサ -------------------------------------------
# GPU 使用率
RE_GPU = re.compile(r"GPU HW active residency:\s+([\d.]+)%")
# CPU は各クラスタの HW active residency の最大を CPU 負荷の代理値にする
# （P クラスタが回ると熱の重心が立つため。E/P どちらの命名でも拾う）
RE_CLUSTER = re.compile(r"Cluster HW active residency:\s+([\d.]+)%")


def classify(cpu: float, gpu: float) -> str:
    """CPU%/GPU% から首の向きコマンドを決める。"""
    cpu_hi = cpu >= CPU_HI
    gpu_hi = gpu >= GPU_HI
    if cpu_hi and gpu_hi:
        return "W"          # 複合 → スイープ
    if gpu_hi:
        return "R"          # GPU 律速 → 右奥（T・Y・6）
    if cpu_hi:
        return "L"          # CPU 律速 → 左（E・R・3・4）
    if cpu <= IDLE and gpu <= IDLE:
        return "I"          # アイドル → 中央・ファン低速
    # 中間帯：直近の向きを維持（ハンチング防止）は呼び出し側で処理
    return ""


def write_state(cpu: float, gpu: float, direction: str) -> None:
    """今の向きをstate.jsonに置く。書き込み失敗は無視（覗き見のためだけの脇道なので、
    本業の首振りを止めてまで気にしない）。"""
    try:
        tmp = STATE_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({
            "cpu": round(cpu, 1),
            "gpu": round(gpu, 1),
            "direction": direction,
            "label": LABELS.get(direction, "—"),
            "updated_at": time.time(),
        }))
        tmp.replace(STATE_PATH)
    except OSError:
        pass


def find_port() -> str | None:
    """ESP32 のシリアルポートを自動検出。Bluetooth 等は除外。"""
    for pat in ("usbserial", "wchusbserial", "SLAB_USBtoUART", "usbmodem"):
        hits = glob.glob(f"/dev/cu.{pat}*")
        if hits:
            return sorted(hits)[0]
    return None


def open_serial():
    port = find_port()
    if not port:
        print("ESP32 が見つからない（/dev/cu.usbserial* 等が無い）。"
              "USB 接続を確認して。ファン無しのドライラン継続。", file=sys.stderr)
        return None
    try:
        ser = serial.Serial(port, 115200, timeout=1)
        time.sleep(2)  # ESP32 リセット待ち
        print(f"接続: {port}")
        return ser
    except serial.SerialException as e:
        print(f"シリアル接続失敗 ({port}): {e}", file=sys.stderr)
        return None


def main():
    ser = open_serial()
    last_cmd = ""

    def cleanup(*_):
        if ser:
            try:
                ser.write(b"I\n")   # 終了時は中央・低速に戻す
                ser.close()
            except Exception:
                pass
        print("\n停止。")
        sys.exit(0)

    signal.signal(signal.SIGINT, cleanup)
    signal.signal(signal.SIGTERM, cleanup)

    # powermetrics をストリームで起動（sudo 必須）
    cmd = [
        "sudo", "powermetrics",
        "--samplers", "cpu_power,gpu_power",
        "-i", str(INTERVAL_MS),
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True,
                            bufsize=1)

    cpu = gpu = 0.0
    clusters: list[float] = []

    print(f"監視開始 (CPU_HI={CPU_HI} GPU_HI={GPU_HI})  Ctrl-C で停止")
    for line in proc.stdout:
        m = RE_CLUSTER.search(line)
        if m:
            clusters.append(float(m.group(1)))
            continue
        m = RE_GPU.search(line)
        if m:
            gpu = float(m.group(1))
            # GPU 行が来た時点で 1 サンプル完了とみなす
            cpu = max(clusters) if clusters else 0.0
            clusters = []

            cmd_char = classify(cpu, gpu)
            if cmd_char and cmd_char != last_cmd:
                last_cmd = cmd_char
                if ser:
                    ser.write(f"{cmd_char}\n".encode())
                print(f"CPU {cpu:5.1f}%  GPU {gpu:5.1f}%  → {LABELS[cmd_char]}")

            # 向きが変わらないサンプルでも、rusuが見に来たときに古い値を
            # 掴まないよう、鮮度だけは毎回更新しておく。
            write_state(cpu, gpu, last_cmd or "I")


if __name__ == "__main__":
    main()
