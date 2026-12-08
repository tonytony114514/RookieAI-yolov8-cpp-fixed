import contextlib
import math
import multiprocessing
import os
import queue
import random
import subprocess
import sys
import threading
import time
import cv2
import mss
import numpy as np
import pyautogui
import win32api
import win32con
from math import sqrt

# 禁止 ultralytics 在缺依赖时自动 pip 安装：
#   它的 AutoUpdate 走的是 PATH 上的 pip，会把包装进「全局 Python」而不是当前 venv，
#   污染环境又让人一头雾水；更糟的是每次 predict 都会重试一遍，单帧能拖到好几秒。
#   依赖已由 requirements.txt 固定，离线也应当能跑，这里直接关掉。
#   必须在 import ultralytics 之前设置（ultralytics.utils 导入时就会读取）。
os.environ.setdefault("YOLO_AUTOINSTALL", "false")

# 必须在 PyQt5 / ultralytics 之前导入 onnxruntime：
#   PyQt5 的 Qt5 运行库一旦先加载，再 import onnxruntime 就会
#   "DLL load failed while importing onnxruntime_pybind11_state"；
#   反过来（先 ORT，后 PyQt5）完全正常。这里提前固定导入顺序。
try:
    import onnxruntime  # noqa: F401
except Exception:
    pass


def _create_mss(prefer_directx: bool = True):
    """
    创建 mss 屏幕抓取实例，并兼容不同版本的 mss：
    - mss 5.x ~ 9.x：支持 backend='directx'，走 D3D 加速抓取
    - mss 10.x：**仍然接受 backend 参数，但只实现了 'gdi'**。
                传 'directx' / 'wgc' 会抛
                ScreenShotError: Backend 'directx' not (yet?) implemented.
                旧实现只 except TypeError，兜不住这个异常，
                于是直接冒到 UI →「获取视频信号时发生错误」。
    - mss 10.2+：mss.mss() 已被标记弃用，推荐用 mss.MSS()
    """
    factory = getattr(mss, "MSS", None) or getattr(mss, "mss", None)
    if factory is None:
        raise RuntimeError("mss 模块缺少 MSS / mss 构造入口")

    if prefer_directx:
        try:
            return factory(backend="directx")
        except Exception as exc:
            # 加速后端存不存在取决于 mss 版本和平台；任何一种失败都退回默认即可
            try:
                from Module.logger import logger
                logger.debug(f"mss backend 'directx' 不可用，回退默认后端: {exc}")
            except Exception:
                pass

    # 依次尝试 gdi → 无参默认构造
    for backend in ("gdi", None):
        try:
            return factory(backend=backend) if backend else factory()
        except Exception:
            continue
    return factory()


_GRAB_MAX_RETRIES = 3


def _log_grab_retry(attempt, error):
    logger.warning(
        f"抓屏失败，重建 mss 实例后重试 ({attempt}/{_GRAB_MAX_RETRIES}): {error}")


def _grab_with_retry(sct, area, max_retries=_GRAB_MAX_RETRIES, on_retry=_log_grab_retry):
    """
    抓一帧，失败就重建 mss 实例再试一次。

    BitBlt 报「由于线程退出或应用程序请求，已中止 I/O 操作」
    (ERROR_OPERATION_ABORTED = 995) 基本都是一次性的：
    游戏切/退全屏、改分辨率或刷新率、UAC 安全桌面、锁屏、
    远程桌面重连、显卡驱动重置…… 原来的 GDI 句柄随之失效。

    旧实现遇到一次就直接 break，导致整个采集循环退出、预览卡死。
    这里改成重试，只有连续失败才把异常抛给上层。

    返回 (img, sct)：sct 可能是重建后的新实例，调用方必须接住返回值。
    """
    last_error = None
    for attempt in range(max(1, max_retries)):
        try:
            return sct.grab(area), sct
        except Exception as e:
            last_error = e
            if on_retry is not None:
                try:
                    on_retry(attempt + 1, e)
                except Exception:
                    pass
            try:
                sct.close()
            except Exception:
                pass
            time.sleep(0.05)
            # 还有下一次尝试才重建，避免最后一次失败后白建一个实例
            if attempt + 1 < max_retries:
                try:
                    sct = _create_mss()
                except Exception as create_error:
                    last_error = create_error
                    time.sleep(0.2)
    raise last_error


def _load_theme() -> str:
    """
    读取 UI/theme.qss 并返回可直接喂给 setStyleSheet 的字符串。
    - @ROOT@ 占位符替换成项目根目录的绝对路径（QSS 里的 url() 是相对工作目录的，
      换成绝对路径后无论如何启动都能找到图标）
    - 主题缺失时返回空串，程序按系统默认外观运行，不会因为少了 qss 就起不来
    """
    try:
        from Module.config import Root
        with open(Root / "UI" / "theme.qss", "r", encoding="utf-8") as f:
            return f.read().replace("@ROOT@", str(Root).replace("\\", "/"))
    except Exception:
        return ""


def _default_model_path() -> str:
    """项目自带的兜底模型（绝对路径，不依赖当前工作目录）。"""
    from Module.config import Root
    return str(Root / "yolov8n.pt")


def _project_relative(path) -> str | None:
    """把项目目录内的绝对路径转成相对路径（用于写回配置）；不在项目内返回 None。"""
    from Module.config import Root
    try:
        rel = os.path.relpath(str(path), str(Root))
    except (ValueError, TypeError):
        return None
    if rel.startswith(".."):
        return None
    return rel.replace("\\", "/")


