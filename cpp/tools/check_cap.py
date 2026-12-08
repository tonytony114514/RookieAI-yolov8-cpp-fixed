# -*- coding: utf-8 -*-
r"""诊断 F8 存的 cap_XXXX.bmp 里到底有没有人。

用法（在 cpp 目录下）：
    ..\.venv\Scripts\python.exe tools\check_cap.py                 # 看最新一张 cap_*.bmp
    ..\.venv\Scripts\python.exe tools\check_cap.py cap_0003.bmp

输出：6 个类别各自的最高置信度 / 各阈值下能出几个框 / 最高分的候选框坐标。
如果 p 只有 0.0x，说明画面里没有模型认识的"身体/头"（或者颜色/位置不对）；
如果 p 到 0.3 以上而 ais.exe 上 box=0，那就是 C++ 那边阈值/类别/解码的问题。
"""
import glob
import os
import sys

import cv2
import numpy as np
import onnxruntime as ort

CLS = {0: "身体", 1: "头", 2: "队友", 3: "人机", 4: "倒地", 5: "道具"}
WANT = [0, 1]


def find_model():
    for p in (r"..\new\20260406_v8s_320.onnx",
              r"..\new\20260406_v8s_416.onnx",
              r"models\v8s_320_fp16.onnx"):
        if os.path.exists(p):
            return p
    raise SystemExit("找不到模型文件")


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    if args:
        path = args[0]
    else:
        cands = sorted(glob.glob("cap_*.bmp"), key=os.path.getmtime)
        if not cands:
            raise SystemExit("当前目录没有 cap_*.bmp：先在游戏里按 F8 存一张")
        path = cands[-1]
    bgr = cv2.imread(path, cv2.IMREAD_COLOR)
    if bgr is None:
        raise SystemExit(f"读不出来: {path}")
    print(f"图片: {path}  尺寸={bgr.shape[1]}x{bgr.shape[0]}  平均亮度={bgr.mean():.1f}")

    model_path = find_model()
    sess = ort.InferenceSession(model_path, providers=["DmlExecutionProvider", "CPUExecutionProvider"])
    inp = sess.get_inputs()[0]
    h, w = inp.shape[2], inp.shape[3]
    if bgr.shape[:2] != (h, w):
        bgr = cv2.resize(bgr, (w, h), interpolation=cv2.INTER_LINEAR)

    def run(rgb_order=True):
        img = bgr[:, :, ::-1] if rgb_order else bgr
        x = img.transpose(2, 0, 1)[None].astype(np.float32) / 255.0
        out = sess.run(None, {inp.name: np.ascontiguousarray(x)})[0]
        pred = out[0] if out.ndim == 3 else out
        if pred.shape[0] < pred.shape[1]:
            pred = pred.transpose(1, 0)          # → (N, 4+nc)
        return pred

    for rgb_order in (True, False):
        pred = run(rgb_order)
        boxes, scores = pred[:, :4], pred[:, 4:]
        tag = "RGB(正常)" if rgb_order else "BGR(反色对照)"
        print(f"\n--- {tag}  anchors={pred.shape[0]} 类数={pred.shape[1] - 4} ---")
        per = {c: float(scores[:, c].max()) for c in range(scores.shape[1])}
        print("  各类最高分: " + "  ".join(f"{c}:{CLS.get(c, '?')}={v:.3f}" for c, v in per.items()))
        for th in (0.05, 0.10, 0.20, 0.30, 0.50):
            n = int(sum(1 for i in range(pred.shape[0])
                        if max((scores[i, c] for c in WANT), default=0.0) >= th))
            print(f"  阈值 {th:.2f} → {n} 个候选")
        idx = np.argsort(-np.max(scores[:, WANT], axis=1))[:5]
        for i in idx:
            cx, cy, bw, bh = boxes[i]
            sc = max(scores[i, c] for c in WANT)
            cls = WANT[int(np.argmax([scores[i, c] for c in WANT]))]
            print(f"   top: p={sc:.3f} {CLS.get(cls, cls)} 中心=({cx:.0f},{cy:.0f}) 尺寸=({bw:.0f}x{bh:.0f})")


if __name__ == "__main__":
    main()
