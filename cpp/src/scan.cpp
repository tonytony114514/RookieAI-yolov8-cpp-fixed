// scan.cpp —— 「转一圈看能不能识别到」的取证工具
// 复用 ais.cpp 的 抓屏 / 预处理 / DML 推理 / 解码，一检出框就存一张带框的 BMP。
// 用法： scan.exe [秒数] [最多存几张]
#define main ais_cli_main
#include "ais.cpp"
#undef main

#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

static void PutPx(uint8_t* bgra, int stride, int x, int y, int w, int h, uint32_t rgb)
{
    if (x < 0 || y < 0 || x >= w || y >= h) return;
    uint8_t* p = bgra + (size_t)y * stride + (size_t)x * 4;
    p[0] = (uint8_t)(rgb & 0xff);
    p[1] = (uint8_t)((rgb >> 8) & 0xff);
    p[2] = (uint8_t)((rgb >> 16) & 0xff);
}

static void DrawBox(uint8_t* bgra, int stride, int w, int h, const Box& b, uint32_t rgb, int thick = 2)
{
    int x1 = (int)b.x1, y1 = (int)b.y1, x2 = (int)b.x2, y2 = (int)b.y2;
    if (x1 > x2) { int t = x1; x1 = x2; x2 = t; }
    if (y1 > y2) { int t = y1; y1 = y2; y2 = t; }
    if (x1 < 0) x1 = 0;
    if (y1 < 0) y1 = 0;
    if (x2 > w - 1) x2 = w - 1;
    if (y2 > h - 1) y2 = h - 1;
    for (int t = 0; t < thick; ++t) {
        for (int x = x1; x <= x2; ++x) { PutPx(bgra, stride, x, y1 + t, w, h, rgb); PutPx(bgra, stride, x, y2 - t, w, h, rgb); }
        for (int y = y1; y <= y2; ++y) { PutPx(bgra, stride, x1 + t, y, w, h, rgb); PutPx(bgra, stride, x2 - t, y, w, h, rgb); }
    }
    int cx = (x1 + x2) / 2, cy = (y1 + y2) / 2;      // 中心十字
    for (int d = -4; d <= 4; ++d) { PutPx(bgra, stride, cx + d, cy, w, h, 0xff0000); PutPx(bgra, stride, cx, cy + d, w, h, 0xff0000); }
}

int main(int argc, char** argv)
{
    EnableDpiAwareness();
    double seconds = 30.0;
    int maxSave = 60;
    if (argc > 1) { double v = atof(argv[1]); if (v > 0) seconds = v; }
    if (argc > 2) { int v = atoi(argv[2]); if (v > 0) maxSave = v; }

    Config cfg;
    LoadConfig("..\\Data\\settings.json", cfg);
    std::string modelPath = cfg.model_file;
    if (ReadAll(modelPath).size() <= 1024) {
        std::string alt = "..\\" + cfg.model_file;
        if (ReadAll(alt).size() > 1024) modelPath = alt;
        else modelPath = kDefaultModel;
    }

    Capture cap;
    cap.roi = 320;
    if (!cap.Init()) { printf("[scan] 抓屏初始化失败\n"); return 1; }
    printf("[scan] %s\n", cap.info.c_str());

    Engine eng;
    if (!eng.Load(modelPath, cfg.dml_device, false, true)) return 1;   // 不用图捕获
    printf("[scan] 置信度 %.2f  ROI %d  时长 %.0fs  最多存 %d 张（F12 提前结束）\n",
           cfg.conf, cap.roi, seconds, maxSave);
    fflush(stdout);

    std::vector<float> input((size_t)3 * 320 * 320, 0.f), out;
    std::vector<int64_t> osh;
    std::vector<uint8_t> shot(320 * 320 * 4);
    int frames = 0, hitFrames = 0, saved = 0, stale = 0;
    double t0 = NowMs();
    double lastPrint = -1.0;
    while ((NowMs() - t0) / 1000.0 < seconds) {
        if (KeyDown(VK_F12)) break;
        const uint8_t* px = nullptr; int pitch = 0;
        if (!cap.Grab(&px, &pitch) || !px) { Sleep(2); continue; }
        if (cap.lastCached) { ++stale; Sleep(3); continue; }   // 复用的旧帧不算数
        Preprocess(px, pitch, 320, 320, input.data());
        for (int y = 0; y < 320; ++y) memcpy(shot.data() + (size_t)y * 1280, px + (size_t)y * pitch, 1280);
        cap.Unmap();
        if (!eng.Run(input.data(), out, osh)) break;
        float maxAny = 0.f;
        std::vector<Box> boxes;
        Decode(out, osh, cfg.conf, cfg.iou, cfg.classes, boxes, &maxAny);
        static int dbg = 0;
        if (dbg < 5) {
            double sm = 0; for (float v : input) sm += v;
            float om = 0; for (float v : out) if (v > om) om = v;
            printf("[dbg] 帧%d in_mean=%.1f out_n=%zu out_max=%.3f osh=%lld,%lld,%lld\n",
                   dbg, sm / input.size() * 255.0, out.size(), om,
                   (long long)osh[0], (long long)osh[1], (long long)osh[2]);
            fflush(stdout);
            ++dbg;
        }
        ++frames;
        if (frames % 120 == 0) {                  // 每 120 帧存一张原始 ROI，看抓屏到底跟着画面走没有
            char pn[64]; snprintf(pn, sizeof(pn), "probe_%03d.bmp", frames / 120);
            SaveBmp320(pn, shot.data(), 1280);
            printf("[probe] %s 本帧 p=%.3f 框=%zu\n", pn, maxAny, boxes.size());
            fflush(stdout);
        }
        double t = (NowMs() - t0) / 1000.0;
        if (!boxes.empty()) {
            ++hitFrames;
            for (auto& b : boxes) DrawBox(shot.data(), 1280, 320, 320, b, b.cls == 1 ? 0x00ffff : 0x00ff00);
            if (saved < maxSave) {
                char nm[64];
                snprintf(nm, sizeof(nm), "scan_%04d.bmp", ++saved);
                SaveBmp320(nm, shot.data(), 1280);
                printf("[hit t=%.1fs 帧%d] %s 框=%zu p=%.3f 分数", t, frames, nm, boxes.size(), maxAny);
                for (auto& b : boxes) printf(" %d:%.2f", b.cls, b.score);
                printf("\n");
                fflush(stdout);
            }
        } else if (t - lastPrint >= 1.0) {
            lastPrint = t;
            printf("[scan t=%.1fs 帧%d] 命中 %d  p=%.2f\n", t, frames, hitFrames, maxAny);
            fflush(stdout);
        }
        Sleep(2);
    }
    printf("[scan] 结束：有效帧 %d，命中帧 %d，存图 %d，复用旧帧跳过 %d\n", frames, hitFrames, saved, stale);
    return 0;
}
