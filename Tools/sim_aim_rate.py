"""
「每 100ms 最多走掉误差的 45%」这条限速规则的仿真验证。

思路：不动「每帧增益」，而是限制**每 100ms 窗口内的总位移**不超过观测误差的 45%。
这样即使观测延迟 15 帧，也不会把 15 次冲动的位移叠成一个大幅过冲；
而窗口内的多次小步仍然保留，手感是连续的而不是一顿一顿。
"""
import sys

sys.path.insert(0, ".")

import numpy as np  # noqa: E402

RATE = 0.45          # 每窗口最多走误差的 45%
WINDOW = 0.10        # 窗口 100ms
GAIN = 0.22          # 单帧最大增益（与 _AIM_MAX_GAIN 一致）
MAX_STEP = 60.0


def run(delay_ms, fps=60, seconds=5.0, init=120.0, use_limit=True):
    dt = 1.0 / fps
    d = max(0, int(round(delay_ms / 1000.0 * fps)))
    err, pos = init, 0.0
    hist = [err] * max(1, d)
    win_start, win_moved = 0.0, 0.0
    over, moves = 0.0, 0
    for i in range(int(seconds * fps)):
        now = i * dt
        e_obs = hist.pop(0)
        if now - win_start >= WINDOW:
            win_start, win_moved = now, 0.0
        budget = max(0.0, RATE * abs(e_obs) - win_moved) if use_limit else 1e9
        mv = float(np.clip(e_obs * GAIN, -MAX_STEP, MAX_STEP))
        if abs(mv) > budget:
            mv = np.sign(mv) * budget
        if abs(mv) >= 0.5:
            pos += mv
            win_moved += abs(mv)
            moves += 1
        err = init - pos
        hist.append(err)
        over = max(over, -err)
    return over, moves, abs(err)


print("%-8s | %-34s | %-34s" % ("延迟", "无限速（旧）", "限速 45%/100ms（新）"))
print("-" * 84)
for d in (0, 50, 100, 150, 200, 250, 300):
    o0, m0, f0 = run(d, use_limit=False)
    o1, m1, f1 = run(d, use_limit=True)
    print("%-8s | 过冲 %8.1fpx  出手 %3d 次 | 过冲 %8.1fpx  出手 %3d 次  收敛到 %.1fpx"
          % (f"{d}ms", o0, m0, o1, m1, f1))
