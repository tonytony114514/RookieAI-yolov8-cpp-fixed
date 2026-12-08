"""
识别框偏移诊断：在游戏画面下运行，输出两张图 + 关键数据。

用法（游戏开着、准星对着目标时运行）：
    python Tools/diag_boxes.py

输出：
    images/diag_crop.png        320x320 裁剪图 + 模型画出的框（看框和敌人是否贴合）
    images/diag_screen_ctx.png  整屏缩小图 + 标出裁剪区域（看裁剪区是否对准准星）
    控制台打印：屏幕尺寸、裁剪区域、DPI 一致性、检出的框坐标

判断方法：
    · diag_crop 里框贴着敌人，但 diag_screen_ctx 里红框没套住准星
        → 裁剪区域偏了（DPI 缩放 / 多显示器 / 游戏窗口不在正中）
    · diag_crop 里框本身就偏
        → 模型或前处理问题，把这张图发我
"""
import os
import sys

import cv2
import numpy as np

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(HERE)
sys.path.insert(0, HERE)

# Module/config.py 用 argv[0] 的目录当项目根（Root），
# 从 Tools/ 里启动会算成 Tools/DLLs/...，这里先把 argv[0] 指回项目根。
sys.argv[0] = os.path.join(HERE, "run_app.py")

import onnxruntime  # noqa: F401  必须先于 PyQt5/ultralytics 导入（见 RookieAI.py）

CROP = 320


def main():
    import pyautogui
    from Module.config import Config
    from RookieAI import _create_mss, _load_model

    model_file = Config.get("model_file", "new/20260406_v8s_320.onnx")
    print(f"模型: {model_file}")

    with _create_mss() as sct:
        mon = sct.monitors[0]
        win_w, win_h = mon["width"], mon["height"]
        print(f"屏幕(mss 物理像素): {win_w}x{win_h}  原点=({mon['left']},{mon['top']})")

        try:
            pg = pyautogui.size()
            print(f"pyautogui.size(): {pg.width}x{pg.height}", end="")
            if (pg.width, pg.height) != (win_w, win_h):
                print("   ⚠ 与 mss 不一致！DPI 缩放会导致裁剪区域偏移")
            else:
                print("   ✅ 与 mss 一致")
        except Exception as e:
            print("pyautogui.size() 取不到:", e)

        # 与程序内完全一致的居中算法
        left = mon["left"] + (win_w - CROP) // 2
        top = mon["top"] + (win_h - CROP) // 2
        area = {"left": left, "top": top, "width": CROP, "height": CROP}
        print(f"裁剪区域: left={left} top={top} {CROP}x{CROP}")
        print(f"裁剪区中心(应等于游戏准星): ({left + CROP // 2}, {top + CROP // 2})")

        shot = sct.grab(area)
        crop = np.frombuffer(shot.rgb, dtype=np.uint8).reshape(
            (shot.height, shot.width, 3))[:, :, ::-1].copy()   # RGB→BGR

        full = sct.grab(mon)
        screen = np.frombuffer(full.rgb, dtype=np.uint8).reshape(
            (full.height, full.width, 3))[:, :, ::-1].copy()

    # 推理
    model = _load_model(model_file)
    conf = float(Config.get("confidence", 0.3))
    tc = Config.get("target_class", "0,1")
    classes = None if str(tc) == "ALL" else [int(c) for c in str(tc).split(",") if c.strip()]

    if getattr(model, "is_fast_engine", False):
        det = model.infer(crop, conf=conf, classes=classes)
        boxes = det[:, :4] if len(det) else np.zeros((0, 4))
        scores = det[:, 4] if len(det) else np.zeros((0,))
        print(f"推理后端: FastOnnxEngine {getattr(model, 'providers', '')}")
    else:
        r = model.predict(crop, conf=conf, classes=classes, verbose=False)
        b = r[0].boxes
        boxes = b.xyxy.cpu().numpy() if b is not None and len(b) else np.zeros((0, 4))
        scores = b.conf.cpu().numpy() if len(boxes) else np.zeros((0,))
        print(f"推理后端: ultralytics (conf={conf})")

    print(f"\n检出 {len(boxes)} 个框 (conf>={conf}, classes={classes}):")
    vis = crop.copy()
    for i, (b, s) in enumerate(zip(boxes, scores)):
        x1, y1, x2, y2 = [int(v) for v in b]
        print(f"  #{i} xyxy=({x1},{y1},{x2},{y2}) 中心=({(x1+x2)//2},{(y1+y2)//2}) conf={float(s):.3f}")
        cv2.rectangle(vis, (x1, y1), (x2, y2), (0, 255, 0), 2)

    # 画裁剪中心十字（游戏准星应在的位置）
    c = CROP // 2
    cv2.line(vis, (c - 12, c), (c + 12, c), (255, 0, 0), 1)
    cv2.line(vis, (c, c - 12), (c, c + 12), (255, 0, 0), 1)
    os.makedirs("images", exist_ok=True)
    cv2.imwrite("images/diag_crop.png", vis)

    # 整屏上下文：标出裁剪区
    ctx = cv2.resize(screen, (win_w // 2, win_h // 2), interpolation=cv2.INTER_AREA)
    x1, y1 = left // 2, top // 2
    x2, y2 = x1 + CROP // 2, y1 + CROP // 2
    cv2.rectangle(ctx, (x1, y1), (x2, y2), (0, 0, 255), 2)
    cv2.imwrite("images/diag_screen_ctx.png", ctx)

    print("\n已保存:")
    print("  images/diag_crop.png        裁剪图 + 框（看框是否贴合敌人）")
    print("  images/diag_screen_ctx.png  整屏 + 红框标出裁剪区（看是否套住准星）")


if __name__ == "__main__":
    main()
