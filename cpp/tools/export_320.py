import os, shutil, sys
os.environ.setdefault("YOLO_VERBOSE", "false")
from ultralytics import YOLO

root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pt = os.path.join(root, "yolov8n.pt")
out_dir = os.path.join(root, "cpp", "models")
os.makedirs(out_dir, exist_ok=True)

m = YOLO(pt)
p = m.export(format="onnx", imgsz=320, opset=12, simplify=True, dynamic=False, device="cpu")
print("exported:", p)
dst = os.path.join(out_dir, "yolov8n_320.onnx")
shutil.copyfile(p, dst)
print("copied:", dst, os.path.getsize(dst), "bytes")

import onnxruntime as ort
s = ort.InferenceSession(dst, providers=["CPUExecutionProvider"])
print("inputs:", [(i.name, i.shape, i.type) for i in s.get_inputs()])
print("outputs:", [(o.name, o.shape) for o in s.get_outputs()])
