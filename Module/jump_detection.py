# jump_detection.py
#
# 注意：这里原来直接用了 logger 却没有 import，
# 一调用就抛 NameError: name 'logger' is not defined。
# 调用点在 mouse_move_prosses 的 should_move 分支里，异常会把整个
# 鼠标移动进程带走（自瞄和压枪同时失效），排查时极具误导性。
from Module.logger import logger


def is_target_jump(offset_distance, last_offset_distance,
                   jump_detection_switch, fluctuation_range):
    """
    判断这一帧的偏移是否是「跳变」（通常意味着锁到了另一个目标）。

    参数:
    - offset_distance:      当前目标离准星的距离（像素）
    - last_offset_distance: 上一帧的距离
    - jump_detection_switch: 跳变检测开关
    - fluctuation_range:    允许的正常波动（像素）

    返回:
    - True 表示发生了跳变
    """
    if not jump_detection_switch:
        return False
    if last_offset_distance is None:
        return False
    try:
        jumped = float(offset_distance) > float(last_offset_distance) + float(fluctuation_range)
    except Exception:
        return False
    if jumped:
        logger.debug(f"目标跳变: {last_offset_distance} → {offset_distance} "
                     f"(阈值 +{fluctuation_range})")
    return jumped


def check_target_switching(offset_distance, last_offset_distance, jump_detection_switch,
                           fluctuation_range, target_switching):
    """
    兼容旧接口：返回「本帧是否发生跳变」。

    ⚠ 旧实现有个致命问题：一旦判定为跳变就把 target_switching 锁成 True，
    而函数开头又有 `if ... and not target_switching` —— 只要状态锁上，
    后面每一帧都不再判断，于是「抑制一次之后就再也不自瞄，
    必须松开热键重按才能恢复」。
    现在改成无状态判断：每次调用都重新评估，
    暂停多久由调用方按时间控制（见 mouse_move_prosses 里的 _jump_resume_at）。
    """
    _ = target_switching          # 仅为兼容旧签名，实际不再使用
    return is_target_jump(offset_distance, last_offset_distance,
                          jump_detection_switch, fluctuation_range)
