"""
轻量 ONNX 推理引擎（绕过 ultralytics 的前后处理）。

为什么需要：
    实测 20260406_v8s_320.onnx：
        纯 ORT CPU            112 ms/帧
        ultralytics + CPU     281 ms/帧   ← 前后处理吃掉 170ms
        纯 ORT DirectML(GPU)    8 ms/帧
        ultralytics + DirectML 38~59 ms/帧  ← 前后处理又吃掉 30~50ms

    推理本身已经不是瓶颈了，瓶颈是 ultralytics 的 letterbox + torch NMS。
    这里自己实现「预处理 → ORT → 解码 → NMS」，总开销约 2~4ms。

设计取舍：
    - 只支持 detect 任务、固定输入尺寸（本项目截图就是 320x320，用不到 letterbox）
    - 输出兼容 YOLOv8/v11 的 (1, 4+nc, N) 与 (1, N, 4+nc) 两种排布
    - 任何异常都由调用方回退到 ultralytics，不影响可用性
"""
from __future__ import annotations

import numpy as np

try:
    import onnxruntime as ort
except Exception:      # 没装 onnxruntime 时本模块不可用，调用方会回退
    ort = None


def _nms(boxes: np.ndarray, scores: np.ndarray, iou_thres: float) -> np.ndarray:
    """纯 numpy 的贪心 NMS，返回保留索引。boxes 为 xyxy。"""
    if boxes.size == 0:
        return np.empty((0,), dtype=np.int64)

    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
    order = scores.argsort()[::-1]

    keep = []
    while order.size > 0:
        i = order[0]
        keep.append(i)
        if order.size == 1:
            break
        rest = order[1:]
        xx1 = np.maximum(x1[i], x1[rest])
        yy1 = np.maximum(y1[i], y1[rest])
        xx2 = np.minimum(x2[i], x2[rest])
        yy2 = np.minimum(y2[i], y2[rest])
        inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
        union = areas[i] + areas[rest] - inter
        iou = np.where(union > 0, inter / union, 0.0)
        order = rest[iou <= iou_thres]

    return np.asarray(keep, dtype=np.int64)


