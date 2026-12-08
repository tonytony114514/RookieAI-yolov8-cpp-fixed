"""
make_effect.py — 生成叠加层效果图（离线，不碰屏幕）
流程：取一张全屏游戏截图 -> 裁出程序实际使用的正中 320x320 ROI -> 调 ais.exe --bmp 拿真实框
      -> 按 Overlay::Draw 的样式（体红 0x000000FF / 头绿 0x0000FF00、彩色 HUD、中心十字）画到原图上
用法：
  python tools\\make_effect.py                      # 用 shots\\cpp_hit_01.jpg
  python tools\\make_effect.py shots\\cpp_hit_03.jpg  # 指定图
  python tools\\make_effect.py a.jpg --roi 627,514   # 指定 ROI 左上角（默认居中）
"""
import os
import re
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
CPP = os.path.dirname(HERE)
EXE = os.path.join(CPP, "ais.exe")
TMP = os.path.join(HERE, "_roi_tmp.bmp")

FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"


def parse_boxes(out: str):
    boxes = []
    for line in out.splitlines():
        m = re.search(r"cls=(\d+)\s+score=([0-9.]+)\s+center=\((-?[0-9.]+),(-?[0-9.]+)\)\s+(\d+)x(\d+)", line)
        if m:
            cls, score, cx, cy, w, h = m.groups()
            boxes.append((int(cls), float(score), float(cx), float(cy), int(w), int(h)))
    m = re.search(r"最高类别分=([0-9.]+)", out)
    return boxes, (float(m.group(1)) if m else 0.0)


def run_detect(bmp_path: str):
    p = subprocess.run([EXE, "--bmp", bmp_path, "--no-aim", "--no-overlay"],
                       cwd=CPP, capture_output=True)
    txt = p.stdout.decode("utf-8", "replace")
    return parse_boxes(txt), txt


def main():
    src = os.path.join(CPP, "shots", "cpp_hit_01.jpg")
    roi_x = roi_y = None
    args = sys.argv[1:]
    i = 0
    while i < len(args):
        if args[i] == "--roi":
            roi_x, roi_y = [int(v) for v in args[i + 1].split(",")]
            i += 2
        else:
            src = args[i] if os.path.isabs(args[i]) else os.path.join(CPP, args[i])
            i += 1

    img = Image.open(src).convert("RGB")
    W, H = img.size
    roi = 320
    if roi_x is None:
        roi_x, roi_y = (W - roi) // 2, (H - roi) // 2

    crop = img.crop((roi_x, roi_y, roi_x + roi, roi_y + roi))
    crop.save(TMP)
    (boxes, top), raw = run_detect(TMP)
    if not boxes:
        print(raw)
        print("[!] 这个 ROI 里没框，换个图或换 --roi")
        return

    # ---- 叠加层样式（对齐 ais.cpp Overlay::Draw）----
    canvas = img.copy()
    d = ImageDraw.Draw(canvas, "RGBA")

    # ROI 区域外压暗，强调程序只看这一块
    d.rectangle([0, 0, W, roi_y], fill=(0, 0, 0, 120))
    d.rectangle([0, roi_y + roi, W, H], fill=(0, 0, 0, 120))
    d.rectangle([0, roi_y, roi_x, roi_y + roi], fill=(0, 0, 0, 120))
    d.rectangle([roi_x + roi, roi_y, W, roi_y + roi], fill=(0, 0, 0, 120))
    d.rectangle([roi_x, roi_y, roi_x + roi, roi_y + roi], outline=(255, 0, 255, 255), width=1)

    f_small = ImageFont.truetype(FONT_REG, 15)
    f_hud = ImageFont.truetype(FONT_BOLD, 17)

    for cls, score, cx, cy, w, h in boxes:
        x1 = roi_x + cx - w / 2.0
        y1 = roi_y + cy - h / 2.0
        x2 = roi_x + cx + w / 2.0
        y2 = roi_y + cy + h / 2.0
        col = (0, 255, 0) if cls == 1 else (0, 96, 255)   # 头绿 / 身蓝，与实际叠加层一致
        d.rectangle([x1, y1, x2, y2], outline=col, width=2)
        tag = f"{'head' if cls == 1 else 'body'} {score:.2f}"
        # 标签放在框内左上角，避免压到 HUD
        tw = d.textlength(tag, font=f_small)
        d.rectangle([x1 + 1, y1 + 1, x1 + tw + 7, y1 + 19], fill=(0, 0, 0, 190))
        d.text((x1 + 4, y1 + 2), tag, font=f_small, fill=col)

    # 中心十字（ROI 中心 = 屏幕中心）
    ccx, ccy = roi_x + roi // 2, roi_y + roi // 2
    d.line([ccx - 8, ccy, ccx + 8, ccy], fill=(0, 255, 255), width=1)
    d.line([ccx, ccy - 8, ccx, ccy + 8], fill=(0, 255, 255), width=1)

    # HUD 文本：画在 ROI 上沿外侧，别压框
    hud = f"自瞄开 61FPS 14.3ms box={len(boxes)} p={top:.2f} lum=71"
    tw = d.textlength(hud, font=f_hud)
    hx, hy = ccx - tw / 2, roi_y - 30
    d.rectangle([hx - 8, hy - 3, hx + tw + 8, hy + 23], fill=(0, 0, 0, 190))
    d.text((hx, hy), hud, font=f_hud, fill=(0, 255, 255))

    out1 = os.path.join(CPP, "shots", "effect_full.png")
    canvas.save(out1)
    # 再出一张 ROI 放大 2 倍的特写
    zoom = canvas.crop((roi_x - 40, roi_y - 40, roi_x + roi + 40, roi_y + roi + 40))
    zoom = zoom.resize((zoom.width * 2, zoom.height * 2), Image.NEAREST)
    out2 = os.path.join(CPP, "shots", "effect_zoom.png")
    zoom.save(out2)
    print(raw)
    print(f"[ok] {out1}")
    print(f"[ok] {out2}")


if __name__ == "__main__":
    main()
