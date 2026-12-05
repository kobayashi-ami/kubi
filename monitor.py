#!/usr/bin/env python3
"""
kubi monitor — Mac のローカル情報をスマホから見るダッシュボード

同じ Wi-Fi の中で軽量な HTTP サーバを立て、CPU/メモリ/ディスク/ネットワーク/
負荷・上位プロセスなどを JSON で配り、スマホのブラウザ向けに自動更新する
1 枚もののダッシュボードを表示する。

  ブラウザ:   http://<Mac の LAN IP>:8765/
  JSON API:   http://<Mac の LAN IP>:8765/api/stats

依存は標準ライブラリだけで動く。psutil があれば CPU%・コア別・ネットワーク等が
より正確・豊富になる（`./kubi.sh setup` で入る）。無くても load average や
メモリ・ディスク・稼働時間は macOS 標準コマンドから拾って表示する。

首振りファン本体（kubi.py）とは独立。sudo/powermetrics も不要で、
LAN 内から Mac の状態をのぞくためだけのプロセス。
"""

import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    import psutil  # 任意（あると精度・情報量が上がる）
except ImportError:
    psutil = None

# ---- 設定 --------------------------------------------------------------
HOST = "0.0.0.0"          # LAN 内のスマホから届くように全 IF で待受
PORT = int(os.environ.get("KUBI_PORT", "8765"))
# 情報を軽く隠したいとき用。設定すると URL に ?t=トークン が必要になる。
TOKEN = os.environ.get("KUBI_TOKEN", "")

_BOOT = time.time()
# ネットワーク流量を差分で出すための直前サンプル
_last_net = {"t": 0.0, "sent": 0, "recv": 0}


# ---- メトリクス収集 -----------------------------------------------------
def _run(cmd: list[str]) -> str:
    """外部コマンドを短時間で叩いて標準出力を返す。失敗時は空文字。"""
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=3
        ).stdout
    except Exception:
        return ""


def _cpu() -> dict:
    if psutil:
        per = psutil.cpu_percent(interval=None, percpu=True)
        return {
            "percent": round(sum(per) / len(per), 1) if per else 0.0,
            "per_core": [round(x, 1) for x in per],
            "cores": psutil.cpu_count(logical=True),
        }
    # フォールバック：load average を論理コア数で割って概算にする
    cores = os.cpu_count() or 1
    try:
        load1 = os.getloadavg()[0]
    except OSError:
        load1 = 0.0
    return {
        "percent": round(min(load1 / cores * 100, 100.0), 1),
        "per_core": [],
        "cores": cores,
        "approx": True,  # load average からの概算である印
    }


def _loadavg() -> list[float]:
    try:
        return [round(x, 2) for x in os.getloadavg()]
    except OSError:
        return [0.0, 0.0, 0.0]


def _memory() -> dict:
    if psutil:
        m = psutil.virtual_memory()
        s = psutil.swap_memory()
        return {
            "total": m.total, "used": m.used, "available": m.available,
            "percent": round(m.percent, 1),
            "swap_used": s.used, "swap_total": s.total,
        }
    # フォールバック：vm_stat + sysctl（macOS）
    total = 0
    out = _run(["sysctl", "-n", "hw.memsize"])
    if out.strip().isdigit():
        total = int(out.strip())
    vm = _run(["vm_stat"])
    page = 4096
    mp = re.search(r"page size of (\d+) bytes", vm)
    if mp:
        page = int(mp.group(1))
    stats = {k: int(v) for k, v in re.findall(r"Pages ([\w\s]+?):\s+(\d+)\.", vm)}
    free_pages = stats.get("free", 0) + stats.get("speculative", 0)
    avail = free_pages * page
    used = max(total - avail, 0)
    percent = round(used / total * 100, 1) if total else 0.0
    return {
        "total": total, "used": used, "available": avail,
        "percent": percent, "swap_used": 0, "swap_total": 0,
    }


def _disk() -> dict:
    total, used, free = shutil.disk_usage("/")
    return {
        "total": total, "used": used, "free": free,
        "percent": round(used / total * 100, 1) if total else 0.0,
    }


def _network() -> dict:
    """前回サンプルとの差分から送受信レート(byte/s)を出す。"""
    if not psutil:
        return {"up_bps": 0, "down_bps": 0, "supported": False}
    io = psutil.net_io_counters()
    now = time.time()
    prev = _last_net
    dt = now - prev["t"]
    up = down = 0
    if prev["t"] and dt > 0:
        up = max(io.bytes_sent - prev["sent"], 0) / dt
        down = max(io.bytes_recv - prev["recv"], 0) / dt
    _last_net.update(t=now, sent=io.bytes_sent, recv=io.bytes_recv)
    return {"up_bps": int(up), "down_bps": int(down), "supported": True}


