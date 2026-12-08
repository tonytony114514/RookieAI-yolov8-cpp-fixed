"""
demo_move.py — 真机验证「图片动 -> 鼠标动」

思路：把桌面伪装成一个"会随鼠标转视角"的游戏。
  光标向右注入 -> 游戏里视角右转 -> 画面里的目标相对屏幕左移
  所以窗口按 -(光标位移) 反向平移，误差才会真的收敛——这才和游戏里一样。

  1. 在 ROI（屏幕正中 320x320）位置开 480x320 无边框窗口，人像在里面左右滑动；
  2. 按住 T（ais.exe 锁定键），让 C++ 版自瞄真的往系统注入鼠标位移；
  3. 5ms 采样真实光标位置，把窗口按 -Δ光标 反向移动（模拟视角转动）；
  4. 画出「光标 X / 目标在屏幕上的 X / 窗口位移」三条曲线。

用法（先另开窗口跑 ais.exe，不加 --no-aim）：
  python tools\\demo_move.py --hold 6 --slide 100
  python tools\\demo_move.py --hold 6 --slide-only     # 对照组：不按 T，光标不动
"""
import argparse
import ctypes
import os
import threading
import time
import tkinter as tk

from PIL import Image, ImageDraw, ImageFont, ImageTk

HERE = os.path.dirname(os.path.abspath(__file__))
CPP = os.path.dirname(HERE)
SHOTS = os.path.join(CPP, "shots")
IMG = os.path.join(SHOTS, "game_enemy_preview.png")