class FastOnnxEngine:
    """YOLO 检测模型的极简 ONNX 封装。"""

    def __init__(self, model_path: str, conf_thres: float = 0.25,
                 iou_thres: float = 0.45, prefer_gpu: bool = True,
                 threads: int = 2, log=None):
        if ort is None:
            raise RuntimeError("onnxruntime 未安装")

        self.conf_thres = float(conf_thres)
        self.iou_thres = float(iou_thres)
        self._log = log

        so = ort.SessionOptions()
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        so.intra_op_num_threads = max(1, int(threads))
        so.inter_op_num_threads = 1

        avail = ort.get_available_providers()
        providers = []
        if prefer_gpu:
            # DirectML 不需要 CUDA/cuDNN，Windows + 任意 DX12 显卡即可
            if "DmlExecutionProvider" in avail:
                providers.append("DmlExecutionProvider")
            elif "CUDAExecutionProvider" in avail:
                providers.append("CUDAExecutionProvider")
        providers.append("CPUExecutionProvider")

        self.session = ort.InferenceSession(model_path, so, providers=providers)
        self.providers = self.session.get_providers()
        self.input_name = self.session.get_inputs()[0].name
        shape = self.session.get_inputs()[0].shape
        # 固定输入尺寸（NCHW）
        try:
            self.input_h = int(shape[2])
            self.input_w = int(shape[3])
        except Exception:
            self.input_h = self.input_w = 320

        if self._log:
            self._log(f"FastOnnxEngine 就绪: {model_path} 后端={self.providers} "
                      f"输入={self.input_w}x{self.input_h}")

    # ------------------------------------------------------------------
    def _preprocess(self, frame_bgr: np.ndarray) -> np.ndarray:
        """BGR HWC uint8 → RGB CHW float32 NCHW。

        注意：模型输入尺寸（如 640）和采集尺寸（本项目 320）经常不同。
        这里缩放到模型输入尺寸，并记下缩放比，
        推理完成后必须把框**换算回原始帧坐标**（见 infer），
        否则画出来的框会整体偏移 —— 这正是「识别框和敌人对不上」的成因。
        """
        h, w = frame_bgr.shape[:2]
        self._sx = self.input_w / float(w) if w else 1.0
        self._sy = self.input_h / float(h) if h else 1.0
        if (h, w) != (self.input_h, self.input_w):
            import cv2
            frame_bgr = cv2.resize(frame_bgr, (self.input_w, self.input_h),
                                   interpolation=cv2.INTER_LINEAR)
        # BGR→RGB 的同时做通道转置，少一次拷贝
        rgb = frame_bgr[:, :, ::-1]
        x = rgb.transpose(2, 0, 1)[None].astype(np.float32)
        x *= 1.0 / 255.0
        return np.ascontiguousarray(x)

    def _postprocess(self, out: np.ndarray, classes=None) -> np.ndarray:
        """
        返回 (N, 6) 的 xyxy, conf, cls（像素坐标，相对**模型输入尺寸**）。
        调用方请用 infer()，它会把坐标换算回原始帧尺寸。
        """
        pred = out[0] if out.ndim == 3 else out
        # (4+nc, N) → (N, 4+nc)
        if pred.shape[0] < pred.shape[1]:
            pred = pred.transpose(1, 0)

        if pred.shape[1] < 5:
            return np.zeros((0, 6), dtype=np.float32)

        boxes_cxcywh = pred[:, :4]
        cls_scores = pred[:, 4:]

        if cls_scores.shape[1] > 1:
            cls_ids = cls_scores.argmax(axis=1)
            scores = cls_scores[np.arange(cls_scores.shape[0]), cls_ids]
        else:                      # 单类别模型
            scores = cls_scores[:, 0]
            cls_ids = np.zeros(scores.shape[0], dtype=np.int64)

        mask = scores >= self.conf_thres
        if classes is not None:
            mask &= np.isin(cls_ids, np.asarray(classes))
        if not mask.any():
            return np.zeros((0, 6), dtype=np.float32)

        cx, cy, bw, bh = (boxes_cxcywh[mask, i] for i in range(4))
        xyxy = np.stack([cx - bw / 2.0, cy - bh / 2.0,
                         cx + bw / 2.0, cy + bh / 2.0], axis=1).astype(np.float32)
        scores = scores[mask].astype(np.float32)
        cls_ids = cls_ids[mask].astype(np.float32)

        # 按类别分别做 NMS，避免不同类互相压制
        keep_all = []
        for c in np.unique(cls_ids):
            idx = np.where(cls_ids == c)[0]
            keep = _nms(xyxy[idx], scores[idx], self.iou_thres)
            keep_all.append(idx[keep])
        if not keep_all:
            return np.zeros((0, 6), dtype=np.float32)

        keep = np.concatenate(keep_all)
        keep = keep[scores[keep].argsort()[::-1]]
        return np.concatenate([xyxy[keep], scores[keep, None], cls_ids[keep, None]], axis=1)

    # ------------------------------------------------------------------
    def infer(self, frame_bgr: np.ndarray, conf: float | None = None,
              classes=None) -> np.ndarray:
        """返回 (N, 6) 的 [x1, y1, x2, y2, conf, cls]，坐标已换算回**原始帧**尺寸。

        模型输入 640 而采集 320 时，这一步会把框从 640 坐标系缩回 320，
        否则画框/瞄准都会整体偏移（乘 2 的错位）。
        """
        if conf is not None:
            self.conf_thres = float(conf)
        x = self._preprocess(frame_bgr)
        out = self.session.run(None, {self.input_name: x})
        det = self._postprocess(out[0], classes)

        # 换算回原始帧坐标
        sx = getattr(self, "_sx", 1.0) or 1.0
        sy = getattr(self, "_sy", 1.0) or 1.0
        if det.size and (sx != 1.0 or sy != 1.0):
            det = det.copy()
            det[:, [0, 2]] /= sx
            det[:, [1, 3]] /= sy
        return det

    @property
    def is_fast_engine(self) -> bool:
        return True
