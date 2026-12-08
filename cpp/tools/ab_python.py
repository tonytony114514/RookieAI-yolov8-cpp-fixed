import mss, numpy as np, onnxruntime as ort, json, sys

# 与 C++ 完全相同的 ROI 与预处理，跑同一个模型
MODEL = r'C:\Users\ADMIN\Desktop\ai玩耍\三角洲外挂\new\20260406_v8s_320.onnx'
so = ort.SessionOptions()
so.intra_op_num_threads = 1
sess = ort.InferenceSession(MODEL, so, providers=['DmlExecutionProvider', 'CPUExecutionProvider'])
name = sess.get_inputs()[0].name

def run(roi):
    x = np.ascontiguousarray(roi[:, :, ::-1].astype(np.float32).transpose(2, 0, 1)[None] / 255.0)
    o = sess.run(None, {name: x})[0][0]
    if o.shape[0] < o.shape[1]:
        o = o.T
    best = [float(o[:, 4 + i].max()) for i in range(6)]
    n = int(((o[:, 4] > 0.3) | (o[:, 5] > 0.3)).sum())
    return best, n

with mss.MSS() as s:
    m = {'left': 800, 'top': 380, 'width': 320, 'height': 320}
    for i in range(6):
        roi = np.array(s.grab(m))[:, :, :3]
        b, n = run(roi)
        print(f'py#{i} lum={roi.mean():6.1f} 身体={b[0]:.3f} 头={b[1]:.3f} 框(>0.3)={n}')