def _top_procs(n: int = 5) -> list[dict]:
    if psutil:
        procs = []
        for p in psutil.process_iter(["name", "cpu_percent"]):
            procs.append(p.info)
        procs.sort(key=lambda x: x.get("cpu_percent") or 0, reverse=True)
        return [
            {"name": p["name"], "cpu": round(p.get("cpu_percent") or 0, 1)}
            for p in procs[:n]
        ]
    # フォールバック：top（macOS）を 1 サンプルだけ
    out = _run(["top", "-l", "1", "-n", str(n), "-o", "cpu", "-stats",
                "command,cpu"])
    procs = []
    for line in out.splitlines():
        m = re.match(r"^(.+?)\s+(\d+\.\d+)\s*$", line.strip())
        if m and not line.lower().startswith("command"):
            procs.append({"name": m.group(1), "cpu": float(m.group(2))})
    return procs[:n]


def _uptime() -> float:
    if psutil:
        return time.time() - psutil.boot_time()
    out = _run(["sysctl", "-n", "kern.boottime"])
    m = re.search(r"sec = (\d+)", out)
    if m:
        return time.time() - int(m.group(1))
    return time.time() - _BOOT


def get_stats() -> dict:
    return {
        "host": platform.node(),
        "os": f"{platform.system()} {platform.mac_ver()[0] or platform.release()}",
        "time": time.time(),
        "uptime": _uptime(),
        "cpu": _cpu(),
        "loadavg": _loadavg(),
        "memory": _memory(),
        "disk": _disk(),
        "network": _network(),
        "top": _top_procs(),
        "psutil": bool(psutil),
    }


# ---- HTTP --------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    def _auth_ok(self) -> bool:
        if not TOKEN:
            return True
        return f"t={TOKEN}" in (self.path.split("?", 1) + [""])[1]

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if not self._auth_ok():
            self._send(401, b"unauthorized (need ?t=token)", "text/plain")
            return
        if path == "/api/stats":
            body = json.dumps(get_stats()).encode()
            self._send(200, body, "application/json")
        elif path in ("/", "/index.html"):
            self._send(200, PAGE.encode(), "text/html; charset=utf-8")
        else:
            self._send(404, b"not found", "text/plain")

    def log_message(self, *_):  # アクセスログは静かに
        pass


