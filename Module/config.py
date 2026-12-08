import os
from pathlib import Path
import sys
from typing import Any
import json

Root = Path(os.path.realpath(sys.argv[0])).parent


class Config:
    # 运行时缓存：首次读取后保存在这里，避免每次读文件
    content: dict | None = None

    default = {
        "log_level": "info",
        "confidence": 0.3,
        # 模型与类别
        "model_file": "new/20260406_v8s_416.onnx",
        "target_class": "0,1",
        # 自瞄主开关与热键
        "aimBot": True,
        "mouse_Side_Button_Witch": True,
        "lockKey": "VK_XBUTTON1",                     # 瞄准热键：鼠标侧键（X1=后退键，0x05）；右键留给游戏开镜
        "triggerType": "按下",                         # 按下 / Shift+按下 / 切换
        # 瞄准参数
        "aim_range": 150,
        "aim_speed_x": 6.7,
        "aim_speed_y": 8.3,
        "offset_centery": 0.75,
        "offset_centerx": 0.0,
        # 游戏灵敏度（每 360° 水平像素 / 每 180° 垂直像素）
        "screen_pixels_for_360_degrees": 6550,
        "screen_height_pixels": 3220,
        "near_speed_multiplier": 2.5,
        "slow_zone_radius": 0,
        "mouseMoveMode": "win32",
        "lockSpeed": 5.5,
        # 跳变抑制
        "jump_suppression_switch": False,
        "jump_suppression_fluctuation_range": 18,
        # 进程/窗口选项
        "ProcessMode": "single_process",
        "window_always_on_top": False,
        # 压枪 / 平滑瞄准 统一配置
        # 辅助压枪：按住左键开火期间周期性下拉鼠标（模拟压枪）
        "recoil_assist_switch": False,                # 辅助压枪主开关
        "recoil_strength_per_100ms": 12.0,             # 每 100ms 下拉像素 0~6
        "recoil_jitter_px": 2,                        # 水平随机抖动像素 0~40
        "recoil_start_delay_ms": 20,                  # 开火后多少 ms 才开始下拉 0~500
        # 压枪总开关的热键（名称形式，点压枪设置里的按钮可改；留空=不启用热键）
        "recoil_hotkey": "VK_F8",
        # 平滑瞄准：对 move_x/move_y 做指数移动平均 EMA
        "smooth_aim_switch": True,                    # 平滑瞄准主开关（默认开，防瞬移）
        "smooth_aim_alpha": 0.28,                     # EMA 系数 α: 0.05~0.60，越小越柔和越大越利索
        "smooth_aim_deadzone_px": 1,                  # 小于这个像素的微抖直接忽略
        "aim_lock_power": 1.6,                        # 锁定力度倍数: 0.6~2.0，越大锁得越快
        # YOLO 推理设备（auto / cpu / "0" / "0,1" / "cuda:0"）
        "yolo_device": "auto",
        # .onnx 模型是否使用内置快速推理引擎（绕过 ultralytics 的前后处理，快 4~10 倍）
        "fast_onnx": True,
        # ONNX Runtime CPU 线程数（实测 2 最快，开多了反而慢）
        "ort_threads": 2,
        # 优先瞄准检测框最大的目标（框越大＝距离越近）；False 则瞄准离准星最近的
        "prefer_large_target": False,
        # 跳变抑制：检测到目标突然远离后，暂停瞄准多少毫秒再自动恢复
        "jump_suppress_ms": 200,
        # 手机遥控面板（局域网浏览器控制）：开关 + 端口
        "remote_panel": True,
        "remote_port": 8765
    }

    @classmethod
    def read(cls) -> dict:
        try:
            os.makedirs(Root / "Data", exist_ok=True)
            with open(Root / "Data" / "settings.json", "r", encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return cls.default

    @classmethod
    def get(cls, key: str, default: Any = None) -> Any:
        """
        获取配置项的值，如果不存在则返回默认值。

        :param key: 配置项的键
        :param default: 默认值
        :return: 返回配置项的值，类型可能是 int, str, list, float 或 bool
        """
        if cls.content is None:
            cls.content = cls.read()  # 读取配置文件
        if default is not None:
            return cls.content.get(key, default)
        return cls.content.get(key, cls.default.get(key))

    @classmethod
    def update(cls, key: str, value: Any) -> None:
        if cls.content is None:
            cls.content = cls.read()
        cls.content[key] = value
        cls.save()

    @classmethod
    def delete(cls, key: str) -> None:
        if cls.content is None:
            cls.content = cls.read()
        if key in cls.content:
            del cls.content[key]
            cls.save()

    @classmethod
    def save(cls) -> None:
        if cls.content is None:
            cls.content = cls.read()
        with open(Root / "Data" / "settings.json", "w", encoding="utf8") as f:
            f.write(json.dumps(cls.content, ensure_ascii=False, indent=4))
