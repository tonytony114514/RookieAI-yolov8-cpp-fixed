"""
输入注入诊断：判断「游戏里不触发」是不是权限级别（UIPI）导致的。

用法：
    1. 先启动游戏，让游戏窗口在前台
    2. 运行：python diag_input.py
    3. 5 秒后它会打印前台窗口的进程是否以管理员身份运行

原理：
    Windows 的 UIPI（用户界面特权隔离）会丢弃「低权限进程发给高权限窗口」的
    合成输入。如果游戏是管理员启动的，而本程序不是，那么 mouse_event / SendInput
    打出去的移动在游戏里会被静默忽略 —— 表现就是「只在软件自己窗口里有效」。
"""
import ctypes
import sys
import time

import win32api
import win32con
import win32gui
import win32process
import win32security


def is_admin() -> bool:
    """当前进程是否以管理员身份运行。"""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def is_process_elevated(pid: int):
    """查询指定进程是否提权。返回 True / False / None(查不到)。"""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    try:
        h = win32api.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    except Exception:
        return None
    try:
        tok = win32security.OpenProcessToken(h, win32con.TOKEN_QUERY)
        return bool(win32security.GetTokenInformation(tok, win32security.TokenElevation))
    except Exception:
        return None
    finally:
        try:
            win32api.CloseHandle(h)
        except Exception:
            pass


def describe_foreground():
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd:
        return None
    title = win32gui.GetWindowText(hwnd)
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    return hwnd, title, pid, is_process_elevated(pid)


def main():
    print("=" * 62)
    print("RookieAI 输入注入诊断")
    print("=" * 62)

    admin = is_admin()
    print(f"本程序是否管理员运行: {'是' if admin else '否'}")

    print("\n请把游戏切到前台（5 秒后自动检测）…")
    for i in range(5, 0, -1):
        print(f"  {i}…", end="", flush=True)
        time.sleep(1)
    print()

    info = describe_foreground()
    if not info:
        print("没有取到前台窗口")
        return
    hwnd, title, pid, elevated = info
    print(f"\n前台窗口 : {title!r}")
    print(f"进程 PID : {pid}")
    if elevated is None:
        print("是否提权 : 查不到（可能跨位数或权限不足）")
    else:
        print(f"是否提权 : {'是（管理员）' if elevated else '否'}")

    print("\n" + "-" * 62)
    if elevated is True and admin is False:
        print("结论：❌ 权限不匹配")
        print("      游戏是管理员启动的，而本程序不是。")
        print("      Windows UIPI 会丢弃本程序注入的鼠标/键盘输入，")
        print("      所以只有鼠标在本程序窗口里时才『有效果』。")
        print()
        print("解决：右键本程序（或 python.exe / 启动脚本）→ 以管理员身份运行。")
        print("      另外注意：改动后需要连游戏一起重启，避免 UAC 会话不一致。")
    elif elevated is False and admin is True:
        print("结论：⚠ 本程序权限高于游戏。一般不影响，但建议两者一致。")
    elif elevated is True and admin is True:
        print("结论：✅ 权限一致（都用管理员）。")
        print("      若仍不触发，多半是游戏使用 RawInput / 反作弊过滤合成输入，")
        print("      请改用硬件级移动方式：KmBox / 飞易来USB / Logitech 驱动。")
    else:
        print("结论：✅ 权限一致（都不是管理员）。")
        print("      若仍不触发，考虑：")
        print("      · 游戏用 RawInput，过滤了 mouse_event → 换 KmBox/飞易来/Logitech")
        print("      · 游戏独占全屏导致抓不到画面 → 改无边框窗口")

    # 顺便测一下本进程注入是否可用（只动自己的光标，不影响游戏）
    print("\n" + "-" * 62)
    try:
        pos0 = win32api.GetCursorPos()
        win32api.mouse_event(win32con.MOUSEEVENTF_MOVE, 40, 0, 0, 0)
        time.sleep(0.15)
        pos1 = win32api.GetCursorPos()
        win32api.mouse_event(win32con.MOUSEEVENTF_MOVE, -40, 0, 0, 0)
        if pos1[0] != pos0[0]:
            print(f"mouse_event 注入 : ✅ 可用（光标 {pos0[0]} → {pos1[0]}）")
        else:
            print("mouse_event 注入 : ❌ 光标没有移动（可能被安全软件拦截）")
    except Exception as e:
        print(f"mouse_event 注入 : ❌ 调用失败 {e}")

    print("=" * 62)


if __name__ == "__main__":
    main()
