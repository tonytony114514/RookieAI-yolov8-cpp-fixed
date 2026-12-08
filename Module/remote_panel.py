"""
手机遥控面板（局域网）：用手机浏览器控制 PC 端，不需要装 App。

设计要点
--------
* **零新依赖**：只用标准库 `http.server`。
    - 状态推送用 SSE（EventSource），比 WebSocket 简单，手机浏览器都支持
    - 预览画面用 MJPEG（multipart/x-mixed-replace），`<img>` 直接能显示
    - 控制指令走 POST /api/cmd
* **线程安全**：HTTP 请求跑在服务线程里，绝不去碰 Qt 控件。
    指令先进队列，由 UI 线程的 QTimer 取出来执行。
* **省 CPU**：只有真正有人在看时才做 JPEG 编码，且限制在 ~12fps。

路由
----
    GET  /              手机页面
    GET  /api/state     当前状态 JSON（SSE 不可用时的回退）
    GET  /api/events    SSE 状态流
    GET  /api/stream    MJPEG 预览流
    POST /api/cmd       {"key": "...", "value": ...}

安全
----
默认要求 `?t=<token>`（或请求头 `X-Token`）。token 每次启动随机生成，
打印在日志和启动横幅里。局域网里别人不知道 token 就改不了你的设置。
"""
from __future__ import annotations

import json
import queue
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


