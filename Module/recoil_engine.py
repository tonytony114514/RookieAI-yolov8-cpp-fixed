"""
辅助压枪引擎（纯逻辑，不碰鼠标、不碰 UI）

从 RookieAI.py 的鼠标进程里抽出来，目的是让压枪成为一块可单独测试、
单独开关的模块：它只回答一个问题 ——「这一拍该把鼠标往下/往斜下拉多少像素」。

触发条件：**物理左键按下就压**（和最早的行为一致），不再要求画面里有目标。

调用方每圈循环调一次 update()：
    eng = RecoilEngine()
    eng.press(now_ms)                 # 左键按下的那一帧
    dx, dy = eng.update(now_ms, ...)  # 之后每圈调一次，返回这一拍要注入的位移
    eng.release()                     # 左键松开
    print(eng.total_px)               # 本次按住累计下拉了多少
"""

from __future__ import annotations

import math

__all__ = ["RecoilEngine", "accumulate_single_tick"]


def accumulate_single_tick(acc_x, acc_y, jitter_acc_ms, tick_gap_ms,
                           strength_per_100ms, jitter_px, angle_deg):
    """
    单拍累积（纯函数）：把「每 100ms 拉 strength 像素」换算成这一拍的整数位移。

    返回 (dx, dy, acc_x, acc_y, jitter_acc_ms)：
    - 小数零头留在 acc_x / acc_y 里，下一拍继续累积（否则亚像素被 round 吃掉，
      强度设 2px/100ms、5ms 一拍时每拍只有 0.1px，四舍五入后永远是 0 ——
      这就是「压枪完全没效果」的老 bug）。
    - jitter 按 100ms 节奏施加，避免按住左键时鼠标一直左右飘。
    """
    if tick_gap_ms <= 0:
        return 0, 0, acc_x, acc_y, jitter_acc_ms

    # 这一拍应该拉多少（亚像素）
    share = tick_gap_ms / 100.0
    mag = max(0.0, float(strength_per_100ms)) * share

    angle = math.radians(float(angle_deg))
    step_x = mag * math.sin(angle)
    step_y = mag * math.cos(angle)

    # 抖动只作用于水平方向（弹道左右不规则），按 100ms 节奏
    if jitter_px:
        jitter_acc_ms += tick_gap_ms
        if jitter_acc_ms >= 100:
            jitter_acc_ms -= 100
            step_x += random_signed(jitter_px)

    acc_x += step_x
    acc_y += step_y

    dx = int(round(acc_x))
    dy = int(round(acc_y))
    acc_x -= dx
    acc_y -= dy
    return dx, dy, acc_x, acc_y, jitter_acc_ms


def random_signed(magnitude):
    """±magnitude 之间的随机数（抖动）。"""
    import random
    return random.uniform(-abs(magnitude), abs(magnitude))


class RecoilEngine:
    """一块可独立开关、独立测试的压枪状态机。"""

    def __init__(self):
        self.reset()

    def reset(self):
        self.pressed = False         # 当前是否处于「按住」状态
        self.press_ms = 0            # 本次按下的时刻（ms）
        self.last_tick_ms = 0        # 上一次结算的时刻
        self.acc_x = 0.0
        self.acc_y = 0.0
        self.jitter_acc_ms = 0
        self.total_px = 0            # 本次按住累计下拉（给 UI 显示）
        self.logged_press = False
        self.pending_log = None      # 交给调用方去打日志，模块自己不依赖 logger

    # ---- 生命周期 ----
    def press(self, now_ms):
        """左键按下：起算。重复调用无副作用。"""
        if not self.pressed:
            self.pressed = True
            self.press_ms = now_ms
            self.last_tick_ms = now_ms
            self.total_px = 0

    def release(self):
        """左键松开：收尾并给出总结。返回本次累计下拉。"""
        total = self.total_px
        if self.logged_press:
            self.pending_log = f"辅助压枪结束: 本次累计下拉 {total}px"
        self.reset()
        return total

    def pause(self, now_ms, reason="当前没有识别到目标"):
        """开着但这一拍不该压（比如没目标）：把计时基准推到当下，防止补拉。"""
        if self.logged_press:
            self.logged_press = False
            self.pending_log = f"辅助压枪暂停: {reason}"
        self.last_tick_ms = now_ms
        self.acc_x = 0.0
        self.acc_y = 0.0
        self.jitter_acc_ms = 0

    # ---- 每拍调用 ----
    def update(self, now_ms, strength_per_100ms, jitter_px, angle_deg, start_delay_ms):
        """
        返回这一拍要注入的 (dx, dy)。调用前必须已 press()，且开关是打开的。
        延迟未到 / 间隔太短时返回 (0, 0)。
        """
        if not self.pressed:
            return 0, 0

        if now_ms - self.press_ms < start_delay_ms:
            return 0, 0

        if not self.logged_press:
            self.logged_press = True
            self.pending_log = (
                f"辅助压枪开始: 强度 {strength_per_100ms}px/100ms"
                f" 抖动 {jitter_px}px 延迟 {start_delay_ms}ms"
                f" 角度 {angle_deg:+.0f}°")

        tick_gap = now_ms - self.last_tick_ms
        if tick_gap < 5:      # 每 5ms 最多结算一次，省 CPU
            return 0, 0

        dx, dy, self.acc_x, self.acc_y, self.jitter_acc_ms = accumulate_single_tick(
            self.acc_x, self.acc_y, self.jitter_acc_ms, tick_gap,
            strength_per_100ms, jitter_px, angle_deg)
        self.last_tick_ms = now_ms
        self.total_px += dy
        return dx, dy

    def take_log(self):
        """取走待打印的日志（取完清空）。"""
        msg, self.pending_log = self.pending_log, None
        return msg