# ---- ダッシュボード（1 枚もの・自動更新）--------------------------------
PAGE = r"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0b0d12">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<title>kubi monitor</title>
<style>
  :root{--bg:#0b0d12;--card:#151924;--line:#232838;--fg:#e7ebf3;--dim:#8b93a7;
        --ok:#3ddc97;--warn:#ffcc4d;--hot:#ff5c72;--accent:#5aa9ff}
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--fg);
       font:15px/1.5 -apple-system,BlinkMacSystemFont,"Hiragino Sans",system-ui,sans-serif;
       padding:max(14px,env(safe-area-inset-top)) 14px calc(28px + env(safe-area-inset-bottom))}
  header{display:flex;align-items:baseline;justify-content:space-between;gap:8px;margin:2px 2px 14px}
  header h1{font-size:17px;margin:0;font-weight:650;letter-spacing:.2px}
  header .host{color:var(--dim);font-size:12px}
  #dot{width:8px;height:8px;border-radius:50%;background:var(--ok);
       display:inline-block;margin-right:6px;transition:background .3s}
  #dot.stale{background:var(--hot)}
  .grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}
  .card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:14px}
  .card.wide{grid-column:1/-1}
  .label{color:var(--dim);font-size:12px;text-transform:uppercase;letter-spacing:.6px}
  .big{font-size:34px;font-weight:700;line-height:1.1;margin-top:4px;font-variant-numeric:tabular-nums}
  .sub{color:var(--dim);font-size:12px;margin-top:2px;font-variant-numeric:tabular-nums}
  .bar{height:8px;border-radius:6px;background:#0c0f16;overflow:hidden;margin-top:10px}
  .bar>i{display:block;height:100%;width:0;border-radius:6px;background:var(--ok);
         transition:width .5s ease,background .5s}
  canvas{width:100%;height:44px;display:block;margin-top:10px}
  .cores{display:flex;gap:4px;flex-wrap:wrap;margin-top:10px}
  .cores>i{flex:1 1 8%;min-width:12px;height:26px;border-radius:4px;background:#0c0f16;
           position:relative;overflow:hidden}
  .cores>i>b{position:absolute;bottom:0;left:0;right:0;background:var(--ok);transition:height .5s,background .5s}
  table{width:100%;border-collapse:collapse;margin-top:6px}
  td{padding:6px 0;border-top:1px solid var(--line);font-variant-numeric:tabular-nums}
  td.name{color:var(--fg);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:0;width:100%}
  td.val{color:var(--dim);text-align:right;padding-left:12px;white-space:nowrap}
  footer{color:var(--dim);font-size:11px;text-align:center;margin-top:18px}
  .row2{display:flex;gap:16px}.row2>div{flex:1}
</style>
</head>
<body>
<header>
  <div><h1><span id="dot"></span>kubi monitor</h1><div class="host" id="host">…</div></div>
  <div class="host" id="up">—</div>
</header>

<div class="grid">
  <div class="card">
    <div class="label">CPU</div>
    <div class="big"><span id="cpu">–</span>%</div>
    <div class="sub" id="cpusub">—</div>
    <div class="bar"><i id="cpubar"></i></div>
    <canvas id="cpuspark" width="300" height="44"></canvas>
    <div class="cores" id="cores"></div>
  </div>

  <div class="card">
    <div class="label">メモリ</div>
    <div class="big"><span id="mem">–</span>%</div>
    <div class="sub" id="memsub">—</div>
    <div class="bar"><i id="membar"></i></div>
    <canvas id="memspark" width="300" height="44"></canvas>
    <div class="sub" id="swap" style="margin-top:10px">swap —</div>
  </div>

  <div class="card">
    <div class="label">ロードアベレージ</div>
    <div class="big" id="load1">–</div>
    <div class="sub" id="loadsub">5分 — / 15分 —</div>
  </div>

  <div class="card">
    <div class="label">ネットワーク</div>
    <div class="row2" style="margin-top:6px">
      <div><div class="sub">↓ 受信</div><div class="big" style="font-size:22px"><span id="down">–</span></div></div>
      <div><div class="sub">↑ 送信</div><div class="big" style="font-size:22px"><span id="up">–</span></div></div>
    </div>
    <div class="sub" id="netnote" style="margin-top:8px"></div>
  </div>

  <div class="card wide">
    <div class="label">ディスク（/）</div>
    <div class="big" style="font-size:22px"><span id="disk">–</span>%</div>
    <div class="sub" id="disksub">—</div>
    <div class="bar"><i id="diskbar"></i></div>
  </div>

  <div class="card wide">
    <div class="label">CPU 上位プロセス</div>
    <table><tbody id="top"></tbody></table>
  </div>
</div>

<footer id="foot">接続中…</footer>

<script>
const $=id=>document.getElementById(id);
const H=60; // スパークラインの履歴点数
const hist={cpu:[],mem:[]};

function fmtBytes(b){
  if(b==null) return "—";
  const u=["B","KB","MB","GB","TB"];let i=0,v=b;
  while(v>=1024&&i<u.length-1){v/=1024;i++;}
  return (v>=100||i===0?Math.round(v):v.toFixed(1))+" "+u[i];
}
function fmtRate(bps){return fmtBytes(bps)+"/s";}
function fmtUptime(s){
  s=Math.floor(s);const d=Math.floor(s/86400);s%=86400;
  const h=Math.floor(s/3600);const m=Math.floor(s%3600/60);
  return (d?d+"日":"")+h+"時間"+m+"分";
}
function heatColor(p){return p>=85?"var(--hot)":p>=60?"var(--warn)":"var(--ok)";}

function spark(cv,data){
  const ctx=cv.getContext("2d");const W=cv.width,Hh=cv.height;
  ctx.clearRect(0,0,W,Hh);
  if(data.length<2)return;
  const step=W/(H-1);
  ctx.beginPath();
  data.forEach((v,i)=>{
    const x=i*step, y=Hh-(Math.min(v,100)/100)*(Hh-4)-2;
    i?ctx.lineTo(x,y):ctx.moveTo(x,y);
  });
  const last=data[data.length-1];
  ctx.strokeStyle=heatColor(last);ctx.lineWidth=2;ctx.lineJoin="round";ctx.stroke();
  ctx.lineTo((data.length-1)*step,Hh);ctx.lineTo(0,Hh);ctx.closePath();
  ctx.globalAlpha=.12;ctx.fillStyle=heatColor(last);ctx.fill();ctx.globalAlpha=1;
}
function pushHist(arr,v){arr.push(v);while(arr.length>H)arr.shift();}

let cores=[];
function ensureCores(n){
  if(cores.length===n)return;
  const box=$("cores");box.innerHTML="";cores=[];
  for(let i=0;i<n;i++){const c=document.createElement("i");
    const b=document.createElement("b");c.appendChild(b);box.appendChild(c);cores.push(b);}
}

async function tick(){
  try{
    const r=await fetch("/api/stats"+location.search,{cache:"no-store"});
    if(!r.ok)throw new Error(r.status);
    const s=await r.json();
    $("dot").classList.remove("stale");

    $("host").textContent=s.host+"  ·  "+s.os;
    $("up").textContent="起動 "+fmtUptime(s.uptime);

    // CPU
    const cp=s.cpu.percent;
    $("cpu").textContent=cp.toFixed(0);
    $("cpusub").textContent=(s.cpu.approx?"概算 · ":"")+s.cpu.cores+" コア"
      +(s.psutil?"":" · psutil 無し");
    const cb=$("cpubar");cb.style.width=cp+"%";cb.style.background=heatColor(cp);
    pushHist(hist.cpu,cp);spark($("cpuspark"),hist.cpu);
    if(s.cpu.per_core&&s.cpu.per_core.length){
      ensureCores(s.cpu.per_core.length);
      s.cpu.per_core.forEach((v,i)=>{cores[i].style.height=v+"%";
        cores[i].style.background=heatColor(v);});
    }

    // メモリ
    const m=s.memory;$("mem").textContent=m.percent.toFixed(0);
    $("memsub").textContent=fmtBytes(m.used)+" / "+fmtBytes(m.total);
    const mb=$("membar");mb.style.width=m.percent+"%";mb.style.background=heatColor(m.percent);
    pushHist(hist.mem,m.percent);spark($("memspark"),hist.mem);
    $("swap").textContent=m.swap_total?("swap "+fmtBytes(m.swap_used)+" / "+fmtBytes(m.swap_total)):"swap なし";

    // ロード
    $("load1").textContent=s.loadavg[0].toFixed(2);
    $("loadsub").textContent="5分 "+s.loadavg[1].toFixed(2)+" / 15分 "+s.loadavg[2].toFixed(2);

    // ネットワーク
    const n=s.network;
    if(n.supported){
      $("down").textContent=fmtRate(n.down_bps);
      $("up").textContent=fmtRate(n.up_bps);
      $("netnote").textContent="";
    }else{
      $("down").textContent="—";$("up").textContent="—";
      $("netnote").textContent="psutil を入れると表示されます";
    }

    // ディスク
    const d=s.disk;$("disk").textContent=d.percent.toFixed(0);
    $("disksub").textContent=fmtBytes(d.used)+" 使用 / "+fmtBytes(d.total)+" 中 · 空き "+fmtBytes(d.free);
    const db=$("diskbar");db.style.width=d.percent+"%";db.style.background=heatColor(d.percent);

    // 上位プロセス
    const tb=$("top");tb.innerHTML="";
    (s.top||[]).forEach(p=>{
      const tr=document.createElement("tr");
      tr.innerHTML='<td class="name"></td><td class="val">'+p.cpu.toFixed(1)+'%</td>';
      tr.querySelector(".name").textContent=p.name||"?";
      tb.appendChild(tr);
    });
    if(!s.top||!s.top.length)tb.innerHTML='<tr><td class="name">—</td></tr>';

    $("foot").textContent="最終更新 "+new Date(s.time*1000).toLocaleTimeString("ja-JP");
  }catch(e){
    $("dot").classList.add("stale");
    $("foot").textContent="接続できません（"+e.message+"）— 再試行中";
  }
}
tick();setInterval(tick,2000);
document.addEventListener("visibilitychange",()=>{if(!document.hidden)tick();});
</script>
</body>
</html>"""


# ---- 起動 --------------------------------------------------------------
def lan_ip() -> str:
    """スマホから叩く用の LAN IP を推定（外に接続はしない）。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def main():
    if psutil:
        # 初回の cpu_percent は基準取りのため 0 を返す。先に温めておく。
        psutil.cpu_percent(percpu=True)
    ip = lan_ip()
    scheme = f"http://{ip}:{PORT}/"
    if TOKEN:
        scheme += f"?t={TOKEN}"
    print("kubi monitor 起動")
    print(f"  スマホから: {scheme}")
    print(f"  この Mac:   http://localhost:{PORT}/")
    if not psutil:
        print("  （psutil 無し：CPU 概算・ネットワーク非表示。"
              "`./kubi.sh setup` で精度が上がる）")
    print("  Ctrl-C で停止")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n停止。")
        server.shutdown()


if __name__ == "__main__":
    main()