# ---------------------------------------------------------------------------
# 手机页面（单文件，内联 CSS/JS，深色主题）
# ---------------------------------------------------------------------------
_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<meta name="theme-color" content="#16171b">
<title>RookieAI 遥控</title>
<style>
:root{--bg:#16171b;--card:#1e2026;--line:#2b2e36;--txt:#e6e8ee;--dim:#8b90a0;--accent:#4cc2ff;
--green:#3ddc84;--orange:#ffa94d;--red:#ff5c5c}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:var(--bg);color:var(--txt);
font-family:system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;font-size:15px}
.wrap{max-width:560px;margin:0 auto;padding:14px 14px 40px}h1{font-size:17px;margin:2px 0 12px;display:flex;align-items:center;gap:8px}
.dot{width:8px;height:8px;border-radius:50%;background:var(--red)}
.dot.on{background:var(--green)}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px;margin-bottom:12px}
.badges{display:flex;gap:8px}
.badge{flex:1;text-align:center;padding:9px 6px;border-radius:9px;background:#23262e;
color:var(--dim);font-size:14px;border:1px solid transparent}
.badge.aim.on{background:rgba(61,220,132,.16);color:var(--green);border-color:rgba(61,220,132,.5)}
.badge.recoil.on{background:rgba(255,169,77,.16);color:var(--orange);border-color:rgba(255,169,77,.5)}
.badge.off{color:var(--red);border-color:rgba(255,92,92,.35)}
.imgbox{position:relative;background:#000;border-radius:10px;overflow:hidden;aspect-ratio:1/1}
.imgbox img{width:100%;height:100%;display:block;object-fit:contain}
.nostream{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;
color:var(--dim);font-size:13px}
.row{display:flex;align-items:center;justify-content:space-between;padding:11px 2px;
border-bottom:1px solid var(--line)}
.row:last-child{border-bottom:0}
.row label{color:var(--txt)}
.sw{position:relative;width:50px;height:29px;flex:0 0 auto}
.sw input{opacity:0;width:0;height:0}
.sw span{position:absolute;inset:0;background:#3a3e49;border-radius:29px;transition:.18s;cursor:pointer}
.sw span:before{content:"";position:absolute;width:23px;height:23px;left:3px;top:3px;
background:#fff;border-radius:50%;transition:.18s}
.sw input:checked+span{background:var(--accent)}
.sw input:checked+span:before{transform:translateX(21px)}
.sl{padding:12px 2px;border-bottom:1px solid var(--line)}
.sl:last-child{border-bottom:0}
.sl .top{display:flex;justify-content:space-between;margin-bottom:9px}
.sl .val{color:var(--accent);font-variant-numeric:tabular-nums}
input[type=range]{width:100%;height:30px;background:transparent;-webkit-appearance:none}
input[type=range]::-webkit-slider-runnable-track{height:5px;background:#3a3e49;border-radius:3px}
input[type=range]::-webkit-slider-thumb{-webkit-appearance:none;width:24px;height:24px;margin-top:-9px;
border-radius:50%;background:var(--accent);border:0}
button{width:100%;padding:14px;border-radius:11px;border:1px solid var(--line);
background:#262a33;color:var(--txt);font-size:15px;font-weight:600}
button:active{background:#2f3440}
button.primary{background:var(--accent);color:#08121a;border-color:var(--accent)}
.meta{color:var(--dim);font-size:12px;line-height:1.7;word-break:break-all}
</style></head><body><div class="wrap">
<h1><span class="dot" id="live"></span>RookieAI 遥控</h1>

<div class="card">
  <div class="badges">
    <div class="badge aim" id="bAim">自瞄 —</div>
    <div class="badge recoil" id="bRecoil">压枪 —</div>
  </div>
</div>

<div class="card" style="padding:8px">
  <div class="imgbox">
    <img id="prev" alt="">
    <div class="nostream" id="noStream">预览未开启（点下面的「开启 YOLO」）</div>
  </div>
</div>

<div class="card">
  <button id="btnVideo">打开视频预览</button>
  <div style="height:8px"></div>
  <button class="primary" id="btnYolo">开启 YOLO</button>
</div>

<div class="card">
  <div class="row"><label>自瞄总开关</label>
    <div class="sw"><input type="checkbox" id="aimbot"><span></span></div></div>
  <div class="row"><label>鼠标侧键瞄准</label>
    <div class="sw"><input type="checkbox" id="side_button"><span></span></div></div>
  <div class="row"><label>优先瞄准大目标</label>
    <div class="sw"><input type="checkbox" id="prefer_large"><span></span></div></div>
  <div class="row"><label>辅助压枪</label>
    <div class="sw"><input type="checkbox" id="recoil"><span></span></div></div>
  <div class="row"><label>平滑瞄准</label>
    <div class="sw"><input type="checkbox" id="smooth_aim"><span></span></div></div>
  <div class="row"><label>跳变抑制</label>
    <div class="sw"><input type="checkbox" id="jump"><span></span></div></div>
</div>

<div class="card">
  <div class="sl"><div class="top"><span>瞄准速度 X</span><span class="val" id="v_aim_speed_x">–</span></div>
    <input type="range" id="aim_speed_x" min="0" max="10" step="0.1"></div>
  <div class="sl"><div class="top"><span>瞄准速度 Y</span><span class="val" id="v_aim_speed_y">–</span></div>
    <input type="range" id="aim_speed_y" min="0" max="10" step="0.1"></div>
  <div class="sl"><div class="top"><span>瞄准范围</span><span class="val" id="v_aim_range">–</span></div>
    <input type="range" id="aim_range" min="20" max="280" step="1"></div>
  <div class="sl"><div class="top"><span>压枪强度 (px/100ms)</span><span class="val" id="v_recoil_strength">–</span></div>
    <input type="range" id="recoil_strength" min="0" max="6" step="0.1"></div>
</div>

<div class="card meta" id="meta">连接中…</div>
</div>

<script>
const TOKEN = new URLSearchParams(location.search).get('t') || '';
const q = TOKEN ? ('?t=' + encodeURIComponent(TOKEN)) : '';
const $ = id => document.getElementById(id);
// 服务端注入的初始状态（避免打开瞬间闪一下默认值）
const INITIAL = /*__INITIAL__*/null;

function api(path){ return path + q; }

async function cmd(key, value){
  try{
    await fetch(api('/api/cmd'), {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({key:key, value:value})});
  }catch(e){ console.warn('cmd failed', key, e); }
}

// 开关
['aimbot','side_button','prefer_large','recoil','smooth_aim','jump'].forEach(k=>{
  $(k).addEventListener('change', e => {
    touched[k] = Date.now();
    cmd(k, e.target.checked);
  });
});

// 滑块：拖动时实时下发（节流 80ms）
let timers = {};
['aim_speed_x','aim_speed_y','aim_range','recoil_strength'].forEach(k=>{
  const el = $(k);
  const send = () => {
    const v = parseFloat(el.value);
    $('v_'+k).textContent = (k==='aim_range') ? v : v.toFixed(1);
    clearTimeout(timers[k]);
    timers[k] = setTimeout(()=> cmd(k, v), 80);
  };
  el.addEventListener('input', send);
});

$('btnVideo').addEventListener('click', ()=> cmd('video_toggle', true));
$('btnYolo').addEventListener('click', ()=> cmd('yolo_toggle', true));

// 状态流
function setBadge(el, on, off, active, disabled){
  el.classList.remove('on','off');
  if(disabled){ el.textContent = off.replace('待机','已关闭'); el.classList.add('off'); }
  else if(active){ el.textContent = on; el.classList.add('on'); }
  else { el.textContent = off; }
}

let firstState = true;
// 刚点过的开关 1.2 秒内不接受服务端回填，否则手指刚拨完就被状态流抢回去
const touched = {};

function syncSwitch(k, v){
  const el = $(k);
  if (Date.now() - (touched[k] || 0) < 1200) return;
  if (el.checked !== !!v) el.checked = !!v;
}

function applyState(s){
  $('live').classList.toggle('on', !!s.yolo_running);
  setBadge($('bAim'), '● 自瞄 开启', s.aimbot ? '○ 自瞄 待机' : '○ 自瞄 待机', s.aim_active, !s.aimbot);
  const rb = $('bRecoil');
  rb.classList.remove('on','off');
  if(!s.recoil){ rb.textContent='✕ 压枪 已关闭'; rb.classList.add('off'); }
  else if(s.recoil_active){ rb.textContent='● 压枪 '+s.recoil_px+'px'; rb.classList.add('on'); }
  else { rb.textContent='○ 压枪 待机'; }

  $('btnVideo').textContent = s.video_running ? '关闭视频预览' : '打开视频预览';
  $('btnVideo').classList.toggle('primary', !!s.video_running);
  $('btnYolo').textContent = s.yolo_running ? '关闭 YOLO' : '开启 YOLO';
  $('btnYolo').classList.toggle('primary', !s.yolo_running);
  // 预览流始终连接：没画面时服务端会推一张带说明的占位图
  $('noStream').style.display = 'none';
  if(!$('prev').src) $('prev').src = api('/api/stream');

  // 每条消息都对齐开关（不是只对齐第一次，否则首帧若是空状态就再也不回填了）
  for(const k of ['aimbot','side_button','prefer_large','recoil','smooth_aim','jump']){
    syncSwitch(k, s[k]);
  }
  firstState = false;
  $('meta').innerHTML = `FPS ${s.fps} · ${s.proc_mode} · 模型 ${s.model}`;
}

// 滑块数值每帧都刷新（不覆盖手指位置）
function applySliderState(s){
  for(const k of ['aim_speed_x','aim_speed_y','aim_range','recoil_strength']){
    const el = $(k);
    if(document.activeElement !== el){
      el.value = s[k];
      $('v_'+k).textContent = (k==='aim_range') ? s[k] : Number(s[k]).toFixed(1);
    }
  }
}

let es = null;
function connect(){
  es = new EventSource(api('/api/events'));
  es.onmessage = ev => {
    try{
      const s = JSON.parse(ev.data);
      applyState(s); applySliderState(s);
      $('live').classList.add('on');
    }catch(e){}
  };
  es.onerror = ()=> { $('live').classList.remove('on'); };
}
connect();
// 先用注入的初始状态渲染一次
if (INITIAL) { try { applyState(INITIAL); applySliderState(INITIAL); } catch(e){} }
// SSE 断开就退回轮询
setInterval(async ()=>{
  if(es && es.readyState === 1) return;
  try{
    const r = await fetch(api('/api/state'));
    const s = await r.json();
    applyState(s); applySliderState(s);
    $('live').classList.add('on');
  }catch(e){ $('live').classList.remove('on'); }
}, 1500);
</script></body></html>
"""


class _Handler(BaseHTTPRequestHandler):
    server_version = "RookieRemote/1.0"
    protocol_version = "HTTP/1.1"

    # 静音默认的访问日志（每帧一次会把控制台刷爆）
    def log_message(self, fmt, *args):
        pass

    # ---------------- 工具 ----------------
    def _token_ok(self):
        token = self.server.panel.token
        if not token:
            return True
        qs = parse_qs(urlparse(self.path).query)
        if qs.get("t", [""])[0] == token:
            return True
        return self.headers.get("X-Token", "") == token

    def _send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    # ---------------- 路由 ----------------
    def do_GET(self):
        path = urlparse(self.path).path
        panel = self.server.panel

        if path in ("/", "/index.html"):
            # 把当前状态直接塞进页面，手机打开第一眼就是真实状态，
            # 不用等 SSE 第一帧（否则会先闪一下"自瞄 —"）
            try:
                initial = json.dumps(panel.get_state(), ensure_ascii=False)
            except Exception:
                initial = "null"
            body = _PAGE.replace("/*__INITIAL__*/null", initial).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if not self._token_ok():
            self._send_json({"error": "unauthorized"}, 401)
            return

        if path == "/api/state":
            self._send_json(panel.get_state())
            return

        if path == "/api/events":
            self._sse(panel)
            return

        if path == "/api/stream":
            self._mjpeg(panel)
            return

        self._send_json({"error": "not found"}, 404)

    def do_POST(self):
        path = urlparse(self.path).path
        panel = self.server.panel
        if not self._token_ok():
            self._send_json({"error": "unauthorized"}, 401)
            return
        if path != "/api/cmd":
            self._send_json({"error": "not found"}, 404)
            return

        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(min(length, 4096)) or b"{}"
            data = json.loads(raw.decode("utf-8"))
            key = str(data.get("key", ""))
            if not key:
                raise ValueError("missing key")
            panel.push_command(key, data.get("value"))
            self._send_json({"ok": True})
        except Exception as e:
            self._send_json({"error": str(e)}, 400)

    # ---------------- SSE ----------------
    def _sse(self, panel):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            while not panel.stopping:
                state = panel.wait_state(timeout=1.0)
                payload = json.dumps(state or panel.get_state(), ensure_ascii=False)
                self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    # ---------------- MJPEG ----------------
    def _mjpeg(self, panel):
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        panel.stream_clients += 1
        try:
            last_id = -1
            while not panel.stopping:
                jpeg, fid = panel.wait_frame(last_id, timeout=1.0)
                if jpeg is None:
                    # 还没有画面：发一张带说明的占位图，
                    # 否则手机上就是一块纯黑，完全不知道出了什么事
                    st = panel.get_state()
                    if not st.get("video_running"):
                        text = "预览未开启\n点下面「打开视频预览」"
                    elif not st.get("yolo_running"):
                        text = "YOLO 未开启\n点下面「开启 YOLO」"
                    else:
                        text = "等待画面…\n（正在运行，稍等）"
                    jpeg = panel.placeholder(text)
                    fid = last_id          # 不推进帧号，来真帧时立刻替换
                last_id = fid
                self.wfile.write(b"--frame\r\n")
                self.wfile.write(b"Content-Type: image/jpeg\r\n")
                self.wfile.write(f"Content-Length: {len(jpeg)}\r\n\r\n".encode())
                self.wfile.write(jpeg)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            panel.stream_clients -= 1


class RemotePanel:
    """把 UI 状态推给手机、把手机指令收给 UI。线程安全。"""

    def __init__(self, get_state, port=8765, host="0.0.0.0", token="",
                 frame_interval=1.0 / 12, log=None):
        self.get_state = get_state
        self.port = int(port)
        self.host = host
        self.token = token or ""
        self._log = log or (lambda *a: None)
        self._frame_interval = float(frame_interval)

        self.stopping = False
        self.stream_clients = 0

        self._cmd_q: queue.Queue = queue.Queue(maxsize=200)
        self._lock = threading.Condition()
        self._state = {}
        self._state_seq = 0
        self._jpeg = None
        self._frame_seq = 0
        self._last_encode = 0.0
        self._placeholders: dict[str, bytes] = {}

        self._httpd = None
        self._thread = None

    # ---------------- 生命周期 ----------------
    def url(self) -> str:
        """手机上要打开的完整地址（含 token）。"""
        return f"http://{self._lan_ip()}:{self.port}/?t={self.token}"

    def start(self):
        self._httpd = ThreadingHTTPServer((self.host, self.port), _Handler)
        self._httpd.daemon_threads = True
        self._httpd.panel = self
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        kwargs={"poll_interval": 0.2},
                                        name="remote-panel", daemon=True)
        self._thread.start()
        self._log(f"手机遥控面板已启动: {self.url()}")
        return True

    def stop(self):
        self.stopping = True
        with self._lock:
            self._lock.notify_all()
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
        self._httpd = None

    # ---------------- 给 UI 线程用 ----------------
    def placeholder(self, text: str) -> bytes:
        """
        生成一张"没有画面"的说明图（JPEG）。

        cv2 的 Hershey 字体不支持中文，所以用 PIL 画；
        PIL 或中文字体不可用时退回英文提示，绝不抛异常。
        """
        key = text
        cached = self._placeholders.get(key)
        if cached is not None:
            return cached

        jpeg = None
        try:
            import io

            from PIL import Image, ImageDraw, ImageFont

            img = Image.new("RGB", (320, 320), (26, 28, 34))
            draw = ImageDraw.Draw(img)
            font = None
            for path in (r"C:\Windows\Fonts\msyh.ttc",
                         r"C:\Windows\Fonts\msyhl.ttc",
                         r"C:\Windows\Fonts\simhei.ttf"):
                try:
                    font = ImageFont.truetype(path, 18)
                    break
                except Exception:
                    continue
            if font is None:
                raise RuntimeError("no cjk font")

            lines = text.split("\n")
            total_h = len(lines) * 26
            y = (320 - total_h) // 2
            for line in lines:
                w = draw.textlength(line, font=font)
                draw.text(((320 - w) / 2, y), line, font=font, fill=(150, 155, 170))
                y += 26
            # 画个淡淡的对角十字，表明这是占位图
            draw.line([(160 - 12, 160), (160 + 12, 160)], fill=(60, 64, 74), width=1)
            draw.line([(160, 160 - 12), (160, 160 + 12)], fill=(60, 64, 74), width=1)

            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=80)
            jpeg = buf.getvalue()
        except Exception:
            jpeg = None

        if jpeg is None:
            # 兜底：纯色板 + ASCII 提示（不依赖 PIL / 字体）
            try:
                import cv2
                import numpy as np
                canvas = np.full((320, 320, 3), 34, dtype=np.uint8)
                cv2.putText(canvas, "NO FRAME", (95, 150),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.8, (150, 155, 170), 2)
                cv2.putText(canvas, "start YOLO on PC", (60, 180),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, (120, 124, 136), 1)
                ok, buf = cv2.imencode(".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
                jpeg = buf.tobytes() if ok else b""
            except Exception:
                jpeg = b""

        self._placeholders[key] = jpeg
        return jpeg

    def publish_state(self, state: dict):
        with self._lock:
            self._state = state
            self._state_seq += 1
            self._lock.notify_all()

    def publish_frame(self, bgr):
        """把 BGR 帧编码成 JPEG 发布（只有真的有人在看才编码，且限速）。"""
        if self.stream_clients <= 0:
            return
        now = time.time()
        if now - self._last_encode < self._frame_interval:
            return
        self._last_encode = now
        try:
            import cv2
            ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 60])
            if not ok:
                return
            with self._lock:
                self._jpeg = buf.tobytes()
                self._frame_seq += 1
                self._lock.notify_all()
        except Exception as e:
            self._log(f"遥控预览编码失败: {e}")

    def pop_commands(self):
        """UI 线程定期调用，取出手机下发的指令。"""
        out = []
        while True:
            try:
                out.append(self._cmd_q.get_nowait())
            except queue.Empty:
                break
        return out

    # ---------------- 服务线程用 ----------------
    def push_command(self, key, value):
        try:
            self._cmd_q.put_nowait((key, value))
        except queue.Full:
            self._log("遥控指令队列已满，丢弃一条")

    def wait_state(self, timeout=1.0):
        with self._lock:
            seq = self._state_seq
            self._lock.wait_for(lambda: self._state_seq != seq or self.stopping,
                                timeout=timeout)
            return self._state

    def wait_frame(self, last_id, timeout=1.0):
        with self._lock:
            self._lock.wait_for(lambda: self._frame_seq != last_id or self.stopping,
                                timeout=timeout)
            if self._jpeg is None:
                return None, last_id
            return self._jpeg, self._frame_seq

    # ---------------- 杂项 ----------------
    def _lan_ip(self):
        import socket
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            return "127.0.0.1"

    @staticmethod
    def new_token(n=6):
        return secrets.token_hex(n // 2 + 1)[:n]
