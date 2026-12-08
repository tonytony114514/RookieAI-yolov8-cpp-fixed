"""
以管理员身份重新启动 RookieAI（会弹 UAC 确认框）。

为什么需要：
    游戏若以管理员身份运行，而本程序不是，Windows 的 UIPI 会丢弃本程序注入的
    鼠标输入。表现就是「只有鼠标在软件窗口里才有反应，进了游戏完全不触发」。

用法：
    python Tools/run_app_admin.py
    或双击本文件所在目录下的 run_as_admin.bat（如果有）
"""
import ctypes
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.path.join(HERE, "run_app.py")


def main():
    if not os.path.isfile(TARGET):
        print(f"找不到入口文件: {TARGET}")
        return 1

    try:
        already = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        already = False
    if already:
        print("当前已经是管理员，直接启动…", flush=True)
        # 注意：这里不能用 os.execv。Windows 下 os.execv 会调 _wexecv，
        # 实测在「python.exe 路径含中文」的情况下，子进程的脚本参数会丢，
        # 结果就是启动了一个空的 Python 交互环境（屏幕上只剩 >>> 提示符），
        # 界面永远出不来。用 subprocess 显式起子进程，参数就完整了。
        subprocess.Popen([sys.executable, TARGET], cwd=HERE)
        return 0

    print("正在请求管理员权限（请在 UAC 弹窗中点是）…")
    # ShellExecuteW 返回值 > 32 表示成功；5 表示用户拒绝了提权
    ret = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", sys.executable, f'"{TARGET}"', HERE, 1)
    if ret > 32:
        print("已启动新的管理员实例，本窗口可以关闭。")
        return 0
    if ret == 5:
        print("你取消了 UAC 提权。")
    else:
        print(f"启动失败，ShellExecuteW 返回 {ret}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
