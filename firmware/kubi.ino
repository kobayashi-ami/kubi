/*
 * kubi firmware — 首振りファン (ESP32)
 *
 * Mac の kubi.py から 1 文字コマンドを受け、首サーボを滑らかに動かす。
 *   'L' : CPU 律速 → 左 (E・R・3・4)
 *   'R' : GPU 律速 → 右奥 (T・Y・6)
 *   'W' : 複合     → 左右スイープ（首振り）
 *   'I' : アイドル → 中央・ファン低速
 *
 * Mac は「質」を決めるだけ。イージングとスイープはこちらが担当するので、
 * シリアルが詰まっても首の動きは止まらない。
 *
 * 必要ライブラリ: ESP32Servo (ライブラリマネージャからインストール)
 * 配線:
 *   サーボ信号  -> GPIO 18
 *   ファンMOSFET -> GPIO 19 (ゲート。ファンは外部 5V/12V を MOSFET で駆動)
 *   サーボ電源は ESP32 の 5V ではなく外部 5V 推奨（突入電流対策）。GND 共通。
 */

#include <ESP32Servo.h>

const int SERVO_PIN = 18;
const int FAN_PIN   = 19;

// 首の角度定義（実機の据え付けに合わせて調整）
const int ANGLE_LEFT   = 45;   // E・R・3・4 を狙う
const int ANGLE_RIGHT  = 135;  // T・Y・6 を狙う
const int ANGLE_CENTER = 90;

// ファン PWM デューティ (0-255)
const int FAN_LOW  = 90;
const int FAN_MID  = 170;
const int FAN_HIGH = 255;

Servo neck;

char  mode = 'I';          // 現在モード
float pos  = ANGLE_CENTER; // 現在角度（滑らかに追従）
int   sweepDir = 1;        // スイープ方向

const float EASE = 0.12;   // イージング係数（大きいほど機敏）
const float SWEEP_STEP = 0.8; // スイープ速度(度/ループ)

unsigned long lastTick = 0;

void setFan(int duty) {
  analogWrite(FAN_PIN, duty);   // ESP32 core 2.x: analogWrite 利用可
}

void setup() {
  Serial.begin(115200);
  neck.setPeriodHertz(50);
  neck.attach(SERVO_PIN, 500, 2400);
  pinMode(FAN_PIN, OUTPUT);
  neck.write((int)pos);
  setFan(FAN_LOW);
}

void loop() {
  // --- コマンド受信 ---
  while (Serial.available()) {
    char c = Serial.read();
    if (c == 'L' || c == 'R' || c == 'W' || c == 'I') {
      mode = c;
    }
  }

  // --- 20ms ごとに首とファンを更新 ---
  unsigned long now = millis();
  if (now - lastTick < 20) return;
  lastTick = now;

  float target = pos;
  int fan = FAN_MID;

  switch (mode) {
    case 'L':
      target = ANGLE_LEFT;
      fan = FAN_MID;
      break;
    case 'R':
      target = ANGLE_RIGHT;
      fan = FAN_HIGH;   // GPU は面的発熱 → 風量上げる
      break;
    case 'W': {          // 複合 → 全面スイープ
      pos += SWEEP_STEP * sweepDir;
      if (pos >= ANGLE_RIGHT) { pos = ANGLE_RIGHT; sweepDir = -1; }
      if (pos <= ANGLE_LEFT)  { pos = ANGLE_LEFT;  sweepDir =  1; }
      neck.write((int)pos);
      setFan(FAN_HIGH);
      return;            // スイープ時はイージングを飛ばす
    }
    case 'I':
    default:
      target = ANGLE_CENTER;
      fan = FAN_LOW;
      break;
  }

  // イージングで target へ滑らかに追従
  pos += (target - pos) * EASE;
  neck.write((int)pos);
  setFan(fan);
}
