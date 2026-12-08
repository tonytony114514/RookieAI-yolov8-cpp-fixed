"""
RookieAI 打包脚本（PyInstaller）
- 入口：run_app.py（已经包含 freeze_support 和 if __name__=="__main__" 保护）
- Qt 框架：PyQt5（Anaconda 官方构建，避免 DLL 兼容问题）
"""
import os
import sys
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)

args = [
    sys.executable, "-m", "PyInstaller",
    "--noconfirm",
    "--clean",
    "--name", "RookieAI",
    "--console",          # 保留控制台方便看日志；改成 --windowed 可去除黑框

    # ===== 所有数据/资源目录 =====
    "--add-data", "UI;UI",
    "--add-data", "Model;Model",
    "--add-data", "new;new",
    "--add-data", "Module;Module",
    "--add-data", "Utils;Utils",
    "--add-data", "customLib;customLib",
    "--add-data", "DLLs;DLLs",
    "--add-data", "images;images",
    "--add-data", "Tools;Tools",
    "--add-data", "yolov8n.pt;.",
    "--add-data", "__version__;.",
    "--add-data", "README.md;.",
    "--add-data", "Parameter_explanation.md;.",
    "--add-data", "Announcement.md;.",
    "--add-data", "CHANGELOG.md;.",

    # ===== 隐式导入（PyInstaller 分析不到的动态 import）=====
    "--hidden-import", "ultralytics",
    "--hidden-import", "cv2",
    "--hidden-import", "mss",
    "--hidden-import", "PyQt5",
    "--hidden-import", "PyQt5.uic",
    "--hidden-import", "PyQt5.QtCore",
    "--hidden-import", "PyQt5.QtGui",
    "--hidden-import", "PyQt5.QtWidgets",
    "--hidden-import", "win32api",
    "--hidden-import", "win32con",
    "--hidden-import", "pyautogui",
    "--hidden-import", "torch",
    "--hidden-import", "numpy",
    "--hidden-import", "PIL",
    "--hidden-import", "psutil",
    "--hidden-import", "pynput",
    "--hidden-import", "dxcam",
    "--hidden-import", "chardet",
    "--hidden-import", "requests",
    "--hidden-import", "onnx",
    "--hidden-import", "onnxruntime",

    # ===== 排除多余的 Qt 绑定（PyInstaller 要求只能打包一种 Qt）=====
    "--exclude-module", "PyQt6",
    "--exclude-module", "PySide6",
    "--exclude-module", "PySide2",
    "--exclude-module", "PyQt4",
    "--exclude-module", "shiboken2",
    "--exclude-module", "shiboken6",

    # ===== 全包收集 =====
    "--collect-all", "ultralytics",
    "--collect-all", "PyQt5",
    "--collect-submodules", "ultralytics",
    "--collect-submodules", "torch",

    # 入口使用 run_app.py（已经有 multiprocessing 安全保护）
    "run_app.py",
]

print("PyInstaller 启动参数：\n", " \\\n  ".join(args))
print()

result = subprocess.run(args, cwd=HERE)
sys.exit(result.returncode)
