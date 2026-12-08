"""
RookieAI 启动引导脚本（PyQt5 版 / Windows multiprocessing 安全）
注意：Windows 下 multiprocessing 采用 spawn 方式，子进程会重新 import 主模块，
      所以必须把 RookieAiAPP 的实例化放到 if __name__ == '__main__' 保护块里。
"""
import multiprocessing
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    from RookieAI import RookieAiAPP
    app = RookieAiAPP()
    app.main()
