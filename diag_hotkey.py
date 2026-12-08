# -*- coding: utf-8 -*-
r"""
热键链路快速诊断：不启动 GUI，直接跑 win32 按键监听 + 条件判断。
用法：
  1) 打开 PowerShell / Anaconda Prompt
  2) cd C:\Users\18721\Desktop\RookieAI_yolov8
  3) python diag_hotkey.py
  4) 按提示进行：
       - 按住【鼠标右键】5 秒（默认瞄准热键）
       - 按住【鼠标侧键 X2】（前进键）3 秒
       - 按住【Shift + 鼠标右键】3 秒
"""
from __future__ import annotations
import time
import win32api
import win32con
import sys, os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from Module.config import Config
import Module.keyboard as kb

# --- 1) 读配置 ---
print("=" * 60)
print("🔧  当前配置项（热键相关）")
print("=" * 60)
keys_of_interest = [
    ("aimBot", "自瞄主开关"),
    ("mouse_Side_Button_Witch", "侧键瞄准开关"),
    ("lockKey", "瞄准热键（名称/十六进制）"),
    ("triggerType", "触发方式（显示文本）"),
    ("aim_range", "瞄准范围（像素）"),
    ("target_class", "检测类别"),
]
cfg = Config.read()
for k, desc in keys_of_interest:
    v = cfg.get(k, "<缺失>")
    print(f"  {desc:<22s} Config[\"{k}\"] = {v!r}")

# --- 2) 解析 lockKey 为 VK 码 ---
lockKey_cfg = cfg.get("lockKey", "VK_RBUTTON")
vk = kb.get_key_code_vk(lockKey_cfg) if isinstance(lockKey_cfg, str) else lockKey_cfg
if vk in (None, "UNKNOWN"):
    try:
        if isinstance(lockKey_cfg, str) and lockKey_cfg.lower().startswith("0x"):
            vk = int(lockKey_cfg, 16)
        elif isinstance(lockKey_cfg, int):
            vk = lockKey_cfg
    except Exception:
        vk = 0x02
try:
    vk_int = int(vk)
    if vk_int <= 0 or vk_int > 255:
        raise ValueError
except Exception:
    vk_int = 0x02

# 反查名字
name_by_vk = {v: k for k, v in kb.keys_maps_vk.items()}
name = name_by_vk.get(vk_int, f"UNKNOWN_VK(0x{vk_int:02X})")

print()
print("=" * 60)
print(f"🎯  最终锁定键解析结果: 0x{vk_int:02X}  ({name})")
print("=" * 60)

# --- 3) 监听按键 ---
print()
print("👉  开始监听按键（30 秒后自动结束）")
print("     请依次操作：")
print("       ① 按住【鼠标右键 VK_RBUTTON 0x02】5 秒")
print("       ② 按住【鼠标侧键 X2 0x05 (前进键)】3 秒")
print("       ③ 按一下【Shift】")
print()

t_end = time.time() + 30
hist = {}
last_state = {}

# 监听这些 VK
keys_to_watch = {
    vk_int: f"锁定键(lockKey)={name}",
    0x01:  "鼠标左键 VK_LBUTTON",
    0x02:  "鼠标右键 VK_RBUTTON",
    0x05:  "鼠标侧键 XBUTTON2 (前进)",
    0x06:  "鼠标侧键 XBUTTON1 (后退)",
    win32con.VK_SHIFT: "Shift",
    win32con.VK_LSHIFT: "左Shift",
    win32con.VK_RSHIFT: "右Shift",
}

try:
    while time.time() < t_end:
        now = time.time()
        for code, desc in keys_to_watch.items():
            pressed = bool(win32api.GetAsyncKeyState(code) & 0x8000)
            prev = last_state.get(code)
            if pressed != prev:
                if pressed:
                    event = "按下⏷"
                    hist[(desc, "down")] = hist.get((desc, "down"), 0) + 1
                else:
                    event = "松开⏶"
                last_state[code] = pressed
                ts = time.strftime("%H:%M:%S") + f".{int((now % 1) * 100):02d}"
                print(f"  [{ts}] {desc:<30s}  {event}   (VK=0x{code:02X})")
        time.sleep(0.02)
except KeyboardInterrupt:
    print("\n用户终止")

print()
print("=" * 60)
print("📋 小结（按下次数统计）")
print("=" * 60)
for (desc, ev), cnt in sorted(hist.items(), key=lambda x: -x[1]):
    action = "按下⏷" if ev == "down" else "松开⏶"
    print(f"  {desc:<30s}  {action}  x {cnt}")

print()
print("✅ 如何用上面的结果判断：")
print("  ①【锁定键】鼠标右键按下去有『按下⏷』『松开⏶』事件 → lockKey 解析正确")
print("  ②【侧键】鼠标侧键 X2 按下去有事件 → sideButton 链路没问题")
print("  ③【锁定键=0x01 VK_LBUTTON=左键】→ 配置锁死成左键了！这是『热键看似没反应』的第一元凶。")
print()
print("🧪 修复手段：")
print("  • 如果你看到 lockKey = 0x01（左键），请把 Data/settings.json 里的 lockKey 改成 'VK_RBUTTON'，或在 UI 里重新指定热键后点【保存】")
print("  • aimBot == False / sideButton == False → UI 里把相应 checkbox 打上勾 + 点【保存】")
print("  • 以上都没问题但仍不转 → 把瞄准范围 aim_range 拉到 300 再试，多半是 distance ≥ aim_range（目标在圈外）")