ROI_X, ROI_Y, ROI = 800, 380, 320
WIN_W, WIN_H = 480, 320
WIN_X0 = ROI_X - (WIN_W - ROI) // 2
WIN_Y0 = ROI_Y
CENTER = (ROI_X + ROI // 2, ROI_Y + ROI // 2)

user32 = ctypes.windll.user32
user32.SetProcessDPIAware()


class PT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def cursor():
    p = PT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def key(vk, up=False):
    user32.keybd_event(vk, 0, 0x0002 if up else 0, 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hold", type=float, default=6.0)
    ap.add_argument("--slide", type=int, default=100)
    ap.add_argument("--period", type=float, default=2.4)
    ap.add_argument("--vk", type=lambda s: int(s, 0), default=0x54)
    ap.add_argument("--slide-only", action="store_true", help="不按 T（对照组）")
    ap.add_argument("--no-compensate", action="store_true", help="窗口不跟着反向移动")
    args = ap.parse_args()

    img = Image.open(IMG).convert("RGB")
    if img.size != (320, 320):
        img = img.resize((320, 320))

    root = tk.Tk()
    root.overrideredirect(True)
    state = {"wx": float(WIN_X0), "wy": float(WIN_Y0), "pending": 0.0, "imgx": 0.0}
    root.geometry(f"{WIN_W}x{WIN_H}+{WIN_X0}+{WIN_Y0}")
    root.attributes("-topmost", True)
    canvas = tk.Canvas(root, width=WIN_W, height=WIN_H, highlightthickness=0, bg="#101014")
    canvas.pack()
    photo = ImageTk.PhotoImage(img)
    item = canvas.create_image(0, 0, anchor="nw", image=photo)

    samples = []
    t_start = time.perf_counter()
    stop = {"v": False}
    compensate = not (args.slide_only or args.no_compensate)

    def tick():
        """16ms：滑动人像 + 应用累计的视角补偿"""
        if stop["v"]:
            return
        t = time.perf_counter() - t_start
        phase = (t % args.period) / args.period
        tri = 1.0 - abs(2.0 * phase - 1.0)
        x = (WIN_W - 320) / 2 + (tri - 0.5) * args.slide
        canvas.coords(item, x, 0)
        state["imgx"] = x
        if compensate:
            dx = state["pending"]
            state["pending"] = 0.0
            state["wx"] -= dx
            root.geometry(f"+{int(round(state['wx']))}+{int(round(state['wy']))}")
        root.after(16, tick)

    def sampler():
        t0 = time.perf_counter()
        prev = cursor()
        while time.perf_counter() - t0 < args.hold:
            c = cursor()
            d = c[0] - prev[0]
            if compensate:
                state["pending"] += d
                # 光标别跑出屏幕：离中心太远就悄悄拉回来，且这次跳变不计入补偿
                if abs(c[0] - CENTER[0]) > 220:
                    user32.SetCursorPos(CENTER[0], c[1])
                    prev = cursor()          # 重新读真实位置，避免把回中位移当成视角位移
                    samples.append((time.perf_counter() - t0, prev[0], prev[1],
                                    state["wx"], state["imgx"]))
                    time.sleep(0.005)
                    continue
            prev = c
            samples.append((time.perf_counter() - t0, c[0], c[1],
                            state["wx"], state["imgx"]))
            time.sleep(0.005)
        stop["v"] = True
        root.after(0, root.quit)

    if not args.slide_only:
        root.after(500, lambda: key(args.vk))
    root.after(0, tick)
    threading.Thread(target=sampler, daemon=True).start()
    root.mainloop()
    if not args.slide_only:
        key(args.vk, up=True)
    try:
        root.destroy()
    except tk.TclError:
        pass
    chart(samples, args)


def chart(samples, args):
    if len(samples) < 10:
        print("[!] 采样太少")
        return
    W, H = 1040, 520
    im = Image.new("RGB", (W, H), (18, 18, 22))
    d = ImageDraw.Draw(im)
    f = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 14)
    fb = ImageFont.truetype(r"C:\Windows\Fonts\msyhbd.ttc", 17)

    tmax = samples[-1][0]
    cur = [s[1] for s in samples]
    tgt = [s[3] + s[4] + 160 for s in samples]      # 人像中心在屏幕上的 X
    win = [s[3] for s in samples]                   # 窗口左边界 = 视角位置

    top, bot = 56, 330

    def X(t):
        return 70 + (t / tmax) * (W - 110)

    def panel(vals, lo, hi, label, color, fill=None):
        def Y(v):
            return bot - (v - lo) / max(1e-6, hi - lo) * (bot - top)
        d.text((16, 8 if label == "a" else 0), "", font=f)
        for v in range(int(lo), int(hi) + 1, max(1, int((hi - lo) / 5))):
            d.line([70, Y(v), W - 40, Y(v)], fill=(34, 34, 40), width=1)
            d.text((18, Y(v) - 8), str(v), font=f, fill=(120, 120, 130))
        d.line([(X(s[0]), Y(v)) for s, v in zip(samples, vals)], fill=color, width=2)

    lo = min(min(cur), min(tgt)) - 30
    hi = max(max(cur), max(tgt)) + 30
    d.text((16, 12), "上：真实光标 X（绿） vs 人像中心 X（蓝）      下：窗口位移 = 视角转动（橙）",
           font=fb, fill=(235, 235, 235))
    panel(cur, lo, hi, "a", (0, 220, 140))
    panel(tgt, lo, hi, "a", (90, 120, 255))
    d.line([70, bot, W - 40, bot], fill=(80, 80, 90), width=1)
    d.line([70, top, 70, bot], fill=(80, 80, 90), width=1)

    lo2, hi2 = min(win) - 10, max(win) + 10
    top2, bot2 = 370, 470
    for v in (lo2, (lo2 + hi2) / 2, hi2):
        y = bot2 - (v - lo2) / max(1e-6, hi2 - lo2) * (bot2 - top2)
        d.line([70, y, W - 40, y], fill=(34, 34, 40), width=1)
        d.text((18, y - 8), f"{v:.0f}", font=f, fill=(120, 120, 130))
    d.line([(X(s[0]), bot2 - (v - lo2) / max(1e-6, hi2 - lo2) * (bot2 - top2))
            for s, v in zip(samples, win)], fill=(255, 170, 60), width=2)
    for i in range(0, int(tmax * 10) + 1, 10):
        t = i / 10
        d.line([X(t), bot, X(t), bot + 4], fill=(80, 80, 90), width=1)
        d.text((X(t) - 10, bot2 + 8), f"{t:.0f}s", font=f, fill=(120, 120, 130))

    out = os.path.join(SHOTS, "mouse_follow.png")
    im.save(out)

    tail = samples[int(len(samples) * 0.4):]
    err = [abs(s[3] + s[4] + 160 - CENTER[0]) for s in tail]
    move = [abs(samples[i][1] - samples[i - 1][1]) for i in range(1, len(samples))]
    print(f"[ok] {out}")
    print(f"[stat] {len(samples)} samples / {tmax:.2f}s")
    print(f"[stat] cursor-x {min(cur)}..{max(cur)}   mean|target-center| {sum(err)/len(err):.1f}px")
    print(f"[stat] per-5ms move mean {sum(move)/len(move):.1f}px  max {max(move)}px")
    print(f"[stat] window-x {min(win):.0f}..{max(win):.0f}  (camera compensation)")


if __name__ == "__main__":
    main()
