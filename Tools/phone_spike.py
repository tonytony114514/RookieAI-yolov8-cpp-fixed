"""
手机投屏 -> PC 识别 探针（只读，不回控）。

原理
----
scrcpy 把手机画面渲染成 Windows 窗口。用 PrintWindow(PW_RENDERFULLCONTENT)
可以直接把窗口的**渲染内容**抓成位图，即使窗口被挡住、没焦点也能抓到
（mss 抓的是屏幕像素，被遮挡就会抓到别的窗口）。

然后自动裁掉四周的黑边，得到真正的手机画面，再喂给项目现有的 YOLO 引擎。

用法
----
    # 1) 启动投屏（不启动的话本脚本会自动尝试）
    Tools\\scrcpy-win64-v5.0.1\\scrcpy.exe --max-size 720 --no-audio --window-title PhoneMirror --keyboard=disabled

    # 2) 跑探针
    python Tools\\phone_spike.py --seconds 10
    python Tools\\phone_spike.py --model new/xxx.onnx --conf 0.35 --show
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import glob
import os
import sys
import time

import cv2
import numpy as np

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(HERE)
sys.path.insert(0, HERE)
sys.argv[0] = os.path.join(HERE, "run_app.py")

import onnxruntime  # noqa: F401  必须先于 ultralytics 导入

SCRCPY_DIR = os.path.join(HERE, "Tools", "scrcpy-win64-v5.0.1")
SCRCPY_EXE = os.path.join(SCRCPY_DIR, "scrcpy.exe")
ADB_EXE = os.path.join(SCRCPY_DIR, "adb.exe")
WIN_TITLE = "PhoneMirror"

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
                ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


# ---------------------------------------------------------------------------
def find_window(title_substr: str):
    """按标题子串找可见顶层窗口，返回 (hwnd, title)。"""
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def _cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        if title_substr.lower() in buf.value.lower():
            found.append((hwnd, buf.value))
        return True

    user32.EnumWindows(_cb, 0)
    return found[0] if found else (None, None)


def client_size(hwnd):
    rc = RECT()
    user32.GetClientRect(hwnd, ctypes.byref(rc))
    return rc.right - rc.left, rc.bottom - rc.top


class WindowGrabber:
    """用 PrintWindow 抓窗口渲染内容（被遮挡也能抓）。"""

    def __init__(self, hwnd):
        self.hwnd = hwnd
        self._w = self._h = 0
        self._hdc_win = None
        self._hdc_mem = None
        self._bmp = None
        self._buf = None
        self._bi = None
        self._prepare()

    def _prepare(self):
        w, h = client_size(self.hwnd)
        if w <= 0 or h <= 0:
            raise RuntimeError("窗口客户区为空")
        self._w, self._h = w, h
        self._hdc_win = user32.GetDC(self.hwnd)
        self._hdc_mem = gdi32.CreateCompatibleDC(self._hdc_win)
        self._bmp = gdi32.CreateCompatibleBitmap(self._hdc_win, w, h)
        gdi32.SelectObject(self._hdc_mem, self._bmp)
        bi = BITMAPINFO()
        bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.bmiHeader.biWidth = w
        bi.bmiHeader.biHeight = -h        # 负数 = 自上而下
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        bi.bmiHeader.biCompression = 0
        self._bi = bi
        self._buf = ctypes.create_string_buffer(w * h * 4)

    def grab(self):
        """返回 BGR ndarray，尺寸 = 窗口客户区（不含标题栏）。"""
        w, h = client_size(self.hwnd)
        if (w, h) != (self._w, self._h):
            self.release()
            self._prepare()
            w, h = self._w, self._h
        # 3 = PW_CLIENTONLY(1) | PW_RENDERFULLCONTENT(2)
        # 只抓客户区，否则会把标题栏一起抓进来
        if not user32.PrintWindow(self.hwnd, self._hdc_mem, 3):
            return None
        gdi32.GetDIBits(self._hdc_mem, self._bmp, 0, h, self._buf,
                        ctypes.byref(self._bi), 0)
        arr = np.frombuffer(self._buf, dtype=np.uint8).reshape((h, w, 4))
        return arr[:, :, :3]      # BGRA -> BGR

    def release(self):
        try:
            if self._bmp:
                gdi32.DeleteObject(self._bmp)
            if self._hdc_mem:
                gdi32.DeleteDC(self._hdc_mem)
            if self._hdc_win:
                user32.ReleaseDC(self.hwnd, self._hdc_win)
        except Exception:
            pass
        self._bmp = self._hdc_mem = self._hdc_win = None


def content_bbox(bgr, thresh=8):
    """裁掉四周黑边，返回 (x1,y1,x2,y2)；找不到内容就返回全图。"""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    mask = gray > thresh
    if not mask.any():
        return 0, 0, bgr.shape[1], bgr.shape[0]
    rows = np.where(mask.any(axis=1))[0]
    cols = np.where(mask.any(axis=0))[0]
    return int(cols[0]), int(rows[0]), int(cols[-1]) + 1, int(rows[-1]) + 1


def adb_devices():
    import subprocess
    try:
        out = subprocess.run([ADB_EXE, "devices"], capture_output=True,
                             text=True, timeout=10)
        return [ln.split("\t")[0] for ln in out.stdout.splitlines()[1:]
                if ln.strip().endswith("device")]
    except Exception:
        return []


def launch_scrcpy(max_size=720):
    import subprocess
    if not os.path.exists(SCRCPY_EXE):
        print("找不到 scrcpy: " + SCRCPY_EXE)
        return None
    devs = adb_devices()
    if not devs:
        print("没检测到已授权的 Android 设备（adb devices 为空）")
        print("检查：USB 线 / 开发者选项里的 USB 调试 / 手机上的授权弹窗")
        return None
    print("检测到设备 " + devs[0] + "，启动 scrcpy ...")
    return subprocess.Popen([SCRCPY_EXE, "--max-size", str(max_size), "--no-audio",
                             "--window-title", WIN_TITLE, "--stay-awake",
                             "--keyboard=disabled"])


# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=None)
    ap.add_argument("--conf", type=float, default=0.3)
    ap.add_argument("--classes", default=None, help='如 "0,1"；默认读配置')
    ap.add_argument("--no-launch", action="store_true")
    ap.add_argument("--seconds", type=float, default=0, help="跑多久自动退出（0=一直跑）")
    ap.add_argument("--show", action="store_true", help="弹窗显示（默认只打控制台）")
    ap.add_argument("--scan-models", action="store_true",
                    help="抓一帧，把所有模型都试一遍，看哪个能在当前画面检出目标")
    args = ap.parse_args()

    from Module.config import Config
    model_path = args.model or Config.get("model_file", "new/20260406_v8s_320.onnx")
    cls_arg = args.classes if args.classes is not None else Config.get("target_class", "ALL")
    classes = None if str(cls_arg) == "ALL" else [int(c) for c in str(cls_arg).split(",") if c.strip()]

    proc = None
    hwnd, title = find_window(WIN_TITLE)
    if hwnd is None and not args.no_launch:
        proc = launch_scrcpy()
        for _ in range(60):
            time.sleep(0.5)
            hwnd, title = find_window(WIN_TITLE)
            if hwnd:
                break
    if hwnd is None:
        print("没找到标题含 " + WIN_TITLE + " 的窗口")
        print('手动启动: "' + SCRCPY_EXE + '" --max-size 720 --no-audio '
              '--window-title ' + WIN_TITLE + " --keyboard=disabled")
        return 1

    print("窗口: " + title)
    grabber = WindowGrabber(hwnd)
    print("客户区: %dx%d" % (grabber._w, grabber._h))

    first = grabber.grab()
    if first is None:
        print("PrintWindow 抓取失败")
        return 1
    x1, y1, x2, y2 = content_bbox(first)
    print("画面区域: (%d,%d)-(%d,%d) = %dx%d" % (x1, y1, x2, y2, x2 - x1, y2 - y1))

    # ---- 扫描模式：抓一帧，把所有模型试一遍 ----
    if args.scan_models:
        frame = first[y1:y2, x1:x2]
        os.makedirs("images", exist_ok=True)
        cv2.imwrite("images/phone_scan_input.png", frame)
        print("当前画面已存 images/phone_scan_input.png  (%dx%d)"
              % (frame.shape[1], frame.shape[0]))
        print("\n模型扫描（conf>=0.15，看哪个能检出目标）:")
        print("-" * 72)
        cands = []
        for pat in ("new/*.onnx", "Model/*.pt", "*.pt"):
            cands.extend(sorted(glob.glob(pat)))
        for path in cands:
            name = os.path.basename(path)
            if path.endswith(".engine"):
                print("  %-36s TensorRT 引擎，跳过" % name)
                continue
            try:
                if path.endswith(".onnx"):
                    from Module.fast_onnx import FastOnnxEngine
                    eng = FastOnnxEngine(path, conf_thres=0.15)
                    det = eng.infer(frame, conf=0.15)
                    n = len(det)
                    cls = ""
                    if n:
                        ids = sorted({int(r[5]) for r in det})
                        cls = " 类别=" + str(ids)
                else:
                    from ultralytics import YOLO
                    m = YOLO(path)
                    r = m.predict(frame, conf=0.15, verbose=False)
                    b = r[0].boxes
                    n = len(b) if b is not None else 0
                    cls = ""
                    if n:
                        ids = sorted({int(v) for v in b.cls.tolist()})
                        cls = " 类别=" + str(ids)
                flag = "  <== 可用" if n else ""
                print("  %-36s 检出 %d 个框%s%s" % (name, n, cls, flag))
            except Exception as e:
                print("  %-36s 失败: %s" % (name, str(e)[:50]))
        print("-" * 72)
        print("如果全是 0：说明这些模型都不认识当前游戏的画面。")
        grabber.release()
        return 0

    from RookieAI import _load_model
    model = _load_model(model_path)
    print("模型: %s | 后端: %s" % (model_path, getattr(model, "providers", "ultralytics")))

    t_start = time.time()
    n = 0
    last = time.time()
    fps = 0.0
    total_boxes = 0
    cap_ms = inf_ms = 0.0

    while True:
        t0 = time.perf_counter()
        full = grabber.grab()
        if full is None:
            time.sleep(0.05)
            continue
        frame = full[y1:y2, x1:x2]
        cap_ms = (time.perf_counter() - t0) * 1000

        t1 = time.perf_counter()
        if getattr(model, "is_fast_engine", False):
            det = model.infer(frame, conf=args.conf, classes=classes)
            boxes = det[:, :4] if len(det) else np.zeros((0, 4))
            scores = det[:, 4] if len(det) else np.zeros((0,))
        else:
            r = model.predict(frame, conf=args.conf, classes=classes, verbose=False)
            b = r[0].boxes
            boxes = b.xyxy.cpu().numpy() if b is not None and len(b) else np.zeros((0, 4))
            scores = b.conf.cpu().numpy() if len(boxes) else np.zeros((0,))
        inf_ms = (time.perf_counter() - t1) * 1000
        total_boxes += len(boxes)

        if args.show:
            vis = frame.copy()
            for (bx1, by1, bx2, by2), sc in zip(boxes, scores):
                cv2.rectangle(vis, (int(bx1), int(by1)), (int(bx2), int(by2)), (0, 255, 0), 2)
                cv2.putText(vis, "%.2f" % float(sc), (int(bx1), int(by1) - 4),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 1)
            cv2.putText(vis, "cap %.0fms inf %.0fms %.1fFPS boxes %d"
                        % (cap_ms, inf_ms, fps, len(boxes)),
                        (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 220, 255), 2)
            cv2.imshow("phone-spike", vis)
            if cv2.waitKey(1) & 0xFF in (27, ord("q")):
                break

        n += 1
        now = time.time()
        if now - last >= 1.0:
            fps = n / (now - last)
            print("[%5.1fs] cap %5.1fms  inf %5.1fms  %5.1f FPS  框: %d"
                  % (now - t_start, cap_ms, inf_ms, fps, len(boxes)))
            n = 0
            last = now

        if args.seconds and time.time() - t_start > args.seconds:
            break

    if args.show:
        cv2.destroyAllWindows()
    grabber.release()
    print("结束。累计检出 %d 个框" % total_boxes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
