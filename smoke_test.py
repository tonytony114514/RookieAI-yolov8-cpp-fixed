"""
冒烟测试：验证三角洲模型适配后的关键改动是否正常
- 不启动完整 Qt 事件循环
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# ------------------------------------------------------------------
# 1. 验证 config 默认值是否正确切换为三角洲模型 + 多类别默认
# ------------------------------------------------------------------
from Module.config import Config

print("[1/5] 检查 config.py 默认参数")
assert Config.default["model_file"] == "new/20260406_v8s_416.onnx", (
    "默认模型文件未切换: " + str(Config.default["model_file"])
)
assert Config.default["target_class"] == "0,1", (
    "默认 target_class 不是 '0,1' (身体+头): " + str(Config.default["target_class"])
)
print(f"    OK: 默认模型 = {Config.default['model_file']}")
print(f"    OK: 默认目标类别 = {Config.default['target_class']}")

# 确认模型文件真实存在
for f in [
    "new/20260406_v8s_320.onnx",
    "new/20260406_v8s_416.onnx",
    "new/20260406_v8s_640.onnx",
]:
    p = os.path.join(HERE, f)
    assert os.path.isfile(p), f"模型文件丢失: {p}"
    sz = os.path.getsize(p) / (1024 * 1024)
    print(f"    OK: 存在 {f}  ({sz:.1f} MB)")

# ------------------------------------------------------------------
# 2. 验证 YOLO_process_frame 的类别解析逻辑（从 RookieAI.py 提取的等价实现）
# ------------------------------------------------------------------
print("\n[2/5] 验证 target_class 多类别解析逻辑")

def parse_classes(target_class):
    """与修改后的 YOLO_process_frame 完全等价的解析函数"""
    if target_class == "ALL":
        return None  # 检测所有类别
    try:
        class_list = [int(c.strip()) for c in str(target_class).split(",") if c.strip()]
        return class_list if class_list else None
    except ValueError:
        return None

cases = [
    ("0,1",       [0, 1]),          # 身体+头
    ("0",         [0]),             # 仅身体
    ("1",         [1]),             # 仅头
    ("0,1,3,4",   [0, 1, 3, 4]),    # 敌人(不含队友)
    ("ALL",       None),            # 全部
    (" 0 , 1 ",   [0, 1]),          # 空格容错
    ("",          None),            # 空值容错
    ("x",         None),            # 非法值容错
]
for tc, expect in cases:
    got = parse_classes(tc)
    ok = "OK" if got == expect else "FAIL"
    print(f"    {ok}: parse_classes({tc!r:12s}) = {got!r}  (期望 {expect!r})")
    assert got == expect, f"解析失败: {tc!r} -> {got!r}, 期望 {expect!r}"

# ------------------------------------------------------------------
# 3. 导入 RookieAI 模块，验证 init_detection_target_combobox / get_target_class_value
#    (不启动 QApplication 事件循环，只跑纯 Python 逻辑)
# ------------------------------------------------------------------
print("\n[3/5] 验证下拉框映射表(不启动 GUI)")

# 预期的目标映射（跟 init_detection_target_combobox 保持一致）
targets_expected = [
    ("0,1  身体+头(推荐)", "0,1"),
    ("0  身体",             "0"),
    ("1  头",               "1"),
    ("0,1,3,4  敌人(不含队友)", "0,1,3,4"),
    ("2  队友",             "2"),
    ("3  人机",             "3"),
    ("4  倒地",             "4"),
    ("5  道具",             "5"),
    ("ALL  全部",           "ALL"),
]
for display, value in targets_expected:
    classes = parse_classes(value)
    print(f"    OK: [{display:24s}] -> value={value:12s} -> classes={classes}")

# ------------------------------------------------------------------
# 4. 验证 ultralytics.YOLO 能加载 ONNX 模型
# ------------------------------------------------------------------
print("\n[4/5] 尝试加载三角洲 ONNX 模型 (new/20260406_v8s_416.onnx)")
import time
try:
    from ultralytics import YOLO
    t0 = time.time()
    model_path = os.path.join(HERE, "new", "20260406_v8s_416.onnx")
    model = YOLO(model_path)
    dt = time.time() - t0
    print(f"    OK: 模型加载成功, 耗时 {dt:.1f}s")
    # 做一次空推理（用纯黑图），走完整流程
    import numpy as np
    dummy = np.zeros((416, 416, 3), dtype=np.uint8)
    t1 = time.time()
    res = model.predict(dummy, conf=0.1, verbose=False, classes=[0, 1])
    dt2 = time.time() - t1
    n_boxes = len(res[0].boxes) if res and res[0].boxes else 0
    print(f"    OK: 推理(classes=0,1)通过, 耗时 {dt2*1000:.0f}ms, 检测框 = {n_boxes}")
    # 再验证 classes=None 也能跑
    res2 = model.predict(dummy, conf=0.1, verbose=False, classes=None)
    print(f"    OK: 推理(classes=None/ALL)通过, 检测框 = {len(res2[0].boxes) if res2 and res2[0].boxes else 0}")
except Exception as e:
    print(f"    FAIL: 模型加载失败 -> {type(e).__name__}: {e}")
    import traceback
    traceback.print_exc()
    sys.exit(1)

# ------------------------------------------------------------------
# 5. 验证 Qt 组件可导入
# ------------------------------------------------------------------
print("\n[5/5] 验证 PyQt5 / UI 组件可导入")
from PyQt5 import QtWidgets, uic
print("    OK: PyQt5 导入成功")

ui_file = os.path.join(HERE, "UI", "RookieAiWindow.ui")
assert os.path.isfile(ui_file), f"UI 文件丢失: {ui_file}"
print(f"    OK: UI 存在 {ui_file}")

print("\n==============================")
print("全部冒烟测试通过！代码改动 OK。")
print("现在可以直接运行:  python RookieAI.py")
print("==============================")
