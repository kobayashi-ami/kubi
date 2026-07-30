# kubi — 首振りファン

MacBook Pro M4 Pro の**負荷の質**を読んで、外付けファンの**首**をその瞬間の熱の重心へ向けるガジェット。

熱地図（サーベイ「掌の下の火山」より）:

| 状態 | 熱の重心 | キー | 首の向き | コマンド |
|---|---|---|---|---|
| CPU 律速（点の熱） | ダイ左寄り | E・R・3・4 | 左 | `L` |
| GPU 律速（面の熱） | ダイ右奥へ拡散 | T・Y・6 | 右奥 | `R` |
| 複合（全面） | ダイ全体 | 全面 | 左右スイープ | `W` |
| アイドル | — | — | 中央・低速 | `I` |

**二層設計**: Mac（`kubi.py`）が powermetrics で「質」を判定 → ESP32（`firmware/kubi.ino`）が首の「動き」を担当。シリアルが詰まっても首振りは止まらない。

---

## 部品表

| 部品 | 目安 | 備考 |
|---|---|---|
| ESP32 開発ボード | 1 | WROOM-32 等。USB-C か micro-USB |
| サーボ（首） | 1 | SG90（軽量）or MG996R（トルク重視で首が安定） |
| ファン | 1 | 5V USB ファン、または 12V PC ケースファン |
| N-ch MOSFET | 1 | ファン駆動用（例: IRLZ44N。ロジックレベル品） |
| 外部電源 | 1 | サーボ＋ファン用 5V（USB 充電器＋ブレークアウト等） |
| ブレッドボード＋ジャンパ | 一式 | 半田付けほぼ不要 |

> サーボ電源は ESP32 の 5V ピンから取らず**外部 5V** から。突入電流で ESP32 がリセットするのを防ぐ。**GND は全部共通**に。

## 配線

```
ESP32 GPIO18 ──▶ サーボ 信号(橙)
外部5V     ──▶ サーボ 電源(赤)
GND(共通)  ──▶ サーボ GND(茶)

ESP32 GPIO19 ──▶ MOSFET ゲート
ファン(−)    ──▶ MOSFET ドレイン
MOSFET ソース ──▶ GND(共通)
ファン(+)    ──▶ 外部電源(+)
```

---

## セットアップ

### 1. ファーム書き込み（ESP32）
1. Arduino IDE で ESP32 ボード設定を追加
2. ライブラリマネージャで **ESP32Servo** をインストール
3. `firmware/kubi.ino` を開いて書き込み
4. 据え付け後、`ANGLE_LEFT / ANGLE_RIGHT / ANGLE_CENTER` を実機の首の向きに合わせて微調整

### 2. Mac 側
```bash
cd ~/kubi
./kubi.sh setup      # 仮想環境 + pyserial
./kubi.sh sudoers    # パスワードなし powermetrics の設定手順を表示（一度だけ）
./kubi.sh ports      # ESP32 のシリアルポートが見えるか確認
```

### 3. 動作確認 → 起動
```bash
./kubi.sh test L     # 首が左へ動くか
./kubi.sh test R     # 右奥へ
./kubi.sh test W     # スイープ
./kubi.sh start      # 本番：負荷を監視して自動で首振り
```

## しきい値の調整
`kubi.py` 冒頭:
- `CPU_HI`（既定 55）… CPU 律速と見なす閾値
- `GPU_HI`（既定 40）… GPU 律速と見なす閾値
- `IDLE`（既定 15）… 両方これ以下でアイドル

実測で決めるなら:
```bash
sudo powermetrics --samplers cpu_power,gpu_power -i 1000
```
を回しつつ負荷をかけ、`... Cluster HW active residency`（CPU 代理＝最大クラスタ）と `GPU HW active residency` の実値を見て閾値を合わせる。

## 仕組みメモ
- CPU% は各クラスタの HW active residency の**最大値**を代理指標にする（P クラスタが回ると熱の重心が立つため）
- GPU 行の到着を 1 サンプル完了の合図にして判定・送信
- 中間帯（どちらも閾値未満だがアイドルでもない）は**直前の向きを維持**してハンチングを防ぐ

## iPhoneから覗く

`kubi.py` は毎サンプル、今の向きを `state.json` に書き出すだけの脇道を持っている（本業の首振りは止めない）。
別プロジェクトの[[rusu]]（~/rusu/）がこのファイルを読んで、`/kubi` ページで
「今どっちを向いているか」をiPhoneから見られるようにしている。kubiが動いていなくても
rusu側は困らない（無ければ「まだ動いていない」と出すだけ）。使うには両方立ち上げる:

```bash
./kubi.sh start        # このMacで首振りを開始
cd ~/rusu && ./rusu.sh  # 別ターミナルで。表示されるURLをiPhoneで開いて「首」をタップ
```
