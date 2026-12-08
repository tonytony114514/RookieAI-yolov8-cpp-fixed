import sys, os, time
import numpy as np, cv2, onnxruntime as ort

MODEL = r"C:\Users\ADMIN\Desktop\ai玩耍\三角洲外挂\new\20260406_v8s_320.onnx"
CONF = 0.30
IOU = 0.45
CLS = [0, 1]
NAMES = {0: "身体", 1: "头", 2: "队友", 3: "人机", 4: "倒地", 5: "道具"}


def load():
    so = ort.SessionOptions()
    so.intra_op_num_threads = 1
    provs = ort.get_available_providers()
    p = [x for x in ("DmlExecutionProvider", "CUDAExecutionProvider") if x in provs] or ["CPUExecutionProvider"]
    s = ort.InferenceSession(MODEL, so, providers=p)
    return s, s.get_providers()[0]


def infer(s, img320):
    x = (img320[:, :, ::-1].astype(np.float32).transpose(2, 0, 1)[None] / 255.0)
    nm = s.get_inputs()[0].name
    t0 = time.perf_counter()
    o = s.run(None, {nm: x})[0][0]
    dt = (time.perf_counter() - t0) * 1000
    if o.shape[0] < o.shape[1]:
        o = o.T                      # -> [N, 4+nc]
    return o, dt


def decode(o, conf):
    boxes = []
    for row in o:
        sc = row[4:]
        c = int(np.argmax(sc))
        best = float(sc[c])
        if best < conf:
            continue
        if c not in CLS:
            continue
        cx, cy, w, h = row[:4]
        boxes.append((best, c, cx - w / 2, cy - h / 2, w, h))
    boxes.sort(key=lambda b: -b[0])
    kept = []
    for b in boxes:
        ok = True
        for k in kept:
            ax1, ay1, ax2, ay2 = b[2], b[3], b[2] + b[4], b[3] + b[5]
            bx1, by1, bx2, by2 = k[2], k[3], k[2] + k[4], k[3] + k[5]
            ix = max(0.0, min(ax2, bx2) - max(ax1, bx1))
            iy = max(0.0, min(ay2, by2) - max(ay1, by1))
            inter = ix * iy
            u = b[4] * b[5] + k[4] * k[5] - inter
            if u > 0 and inter / u > IOU:
                ok = False
                break
        if ok:
            kept.append(b)
    return kept


def run(tag, src, s, dev, scale):
    h, w = src.shape[:2]
    img = cv2.resize(src, (320, 320), interpolation=cv2.INTER_LINEAR)
    o, dt = infer(s, img)
    sc = o[:, 4:]
    mx = sc.max(axis=0)
    print(f"--- {tag}  源={w}x{h}  推理 {dt:.1f}ms  设备={dev}")
    print("    类别最高分: " + "  ".join(f"{NAMES[i]}={mx[i]:.3f}" for i in range(len(mx))))
    for th in (0.10, 0.20, 0.30):
        n = int(((sc.max(axis=1) >= th)).sum())
        print(f"    锚点 >{th:.2f} = {n}")
    boxes = decode(o, CONF)
    vis = cv2.resize(src, (320, 320), interpolation=cv2.INTER_LINEAR).copy()
    for b in boxes:
        s_, c, x, y, bw, bh = b
        cv2.rectangle(vis, (int(x), int(y)), (int(x + bw), int(y + bh)), (0, 255, 0), 1)
        cv2.putText(vis, f"{NAMES[c]} {s_:.2f}", (int(x), max(9, int(y) - 2)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.3, (0, 255, 255), 1)
    out = f"_t_{tag.replace(' ', '_')}.png"
    cv2.imwrite(out, vis)
    print(f"    解码后框数={len(boxes)}  最高分={boxes[0][0]:.3f}" if boxes else "    解码后框数=0")
    for b in boxes[:6]:
        print(f"      {NAMES[b[1]]} {b[0]:.3f}  中心=({b[2]+b[4]/2:.0f},{b[3]+b[5]/2:.0f})  {b[4]:.0f}x{b[5]:.0f}")
    print(f"    标注图 -> {out}")


src = sys.argv[1] if len(sys.argv) > 1 else "1.png"
img = cv2.imread(src)
if img is None:
    print("读不到", src); sys.exit(1)
s, dev = load()
h, w = img.shape[:2]

# 1) 整图缩到 320（模拟“全屏缩放”路线）
run("whole 320", img, s, dev, 1.0)
# 2) 中心 320x320 裁切，不缩放（= 现在的运行时路线）
c = img[(h - 320) // 2:(h - 320) // 2 + 320, (w - 320) // 2:(w - 320) // 2 + 320]
if c.shape[0] == 320:
    o, dt = infer(s, c)
    sc = o[:, 4:]
    mx = sc.max(axis=0)
    print(f"--- center-crop 320x320 (运行时路线)  推理 {dt:.1f}ms")
    print("    类别最高分: " + "  ".join(f"{NAMES[i]}={mx[i]:.3f}" for i in range(len(mx))))
    boxes = decode(o, CONF)
    vis = c.copy()
    for b in boxes:
        s_, cl, x, y, bw, bh = b
        cv2.rectangle(vis, (int(x), int(y)), (int(x + bw), int(y + bh)), (0, 255, 0), 1)
        cv2.putText(vis, f"{NAMES[cl]} {s_:.2f}", (int(x), max(9, int(y) - 2)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.3, (0, 255, 255), 1)
    cv2.imwrite("_t_center.png", vis)
    print(f"    解码后框数={len(boxes)}  标注图 -> _t_center.png")
    for b in boxes[:6]:
        print(f"      {NAMES[b[1]]} {b[0]:.3f}  中心=({b[2]+b[4]/2:.0f},{b[3]+b[5]/2:.0f})")
