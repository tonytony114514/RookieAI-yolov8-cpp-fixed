"""
把 Qt6 风格的 UI 枚举改写为 Qt5 能识别的格式
例如:
  QFrame::Shape::Box      -> QFrame::Box
  Qt::AlignmentFlag::AlignCenter -> Qt::AlignCenter
  Qt::Orientation::Horizontal -> Qt::Horizontal
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
UI_DIR = os.path.join(HERE, "UI")
CUSTOM_UI_DIR = os.path.join(HERE, "customLib")

# 匹配 Class::EnumType::Member 或 Member|Member|... 的组合
# 注意 set 标签里可能有多个枚举用 | 连接
pattern_three = re.compile(r'([A-Za-z_][\w]*)::([A-Z][\w]*)::([A-Z][\w]*)')

def fix_enums_in_text(text: str) -> str:
    def repl(m):
        cls, _etype, member = m.group(1), m.group(2), m.group(3)
        # 特例：QFrame::NoFrame / QFrame::Box 等直接保留 CLASS::MEMBER
        # Qt::AlignmentFlag::AlignXXX  → Qt::AlignXXX
        return f"{cls}::{member}"
    # 对于 set 标签里的多个组合：例如 A::B::C|A::B::D|A::B::E
    # pattern_three 会单独匹配每一段，所以直接 replace_all 就行
    return pattern_three.sub(repl, text)

def process_file(p):
    with open(p, "r", encoding="utf-8") as f:
        old = f.read()
    new = fix_enums_in_text(old)
    if new != old:
        # 统计修改数量
        diffs = len(pattern_three.findall(old))
        bak = p + ".qt6bak"
        if not os.path.exists(bak):
            with open(bak, "w", encoding="utf-8") as f:
                f.write(old)
        with open(p, "w", encoding="utf-8") as f:
            f.write(new)
        print(f"FIXED {diffs:3d} enums in {os.path.relpath(p, HERE)}")
    else:
        print(f"OK    no changes in {os.path.relpath(p, HERE)}")

def main():
    # 扫描目录下所有 .ui 文件
    for base in (UI_DIR, HERE, CUSTOM_UI_DIR):
        for root, dirs, files in os.walk(base):
            for fn in files:
                if fn.lower().endswith(".ui"):
                    process_file(os.path.join(root, fn))

if __name__ == "__main__":
    main()