def _resolve_model_path(raw) -> str:
    """
    把配置里的模型路径解析成「当前机器上真实存在」的路径。

    配置里的 model_file 常常是绝对路径（分享的 Data/settings.json 会带着别人
    机器上的 C:/Users/xxx/... ），换台机器必然找不到。这里按优先级依次尝试：

        原值（绝对且存在）
        Root / 原值
        Root / new / 文件名
        Root / Model / 文件名
        Root / 文件名

    全都找不到就原样返回，交给后面的兜底逻辑处理。
    """
    from Module.config import Root

    if not raw:
        return _default_model_path()

    p = str(raw).strip().replace("\\", "/")
    if not p:
        return _default_model_path()
    # 支持 %USERPROFILE% / ~ 这类写法
    p = os.path.expanduser(os.path.expandvars(p))

    name = os.path.basename(p)
    candidates = []
    if os.path.isabs(p) or (len(p) > 1 and p[1] == ":"):
        candidates.append(p)
    candidates += [
        str(Root / p),
        str(Root / "new" / name),
        str(Root / "Model" / name),
        str(Root / name),
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    return p


def _prepare_model_file(model_file, on_warning, on_fatal) -> str:
    """
    确保拿到一个确实存在的模型文件，返回最终使用的路径。

    - 正常：直接返回
    - 配置的模型不存在、但兜底模型在：on_warning(消息) 后返回兜底模型
      （注意：这只是「降级」，不算初始化失败，不要发 loading_error）
    - 兜底模型也没有：on_fatal(消息) 后抛 FileNotFoundError
    """
    if model_file and os.path.isfile(model_file):
        return model_file

    fallback = _default_model_path()
    tried = str(model_file) if model_file else "(空)"

    if os.path.isfile(fallback):
        on_warning(f"模型文件未找到: {tried}，已自动改用 {os.path.basename(fallback)}")
        return fallback

    msg = f"模型文件不存在，且兜底模型 {os.path.basename(fallback)} 也缺失: {tried}"
    on_fatal(msg)
    raise FileNotFoundError(msg)

def _put_recoil_status(queue, active, px):
    """把压枪状态推给 UI（用于预览徽标），队列满了也不影响压枪本身。"""
    if queue is None:
        return
    try:
        queue.put_nowait(("recoil_status", bool(active), int(px)))
    except Exception:
        pass


def _queue_put_latest(q, item):
    """
    往 maxsize=1 的预览队列里放帧，满了就丢旧帧，绝不阻塞。

    原来是 `q.put(frame)`：队列只有 1 格，只要 UI 线程慢一拍（渲染卡、窗口
    最小化、切到别的标签页），推理进程就会**卡在 put 上**——推理帧率被 UI
    拖着走，越卡越慢，越慢框越旧，自瞄越飘。改成「新帧覆盖旧帧」语义后，
    推理链路和 UI 完全解耦：UI 跟不上只会少显示几帧，不会反压推理。
    """
    if q is None:
        return
    try:
        q.put_nowait(item)
        return
    except Exception:
        pass
    try:
        q.get_nowait()
    except Exception:
        pass
    try:
        q.put_nowait(item)
    except Exception:
        pass


# [卡顿] 日志限流：同一进程里最多 1 秒打一条，否则一次 GPU 抖动就是几万行写盘
_SLOW_WARN_NEXT_TS = 0.0
_SLOW_WARN_SUPPRESSED = 0


def _log_slow_frame(total_ms, model_ms, n_boxes, threshold_ms=40.0):
    """单帧推理超标告警（限流 1 条/秒，其余计数，下一条汇总补上）。"""
    global _SLOW_WARN_NEXT_TS, _SLOW_WARN_SUPPRESSED
    if total_ms < threshold_ms:
        return
    now = time.perf_counter()
    if now < _SLOW_WARN_NEXT_TS:
        _SLOW_WARN_SUPPRESSED += 1
        return
    _SLOW_WARN_NEXT_TS = now + 1.0
    _extra = f"（另有 {_SLOW_WARN_SUPPRESSED} 帧同样超标已省略）" if _SLOW_WARN_SUPPRESSED else ""
    _SLOW_WARN_SUPPRESSED = 0
    logger.warning(
        f"[卡顿] 单帧推理 {total_ms:.0f}ms（其中模型 {model_ms:.0f}ms），"
        f"检出 {n_boxes} 个框{_extra}")


_ORT_TUNED = False


def _tune_onnxruntime():
    """
    调优 ONNX Runtime 的 CPU 线程数（默认 2）。

    实测同一台机器、同一模型 (20260406_v8s_320.onnx)、同一输入：

        默认线程    177.6 ms/帧
        intra_op=2   88.9 ms/帧   ← 快一倍
        intra_op=4   98.8 ms/帧
        intra_op=8  141.6 ms/帧   ← 线程再多反而更慢（超线程争用 + 降频）

    ultralytics 内部创建 InferenceSession 时不传 sess_options，所以这里拦一层，
    只在调用方没指定时注入。可用配置项 ort_threads（1~8）覆盖。

    注意：必须在 YOLO(...) 之前调用，且每个进程各调用一次。
    """
    global _ORT_TUNED
    if _ORT_TUNED:
        return
    try:
        import onnxruntime as ort

        threads = 2
        try:
            from Module.config import Config
            threads = int(Config.get("ort_threads", 2) or 2)
        except Exception:
            pass
        threads = max(1, min(int(threads), 8))

        orig_init = ort.InferenceSession.__init__

        def _patched_init(self, path_or_bytes, sess_options=None, providers=None, **kwargs):
            if sess_options is None:
                so = ort.SessionOptions()
                so.intra_op_num_threads = threads
                so.inter_op_num_threads = 1
                so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                sess_options = so
            return orig_init(self, path_or_bytes, sess_options, providers, **kwargs)

        ort.InferenceSession.__init__ = _patched_init
        _ORT_TUNED = True
        logger.info(f"ONNX Runtime 线程数 = {threads}（配置项 ort_threads 可调 1~8）")
    except Exception as e:
        logger.warning(f"ONNX Runtime 调优失败，沿用默认设置: {e}")


def _load_model(model_path, log=None):
    """
    统一的模型加载入口。

    - `.onnx` 且配置项 fast_onnx 为真（默认）→ 用 Module/fast_onnx.py 的
      FastOnnxEngine：自己预处理 + ORT + numpy NMS，320 输入实测 8.8ms/帧（≈113FPS），
      而 ultralytics 端到端要 38~59ms（它的 letterbox + torch NMS 占了大头）。
    - 其它格式（.pt/.engine/.trt）或 fast 引擎初始化失败 → 回退 ultralytics。

    返回对象如果带 is_fast_engine=True，YOLO_process_frame 会走快速分支。
    """
    path = str(model_path)

    use_fast = True
    try:
        from Module.config import Config
        use_fast = bool(Config.get("fast_onnx", True))
    except Exception:
        pass

    if use_fast and path.lower().endswith(".onnx"):
        try:
            from Module.fast_onnx import FastOnnxEngine
            engine = FastOnnxEngine(path, conf_thres=0.25,
                                    log=log or logger.info)
            # ---- 显卡推理自检：没有 DML/CUDA 就只能 CPU 推理（单帧 50~90ms，
            # 打游戏必卡）。这种情况九成是用了没装 onnxruntime-directml 的
            # 解释器（例如系统 python 而不是项目自带 .venv），必须喊出来。
            _provs = getattr(engine, "providers", None) or []
            if not any(p.startswith(("Dml", "CUDA")) for p in _provs):
                try:
                    import onnxruntime as _ort
                    _avail = _ort.get_available_providers()
                except Exception:
                    _avail = ["?"]
                logger.warning(
                    f"没有 GPU 推理后端（onnxruntime 可用={_avail}），"
                    f"现在只能 CPU 推理：单帧会慢 5~10 倍，游戏一定卡。"
                    f"请用项目自带的 .venv\\Scripts\\python.exe 启动，"
                    f"或 pip install onnxruntime-directml")
            return engine
        except Exception as e:
            logger.warning(f"FastOnnxEngine 初始化失败，回退 ultralytics: {e}")

    _tune_onnxruntime()
    return YOLO(path)


_AIM_MAX_GAIN = 0.30      # 单帧最多走剩余距离的 30%（3 帧延迟下 ≈1/3 是不过冲上限）
#   为什么是 0.22 而不是更大：从抓帧到鼠标真正生效有 2~3 帧延迟，
#   控制环的稳定条件是「单帧增益 × 延迟帧数 < 1」。0.35 × 3 ≈ 1.05 → 会左右摆；
#   0.22 × 3 ≈ 0.66 → 收敛稳定。这也是「瞄准到人后左右摆」的主因。
_AIM_MAX_PIXELS = 150.0   # 单帧最大位移（像素）
# 每秒最多注入多少像素的位移。
# 单帧上限只挡「瞬间跳变」，挡不住「高帧率 × 大位移」的总量：143 FPS 时
# 每帧 150px = 每秒 2 万像素的合成鼠标事件，Windows 的系统输入队列会被灌满，
# 玩家自己的键鼠事件只能排在后面 —— 表现就是「一瞄移动目标，操作就延迟几秒」。
# 按 dt 分摊预算：60FPS 下每帧最多 66px，143FPS 下每帧最多 28px。
_AIM_MAX_PX_PER_SEC = 4000.0
#   原来 60，快速跟枪（目标横向滑步）时明显拖后腿：目标 300px/s、60FPS 时
#   每帧只差 5px 不受限，但低帧率（30FPS=10px/帧）叠加视线抖动就会撞上限。
#   用户反馈「不够跟手」后提到 110 → 150：大角度甩枪不再被上限拖住。
_AIM_TARGET_SMOOTH = 0.90  # 目标点低通系数（越小越稳、越大越跟手）
# 说明：0.90 接近透传。目标点已经在 video 侧做过跟踪+打提前量，
# 这里再压一次就等于把延迟叠加两层，手感直接变「黏」。保留它只为
# 极端抖动时兜底，正常情况几乎不生效。
_AIM_SMOOTH_FAST = 1.0     # 目标快速移动时允许的最大低通系数（1.0 = 不滤波）
_AIM_SMOOTH_CAP_MIN = 0.55 # 小框（远距离）时的低通上限：远目标检测抖得厉害，别全跟
_AIM_SMOOTH_REF_W = 70.0   # 框宽到这个像素才允许用满 _AIM_SMOOTH_FAST
#   0.92 → 0.96：60fps 下 300px/s 的跟随滞后 0.4px → 0.2px。
#   再往上（如 1.0）就等于不平滑，检测框抖动会直接反应到准星上。
_AIM_TARGET_FAST_PX_S = 380.0  # 超过这个速度(px/s)才算「真在快速移动」
#   原来是 150：远距离目标框只有十几像素，检测中心抖 2~3px/帧就能顶到 120~180px/s，
#   于是每帧都被判成「快速移动」，alpha 直接拉满 0.96 —— 准星就跟着噪声抖。
_AIM_TRACK_MIN_HITS = 4        # 至少连续认到这么多帧才允许「丢失时外推」
_AIM_TRACK_MAX_SPEED = 1200.0  # 估计速度超过这个值(px/s)基本是噪声，不去外推
_AIM_TRACK_MAX_DRIFT = 20.0    # 外推最多漂多少像素（防止越推越偏）
# 「打提前量」：整套链路（抓屏→推理→平滑→注入→游戏响应）加起来有几十毫秒延迟，
# 目标越走越快，瞄当前中心就必然落在它后面。按估计速度往前送 _AIM_LEAD_MS。
_AIM_LEAD_MS = 90.0            # 提前量（毫秒）= 整条链路延迟估计（实测最优点 90~110ms）
_AIM_LEAD_MAX_PX = 40.0        # 提前量最多送这么多像素
_AIM_LEAD_MIN_SPD = 40.0       # 速度低于这个值不送提前量（静止目标不该被推）
#   260 → 150：更早进入跟手模式。走路横移约 150~300px/s，
#   原来要跑到很快才满增益，日常跟枪一直是「半黏」状态。
_AIM_RANGE_MARGIN = 1.25   # 瞄准范围判定放宽倍率（圈边缘的目标也算在范围内）
_AIM_TRACK_MEMORY_MS = 260  # 目标短暂丢失时，按上一位置+速度外推的时长
# 滞回（deadband）：误差超过 ENGAGE 才开始追，追到 RELEASE 以内就停。
# 检测框中心每帧抖 ±2~5px，没有滞回的话准星会一直跟着这点噪声左右蹭。
_AIM_ENGAGE_PX = 3.0      # 超过这个误差才动（5 → 3，收得更紧）
_AIM_RELEASE_PX = 1.0     # 追到这个范围内就停手（必须小于 ENGAGE，形成滞回）
# 「抢帧」：刚咬住目标的那几帧用大增益快速拉近，之后立刻回到普通增益。
# 全程用 0.48 会因链路延迟震荡，全程用 0.22 又拖沓（约 0.45 秒才锁上）——
# 只在锁定瞬间加速，兼顾快和稳。
_AIM_ACQUIRE_GAIN = 0.34   # 抢帧时的单帧增益（3 帧 × 0.34 ≈ 1.0，刚好不过冲）
_AIM_ACQUIRE_FRAMES = 3    # 最多抢几帧
_AIM_ACQUIRE_PX = 45.0     # 每 45px 误差多抢一帧（小偏差不值得抢）
# 「锁定力度」：把上面的增益整体乘一个倍数，用户可在「平滑瞄准」设置里调。
#   1.0 = 上面这些保守默认；1.6 = 默认档（快得多）；2.0 = 最激进。
#   为什么做成倍数而不是直接写死更大：链路延迟（抓帧→推理→注入→游戏响应）
#   因人而异，同样的增益在桌面版稳，在投屏/模拟器上就可能左右摆。
#   留一个滑杆让用户在自己机器上找到「最快且不摆」的那一点。
_AIM_LOCK_POWER_DEFAULT = 1.6
_AIM_LOCK_POWER_MIN = 0.6
_AIM_LOCK_POWER_MAX = 2.0
# 单帧增益硬上限。闭环链路（抓帧→推理→写共享内存→鼠标进程推）有 2~3 帧延迟，
# 稳定条件是「单帧增益 × 延迟帧数 < 1」；60FPS 下 3 帧延迟时 >0.33 就会过冲来回摆。
# 实测 0.62 在 60FPS 下必抖（推过头 → 下一帧看到反向误差 → 推回来），这就是「越改越抖」。
_AIM_GAIN_CEIL = 0.30      # 锁定力度 1.6 档时的上限
_AIM_GAIN_CEIL_HARD = 0.34 # 力度拉到 2.0 也不许超过
# 近端衰减：误差小时只给很小比例，远距离照旧敢冲。
# 不加这个的话，1~3px 的检测抖动会被放大成来回抽动。
_AIM_NEAR_FLOOR_PX = 2.0
_AIM_NEAR_SCALE_PX = 8.0    # 误差到这个像素数就给满增益：只在最后几像素减速，
                             # 不要一进 26px 就开始爬，那会让准星「黏」在目标边上
_AIM_NEAR_MIN_RATIO = 0.12

# ---- 可疑检测框过滤（抑制「莫名乱识别」）----
# 置信度 0.3 时模型会把杂物认成人。真正的敌人框在 320 裁剪里一般
# 宽高 12~200px、宽高比 0.2~5；噪点更小、栏杆/文字条更扁、背景会几乎铺满。
_BOX_MIN_SIDE = 8.0       # 宽或高小于这个值直接丢掉（像素）
_BOX_MIN_AREA = 150.0     # 面积下限（像素²）
_BOX_MIN_RATIO = 0.18     # 宽/高 下限（窄高的人体约 0.25~0.5）
_BOX_MAX_RATIO = 5.0      # 宽/高 上限（扁长条不是人）
# 单个目标被连续看到的帧数：一帧就被认成人的大概率是误检，
# 而且「框 A → 框 B」这种换框会重置计数，所以只有同一个人连着出现才允许瞄准。
_BOX_CONFIRM_HITS = 2
# 推理帧率上限：0 = 不限。吃满 CPU 会让游戏本体掉帧
_DEFAULT_MAX_INFER_FPS = 60


def _clamp_max_infer_fps(value) -> float:
    """把配置里的 max_infer_fps 规整成可用值。

    0 / 负数 / 乱填 → 用默认 60。
    旧实现把 0 当成「不限」直接跑 144，采集循环一秒抓 143 帧、吃满一个核，
    表现就是「输入操作延迟几秒」（UI 线程和游戏抢 CPU）。所以这里不再允许「不限」，
    想要极限就把值调到 144。
    """
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = float(_DEFAULT_MAX_INFER_FPS)
    if v != v or v <= 0:          # NaN 或非正数
        v = float(_DEFAULT_MAX_INFER_FPS)
    if v > 144.0:
        v = 144.0
    return v


def _aim_gain_per_frame(k: float, dt: float) -> float:
    """
    指数逼近的单帧增益：1 - exp(-k·dt)。

    - 单帧位移 = 剩余距离 × 本函数返回值，结果恒小于 1 → **数学上不可能冲过头**
    - 按真实 dt 计算，所以 10FPS 与 100FPS 的收敛速度一致（手感与帧率无关）
    - k 由「瞄准速度 / 每度像素」换算而来，保持原 UI 滑块的语义
    - 额外钳到 _AIM_MAX_GAIN：高灵敏度 + 近点加速倍率叠加时，
      单帧也不至于一次吃掉小半个屏幕（那正是"拉过头再弹回"的来源）
    """
    try:
        dt = min(0.05, max(0.001, float(dt)))
        k = max(0.0, float(k))
    except Exception:
        return 0.0
    gain = 1.0 - math.exp(-k * dt)
    return min(gain, _AIM_MAX_GAIN)


def _clamp_lock_power(value) -> float:
    """把「锁定力度」夹进允许范围，非法值退回默认档。"""
    try:
        v = float(value)
    except Exception:
        return _AIM_LOCK_POWER_DEFAULT
    if v != v:  # NaN
        return _AIM_LOCK_POWER_DEFAULT
    return max(_AIM_LOCK_POWER_MIN, min(_AIM_LOCK_POWER_MAX, v))


def _warmup_model(model):
    """
    预热：空跑一次推理，避免第一帧因初始化而卡顿。
    兼容 FastOnnxEngine（只有 infer）和 ultralytics（predict）。
    """
    temp_img = np.zeros((320, 320, 3), dtype=np.uint8)
    if getattr(model, "is_fast_engine", False):
        model.infer(temp_img, conf=0.3)
        return
    _dev = _choose_yolo_device()
    model.predict(temp_img, conf=0.5, device=_dev,
                  half=_yolo_use_half(_dev), verbose=False)


def _is_admin() -> bool:
    """当前进程是否以管理员身份运行。"""
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _acquire_single_instance():
    """
    单实例互斥锁。

    返回 mutex 句柄表示拿到锁；返回 None 表示已经有一个实例在跑。

    为什么要这个：多开时每个实例都会各自抓屏 + 跑一遍推理，
    GPU 被两个实例抢，帧率腰斩，游戏和鼠标输入一起变卡 ——
    表现就是「鼠标操作延迟严重」，但很多人不会意识到是自己开了两份。
    进程退出（包括崩溃）时系统会自动释放 mutex，不会留下假占用。
    """
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        handle = k32.CreateMutexW(None, False, "Local\\RookieAI_yolov8_single_instance")
        if not handle:
            return 0            # 拿不到句柄就不拦（宁可多开也不要打不开）
        if k32.GetLastError() == 183:   # ERROR_ALREADY_EXISTS
            k32.CloseHandle(handle)
            return None
        return handle
    except Exception:
        return 0


def _get_yolo_device_preference() -> str:
    """从配置中读取 yolo_device；缺失时回退为 auto。"""
    try:
        from Module.config import Config
        v = Config.get("yolo_device", "auto")
        return str(v) if v is not None else "auto"
    except Exception:
        return "auto"


def _choose_yolo_device(preference: str | None = None):
    """
    根据 torch 实际构建与 CUDA 可用性，返回适合 Ultralytics YOLO 的 device 参数：
    - preference=None / "auto" : 优先读取配置 yolo_device；有 CUDA 则用 0 号卡，否则 cpu
    - preference="cpu"  : 强制 CPU
    - preference="0"/"0,1" 等 : 强制指定 CUDA（失败自动回退 cpu）
    """
    try:
        import torch
    except Exception:
        return "cpu"

    pref = preference if preference is not None else _get_yolo_device_preference()
    pref = str(pref).strip().lower() if pref else "auto"

    # 明确要 CPU
    if pref == "cpu":
        return "cpu"

    # 自动模式：先看 CUDA 能不能用
    if pref == "auto":
        if torch.cuda.is_available():
            try:
                _ = torch.zeros(1, device="cuda:0")
                return 0  # Ultralytics 接受 int 0
            except Exception:
                return "cpu"
        return "cpu"

    # 用户指定了设备编号/卡列表（例如 "0" "0,1" "cuda:0"）
    cand = pref.replace("cuda:", "").strip() or "auto"
    if cand and torch.cuda.is_available():
        try:
            first = cand.split(",")[0].strip()
            if first.isdigit():
                gpu_id = int(first)
                if 0 <= gpu_id < torch.cuda.device_count():
                    return cand
        except Exception:
            pass
    return "cpu"


def _yolo_use_half(device) -> bool:
    """FP16（half=True）只在 CUDA 设备上有效，CPU 或 ONNX 一律用 FP32。"""
    if device is None:
        return False
    dev = str(device).lower()
    if dev == "cpu":
        return False
    # device=0 / "cuda:0" / "0,1" 都是 GPU
    return True


# ---------------------------------------------------------------------------
# 修复：PyQt5 在「路径含非 ASCII 字符」时找不到 Qt 平台插件
#
#   现象：启动直接闪退，控制台只剩
#     qt.qpa.plugin: Could not find the Qt platform plugin "windows" in ""
#     This application failed to start because no Qt platform plugin could be initialized.
#
#   原因：Windows 版 Qt5 在计算插件目录时会受本地代码页影响，
#         安装路径里带中文（例如 C:\...\ai玩耍\...）时算出来的搜索路径是空的。
#
#   做法：在导入 QtWidgets 之前，显式把 QT_PLUGIN_PATH 指向 PyQt5 自带的 plugins 目录。
#         必须在 import PyQt5.QtWidgets 之前执行，之后设置无效。
# ---------------------------------------------------------------------------
def _fix_qt_plugin_path():
    try:
        if os.environ.get("QT_PLUGIN_PATH"):
            return
        import PyQt5  # 只导入包本身，不会触发平台插件加载
        plugins = os.path.join(os.path.dirname(PyQt5.__file__), "Qt5", "plugins")
        if not os.path.isdir(plugins):
            return
        os.environ["QT_PLUGIN_PATH"] = plugins
        platforms = os.path.join(plugins, "platforms")
        if os.path.isdir(platforms):
            os.environ.setdefault("QT_QPA_PLATFORM_PLUGIN_PATH", platforms)
    except Exception:
        pass


_fix_qt_plugin_path()


from ultralytics import YOLO
from PyQt5 import QtWidgets, uic
from PyQt5.QtCore import QTimer, Qt, QPropertyAnimation, QPoint, QEasingCurve, QParallelAnimationGroup, QRect, QSize
from PyQt5.QtGui import QIcon, QImage, QPixmap, QBitmap, QPainter
from PyQt5.QtWidgets import (QGraphicsOpacityEffect, QFileDialog, QMessageBox,
                             QSizePolicy, QLabel, QApplication)
from multiprocessing import Pipe, Process, Queue, shared_memory, Event
from customLib.animated_status import AnimatedStatus  # 导入 带动画的状态提示浮窗 库
from customLib.recoil_assist_set_dialog import RecoilAssistSetDialog          # 辅助压枪设置窗口
from customLib.smooth_aim_set_dialog import SmoothAimSetDialog                # 平滑瞄准设置窗口
from Module.const import method_mode
from Module.config import Config, Root
from Module.recoil_engine import RecoilEngine
from Module.control import kmNet
from Module.logger import logger
import Module.control as control
import Module.keyboard as keyboard
import Module.jump_detection as jump_detection
import Module.announcement

# 初始化配置文件
Config.save()

def communication_Process(pipe, videoSignal_queue, videoSignal_stop_queue, floating_information_signal_queue,
                          information_output_queue):
    """
    总通信进程
    pipe_parent
    """
    global video_running

    logger.debug("启动 communication_Process 监听信号...")
    while True:
        if pipe.poll():
            try:
                message = pipe.recv()
                if isinstance(message, tuple):  # 处理消息类型
                    cmd, cmd_01 = message
                    logger.debug(f"收到信号: {cmd}")
                    logger.debug(f"信号内容: {cmd_01}")

                    information_output_queue.put(
                        ("log_output_main", message))  # 显示调试信息

                    # 手动触发异常测试
                    if cmd == "trigger_error":
                        logger.info("手动触发异常测试")
                        raise ValueError("[INFO]手动触发的错误")

                    if cmd == "start_video":
                        logger.info("启动视频命令")
                        video_running = True
                        videoSignal_queue.put(("start_video", cmd_01))

                    elif cmd == "stop_video":
                        logger.info("停止视频命令")
                        video_running = False
                        videoSignal_stop_queue.put(("stop_video", cmd_01))

                    elif cmd == "loading_complete":
                        logger.info("软件初始化完毕")
                        floating_information_signal_queue.put(
                            ("loading_complete", cmd_01))

                    elif cmd == "loading_warning":
                        # 模型降级（换成兜底模型）等「已恢复」的情况：
                        # 只提示，不判定为初始化失败，程序继续正常跑
                        logger.warning(f"警告: {cmd_01}")
                        floating_information_signal_queue.put(
                            ("error_log", cmd_01))

                    elif cmd == "loading_error":
                        # 真正的初始化失败：用红色常驻提示，
                        # 否则状态栏会一直停在「加载中...」，用户看不出已经死了
                        logger.error(f"软件初始化失败: {cmd_01}")
                        floating_information_signal_queue.put(
                            ("red_error_log", "软件初始化失败: " + str(cmd_01)))

                    elif cmd == "red_error":
                        logger.fatal("致命错误，无法加载模型")
                        floating_information_signal_queue.put(
                            ("red_error_log", cmd_01))

            except (BrokenPipeError, EOFError) as e:
                logger.error(f"管道通信错误: {e}")
                information_output_queue.put(
                    ("error_log", f"管道通信错误: {e}"))  # 捕获并记录错误信息
            except Exception as e:
                logger.error(f"发生错误: {e}")
                information_output_queue.put(("error_log", f"未知错误: {e}"))


def start_capture_process_multie(shm_name, frame_shape, frame_dtype, frame_available_event,
                                 videoSignal_queue, videoSignal_stop_queue, pipe, information_output_queue,
                                 ProcessMode):
    """
    （多进程）
    子进程视频信号获取逻辑 \n
    接收内容:\n
    1.start_video \n
    2.stop_video
    """

    # 连接到共享内存
    existing_shm = shared_memory.SharedMemory(name=shm_name)
    shared_frame = np.ndarray(
        frame_shape, dtype=frame_dtype, buffer=existing_shm.buf)

    logger.debug("视频信号获取进程已启动。")
    while True:
        try:
            message = videoSignal_queue.get(timeout=1)
            command, information = message
            logger.debug(f"接收到命令: {command}, 内容: {information}")
            information_output_queue.put(
                ("video_signal_acquisition_log", message))  # 调试信息输出

            if command == "start_video":
                logger.debug("进程模式选择")
                logger.info("进程模式：", ProcessMode)
                open_screen_video(
                    shared_frame, frame_available_event, videoSignal_stop_queue)
            if command == "change_model":
                logger.info("正在重新加载模型")
                model_file = information
                model = _load_model(model_file)
                logger.info(f"模型 {model_file} 加载完毕")
        except queue.Empty:
            pass
        except Exception as e:
            logger.error(f"获取视频信号时发生错误: {e}")
            information_output_queue.put(("error_log", f"获取视频信号时发生错误: {e}"))


def start_capture_process_single(videoSignal_queue, videoSignal_stop_queue, information_output_queue,
                                 processedVideo_queue, YoloSignal_queue, pipe_parent, model_file,
                                 box_shm_name, box_data_event, box_lock, accessibilityProcessSignal_queue):
    """
    （单进程）子进程视频信号获取逻辑
    接收内容:
    1.start_video
    2.stop_video
    """
    logger.debug("视频信号获取进程已启动。")

    def initialization_Yolo(model_file, information_output_queue):
        """初始化 YOLO 并进行一次模拟推理"""
        try:
            def _warn(msg):
                logger.warning(msg)
                information_output_queue.put(("log_output_main", msg))
                # 只是「降级到兜底模型」，不是初始化失败，所以发 warning 而不是 error
                pipe_parent.send(("loading_warning", msg))

            def _fatal(msg):
                logger.fatal(msg)
                information_output_queue.put(("error_log", msg))
                pipe_parent.send(("red_error", msg))

            # 路径可能来自别的机器（绝对路径），这里统一解析 + 兜底
            model_file = _prepare_model_file(model_file, _warn, _fatal)

            model = _load_model(model_file)  # onnx 走 FastOnnxEngine，其余回退 ultralytics
            logger.info(f"YOLO 模型 '{model_file}' 已加载。")
            # 用纯黑数组预热，不落地临时文件（避免 predict 抛异常时留下 temp_init_image.jpg）
            _warmup_model(model)
            logger.debug("YOLO 模型已预热完成。")
            return model
        except Exception as e:
            logger.error(f"YOLO 初始化失败: {e}")
            information_output_queue.put(("error_log", f"YOLO 初始化失败: {e}"))
            # 真失败了要让 UI 知道，否则会一直停在「加载中...」
            pipe_parent.send(("loading_error", f"YOLO 初始化失败: {e}"))
            return None

    model = initialization_Yolo(
        model_file, information_output_queue)  # 初始化YOLO
    if model is not None:
        pipe_parent.send(("loading_complete", True))  # 初始化加载完成标志
    # model 为 None 时 initialization_Yolo 内部已经发过 loading_error，
    # 这里不要再发 loading_complete，否则界面会一边报错一边显示「加载完毕」

    with contextlib.suppress(KeyboardInterrupt):
        while True:
            """开始监听视频开关信号"""
            try:
                message = videoSignal_queue.get(timeout=1)
                command, information = message
                logger.debug(f"接收到命令: {command}, 内容: {information}")
                information_output_queue.put(
                    ("video_signal_acquisition_log", message))  # 调试信息输出
                if command == 'start_video':
                    logger.debug("启动视频捕获和YOLO处理")
                    # 调用集成了共享内存写入的屏幕捕获和YOLO处理函数
                    screen_capture_and_yolo_processing(
                        processedVideo_queue, videoSignal_stop_queue, YoloSignal_queue,
                        pipe_parent, information_output_queue, model,
                        box_shm_name, box_data_event, box_lock, accessibilityProcessSignal_queue
                    )
                if command == 'change_model':  # 重新加载模型
                    logger.info("正在重新加载模型")
                    model_file = information
                    model = _load_model(model_file)
                    logger.info(f"模型 {model_file} 加载完毕")
            except queue.Empty:
                pass
            except Exception as e:
                logger.error(f"获取视频信号时发生错误: {e}")
                information_output_queue.put(
                    ("error_log", f"获取视频信号时发生错误: {e}"))


def open_screen_video(shared_frame, frame_available_event, videoSignal_stop_queue):
    """（多进程）打开屏幕捕获并显示视频帧，限制截图速率为100 FPS"""
    # 清空 videoSignal_stop_queue 队列
    while not videoSignal_stop_queue.empty():
        try:
            videoSignal_stop_queue.get_nowait()
        except Exception:
            break
    with _create_mss() as sct:
        _extracted_from_open_screen_video_11(
            videoSignal_stop_queue, sct, shared_frame, frame_available_event
        )


# TODO Rename this here and in `open_screen_video`
def _extracted_from_open_screen_video_11(videoSignal_stop_queue, sct, shared_frame, frame_available_event):
    # 获取屏幕分辨率
    screen_width, screen_height = pyautogui.size()
    logger.info("屏幕分辨率:", screen_width, screen_height)

    # 计算中心区域 320x320 的截取范围
    capture_width, capture_height = 320, 320
    left = (screen_width - capture_width) // 2
    top = (screen_height - capture_height) // 2
    capture_area = {
        "top": top,
        "left": left,
        "width": capture_width,
        "height": capture_height
    }

    # 初始化 'frame' 以避免引用前未赋值
    frame = np.zeros((capture_height, capture_width, 3), dtype=np.uint8)

    # 采集帧率上限：跟随「推理帧率上限」配置，不再写死 20 FPS。
    # 之前写死 0.05 秒 → 采集只有 20 FPS，推理再快也只能拿到 20 帧/秒，
    # 日志里「推理循环 19.8 FPS（上限 60）」就是这么来的：瓶颈在采集，不在推理。
    _cap_fps = _clamp_max_infer_fps(Config.get("max_infer_fps", _DEFAULT_MAX_INFER_FPS))
    frame_interval = 1.0 / _cap_fps
    logger.info(f"采集帧率上限: {_cap_fps:.0f} FPS（间隔 {frame_interval * 1000:.1f} ms）")

    while True:
        frame_start_time = time.time()  # 记录帧开始时间

        # 检查是否收到停止信号
        if not videoSignal_stop_queue.empty():
            command, _ = videoSignal_stop_queue.get()
            logger.debug(f"videoSignal_stop_queue（多进程） 队列接收信息 {command}")
            if command == 'stop_video':
                logger.debug("停止屏幕捕获")
                break  # 退出循环

        # 获取指定区域的截图（BitBlt 可能因全屏切换/锁屏等一次性失败，重试而不是退出循环）
        try:
            img, sct = _grab_with_retry(sct, capture_area)
        except Exception as grab_error:
            logger.error(f"抓屏连续失败，跳过本帧继续采集: {grab_error}")
            time.sleep(0.2)
            continue

        # 【性能】一次转换直接落共享内存：
        #   原来 `.rgb`（mss 内部先做一次 BGRA→RGB，另建一块 307KB 临时 bytes）
        #   再 cvtColor(RGB2BGR)（又一次全图转换），每帧两次转换 + 一次大块
        #   临时对象分配。
        #   `.raw` 就是 BGRA 原始字节，一次 BGRA→BGR 用 dst= 直接写进共享内存，
        #   零额外分配。实测 320x320：0.015ms（原来 ~0.07ms + 300KB 垃圾/帧）。
        #   （同时修掉颜色错误：之前喂给模型的是 RGB，而 fast_onnx 预处理按 BGR 走）
        _raw = np.frombuffer(img.raw, dtype=np.uint8).reshape(
            img.height, img.width, 4)
        cv2.cvtColor(_raw, cv2.COLOR_BGRA2BGR, dst=shared_frame)
        frame_available_event.set()

        # 计算已用时间
        frame_end_time = time.time()
        elapsed_time = frame_end_time - frame_start_time

        # 计算剩余时间
        remaining_time = frame_interval - elapsed_time
        if remaining_time > 0:
            time.sleep(remaining_time)
        elif elapsed_time > frame_interval * 1.5:
            # 只有明显超时才记录（60 FPS 下偶尔差 1~2ms 是正常的，不该刷日志）
            logger.warning(
                f"视频帧处理时间 {elapsed_time * 1000:.1f} ms 超过目标间隔 "
                f"{frame_interval * 1000:.1f} ms")


def screen_capture_and_yolo_processing(processedVideo_queue, videoSignal_stop_queue, YoloSignal_queue, pipe_parent,
                                       information_output_queue, model,
                                       box_shm_name, box_data_event, box_lock, accessibilityProcessSignal_queue):
    """
    （单进程）整合屏幕捕获和 YOLO 推理。

    参数:
    - processedVideo_queue: 处理后的视频队列
    - videoSignal_stop_queue: 视频停止信号队列
    - YoloSignal_queue: YOLO 控制队列
    - pipe_parent: 管道父端
    - information_output_queue: 调试信息输出队列
    - model: YOLO 模型实例
    - box_shm_name: Box 坐标共享内存名称
    - box_data_event: 用于通知 Box 数据可用的 Event
    - box_lock: 用于同步访问共享内存的 Lock
    """
    global unique_id_counter

    yolo_enabled = False
    yolo_confidence = 0.5  # 初始化 YOLO 置信度
    unique_id_counter = 0
    # ⚠ 这两个值只在收到配置消息时才被赋值，之前一直没给初值：
    #   一旦 UI 没在启动时把 aim_range 推过来，第一帧就会抛
    #   "cannot access local variable 'aim_range'"（UnboundLocalError），
    #   整个采集循环连续报错 30 次后直接退出 —— 表现为「预览黑屏/不检测」。
    target_class = "ALL"
    aim_range = 150
    prefer_large_target = False   # 优先瞄准大目标（框最大＝最近），UI 可切换
    # 推理帧率上限（0 / 负数按默认 60 处理，见 _clamp_max_infer_fps）
    _max_infer_fps = _clamp_max_infer_fps(Config.get("max_infer_fps", _DEFAULT_MAX_INFER_FPS))
    logger.info(f"推理帧率上限: {_max_infer_fps:.0f} FPS")

    # 清空 videoSignal_stop_queue 队列
    while not videoSignal_stop_queue.empty():
        try:
            videoSignal_stop_queue.get_nowait()
        except Exception:
            break

    with contextlib.nullcontext():
        # 获取屏幕分辨率
        screen_width, screen_height = pyautogui.size()
        logger.info(f"屏幕分辨率: {screen_width}x{screen_height}")
        # 计算中心区域 320x320 的截取范围
        capture_width, capture_height = 320, 320
        left = (screen_width - capture_width) // 2
        top = (screen_height - capture_height) // 2
        capture_area = {
            "top": top,
            "left": left,
            "width": capture_width,
            "height": capture_height
        }
        _capture_error_count = 0

        # ================= 采集线程：抓屏与推理并行 =================
        # 原来「抓屏 → 推理」是串行的：实测抓屏 12ms + 推理 9.5ms = 45FPS。
        # 抓屏基本是纯等待（GDI BitBlt），丢到独立线程里跑，
        # 主循环只取最新帧做推理，帧率 ≈ 1 / max(抓屏, 推理)。
        _frame_cond = threading.Condition()
        _latest = {"frame": None, "seq": 0, "ts": 0.0}
        _cap_stop = threading.Event()
        _cap_stats = {"count": 0, "ms": 0.0}

        # 采集线程原来不睡：实测跑到 148 次/秒，每帧都在抢 GDI( BitBlt )，
        # 既白烧一个核，又和游戏抢 DWM 合成 → 游戏卡顿、还容易抓到撕裂帧。
        # 这里按「推理帧率上限」节流，抓多少用多少。
        _cap_interval = 1.0 / max(1.0, _clamp_max_infer_fps(
            Config.get("max_infer_fps", _DEFAULT_MAX_INFER_FPS)))
        # 采集间隔可被主循环动态下调（推理跟不上时一起降档，别让抓屏空转抢 DWM）
        _cap_interval_ref = [_cap_interval]
        # 自适应有效帧率（见 video_processing 里同名逻辑）
        _dyn_fps = float(_clamp_max_infer_fps(
            Config.get("max_infer_fps", _DEFAULT_MAX_INFER_FPS)))

        def _capture_worker():
            """独立线程里抓屏（mss 实例必须在本线程创建和使用）。"""
            sct_local = None
            try:
                sct_local = _create_mss()
                while not _cap_stop.is_set():
                    _t0 = time.perf_counter()
                    try:
                        img, sct_local = _grab_with_retry(sct_local, capture_area)
                    except Exception as e:
                        logger.error(f"抓屏连续失败，稍后重试: {e}")
                        time.sleep(0.2)
                        continue
                    # 【性能】一次转换取 BGR：mss 的 .raw 是 BGRA 原始字节，
                    #   一次 BGRA→BGR 就够。原来走 .rgb（mss 内部一次转换 +
                    #   307KB 临时 bytes）再 RGB2BGR（再一次转换），
                    #   每帧两次全图转换 + 一次大块分配，纯属白烧。
                    #   实测 320x320：0.015ms vs 原来 ~0.07ms。
                    _raw = np.frombuffer(img.raw, dtype=np.uint8).reshape(
                        (img.height, img.width, 4))
                    bgr = cv2.cvtColor(_raw, cv2.COLOR_BGRA2BGR)
                    with _frame_cond:
                        _latest["frame"] = bgr
                        _latest["ts"] = time.perf_counter()
                        _latest["seq"] += 1
                        _frame_cond.notify_all()
                    _cap_stats["count"] += 1
                    _cap_stats["ms"] = (time.perf_counter() - _t0) * 1000.0
                    # 补足到目标间隔（用带超时的 wait，退出时能立刻结束）
                    _rest = _cap_interval_ref[0] - (time.perf_counter() - _t0)
                    if _rest > 0.0005:
                        _cap_stop.wait(_rest)
            except Exception as e:
                logger.error(f"采集线程异常退出: {e}")
            finally:
                if sct_local is not None:
                    try:
                        sct_local.close()
                    except Exception:
                        pass

        _cap_thread = threading.Thread(target=_capture_worker, name="capture", daemon=True)
        _cap_thread.start()

        # ---- 性能统计（每 5 秒打一条，用来定位帧率瓶颈）----
        _perf_t_next = time.perf_counter() + 5.0
        _perf_n = 0
        _perf_wait = 0.0
        _perf_inf = 0.0
        _perf_other = 0.0
        _perf_cap0 = 0
        _perf_age = 0.0
        _perf_t0 = time.perf_counter()
        _last_seq = -1
        _no_frame_count = 0
        while True:
            _frame_t0 = time.perf_counter()
            try:
                # 检查是否收到停止信号
                if not videoSignal_stop_queue.empty():
                    command, _ = videoSignal_stop_queue.get()
                    logger.debug(f"videoSignal_stop_queue（单进程） 队列接收信息 {command}")
                    if command == 'stop_video':
                        logger.debug("停止屏幕捕获")
                        break
                    if command == 'change_model':
                        logger.debug("重新加载模型")
                        break
                # 检查 YOLO 的开启或停止信号
                if not YoloSignal_queue.empty():
                    command_data = YoloSignal_queue.get()
                    if isinstance(command_data, tuple):
                        cmd, cmd_01 = command_data
                        information_output_queue.put(
                            ("video_processing_log", command_data))
                        if cmd == 'YOLO_start':
                            yolo_enabled = True
                        elif cmd == 'YOLO_stop':
                            yolo_enabled = False
                        elif cmd == "change_conf":  # 更改置信度
                            logger.debug(f"更改置信度: {cmd_01}")
                            yolo_confidence = cmd_01
                        elif cmd == "change_class":
                            logger.debug(f"更改检测类别为: {cmd_01}")
                            target_class = cmd_01  # 更新目标类别
                        elif cmd == "aim_range_change":
                            aim_range = cmd_01
                            logger.debug(f"瞄准范围更改_02: {aim_range}")
                        elif cmd == "prefer_large_target":
                            prefer_large_target = bool(cmd_01)
                            logger.info(f"优先瞄准大目标: {'开' if prefer_large_target else '关'}")
                # 取采集线程的最新帧（没有新帧就等一会儿，不空转烧 CPU）
                _wait_t0 = time.perf_counter()
                with _frame_cond:
                    if _latest["seq"] == _last_seq:
                        _frame_cond.wait(timeout=0.2)
                    frame = _latest["frame"]
                    _seq = _latest["seq"]
                if frame is None or _seq == _last_seq:
                    _no_frame_count += 1
                    if _no_frame_count % 100 == 1:
                        logger.warning(f"等待新帧中（{_no_frame_count} 次未取到），"
                                       f"请确认采集线程是否卡住")
                    time.sleep(0.002)
                    continue
                _last_seq = _seq
                _no_frame_count = 0
                _wait_ms = (time.perf_counter() - _wait_t0) * 1000.0
                # 帧龄：这一帧从采集完成到现在过了多久。帧龄大 = 管道里在排队。
                _frame_age_ms = max(
                    0.0, (time.perf_counter() - float(_latest.get("ts") or 0.0)) * 1000.0)
                # 如果启用了 YOLO，执行推理并写入共享内存
                if yolo_enabled and model is not None:
                    _inf_t0 = time.perf_counter()
                    processed_frame = YOLO_process_frame(
                        model, frame, accessibilityProcessSignal_queue, yolo_confidence,
                        target_class=target_class,  # 使用更新后的目标类别
                        box_shm_name=box_shm_name,
                        box_data_event=box_data_event,
                        box_lock=box_lock,
                        aim_range=aim_range,
                        prefer_large=prefer_large_target,
                    )
                    _inf_ms = (time.perf_counter() - _inf_t0) * 1000.0
                else:
                    processed_frame = frame
                    _inf_ms = 0.0
                # 将处理后的帧放入队列中
                _queue_put_latest(processedVideo_queue, processed_frame)
                _capture_error_count = 0

                # ---- 帧率上限：把剩下的时间睡掉，别把 CPU 吃满 ----
                # 用户反馈「进游戏超级卡」：不限速时这个循环会跑到 100+FPS，
                # 单核满载 + 共享内存拷贝会把游戏本体的帧率拖下来。
                # 用 _dyn_fps（自适应后的有效帧率），推理跟不上时自动降档。
                if _dyn_fps > 0:
                    _budget = 1.0 / _dyn_fps
                    _spent = time.perf_counter() - _frame_t0
                    if _spent < _budget:
                        time.sleep(_budget - _spent)

                # ---- 性能统计 ----
                _frame_ms = (time.perf_counter() - _frame_t0) * 1000.0
                _perf_n += 1
                _perf_wait += _wait_ms
                _perf_inf += _inf_ms
                _perf_age += _frame_age_ms
                _perf_other += max(0.0, _frame_ms - _wait_ms - _inf_ms)
                if time.perf_counter() >= _perf_t_next and _perf_n > 0:
                    _elapsed = time.perf_counter() - _perf_t0
                    _loop_fps = _perf_n / max(1e-6, _elapsed)
                    _cap_fps = (_cap_stats["count"] - _perf_cap0) / max(1e-6, _elapsed)
                    _avg_inf = _perf_inf / _perf_n
                    # 自适应降档：单帧推理吃掉预算 50% 以上 → 降档把 GPU 让给游戏
                    # （实测 DML 与游戏抢 GPU 时单帧会从 8.8ms 飙到 48~175ms，
                    #   硬顶 60FPS 的结果就是游戏本体掉帧、连鼠标都发飘）；
                    # 吃得很少（<30%）且还有余量 → 慢慢升回去。
                    if yolo_enabled and _avg_inf > 0:
                        _budget_ms = 1000.0 / max(1.0, _dyn_fps)
                        _prev_fps = _dyn_fps
                        if _avg_inf > _budget_ms * 0.55:
                            _dyn_fps = max(20.0, min(_dyn_fps * 0.8,
                                                     520.0 / max(_avg_inf, 1e-3)))
                        elif (_avg_inf < _budget_ms * 0.35
                              and _dyn_fps < _max_infer_fps):
                            _dyn_fps = min(float(_max_infer_fps), _dyn_fps * 1.2)
                        if abs(_dyn_fps - _prev_fps) >= 0.5:
                            _cap_interval_ref[0] = 1.0 / max(1.0, _dyn_fps)
                            logger.info(
                                f"推理自适应调档: {_prev_fps:.0f} → {_dyn_fps:.0f} FPS"
                                f"（单帧均值 {_avg_inf:.1f}ms / 预算 {_budget_ms:.1f}ms）")
                    logger.info(
                        f"[性能] 采集 {_cap_fps:5.1f}FPS({_cap_stats['ms']:4.1f}ms) | "
                        f"帧龄 {_perf_age/max(1,_perf_n):5.1f}ms | "
                        f"推理 {_avg_inf:5.1f}ms | 等待 {_perf_wait/_perf_n:4.1f}ms | "
                        f"其他 {_perf_other/_perf_n:4.1f}ms  →  {_loop_fps:5.1f} FPS"
                        f"（限速 {_dyn_fps:.0f}）"
                        + ("" if yolo_enabled else "  (YOLO 未开启，仅采集)")
                        + ("  ← 推理偏慢：检查是不是在用 CPU 推理、或还有别的实例在抢 GPU"
                           if _avg_inf > 25.0 else ""))
                    _perf_t_next = time.perf_counter() + 5.0
                    _perf_t0 = time.perf_counter()
                    _perf_cap0 = _cap_stats["count"]
                    _perf_n = 0
                    _perf_age = 0.0
                    _perf_wait = _perf_inf = _perf_other = 0.0
            except Exception as e:
                _capture_error_count += 1
                logger.warn(f"捕获或处理时出错({_capture_error_count}): {e}")
                information_output_queue.put(("error_log", f"捕获或处理时出错: {e}"))
                # 抓屏类的临时故障已经由 _grab_with_retry 兜过；
                # 这里再兜其他偶发异常，避免一次异常就把整个采集循环干掉。
                time.sleep(0.1)
                if _capture_error_count >= 30:
                    logger.error("采集连续出错 30 次，退出采集循环")
                    break
                continue

        # 退出循环：通知采集线程收工，避免残留线程继续抓屏
        _cap_stop.set()
        with _frame_cond:
            _frame_cond.notify_all()
        _cap_thread.join(timeout=1.5)


def video_processing(shm_name, frame_shape, frame_dtype, frame_available_event,
                     processedVideo_queue, YoloSignal_queue, pipe_parent, information_output_queue, model_file,
                     box_shm_name, box_data_event, box_lock, accessibilityProcessSignal_queue):
    """
    （多进程）对视频进行处理，支持 YOLO 推理。

    参数:
    - shm_name: 视频帧共享内存名称
    - frame_shape: 视频帧形状
    - frame_dtype: 视频帧数据类型
    - frame_available_event: 用于通知新帧可用的 Event
    - processedVideo_queue: 处理后的视频队列
    - YoloSignal_queue: YOLO 控制队列
    - pipe_parent: 管道父端
    - information_output_queue: 调试信息输出队列
    - model_file: YOLO 模型文件路径
    - box_shm_name: Box 坐标共享内存名称
    - box_data_event: 用于通知 Box 数据可用的 Event
    - box_lock: 用于同步访问共享内存的 Lock
    """
    global unique_id_counter

    yolo_enabled = False
    model = None
    frame = None
    yolo_confidence = 0.5
    target_class = "ALL"  # 初始化目标类别
    unique_id_counter = 0
    aim_range = 20  # 瞄准范围默认值
    prefer_large_target = False  # 优先瞄准大目标的开关（UI 可切换）
    # 推理帧率上限（0 / 负数按默认 60 处理，见 _clamp_max_infer_fps）
    _max_infer_fps = _clamp_max_infer_fps(Config.get("max_infer_fps", _DEFAULT_MAX_INFER_FPS))
    logger.info(f"推理帧率上限: {_max_infer_fps:.0f} FPS")
    # 自适应有效帧率：默认跟着上限走，一旦发现推理跟不上预算（GPU 被游戏
    # 抢走），就自己往下让，而不是硬顶着一帧一帧地拖——这是「游戏里很卡」
    # 的主要来源：60FPS 每帧推理把 GPU 吃满，游戏本体直接掉帧。
    _dyn_fps = float(_max_infer_fps)
    _perf_inf = 0.0
    _perf_n = 0
    _perf_t0 = time.perf_counter()
    _perf_t_next = _perf_t0 + 5.0

    # 连接到共享内存
    existing_shm = shared_memory.SharedMemory(name=shm_name)
    shared_frame = np.ndarray(
        frame_shape, dtype=frame_dtype, buffer=existing_shm.buf)

    init_ok = False
    try:
        # 初始化 YOLO
        def _warn(msg):
            logger.warning(msg)
            information_output_queue.put(("log_output_main", msg))
            # 只是降级到兜底模型，用 warning，不算初始化失败
            pipe_parent.send(("loading_warning", msg))

        def _fatal(msg):
            logger.fatal(msg)
            information_output_queue.put(("error_log", msg))
            pipe_parent.send(("red_error", msg))

        model_file = _prepare_model_file(model_file, _warn, _fatal)
        model = _load_model(model_file)
        logger.info(f"YOLO 模型 '{model_file}' 已加载。")

        # 进行一次模拟推理以预热模型
        _warmup_model(model)
        logger.debug("YOLO 模型已预热完成。")

        init_ok = True
        pipe_parent.send(("loading_complete", True))  # 软件初始化加载完毕标志

        while True:
            # 检查 YoloSignal_queue 中的信号
            if not YoloSignal_queue.empty():
                command_data = YoloSignal_queue.get()
                if isinstance(command_data, tuple):
                    cmd, cmd_01 = command_data
                    logger.debug(
                        f"video_processing(YoloSignal_queue) 收到命令: {cmd}, 信息: {cmd_01}")
                    information_output_queue.put(
                        ("video_processing_log", command_data))  # 显示调试信息
                    if cmd == 'YOLO_start':
                        yolo_enabled = True
                    elif cmd == 'YOLO_stop':
                        yolo_enabled = False
                    elif cmd == 'change_model':
                        logger.debug("video_processing进程 模型已重新加载")
                        model = _load_model(cmd_01)
                    elif cmd == "change_conf":
                        logger.debug("更改置信度")
                        yolo_confidence = cmd_01
                    elif cmd == "change_class":
                        logger.debug(f"更改检测类别为: {cmd_01}")
                        target_class = cmd_01  # 更新目标类别
                    elif cmd == "aim_range_change":
                        aim_range = cmd_01
                        logger.debug(f"瞄准范围更改_01: {aim_range}")
                    elif cmd == "prefer_large_target":
                        prefer_large_target = bool(cmd_01)
                        logger.info(f"优先瞄准大目标: {'开' if prefer_large_target else '关'}")

            # 等待新帧
            _frame_t0 = time.perf_counter()   # 帧率上限计时起点
            frame_available_event.wait()
            frame = shared_frame.copy()
            frame_available_event.clear()

            _inf_t0 = time.perf_counter()
            if yolo_enabled and model is not None:
                # 执行 YOLO 推理并写入共享内存
                # 注意第 3 个形参是 accessibilityProcessSignal_queue（队列），
                # 之前漏传导致 yolo_confidence 被当成队列，推理时报
                # 'float' object has no attribute 'put'，且置信度设置一直不生效
                processed_frame = YOLO_process_frame(
                    model, frame, accessibilityProcessSignal_queue, yolo_confidence,
                    target_class=target_class,  # 使用更新后的目标类别
                    box_shm_name=box_shm_name,
                    box_data_event=box_data_event,
                    box_lock=box_lock,
                    aim_range=aim_range,
                    prefer_large=prefer_large_target,
                )
            else:
                processed_frame = frame
            _inf_ms = (time.perf_counter() - _inf_t0) * 1000.0

            # 将处理后的帧放入队列（非阻塞覆盖旧帧，UI 慢不会反压推理）
            _queue_put_latest(processedVideo_queue, processed_frame)

            # ---- 帧率上限：把剩下的时间睡掉，别把 CPU 吃满拖慢游戏 ----
            # 用 _dyn_fps（自适应后的有效帧率）而不是固定上限：推理跟不上时
            # 自动降到 30 甚至 20，把 GPU 让给游戏，画面反而更顺。
            if _dyn_fps > 0:
                _budget = 1.0 / _dyn_fps
                _spent = time.perf_counter() - _frame_t0
                if _spent < _budget:
                    time.sleep(_budget - _spent)

            # ---- 性能统计（每 5 秒一条，方便确认限速有没有生效）----
            _perf_n += 1
            _perf_inf += _inf_ms
            if time.perf_counter() >= _perf_t_next:
                _elapsed = max(1e-6, time.perf_counter() - _perf_t0)
                _avg_inf = _perf_inf / max(1, _perf_n)
                _budget_ms = 1000.0 / _dyn_fps
                _prev_fps = _dyn_fps
                # 自适应：单帧推理吃掉预算的 50% 以上 → 降档让 GPU；
                # 吃得很少（<30%）且还有余量 → 慢慢升回去。
                # 降档同时按「520 / 单帧耗时」直接夹一次：推理 50ms 时一步就能
                # 掉到 20 FPS，不用等 4 个 5 秒窗口慢慢往下磨。
                if _avg_inf > _budget_ms * 0.55:
                    _dyn_fps = max(20.0, min(_dyn_fps * 0.8,
                                             520.0 / max(_avg_inf, 1e-3)))
                elif _avg_inf < _budget_ms * 0.35 and _dyn_fps < _max_infer_fps:
                    _dyn_fps = min(float(_max_infer_fps), _dyn_fps * 1.2)
                if abs(_dyn_fps - _prev_fps) >= 0.5:
                    logger.info(
                        f"推理自适应调档: {_prev_fps:.0f} → {_dyn_fps:.0f} FPS"
                        f"（单帧均值 {_avg_inf:.1f}ms / 预算 {_budget_ms:.1f}ms）")
                logger.info(
                    f"[性能] 推理循环 {_perf_n / _elapsed:5.1f} FPS"
                    f"（上限 {_max_infer_fps:.0f}，当前限速 {_dyn_fps:.0f}）"
                    f" | 推理 {_avg_inf:5.1f}ms"
                    + ("" if yolo_enabled else "  (YOLO 未开启，仅采集)")
                    + ("  ← 推理偏慢：检查是不是在用 CPU 推理、或还有别的实例在抢 GPU"
                       if _avg_inf > 25.0 else ""))
                _perf_t0 = time.perf_counter()
                _perf_t_next = _perf_t0 + 5.0
                _perf_n = 0
                _perf_inf = 0.0
    except Exception as e:
        logger.error(f"视频处理发生错误: {e}")
        information_output_queue.put(("error_log", f"视频处理发生错误: {e}"))
        # 初始化阶段就挂掉的话必须通知 UI，否则界面会一直停在「加载中...」
        if not init_ok:
            pipe_parent.send(("loading_error", f"视频处理初始化失败: {e}"))
    finally:
        existing_shm.close()


def _select_target_index(boxes, distances, prefer_large=False, aim_range=None):
    """
    选出要瞄准的那个框，返回索引。

    - prefer_large=False：离画面中心（准星）最近的
    - prefer_large=True ：在 aim_range 范围内面积最大的
                          （同一画面里框越大＝敌人越近）
                          范围内没有目标时，退回「最近」的，保持原行为
    """
    if len(boxes) == 0:
        return None
    if not prefer_large:
        return int(np.argmin(distances))

    areas = [(float(b[2]) - float(b[0])) * (float(b[3]) - float(b[1])) for b in boxes]
    if aim_range is None:
        in_range = list(range(len(boxes)))
    else:
        in_range = [i for i, d in enumerate(distances) if float(d) < float(aim_range)]
    if not in_range:
        return int(np.argmin(distances))
    return max(in_range, key=lambda i: areas[i])


# ================= 目标跟踪（认住一个人，别每帧重新挑） =================
# 旧逻辑每帧都重新「挑离准星最近的框」。目标一横向移动，站位稍变就可能
# 换成另一个人/一个误检框，表现就是「稍微动一下就锁不到」。
# 这里记住上一帧的目标，下一帧优先找「长得像它」的那个（IoU + 中心位移），
# 找不到才重新挑；连续丢几帧时用「上一位置 + 速度」外推，瞄准不中断。
_TARGET_TRACK = {
    "box": None,     # 上一帧选中的框 (x1, y1, x2, y2)
    "cx": 0.0, "cy": 0.0,
    "vx": 0.0, "vy": 0.0,   # 中心速度，像素/秒
    "ts": 0.0,       # 上次更新时间（perf_counter）
    "miss": 0,       # 连续丢失帧数
}


def _box_iou(a, b):
    """两个 xyxy 框的交并比。"""
    ax1, ay1, ax2, ay2 = [float(v) for v in a[:4]]
    bx1, by1, bx2, by2 = [float(v) for v in b[:4]]
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(1e-6, (ax2 - ax1) * (ay2 - ay1))
    area_b = max(1e-6, (bx2 - bx1) * (by2 - by1))
    return inter / (area_a + area_b - inter)


def _associate_target(boxes, prev_box):
    """
    在候选框里找「上一帧那个目标」的对应框，返回索引；找不到返回 None。

    判定：IoU > 0.15 就算同一个（人走一步框还重叠）；
    或者中心位移 < 框对角线的一半（快速移动时 IoU 会掉到 0，但位置还对得上）。
    """
    if prev_box is None or len(boxes) == 0:
        return None
    px = (float(prev_box[0]) + float(prev_box[2])) / 2.0
    py = (float(prev_box[1]) + float(prev_box[3])) / 2.0
    diag = math.hypot(float(prev_box[2]) - float(prev_box[0]),
                      float(prev_box[3]) - float(prev_box[1]))
    limit = max(18.0, diag * 0.75)
    best_i, best_key = None, None
    for i, b in enumerate(boxes):
        cx = (float(b[0]) + float(b[2])) / 2.0
        cy = (float(b[1]) + float(b[3])) / 2.0
        shift = math.hypot(cx - px, cy - py)
        iou = _box_iou(prev_box, b)
        # 「头框」和「身框」是同一个人的两个框，IoU 很低、中心也差得远，
        # 光看 IoU 会把它当成新目标 → 目标在头/身之间来回跳，准星乱飞。
        # 这里加一条包含关系：新框中心落在旧框里（或反之）就算同一个人。
        _pw = float(prev_box[2]) - float(prev_box[0])
        _ph = float(prev_box[3]) - float(prev_box[1])
        _nested = (
            (float(prev_box[0]) - 0.2 * _pw <= cx <= float(prev_box[2]) + 0.2 * _pw
             and float(prev_box[1]) - 0.2 * _ph <= cy <= float(prev_box[3]) + 0.2 * _ph)
            or (float(b[0]) <= px <= float(b[2]) and float(b[1]) <= py <= float(b[3]))
        )
        if iou < 0.15 and shift > limit and not _nested:
            continue
        # 越大越像：IoU 占主要权重，位移越小越好
        key = iou - shift / (limit * 4.0)
        if best_key is None or key > best_key:
            best_i, best_key = i, key
    return best_i


def _update_target_track(box, now):
    """更新跟踪状态（含速度估计，用于丢失时外推）。"""
    cx = (float(box[0]) + float(box[2])) / 2.0
    cy = (float(box[1]) + float(box[3])) / 2.0
    t = _TARGET_TRACK
    dt = now - t["ts"] if t["ts"] else 0.0
    if dt > 1e-3 and t["box"] is not None:
        dx, dy = cx - t["cx"], cy - t["cy"]
        # 位移噪声门限：小于这个就当没动，否则小框的检测抖动会变成假速度，
        # 打提前量时会把准星往边上送
        _noise = max(1.2, abs(float(box[2]) - float(box[0])) * 0.05)
        if math.hypot(dx, dy) < _noise:
            vx = vy = 0.0
        else:
            vx = dx / dt
            vy = dy / dt
            _v = math.hypot(vx, vy)
            if _v > _AIM_TRACK_MAX_SPEED:      # 离谱速度（跳变）直接截断
                _k = _AIM_TRACK_MAX_SPEED / _v
                vx, vy = vx * _k, vy * _k
        if t.get("hits", 0) <= 1:
            # 第二帧直接采信，别让 EMA 从 0 慢慢爬（否则外推永远偏小）
            t["vx"], t["vy"] = vx, vy
        else:
            # 之后做低通，避免单帧抖动量把外推带飞
            t["vx"] = 0.6 * t["vx"] + 0.4 * vx
            t["vy"] = 0.6 * t["vy"] + 0.4 * vy
    t["box"] = (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
    t["cx"], t["cy"] = cx, cy
    t["ts"] = now
    t["miss"] = 0
    t["hits"] = t.get("hits", 0) + 1


def _dead_reckon_box(now):
    """
    目标这一帧没检测到，但刚丢不久 → 用「上一位置 + 速度 × 间隔」外推一个框。
    返回外推后的框，或 None（丢太久就不猜了）。
    """
    t = _TARGET_TRACK
    if t["box"] is None or not t["ts"]:
        return None
    age = now - t["ts"]
    if age > _AIM_TRACK_MEMORY_MS / 1000.0 or age < 0:
        return None
    # 只对「认得比较稳」的目标外推：刚冒出来的框没有可靠速度，推出去就是乱飘
    if t.get("hits", 0) < _AIM_TRACK_MIN_HITS:
        return None
    b = t["box"]
    spd = math.hypot(t["vx"], t["vy"])
    if spd > _AIM_TRACK_MAX_SPEED:      # 速度离谱 = 噪声
        return None
    # 外推距离再兜一层上限：目标很小（远）时速度估计本来就不可靠
    diag = math.hypot(b[2] - b[0], b[3] - b[1])
    cap = min(diag * 0.6, _AIM_TRACK_MAX_DRIFT)
    dx = max(-cap, min(cap, t["vx"] * age))
    dy = max(-cap, min(cap, t["vy"] * age))
    return (b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy)



# 预览绿框的低通状态（只影响画面上框的观感，不影响瞄准）。
# ⚠ 这两个名字原来只被「用」没被「定义」，导致 YOLO_process_frame 每帧 NameError，
#   整帧推理失败 → 自瞄完全不动。必须留在模块级。
_PREVIEW_BOX_SMOOTH = 0.45
_PREVIEW_BOX = {"box": None}


def YOLO_process_frame(
    model,
    frame,
    accessibilityProcessSignal_queue,
    yolo_confidence=0.1,
    target_class="ALL",
    box_shm_name=None,
    box_data_event=None,
    box_lock=None,
    aim_range=100,
    prefer_large=False
):
    """
    对帧进行 YOLO 推理，返回带有标注的图像，并将「选中的目标」写入共享内存。

    prefer_large=False（默认）：选离画面中心最近的框
    prefer_large=True          ：在瞄准范围内选面积最大的框（越大＝越近）
    """
    global unique_id_counter  # 声明使用全局变量
    try:
        # 确定 YOLO 推理中要使用的类别
        if target_class == "ALL":
            classes = None  # 允许检测所有类别
        else:
            try:
                # 支持逗号分隔的多类别，例如 "0,1" 表示同时检测类别0和类别1
                class_list = [int(c.strip()) for c in str(target_class).split(",") if c.strip()]
                classes = class_list if class_list else None
            except ValueError:
                classes = None  # 如果转换失败，则检测所有类别

        # ---------------- 推理 ----------------
        # 优先走自带的 FastOnnxEngine（绕过 ultralytics 的 letterbox + torch NMS，
        # 320 输入下实测 8.8ms/帧 ≈113FPS，而 ultralytics 端到端要 38~59ms）
        _probe_t0 = time.perf_counter()
        if getattr(model, "is_fast_engine", False):
            det = model.infer(frame, conf=yolo_confidence, classes=classes)
            _probe_inf = time.perf_counter() - _probe_t0
            if det is not None and len(det):
                boxes_np = det[:, :4].astype(np.float32)
            else:
                boxes_np = np.zeros((0, 4), dtype=np.float32)
            # 直接在帧上画（帧可能来自共享内存，不可写时复制一份）
            frame = frame if frame.flags.writeable else frame.copy()
        else:
            # 回退：ultralytics 路径
            # 自动选择设备，避免 CPU 版 torch 硬指定 CUDA 导致失败
            _dev = _choose_yolo_device()
            results = model.predict(
                frame,
                save=False,
                device=_dev,
                verbose=False,
                save_txt=False,
                half=_yolo_use_half(_dev),
                conf=yolo_confidence,
                classes=classes  # 指定类别
            )
            boxes = results[0].boxes
            if boxes is not None and len(boxes):
                boxes_np = boxes.xyxy.cpu().numpy()
            else:
                boxes_np = np.zeros((0, 4), dtype=np.float32)
            _probe_inf = time.perf_counter() - _probe_t0
            frame = results[0].plot()  # 绘制检测框信息

        _probe_total = time.perf_counter() - _probe_t0
        _log_slow_frame(_probe_total * 1000.0, _probe_inf * 1000.0,
                        0 if boxes_np is None else len(boxes_np))
        boxes = boxes_np
        # 帧尺寸要先算出来（下面的框过滤要用），
        # 注意别再在下面重复赋值，否则 filter 里会 UnboundLocalError
        frame_height, frame_width = frame.shape[:2]
        # ---- 过滤明显不像人的框（抑制「莫名乱识别」）----
        # 模型在 0.3 置信度下会把各种杂物认成人，但它们通常表现为：
        # 极小（几个像素的噪点）、或又扁又长（栏杆/枪管/文字条）、
        # 或几乎铺满整个画面（背景/天空被整块误判）。
        # 真正的敌人框在 320 裁剪里一般是 12~200px、宽高比 0.2~5。
        if len(boxes):
            _w = boxes[:, 2] - boxes[:, 0]
            _h = boxes[:, 3] - boxes[:, 1]
            _area = _w * _h
            _ratio = _w / np.maximum(_h, 1e-3)
            _keep = (
                (_w >= _BOX_MIN_SIDE) & (_h >= _BOX_MIN_SIDE)
                & (_area >= _BOX_MIN_AREA)
                & (_ratio >= _BOX_MIN_RATIO) & (_ratio <= _BOX_MAX_RATIO)
                & (_w <= frame_width * 0.95) & (_h <= frame_height * 0.95)
            )
            _dropped = int((~_keep).sum())
            if _dropped:
                logger.debug(f"过滤掉 {_dropped} 个可疑框（尺寸/长宽比不合理）")
            boxes = boxes[_keep]

        distances = []  # 用于存储每个 Box 到帧中心的距离

        # 计算帧中心点（frame_width/frame_height 上面已经算过）
        frame_center = (frame_width / 2, frame_height / 2)

        # 计算每个 Box 的距离
        for box in boxes:
            x1, y1, x2, y2 = box  # boxes 已统一为 numpy (N,4)
            box_center = ((x1 + x2) / 2, (y1 + y2) / 2)  # 计算每个 Box 的中心点
            distance = sqrt((box_center[0] - frame_center[0]) ** 2 + (box_center[1] - frame_center[1]) ** 2)  # 计算距离
            distances.append(distance)  # 将距离加入到 distances 列表中

        # 选择要瞄准的目标：
        #   1) 先认「上一帧那个」（粘性锁定，避免一动就换人）
        #   2) 认不出来才按老规则重新挑（最近 / 最大）
        #   3) 这一帧完全没检测到，但刚丢不到 _AIM_TRACK_MEMORY_MS → 外推顶着
        _now_track = time.perf_counter()
        if distances:
            _idx = _associate_target(boxes, _TARGET_TRACK["box"])
            if _idx is None:
                _idx = _select_target_index(boxes, distances, prefer_large, aim_range)
                # 没认出来 = 换了个「新目标」。必须重新攒确认帧数，
                # 否则两帧各冒出来一个不同的误检框也能凑够 hits，就会瞄到假人。
                _TARGET_TRACK["hits"] = 0
                _TARGET_TRACK["vx"] = 0.0
                _TARGET_TRACK["vy"] = 0.0
            closest_box = boxes[_idx]
            closest_distance = distances[_idx]
            _update_target_track(closest_box, _now_track)
        else:
            closest_box = _dead_reckon_box(_now_track)
            if closest_box is not None:
                _TARGET_TRACK["miss"] += 1
                _fbx = (closest_box[0] + closest_box[2]) / 2.0
                _fby = (closest_box[1] + closest_box[3]) / 2.0
                closest_distance = math.hypot(_fbx - frame_center[0],
                                              _fby - frame_center[1])
            else:
                closest_distance = None

        # 将最近的 Box 坐标、距离和唯一ID写入共享内存
        if box_shm_name and box_data_event and box_lock:
            # 连接到共享内存
            box_shm = shared_memory.SharedMemory(name=box_shm_name)
            # 修改共享内存结构，加入unique_id
            box_array = np.ndarray(
                (1, 6), dtype=np.float32, buffer=box_shm.buf
            )
            with box_lock:
                box_array.fill(0)  # 清空之前的数据
                # 只有「同一个目标连续确认过」才允许瞄准：
                # 单帧的框一律不瞄（宁可漏一枪，也不要瞄错人）。
                # 未确认时把距离写成 1e6，鼠标进程的 distance < aim_range 判定自然不触发。
                _hits = _TARGET_TRACK.get("hits", 0)
                _confirmed = _hits >= _BOX_CONFIRM_HITS
                if closest_box is not None and _confirmed:
                    x1, y1, x2, y2 = closest_box
                    # ---- 打提前量：按估计速度把瞄准点往前送 ----
                    # 只对「认得稳、速度可信」的目标送，避免噪声把准星送飞
                    _lead_x = _lead_y = 0.0
                    _lead_ok = (math.hypot(_TARGET_TRACK.get("vx", 0.0),
                                           _TARGET_TRACK.get("vy", 0.0))
                                >= _AIM_LEAD_MIN_SPD)
                    _lead_ok = _lead_ok and (_TARGET_TRACK.get("hits", 0) >= _AIM_TRACK_MIN_HITS)
                    if _lead_ok and _AIM_LEAD_MS > 0:
                        _ls = _AIM_LEAD_MS / 1000.0
                        _lead_x = _TARGET_TRACK["vx"] * _ls
                        _lead_y = _TARGET_TRACK["vy"] * _ls
                        _lmag = math.hypot(_lead_x, _lead_y)
                        if _lmag > _AIM_LEAD_MAX_PX:
                            _k = _AIM_LEAD_MAX_PX / _lmag
                            _lead_x, _lead_y = _lead_x * _k, _lead_y * _k
                    x1, y1, x2, y2 = (x1 + _lead_x, y1 + _lead_y,
                                      x2 + _lead_x, y2 + _lead_y)
                    unique_id_counter += 1  # 递增唯一ID
                    unique_id = unique_id_counter
                    box_array[0, :4] = [x1, y1, x2, y2]  # 存储最近的 Box 坐标
                    # 距离也按提前后的框重算，否则瞄准范围的判定会差一个提前量
                    _lcx = (float(x1) + float(x2)) / 2.0
                    _lcy = (float(y1) + float(y2)) / 2.0
                    box_array[0, 4] = math.hypot(_lcx - frame_center[0],
                                                 _lcy - frame_center[1])
                    box_array[0, 5] = unique_id  # 存储唯一ID
                elif closest_box is not None:
                    # 还没确认：框照样画出来（方便看模型在盯什么），但不瞄准
                    x1, y1, x2, y2 = closest_box
                    box_array[0, :4] = [x1, y1, x2, y2]
                    box_array[0, 4] = np.float32(1e6)
                    box_array[0, 5] = 0
            # 发送 Box 数据可用信号
            box_data_event.set()
            box_shm.close()

        # 绘制一个淡蓝色的细圆（瞄准范围）
        circle_color = (173, 216, 230)  # 淡蓝色
        cv2.circle(frame, (int(frame_center[0]), int(frame_center[1])), aim_range, circle_color, 1)

        # 绘制所有 Box
        for i, box in enumerate(boxes):
            x1, y1, x2, y2 = box  # boxes 已统一为 numpy (N,4)
            box_center = (int((x1 + x2) / 2), int((y1 + y2) / 2))
            # 默认所有框使用黄色连接线
            box_color = (255, 255, 0)  # 黄色边框
            line_color = (255, 255, 0)  # 黄色连接线
            # 绘制矩形框
            cv2.rectangle(frame, (int(x1), int(y1)), (int(x2), int(y2)), box_color, 2)
            # 绘制中心点
            cv2.circle(frame, box_center, 5, (0, 0, 255), -1)
            # 绘制连接线条
            cv2.line(frame, box_center, (int(frame_center[0]), int(frame_center[1])), line_color, 2)
            # 计算距离
            distance = sqrt((box_center[0] - frame_center[0]) ** 2 + (box_center[1] - frame_center[1]) ** 2)
            # 绘制距离文本
            distance_text = f"{distance:.1f}px"
            cv2.putText(frame, distance_text, (int(x1), int(y1) - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 0, 0), 2)

        # 如果有最近的 Box，再绘制其绿色框和红色连接线（覆盖上一步绘制）
        if closest_box is not None:
            # 画之前先低通一下：检测框本身每帧抖 1~3px，画面上看就是「框在乱飘」。
            # 这里只影响预览的观感，瞄准用的是鼠标进程里那一套。
            _cb = tuple(float(v) for v in closest_box[:4])
            if _PREVIEW_BOX["box"] is None:
                _PREVIEW_BOX["box"] = _cb
            else:
                _a = _PREVIEW_BOX_SMOOTH
                _PREVIEW_BOX["box"] = tuple(
                    _a * v + (1.0 - _a) * o
                    for v, o in zip(_cb, _PREVIEW_BOX["box"]))
            closest_box = _PREVIEW_BOX["box"]
            # 获取最近的 Box 的坐标和中心
            x1, y1, x2, y2 = closest_box
            box_center = (int((x1 + x2) / 2), int((y1 + y2) / 2))
            # 只有当距离小于 aim_range 时，才绘制绿色框和红色连接线
            if closest_distance < aim_range:
                # 绘制最近的框的绿色边框
                cv2.rectangle(frame, (int(x1), int(y1)), (int(x2), int(y2)), (0, 255, 0), 3)
                # 绘制中心点
                cv2.circle(frame, box_center, 5, (0, 255, 0), -1)
                # 绘制红色连接线
                cv2.line(frame, box_center, (int(frame_center[0]), int(frame_center[1])), (255, 0, 0), 3)

        # 返回带有检测结果的图像
        return frame  # 返回绘制后的图像是 BGR 格式

    except Exception as e:
        logger.error(f"YOLO 推理失败: {e}")
        return frame  # 如果 YOLO 推理失败，返回原始帧


def mouse_move_prosses(box_shm_name, box_lock, mouseMoveProssesSignal_queue, accessibilityProcessSignal_queue,
                       aim_speed_x=0.2, aim_speed_y=0.0, aim_range=100, offset_centerx=0, offset_centery=0.3,
                       lockKey=0x05, aimbot_switch=True, mouse_Side_Button_Witch=True,
                       screen_pixels_for_360_degrees=1800,
                       screen_height_pixels=900, near_speed_multiplier=2, slow_zone_radius=10, mouseMoveMode='win32',
                       floating_information_signal_queue=None, information_output_queue=None,
                       box_data_event=None):
    """
    鼠标移动进程，读取最近的 Box 数据并执行鼠标移动。

    参数:
    - box_shm_name: Box 坐标共享内存的名称
    - box_lock: 用于同步访问共享内存的 Lock
    - aim_speed_x: X轴基础瞄准速度
    - aim_speed_y: Y轴基础瞄准速度
    - aim_range: 瞄准范围
    - threshold: 距离阈值
    - fast_decay_rate: 当 distance < threshold 时的衰减率
    - slow_decay_rate: 当 distance >= threshold 时的衰减率
    - offset_centerx: X 轴瞄准偏移量
    - offset_centery: Y 轴瞄准偏移量
    - lockKey: 锁定键代码
    - aimbot_switch: 自瞄开关
    - mouse_Side_Button_Witch: 是否开启鼠标侧键瞄准
    - floating_information_signal_queue: GUI 顶部浮窗提示队列（可选）
    - information_output_queue: 调试日志输出队列（可选）
    """

    IP = "192.168.2.188"
    PORT = "1244"
    MAC = "84FF7019"
    connectKmBox = False

    # 只有鼠标移动模式明确选了 KmBox / KmBoxNet / Net 时才去 ping 硬件盒子
    # 否则纯软件模式（win32/kmNet模拟）不需要这段检查，避免：
    #   1) ERROR 日志误导用户；2) ping 阻塞启动 2~4 秒
    _mbox_modes = {"KmBox", "kmbox", "KMBox", "KmBoxNet", "kmboxnet", "KmBox NET", "Net", "net"}
    if mouseMoveMode in _mbox_modes:
        logger.debug("测试KmBoxNet连通性...")
        response = subprocess.run(
            ["ping", IP, "-n", "1", "-w", "800"],   # 只发 1 包，800ms 超时，启动更快
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        output = response.stdout.decode('gbk', errors='ignore')
        logger.debug(output)

        if response.returncode == 0:
            logger.info(f"KmBoxNet IP连通成功 ({IP})")
            connectKmBox = True
        else:
            logger.warning(
                f"KmBoxNet IP 未连通 ({IP})。当前鼠标模式 = '{mouseMoveMode}'，请检查：\n"
                f"  • 盒子是否已接电 / 连入局域网？\n"
                f"  • 盒子实际 IP 是否与代码中的 '{IP}' 一致？\n"
                f"  • 若不使用 KmBox 硬件，请将「鼠标移动模式」改回 win32（可消除此警告）。"
            )
    else:
        logger.info(
            f"鼠标模式 = '{mouseMoveMode}'（软件模拟），跳过 KmBoxNet 硬件检查。"
        )

    # 连接到 Box 共享内存
    box_shm = shared_memory.SharedMemory(name=box_shm_name)
    box_array = np.ndarray((1, 6), dtype=np.float32, buffer=box_shm.buf)

    # 获取截图中心坐标
    screenshot_center_x = 320 // 2
    screenshot_center_y = 320 // 2

    # 初始化变量
    last_unique_id = 0    # 上次读取的数据的唯一ID

    # 触发方式 按下/切换 press/toggle
    trigger_mode = 'press'
    trigger_toggle_state = False  # 切换触发模式下的运行状态
    prev_lockKey_pressed = False  # 上一次循环时触发键的状态

    # 热键状态提示的「边缘触发」记忆（避免每 5ms 弹一次浮窗刷屏）
    prev_should_move_sent = None
    prev_toggle_state_sent = None
    _aim_diag_ms = 0          # 「自瞄诊断」日志节流
    _aim_state_ms = 0         # 「自瞄状态」心跳节流（给预览徽标用）
    _last_aim_time = 0.0      # 上一次瞄准计算的时刻（用于帧率无关的位移）
    _aim_tgt_init = False          # 目标点低通是否初始化
    _aim_tgt_spd = 0.0        # 平滑后的目标速度估计(px/s)，决定跟手程度
    _aim_tgt_ts = 0.0         # 目标点低通的上一帧时刻（算目标速度用）
    _aim_tgt_x = 0.0          # 目标点低通值（消除检测框抖动导致的左右摆）
    _aim_tgt_y = 0.0
    _aim_engaged = False      # 滞回状态：True=正在追瞄，False=误差太小不动作
    _aim_acquire_left = 0     # 抢帧剩余次数（刚锁上时快速拉近）
    # 自适应阻尼：链路延迟未知（投屏/模拟器更慢），固定增益总会在某个帧率下顶穿。
    # 这里直接检测"误差方向反复翻转"——那就是过冲的特征——然后临时把增益压下去。
    _aim_damp = 1.0
    _aim_err_sign = 0
    _aim_flip_times = []
    _aim_err_prev = 0.0
    _aim_grow_cnt = 0
    _aim_frac_x = 0.0         # 亚像素累积：不丢每帧的小数位移，避免「停一下蹦 1px」
    _aim_frac_y = 0.0

    _aim_err = 0.0            # 当前误差（屏幕像素），滞回与慢速爬行用；每帧会更新

    # 初始化目标切换状态
    target_switching = False
    last_offset_distance = None  # 上次的偏移后目标距离
    fluctuation_range = 10  # 波动范围，单位：像素
    jump_detection_switch = False  # 跳变检测开关
    _jump_resume_at = 0.0          # 跳变暂停到什么时候（perf_counter 秒）
    # 跳变后暂停多久。太短没意义，太长会「看着人却不动」，200ms 比较合适
    try:
        jump_suppress_ms = float(Config.get("jump_suppress_ms", 200) or 200)
    except Exception:
        jump_suppress_ms = 200.0
    jump_suppress_ms = max(0.0, min(1000.0, jump_suppress_ms))

    # 压枪/平滑瞄准：局部变量 + EMA 历史
    recoil_assist_switch = False
    recoil_strength_per_100ms = 2.0   # 每 100ms 向下拉多少像素
    recoil_jitter_px = 2              # 水平随机抖动像素
    recoil_start_delay_ms = 40        # 按住左键后延迟多少 ms 才开始下拉
    recoil_angle_deg = 0.0            # 下拉方向的倾斜角：0=竖直向下，正=右下，负=左下
    _recoil_left_down_at_ms = 0       # 左键按下的时刻（ms），用于 start_delay 生效
    # 压枪逻辑已抽成独立模块（Module/recoil_engine.py），这里只留一个实例。
    # 引擎内部自己管亚像素累积 / 抖动节奏 / 延迟 / 本次累计下拉。
    _recoil_engine = RecoilEngine()
    _recoil_total_px = 0              # 本次按下累计下拉了多少像素（给 UI 显示）
    _recoil_status_ms = 0             # 上报节流
    # 「松手了枪还在打」的兜底：记住上一轮看到的左键状态。
    # 物理按键 1→0 的瞬间补发一次 LEFTUP —— 游戏一旦漏掉一次抬起事件
    # （注入事件被原始输入过滤、焦点切换、进程抖动都会漏），
    # 它就会一直认为按钮是按下状态，表现为松手后继续开火。
    _left_prev_down = False
    # 合并注入用的本拍位移：瞄准和压枪各算各的，最后合成一次 move 发出去。
    # 以前是两边各自调 control.move，同一拍可能连发两次方向相反的位移
    # （瞄准往目标拉、压枪往下拽），既浪费输入队列，也让两边互相打断。
    _tick_dx = 0
    _tick_dy = 0
    # 松键后补发 LEFTUP 的窗口：卡顿/丢焦时单发一次抬起很容易被丢掉，
    # 所以在 0.5 秒内每隔 0.1 秒重发一次，直到游戏真正停下。
    _rel_boost_until = 0.0
    _rel_next_at = 0.0
    _rel_send_n = 0
    # 兜底开关：游戏若用的是「点击开火/切换开火」模式，额外补发的抬起会被当成
    # 又一次点击，反而重新开火 —— 那种情况把它设成 false（Data/settings.json
    # 里写 "release_left_on_mouse_up": false）。
    try:
        _release_on_up = bool(Config.get("release_left_on_mouse_up", True))
    except Exception:
        _release_on_up = True
    smooth_aim_switch = True
    smooth_aim_alpha = 0.28
    smooth_aim_deadzone_px = 2
    aim_lock_power = _AIM_LOCK_POWER_DEFAULT   # 锁定力度倍数（UI 可调）
    _smooth_ema_x = 0.0               # EMA 历史值 X
    _smooth_ema_y = 0.0               # EMA 历史值 Y
    _last_left_down_for_smooth = False  # 左键未按下时重置 EMA，防止"回到之前的瞄准位置"

    # 初始化 last_put_data 变量
    last_put_data = None

    # 合成鼠标事件计量：用来定位「瞄移动目标时输入延迟」。
    # 每 2 秒打一行，能看到每秒注入多少次、每次多少像素。
    # Windows 默认计时器精度 15.6ms：不提升的话，下面 wait(0.002) 其实会睡
    # 15.6ms，循环只有 ~64 次/秒，分步释放就变成「每步 6px、每秒 384px」，
    # 回正会明显拖。这里把精度提到 1ms，循环才能跑到几百次/秒。
    try:
        import ctypes as _ct
        _ct.windll.winmm.timeBeginPeriod(1)
        logger.info("系统计时器精度已提升到 1ms（鼠标分步释放用）")
    except Exception as _e:
        logger.warning(f"提升计时器精度失败（分步释放会偏慢）: {_e}")

    # 待发位移缓存：每帧算出的位移先攒着，再由循环分小步发出去。
    # 一帧一次性发完（60FPS 就是每 16.7ms 蹦一大步），镜头看起来就是一顿一顿的；
    # 拆成每 2ms 一步的小位移，总量不变，但肉眼是连续滑动。
    _pend_x = 0
    # 最近一次注入瞄准位移的时间戳：判断「松键补发抬起」要不要触发。
    _last_inject_ts = 0.0
    # 松开尾迹探针：物理松开左键后 350ms 内还注入了多少位移。
    # 用来区分「我们自己在继续推」和「游戏/系统消化队列里的旧事件」——
    # 前者是代码问题，后者换个注入方式也治不好，只能减小单步。
    _rel_probe_on = False
    _rel_probe_t0 = 0.0
    _rel_probe_until = 0.0
    _rel_probe_px = 0
    _rel_probe_n = 0
    # 这两个在「瞄准块」里算出来，但释放逻辑在块外也要读，
    # 先给个默认值，避免某一轮目标条件不成立时报 NameError。
    move_x_int = 0
    move_y_int = 0
    _pend_y = 0
    _inj_count = 0
    _inj_px = 0.0
    _inj_max = 0.0
    _inj_log_t = time.perf_counter()

    try:
        while True:
            # ---------------------------------------------------------------
            # 帧同步等待：这个循环原来**一次 sleep 都没有**，一秒空转几千次，
            # 把 box_array.copy()、box_lock、GetAsyncKeyState 全刷爆，
            # 白烧半个 CPU 核心，还会跟游戏抢输入栈 —— 表现为「鼠标操作延迟」。
            # 现在：有新帧就立刻返回继续处理，没有就最多等 2ms。
            # 用 Event.wait 而不是 time.sleep，因为 Windows 默认时钟精度 15.6ms，
            # sleep(0.002) 实际会睡 15ms，反而把自瞄延迟拉长。
            # ---------------------------------------------------------------
            _new_frame = True
            if box_data_event is not None:
                try:
                    # wait 返回 True = 这 2ms 内确实来了新帧；False = 超时、
                    # 手上这帧框是旧的。旧框绝不能重复拿来推鼠标：
                    # 一帧的框被反复用 3~4 次，等于把位移放大 3~4 倍，
                    # 既过冲（抖），又把系统输入队列灌满（操作延迟）。
                    _new_frame = bool(box_data_event.wait(0.002))
                    box_data_event.clear()
                except Exception:
                    _new_frame = True

            '''信号检查部分'''
            if not mouseMoveProssesSignal_queue.empty():
                command_data = mouseMoveProssesSignal_queue.get()
                logger.debug(f"mouseMoveProssesSignal_queue 队列收到信号: {command_data}")
                if isinstance(command_data, tuple):
                    cmd, cmd_01 = command_data
                    if cmd == "aimbot_switch_change":
                        aimbot_switch = cmd_01
                        logger.debug(f"自瞄状态更改: {aimbot_switch}")
                    elif cmd == "aim_speed_x_change":
                        aim_speed_x = cmd_01
                        logger.debug(f"X轴瞄准速度更改: {aim_speed_x}")
                    elif cmd == "aim_speed_y_change":
                        aim_speed_y = cmd_01
                        logger.debug(f"Y轴瞄准速度更改: {aim_speed_y}")
                    elif cmd == "aim_range_change":
                        aim_range = cmd_01
                        logger.debug(f"瞄准范围更改: {aim_range}")
                    elif cmd == "offset_centerx_change":
                        offset_centerx = cmd_01
                        logger.debug(f"瞄准偏移X更改: {offset_centerx}")
                    elif cmd == "offset_centery_change":
                        offset_centery = cmd_01
                        logger.debug(f"瞄准偏移Y更改: {offset_centery}")
                    elif cmd == "triggerMethod_change":
                        triggerMethod = cmd_01
                        logger.debug(f"瞄准热键触发方式更改: {triggerMethod}")
                    elif cmd == "lock_key_change":
                        lockKey = cmd_01
                        # 热键变更时同步 prev_lockKey_pressed，避免切换模式下旧状态残留
                        if trigger_mode == 'toggle':
                            try:
                                _lk = int(lockKey) if not isinstance(lockKey, int) else lockKey
                                prev_lockKey_pressed = bool(win32api.GetAsyncKeyState(_lk) & 0x8000)
                            except Exception:
                                prev_lockKey_pressed = False
                        logger.debug(f"瞄准热键更改: {lockKey}")
                    elif cmd == "mouse_Side_Button_Witch_change":
                        mouse_Side_Button_Witch = cmd_01
                        logger.debug(f"侧键瞄准开关更改: {mouse_Side_Button_Witch}")
                    elif cmd == "trigger_mode_change":
                        trigger_mode = cmd_01  # 'press' 或 'toggle'
                        # 进入切换模式时重置状态，避免从 press 切到 toggle 时残留旧状态
                        if trigger_mode == 'toggle':
                            trigger_toggle_state = False
                            prev_toggle_state_sent = None
                            # 同步当前按键物理状态，避免热键正被按住时误切一次
                            try:
                                _lk = int(lockKey) if not isinstance(lockKey, int) else lockKey
                                prev_lockKey_pressed = bool(win32api.GetAsyncKeyState(_lk) & 0x8000)
                            except Exception:
                                prev_lockKey_pressed = False
                        logger.debug(f"触发模式已更改为: {trigger_mode}")
                    elif cmd == "screen_pixels_for_360_degrees":
                        screen_pixels_for_360_degrees = cmd_01
                        logger.debug(f"游戏内X像素设置为: {screen_pixels_for_360_degrees}")
                    elif cmd == "screen_height_pixels":
                        screen_height_pixels = cmd_01
                        logger.debug(f"游戏内Y像素设置为: {screen_height_pixels}")
                    elif cmd == "near_speed_multiplier":
                        near_speed_multiplier = cmd_01
                        logger.debug(f"近点瞄准速度倍率设置为: {near_speed_multiplier}")
                    elif cmd == "slow_zone_radius":
                        slow_zone_radius = cmd_01
                        logger.debug(f"减速区域设置为: {slow_zone_radius}")
                    elif cmd == "mouseMoveMode":
                        mouseMoveMode = cmd_01
                        logger.debug(f"设置鼠标移动模式为: {mouseMoveMode}")
                    elif cmd == "jump_detection_switch":
                        jump_detection_switch = cmd_01
                        logger.debug(f"跳变检测设置为: {jump_detection_switch}")
                    elif cmd == "jump_suppression_fluctuation_range":
                        fluctuation_range = cmd_01
                        logger.debug(f"跳变误差设置为: {fluctuation_range}")
                    # ========== 压枪 / 平滑瞄准 信号 ==========
                    elif cmd == "recoil_assist_switch":
                        recoil_assist_switch = bool(cmd_01)
                        logger.debug(f"辅助压枪开关: {recoil_assist_switch}")
                    elif cmd == "recoil_strength":
                        try:
                            recoil_strength_per_100ms = float(cmd_01)
                        except Exception:
                            recoil_strength_per_100ms = 2.0
                        logger.debug(f"压枪强度 per 100ms: {recoil_strength_per_100ms}")
                    elif cmd == "recoil_jitter_px":
                        try:
                            recoil_jitter_px = int(cmd_01)
                        except Exception:
                            recoil_jitter_px = 2
                        logger.debug(f"压枪水平抖动: {recoil_jitter_px} px")
                    elif cmd == "recoil_start_delay_ms":
                        try:
                            recoil_start_delay_ms = int(cmd_01)
                        except Exception:
                            recoil_start_delay_ms = 40
                        logger.debug(f"压枪开火延迟: {recoil_start_delay_ms} ms")
                    elif cmd == "recoil_angle":
                        try:
                            recoil_angle_deg = max(-89.0, min(89.0, float(cmd_01)))
                        except Exception:
                            recoil_angle_deg = 0.0
                        logger.debug(f"压枪下拉角度: {recoil_angle_deg:+.0f}°")
                    elif cmd == "smooth_aim_switch":
                        smooth_aim_switch = bool(cmd_01)
                        logger.debug(f"平滑瞄准开关: {smooth_aim_switch}")
                        if not smooth_aim_switch:
                            _smooth_ema_x = 0.0
                            _smooth_ema_y = 0.0
                    elif cmd == "smooth_aim_alpha":
                        try:
                            smooth_aim_alpha = max(0.01, min(1.0, float(cmd_01)))
                        except Exception:
                            smooth_aim_alpha = 0.28
                        logger.debug(f"平滑瞄准 alpha: {smooth_aim_alpha}")
                    elif cmd == "smooth_aim_deadzone_px":
                        try:
                            smooth_aim_deadzone_px = int(cmd_01)
                        except Exception:
                            smooth_aim_deadzone_px = 2
                        logger.debug(f"平滑瞄准死区: {smooth_aim_deadzone_px} px")
                    elif cmd == "aim_lock_power":
                        try:
                            aim_lock_power = float(cmd_01)
                            aim_lock_power = max(_AIM_LOCK_POWER_MIN,
                                                 min(_AIM_LOCK_POWER_MAX, aim_lock_power))
                        except Exception:
                            aim_lock_power = _AIM_LOCK_POWER_DEFAULT
                        logger.info(f"锁定力度设置为: {aim_lock_power:.2f}x")

            if mouseMoveMode == "KmBoxNet" and not connectKmBox:
                '''连接KmBox'''
                logger.info("尝试连接KmBox")
                kmNet.init(IP, PORT, MAC)  # 连接盒子
                kmNet.enc_move(100, 100)  # 测试移动
                connectKmBox = True
                logger.info("KmBox连接成功")

            pixels_per_degree_x = screen_pixels_for_360_degrees / 360  # 每度需要的像素数度
            pixels_per_degree_y = screen_height_pixels / 180  # 每度像素数

            '''鼠标移动处理部分'''
            # 获取最新的 Box 数据
            with box_lock:
                boxes = box_array.copy()

            # 获取最近的 Box（第一项）
            closest_box = boxes[0]
            x1, y1, x2, y2, distance, unique_id = closest_box

            # 检查是否有新数据
            if unique_id != last_unique_id:
                # 有新数据
                last_unique_id = int(unique_id)
                if _new_frame and not np.all(closest_box[:5] == 0):
                    # 计算Box的中心点
                    center_x = (x1 + x2) / 2
                    center_y = (y1 + y2) / 2

                    # 将 Box 中心点坐标从左上角坐标系转为以截图中心为原点的坐标系
                    center_x_relative_to_center = center_x - screenshot_center_x
                    center_y_relative_to_center = center_y - screenshot_center_y

                    # 计算中心点到上边框的垂直距离
                    vertical_distance = center_y - y1
                    # logger.debug(f"中心点到上边框的垂直距离: {vertical_distance}")

                    # 计算左边框到右边框的距离
                    horizontal_distance = x2 - x1
                    # logger.debug(f"左边框到右边框的水平距离: {horizontal_distance}")

                    # 计算目标相对于截图中心的偏移
                    delta_x = horizontal_distance * offset_centerx
                    delta_y = -vertical_distance * offset_centery
                    offset_target_x = center_x_relative_to_center + delta_x  # 偏移后目标点X
                    offset_target_y = center_y_relative_to_center + delta_y  # 偏移后目标点Y

                    # ---- 目标位置低通滤波（消左右摆）+ 自适应跟手 ----
                    # 检测框中心的坐标每帧会抖 2~5px（NMS/遮挡/姿态变化），
                    # 直接拿去追，准星就会左右来回蹭 → 需要低通。
                    # 但固定 0.40 的系数在目标快速移动时会明显「跟不上」，
                    # 所以按目标速度自适应：慢 → 0.40（稳），快 → 最高 0.92（跟手）。
                    if not _aim_tgt_init:
                        _aim_tgt_x, _aim_tgt_y = offset_target_x, offset_target_y
                        _aim_tgt_init = True
                        _aim_tgt_ts = time.perf_counter()
                        _aim_tgt_spd = 0.0
                    else:
                        _now_t = time.perf_counter()
                        _dt_t = max(1e-3, _now_t - _aim_tgt_ts)
                        _aim_tgt_ts = _now_t
                        _disp = math.hypot(offset_target_x - _aim_tgt_x,
                                           offset_target_y - _aim_tgt_y)
                        # 噪声门限：远距离目标框只有十几像素，检测中心抖 1~3px
                        # 换算成速度能轻松顶到阈值，alpha 就拉满、准星跟着噪声抖。
                        # 位移小于框宽 5% 的，一律当作「没动」。
                        _noise_px = max(1.2, (x2 - x1) * 0.05)
                        _inst_spd = 0.0 if _disp < _noise_px else _disp / _dt_t
                        # 速度本身再做一次平滑：单帧尖峰不该决定跟手程度
                        _aim_tgt_spd = 0.6 * _aim_tgt_spd + 0.4 * _inst_spd
                        _ramp = min(1.0, _aim_tgt_spd / _AIM_TARGET_FAST_PX_S)
                        # 框越小 = 越远 = 检测越不稳，跟手上限压低；
                        # 但如果速度确实很大（真的在跑），上限要放开，
                        # 否则远距离追移动目标会一直落在后面。
                        _cap_by_size = _AIM_SMOOTH_CAP_MIN + (
                            _AIM_SMOOTH_FAST - _AIM_SMOOTH_CAP_MIN
                        ) * min(1.0, max(0.0, float(x2 - x1)) / _AIM_SMOOTH_REF_W)
                        _cap = _cap_by_size + (
                            _AIM_SMOOTH_FAST - _cap_by_size
                        ) * _ramp
                        _alpha_t = min(_cap, _AIM_TARGET_SMOOTH + (
                            _AIM_SMOOTH_FAST - _AIM_TARGET_SMOOTH
                        ) * _ramp)
                        offset_target_x = _aim_tgt_x + (offset_target_x - _aim_tgt_x) * _alpha_t
                        offset_target_y = _aim_tgt_y + (offset_target_y - _aim_tgt_y) * _alpha_t
                        _aim_tgt_x, _aim_tgt_y = offset_target_x, offset_target_y

                    # ---- 滞回：小误差不动，避免追着噪声左右摆 ----
                    _aim_err = math.hypot(offset_target_x, offset_target_y)
                    if not _aim_engaged and _aim_err > _AIM_ENGAGE_PX:
                        _aim_engaged = True
                        # 刚咬住：按误差大小决定抢几帧
                        _aim_acquire_left = max(
                            1, min(_AIM_ACQUIRE_FRAMES,
                                   int(_aim_err / _AIM_ACQUIRE_PX) + 1))
                    elif _aim_engaged and _aim_err <= _AIM_RELEASE_PX:
                        _aim_engaged = False
                        _aim_acquire_left = 0

                    # 计算偏移后的距离
                    offset_distance = math.sqrt(
                        offset_target_x ** 2 + offset_target_y ** 2)

                    # 保留角度换算（调试用），实际位移改用帧率无关的指数逼近，见下
                    angle_offset_x = offset_target_x / pixels_per_degree_x  # 度
                    angle_offset_y = offset_target_y / pixels_per_degree_y  # 度

                    # 基础 aim_speed 和最大 aim_speed
                    base_aim_speed_x = aim_speed_x  # x轴的基础速度
                    base_aim_speed_y = aim_speed_y  # y轴的基础速度
                    max_aim_speed_x = near_speed_multiplier * base_aim_speed_x  # 最大X速度
                    max_aim_speed_y = near_speed_multiplier * base_aim_speed_y  # 最大Y速度

                    # 动态调整 aim_speed
                    if offset_distance < slow_zone_radius:
                        # 偏移距离越小，aim_speed 越接近 base_aim_speed
                        last_aim_speed_x = base_aim_speed_x + (max_aim_speed_x - base_aim_speed_x) * (
                                    offset_distance / slow_zone_radius)
                        last_aim_speed_y = base_aim_speed_y + (max_aim_speed_y - base_aim_speed_y) * (
                                    offset_distance / slow_zone_radius)
                    elif offset_distance < aim_range:
                        # 使用偏移后的距离动态调整 aim_speed
                        last_aim_speed_x = base_aim_speed_x + (max_aim_speed_x - base_aim_speed_x) * (
                                    1 - offset_distance / aim_range)
                        last_aim_speed_y = base_aim_speed_y + (max_aim_speed_y - base_aim_speed_y) * (
                                    1 - offset_distance / aim_range)
                    else:
                        # 超过瞄准范围时，保持基础 aim_speed
                        last_aim_speed_x = base_aim_speed_x
                        last_aim_speed_y = base_aim_speed_y

                    # 保留小数点后两位
                    last_aim_speed_x = round(last_aim_speed_x, 2)
                    last_aim_speed_y = round(last_aim_speed_y, 2)

                    # ================= 帧率无关的瞄准位移 =================
                    # 旧实现：move = 角度 × speed，是「每帧」位移。
                    #   帧率从 10 提到 60~100 后，同样按一下会多走 6~10 倍距离，
                    #   表现为「拉过头 → 再弹回来」，手感极差（用户反馈）。
                    # 现在：按真实 dt 做指数逼近，单帧只走剩余距离的一部分，
                    #   数学上永远不会冲过头；且 10FPS 和 100FPS 的手感一致。
                    _aim_now = time.perf_counter()
                    _dt = (_aim_now - _last_aim_time) if _last_aim_time else (1.0 / 60.0)
                    _last_aim_time = _aim_now
                    gain_x = _aim_gain_per_frame(
                        60.0 * last_aim_speed_x / max(1e-6, pixels_per_degree_x), _dt)
                    gain_y = _aim_gain_per_frame(
                        60.0 * last_aim_speed_y / max(1e-6, pixels_per_degree_y), _dt)
                    # 锁定力度：整体放大单帧增益，但上限随力度只小幅上浮、且有硬顶。
                    # 力度拉满也只是「逼近稳定边界」，不会跨过去变抖。
                    _gain_cap = min(_AIM_GAIN_CEIL_HARD,
                                    _AIM_GAIN_CEIL * (aim_lock_power / 1.6))
                    gain_x = min(_gain_cap, gain_x * aim_lock_power)
                    gain_y = min(_gain_cap, gain_y * aim_lock_power)
                    # 近端衰减：误差越小给得越少，避免对准后 1~3px 来回抽
                    _err_ax = max(abs(offset_target_x), abs(offset_target_y))
                    _near_ratio = min(1.0, max(
                        _AIM_NEAR_MIN_RATIO,
                        (_err_ax - _AIM_NEAR_FLOOR_PX) / _AIM_NEAR_SCALE_PX))
                    gain_x *= _near_ratio
                    gain_y *= _near_ratio
                    # 自适应阻尼：链路延迟未知（投屏/模拟器更慢），任何固定增益
                    # 都可能在某个帧率下顶穿。两种信号都算"过冲"：
                    #   ① 误差方向 150ms 内翻转 ≥3 次（来回摆）
                    #   ② 误差连续 2 帧反而变大 15% 以上（正在发散）
                    _err_sign = 1 if (offset_target_x + offset_target_y) >= 0 else -1
                    if _err_sign != _aim_err_sign and _err_ax > 1.0:
                        _aim_flip_times.append(_aim_now)
                        while _aim_flip_times and _aim_now - _aim_flip_times[0] > 0.15:
                            _aim_flip_times.pop(0)
                        _aim_err_sign = _err_sign
                    if len(_aim_flip_times) >= 3:
                        _aim_damp = max(0.30, _aim_damp * 0.70)
                        _aim_flip_times.clear()
                        logger.debug(f"瞄准来回摆，增益降到 {_aim_damp:.2f}")
                    else:
                        _aim_damp = min(1.0, _aim_damp + 0.004)
                    if _err_ax > _aim_err_prev * 1.15 and _err_ax > 3.0:
                        _aim_grow_cnt += 1
                    else:
                        _aim_grow_cnt = 0
                    if _aim_grow_cnt >= 2:
                        _aim_damp = max(0.30, _aim_damp * 0.60)
                        _aim_grow_cnt = 0
                        logger.debug(f"瞄准在发散，增益降到 {_aim_damp:.2f}")
                    _aim_err_prev = _err_ax
                    gain_x *= _aim_damp
                    gain_y *= _aim_damp
                    move_x = offset_target_x * gain_x
                    move_y = offset_target_y * gain_y
                    # 单帧位移上限：目标突然跳变 / 切人时不要瞬移。
                    # 再按「每秒像素预算」收窄，避免高帧率下把系统输入队列灌满。
                    _dt_budget = _dt if 0.0 < _dt <= 0.05 else (1.0 / 60.0)
                    _px_cap = min(_AIM_MAX_PIXELS, _AIM_MAX_PX_PER_SEC * _dt_budget)
                    move_x = max(-_px_cap, min(_px_cap, move_x))
                    move_y = max(-_px_cap, min(_px_cap, move_y))
                    # ======================================================

                    # ================= 平滑瞄准 EMA =================
                    # 开启时对 move_x/move_y 做 EMA 低通滤波，关闭时归零 EMA，避免历史残留
                    #
                    # ⚠ 死区必须按「剩余误差」判断，不能按「本次位移」判断：
                    #   旧写法是 if abs(move_x) < deadzone: move=0，
                    #   而 move_x = 剩余误差 × 增益（增益约 0.2~0.35），
                    #   等价于「误差小于 deadzone/增益 ≈ 10~15px 时就彻底不动」，
                    #   准星会停在人物边缘，还得手动微调 —— 这就是「锁到边缘」的根因。
                    # 现在：死区只看剩余误差；只要误差大于死区，每帧至少走 1px，保证收敛到中心。
                    if smooth_aim_switch:
                        if abs(offset_target_x) <= smooth_aim_deadzone_px:
                            move_x_smoothed = 0.0
                            _smooth_ema_x = 0.0
                        else:
                            _smooth_ema_x = (smooth_aim_alpha * float(move_x) +
                                             (1.0 - smooth_aim_alpha) * _smooth_ema_x)
                            move_x_smoothed = _smooth_ema_x
                            # 不再做「不足 1px 就强制走 1px」：那会让误差 1~2px 时
                            # 每帧 ±1px 来回抽（每秒几十次），是抖动的直接来源。
                            # 小数位移由下面的 _aim_frac_x/_aim_frac_y 累积，不会丢。

                        if abs(offset_target_y) <= smooth_aim_deadzone_px:
                            move_y_smoothed = 0.0
                            _smooth_ema_y = 0.0
                        else:
                            _smooth_ema_y = (smooth_aim_alpha * float(move_y) +
                                             (1.0 - smooth_aim_alpha) * _smooth_ema_y)
                            move_y_smoothed = _smooth_ema_y


                        move_x = move_x_smoothed
                        move_y = move_y_smoothed
                    else:
                        # 关闭平滑：清除 EMA 历史，回到瞬移式移动（慎用）
                        _smooth_ema_x = 0.0
                        _smooth_ema_y = 0.0
                    # ================================================

                    # 判断目标是否在瞄准范围内
                    # 放宽 25%：目标滑步/被遮挡时中心会短暂跑出圈，
                    # 原来一出去就「不触发」，手感就是「稍微动一下就锁不到」。
                    target_is_within_range = distance < aim_range * _AIM_RANGE_MARGIN

                    if isinstance(lockKey, str) and lockKey.startswith("0x"):
                        lockKey = int(lockKey, 16)  # 转换为十六进制整数
                    # 兜底：UNKNOWN / None / 0 / 越界 → 默认鼠标右键，避免按键永远 False
                    try:
                        lockKey_int = int(lockKey)
                        if lockKey_int <= 0 or lockKey_int > 255:
                            raise ValueError
                        lockKey = lockKey_int
                    except Exception:
                        lockKey = 0x02

                    # 检查锁定键、鼠标侧键和 Shift 键是否按下
                    # ⚠ 必须用 GetAsyncKeyState 而不是 GetKeyState：
                    #   GetKeyState 只能读当前线程消息队列，游戏窗口有焦点时读不到按键
                    #   GetAsyncKeyState 直接读硬件物理状态，任意窗口焦点都能读到
                    lockKey_pressed = bool(win32api.GetAsyncKeyState(lockKey) & 0x8000)
                    xbutton2_pressed = bool(win32api.GetAsyncKeyState(0x05) & 0x8000)  # 鼠标侧键
                    shift_pressed = bool(win32api.GetAsyncKeyState(win32con.VK_SHIFT) & 0x8000)  # Shift 键

                    if trigger_mode == 'press':
                        # 按下模式：只需检测按键是否被按下
                        should_move = aimbot_switch and target_is_within_range and (
                            lockKey_pressed or (
                                mouse_Side_Button_Witch and xbutton2_pressed)
                        )
                    elif trigger_mode == 'shift+press':
                        # Shift + 按下模式：需要同时按下 Shift 和锁定键
                        should_move = aimbot_switch and target_is_within_range and (
                            shift_pressed and lockKey_pressed
                        )

                    elif trigger_mode == 'toggle':
                        # 检测按键从未按下变为按下的瞬间
                        if lockKey_pressed and not prev_lockKey_pressed:
                            trigger_toggle_state = not trigger_toggle_state  # 切换运行状态
                            # logger.debug(f"切换触发状态已更改为: {trigger_toggle_state}")
                        # 更新上一次的按键状态
                        prev_lockKey_pressed = lockKey_pressed
                        # 切换模式：运行状态由 `trigger_toggle_state` 控制
                        should_move = aimbot_switch and target_is_within_range and trigger_toggle_state

                    # 独立的触发逻辑：仅按下侧键、且目标在瞄准范围内时也触发
                    # ⚠ 但仍然要求「自瞄总开关」打开，否则总开关形同虚设
                    # ⚠ 切换模式下侧键不应绕过 toggle 状态，否则用户无法用热键关闭自瞄
                    if (aimbot_switch and mouse_Side_Button_Witch and xbutton2_pressed
                            and target_is_within_range and trigger_mode != 'toggle'):
                        should_move = True

                    # 热键按住时每秒打一条诊断，方便排查「为什么没触发」
                    _diag_now = int(time.perf_counter() * 1000)
                    if (lockKey_pressed or xbutton2_pressed) and _diag_now - _aim_diag_ms >= 1000:
                        _aim_diag_ms = _diag_now
                        logger.info(
                            f"自瞄诊断: 总开关={aimbot_switch} 模式={trigger_mode} "
                            f"热键={lockKey_pressed} 侧键开关={mouse_Side_Button_Witch} "
                            f"侧键={xbutton2_pressed} 距离={distance:.0f}/{aim_range} "
                            f"在范围={target_is_within_range} → 触发={should_move}")

                    # 预览徽标用的「自瞄状态」心跳（200ms 一次，与浮窗提示解耦）。
                    # 不能只依赖上面的边缘触发：should_move 一直为 True 时不会重复发，
                    # 一旦界面那侧漏掉一次，徽标就会永远停在「待机」。
                    if _diag_now - _aim_state_ms >= 200:
                        _aim_state_ms = _diag_now
                        try:
                            floating_information_signal_queue.put_nowait(
                                ("aim_state", bool(should_move)))
                        except Exception:
                            pass

                    # ---------------------------------------------------------------
                    # 热键状态可视化：边缘触发时往 GUI 浮窗队列 + 调试日志队列发消息
                    #   - 避免每循环都刷屏，只在 should_move / toggle 切换瞬间才发送
                    # ---------------------------------------------------------------
                    # 1) 切换模式的切换动作提示
                    if trigger_mode == 'toggle':
                        if trigger_toggle_state != prev_toggle_state_sent:
                            prev_toggle_state_sent = trigger_toggle_state
                            _msg = "🎯 切换模式：自瞄已 开" if trigger_toggle_state else "⏹ 切换模式：自瞄已 关"
                            try:
                                floating_information_signal_queue.put_nowait((
                                    "hotkey_status",
                                    "toggle", trigger_toggle_state, _msg,
                                    round(offset_distance, 1), aim_range, None
                                    # ↑ 原来这里写的是未定义的 classes，导致整个
                                    #   put_nowait 抛 NameError 被 except 吞掉，
                                    #   切换模式的浮窗提示从来没显示过
                                ))
                            except Exception:
                                pass
                            try:
                                information_output_queue.put_nowait(("log_output_main", _msg))
                            except Exception:
                                pass

                    # 2) should_move 边缘触发（按下 / 松开）
                    if should_move != prev_should_move_sent:
                        prev_should_move_sent = should_move
                        if should_move:
                            # 区分触发来源，方便用户知道是哪种热键启动了
                            if trigger_mode == 'toggle':
                                _src = "切换保持"
                            elif mouse_Side_Button_Witch and xbutton2_pressed and not lockKey_pressed:
                                _src = "侧键瞄准"
                            elif trigger_mode == 'shift+press':
                                _src = "Shift+锁定键"
                            else:
                                _src = "锁定键"
                            _msg = f"▶ 自瞄启动 [{_src}]  距离={round(offset_distance,1)}px  范围={aim_range}px"
                            _bg = "#00C853"  # 绿
                        else:
                            _msg = "■ 自瞄已停止（松开热键 / 目标出界）"
                            _bg = "#BDBDBD"  # 灰
                        try:
                            floating_information_signal_queue.put_nowait((
                                "hotkey_status",
                                "should_move", should_move, _msg, _bg,
                                round(offset_distance, 1), aim_range, None, trigger_mode
                            ))
                        except Exception:
                            pass
                        try:
                            information_output_queue.put_nowait(("log_output_main", _msg))
                        except Exception:
                            pass

                    # 判断是否发生目标切换：通过move_x_int和move_y_int的数值变化规律
                    if should_move:
                        # 没进入滞回区间（误差还很小）就不追，否则会追着检测框的
                        # ±2~5px 抖动来回蹭，手感很晃。
                        if not _aim_engaged:
                            move_x = 0.0
                            move_y = 0.0
                            _smooth_ema_x = 0.0
                            _smooth_ema_y = 0.0
                        elif _aim_acquire_left > 0:
                            # 抢帧：刚咬住目标，直接按大增益往目标点拉，
                            # 几帧内贴上，避免「慢慢蹭过去」的拖沓感。
                            _aim_acquire_left -= 1
                            _acq_gain = min(_AIM_GAIN_CEIL_HARD,
                                            _AIM_ACQUIRE_GAIN * aim_lock_power)
                            move_x = offset_target_x * _acq_gain
                            move_y = offset_target_y * _acq_gain
                        # ---- 亚像素累积取整 ----
                        # 旧写法 round(move) 每帧把 0.4px 的小数直接丢掉，小误差时
                        # 表现为「停一下 → 蹦 1px → 再停一下」（10Hz 爬行），手感很顿。
                        # 现在把小数留到下一帧，位移连续、也不会冲过头。
                        _aim_frac_x += move_x
                        _aim_frac_y += move_y
                        move_x_int = int(_aim_frac_x)
                        move_y_int = int(_aim_frac_y)
                        _aim_frac_x -= move_x_int
                        _aim_frac_y -= move_y_int

                        # 跳变抑制：检测到目标突然远离时，短暂暂停瞄准，
                        # 避免锁到别人时把准星甩过去。
                        # ⚠ 必须是「暂停 N 毫秒后自动恢复」：
                        #   旧实现一旦判定跳变就把状态锁死，此后再也不判断，
                        #   表现为「抑制一次就再也不自瞄，必须松开热键重按」。
                        _now_t = time.perf_counter()
                        if (jump_detection_switch and last_offset_distance is not None
                                and _now_t >= _jump_resume_at):
                            try:
                                if jump_detection.is_target_jump(
                                        offset_distance, last_offset_distance,
                                        jump_detection_switch, fluctuation_range):
                                    _jump_resume_at = _now_t + jump_suppress_ms / 1000.0
                                    logger.info(
                                        f"目标跳变，暂停瞄准 {jump_suppress_ms:.0f}ms "
                                        f"({last_offset_distance:.0f} → {offset_distance:.0f}px)")
                            except Exception as e:
                                logger.warning(f"跳变检测失败，已跳过本次判定: {e}")
                        target_switching = _now_t < _jump_resume_at

                        # 保存当前的 offset_distance 用于下一次比较
                        last_offset_distance = int(offset_distance)

                        # 目标跳变暂停期间，拒绝执行移动。
                        # 这里直接发，不再经「待发队列」排队：
                        # 排队等于给每一次修正都加上若干毫秒延迟，
                        # 而鼠标进程本身就跑在几百 Hz，已经足够平滑。
                        if _new_frame and not target_switching:
                            _pend_x += move_x_int
                            _pend_y += move_y_int

                        # ---- 平滑释放：这一轮最多发一个小步 ----
                        # 松键补发窗口里先别发移动，避免把 LEFTUP 挤到队列后面
                        if _rel_boost_until:
                            _pend_x = 0
                            _pend_y = 0
                        if _pend_x or _pend_y:
                            _step_x = 0
                            _step_y = 0
                            _step_x = int(_pend_x)
                            _step_y = int(_pend_y)
                            if _step_x or _step_y:
                                # 不再在这里直接注入：先攒进本拍位移，
                                # 由循环末尾和压枪一起合成一次 move 发出去。
                                _tick_dx += _step_x
                                _tick_dy += _step_y
                                _pend_x -= _step_x
                                _pend_y -= _step_y
                    else:
                        # 当 should_move 为 False 时，重置last_offset_distance为 None,重置规律移动状态
                        # logger.debug("重置规律移动状态")
                        last_offset_distance = None
                        target_switching = False
                        _jump_resume_at = 0.0   # 松键后清掉跳变暂停
                        _pend_x = 0             # 残余位移不要拖到下一次开镜
                        _pend_y = 0
                        _last_aim_time = 0.0   # 重新按下时按正常首帧处理，避免一次大跳
                        _aim_tgt_init = False  # 松键后目标点低通重新采样，避免残留
                        _aim_engaged = False   # 滞回状态复位
                        _aim_damp = 1.0        # 阻尼复位
                        _aim_err_sign = 0
                        _aim_flip_times.clear()
                        _aim_err_prev = 0.0
                        _aim_grow_cnt = 0

            # ==================== 辅助压枪：独立于目标循环 ====================
            # 用 GetAsyncKeyState(VK_LBUTTON=0x01) 判断是否正按住鼠标左键开火
            try:
                left_down = bool(win32api.GetAsyncKeyState(0x01) & 0x8000)
            except Exception:
                left_down = False

            # 物理左键 按下→松开 的瞬间，补发一次 LEFTUP。
            # 本程序自己从不按下左键（全项目无 LEFTDOWN 调用），所以这里补的
            # 抬起是幂等的：游戏已经处理过真实抬起就什么也不发生；
            # 万一它漏了，这一次就能把「卡在按住」的状态救回来。
            # 注意：我们补发的 LEFTUP 会让 GetAsyncKeyState 也短暂报「已松开」，
            # 不设防就会自己触发自己，形成抬起风暴。补发窗口内不再重启。
            # 只有刚注入过瞄准位移才补发抬起：在菜单里点一下开关时，
            # 补发的抬起会被游戏当成「又点了几下」——
            # 表现为「点一次，状态变了四次」。
            _recent_inject = (time.perf_counter() - _last_inject_ts) < 1.0
            if (_left_prev_down and not left_down and _release_on_up
                    and not _rel_boost_until and _recent_inject):
                # 先把还没发完的瞄准位移丢掉，否则紧接着的 MOVE 洪水
                # 会把这次抬起挤到输入队列更后面，卡顿时更容易丢。
                _pend_x = 0
                _pend_y = 0
                # 只发这一次，不补发：补发虽然能把「卡在按住」救回来，
                # 但每多发一次就在游戏 UI 里多算一次点击，而且松手后
                # 还会感觉「枪又响了一下」。用户选了「一次就够」。
                try:
                    control.release_left(mouseMoveMode)
                    logger.info("检测到松开左键，已补发一次 LEFTUP（不重复补发）")
                    # 开一个 350ms 的探针窗口：松手后如果还有位移注入，
                    # 就说明是我们自己没停干净，而不是游戏在消化队列。
                    _rel_probe_on = True
                    _rel_probe_t0 = time.perf_counter()
                    _rel_probe_until = _rel_probe_t0 + 0.35
                    _rel_probe_px = 0
                    _rel_probe_n = 0
                except Exception as _e_rel:
                    logger.warning(f"松开左键补发失败: {_e_rel}")
            _left_prev_down = left_down

            # 补发窗口已停用：`_rel_boost_until` 恒为 0，
            # 下面这段保留成死代码只是为了不动其它引用它的地方。
            if _rel_boost_until:
                _now_r = time.perf_counter()
                if _now_r >= _rel_boost_until or left_down:
                    _rel_boost_until = 0.0
                elif _now_r >= _rel_next_at:
                    try:
                        control.release_left(mouseMoveMode)
                    except Exception as _e_rel:
                        logger.warning(f"松键补发失败: {_e_rel}")
                    _rel_next_at = _now_r + 0.1

            _now_ms = int(time.perf_counter() * 1000)

            if left_down:
                if not recoil_assist_switch:
                    # 压枪关着：清掉引擎状态，避免下次打开时带着上一次的计时基准
                    if _recoil_engine.pressed:
                        _recoil_engine.reset()
                    _recoil_left_down_at_ms = 0
                    _recoil_total_px = 0
                else:
                    # 触发条件：物理左键按住就压（和最早的行为一致，不要求画面里有目标）
                    _recoil_left_down_at_ms = _now_ms
                    _recoil_engine.press(_now_ms)
                    _delta_x, _delta_y_int = _recoil_engine.update(
                        _now_ms,
                        recoil_strength_per_100ms,
                        recoil_jitter_px,
                        recoil_angle_deg,
                        recoil_start_delay_ms)
                    _recoil_total_px = _recoil_engine.total_px

                    # 注入前再确认一次：这一拍算完到真正注入之间若已松手，就别再推
                    if _delta_x != 0 or _delta_y_int != 0:
                        try:
                            if not (win32api.GetAsyncKeyState(0x01) & 0x8000):
                                _delta_x = 0
                                _delta_y_int = 0
                        except Exception:
                            pass
                    if _delta_x != 0 or _delta_y_int != 0:
                        try:
                            # 同样先攒起来，和瞄准的位移合成一次
                            _tick_dx += _delta_x
                            _tick_dy += _delta_y_int
                        except Exception as _e:
                            logger.warning(f"辅助压枪累加失败: {_e}")

                    # 给 UI 上报（最多约 8 次/秒），让预览徽标能显示压枪状态
                    if _now_ms - _recoil_status_ms >= 120:
                        _recoil_status_ms = _now_ms
                        _put_recoil_status(
                            floating_information_signal_queue, True, _recoil_total_px)
            else:
                # 左键松开：交给引擎收尾（它会给出本次累计下拉）
                _recoil_left_down_at_ms = 0
                if _recoil_engine.pressed:
                    _recoil_total_px = _recoil_engine.release()
                    _put_recoil_status(
                        floating_information_signal_queue, False, _recoil_total_px)
                    _recoil_total_px = 0

            # ==================== 合并注入：本拍只发一次 ====================
            # 瞄准和压枪各自的算法完全独立（各有各的触发条件、节奏、停止条件），
            # 只是把「往游戏里发位移」这一步合成一次：
            #   * 输入队列里每拍只有一个 MOVE，不会出现两串方向相反的事件互相打架；
            #   * 合成量仍然按 ≤10px 切分，避免一次冒出几十像素的大事件
            #     （大事件会被游戏在松手后才消化，看起来就是「松手还在滑」）。
            if _tick_dx or _tick_dy:
                _big = max(abs(_tick_dx), abs(_tick_dy))
                _n_chunks = max(1, -(-_big // 10))   # ceil(big/10)
                _prev_cx = 0
                _prev_cy = 0
                try:
                    for _ci in range(1, _n_chunks + 1):
                        # 按比例切分而不是「前 n-1 步均分、余数全给最后一步」——
                        # 后者在斜向移动时最后一步会冒出 30+px 的大跳。
                        _cur_cx = int(round(_tick_dx * _ci / _n_chunks))
                        _cur_cy = int(round(_tick_dy * _ci / _n_chunks))
                        _cx = _cur_cx - _prev_cx
                        _cy = _cur_cy - _prev_cy
                        _prev_cx, _prev_cy = _cur_cx, _cur_cy
                        if _cx or _cy:
                            control.move(mouseMoveMode, _cx, _cy)
                    _last_inject_ts = time.perf_counter()
                    _inj_count += 1
                    _inj_px += abs(_tick_dx) + abs(_tick_dy)
                    if _rel_probe_on:
                        _rel_probe_n += 1
                        _rel_probe_px += abs(_tick_dx) + abs(_tick_dy)
                    _inj_max = max(_inj_max, abs(_tick_dx), abs(_tick_dy))
                    if time.perf_counter() - _inj_log_t >= 2.0:
                        _span = time.perf_counter() - _inj_log_t
                        logger.info(
                            f"[合并注入] {_inj_count / _span:.0f} 次/秒 | "
                            f"平均 {_inj_px / max(1, _inj_count):.1f}px/次 | "
                            f"最大单步 {_inj_max:.0f}px | "
                            f"合计 {_inj_px / _span:.0f}px/秒")
                        _inj_count = 0
                        _inj_px = 0.0
                        _inj_max = 0.0
                        _inj_log_t = time.perf_counter()
                except Exception as _e_mv:
                    logger.warning(f"合并注入 move 调用失败: {_e_mv}")
                _tick_dx = 0
                _tick_dy = 0

            # 引擎只攒日志不打日志，统一在这里输出（开始 / 暂停 / 结束）
            _recoil_log_msg = _recoil_engine.take_log()
            if _recoil_log_msg:
                logger.info(_recoil_log_msg)

            # 松开尾迹探针：窗口结束时汇报一次
            if _rel_probe_on and time.perf_counter() >= _rel_probe_until:
                _rel_probe_on = False
                _span = (time.perf_counter() - _rel_probe_t0) * 1000
                if _rel_probe_n:
                    logger.info(
                        f"[松开尾迹] 松开左键后 {_span:.0f}ms 内又注入了 "
                        f"{_rel_probe_n} 次 / {_rel_probe_px}px —— 这是我们自己还在推，继续查")
                else:
                    logger.info(
                        f"[松开尾迹] 松开左键后 {_span:.0f}ms 内注入 0 次 —— "
                        f"程序已停手，剩下的延迟来自游戏/系统消化队列里的旧事件")

    except KeyboardInterrupt:
        pass
    finally:
        box_shm.close()


def accessibility_process(accessibilityProcessSignal_queue, mouseMoveMode='win32',
                          BoxConnect=False, emergenc_stop_switch=False, stop=False):  # 辅助功能进程
    # 按键状态记录
    last_state_w = False
    last_state_a = False
    last_state_s = False
    last_state_d = False

    # 进程启动先做一次「松开左键」的安全复位：
    # 上一次运行如果是崩溃退出，可能把左键留在按下状态
    try:
        control.release_left(mouseMoveMode)
    except Exception as _e:
        logger.warning(f"启动复位左键失败: {_e}")


    while True:
        '''信号检查部分'''
        if not accessibilityProcessSignal_queue.empty():
            command_data = accessibilityProcessSignal_queue.get()
            logger.debug(f"accessibilityProcessSignal_queue 队列收到信号: {command_data}")
            if isinstance(command_data, tuple):
                cmd, cmd_01 = command_data
                if cmd == "mouseMoveMode":
                    mouseMoveMode = cmd_01
                    logger.debug(f"鼠标点击模块为: {mouseMoveMode}")
                elif cmd == "emergenc_stop_switch":
                    emergenc_stop_switch = cmd_01

        if mouseMoveMode == "KmBoxNet" and not BoxConnect:
            IP = "192.168.2.188"
            PORT = "1244"
            MAC = "84FF7019"
            kmNet.init(IP, PORT, MAC)  # 连接盒子
            kmNet.enc_move(100, 100)  # 测试移动
            kmNet.monitor(8888)  # 开启物理键鼠监控功能。使用端口号8888接收物理键鼠数据
            BoxConnect = True

        if emergenc_stop_switch:  # 急停
            # 调用 monitor_release，接收返回的状态
            last_state_w, last_state_a, last_state_s, last_state_d = control.emergencStop_valorant(
                last_state_w, last_state_a, last_state_s, last_state_d
            )

        # 这个循环原来一次 sleep 都没有，会空转吃满一个核；
        # 2ms 足够跟上下发节奏，又不至于拖慢扳机响应
        time.sleep(0.002)


class RookieAiAPP:  # 主进程 (UI进程)
    """
    RookieAiAPP
    主进程中 初始化UI 进程。
    """

    def __init__(self):
        """初始化 UI"""
        self.information_output_queue = None
        self.floating_information_signal_queue = None
        self.video_queue = None
        self.processedVideo_queue = None
        self.YoloSignal_queue = None
        self.videoSignal_queue = None
        self.videoSignal_stop_queue = None
        self.pipe_child = None
        self.pipe_parent = None

        # 创建 QApplication 实例
        self.app = QtWidgets.QApplication(sys.argv)

        # 应用深色主题（UI/theme.qss），必须在 loadUi 之前设置，
        # 这样控件一创建就带上样式，避免闪一下默认外观
        self.app.setStyleSheet(_load_theme())

        # 加载主窗口 UI 文件
        self.window = uic.loadUi(Root / "UI" / 'RookieAiWindow.ui')  # 请确保 Root 已正确定义

        # 退出时把当前界面上的数值落盘（滑块只有内存值，不存就会「下次启动又回去了」）
        self.app.aboutToQuit.connect(self._save_on_exit)

        # 预览左上角状态徽标的状态（自瞄 / 压枪）
        self._aim_active = False
        self._recoil_active = False
        self._recoil_px = 0
        self.window.setWindowTitle("YOLO识别系统")  # 设置窗口标题
        self.window.setWindowIcon(QIcon(str(Root / "ico" / "ultralytics-botAvatarSrcUrl-1729379860806.png")))  # 设置窗口图标
        self.window.setFixedSize(1290, 585)  # 固定窗口大小（可选）

        self.recoilAssistSetDialog = RecoilAssistSetDialog(self.window)
        self.recoilAssistSetDialog.setModal(True)
        # 压枪开关热键
        self._recoil_hotkey_vk = 0
        self._recoil_hotkey_prev = False
        if self.recoilAssistSetDialog.recoilHotkeyButton is not None:
            self.recoilAssistSetDialog.recoilHotkeyButton.clicked.connect(
                self._on_recoil_hotkey_clicked)
        self.smoothAimSetDialog = SmoothAimSetDialog(self.window)
        self.smoothAimSetDialog.setModal(True)

        # ========== 压枪 / 平滑瞄准 参数 + 定时器 + 滑块初始化（必须在 connect 信号之前，否则 valueChanged 会访问未定义属性）==========
        self.recoil_strength = 2.0
        self.recoil_jitter = 2
        self.recoil_start_delay = 40
        self.recoil_angle = 0
        self._is_recoil_pressed = False
        self.recoil_param_update_timer = QTimer()
        self.recoil_param_update_timer.setInterval(200)
        self.recoil_param_update_timer.timeout.connect(self._send_recoil_param_update)
        # 压枪强度滑块 0~120 → 0.00~6.00
        self.recoilAssistSetDialog.recoilStrengthSlider.setMinimum(0)
        self.recoilAssistSetDialog.recoilStrengthSlider.setMaximum(120)
        self.recoilAssistSetDialog.recoilStrengthSlider.blockSignals(True)
        self.recoilAssistSetDialog.recoilStrengthSlider.setValue(int(self.recoil_strength / 30.0 * 120))
        self.recoilAssistSetDialog.recoilStrengthSlider.blockSignals(False)
        # 抖动 0~40
        self.recoilAssistSetDialog.jitterSlider.setMinimum(0)
        self.recoilAssistSetDialog.jitterSlider.setMaximum(40)
        self.recoilAssistSetDialog.jitterSlider.blockSignals(True)
        self.recoilAssistSetDialog.jitterSlider.setValue(self.recoil_jitter)
        self.recoilAssistSetDialog.jitterSlider.blockSignals(False)
        # 开火延迟 0~500 ms
        self.recoilAssistSetDialog.startDelaySlider.setMinimum(0)
        self.recoilAssistSetDialog.startDelaySlider.setMaximum(500)
        self.recoilAssistSetDialog.startDelaySlider.blockSignals(True)
        self.recoilAssistSetDialog.startDelaySlider.setValue(self.recoil_start_delay)
        self.recoilAssistSetDialog.startDelaySlider.blockSignals(False)
        # 下拉角度 -60~+60 度（0 = 竖直向下）
        self.recoilAssistSetDialog.angleSlider.setMinimum(-60)
        self.recoilAssistSetDialog.angleSlider.setMaximum(60)
        self.recoilAssistSetDialog.angleSlider.blockSignals(True)
        self.recoilAssistSetDialog.angleSlider.setValue(int(self.recoil_angle))
        self.recoilAssistSetDialog.angleSlider.blockSignals(False)
        # 初始化数字显示（避免一开始显示 0）
        self.recoilAssistSetDialog.recoilStrengthNumber.display(self.recoil_strength)
        self.recoilAssistSetDialog.jitterNumber.display(self.recoil_jitter)
        self.recoilAssistSetDialog.startDelayNumber.display(self.recoil_start_delay)
        self.recoilAssistSetDialog.angleNumber.display(int(self.recoil_angle))
        # 后坐力方案库（Data/settings.json 里的 recoil_profiles）
        self.recoil_profiles = Config.get("recoil_profiles", {})
        if not isinstance(self.recoil_profiles, dict):
            self.recoil_profiles = {}
        self._refresh_recoil_profile_combo()

        # 平滑瞄准
        self.smooth_alpha = 0.28
        self.smooth_deadzone = 2
        self.lock_power = _AIM_LOCK_POWER_DEFAULT   # 锁定力度倍数（0.6~2.0）
        self._is_smooth_pressed = False
        self.smooth_param_update_timer = QTimer()
        self.smooth_param_update_timer.setInterval(200)
        self.smooth_param_update_timer.timeout.connect(self._send_smooth_param_update)
        self.smoothAimSetDialog.smoothAlphaSlider.setMinimum(0)
        self.smoothAimSetDialog.smoothAlphaSlider.setMaximum(100)
        self.smoothAimSetDialog.smoothAlphaSlider.blockSignals(True)
        self.smoothAimSetDialog.smoothAlphaSlider.setValue(int(self.smooth_alpha * 100))
        self.smoothAimSetDialog.smoothAlphaSlider.blockSignals(False)
        self.smoothAimSetDialog.deadzoneSlider.setMinimum(0)
        self.smoothAimSetDialog.deadzoneSlider.setMaximum(30)
        self.smoothAimSetDialog.deadzoneSlider.blockSignals(True)
        self.smoothAimSetDialog.deadzoneSlider.setValue(self.smooth_deadzone)
        self.smoothAimSetDialog.deadzoneSlider.blockSignals(False)
        self.smoothAimSetDialog.smoothAlphaNumber.display(self.smooth_alpha)
        self.smoothAimSetDialog.deadzoneNumber.display(self.smooth_deadzone)
        # 锁定力度 0.6~2.0（滑块存 ×100）
        self.smoothAimSetDialog.lockPowerSlider.setMinimum(int(_AIM_LOCK_POWER_MIN * 100))
        self.smoothAimSetDialog.lockPowerSlider.setMaximum(int(_AIM_LOCK_POWER_MAX * 100))
        self.smoothAimSetDialog.lockPowerSlider.setSingleStep(5)
        self.smoothAimSetDialog.lockPowerSlider.blockSignals(True)
        self.smoothAimSetDialog.lockPowerSlider.setValue(int(self.lock_power * 100))
        self.smoothAimSetDialog.lockPowerSlider.blockSignals(False)
        self.smoothAimSetDialog.lockPowerNumber.display(f"{self.lock_power:.1f}")
        # ============================================================================================================

        # 连接控制组件
        self.window.OpVideoButton.clicked.connect(
            self.toggle_video_button)  # 连接按钮点击信号到打开视频信号的槽

        # 连接 OpYoloButton 的点击信号到 toggle_YOLO_button 方法
        self.window.OpYoloButton.clicked.connect(self.toggle_YOLO_button)

        # 连接settingsButton按钮，显示设置按钮
        self.window.settingsYoloButton.clicked.connect(self.toggle_settings)
        self.window.closeYoloSettingsButton.clicked.connect(self.hide_settings)

        # 「手机遥控」按钮：显示地址 / 复制 / 本机打开
        self.window.remotePanelButton.clicked.connect(self._show_remote_dialog)

        # 连接保存按钮
        self.window.saveButton.clicked.connect(self.save_settings)

        # 连接窗口置顶复选框状态改变信号
        self.window.topWindowCheckBox.stateChanged.connect(
            self.update_window_on_top_state)

        # 连接 解锁窗口大小 复选框状态改变信号
        self.window.unlockWindowSizeCheckBox.stateChanged.connect(
            self.update_unlock_window_size)

        # 连接 跳变抑制 复选框改变信号
        self.window.jumpSuppressionCheckBox.stateChanged.connect(self.update_jum_suppression_state)

        # ========== 辅助压枪 / 平滑瞄准（新增功能链路）==========
        # 右侧面板「辅助压枪」主开关 + 齿轮
        self.window.auxiliaryPressureGunCheckBox.stateChanged.connect(self._on_recoil_switch_state_changed)
        self.window.auxiliaryPressureGunToolButton.clicked.connect(self._show_recoil_set_dialog)
        # 右侧面板「平滑瞄准」主开关 + 齿轮
        self.window.smoothAimingCheckBox.stateChanged.connect(self._on_smooth_aim_switch_state_changed)
        self.window.smoothAimingToolButton.clicked.connect(self._show_smooth_aim_set_dialog)
        # =========================================================

        # 连接 resetSizeButton 的点击信号到槽函数
        self.window.resetSizeButton.clicked.connect(self.reset_window_size)

        # 连接模型选择按钮
        self.window.chooseModelButton.clicked.connect(self.choose_model)

        # 连接重启按钮
        self.window.RestartButton.clicked.connect(self.restart_application)

        # 连接 重新加载模型 按钮 change_yolo_model
        self.window.reloadModelButton.clicked.connect(self.change_yolo_model)

        # 连接 detectionTargetComboBox 的信号到槽函数
        self.window.detectionTargetComboBox.currentTextChanged.connect(
            self.on_detection_target_changed)

        # 连接 aimBotCheckBox 的状态变化信号
        self.window.aimBotCheckBox.stateChanged.connect(
            self.on_aimBotCheckBox_state_changed)

        # 连接 sideButtonCheckBox 的状态变化信号
        self.window.sideButtonCheckBox.stateChanged.connect(
            self.on_sideButtonCheckBox_state_changed)

        # 连接 preferLargeTargetCheckBox（优先瞄准大目标）
        self.window.preferLargeTargetCheckBox.stateChanged.connect(
            self.on_preferLargeTarget_state_changed)

        # 连接 mobileModeQComboBox 的信号槽函数(鼠标移动模式)
        self.window.mobileModeQComboBox.currentIndexChanged.connect(
            self.on_mobileMode_changed)

        # 连接 触发方式选择 conboBox
        self.window.triggerMethodComboBox.currentTextChanged.connect(
            self.on_trigger_method_changed)

        # 连接 热键选择 HotkeyPushButton
        self.window.HotkeyPushButton.clicked.connect(
            lambda: self.on_trigger_hotkey_changed(self.window.HotkeyPushButton.text()))

        self.window.announcement.setReadOnly(True)
        # 设置公告内容
        logger.debug("正在获取公告信息...")
        Module.announcement.get_announcement(self)

        '''参数框架切换 代码'''
        # 初始化动画列表和当前框架索引
        self.animations = []
        self.animation_group = QParallelAnimationGroup()
        self.current_frame_index = 1  # 初始显示中间的框架（索引为1）
        # 定义框架列表和索引映射
        self.frames = [
            self.window.advancedSettingsFrame,  # 索引0
            self.window.basicSettingsFrame,  # 索引1
            self.window.softwareInformationFrame  # 索引2
        ]
        # 设置每个框架的初始位置
        for i, frame in enumerate(self.frames):
            frame.move((i - self.current_frame_index)
                       * frame.width(), frame.y())
        # 连接按钮点击事件，并传递对应的目标框架索引
        self.window.advancedSettingsPushButton.clicked.connect(
            lambda: self.move_to_frame(0))
        self.window.basicSettingsPushButton.clicked.connect(
            lambda: self.move_to_frame(1))
        self.window.softwareInformationPushButton.clicked.connect(
            lambda: self.move_to_frame(2))
        # 连接动画组的 finished 信号
        self.animation_group.finished.connect(self.on_animation_finished)

        '''参数选项文字 动画'''
        # 连接按钮点击事件
        self.window.basicSettingsPushButton.clicked.connect(
            lambda: self.on_item_button_clicked("basic"))
        self.window.advancedSettingsPushButton.clicked.connect(
            lambda: self.on_item_button_clicked("advanced"))
        self.window.softwareInformationPushButton.clicked.connect(
            lambda: self.on_item_button_clicked("software"))
        # 保存按钮的默认 y 坐标
        self.button_default_y = 20  # 按钮的默认 y 坐标
        self.button_selected_y = 15  # 被选中按钮的 y 坐标（上移 5 像素）
        # 保存当前选中的按钮类型
        self.current_selected = None
        # 初始化动画列表
        self.item_animations = []
        # 初始化红线位置（假设初始选中 basicSettingsPushButton）
        self.on_item_button_clicked("basic")

        # 设置 YOLO置信度 滑动条
        self.window.confSlider.setMinimum(0)
        self.window.confSlider.setMaximum(100)

        # 连接滑动条信号
        self.window.confSlider.sliderPressed.connect(self.on_slider_pressed)
        self.window.confSlider.sliderMoved.connect(self.on_slider_moved)
        self.window.confSlider.sliderReleased.connect(self.on_slider_released)
        self.window.confSlider.valueChanged.connect(
            self.on_slider_value_changed)

        # 初始化滑动条发送定时器
        self.slider_update_timer = QTimer()
        self.slider_update_timer.setInterval(200)  # 设置200ms的间隔
        self.slider_update_timer.timeout.connect(self.send_update)

        # 帧率上限：直接落盘，重启后采集/推理进程按新值跑
        self.window.maxInferFpsSpin.valueChanged.connect(self._on_max_infer_fps_changed)

        # 初始化滑动条状态变量
        self.is_slider_pressed = False

        # 设置 lockspeedX 滑动条
        self.window.lockSpeedXHorizontalSlider.setMaximum(100)
        self.window.lockSpeedXHorizontalSlider.setMinimum(0)

        # 连接滑动条信号(lockspeedX)
        self.window.lockSpeedXHorizontalSlider.sliderPressed.connect(
            self.on_lockSpeedX_slider_pressed)
        self.window.lockSpeedXHorizontalSlider.sliderMoved.connect(
            self.on_lockSpeedX_slider_moved)
        self.window.lockSpeedXHorizontalSlider.sliderReleased.connect(
            self.on_lockSpeedX_slider_released)
        self.window.lockSpeedXHorizontalSlider.valueChanged.connect(
            self.on_lockSpeedX_slider_value_changed)

        # 初始化滑动条发送定时器(lockspeedX)
        self.slider_update_timer_lockSpeedX = QTimer()
        self.slider_update_timer_lockSpeedX.setInterval(200)  # 设置200ms的间隔
        self.slider_update_timer_lockSpeedX.timeout.connect(
            self.send_lockSpeedX_update)

        # 初始化滑动条状态变量(lockspeedX)
        self.is_slider_pressed_lockSpeedX = False

        # 设置 lockspeedY 滑动条
        self.window.lockSpeedYHorizontalSlider.setMaximum(100)
        self.window.lockSpeedYHorizontalSlider.setMinimum(0)

        # 连接滑动条信号(lockspeedY)
        self.window.lockSpeedYHorizontalSlider.sliderPressed.connect(
            self.on_lockSpeedY_slider_pressed)
        self.window.lockSpeedYHorizontalSlider.sliderMoved.connect(
            self.on_lockSpeedY_slider_moved)
        self.window.lockSpeedYHorizontalSlider.sliderReleased.connect(
            self.on_lockSpeedY_slider_released)
        self.window.lockSpeedYHorizontalSlider.valueChanged.connect(
            self.on_lockSpeedY_slider_value_changed)

        # 初始化滑动条发送定时器(lockspeedY)
        self.slider_update_timer_lockSpeedY = QTimer()
        self.slider_update_timer_lockSpeedY.setInterval(200)  # 设置200ms的间隔
        self.slider_update_timer_lockSpeedY.timeout.connect(
            self.send_lockSpeedY_update)

        # 初始化滑动条状态变量(lockspeedY)
        self.is_slider_pressed_lockSpeedY = False

        # 设置 jumpSuppression 滑动条
        self.window.jumpSuppressionVerticalSlider.setMaximum(50)
        self.window.jumpSuppressionVerticalSlider.setMinimum(0)

        # 连接滑动条信号(jumpSuppression)
        self.window.jumpSuppressionVerticalSlider.sliderPressed.connect(
            self.on_jumpSuppression_slider_pressed)
        self.window.jumpSuppressionVerticalSlider.sliderMoved.connect(
            self.on_jumpSuppression_slider_moved)
        self.window.jumpSuppressionVerticalSlider.sliderReleased.connect(
            self.on_jumpSuppression_slider_released)
        self.window.jumpSuppressionVerticalSlider.valueChanged.connect(
            self.on_jumpSuppression_slider_value_changed)

        # 初始化滑动条发送定时器(jumpSuppression)
        self.slider_update_timer_jumpSuppression = QTimer()
        self.slider_update_timer_jumpSuppression.setInterval(200)  # 设置200ms的间隔
        self.slider_update_timer_jumpSuppression.timeout.connect(
            self.send_jumpSuppression_update)

        # 初始化滑动条状态变量(jumpSuppression)
        self.is_slider_pressed_jumpSuppression = False

        # 初始化 aimRange 滑动条(aim_range)
        self.window.aimRangeHorizontalSlider.setMinimum(0)  # 滑块的实际范围是 0 到 280
        self.window.aimRangeHorizontalSlider.setMaximum(280)

        # 连接滑动条信号(aim_range)
        self.window.aimRangeHorizontalSlider.sliderPressed.connect(
            self.on_aimRange_slider_pressed)
        self.window.aimRangeHorizontalSlider.sliderMoved.connect(
            self.on_aimRange_slider_moved)
        self.window.aimRangeHorizontalSlider.sliderReleased.connect(
            self.on_aimRange_slider_released)
        self.window.aimRangeHorizontalSlider.valueChanged.connect(
            self.on_aimRange_slider_value_changed)

        # 初始化滑动条发送定时器(aim_range)
        self.aimRange_slider_update_timer = QTimer()
        self.aimRange_slider_update_timer.setInterval(200)  # 设置 200ms 的间隔
        self.aimRange_slider_update_timer.timeout.connect(
            self.send_aimRange_update)

        # 初始化滑动条状态变量(aim_range)
        self.is_aimRange_slider_pressed = False

        # 初始化 offset_centery 的定时器和标志位（offset_centery）
        self.offset_centery_slider_update_timer = QTimer()
        self.offset_centery_slider_update_timer.setInterval(200)  # 设置定时器间隔为200ms
        self.offset_centery_slider_update_timer.timeout.connect(self.send_offset_centery_update)
        self.is_offset_centery_slider_pressed = False  # 标志位，表示滑动条是否被按下
        # 初始化 offset_centery 值
        self.offset_centery = 0.0  # 根据需要设置初始值

        # 设置 offset_centeryVerticalSlider 滑动条（offset_centery）
        self.window.offset_centeryVerticalSlider.setMinimum(0)
        self.window.offset_centeryVerticalSlider.setMaximum(100)
        self.window.offset_centeryVerticalSlider.setSingleStep(1)
        self.window.offset_centeryVerticalSlider.setValue(
            self._offset_to_slider(self.offset_centery))  # 初始化滑动条位置（±1 → 0~100）

        # 连接滑动条信号（offset_centery）
        self.window.offset_centeryVerticalSlider.sliderPressed.connect(
            self.on_offset_centery_slider_pressed)
        self.window.offset_centeryVerticalSlider.sliderMoved.connect(
            self.on_offset_centery_slider_moved)
        self.window.offset_centeryVerticalSlider.sliderReleased.connect(
            self.on_offset_centery_slider_released)
        self.window.offset_centeryVerticalSlider.valueChanged.connect(
            self.on_offset_centery_slider_value_changed)

        # 初始化 offset_centerx 的定时器和标志位（offset_centerx）
        self.offset_centerx_slider_update_timer = QTimer()
        self.offset_centerx_slider_update_timer.setInterval(200)  # 设置定时器间隔为200ms
        self.offset_centerx_slider_update_timer.timeout.connect(self.send_offset_centerx_update)
        self.is_offset_centerx_slider_pressed = False  # 标志位，表示滑动条是否被按下
        # 初始化 offset_centerx 值
        self.offset_centerx = 0.0  # 根据需要设置初始值

        # 设置 offset_centerxVerticalSlider 滑动条（offset_centerx）
        self.window.offset_centerxVerticalSlider.setMinimum(0)
        self.window.offset_centerxVerticalSlider.setMaximum(100)
        self.window.offset_centerxVerticalSlider.setSingleStep(1)
        self.window.offset_centerxVerticalSlider.setValue(
            int(self.offset_centerx * 100))  # 初始化滑动条位置

        # 连接滑动条信号（offset_centerx）
        self.window.offset_centerxVerticalSlider.sliderPressed.connect(
            self.on_offset_centerx_slider_pressed)
        self.window.offset_centerxVerticalSlider.sliderMoved.connect(
            self.on_offset_centerx_slider_moved)
        self.window.offset_centerxVerticalSlider.sliderReleased.connect(
            self.on_offset_centerx_slider_released)
        self.window.offset_centerxVerticalSlider.valueChanged.connect(
            self.on_offset_centerx_slider_value_changed)

        # ========== 压枪 Dialog 信号连接（压枪滑块初始化已在 Dialog 创建后立即完成，这里只接 valueChanged + press/released）==========
        self.recoilAssistSetDialog.recoilStrengthSlider.valueChanged.connect(
            self._on_recoil_strength_slider)
        self.recoilAssistSetDialog.jitterSlider.valueChanged.connect(self._on_recoil_jitter_slider)
        self.recoilAssistSetDialog.startDelaySlider.valueChanged.connect(
            self._on_recoil_start_delay_slider)
        self.recoilAssistSetDialog.angleSlider.valueChanged.connect(
            self._on_recoil_angle_slider)
        # 后坐力方案：下拉框选中即套用；保存 / 删除按钮
        self.recoilAssistSetDialog.profileCombo.currentIndexChanged.connect(
            self._on_recoil_profile_selected)
        self.recoilAssistSetDialog.profileSaveButton.clicked.connect(
            self._on_recoil_profile_save)
        self.recoilAssistSetDialog.profileDeleteButton.clicked.connect(
            self._on_recoil_profile_delete)
        self.recoilAssistSetDialog.recoilStrengthSlider.sliderPressed.connect(
            lambda: self._set_recoil_pressed(True))
        self.recoilAssistSetDialog.recoilStrengthSlider.sliderReleased.connect(
            lambda: self._set_recoil_pressed(False))

        # ========== 平滑瞄准 Dialog 信号连接 ==========
        self.smoothAimSetDialog.smoothAlphaSlider.valueChanged.connect(self._on_smooth_alpha_slider)
        self.smoothAimSetDialog.deadzoneSlider.valueChanged.connect(self._on_smooth_deadzone_slider)
        self.smoothAimSetDialog.smoothAlphaSlider.sliderPressed.connect(
            lambda: self._set_smooth_pressed(True))
        self.smoothAimSetDialog.smoothAlphaSlider.sliderReleased.connect(
            lambda: self._set_smooth_pressed(False))
        self.smoothAimSetDialog.deadzoneSlider.sliderPressed.connect(
            lambda: self._set_smooth_pressed(True))
        self.smoothAimSetDialog.deadzoneSlider.sliderReleased.connect(
            lambda: self._set_smooth_pressed(False))
        self.smoothAimSetDialog.lockPowerSlider.valueChanged.connect(
            self._on_lock_power_slider)
        self.smoothAimSetDialog.lockPowerSlider.sliderPressed.connect(
            lambda: self._set_smooth_pressed(True))
        self.smoothAimSetDialog.lockPowerSlider.sliderReleased.connect(
            lambda: self._set_smooth_pressed(False))

        # 初始化遮罩透明度效果
        self.window.overlay_opacity = QGraphicsOpacityEffect(
            self.window.overlay)
        self.window.overlay.setGraphicsEffect(self.window.overlay_opacity)
        self.window.overlay_animation = QPropertyAnimation(
            self.window.overlay_opacity, b"opacity")

        # 初始隐藏设置面板，并将其移动到屏幕左侧外
        self.window.settingsPanel.hide()
        self.window.settingsPanel.move(-self.window.settingsPanel.width(),
                                       self.window.settingsPanel.y())
        self.window.overlay.hide()
        self.window.overlay.setGeometry(
            0, 0, self.window.width(), self.window.height())

        # 初始化 AnimatedStatus，将 TestUI 实例作为窗口参数传递，指定Widget和Label名称
        self.window.status_widget = AnimatedStatus(window=self.window,
                                                   widget_name="statusDisplayWidget",
                                                   label_name="statusDisplayLabel")

        # 初始化视频状态
        self.is_video_running = False
        self.update_button_text()

        # 初始化 视频显示画面更新 定时器
        # 10ms（100Hz）：唯一职责是「排空预览队列拿最新帧」，防止推理进程
        # 往 maxsize=1 的队列 put 时被 UI 拖住。真正的渲染在 update_video_frame
        # 里单独限速到 30FPS（原来 5ms 一跳且每帧全量重绘，UI 线程一直在算图）。
        self.timer = QTimer()
        self.timer.timeout.connect(self.update_video_frame)  # 每次超时调用更新函数
        # 预览渲染限速参数（先于 start 赋值，避免定时器首跳时属性还没建好）
        self._preview_min_interval = 1.0 / 30.0
        self._last_preview_ts = 0.0
        self.timer.start(10)

        # 初始化 帧 计数
        self.fps = 0
        self.frame_count = 0
        self.start_time = time.time()
        self.fps_update_interval = 0.5  # 设置FPS更新间隔（秒）

        # 初始化 YOLO 处理状态
        self.is_yolo_running = False

        # 初始化视频状态
        self.video_running = False

        # 初始化检测目标下拉框（三角洲模型：0身体, 1头, 2队友, 3人机, 4倒地, 5道具）
        self.init_detection_target_combobox()

        # 创建并应用遮罩到 show_video
        self.apply_rounded_mask_to_show_video()

    def init_detection_target_combobox(self):
        """初始化检测目标下拉框，三角洲模型的6个类别+组合选项"""
        # 三角洲模型类别定义：0身体, 1头, 2队友, 3人机, 4倒地, 5道具
        targets = [
            ("0,1  身体+头(推荐)", "0,1"),   # 默认推荐：同时检测身体和头
            ("0  身体",             "0"),
            ("1  头",               "1"),
            ("0,1,3,4  敌人(不含队友)", "0,1,3,4"),
            ("2  队友",             "2"),
            ("3  人机",             "3"),
            ("4  倒地",             "4"),
            ("5  道具",             "5"),
            ("ALL  全部",           "ALL"),
        ]
        self.window.detectionTargetComboBox.blockSignals(True)
        self.window.detectionTargetComboBox.clear()
        for display, value in targets:
            self.window.detectionTargetComboBox.addItem(display, value)
        self.window.detectionTargetComboBox.blockSignals(False)

    def get_target_class_value(self):
        """从检测目标下拉框中获取实际类别值（而非显示文本）"""
        idx = self.window.detectionTargetComboBox.currentIndex()
        if idx >= 0:
            data = self.window.detectionTargetComboBox.itemData(idx)
            if data is not None:
                return str(data)
        # 回退：尝试使用当前文本（兼容旧配置）
        text = self.window.detectionTargetComboBox.currentText()
        if text:
            # 如果显示文本里包含空格，取空格前的部分作为类别值
            return text.split()[0] if " " in text else text
        return "ALL"

    def on_mobileMode_changed(self, selected_mobileMode):
        """
        鼠标移动方式库选择
        当 mobileModeQComboBox 改变时调用。
        :param selected_mobileMode: 鼠标移动模式(0 = win32, 1 = 飞易来, 2 = KmBoxNet)
        """
        # 对照字典
        mobile_mode_dict = {
            0: "win32",
            1: "飞易来",
            2: "KmBoxNet",
            3: "Logitech",
            4: "mouse"
        }

        # 根据 selected_mobileMode 获取对应的鼠标移动方式
        selected_mode_name = mobile_mode_dict.get(selected_mobileMode, "未知模式")
        logger.debug(f"选择的鼠标移动方式: {selected_mode_name}")

        # 发送鼠标移动方式切换的信号
        self.mouseMoveProssesSignal_queue.put(("mouseMoveMode", selected_mode_name))
        self.accessibilityProcessSignal_queue.put(("mouseMoveMode", selected_mode_name))

    def on_trigger_method_changed(self, selected_method):
        """
        当 triggerMethodComboBox 的选中值发生变化时调用
        """
        # 选项到触发模式的映射
        method_to_mode = method_mode

        # 获取对应的触发模式
        trigger_mode = method_to_mode.get(
            selected_method, "press")  # 默认值为 "press"

        # 向队列发送触发模式更新信号
        self.mouseMoveProssesSignal_queue.put(
            ("trigger_mode_change", trigger_mode))
        logger.debug(f"触发模式切换为: {trigger_mode}")

    def on_trigger_hotkey_changed(self, text):
        """当 LableButton 被点击时调用"""

        # 获取键代码
        lockKey = keyboard.get_keyboard_event(text)
        lockKey_name = keyboard.get_key_name_vk(lockKey)
        if lockKey != "UNKNOWN":
            # 更新鼠标相关的按键
            self.lockKey = lockKey
            self.window.HotkeyPushButton.setText(lockKey_name)
            # 发送信息到 mouseMoveProssesSignal_queue
            self.mouseMoveProssesSignal_queue.put(("lock_key_change", lockKey))
            logger.debug(f"触发按键已更改为: {lockKey_name} (代码: {lockKey})")

    def on_sideButtonCheckBox_state_changed(self, state):
        # Qt 的 stateChanged: 0=未选 1=半选 2=选中。两态复选框统一用 state != 0 判断
        is_checked = (state != 0)

        # 同步到内存变量（否则 save / 重新同步时会用旧值把它覆盖掉）
        self.mouse_Side_Button_Witch = is_checked
        self.mouseMoveProssesSignal_queue.put(
            ("mouse_Side_Button_Witch_change", is_checked))
        # 这个开关很关键，立即落盘，避免重启后又回到默认值
        Config.update("mouse_Side_Button_Witch", is_checked)
        logger.info(f"鼠标侧键瞄准 → {'开' if is_checked else '关'}")

    def on_preferLargeTarget_state_changed(self, state):
        """基础设置里的「优先瞄准大目标」开关。

        开启后，瞄准目标改为「瞄准范围内检测框最大的那个」
        （同一画面里框越大＝敌人离你越近），关闭则仍是「离准星最近」。
        判定发生在推理进程里，所以要经 YoloSignal_queue 下发。
        """
        is_checked = (state != 0)
        self.prefer_large_target = is_checked
        try:
            self.YoloSignal_queue.put(("prefer_large_target", is_checked))
        except Exception as e:
            logger.warning(f"下发 prefer_large_target 失败: {e}")
        Config.update("prefer_large_target", is_checked)
        logger.info(f"优先瞄准大目标 → {'开' if is_checked else '关'}")

    def on_aimBotCheckBox_state_changed(self, state):
        """处理 aimBotCheckBox 状态变化的槽函数。"""
        is_checked = (state != 0)

        # 同步内存变量 + 立即落盘：以前这里只推队列，
        # 结果重启后总开关又变回配置里的旧值，表现为「自瞄总是不触发」
        self.aimbot_switch = is_checked
        self._aimbot_enabled = is_checked
        self.mouseMoveProssesSignal_queue.put(
            ("aimbot_switch_change", is_checked))
        Config.update("aimBot", is_checked)
        logger.info(f"自瞄总开关 → {'开' if is_checked else '关'}")
        self._refresh_preview_badge()

    def on_detection_target_changed(self, _selected_class):
        """
        当 detectionTargetComboBox 的选项改变时调用。
        """
        selected_class = self.get_target_class_value()
        logger.debug(f"选择的检测类别: {selected_class}")
        self.information_output_queue.put(
            ("UI_process_log", f"选择的检测类别: {selected_class}"))

        # 发送类别更改信号到 YOLO 处理进程
        self.YoloSignal_queue.put(("change_class", selected_class))

    """瞄准偏移X滑动条"""

    def on_offset_centerx_slider_value_changed(self, value):
        """当滑动条的值改变时调用"""
        value = 1 - (value / 50.0)  # 将滑动条值从 0-100 映射到 1 到 -1
        self.window.offset_centerxNumber.display(f"{value:.2f}")  # 更新显示，保留两位小数
        self.offset_centerx = value  # 更新 offset_centerx 值
        # 如果定时器未启动，启动定时器
        if not self.offset_centerx_slider_update_timer.isActive():
            self.offset_centerx_slider_update_timer.start()

    def on_offset_centerx_slider_pressed(self):
        """当用户开始拖动滑动条时调用"""
        self.is_offset_centerx_slider_pressed = True
        self.offset_centerx_slider_update_timer.start()  # 开始定时器

    def on_offset_centerx_slider_moved(self, value):
        """当滑动条被拖动时调用"""
        value = 1 - (value / 50.0)  # 将滑动条值从 0-100 映射到 1 到 -1
        self.window.offset_centerxNumber.display(f"{value:.2f}")  # 实时更新显示
        self.offset_centerx = value  # 更新 offset_centerx 值

    def on_offset_centerx_slider_released(self):
        """当用户释放滑动条时调用"""
        self.is_offset_centerx_slider_pressed = False
        # 定时器将在发送最后一次值后停止

    def send_offset_centerx_update(self):
        """每200ms发送一次最新的 offset_centerx 值"""
        self.mouseMoveProssesSignal_queue.put(
            ("offset_centerx_change", self.offset_centerx))
        logger.debug(f"定时发送 offset_centerx 更新信号: {self.offset_centerx}")
        if not self.is_offset_centerx_slider_pressed:
            # 用户已停止拖动滑动条，停止定时器
            self.offset_centerx_slider_update_timer.stop()

    """瞄准偏移Y滑动条"""

    @staticmethod
    def _slider_to_offset(value: int) -> float:
        """滑块 0~100 → 偏移 -1.00 ~ +1.00（50 对应 0）

        负偏移表示瞄点落在目标框中心「下侧」：高后座力武器开枪时枪口上跳，
        先把准星压到偏下位置，开火后正好回到身体，比只往上偏更好用。
        """
        return round((float(value) - 50.0) / 50.0, 2)

    @staticmethod
    def _offset_to_slider(offset: float) -> int:
        """偏移 -1.00 ~ +1.00 → 滑块 0~100（与 _slider_to_offset 互逆）"""
        try:
            return int(round((float(offset) + 1.0) * 50.0))
        except Exception:
            return 50

    def on_offset_centery_slider_value_changed(self, value):
        """当滑动条的值改变时调用"""
        value = self._slider_to_offset(value)
        self.window.offset_centeryNumber.display(f"{value:.2f}")  # 更新显示，保留两位小数
        self.offset_centery = value  # 更新 offset_centery 值

        # 如果定时器未启动，启动定时器
        if not self.offset_centery_slider_update_timer.isActive():
            self.offset_centery_slider_update_timer.start()

    def on_offset_centery_slider_pressed(self):
        """当用户开始拖动滑动条时调用"""
        self.is_offset_centery_slider_pressed = True
        self.offset_centery_slider_update_timer.start()  # 开始定时器

    def on_offset_centery_slider_moved(self, value):
        """当滑动条被拖动时调用"""
        value = self._slider_to_offset(value)
        self.window.offset_centeryNumber.display(f"{value:.2f}")  # 实时更新显示
        self.offset_centery = value  # 更新 offset_centery 值

    def on_offset_centery_slider_released(self):
        """当用户释放滑动条时调用"""
        self.is_offset_centery_slider_pressed = False
        # 定时器将在发送最后一次值后停止

    def send_offset_centery_update(self):
        """每200ms发送一次最新的 offset_centery 值"""
        self.mouseMoveProssesSignal_queue.put(
            ("offset_centery_change", self.offset_centery))
        logger.debug(f"定时发送 offset_centery 更新信号: {self.offset_centery}")
        if not self.is_offset_centery_slider_pressed:
            # 用户已停止拖动滑动条，停止定时器
            self.offset_centery_slider_update_timer.stop()

    '''瞄准范围 滑动条'''

    def on_aimRange_slider_value_changed(self, value):
        """当 aimRange 滑动条的值改变时调用"""
        # 将滑块的值映射到 20-300 范围
        mapped_value = value
        self.window.aimRangeLcdNumber.display(mapped_value)
        self.aim_range = mapped_value  # 更新 aimRange 值
        # 如果定时器未启动，启动定时器
        if not self.aimRange_slider_update_timer.isActive():
            self.aimRange_slider_update_timer.start()

    def on_aimRange_slider_pressed(self):
        """当用户开始拖动 aimRange 滑动条时调用"""
        self.is_aimRange_slider_pressed = True
        self.aimRange_slider_update_timer.start()  # 开始定时器

    def on_aimRange_slider_moved(self, value):
        """当 aimRange 滑动条被拖动时调用"""
        # 将滑块的值映射到 20-300 范围
        mapped_value = 20 + value
        self.window.aimRangeLcdNumber.display(mapped_value)
        self.aim_range = mapped_value  # 更新 aimRange 值

    def on_aimRange_slider_released(self):
        """当用户释放 aimRange 滑动条时调用"""
        self.is_aimRange_slider_pressed = False
        # 定时器将在发送最后一次值后停止

    def send_aimRange_update(self):
        """每 200ms 发送一次最新的 aimRange 值"""
        self.mouseMoveProssesSignal_queue.put(
            ("aim_range_change", self.aim_range))
        self.YoloSignal_queue.put(("aim_range_change", self.aim_range))
        logger.debug(f"定时发送 aimRange 更新信号: {self.aim_range}")
        if not self.is_aimRange_slider_pressed:
            # 用户已停止拖动滑动条，停止定时器
            self.aimRange_slider_update_timer.stop()

    '''lockSpeed_x 滑动条'''

    def on_lockSpeedX_slider_value_changed(self, value):
        """当 lockSpeed_x 滑动条的值改变时调用"""
        value = value / 10  # 将值缩放到 [0, 10] 范围
        self.window.lockSpeedXLcdNumber.display(
            f"{value:.1f}")  # 在 LCD 上显示一位小数的值
        self.lock_speed_x = value  # 更新锁定速度
        # 如果定时器未启动，启动定时器
        if not self.slider_update_timer_lockSpeedX.isActive():
            self.slider_update_timer_lockSpeedX.start()

    def on_lockSpeedX_slider_pressed(self):
        """当用户开始拖动 lockSpeed_x 滑动条时调用"""
        self.is_slider_pressed_lockSpeedX = True
        self.slider_update_timer_lockSpeedX.start()  # 开始定时器

    def on_lockSpeedX_slider_moved(self, value):
        """当 lockSpeed 滑动条被拖动时调用"""
        value = value / 10  # 将值缩放到 [0, 10] 范围
        self.window.lockSpeedXLcdNumber.display(
            f"滑动条的值: {value:.1f}")  # 在 LCD 上显示实时的值
        self.lock_speed_x = value  # 更新锁定速度

    def on_lockSpeedX_slider_released(self):
        """当用户释放 lockSpeed 滑动条时调用"""
        self.is_slider_pressed_lockSpeedX = False
        # 定时器将在发送最后一次值后停止
        self.send_lockSpeedX_update()

    def send_lockSpeedX_update(self):
        """每200ms发送一次最新的 lockSpeed 值"""
        self.mouseMoveProssesSignal_queue.put(
            ("aim_speed_x_change", self.lock_speed_x))  # 发送锁定速度到队列
        logger.debug(f"定时发送锁定速度更新信号: {self.lock_speed_x}")
        if not self.is_slider_pressed_lockSpeedX:
            # 用户已停止拖动滑动条，停止定时器
            self.slider_update_timer_lockSpeedX.stop()

    '''lockSpeed_y 滑动条'''

    def on_lockSpeedY_slider_value_changed(self, value):
        """当 lockSpeed_y 滑动条的值改变时调用"""
        value = value / 10  # 将值缩放到 [0, 10] 范围
        self.window.lockSpeedYLcdNumber.display(
            f"{value:.1f}")  # 在 LCD 上显示一位小数的值
        self.lock_speed_y = value  # 更新锁定速度
        # 如果定时器未启动，启动定时器
        if not self.slider_update_timer_lockSpeedY.isActive():
            self.slider_update_timer_lockSpeedY.start()

    def on_lockSpeedY_slider_pressed(self):
        """当用户开始拖动 lockSpeed_y 滑动条时调用"""
        self.is_slider_pressed_lockSpeedY = True
        self.slider_update_timer_lockSpeedY.start()  # 开始定时器

    def on_lockSpeedY_slider_moved(self, value):
        """当 lockSpeed 滑动条被拖动时调用"""
        value = value / 10  # 将值缩放到 [0, 10] 范围
        self.window.lockSpeedYLcdNumber.display(
            f"滑动条的值: {value:.1f}")  # 在 LCD 上显示实时的值
        self.lock_speed_y = value  # 更新锁定速度

    def on_lockSpeedY_slider_released(self):
        """当用户释放 lockSpeed 滑动条时调用"""
        self.is_slider_pressed_lockSpeedY = False
        # 定时器将在发送最后一次值后停止
        self.send_lockSpeedY_update()

    def send_lockSpeedY_update(self):
        """每200ms发送一次最新的 lockSpeed 值"""
        self.mouseMoveProssesSignal_queue.put(
            ("aim_speed_y_change", self.lock_speed_y))  # 发送锁定速度到队列
        logger.debug(f"定时发送锁定速度更新信号: {self.lock_speed_y}")
        if not self.is_slider_pressed_lockSpeedY:
            # 用户已停止拖动滑动条，停止定时器
            self.slider_update_timer_lockSpeedY.stop()

    '''jumpSuppression 滑动条'''

    def on_jumpSuppression_slider_value_changed(self, value):
        """当 jumpSuppression 滑动条的值改变时调用"""
        self.window.jumpSuppressionNumber.display(
            f"{value}")  # 在 LCD 上显示一位小数的值
        self.jump_suppression_fluctuation_range = value  # 更新锁定速度
        # 如果定时器未启动，启动定时器
        if not self.slider_update_timer_jumpSuppression.isActive():
            self.slider_update_timer_jumpSuppression.start()

    def on_jumpSuppression_slider_pressed(self):
        """当用户开始拖动 jumpSuppression 滑动条时调用"""
        self.is_slider_pressed_jumpSuppression = True
        self.slider_update_timer_jumpSuppression.start()  # 开始定时器

    def on_jumpSuppression_slider_moved(self, value):
        """当 jumpSuppression 滑动条被拖动时调用"""
        self.window.jumpSuppressionNumber.display(
            f"滑动条的值: {value}")  # 在 LCD 上显示实时的值
        self.jump_suppression_fluctuation_range = value  # 更新锁定速度

    def on_jumpSuppression_slider_released(self):
        """当用户释放 jumpSuppression 滑动条时调用"""
        self.is_slider_pressed_jumpSuppression = False
        # 定时器将在发送最后一次值后停止
        self.send_jumpSuppression_update()

    def send_jumpSuppression_update(self):
        """每200ms发送一次最新的 jumpSuppression 值"""
        self.mouseMoveProssesSignal_queue.put(
            ("jump_suppression_fluctuation_range", self.jump_suppression_fluctuation_range))  # 发送锁定速度到队列
        logger.debug(f"定时发送跳变误差更新信号: {self.jump_suppression_fluctuation_range}")
        if not self.is_slider_pressed_jumpSuppression:
            # 用户已停止拖动滑动条，停止定时器
            self.slider_update_timer_jumpSuppression.stop()

    '''置信度滑动条'''

    def on_slider_value_changed(self, value):
        """当滑动条的值改变时调用"""
        value = value / 100
        self.window.confNumber.display(f"{value:.2f}")
        self.yolo_confidence = value  # 更新置信度值

        # 如果定时器未启动，启动定时器
        if not self.slider_update_timer.isActive():
            self.slider_update_timer.start()

    def on_slider_pressed(self):
        """当用户开始拖动滑动条时调用"""
        self.is_slider_pressed = True
        self.slider_update_timer.start()  # 开始定时器

    def on_slider_moved(self, value):
        """当滑动条被拖动时调用"""
        value = value / 100
        self.window.confNumber.display(f"滑动条的值: {value:.2f}")
        self.yolo_confidence = value  # 更新置信度值

    def on_slider_released(self):
        """当用户释放滑动条时调用"""
        self.is_slider_pressed = False
        # 定时器将在发送最后一次值后停止

    def send_update(self):
        """每200ms发送一次最新的置信度值"""
        self.YoloSignal_queue.put(("change_conf", self.yolo_confidence))
        logger.debug(f"定时发送 YOLO 置信度更新信号: {self.yolo_confidence}")

        if not self.is_slider_pressed:
            # 用户已停止拖动滑动条，停止定时器
            self.slider_update_timer.stop()

    def restart_application(self):
        """重启当前应用程序。"""
        # 显示警告对话框
        reply = QMessageBox.warning(
            self.window,
            "确认重启",
            "软件即将重启，未保存的参数将丢失，是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            # 用户选择了“是”，执行重启
            # 首先，清理资源并停止子进程
            self.clean_up()
            # 注意：这里原来用 os.execl(python, python, *sys.argv) 重启。
            # Windows 下 os.exe* 在「解释器路径含中文」时会把参数丢掉，
            # 结果只起了一个空的 Python 交互环境（屏幕上只剩 >>> 提示符），
            # 界面再也回不来。改成显式起子进程，再结束自己。
            python = sys.executable
            args = [python] + list(sys.argv)
            try:
                subprocess.Popen(args, cwd=os.getcwd())
            finally:
                os._exit(0)

    def clean_up(self):
        """终止子进程并清理资源。"""
        # 终止进程
        if hasattr(self, 'process_signal_processing'):
            self.process_signal_processing.terminate()
            self.process_signal_processing.join()
        if hasattr(self, 'process_video_signal'):
            self.process_video_signal.terminate()
            self.process_video_signal.join()
        if hasattr(self, 'process_videoprocessing'):
            self.process_videoprocessing.terminate()
            self.process_videoprocessing.join()
        # 关闭共享内存
        if hasattr(self, 'shm_video'):
            self.shm_video.close()
            self.shm_video.unlink()
        # 关闭应用程序
        self.app.quit()

    def req_config(self):
        """单进程推理模式 手动请求推理参数(补丁)"""
        # 获取当前 detectionTargetComboBox 的选项
        current_target_class = self.get_target_class_value()
        self.YoloSignal_queue.put(
            ("change_class", current_target_class))  # 检测目标
        self.YoloSignal_queue.put(("change_conf", self.yolo_confidence))  # 置信度
        self.YoloSignal_queue.put(("aim_range_change", self.aim_range))  # 瞄准范围

    def load_settings(self):
        """加载配置文件 settings.json"""
        try:
            self._extracted_from_load_settings_4()
        except Exception as e:
            logger.warn("配置文件读取失败:", e)
            self.information_output_queue.put(
                ("UI_process_log", f"配置文件读取失败: {e}"))
            self.ProcessMode = "single_process"  # 设置默认值

    # TODO Rename this here and in `load_settings`
    def _extracted_from_load_settings_4(self):
        logger.info("配置文件读取成功")
        self.information_output_queue.put(("UI_process_log", "配置文件读取成功"))

        '''读取参数'''
        # 获取 "ProcessMode" 的状态
        self.ProcessMode = Config.get("ProcessMode", "single_process")
        logger.debug("ProcessMode状态:", self.ProcessMode)
        self.allow_network = Config.get("allow_network", False)
        logger.debug("是否允许联网:", self.allow_network)
        self.information_output_queue.put(
            ("UI_process_log", f"ProcessMode状态: {self.ProcessMode}"))
        # 获取 "window_always_on_top" 的状态
        self.window_always_on_top = Config.get(
            "window_always_on_top", False)
        logger.debug("窗口置顶状态:", self.window_always_on_top)
        # 获取 "model_file" 模型文件的路径
        _raw_model_file = Config.get("model_file", "yolov8n.pt")
        # 配置里可能是别的机器上的绝对路径，这里解析成当前机器真实存在的文件
        self.model_file = _resolve_model_path(_raw_model_file)
        # 只有当「解析结果折算成相对路径」和配置里写的不一致时，才说明配置需要修正。
        # 配置本来就是 new/xxx.onnx 这种相对路径时，不该每次启动都刷一条日志。
        _rel = _project_relative(self.model_file)
        if _rel and str(_rel) != str(_raw_model_file).replace("\\", "/"):
            logger.info(f"模型路径已自动修正: {_raw_model_file} -> {_rel}")
            Config.update("model_file", _rel)
        logger.debug(f"读取模型文件路径: {self.model_file}")
        # 获取 YOLO 置信度设置
        yolo_confidence = Config.get('confidence', 0.5)  # 默认值为0.5
        self.yolo_confidence = yolo_confidence
        self.window.confSlider.setValue(
            int(yolo_confidence * 100))  # 将置信度转换为滑动条值
        logger.debug(f"读取保存的YOLO置信度: {yolo_confidence}")
        # 获取 瞄准速度x
        aim_speed_x = Config.get('aim_speed_x', 0.5)
        self.aim_speed_x = aim_speed_x
        self.window.lockSpeedXHorizontalSlider.setValue(int(aim_speed_x * 10))
        logger.debug(f"读取保存的瞄准速度X: {aim_speed_x}")
        # 获取 瞄准速度y
        aim_speed_y = Config.get('aim_speed_y', 0.5)
        self.aim_speed_y = aim_speed_y
        self.window.lockSpeedYHorizontalSlider.setValue(int(aim_speed_y * 10))
        logger.debug(f"读取保存的瞄准速度Y: {aim_speed_y}")
        # 获取 瞄准范围
        aim_range = Config.get('aim_range', 100)
        self.aim_range = aim_range
        self.window.aimRangeHorizontalSlider.setValue(int(aim_range))
        logger.debug(f"读取保存的瞄准范围: {aim_range}")
        # 获取 Aimbot 开启状态
        aimbot_switch = Config.get("aimBot", False)
        self.aimbot_switch = aimbot_switch
        self._aimbot_enabled = bool(aimbot_switch)
        try:
            self.window.aimBotCheckBox.blockSignals(True)
            self.window.aimBotCheckBox.setChecked(aimbot_switch)
        finally:
            self.window.aimBotCheckBox.blockSignals(False)
        logger.debug(f"读取自瞄状态: {aimbot_switch}")
        # 获取 侧键瞄准 开启状态
        mouse_Side_Button_Witch = Config.get(
            "mouse_Side_Button_Witch", False)
        self.mouse_Side_Button_Witch = mouse_Side_Button_Witch
        try:
            self.window.sideButtonCheckBox.blockSignals(True)
            self.window.sideButtonCheckBox.setChecked(mouse_Side_Button_Witch)
        finally:
            self.window.sideButtonCheckBox.blockSignals(False)
        logger.debug(f"读取侧键瞄准开启状态: {mouse_Side_Button_Witch}")
        # 获取 优先瞄准大目标 状态
        prefer_large_target = Config.get("prefer_large_target", False)
        self.prefer_large_target = bool(prefer_large_target)
        try:
            self.window.preferLargeTargetCheckBox.blockSignals(True)
            self.window.preferLargeTargetCheckBox.setChecked(self.prefer_large_target)
        finally:
            self.window.preferLargeTargetCheckBox.blockSignals(False)
        logger.debug(f"读取优先瞄准大目标: {self.prefer_large_target}")
        # 获取 detectionTargetComboBox 的值
        target_class = Config.get('target_class', "0,1")
        self.target_class = target_class
        logger.debug(f"读取保存的检测类别: {target_class}")
        # 根据保存的类别值找到下拉框中匹配的索引（匹配 itemData）
        found_idx = -1
        for i in range(self.window.detectionTargetComboBox.count()):
            data = self.window.detectionTargetComboBox.itemData(i)
            if data is not None and str(data) == str(target_class):
                found_idx = i
                break
        if found_idx >= 0:
            self.window.detectionTargetComboBox.setCurrentIndex(found_idx)
        else:
            # 兼容旧配置：找不到完全匹配时，按文本空格前部分匹配
            matched = False
            for i in range(self.window.detectionTargetComboBox.count()):
                text = self.window.detectionTargetComboBox.itemText(i)
                if text and text.split()[0] == str(target_class).split()[0]:
                    self.window.detectionTargetComboBox.setCurrentIndex(i)
                    matched = True
                    break
            if not matched:
                # 最终回退：默认选中第一项（身体+头推荐）
                self.window.detectionTargetComboBox.setCurrentIndex(0)
        # 获取 Y轴偏移 值
        offset_centery = Config.get('offset_centery', 0.3)
        logger.debug(f"读取保存的Y轴偏移: {offset_centery}")
        self.offset_centery = offset_centery
        self.window.offset_centeryVerticalSlider.setValue(
            self._offset_to_slider(offset_centery))
        # 获取 Y轴偏移 值
        offset_centerx = Config.get('offset_centerx', 0)
        logger.debug(f"读取保存的X轴偏移: {offset_centerx}")
        self.offset_centerx = offset_centerx
        # 映射公式：slider_value = (1 - offset_centerx) * 50
        slider_value = int((1 - offset_centerx) * 50)
        self.window.offset_centerxVerticalSlider.setValue(slider_value)
        # 获取 触发热键代码 值（默认鼠标侧键 X1=后退键，右键留给游戏开镜）
        lockKey = Config.get('lockKey', "VK_XBUTTON1")
        logger.debug(f"读取保存的触发热键: {lockKey}")
        self.window.HotkeyPushButton.setText(lockKey)
        key_code = keyboard.get_key_code_vk(lockKey)
        # 兼容：1) 名称查不到返回 UNKNOWN；2) 配置里存的是 "0x02" 这种 hex 字符串
        if key_code in (None, "UNKNOWN"):
            try:
                if isinstance(lockKey, str) and lockKey.lower().startswith("0x"):
                    key_code = int(lockKey, 16)
                elif isinstance(lockKey, int):
                    key_code = lockKey
                else:
                    raise ValueError
            except Exception:
                key_code = 0x05  # 最后回退：鼠标侧键 X1（后退键）
                logger.warning(f"触发热键 '{lockKey}' 无法解析，回退为默认 VK_XBUTTON1(0x05)")
        logger.debug(f"加载触发热键代码: {key_code}")
        self.lock_key_code = key_code
        # 获取 触发方式
        triggerType = (Config.get('triggerType', "按下"))
        logger.debug(f"读取保存的触发方式: {triggerType}")
        self.window.triggerMethodComboBox.setCurrentText(triggerType)
        # 显式下发 trigger_mode（否则当 triggerType 默认值刚好等于 UI 默认时不会发信号，子进程一直用 press）
        _tmode = method_mode.get(triggerType, "press")
        self.trigger_mode = _tmode
        logger.debug(f"已加载触发模式: {_tmode}")
        # 获取 游戏内X轴360度视角像素
        screen_pixels_for_360_degrees = Config.get(
            'screen_pixels_for_360_degrees', 1800)
        logger.debug(f"读取游戏内一周像素: {screen_pixels_for_360_degrees}")
        self.screen_pixels_for_360_degrees = screen_pixels_for_360_degrees
        # 获取 游戏内Y轴180度视角像素
        screen_height_pixels = Config.get('screen_height_pixels', 900)
        logger.debug(f"读取游戏内一周像素: {screen_height_pixels}")
        self.screen_height_pixels = screen_height_pixels
        # 获取 近点瞄准速率倍率
        near_speed_multiplier = Config.get('near_speed_multiplier', 2)
        logger.debug(f"读取近点瞄准速率倍率: {near_speed_multiplier}")
        self.near_speed_multiplier = near_speed_multiplier
        # 获取 瞄准减速区域
        slow_zone_radius = Config.get("slow_zone_radius", 10)
        logger.debug(f"读取瞄准减速区域: {slow_zone_radius}")
        self.slow_zone_radius = slow_zone_radius
        # 获取 跳变抑制开关
        jump_suppression_switch = Config.get("jump_suppression_switch", False)
        self.jump_suppression_switch = jump_suppression_switch
        logger.debug(f"跳变抑制开关: {jump_suppression_switch}")
        try:
            self.window.jumpSuppressionCheckBox.blockSignals(True)
            self.window.jumpSuppressionCheckBox.setChecked(jump_suppression_switch)
        finally:
            self.window.jumpSuppressionCheckBox.blockSignals(False)
        # 获取 跳变抑制误差
        jump_suppression_fluctuation_range = Config.get("jump_suppression_fluctuation_range", 10)
        logger.debug(f"跳变抑制误差: {jump_suppression_fluctuation_range}")
        self.window.jumpSuppressionVerticalSlider.setValue(jump_suppression_fluctuation_range)
        self.jump_suppression_fluctuation_range = jump_suppression_fluctuation_range
        # ---------- 压枪 / 平滑瞄准 新字段加载 ----------
        recoil_assist_switch = Config.get("recoil_assist_switch", False)
        self.recoil_assist_switch = recoil_assist_switch
        self._recoil_enabled = bool(recoil_assist_switch)
        try:
            self.window.auxiliaryPressureGunCheckBox.blockSignals(True)
            self.window.auxiliaryPressureGunCheckBox.setChecked(recoil_assist_switch)
        finally:
            self.window.auxiliaryPressureGunCheckBox.blockSignals(False)
        self.recoil_strength = float(Config.get("recoil_strength_per_100ms", 2.0))
        try:
            self.recoilAssistSetDialog.recoilStrengthSlider.blockSignals(True)
            self.recoilAssistSetDialog.recoilStrengthSlider.setValue(
                int(self.recoil_strength / 30.0 * 120))
        finally:
            self.recoilAssistSetDialog.recoilStrengthSlider.blockSignals(False)
        self.recoilAssistSetDialog.recoilStrengthNumber.display(self.recoil_strength)
        self.recoil_jitter = int(Config.get("recoil_jitter_px", 2))
        try:
            self.recoilAssistSetDialog.jitterSlider.blockSignals(True)
            self.recoilAssistSetDialog.jitterSlider.setValue(self.recoil_jitter)
        finally:
            self.recoilAssistSetDialog.jitterSlider.blockSignals(False)
        self.recoilAssistSetDialog.jitterNumber.display(self.recoil_jitter)
        self.recoil_start_delay = int(Config.get("recoil_start_delay_ms", 40))
        try:
            self.recoilAssistSetDialog.startDelaySlider.blockSignals(True)
            self.recoilAssistSetDialog.startDelaySlider.setValue(self.recoil_start_delay)
        finally:
            self.recoilAssistSetDialog.startDelaySlider.blockSignals(False)
        self.recoilAssistSetDialog.startDelayNumber.display(self.recoil_start_delay)
        self.recoil_angle = int(Config.get("recoil_angle_deg", 0))
        try:
            self.recoilAssistSetDialog.angleSlider.blockSignals(True)
            self.recoilAssistSetDialog.angleSlider.setValue(int(self.recoil_angle))
        finally:
            self.recoilAssistSetDialog.angleSlider.blockSignals(False)
        self.recoilAssistSetDialog.angleNumber.display(int(self.recoil_angle))
        smooth_aim_switch = Config.get("smooth_aim_switch", True)
        self.smooth_aim_switch = smooth_aim_switch
        try:
            self.window.smoothAimingCheckBox.blockSignals(True)
            self.window.smoothAimingCheckBox.setChecked(smooth_aim_switch)
        finally:
            self.window.smoothAimingCheckBox.blockSignals(False)
        self.smooth_alpha = float(Config.get("smooth_aim_alpha", 0.28))
        try:
            self.smoothAimSetDialog.smoothAlphaSlider.blockSignals(True)
            self.smoothAimSetDialog.smoothAlphaSlider.setValue(int(self.smooth_alpha * 100))
        finally:
            self.smoothAimSetDialog.smoothAlphaSlider.blockSignals(False)
        self.smoothAimSetDialog.smoothAlphaNumber.display(self.smooth_alpha)
        self.smooth_deadzone = int(Config.get("smooth_aim_deadzone_px", 2))
        try:
            self.smoothAimSetDialog.deadzoneSlider.blockSignals(True)
            self.smoothAimSetDialog.deadzoneSlider.setValue(self.smooth_deadzone)
        finally:
            self.smoothAimSetDialog.deadzoneSlider.blockSignals(False)
        self.smoothAimSetDialog.deadzoneNumber.display(self.smooth_deadzone)
        self.lock_power = _clamp_lock_power(
            float(Config.get("aim_lock_power", _AIM_LOCK_POWER_DEFAULT)))
        try:
            self.smoothAimSetDialog.lockPowerSlider.blockSignals(True)
            self.smoothAimSetDialog.lockPowerSlider.setValue(int(self.lock_power * 100))
        finally:
            self.smoothAimSetDialog.lockPowerSlider.blockSignals(False)
        self.smoothAimSetDialog.lockPowerNumber.display(f"{self.lock_power:.1f}")

    def sync_initial_params_to_subprocesses(self):
        """
        所有子进程 start() 之后统一同步初始参数。
        禁止在 load_settings 阶段直接向子进程 Queue put —— 否则 multiprocessing.Queue
        在无消费者时会被 Pipe Buffer 或 maxsize 限制阻塞（尤其 accessibilityProcessSignal_queue
        的 maxsize=1，连发 2 条就会永久阻塞，导致 load_settings 返回不了、self.show() 不执行）。
        """
        # --- 发给 YOLO / 视频处理 ---
        self.YoloSignal_queue.put(("change_class", self.target_class))
        # 目标选择策略：优先瞄准大目标（框最大＝最近）
        self.YoloSignal_queue.put(
            ("prefer_large_target", bool(getattr(self, "prefer_large_target", False))))
        # --- 发给鼠标移动进程 ---
        _mm = self.mouseMoveProssesSignal_queue
        _mm.put(("aimbot_switch_change", self.aimbot_switch))
        _mm.put(("mouse_Side_Button_Witch_change", self.mouse_Side_Button_Witch))
        _mm.put(("lock_key_change", self.lock_key_code))
        _mm.put(("trigger_mode_change", self.trigger_mode))
        _mm.put(("screen_pixels_for_360_degrees", self.screen_pixels_for_360_degrees))
        _mm.put(("screen_height_pixels", self.screen_height_pixels))
        _mm.put(("near_speed_multiplier", self.near_speed_multiplier))
        _mm.put(("slow_zone_radius", self.slow_zone_radius))
        _mm.put(("jump_detection_switch", self.jump_suppression_switch))
        _mm.put(("jump_suppression_fluctuation_range", self.jump_suppression_fluctuation_range))
        _mm.put(("recoil_assist_switch", self.recoil_assist_switch))
        _mm.put(("recoil_strength", self.recoil_strength))
        _mm.put(("recoil_jitter_px", self.recoil_jitter))
        _mm.put(("recoil_start_delay_ms", self.recoil_start_delay))
        _mm.put(("recoil_angle", self.recoil_angle))
        _mm.put(("smooth_aim_switch", self.smooth_aim_switch))
        _mm.put(("smooth_aim_alpha", self.smooth_alpha))
        _mm.put(("smooth_aim_deadzone_px", self.smooth_deadzone))
        _mm.put(("aim_lock_power", self.lock_power))

    def _save_on_exit(self):
        """退出前保存（aboutToQuit 回调）。

        滑块的值只存在于内存（value_changed 只往鼠标进程发信号），
        不在这里统一落盘的话，用户调完直接关程序，下次启动还是旧值。
        """
        try:
            self.save_settings()
            logger.info("退出前已保存当前设置")
        except Exception as e:
            logger.warning(f"退出前保存设置失败: {e}")

        # 退出兜底：如果刚好在自动扳机的「按下→抬起」之间退出，
        # 左键会留在按下状态，游戏里就是「开枪停不下来」。
        # 这里无条件补一次抬起，代价是一次无害的 mouse_event。
        try:
            from Module import control as _ctrl
            _mm = self.window.mobileModeQComboBox.currentText() \
                if hasattr(self.window, "mobileModeQComboBox") else "win32"
            _ctrl.release_left(_mm or "win32")
            logger.info(f"退出前已松开鼠标左键（模式 {_mm}）")
        except Exception as e:
            logger.warning(f"退出前松开左键失败: {e}")

    def save_settings(self):
        """保存当前设置到 settings.json 文件"""
        '''获取值'''
        # 获取当前 ProcessModeComboBox 的选项
        current_process_mode = self.choose_process_model_comboBox()
        # 获取当前 topWindowCheckBox 的状态
        current_window_on_top = self.window.topWindowCheckBox.isChecked()
        # 获取当前 jumpSuppressionCheckBox 的状态
        jump_suppression_switch = self.window.jumpSuppressionCheckBox.isChecked()
        # 获取当前 detectionTargetComboBox 的选项
        current_target_class = self.get_target_class_value()
        # 获取当前 aimBotCheckBox 的选项
        aimbot_switch = self.window.aimBotCheckBox.isChecked()
        # 获取当前 sideButtonCheckBox 的选项
        mouse_Side_Button_Witch = self.window.sideButtonCheckBox.isChecked()
        # 获取当前 preferLargeTargetCheckBox 的选项
        prefer_large_target = self.window.preferLargeTargetCheckBox.isChecked()
        # 获取当前 HotkeyName PushButton 的文字
        lockKey = self.window.HotkeyPushButton.text()
        # 获取当前 triggerMethodComboBox 的选项
        triggerType = self.window.triggerMethodComboBox.currentText()

        '''保存参数'''
        # 更新 settings 字典
        # 推理模式
        Config.update("ProcessMode", current_process_mode)
        # 窗口置顶状态
        Config.update("window_always_on_top", current_window_on_top)
        # 自瞄开启状态
        Config.update("aimBot", aimbot_switch)
        # 侧键瞄准开启状态
        Config.update("mouse_Side_Button_Witch", mouse_Side_Button_Witch)
        # 优先瞄准大目标
        Config.update("prefer_large_target", prefer_large_target)
        # 模型文件路径：在项目内的存相对路径，换机器/换盘符后依然可用
        Config.update("model_file", _project_relative(self.model_file) or self.model_file)
        # 置信度
        Config.update("confidence", self.yolo_confidence)
        # 锁定速度x
        Config.update("aim_speed_x", self.lock_speed_x)
        # 锁定速度y
        Config.update("aim_speed_y", self.lock_speed_y)
        # 瞄准范围
        Config.update("aim_range", self.aim_range)
        # 目标代码
        Config.update("target_class", current_target_class)
        # Y轴瞄准偏移
        Config.update("offset_centery", self.offset_centery)
        # X轴瞄准偏移
        Config.update("offset_centerx", self.offset_centerx)
        # 触发热键
        Config.update("lockKey", lockKey)
        # 触发方式
        Config.update("triggerType", triggerType)
        # 跳变抑制开关
        Config.update("jump_suppression_switch", jump_suppression_switch)
        # 跳变抑制误差
        Config.update("jump_suppression_fluctuation_range", self.jump_suppression_fluctuation_range)
        # ---------- 压枪 / 平滑瞄准 保存 ----------
        Config.update("recoil_assist_switch",
                      bool(self.window.auxiliaryPressureGunCheckBox.isChecked()))
        Config.update("recoil_strength_per_100ms", float(self.recoil_strength))
        Config.update("recoil_jitter_px", int(self.recoil_jitter))
        Config.update("recoil_start_delay_ms", int(self.recoil_start_delay))
        Config.update("recoil_angle_deg", int(self.recoil_angle))
        Config.update("smooth_aim_switch", bool(self.window.smoothAimingCheckBox.isChecked()))
        Config.update("smooth_aim_alpha", float(self.smooth_alpha))
        Config.update("smooth_aim_deadzone_px", int(self.smooth_deadzone))
        Config.update("aim_lock_power", float(self.lock_power))

        # 将 settings 保存到文件
        try:
            Config.save()
            logger.info("配置文件保存成功")
            self.information_output_queue.put(("UI_process_log", "配置文件保存成功"))
            self.window.status_widget.display_message("配置已保存", bg_color="#55ff00", text_color="black",
                                                      auto_hide=3000)
        except Exception as e:
            logger.error("配置文件保存失败:", e)
            self.information_output_queue.put(
                ("UI_process_log", f"配置文件保存失败: {e}"))
            self.window.status_widget.display_message("配置保存失败", bg_color="Red", text_color="white",
                                                      auto_hide=3000)

    def _on_max_infer_fps_changed(self, value: int):
        """帧率上限改动：立即落盘，提示需要重启才生效。"""
        try:
            Config.update("max_infer_fps", int(value))
        except Exception as exc:
            logger.warning(f"保存帧率上限失败: {exc}")
            return
        _txt = "不限" if int(value) <= 0 else f"{int(value)} FPS"
        logger.info(f"帧率上限已设为 {_txt}（重启程序后生效）")
        try:
            self.window.status_widget.display_message(
                f"帧率上限 {_txt}，重启后生效", bg_color="#2962FF", text_color="white", auto_hide=2000)
        except Exception:
            pass

    def init_ui_from_settings(self):
        """根据配置文件初始化界面"""
        # 帧率上限：0 = 不限；改完要重启才真正生效（采集/推理进程启动时读一次）
        try:
            _fps = int(Config.get("max_infer_fps", _DEFAULT_MAX_INFER_FPS) or 0)
        except (TypeError, ValueError):
            _fps = _DEFAULT_MAX_INFER_FPS
        self.window.maxInferFpsSpin.blockSignals(True)
        self.window.maxInferFpsSpin.setValue(max(0, min(144, _fps)))
        self.window.maxInferFpsSpin.blockSignals(False)
        # 设置 ProcessModeComboBox 的当前选项
        if (
                self.ProcessMode == "single_process"
                or self.ProcessMode != "multi_process"
        ):
            self.window.ProcessModeComboBox.setCurrentText("单进程模式")
        else:
            self.window.ProcessModeComboBox.setCurrentText("多进程模式")
        # 设置 topWindowCheckBox 的状态
        self.window.topWindowCheckBox.setChecked(self.window_always_on_top)
        # 根据设置，更新窗口置顶状态
        self.update_window_on_top_state()

    def update_window_on_top_state(self):
        """根据复选框状态更新窗口的置顶状态"""
        if self.window.topWindowCheckBox.isChecked():
            self.window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        else:
            self.window.setWindowFlag(
                Qt.WindowType.WindowStaysOnTopHint, False)
        self.window.show()  # 需要调用 show() 以应用窗口标志的更改

    def update_unlock_window_size(self):
        """根据复选框状态更新窗口大小锁定的状态"""
        if self.window.unlockWindowSizeCheckBox.isChecked():
            # 解锁窗口大小：允许调整
            self.window.setFixedSize(QSize())  # 移除固定大小限制
            self.window.setSizePolicy(
                QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
            self.window.setMinimumSize(300, 400)  # 设置合理的最小尺寸，视具体需求调整
            self.window.setMaximumSize(QSize(16777215, 16777215))  # 设置最大的尺寸限制
        else:
            # 锁定窗口大小：设置固定大小为当前尺寸
            self.window.setFixedSize(self.window.size())
            self.window.setSizePolicy(
                QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def update_jum_suppression_state(self):
        """跳变抑制开关"""
        if self.window.jumpSuppressionCheckBox.isChecked():
            self.mouseMoveProssesSignal_queue.put(("jump_detection_switch", True))
        else:
            self.mouseMoveProssesSignal_queue.put(("jump_detection_switch", False))

    # ----------------------------
    # 辅助压枪 / 平滑瞄准 新增 Slots
    # ----------------------------
    def _on_recoil_switch_state_changed(self, _state: int):
        """右面板「辅助压枪」复选框"""
        val = bool(self.window.auxiliaryPressureGunCheckBox.isChecked())
        self.recoil_assist_switch = val
        self._recoil_enabled = val
        self.mouseMoveProssesSignal_queue.put(("recoil_assist_switch", val))
        # 立即落盘，避免重启后又被旧配置覆盖
        Config.update("recoil_assist_switch", val)
        logger.info(f"辅助压枪 → {'开' if val else '关'}")
        self._refresh_preview_badge()

    def _show_recoil_set_dialog(self):
        """点压枪右侧齿轮打开设置窗"""
        self.recoilAssistSetDialog.exec()

    def _on_smooth_aim_switch_state_changed(self, _state: int):
        """右面板「平滑瞄准」复选框"""
        val = bool(self.window.smoothAimingCheckBox.isChecked())
        self.mouseMoveProssesSignal_queue.put(("smooth_aim_switch", val))

    def _show_smooth_aim_set_dialog(self):
        """点平滑瞄准右侧齿轮打开设置窗"""
        self.smoothAimSetDialog.exec()

    # ----- 压枪 Dialog 三个 Slider 的 valueChanged + 定时器发送 -----
    def _set_recoil_pressed(self, pressed: bool):
        self._is_recoil_pressed = pressed
        if not hasattr(self, 'recoil_param_update_timer'):
            return
        if pressed and not self.recoil_param_update_timer.isActive():
            self.recoil_param_update_timer.start()
        if not pressed:
            # 停定时前先发一次最终值
            self._send_recoil_param_update()
            if self.recoil_param_update_timer.isActive():
                self.recoil_param_update_timer.stop()

    def _on_recoil_strength_slider(self, value: int):
        # 0~120 → 0.0 ~ 6.0 px per 100ms
        self.recoil_strength = round(30.0 * (value / 120.0), 2)
        self.recoilAssistSetDialog.recoilStrengthNumber.display(self.recoil_strength)
        if hasattr(self, 'recoil_param_update_timer') and not self.recoil_param_update_timer.isActive():
            self.recoil_param_update_timer.start()

    def _on_recoil_jitter_slider(self, value: int):
        self.recoil_jitter = int(value)
        self.recoilAssistSetDialog.jitterNumber.display(self.recoil_jitter)
        if hasattr(self, 'recoil_param_update_timer') and not self.recoil_param_update_timer.isActive():
            self.recoil_param_update_timer.start()

    def _on_recoil_start_delay_slider(self, value: int):
        self.recoil_start_delay = int(value)
        self.recoilAssistSetDialog.startDelayNumber.display(self.recoil_start_delay)
        if hasattr(self, 'recoil_param_update_timer') and not self.recoil_param_update_timer.isActive():
            self.recoil_param_update_timer.start()

    def _on_recoil_angle_slider(self, value: int):
        """下拉角度：0 = 竖直向下，负 = 左下，正 = 右下。"""
        self.recoil_angle = int(value)
        self.recoilAssistSetDialog.angleNumber.display(int(self.recoil_angle))
        if hasattr(self, 'recoil_param_update_timer') and not self.recoil_param_update_timer.isActive():
            self.recoil_param_update_timer.start()

    # ==================== 后坐力方案（保存 / 载入 / 删除）====================
    def _recoil_profile_params(self):
        """当前压枪四项参数打包成一个方案。"""
        return {
            "strength": round(float(self.recoil_strength), 2),
            "jitter": int(self.recoil_jitter),
            "delay": int(self.recoil_start_delay),
            "angle": int(self.recoil_angle),
        }

    def _refresh_recoil_profile_combo(self, select=None):
        """把方案列表灌进下拉框（第一项是占位，不触发套用）。"""
        dlg = self.recoilAssistSetDialog
        combo = getattr(dlg, "profileCombo", None)
        if combo is None:
            return
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("— 选择方案 —", None)
        for name in sorted(self.recoil_profiles.keys()):
            combo.addItem(str(name), str(name))
        if select:
            idx = combo.findData(str(select))
            if idx >= 0:
                combo.setCurrentIndex(idx)
        combo.blockSignals(False)
        btn = getattr(dlg, "profileDeleteButton", None)
        if btn is not None:
            btn.setEnabled(combo.currentData() is not None)

    def _on_recoil_profile_selected(self, index: int = 0):
        combo = self.recoilAssistSetDialog.profileCombo
        name = combo.currentData()
        btn = getattr(self.recoilAssistSetDialog, "profileDeleteButton", None)
        if btn is not None:
            btn.setEnabled(name is not None)
        if not name:
            return
        params = self.recoil_profiles.get(name)
        if not isinstance(params, dict):
            return
        self._apply_recoil_profile(name, params)

    def _apply_recoil_profile(self, name, params):
        """套用方案：先改内存值，再回写滑块/数字，最后下发给鼠标进程并存盘。"""
        try:
            self.recoil_strength = round(float(params.get("strength", self.recoil_strength)), 2)
            self.recoil_jitter = int(params.get("jitter", self.recoil_jitter))
            self.recoil_start_delay = int(params.get("delay", self.recoil_start_delay))
            self.recoil_angle = int(params.get("angle", self.recoil_angle))
        except Exception as e:
            logger.warning(f"载入后坐力方案失败: {e}")
            return

        dlg = self.recoilAssistSetDialog
        pairs = (
            (dlg.recoilStrengthSlider, int(round(self.recoil_strength / 30.0 * 120))),
            (dlg.jitterSlider, self.recoil_jitter),
            (dlg.startDelaySlider, self.recoil_start_delay),
            (dlg.angleSlider, self.recoil_angle),
        )
        for slider, val in pairs:
            try:
                slider.blockSignals(True)
                slider.setValue(int(val))
            finally:
                slider.blockSignals(False)
        dlg.recoilStrengthNumber.display(self.recoil_strength)
        dlg.jitterNumber.display(self.recoil_jitter)
        dlg.startDelayNumber.display(self.recoil_start_delay)
        dlg.angleNumber.display(int(self.recoil_angle))

        # 立刻下发给鼠标进程（滑块被 blockSignals 了，不会自动发）
        for msg in (("recoil_strength", self.recoil_strength),
                    ("recoil_jitter_px", self.recoil_jitter),
                    ("recoil_start_delay_ms", self.recoil_start_delay),
                    ("recoil_angle", self.recoil_angle)):
            try:
                self.mouseMoveProssesSignal_queue.put(msg)
            except Exception:
                pass

        for key, val in (("recoil_strength_per_100ms", float(self.recoil_strength)),
                         ("recoil_jitter_px", int(self.recoil_jitter)),
                         ("recoil_start_delay_ms", int(self.recoil_start_delay)),
                         ("recoil_angle_deg", int(self.recoil_angle))):
            try:
                Config.update(key, val)
            except Exception:
                pass

        logger.info(f"已载入后坐力方案: {name} 强度 {self.recoil_strength}px/100ms "
                    f"抖动 {self.recoil_jitter}px 延迟 {self.recoil_start_delay}ms "
                    f"角度 {self.recoil_angle:+d}°")

    def _on_recoil_profile_save(self):
        from PyQt5.QtWidgets import QInputDialog
        dlg = self.recoilAssistSetDialog
        combo = getattr(dlg, "profileCombo", None)
        default = ""
        if combo is not None and combo.currentData():
            default = str(combo.currentData())
        name, ok = QInputDialog.getText(dlg, "保存后坐力方案",
                                        "方案名称（例如 AKM / M4 / 近战）：",
                                        text=default)
        name = (name or "").strip()
        if not ok or not name:
            return
        if name in self.recoil_profiles:
            reply = QMessageBox.question(
                dlg, "覆盖方案", f"方案「{name}」已存在，要覆盖吗？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if reply != QMessageBox.Yes:
                return
        try:
            self.recoil_profiles[name] = self._recoil_profile_params()
            Config.update("recoil_profiles", self.recoil_profiles)
        except Exception as e:
            logger.warning(f"保存后坐力方案失败: {e}")
            QMessageBox.warning(dlg, "保存失败", f"写配置失败：{e}")
            return
        self._refresh_recoil_profile_combo(select=name)
        p = self.recoil_profiles[name]
        logger.info(f"已保存后坐力方案: {name} 强度 {p['strength']}px/100ms "
                    f"抖动 {p['jitter']}px 延迟 {p['delay']}ms 角度 {p['angle']:+d}°")

    def _on_recoil_profile_delete(self):
        combo = getattr(self.recoilAssistSetDialog, "profileCombo", None)
        if combo is None:
            return
        name = combo.currentData()
        if not name or name not in self.recoil_profiles:
            return
        reply = QMessageBox.question(
            self.recoilAssistSetDialog, "删除方案", f"确定删除方案「{name}」吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if reply != QMessageBox.Yes:
            return
        self.recoil_profiles.pop(name, None)
        try:
            Config.update("recoil_profiles", self.recoil_profiles)
        except Exception as e:
            logger.warning(f"删除后坐力方案写配置失败: {e}")
        self._refresh_recoil_profile_combo()
        logger.info(f"已删除后坐力方案: {name}")

    def _send_recoil_param_update(self):
        self.mouseMoveProssesSignal_queue.put(("recoil_strength", self.recoil_strength))
        self.mouseMoveProssesSignal_queue.put(("recoil_jitter_px", self.recoil_jitter))
        self.mouseMoveProssesSignal_queue.put(("recoil_start_delay_ms", self.recoil_start_delay))
        self.mouseMoveProssesSignal_queue.put(("recoil_angle", self.recoil_angle))
        logger.debug(
            f"发送压枪参数更新: strength={self.recoil_strength} "
            f"jitter={self.recoil_jitter} delay={self.recoil_start_delay}ms "
            f"angle={self.recoil_angle:+d}°"
        )
        if (hasattr(self, '_is_recoil_pressed') and not self._is_recoil_pressed
                and hasattr(self, 'recoil_param_update_timer')
                and self.recoil_param_update_timer.isActive()):
            self.recoil_param_update_timer.stop()

    # ----- 平滑瞄准 Dialog 两个 Slider 的 valueChanged + 定时器发送 -----
    def _set_smooth_pressed(self, pressed: bool):
        self._is_smooth_pressed = pressed
        if not hasattr(self, 'smooth_param_update_timer'):
            return
        if pressed and not self.smooth_param_update_timer.isActive():
            self.smooth_param_update_timer.start()
        if not pressed:
            self._send_smooth_param_update()
            if self.smooth_param_update_timer.isActive():
                self.smooth_param_update_timer.stop()

    def _on_smooth_alpha_slider(self, value: int):
        # 0~100 → 0.00 ~ 1.00
        self.smooth_alpha = round(value / 100.0, 2)
        self.smoothAimSetDialog.smoothAlphaNumber.display(self.smooth_alpha)
        if hasattr(self, 'smooth_param_update_timer') and not self.smooth_param_update_timer.isActive():
            self.smooth_param_update_timer.start()

    def _on_smooth_deadzone_slider(self, value: int):
        self.smooth_deadzone = int(value)
        self.smoothAimSetDialog.deadzoneNumber.display(self.smooth_deadzone)
        if hasattr(self, 'smooth_param_update_timer') and not self.smooth_param_update_timer.isActive():
            self.smooth_param_update_timer.start()

    def _on_lock_power_slider(self, value: int):
        self.lock_power = _clamp_lock_power(int(value) / 100.0)
        self.smoothAimSetDialog.lockPowerNumber.display(f"{self.lock_power:.1f}")
        if hasattr(self, 'smooth_param_update_timer') and not self.smooth_param_update_timer.isActive():
            self.smooth_param_update_timer.start()

    def _send_smooth_param_update(self):
        self.mouseMoveProssesSignal_queue.put(("smooth_aim_alpha", self.smooth_alpha))
        self.mouseMoveProssesSignal_queue.put(("smooth_aim_deadzone_px", self.smooth_deadzone))
        self.mouseMoveProssesSignal_queue.put(("aim_lock_power", self.lock_power))
        logger.debug(
            f"发送平滑瞄准参数更新: alpha={self.smooth_alpha} deadzone={self.smooth_deadzone}px "
            f"lock_power={self.lock_power:.2f}x"
        )
        if (hasattr(self, '_is_smooth_pressed') and not self._is_smooth_pressed
                and hasattr(self, 'smooth_param_update_timer')
                and self.smooth_param_update_timer.isActive()):
            self.smooth_param_update_timer.stop()

    def reset_window_size(self):
        """重置窗口大小为 (1290, 585)"""
        target_size = QSize(1290, 585)

        if self.window.unlockWindowSizeCheckBox.isChecked():
            # 如果窗口大小已解锁，直接调整窗口大小
            self.window.resize(target_size)
        else:
            # 如果窗口大小已锁定，设置固定大小为目标大小
            self.window.setFixedSize(target_size)

        # 如果需要在重置大小后更新大小策略，可以在这里进行
        if self.window.unlockWindowSizeCheckBox.isChecked():
            self.window.setSizePolicy(
                QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        else:
            self.window.setSizePolicy(
                QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def choose_process_model_comboBox(self):
        """选择进程模式"""
        ProcessMode = self.window.ProcessModeComboBox.currentText()  # 获取当前选项文本
        return "multi_process" if ProcessMode == "多进程模式" else "single_process"

    def apply_rounded_mask_to_show_video(self):
        """对 show_video 应用带圆角的遮罩"""
        radius = 20  # 设置圆角半径
        width = self.window.show_video.width()
        height = self.window.show_video.height()

        # 创建带圆角的遮罩
        mask = QBitmap(width, height)
        mask.fill(Qt.GlobalColor.color0)  # 使用 GlobalColor 中的 color0
        painter = QPainter(mask)
        # 使用 RenderHint.Antialiasing
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(Qt.GlobalColor.color1)  # 使用 GlobalColor 中的 color1
        painter.drawRoundedRect(0, 0, width, height, radius, radius)
        painter.end()

        # 将遮罩应用到 show_video
        self.window.show_video.setMask(mask)

    def update_button_text(self):
        """更新按钮文本"""
        if self.is_video_running:
            self.window.OpVideoButton.setText("关闭视频预览")
        else:
            self.window.OpVideoButton.setText("打开视频预览")

    def update_video_frame(self):
        """
        更新视频帧到 QLabel（预览渲染）。

        原实现的问题（也是「软件本身发涩」的主因之一）：
          * 定时器 5ms 一跳（200Hz），每拿到帧就做一次完整重绘；
          * QPixmap.fromImage 深拷贝后再 scaled(SmoothTransformation)，
            320x320 平滑放大到面板尺寸，单帧 2~5ms 全算在 UI 线程上；
          * FPS 文字用 cv2.putText 画在 cvtColor 之后，而 QImage 是**之前**
            就已经绑定的那块内存 —— 等于文字画进了一个没人看的缓冲。
        现在：
          * 定时器降频到 10ms，只负责「排空队列拿最新帧」（不排空会让推理
            进程 put 阻塞）；
          * 渲染单独限速 30FPS（肉眼完全够，UI 线程占用直接砍一半）；
          * 缩放交给 cv2.resize，目标尺寸只在控件尺寸变化时重算，Qt 侧不再
            做平滑缩放；
          * FPS 文字在 cvtColor 之前画，真正显示出来。
        """
        frame = None  # 初始化 frame 为 None
        if not self.processedVideo_queue.empty():
            # 清空队列，只保留最新的帧
            while not self.processedVideo_queue.empty():
                frame = self.processedVideo_queue.get()

        # 如果 frame 为空，直接返回以跳过更新
        if frame is None:
            # logger.debug("未接收到视频帧，跳过更新")
            return

        # 手机遥控的实时预览（内部会节流，且没人看时直接跳过编码，几乎零开销）
        _panel = getattr(self, "_remote", None)
        if _panel is not None:
            try:
                _panel.publish_frame(frame)
            except Exception:
                pass

        # ---- 渲染限速：队列已经排空，这里只是「多久画一次」----
        _now = time.perf_counter()
        if _now - self._last_preview_ts < self._preview_min_interval:
            return
        self._last_preview_ts = _now

        # 更新 FPS 计数（统计的是实际渲染帧率）
        self.frame_count += 1
        current_time = time.time()
        elapsed_time = current_time - self.start_time
        # 每 fps_update_interval 秒更新一次 FPS
        if elapsed_time >= self.fps_update_interval:
            self.fps = self.frame_count / elapsed_time  # 计算当前 FPS
            self.frame_count = 0
            self.start_time = current_time

        # 先把 FPS 画进 BGR 图，再做颜色转换（顺序反了等于白画）
        cv2.putText(frame, f'FPS: {self.fps:.1f}', (10, 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 0, 0), 2, cv2.LINE_AA)

        # 将 BGR 转换为 RGB 格式
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)

        # 缩放到控件尺寸（保持方形居中，等价于原来的 KeepAspectRatio）
        _lbl = self.window.show_video
        _ls = _lbl.size()
        _side = max(32, min(_ls.width(), _ls.height()))
        if rgb.shape[0] != _side or rgb.shape[1] != _side:
            rgb = cv2.resize(rgb, (_side, _side),
                             interpolation=cv2.INTER_LINEAR)

        height, width, channel = rgb.shape
        q_img = QImage(rgb.data, width, height,
                       rgb.strides[0], QImage.Format.Format_RGB888)
        # fromImage 内部完成一次拷贝，rgb 是局部变量，生命周期足够
        self.window.show_video.setPixmap(QPixmap.fromImage(q_img))

    def toggle_YOLO_button(self):
        """切换 YOLO 处理状态并更新按钮文本"""
        if self.is_yolo_running:
            self._extracted_from_toggle_YOLO_button_5(
                'YOLO_stop', "开启 YOLO", False, "YOLO 处理已停止。"
            )
        else:
            # 开启 YOLO 处理
            self.req_config()  # 手动请求数据
            self._extracted_from_toggle_YOLO_button_5(
                'YOLO_start', "关闭 YOLO", True, "YOLO 处理已启动。"
            )

    # TODO Rename this here and in `toggle_YOLO_button`
    def _extracted_from_toggle_YOLO_button_5(self, arg0, arg1, arg2, arg3):
        # 停止 YOLO 处理
        self.YoloSignal_queue.put((arg0, None))
        self.window.OpYoloButton.setText(arg1)
        self.is_yolo_running = arg2
        logger.debug(arg3)

    def toggle_video_button(self):
        """切换视频状态并更新按钮文本"""
        # video_source = self.choose_process_model_comboBox()  # 通过选择器获取进程模式
        video_source = "screen"  # 视频源

        if self.is_video_running:
            logger.debug("关闭视频源:", video_source)
            self.window.OpVideoButton.setText("关闭视频显示中...")  # 更新按钮文本
            self.pipe_parent.send(('stop_video', video_source))  # 发送停止视频信号
            self.window.status_widget.display_message("预览已关闭", bg_color="Yellow", text_color="black",
                                                      auto_hide=1500)
            # 启动清理定时器
            if not hasattr(self, 'clear_timer'):
                self.clear_timer = QTimer()
                self.clear_timer.timeout.connect(self.clear_video_display)
            self.clear_timer.start(100)  # 每100毫秒清理一次
            self.is_video_running = False  # 更新状态
        else:
            logger.debug("启动视频源:", video_source)
            self.window.OpVideoButton.setText("打开视频显示中...")  # 更新按钮文本
            self.pipe_parent.send(("start_video", video_source))  # 发送启动视频信号
            self.window.status_widget.display_message("预览已开启", bg_color="#55ff00", text_color="black",
                                                      auto_hide=1500)
            # 停止清理定时器
            if hasattr(self, 'clear_timer'):
                self.clear_timer.stop()
                del self.clear_timer  # 删除定时器
            self.is_video_running = True  # 更新状态

        self.update_button_text()  # 更新按钮文本

    def toggle_settings(self):
        """设置键：开着就关，关着就开。

        之前设置键只连了 show_settings，而遮罩（overlay）盖住了整个窗口、
        又把鼠标事件拦住，所以面板一旦打开，再点设置键根本没反应 —— 表现为
        「点设置键关不掉」。
        """
        if getattr(self, "_settings_open", False):
            self.hide_settings()
        else:
            self.show_settings()

    def hide_settings(self):
        """隐藏设置面板"""

        self._settings_open = False

        # 把面板里的数值落盘（避免用户调完直接关面板、下次启动又回到旧值）
        try:
            self.save_settings()
        except Exception as e:
            logger.warning(f"关闭设置面板时保存失败: {e}")

        # 获取当前设置面板的位置
        start_pos = self.window.settingsPanel.pos()
        # 计算结束位置，使面板移出屏幕（左侧）
        end_pos = QPoint(-self.window.settingsPanel.width(), start_pos.y())

        # 创建一个属性动画，控制设置面板的位置
        self.window.animation = QPropertyAnimation(
            self.window.settingsPanel, b"pos")
        self.window.animation.setDuration(500)  # 动画持续时间为 500 毫秒
        self.window.animation.setStartValue(start_pos)  # 动画开始位置
        self.window.animation.setEndValue(end_pos)  # 动画结束位置
        self.window.animation.setEasingCurve(
            QEasingCurve.Type.InQuad)  # 设置动画效果为缓入

        # 启动面板位置动画
        self.window.animation.start()

        # 设置遮罩动画属性
        self.window.overlay_animation.setDuration(500)  # 遮罩动画持续时间为 500 毫秒
        self.window.overlay_animation.setStartValue(1)  # 遮罩的初始透明度
        self.window.overlay_animation.setEndValue(0)  # 遮罩的结束透明度（完全透明）
        self.window.overlay_animation.setEasingCurve(
            QEasingCurve.Type.InQuad)  # 设置动画效果为缓入

        # 启动遮罩透明度动画
        self.window.overlay_animation.start()

        # 在面板隐藏动画完成后，隐藏面板并使主窗口可用。
        # 只连一次：这个方法每次关设置都会跑，重复连就会指数式叠加回调。
        if not getattr(self, "_hide_anim_hooked", False):
            self.window.animation.finished.connect(lambda: (
                self.window.settingsPanel.hide(),
                self.window.overlay.hide(),  # 隐藏遮罩
                self.window.setEnabled(True)  # 使主窗口重新可用
            ))
            self._hide_anim_hooked = True

    def show_settings(self):
        """显示设置面板和半透明遮罩"""

        self._settings_open = True

        # 显示遮罩组件
        self.window.overlay.show()

        # 设置遮罩动画属性
        self.window.overlay_animation.setDuration(500)  # 遮罩动画持续时间为 500 毫秒
        self.window.overlay_animation.setStartValue(0)  # 遮罩的初始透明度（完全透明）
        self.window.overlay_animation.setEndValue(1)  # 遮罩的结束透明度（完全不透明）
        self.window.overlay_animation.setEasingCurve(
            QEasingCurve.Type.OutQuad)  # 设置动画效果为缓出

        # 启动遮罩透明度动画
        self.window.overlay_animation.start()

        # 设置允许鼠标事件通过遮罩
        self.window.overlay.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self.window.settingsPanel.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)

        # 显示设置面板
        self.window.settingsPanel.show()

        # 获取当前设置面板的位置
        start_pos = self.window.settingsPanel.pos()
        # 计算结束位置，使面板从左侧进入屏幕
        end_pos = QPoint(0, start_pos.y())

        # 创建一个属性动画，控制设置面板的位置
        self.window.animation = QPropertyAnimation(
            self.window.settingsPanel, b"pos")
        self.window.animation.setDuration(500)  # 动画持续时间为 500 毫秒
        self.window.animation.setStartValue(start_pos)  # 动画开始位置
        self.window.animation.setEndValue(end_pos)  # 动画结束位置
        self.window.animation.setEasingCurve(
            QEasingCurve.Type.OutQuad)  # 设置动画效果为缓出

        # 启动面板位置动画
        self.window.animation.start()

        # 面板必须压在遮罩之上：overlay 在 .ui 里排在 settingsPanel 之后，
        # z 序更高，会把面板上所有控件的点击全部吃掉 ——
        # 表现就是「模型设置面板打开后什么都改不了」。
        self.window.settingsPanel.raise_()

        # 把设置键也抬到遮罩之上：它在面板右侧、不遮挡面板，
        # 抬起来之后「再点一次设置键」就能关掉面板。
        self.window.settingsYoloButton.raise_()

    def disable_buttons(self):
        """禁用按钮，防止在动画进行时重复点击"""
        self.window.advancedSettingsPushButton.setEnabled(False)
        self.window.basicSettingsPushButton.setEnabled(False)
        self.window.softwareInformationPushButton.setEnabled(False)

    def enable_buttons(self):
        """启用按钮"""
        self.window.advancedSettingsPushButton.setEnabled(True)
        self.window.basicSettingsPushButton.setEnabled(True)
        self.window.softwareInformationPushButton.setEnabled(True)

    def on_animation_finished(self):
        """动画结束后的处理"""
        # 启用按钮
        self.enable_buttons()

    def move_to_frame(self, target_index):
        """根据目标框架索引移动框架，实现页面切换动画。"""
        if self.current_frame_index == target_index:
            return  # 如果点击的是当前显示的框架，则不执行

        duration = 500  # 动画持续时间，单位为毫秒
        frame_width = self.frames[0].width()  # 假设所有框架宽度相同

        # 禁用按钮，防止在动画过程中重复点击
        self.disable_buttons()

        # 如果有正在进行的动画，先停止并清理
        if hasattr(self, 'animation_group') and self.animation_group.state() == QParallelAnimationGroup.State.Running:
            self.animation_group.stop()

        # 创建新的动画组
        self.animation_group = QParallelAnimationGroup()

        # 计算偏移量（当前索引 - 目标索引） * 框架宽度
        offset = (self.current_frame_index - target_index) * frame_width

        # 为每个框架创建动画
        for frame in self.frames:
            start_pos = frame.pos()
            end_pos = QPoint(start_pos.x() + offset, start_pos.y())

            # 创建动画
            animation = QPropertyAnimation(frame, b"pos")
            animation.setDuration(duration)
            animation.setStartValue(start_pos)
            animation.setEndValue(end_pos)
            animation.setEasingCurve(QEasingCurve.Type.OutQuad)

            # 将动画添加到动画组
            self.animation_group.addAnimation(animation)

        # 这里每切一次页面都会 new 一个 QParallelAnimationGroup，
        # 新对象不连 finished 的话 on_animation_finished 永远不会跑，
        # disable_buttons() 关掉的三个页签按钮会一直保持禁用 ——
        # 表现就是「点了高级设置之后，回不到基础设置」。
        # 连的是新建的组对象，不会累积成多次触发。
        self.animation_group.finished.connect(self.on_animation_finished)
        self.animation_group.start()

        # 更新当前框架索引
        self.current_frame_index = target_index

    def on_item_button_clicked(self, button_type):
        """当 itemFrame 中的按钮被点击时调用"""

        # 清除之前的动画引用
        self.item_animations.clear()

        # 获取按钮和红线控件
        basic_button = self.window.basicSettingsPushButton
        advanced_button = self.window.advancedSettingsPushButton
        software_button = self.window.softwareInformationPushButton
        red_line = self.window.redLine

        # 创建一个字典，方便根据类型获取按钮
        buttons = {
            "basic": basic_button,
            "advanced": advanced_button,
            "software": software_button
        }

        # 获取目标按钮
        target_button = buttons.get(button_type)

        # 如果目标按钮与当前选中的按钮相同，则不执行任何操作
        if self.current_selected == button_type:
            return

        # 更新当前选中的按钮类型
        self.current_selected = button_type

        # 按钮列表
        all_buttons = [basic_button, advanced_button, software_button]

        # 同步页签高亮：主题 UI/theme.qss 里用 [active="true"] 表示选中态
        for button in all_buttons:
            button.setProperty("active", button is target_button)
            button.style().unpolish(button)
            button.style().polish(button)

        # 动画持续时间
        duration = 200  # 可以根据需要调整

        # 移动红线到目标按钮下方
        red_line_animation = QPropertyAnimation(red_line, b"geometry")
        red_line_animation.setDuration(duration)
        red_line_animation.setStartValue(red_line.geometry())
        target_red_line_geometry = QRect(
            target_button.x(), red_line.y(), target_button.width(), red_line.height())
        self._extracted_from_on_item_button_clicked_59(
            red_line_animation, target_red_line_geometry
        )
        # 移动按钮位置
        for button in all_buttons:
            button_animation = QPropertyAnimation(button, b"geometry")
            button_animation.setDuration(duration)
            button_animation.setStartValue(button.geometry())

            if button == target_button:
                # 被选中的按钮上移 5 像素
                target_geometry = QRect(
                    button.x(), self.button_selected_y, button.width(), button.height())
            else:
                # 其他按钮回到默认 y 位置
                target_geometry = QRect(
                    button.x(), self.button_default_y, button.width(), button.height())

            self._extracted_from_on_item_button_clicked_59(
                button_animation, target_geometry
            )

    # TODO Rename this here and in `on_item_button_clicked`
    def _extracted_from_on_item_button_clicked_59(self, arg0, arg1):
        arg0.setEndValue(arg1)
        arg0.setEasingCurve(QEasingCurve.Type.OutQuad)
        arg0.start()
        self.item_animations.append(arg0)

    def clear_video_display(self):
        """清空视频显示窗口直到清空干净"""
        if self.window.show_video.pixmap():
            self.window.show_video.setPixmap(QPixmap())  # 清空显示窗口
        else:
            self.clear_timer.stop()  # 停止定时器

    def change_yolo_model(self):
        """重新加载模型"""
        logger.debug("重新加载模型")
        # 检查模型文件路径是否为空
        if not getattr(self, 'model_file', None):  # 如果 model_file 属性不存在或为空
            log_msg = "未选择模型文件，无法重新加载模型。"
            self.window.status_widget.display_message(
                log_msg, bg_color="Red", text_color="black", auto_hide=6000)
            return  # 退出方法，不执行后续操作

        # 如果此时 视频预览 在开启状态，则进行关闭。
        if self.is_video_running:
            self.toggle_video_button()
        # 如果此时 YOLO推理 在开启状态，则进行关闭。
        if self.is_yolo_running:
            self.toggle_YOLO_button()

        if self.ProcessMode == "multi_process":
            # 发送更改模型信号 与 模型路径(多进程)
            self.YoloSignal_queue.put(("change_model", self.model_file))
            self.information_output_queue.put(
                ("UI_process_log", "向 YoloSignal_queue 发送 change_model"))
        else:
            # 发送更改模型信号 与 模型路径(单进程)
            self.videoSignal_queue.put(("change_model", self.model_file))
            self.information_output_queue.put(
                ("UI_process_log", "向 videoSignal_queue 发送 change_model"))

        # 显示模型已重新加载的消息
        self.window.status_widget.display_message("模型已重新加载", bg_color="#55ff00", text_color="black",
                                                  auto_hide=1500)

    def choose_model(self):
        """弹出文件选择窗口，让用户选择模型文件"""
        model_file, _ = QFileDialog.getOpenFileName(
            self.window,  # 父窗口
            "选择模型文件",  # 对话框标题
            "",  # 默认打开的路径
            "模型文件 (*.pt *.engine *.onnx);;所有文件 (*.*)"  # 文件过滤器
        )
        if model_file:  # 如果用户选择了文件
            self.file_name = os.path.basename(model_file)  # 只提取文件名和后缀
            self.window.modelFileLabel.setText(self.file_name)  # 更新UI中的标签文本
            self.model_file = model_file  # 保存模型文件路径到类属性
            logger.debug(f"选择的模型文件: {self.file_name}")

    def show(self):
        """显示窗口"""
        self.window.show()

        self.show_loading_animation()  # 显示加载信息悬浮窗

        self.show_log_output()  # 开启 调试信息 输出监听

        # 更新 modelFileLabel 显示的模型名称
        file_name = os.path.basename(self.model_file)  # 只提取文件名和后缀
        self.window.modelFileLabel.setText(file_name)  # 更新UI中的标签文本

        # 发送最新 置信度
        self.YoloSignal_queue.put(("change_conf", self.yolo_confidence))

        self.information_output_queue.put(("UI_process_log", "UI主进程 初始化完毕"))

        sys.exit(self.app.exec())

    def show_loading_animation(self):
        # 提示加载信息框
        self.window.status_widget.show_status_widget(
            "加载中...", bg_color="Yellow", text_color="black")

        # 创建定时器，用来周期性地检查队列
        # 将 self.window 作为 QTimer 的父对象
        self.timer_check_queue = QTimer(self.window)
        self.timer_check_queue.timeout.connect(
            self.check_floating_information_signal_queue)
        self.timer_check_queue.start(50)  # 50ms 轮询一次，确保热键提示实时弹出队列

    @staticmethod
    def _set_badge_state(badge, on: bool):
        """切换徽标的 on 属性并让 QSS 重新匹配（属性选择器不会自动刷新）。"""
        if badge.property("on") == on:
            return
        badge.setProperty("on", on)
        badge.style().unpolish(badge)
        badge.style().polish(badge)

    def _refresh_preview_badge(self):
        """
        刷新视频预览左上角的两个状态徽标 + 预览边框。

        自瞄和压枪是两条独立链路，所以分成两个徽标各自显示：
          "○ 自瞄 待机" / "● 自瞄 开启"        （灰 / 绿）
          "○ 压枪 待机" / "● 压枪 12px"        （灰 / 橙）
        这样任意一个触发都能一眼看出是哪一个，而不是混在一句话里。
        """
        aim_on = bool(getattr(self, "_aimbot_enabled", True))
        recoil_on = bool(getattr(self, "_recoil_enabled", True))
        aim = aim_on and bool(getattr(self, "_aim_active", False))
        recoil = recoil_on and bool(getattr(self, "_recoil_active", False))
        px = int(getattr(self, "_recoil_px", 0) or 0)

        aim_badge = getattr(self.window, "aimBadge", None)
        if aim_badge is not None:
            if not aim_on:
                # 总开关关着时直接说明白，避免用户以为「待机」是在等目标
                aim_badge.setText("✕ 自瞄 已关闭")
            elif aim:
                aim_badge.setText("● 自瞄 开启")
            else:
                aim_badge.setText("○ 自瞄 待机")
            self._set_badge_state(aim_badge, aim)

        recoil_badge = getattr(self.window, "recoilBadge", None)
        if recoil_badge is not None:
            if not recoil_on:
                recoil_badge.setText("✕ 压枪 已关闭")
            elif recoil:
                recoil_badge.setText(f"● 压枪 {px}px")
            else:
                recoil_badge.setText("○ 压枪 待机")
            self._set_badge_state(recoil_badge, recoil)

        # 预览边框：自瞄优先绿，只有纯压枪时才是橙
        video = getattr(self.window, "show_video", None)
        if video is not None:
            for prop, value in (("aim", aim), ("recoil", recoil)):
                if video.property(prop) == value:
                    continue
                video.setProperty(prop, value)
                video.style().unpolish(video)
                video.style().polish(video)

    def check_floating_information_signal_queue(self):
        """检查 floating_information_signal_queue 是否有加载完毕的信号"""
        if not self.floating_information_signal_queue.empty():
            message = self.floating_information_signal_queue.get_nowait()  # 非阻塞地获取消息
            if message[0] == "loading_complete" and message[1] is True:
                logger.info("软件初始化完毕，停止检查队列")
                # 停止定时器检查队列
                # self.timer_check_queue.stop()
                # 更新UI或执行其他操作
                self.window.status_widget.display_message("加载完毕", bg_color="#55ff00", text_color="black",
                                                          auto_hide=3000)
            elif message[0] == "error_log":
                self.window.status_widget.display_message(message[1], bg_color="Yellow", text_color="black",
                                                          auto_hide=3000)
            elif message[0] == "red_error_log":
                self.window.status_widget.show_status_widget(
                    message[1], bg_color="Red", text_color="black")
            elif message[0] == "hotkey_status":
                # 格式1(should_move): ("hotkey_status", "should_move", bool, msg_text, bg_color, dist, aim_range, classes, trigger_mode)
                # 格式2(toggle):    ("hotkey_status", "toggle", bool, msg_text, dist, aim_range, classes)
                kind = message[1] if len(message) >= 2 else ""
                if kind == "should_move":
                    try:
                        _, _, _flag, _msg, _bg = message[:5]
                    except Exception:
                        _msg, _bg = str(message), "Yellow"
                        _flag = False
                    # 预览徽标：跟随自瞄实际开关状态
                    self._aim_active = bool(_flag)
                    self._refresh_preview_badge()
                    text_color = "black" if _bg in ("#BDBDBD", "Yellow", "#EEEEEE") else "white"
                    _hide = 1400 if _flag else 900  # 启动提示显示短一点，避免连按时堆叠
                    self.window.status_widget.display_message(
                        _msg, bg_color=_bg, text_color=text_color, font_size=15, auto_hide=_hide)
                elif kind == "toggle":
                    try:
                        _, _, _flag, _msg = message[:4]
                    except Exception:
                        _msg, _flag = str(message), False
                    _bg = "#2962FF" if _flag else "#616161"
                    self._aim_active = bool(_flag)
                    self._refresh_preview_badge()
                    self.window.status_widget.display_message(
                        _msg, bg_color=_bg, text_color="white", font_size=15, auto_hide=1500)

            elif message[0] == "recoil_status":
                # mouse_move 进程上报压枪状态：(kind, 是否按住, 本次累计下拉像素)
                self._recoil_active = bool(message[1])
                self._recoil_px = int(message[2]) if len(message) > 2 else 0
                self._refresh_preview_badge()
            elif message[0] == "aim_state":
                # mouse_move 进程 200ms 一次的状态心跳，只驱动预览徽标
                self._aim_active = bool(message[1])
                self._refresh_preview_badge()

    def show_log_output(self):
        """调试信息输出 计时循环"""
        logger.debug("调试信息输出 监听信号...")
        # 日志框限制最大行数：原来 append 无上限，跑几小时就是几十万行，
        # QTextEdit 每次 append 都要重排文档、ensureCursorVisible 还要滚动，
        # 越用越卡（而且占内存）。每个框留 400 行，够回溯现场。
        for _name in ("log_output_00", "log_output_01",
                      "log_output_02", "log_output_03"):
            _box = getattr(self.window, _name, None)
            if _box is not None:
                try:
                    _box.setMaximumBlockCount(400)
                except Exception:
                    pass
        self.timer_check_information_output_queue = QTimer(self.window)
        self.timer_check_information_output_queue.timeout.connect(
            self.log_output)
        self.timer_check_information_output_queue.start(100)

    def log_output(self):
        """
        调试信息输出（每 100ms 一次，一次把队列排空）。

        原来每个 tick 只 get 一条：100ms 一条 = 上限 10 条/秒，而热键启停、
        压枪状态、视频信号这些消息加起来轻松上百条/秒，队列一路涨，
        界面日志永远滞后几十秒 —— 看起来就像「软件卡住了」。
        """
        if self.information_output_queue.empty():
            return
        _drained = 0
        while _drained < 120:
            try:
                message = self.information_output_queue.get_nowait()
            except Exception:
                break
            _drained += 1
            self._handle_log_message(message)

    def _handle_log_message(self, message):
        """处理单条调试信息（从 log_output 拆出来，便于批量排空）。"""
        logger.debug("information_output_queue 队列接收信息:", message)

        if message[0] == "UI_process_log":  # UI主进程 调试信息输出
            log_msg = message[1]

            if not isinstance(log_msg, str):
                log_msg = str(log_msg)

            self.window.log_output_00.append(f"[INFO]UI主进程 日志: {log_msg}")
            self.window.log_output_00.ensureCursorVisible()

        if message[0] == "log_output_main":  # 主通信进程 调试信息输出
            log_msg = message[1]  # 提取信息段

            # 确保 log_msg 是字符串类型
            if not isinstance(log_msg, str):
                log_msg = str(log_msg)  # 如果不是字符串类型，则转换为字符串

            self.window.log_output_01.append(
                f"[INFO]通信进程 收到信号: {log_msg}")  # 添加新的日志信息
            self.window.log_output_01.ensureCursorVisible()  # 确保光标可见

        if message[0] == "video_processing_log":  # 视频处理进程 调试信息输出
            log_msg = message[1]

            if not isinstance(log_msg, str):
                log_msg = str(log_msg)

            self.window.log_output_02.append(
                f"[INFO]视频处理进程 收到信号: {log_msg}")
            self.window.log_output_02.ensureCursorVisible()

        if message[0] == "video_signal_acquisition_log":  # 视频信号接收进程 调试信息输出
            log_msg = message[1]
            operate, signal_source = log_msg

            if not isinstance(log_msg, str):
                log_msg = str(log_msg)

            self.window.log_output_03.append(
                f"[INFO]动作: {operate}  信号源: {signal_source}")
            self.window.log_output_03.ensureCursorVisible()

        if message[0] == "error_log":  # 报错信息提示
            log_msg = message[1]

            if not isinstance(log_msg, str):
                log_msg = str(log_msg)

            self.window.status_widget.display_message(
                log_msg, bg_color="Red", text_color="black", auto_hide=6000)

    def main(self):
        """程序启动初始化"""
        # 主进程也把计时器精度提到 1ms：采集线程按帧率上限节流时靠 wait(rest)
        # 补足间隔，默认 15.6ms 的精度会把它睡成 22ms（60FPS 掉到 44FPS）。
        try:
            import ctypes as _ct2
            _ct2.windll.winmm.timeBeginPeriod(1)
        except Exception:
            pass

        '''创建管道与队列'''
        # 创建总管道，总信号传输，
        parent_conn, child_conn = Pipe()  # 总传输管道
        VideoSignal_queue = Queue()  # 视频状态信号队列
        videoSignal_stop_queue = Queue()  # 视频状态信号队列（停止）
        video_queue = Queue(maxsize=1)  # 源视频画面传输队列
        processedVideo_queue = Queue(maxsize=1)  # 处理后的视频画面传输队列
        YoloSignal_queue = Queue()  # YOLO控制管道
        floating_information_signal_queue = Queue()  # 悬浮信息窗通信队列
        information_output_queue = Queue()  # 调试信息输出独立额
        mouseMoveProssesSignal_queue = Queue()  # 鼠标移动进程通信队列
        # 说明：之前 maxsize=1 会导致启动期一次同步 4 条参数时，后 3 条 put 全部阻塞/超时，
        # 并最终在上一版代码中让 load_settings() 在子进程未启动时就卡住（界面无输出）。
        # 放宽到 64，足够放一轮启动同步 + 运行时按键状态变更等消息。
        accessibilityProcessSignal_queue = Queue(maxsize=64)  # 辅助功能进程通信队列

        # 保存父进程中的管道与队列引用
        self.pipe_parent = parent_conn  # 控制信号的管道(父)
        self.pipe_child = child_conn  # 控制信号的管道(子)
        self.videoSignal_queue = VideoSignal_queue  # 视频信号队列
        self.videoSignal_stop_queue = videoSignal_stop_queue  # 视频状态信号队列（停止）
        self.video_queue = video_queue  # 视频传输队列
        self.processedVideo_queue = processedVideo_queue  # 处理后的视频画面传输队列
        self.YoloSignal_queue = YoloSignal_queue  # YOLO控制队列
        self.floating_information_signal_queue = floating_information_signal_queue  # 悬浮信息窗通信队列
        self.information_output_queue = information_output_queue  # 调试信息输出队列
        self.mouseMoveProssesSignal_queue = mouseMoveProssesSignal_queue  # 鼠标移动进程通信队列
        self.accessibilityProcessSignal_queue = accessibilityProcessSignal_queue  # 辅助功能进程通信队列

        self.information_output_queue.put(("UI_process_log", "管道创建完毕"))

        self.load_settings()  # 加载配置文件
        self.init_ui_from_settings()  # 根据加载的配置文件设置界面初始状态

        '''创建共享内存，用于 Box 坐标传输'''
        box_shape = (1, 6)  # 修改为1行，每行6字段 (x1, y1, x2, y2, distance, unique_id)
        box_dtype = np.float32
        box_size = int(np.prod(box_shape) * np.dtype(box_dtype).itemsize)
        box_shm = shared_memory.SharedMemory(create=True, size=box_size)
        box_array = np.ndarray(box_shape, dtype=box_dtype, buffer=box_shm.buf)
        box_array.fill(0)  # 初始化为0

        '''创建共享内存，用于 video_queue'''
        frame_shape = (320, 320, 3)  # 根据您的实际帧尺寸
        frame_dtype = np.uint8  # 假设帧的数据类型为 uint8
        frame_size = int(np.prod(frame_shape) * np.dtype(frame_dtype).itemsize)
        shm_video = shared_memory.SharedMemory(create=True, size=frame_size)
        shm_video_name = shm_video.name  # 共享内存名称，用于在子进程中访问

        '''创建同步原语'''
        # 用于 Box 坐标同步
        box_data_event = Event()  # 用于通知Box数据可用
        box_lock = multiprocessing.Lock()  # 用于同步访问Box共享内存

        # 用于视频帧同步
        frame_available_event = Event()

        # 保存共享内存和事件的引用
        information_output_queue.put(
            ("UI_process_log", f"共享内存已创建，名称为 {shm_video_name}"))
        information_output_queue.put(
            ("UI_process_log", f"Box共享内存已创建，名称为 {box_shm.name}"))

        '''创建进程'''
        # 1.进程通信进程
        process_signal_processing = Process(target=communication_Process,
                                            args=(self.pipe_child, self.videoSignal_queue, self.videoSignal_stop_queue,
                                                  self.floating_information_signal_queue,
                                                  self.information_output_queue,))
        self._extracted_from_main_65(
            process_signal_processing, "process_signal_processing 进程创建完毕"
        )
        # 2.视频信号获取进程
        if self.ProcessMode == "multi_process":  # 多进程模式
            target_function = start_capture_process_multie
            args = (
                shm_video_name, frame_shape, frame_dtype,
                frame_available_event, self.videoSignal_queue,
                self.videoSignal_stop_queue, self.pipe_parent,
                self.information_output_queue, self.ProcessMode
            )
        elif self.ProcessMode == "single_process":  # 单进程模式
            target_function = start_capture_process_single
            args = (
                self.videoSignal_queue, self.videoSignal_stop_queue,
                self.information_output_queue,
                self.processedVideo_queue, self.YoloSignal_queue, self.pipe_parent, self.model_file,
                box_shm.name, box_data_event, box_lock, self.accessibilityProcessSignal_queue
            )
        else:
            raise ValueError(f"未知的 ProcessMode: {self.ProcessMode}")
        # 创建并启动进程
        process_video_signal = Process(target=target_function, args=args)
        self._extracted_from_main_65(process_video_signal, "process_video_signal 进程创建完毕")

        # 3.视频处理进程(仅在多进程时启动)
        if self.ProcessMode == "multi_process":
            process_videoprocessing = Process(target=video_processing,
                                              args=(shm_video_name, frame_shape, frame_dtype,
                                                    frame_available_event, processedVideo_queue,
                                                    YoloSignal_queue, parent_conn,
                                                    information_output_queue, self.model_file,
                                                    box_shm.name, box_data_event, box_lock,
                                                    accessibilityProcessSignal_queue))
            process_videoprocessing.daemon = True
            process_videoprocessing.start()
            information_output_queue.put(
                ("UI_process_log", "process_videoprocessing 进程创建完毕"))

        # 4.鼠标移动进程
        _mouse_args = (box_shm.name, box_lock, self.mouseMoveProssesSignal_queue,
                       self.accessibilityProcessSignal_queue)
        _mouse_kwargs = {
            "floating_information_signal_queue": self.floating_information_signal_queue,
            "information_output_queue": self.information_output_queue,
            # 帧同步用：鼠标进程靠它等新一帧，别再空转烧 CPU
            "box_data_event": box_data_event,
        }
        # 保存起来，进程意外退出时看门狗要用同样的参数重启它
        self._mouse_move_args = _mouse_args
        self._mouse_move_kwargs = _mouse_kwargs
        process_mouse_move = Process(target=mouse_move_prosses,
                                     args=_mouse_args,
                                     kwargs=_mouse_kwargs)
        self._extracted_from_main_65(process_mouse_move, "process_mouse_move 进程创建完毕")

        # 5.辅助功能进程
        process_accessibility = Process(target=accessibility_process, args=(self.accessibilityProcessSignal_queue,))
        self._extracted_from_main_65(process_accessibility, "process_accessibility 进程创建完毕")

        # 6. 所有子进程已启动 → 统一发一次初始参数（解决 Queue 在无消费者时 put 阻塞、导致不显示界面的问题）
        self.sync_initial_params_to_subprocesses()
        self.information_output_queue.put(("UI_process_log", "初始参数已同步到各子进程"))

        # 启动进程后，保存引用
        self.process_signal_processing = process_signal_processing
        self.process_video_signal = process_video_signal
        self.process_mouse_move = process_mouse_move

        # 权限自检：本程序不是管理员而游戏是的话，Windows UIPI 会丢弃我们注入的鼠标输入，
        # 表现就是「只有鼠标在软件窗口里才有效果」。这里提前提示，省得排查半天。
        self._warn_if_not_admin()

        # 让预览徽标反映启动时的真实开关状态
        # （自瞄/压枪总开关关着时显示「已关闭」，避免误以为是在等目标）
        self._refresh_preview_badge()

        # ⚠ 这两步必须在 self.show() 之前！
        #   show() 内部是 sys.exit(self.app.exec()) —— 一调用就进入事件循环，
        #   直到程序关闭才返回，写在它后面的代码**永远不会执行**。
        #   （之前的看门狗就是这样静默失效的：一次都没跑过。）

        # 看门狗：鼠标移动进程是自瞄 + 压枪的唯一执行者，
        # 一旦它因为未捕获异常悄悄退出，界面上完全看不出来（只是"不触发"）。
        self._start_process_watchdog()

        # 手机遥控面板（局域网内用手机浏览器控制）
        self._start_remote_panel()

        # 压枪开关热键：必须在 show() 之前启动（show 里会进事件循环）
        self._load_recoil_hotkey()
        self._start_recoil_hotkey_poll()

        '''显示软件页面'''
        self.show()  # 初始化完毕 显示 UI窗口（内部进入 Qt 事件循环）

    # ==================== 压枪开关热键 ====================
    def _load_recoil_hotkey(self):
        """启动时读取配置里的压枪热键（名称形式，如 VK_F8）。"""
        try:
            name = str(Config.get("recoil_hotkey", "VK_F8") or "")
            code = keyboard.get_key_code_vk(name) if name else 0
            if not isinstance(code, int):
                code = 0
            self._recoil_hotkey_vk = code
            btn = getattr(self.recoilAssistSetDialog, "recoilHotkeyButton", None)
            if btn is not None:
                btn.setText(name or "未设置")
            logger.info(f"压枪热键: {name or '(未设置)'} （vk={code}）")
        except Exception as e:
            logger.warning(f"读取压枪热键失败: {e}")
            self._recoil_hotkey_vk = 0

    def _on_recoil_hotkey_clicked(self):
        """点按钮改键：复用项目原有的按键捕获窗口。

        注意 keyboard.get_keyboard_event() 返回的是 **hex 字符串**（如 "0x46"），
        不是整数；get_key_name_vk() 也要求传这种字符串。
        """
        btn = self.recoilAssistSetDialog.recoilHotkeyButton
        raw = keyboard.get_keyboard_event(btn.text())
        if raw in (None, "UNKNOWN"):
            return
        try:
            vk = int(str(raw), 16)
        except Exception:
            logger.warning(f"压枪热键解析失败: {raw!r}")
            return
        if not vk:
            return
        name = keyboard.get_key_name_vk(str(raw))
        if name == "UNKNOWN":
            name = str(raw)
        self._recoil_hotkey_vk = vk
        self._recoil_hotkey_prev = False
        btn.setText(name)
        Config.update("recoil_hotkey", name)
        logger.info(f"压枪热键已改为 {name}（vk={vk}）")

    def _start_recoil_hotkey_poll(self):
        self._recoil_hotkey_timer = QTimer(self.window)
        self._recoil_hotkey_timer.timeout.connect(self._poll_recoil_hotkey)
        self._recoil_hotkey_timer.start(30)   # 30ms 轮询一次，边缘触发

    def _poll_recoil_hotkey(self):
        """全局轮询压枪热键，按下瞬间切换压枪开关。

        走的是 setChecked()，所以队列下发 / 配置落盘 / 预览徽标全都自动跟着变。
        """
        vk = getattr(self, "_recoil_hotkey_vk", 0)
        if not vk:
            return
        try:
            down = bool(win32api.GetAsyncKeyState(vk) & 0x8000)
        except Exception:
            return
        if down and not getattr(self, "_recoil_hotkey_prev", False):
            cb = self.window.auxiliaryPressureGunCheckBox
            cb.setChecked(not cb.isChecked())
            logger.info(f"压枪热键: 辅助压枪已{'开启' if cb.isChecked() else '关闭'}")
        self._recoil_hotkey_prev = down

    # ==================== 手机遥控面板 ====================
    def _start_remote_panel(self):
        """
        启动手机遥控面板。手机浏览器打开日志里那条 http://IP:端口/?t=TOKEN 即可。

        - 用标准库 http.server 实现，零新依赖
        - HTTP 线程只碰队列，Qt 控件一律由 _remote_tick（UI 线程）操作
        - 配置项 remote_panel 可关闭，remote_port 改端口
        """
        self._remote = None
        self._remote_url = ""
        self._remote_error = ""
        try:
            from Module.remote_panel import RemotePanel

            if not Config.get("remote_panel", True):
                self._remote_error = "配置里 remote_panel = false"
                logger.info("手机遥控面板已在配置中关闭（remote_panel=false）")
                return

            port = int(Config.get("remote_port", 8765) or 8765)
            self._remote = RemotePanel(self._remote_state, port=port,
                                       token=RemotePanel.new_token(6),
                                       log=logger.info)
            self._remote.start()
            self._remote_url = self._remote.url()

            # 界面上要看得见，否则用户根本不知道去哪打开
            self.window.setWindowTitle(f"RookieAI  |  手机遥控 {self._remote_url}")
            self.information_output_queue.put(
                ("UI_process_log", f"手机遥控地址: {self._remote_url}"))
            try:
                self.window.status_widget.display_message(
                    f"手机遥控已开启，点右下「手机遥控」按钮查看地址",
                    bg_color="#4cc2ff", text_color="black", auto_hide=8000)
            except Exception:
                pass

            self._remote_timer = QTimer(self.window)
            self._remote_timer.timeout.connect(self._remote_tick)
            self._remote_timer.start(100)   # 10Hz：取指令 + 推状态
        except OSError as e:
            self._remote_error = f"端口 {port} 被占用？{e}"
            logger.warning(f"手机遥控面板启动失败（端口 {port} 可能被占用）: {e}")
            self._show_remote_error()
        except Exception as e:
            self._remote_error = str(e)
            logger.warning(f"手机遥控面板启动失败: {e}")
            self._show_remote_error()

    def _show_remote_error(self):
        try:
            self.window.status_widget.display_message(
                f"手机遥控启动失败: {self._remote_error}",
                bg_color="Red", text_color="white", auto_hide=8000)
        except Exception:
            pass

    def _show_remote_dialog(self):
        """点「手机遥控」按钮弹出：地址 + 复制 + 本机试打开 + 使用说明。"""
        from PyQt5 import QtWidgets

        dlg = QtWidgets.QDialog(self.window)
        dlg.setWindowTitle("手机遥控")
        dlg.setMinimumWidth(460)
        lay = QtWidgets.QVBoxLayout(dlg)

        url = self._remote_url
        if not url:
            tip = QtWidgets.QLabel(
                "手机遥控未启动。\n\n"
                f"原因: {self._remote_error or '未知'}\n\n"
                "检查 Data/settings.json：\n"
                '  "remote_panel": true\n'
                '  "remote_port": 8765   （端口被占用就换一个）\n'
                "改完重启程序。")
            tip.setWordWrap(True)
            lay.addWidget(tip)
        else:
            title = QtWidgets.QLabel("手机连同一个 Wi-Fi，浏览器打开这个地址：")
            lay.addWidget(title)

            edit = QtWidgets.QLineEdit(url)
            edit.setReadOnly(True)
            edit.setCursorPosition(0)
            lay.addWidget(edit)

            hint = QtWidgets.QLabel(
                "· 首次启动如果弹出 Windows 防火墙提示，要选「允许访问」\n"
                "· 手机打不开：先点下面「在本机打开」确认服务是通的\n"
                "· 地址里的 t=xxxxxx 是本次启动的随机口令，重启后会变")
            hint.setWordWrap(True)
            hint.setStyleSheet("color:#8b90a0; font-size:12px;")
            lay.addWidget(hint)

            btn_row = QtWidgets.QHBoxLayout()
            btn_copy = QtWidgets.QPushButton("复制链接")
            btn_open = QtWidgets.QPushButton("在本机打开")
            btn_row.addWidget(btn_copy)
            btn_row.addWidget(btn_open)
            lay.addLayout(btn_row)

            def _copy():
                QtWidgets.QApplication.clipboard().setText(url)
                btn_copy.setText("已复制 ✓")

            def _open():
                import webbrowser
                webbrowser.open(url)

            btn_copy.clicked.connect(_copy)
            btn_open.clicked.connect(_open)

        close_btn = QtWidgets.QPushButton("关闭")
        close_btn.clicked.connect(dlg.accept)
        lay.addWidget(close_btn)

        dlg.exec_()

    def _remote_tick(self):
        """UI 线程里跑：先执行手机下发的指令，再把最新状态推上去。"""
        panel = getattr(self, "_remote", None)
        if panel is None:
            return
        for key, value in panel.pop_commands():
            try:
                self._apply_remote_command(key, value)
            except Exception as e:
                logger.warning(f"执行遥控指令失败 {key}={value!r}: {e}")
        try:
            panel.publish_state(self._remote_state())
        except Exception as e:
            logger.debug(f"推送遥控状态失败: {e}")

    def _remote_state(self) -> dict:
        """当前状态快照（手机端据此渲染）。"""
        w = self.window
        try:
            model = _project_relative(self.model_file) or str(self.model_file)
        except Exception:
            model = str(getattr(self, "model_file", ""))
        return {
            "aimbot": w.aimBotCheckBox.isChecked(),
            "side_button": w.sideButtonCheckBox.isChecked(),
            "prefer_large": w.preferLargeTargetCheckBox.isChecked(),
            "recoil": w.auxiliaryPressureGunCheckBox.isChecked(),
            "smooth_aim": w.smoothAimingCheckBox.isChecked(),
            "jump": w.jumpSuppressionCheckBox.isChecked(),
            "yolo_running": bool(getattr(self, "is_yolo_running", False)),
            "video_running": bool(getattr(self, "is_video_running", False)),
            "fps": round(float(getattr(self, "fps", 0.0) or 0.0), 1),
            "aim_active": bool(getattr(self, "_aim_active", False)),
            "recoil_active": bool(getattr(self, "_recoil_active", False)),
            "recoil_px": int(getattr(self, "_recoil_px", 0) or 0),
            "aim_speed_x": round(float(getattr(self, "lock_speed_x", 0.0)), 2),
            "aim_speed_y": round(float(getattr(self, "lock_speed_y", 0.0)), 2),
            "aim_range": int(getattr(self, "aim_range", 0) or 0),
            "recoil_strength": round(float(getattr(self, "recoil_strength", 0.0)), 2),
            "model": model,
            "proc_mode": str(getattr(self, "ProcessMode", "")),
        }

    def _apply_remote_command(self, key, value):
        """
        把手机指令落到对应的控件上。

        故意复用现有控件的 setChecked/setValue：这样会触发原有的
        stateChanged / valueChanged 槽，配置落盘、子进程同步等全链路自动生效，
        不需要在这里重复一遍业务逻辑。
        """
        w = self.window
        _checks = {
            "aimbot": w.aimBotCheckBox,
            "side_button": w.sideButtonCheckBox,
            "prefer_large": w.preferLargeTargetCheckBox,
            "recoil": w.auxiliaryPressureGunCheckBox,
            "smooth_aim": w.smoothAimingCheckBox,
            "jump": w.jumpSuppressionCheckBox,
        }
        if key in _checks:
            _checks[key].setChecked(bool(value))
            logger.info(f"[遥控] {key} → {bool(value)}")
            return

        if key == "aim_speed_x":
            w.lockSpeedXHorizontalSlider.setValue(int(round(float(value) * 10)))
        elif key == "aim_speed_y":
            w.lockSpeedYHorizontalSlider.setValue(int(round(float(value) * 10)))
        elif key == "aim_range":
            w.aimRangeHorizontalSlider.setValue(int(round(float(value))))
        elif key == "recoil_strength":
            val = max(0.0, min(30.0, float(value)))
            self.recoil_strength = val
            dlg = self.recoilAssistSetDialog
            dlg.recoilStrengthSlider.blockSignals(True)
            dlg.recoilStrengthSlider.setValue(int(val / 30.0 * 120))
            dlg.recoilStrengthSlider.blockSignals(False)
            dlg.recoilStrengthNumber.display(val)
            self.mouseMoveProssesSignal_queue.put(("recoil_strength", val))
            Config.update("recoil_strength_per_100ms", val)
        elif key == "yolo_toggle":
            # 开 YOLO 前如果预览没起来，先把它起来 —— 否则手机上只能看到黑屏，
            # 而「开启 YOLO」本身并不负责启动抓屏（那是「打开视频预览」的事）。
            if not getattr(self, "is_yolo_running", False) and not getattr(self, "is_video_running", False):
                try:
                    self.toggle_video_button()
                    logger.info("[遥控] 预览未开启，已自动启动")
                except Exception as e:
                    logger.warning(f"[遥控] 自动启动预览失败: {e}")
            self.toggle_YOLO_button()
            logger.info("[遥控] 切换 YOLO")
        elif key == "video_toggle":
            self.toggle_video_button()
            logger.info("[遥控] 切换视频预览")
        else:
            logger.debug(f"[遥控] 未知指令: {key}")
            return
        logger.info(f"[遥控] {key} → {value}")

    # ==================== 子进程看门狗 ====================
    def _start_process_watchdog(self):
        self._mouse_restart_times = []
        self._watchdog_timer = QTimer(self.window)
        self._watchdog_timer.timeout.connect(self._check_subprocesses)
        self._watchdog_timer.start(3000)

    def _check_subprocesses(self):
        """鼠标移动进程挂掉时自动重启（1 分钟内最多 3 次，防止死循环）。"""
        proc = getattr(self, "process_mouse_move", None)
        if proc is None or proc.is_alive():
            return

        now = time.time()
        self._mouse_restart_times = [t for t in self._mouse_restart_times if now - t < 60]
        if len(self._mouse_restart_times) >= 3:
            return
        self._mouse_restart_times.append(now)

        logger.error(f"鼠标移动进程已退出 (exitcode={proc.exitcode})，正在自动重启…")

        # 进程崩溃时可能正卡在「按下左键」的中间态，先把左键抬起来，
        # 否则用户松开鼠标后游戏里还在开火。
        try:
            from Module import control as _ctrl
            _mm = self.window.mobileModeQComboBox.currentText()
            _ctrl.release_left(_mm)
            logger.info(f"鼠标进程崩溃后已补发左键抬起（模式 {_mm}）")
        except Exception as _e:
            logger.warning(f"补发左键抬起失败: {_e}")
        try:
            self.floating_information_signal_queue.put_nowait(
                ("error_log", "鼠标移动进程异常退出，已自动重启（详见日志）"))
        except Exception:
            pass

        try:
            new_proc = Process(target=mouse_move_prosses,
                               args=self._mouse_move_args,
                               kwargs=self._mouse_move_kwargs)
            new_proc.daemon = True
            new_proc.start()
            self.process_mouse_move = new_proc
            self._resync_mouse_params()
            logger.info("鼠标移动进程已重启，参数已重新同步")
        except Exception as e:
            logger.error(f"重启鼠标移动进程失败: {e}")

    def _resync_mouse_params(self):
        """重启后把鼠标进程需要的参数重新推一遍。"""
        try:
            _mm = self.mouseMoveProssesSignal_queue
            payloads = [
                ("aimbot_switch_change", self.aimbot_switch),
                ("mouse_Side_Button_Witch_change", self.mouse_Side_Button_Witch),
                ("lock_key_change", self.lock_key_code),
                ("trigger_mode_change", self.trigger_mode),
                ("screen_pixels_for_360_degrees", self.screen_pixels_for_360_degrees),
                ("screen_height_pixels", self.screen_height_pixels),
                ("near_speed_multiplier", self.near_speed_multiplier),
                ("slow_zone_radius", self.slow_zone_radius),
                ("jump_detection_switch", self.jump_suppression_switch),
                ("jump_suppression_fluctuation_range", self.jump_suppression_fluctuation_range),
                ("recoil_assist_switch", self.recoil_assist_switch),
                ("recoil_strength", self.recoil_strength),
                ("recoil_jitter_px", self.recoil_jitter),
                ("recoil_start_delay_ms", self.recoil_start_delay),
                ("recoil_angle", self.recoil_angle),
                ("smooth_aim_switch", self.smooth_aim_switch),
                ("smooth_aim_alpha", self.smooth_alpha),
                ("smooth_aim_deadzone_px", self.smooth_deadzone),
                ("aim_lock_power", self.lock_power),
            ]
            for payload in payloads:
                try:
                    _mm.put(payload)
                except Exception:
                    break
        except Exception as e:
            logger.warning(f"重新同步鼠标进程参数失败: {e}")

    def _warn_if_not_admin(self):
        """未以管理员运行时给出提示（不阻断启动）。"""
        if _is_admin():
            logger.info("权限自检: 已以管理员身份运行")
            return
        logger.warning(
            "权限自检: 当前不是管理员。若游戏以管理员身份运行，Windows UIPI 会丢弃本程序"
            "注入的鼠标输入（表现为『只在软件窗口内有反应』）。建议右键以管理员身份运行。")
        try:
            self.information_output_queue.put(
                ("log_output_main", "[WARN] 当前未以管理员运行：若游戏是管理员启动，注入的鼠标会被系统丢弃"))
            self.floating_information_signal_queue.put((
                "error_log",
                "提示：当前未以管理员运行，若游戏以管理员启动将无法注入鼠标。建议右键『以管理员身份运行』"))
        except Exception:
            pass

    # TODO Rename this here and in `main`
    def _extracted_from_main_65(self, arg0, arg1):
        arg0.daemon = True
        arg0.start()
        self.information_output_queue.put(("UI_process_log", arg1))


if __name__ == '__main__':
    multiprocessing.freeze_support()
    # 单实例保护：多开会各自对同一块屏幕跑推理，GPU 被抢会明显掉帧，
    # 表现为「游戏和鼠标都变卡」。检测到已有实例就提示并退出。
    _singleton = _acquire_single_instance()
    if _singleton is None:
        logger.warning("检测到已有实例在运行，本次启动退出（多开会抢 GPU，游戏和鼠标都会卡）")
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                None,
                "RookieAI 已经在运行了。\n\n"
                "多开会让每个实例都跑一遍推理，GPU 被抢，游戏和鼠标都会变卡。",
                "RookieAI",
                0x40,   # MB_ICONINFORMATION
            )
        except Exception:
            pass
        sys.exit(0)
    app = RookieAiAPP()
    app.main()
