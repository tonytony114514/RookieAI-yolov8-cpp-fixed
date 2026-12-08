"""
把 .ui 里散落的内联样式迁移到 UI/theme.qss（幂等，可重复运行）。

做的事：
1. 删除所有 .ui 里的 <property name="styleSheet">（否则 Qt 里控件级样式优先级高于
   app.setStyleSheet，主题会被盖掉）；
2. 去掉 redLine 的红色 PNG（改由 QSS 上色，代码里的几何动画不受影响）；
3. 把 “———YOLO设置———” 这类用破折号拼出来的分隔标题改成干净文字；
4. 修正设置抽屉的高度（621 → 585，和主窗口一致，避免底部被裁）。

用法: python Tools/migrate_ui_theme.py [--dry-run]
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

STYLE_RE = re.compile(
    # 注意必须同时处理自闭合的 <string notr="true"/>，
    # 否则正则会把后面的整个控件块一起吞掉
    r'[ \t]*<property name="styleSheet">\s*'
    r'(?:<string[^>]*/>|<string[^>]*>.*?</string>)\s*'
    r'</property>\s*\n?',
    re.DOTALL,
)
REDLINE_PIXMAP_RE = re.compile(
    r'[ \t]*<property name="pixmap">\s*<pixmap>[^<]*</pixmap>\s*</property>\s*\n?',
    re.DOTALL,
)
REDLINE_SCALED_RE = re.compile(
    r'[ \t]*<property name="scaledContents">\s*<bool>true</bool>\s*</property>\s*\n?',
    re.DOTALL,
)


def patch_text(text, is_main):
    before = text
    text = STYLE_RE.sub("", text)

    if is_main:
        # redLine：去掉红图，交给 QSS 上色
        m = re.search(r'(<widget class="QLabel" name="redLine">)(.*?)(</widget>)', text, re.DOTALL)
        if m:
            body = REDLINE_PIXMAP_RE.sub("", m.group(2))
            body = REDLINE_SCALED_RE.sub("", body)
            text = text[:m.start(2)] + body + text[m.end(2):]

        # 分隔标题
        text = text.replace("———————————YOLO设置———————————", "YOLO 设置")
        text = text.replace("———————————软件设置———————————", "软件设置")

        # 抽屉高度对齐主窗口
        m = re.search(r'(<widget class="QWidget" name="settingsPanel"[^>]*>.*?<rect>)(.*?)(</rect>)', text, re.DOTALL)
        if m:
            rect = m.group(2)
            new_rect = re.sub(r"<height>\d+</height>", "<height>585</height>", rect, count=1)
            text = text[:m.start(2)] + new_rect + text[m.end(2):]

    return text, text != before


def main():
    dry = "--dry-run" in sys.argv
    targets = []
    for base in (os.path.join(HERE, "UI"), os.path.join(HERE, "customLib")):
        for root, _dirs, files in os.walk(base):
            for fn in files:
                if fn.lower().endswith(".ui"):
                    targets.append(os.path.join(root, fn))

    for path in sorted(targets):
        is_main = os.path.basename(path) == "RookieAiWindow.ui"
        with open(path, "r", encoding="utf-8") as f:
            old = f.read()
        new, changed = patch_text(old, is_main)
        rel = os.path.relpath(path, HERE)
        if not changed:
            print(f"OK    {rel}")
            continue
        n_styles = len(STYLE_RE.findall(old)) - len(STYLE_RE.findall(new))
        print(f"PATCH {rel}  (removed {n_styles} inline styleSheet)")
        if not dry:
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(new)


if __name__ == "__main__":
    main()
