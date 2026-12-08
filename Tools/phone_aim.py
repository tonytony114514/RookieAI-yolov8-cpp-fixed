"""
手机投屏瞄准（scrcpy 版）—— 靶场/对局通用。

链路
----
    PrintWindow 抓 scrcpy 窗口 -> 320 模型识别 -> 选目标（头优先）
      -> 算目标中心与画面中心的偏差 -> 按住热键时按指数逼近拖动鼠标
      -> scrcpy 把鼠标拖动翻译成手指滑动 -> 游戏转视角

用法
----
    REM 1) 先开投屏（大视野）
    Tools\\启动投屏.bat

    REM 2) 干跑：只打印"该往哪转多少"，不动鼠标
    python Tools\\phone_aim.py --dry-run

    REM 3) 实跑：按住 F 键辅助瞄准
    python Tools\\phone_aim.py --key F --gain 0.55

调参
----
    --gain      每次修正的比例（越大越快，越大越容易冲过头）
    --deadzone  死区像素，偏差小于它就不动
    --max-step  单次最大移动像素
    --head-pref 有头框时是否优先瞄头

注意
----
    * scrcpy 窗口必须获得焦点，否则鼠标事件会被丢弃（脚本会自动抢焦点）
    * 落点默认在画面中上部，避开开火按钮，所以拖动不会开枪
    * 松手（松开热键）时一定会释放左键，不会卡住
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import importlib.util
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(HERE)
sys.path.insert(0, HERE)
sys.argv[0] = os.path.join(HERE, "run_app.py")

import cv2
import numpy as np

import onnxruntime  # noqa: F401

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004

VK = {c: ord(c) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"}
VK.update({"SPACE": 0x20, "SHIFT": 0x10, "CTRL": 0x11, "ALT": 0x12,
           "CAPSLOCK": 0x14, "TAB": 0x09, "Q": ord("Q")})

_spec = importlib.util.spec_from_file_location(
    "sp", os.path.join(HERE, "Tools", "phone_spike.py"))
sp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sp)


def force_foreground(hwnd):
    """把窗口抢到前台（Windows 默认禁止后台程序抢焦点，这里绕过去）。"""
    fg = user32.GetForegroundWindow()
    fg_tid = user32.GetWindowThreadProcessId(fg, None)
    cur = kernel32.GetCurrentThreadId()
    user32.AttachThreadInput(cur, fg_tid, True)
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)
    user32.SetFocus(hwnd)
    user32.AttachThreadInput(cur, fg_tid, False)
    return user32.GetForegroundWindow() == hwnd


def key_down(vk):
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


class Aim:
    """帧率无关的指数逼近（和 PC 版一致）。"""

    def __init__(self, gain=0.55, deadzone=6.0, max_step=45.0):
        self.gain = gain
        self.deadzone = deadzone
        self.max_step = max_step
        self._last = 0.0

    def step(self, dx, dy):
        now = time.perf_counter()
        dt = (now - self._last) if self._last else (1.0 / 60.0)
        self._last = now
        dt = min(0.05, max(0.001, dt))
        # 每秒收敛速率，配合 dt 做到帧率无关
        k = 30.0 * self.gain
        g = 1.0 - math.exp(-k * dt)
        g = min(0.5, g)
        mx = dx * g
        my = dy * g
        mx = max(-self.max_step, min(self.max_step, mx))
        my = max(-self.max_step, min(self.max_step, my))
        return int(round(mx)), int(round(my))

    def reset(self):
        self._last = 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--key", default="F", help="按住这个键辅助瞄准（默认 F）")
    ap.add_argument("--model", default=None)
    ap.add_argument("--conf", type=float, default=0.35)
    ap.add_argument("--gain", type=float, default=0.55)
    ap.add_argument("--deadzone", type=float, default=6.0, help="死区像素")
    ap.add_argument("--max-step", type=float, default=45.0)
    ap.add_argument("--head-pref", type=int, default=1, help="1=优先瞄头")
    ap.add_argument("--anchor-x", type=float, default=0.62, help="拖动落点 X 比例")
    ap.add_argument("--anchor-y", type=float, default=0.35, help="拖动落点 Y 比例")
    ap.add_argument("--dry-run", action="store_true", help="只算不动鼠标")
    ap.add_argument("--seconds", type=float, default=0)
    args = ap.parse_args()

    vk = VK.get(args.key.upper())
    if vk is None:
        print("不支持的按键: " + args.key)
        return 1

    from Module.config import Config
    model_path = args.model or Config.get("model_file", "new/20260406_v8s_320.onnx")

    hwnd, title = sp.find_window(sp.WIN_TITLE)
    if hwnd is None:
        print("找不到投屏窗口（标题含 " + sp.WIN_TITLE + "）")
        print("先运行 Tools\\启动投屏.bat")
        return 1
    print("投屏窗口: " + title)

    grabber = sp.WindowGrabber(hwnd)
    rc = sp.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rc))
    print("窗口: %dx%d @ (%d,%d)" % (rc.right - rc.left, rc.bottom - rc.top, rc.left, rc.top))

    from RookieAI import _load_model
    model = _load_model(model_path)
    print("模型: %s" % model_path)
    print("按键: 按住 %s 辅助瞄准 | 干跑: %s" % (args.key.upper(), args.dry_run))
    print("Ctrl+C 退出\n")

    aim = Aim(args.gain, args.deadzone, args.max_step)
    NAME = {0: "body", 1: "head", 2: "teammate", 3: "bot", 4: "down", 5: "item"}
    left_down = False
    t_start = time.time()
    last_log = 0.0
    frames = 0

    def release():
        nonlocal left_down
        if left_down:
            user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
            left_down = False

    try:
        while True:
            full = grabber.grab()
            if full is None:
                time.sleep(0.05)
                continue
            x1, y1, x2, y2 = sp.content_bbox(full)
            frame = full[y1:y2, x1:x2]
            fh, fw = frame.shape[:2]
            cx, cy = fw // 2, fh // 2

            det = model.infer(frame, conf=args.conf)
            boxes = det[:, :4] if len(det) else np.zeros((0, 4))
            clss = det[:, 5] if len(det) else np.zeros((0,))

            # 选目标：优先头；否则身体；再否则最近的
            target = None
            if len(boxes):
                heads = [i for i, c in enumerate(clss) if int(c) == 1]
                bodies = [i for i, c in enumerate(clss) if int(c) == 0]
                pool = heads if (args.head_pref and heads) else (bodies or list(range(len(boxes))))
                target = min(pool, key=lambda i: math.hypot(
                    (boxes[i][0] + boxes[i][2]) / 2 - cx,
                    (boxes[i][1] + boxes[i][3]) / 2 - cy))

            dx = dy = 0.0
            if target is not None:
                bx1, by1, bx2, by2 = boxes[target]
                tx, ty = (bx1 + bx2) / 2, (by1 + by2) / 2
                dx, dy = tx - cx, ty - cy

            active = key_down(vk)
            moved = (0, 0)
            if active and target is not None and math.hypot(dx, dy) > args.deadzone:
                moved = aim.step(dx, dy)
                if not args.dry_run:
                    force_foreground(hwnd)
                    if not left_down:
                        ax = rc.left + int((rc.right - rc.left) * args.anchor_x)
                        ay = rc.top + int((rc.bottom - rc.top) * args.anchor_y)
                        user32.SetCursorPos(ax, ay)
                        time.sleep(0.01)
                        user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
                        left_down = True
                    if moved != (0, 0):
                        user32.mouse_event(MOUSEEVENTF_MOVE, moved[0], moved[1], 0, 0)
            else:
                aim.reset()
                if not active:
                    release()

            frames += 1
            now = time.time()
            if now - last_log >= 1.0:
                name = NAME.get(int(clss[target]), str(int(clss[target]))) if target is not None else "-"
                print("[%5.1fs] %s 目标=%-5s 偏差=(%+6.1f,%+6.1f) 移动=(%+3d,%+3d) %s"
                      % (now - t_start, "★" if active else " ", name, dx, dy,
                         moved[0], moved[1], "(dry)" if args.dry_run else ""))
                last_log = now
                frames = 0

            if args.seconds and time.time() - t_start > args.seconds:
                break
    except KeyboardInterrupt:
        pass
    finally:
        release()
        grabber.release()
        print("\n已退出（左键已确保释放）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
