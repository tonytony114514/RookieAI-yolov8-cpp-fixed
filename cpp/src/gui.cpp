// aisgui.cpp —— C++ 版调参台，界面一比一复刻 Python 版（RookieAI）
// 纯 Win32 / GDI 自绘，无第三方 UI 库；引擎部分直接复用 ais.cpp
#define main ais_cli_main
#include "ais.cpp"
#undef main

#include <windows.h>
#include <windowsx.h>
#include <commdlg.h>
#include <cmath>
#include <string>
#include <vector>
#include <deque>
#include <mutex>
#include <thread>
#include <atomic>
#include <cstdio>

// ============================================================ 基础工具
static volatile int gStage = 0;
static FILE* gLog = nullptr;
static std::mutex gLogMx;

static void Log(const char* fmt, ...) {
    char buf[2048];
    va_list ap; va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    std::lock_guard<std::mutex> lk(gLogMx);
    if (gLog) { fputs(buf, gLog); fputc('\n', gLog); fflush(gLog); }
}

static std::wstring WFromU8(const std::string& s) {
    if (s.empty()) return L"";
    int n = MultiByteToWideChar(CP_UTF8, 0, s.c_str(), (int)s.size(), nullptr, 0);
    std::wstring w(n, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.c_str(), (int)s.size(), &w[0], n);
    return w;
}

static std::string U8FromW(const std::wstring& w) {
    if (w.empty()) return "";
    int n = WideCharToMultiByte(CP_UTF8, 0, w.c_str(), (int)w.size(), nullptr, 0, nullptr, nullptr);
    std::string s(n, '\0');
    WideCharToMultiByte(CP_UTF8, 0, w.c_str(), (int)w.size(), &s[0], n, nullptr, nullptr);
    return s;
}

static std::string ResolveConfigPath() {
    const char* cands[] = { "..\\Data\\settings.json", "Data\\settings.json", "settings.json" };
    for (const char* c : cands) {
        FILE* f = FOpenUtf8(c, "rb");
        if (f) { fclose(f); return c; }
    }
    return "..\\Data\\settings.json";
}

// ============================================================ 配色（对齐 Python 深色主题）
static const COLORREF C_BG       = RGB(0x14, 0x15, 0x18);
static const COLORREF C_PANEL    = RGB(0x1d, 0x1e, 0x22);
static const COLORREF C_PANEL2   = RGB(0x22, 0x23, 0x28);
static const COLORREF C_FRAME    = RGB(0x24, 0x26, 0x2b);
static const COLORREF C_LINE     = RGB(0x2c, 0x2e, 0x34);
static const COLORREF C_TEXT     = RGB(0xd6, 0xd8, 0xdc);
static const COLORREF C_TEXT_DIM = RGB(0x8a, 0x8f, 0x97);
static const COLORREF C_ACCENT   = RGB(0x3f, 0xa9, 0xff);
static const COLORREF C_ACCENT_D = RGB(0x1b, 0x6f, 0xb8);
static const COLORREF C_GOOD     = RGB(0x4a, 0xde, 0x80);
static const COLORREF C_WARN     = RGB(0xf5, 0xa6, 0x23);
static const COLORREF C_BAD      = RGB(0xef, 0x44, 0x44);
static const COLORREF C_GROOVE   = RGB(0x33, 0x36, 0x3c);
static const COLORREF C_BOXBG    = RGB(0x11, 0x12, 0x15);
static const COLORREF C_LOGTXT   = RGB(0x8f, 0x96, 0x9e);

// ============================================================ 控件 id
enum {
    ID_TAB_ADV = 100, ID_TAB_BASIC, ID_TAB_INFO,
    ID_CHK_AIM, ID_CHK_SIDE, ID_COMBO_TRIGGER, ID_BTN_HOTKEY,
    ID_CHK_RECOIL, ID_BTN_RECOILCFG, ID_CHK_SMOOTH, ID_BTN_SMOOTHCFG, ID_CHK_PREFAST,
    ID_SLD_SPDX, ID_SLD_SPDY, ID_SLD_RANGE,
    ID_CHK_OVERLAY, ID_SLD_CONF, ID_SLD_IOU, ID_COMBO_TARGET, ID_SLD_FPS,
    ID_BTN_MODEL, ID_BTN_SAVE, ID_BTN_RELOAD, ID_SLD_LOCKPOWER, ID_SLD_CPP,
    ID_BTN_REMOTE, ID_BTN_PREVIEW, ID_BTN_YOLO, ID_BTN_GEAR,
};

struct Hit { int id; RECT rc; };
struct Slider { int id; RECT rc; float mn, mx; float* val; int dec; float step; };

// ============================================================ 运行时状态
struct Stat {
    double fps = 0, cap = 0, pre = 0, inf = 0, post = 0, aim = 0, tot = 0;
    int boxes = 0, target = -1;
    float maxAny = 0, lum = 0;
    bool locked = false;
    std::string capInfo;
};

static std::atomic<bool> gRunning{ false };
static std::atomic<bool> gAimOn{ true };
static std::atomic<bool> gPreviewOn{ true };
static std::atomic<bool> gReload{ false };
static std::atomic<bool> gOverlayOn{ true };

static std::mutex gCfgMx;
static Config gCfg;
static std::mutex gStatMx;
static Stat gStat;
static std::atomic<bool> gNarrowPerson{ false };   // 80 类 COCO 模型：只认类 0(人)

static std::mutex gPrevMx;
static std::vector<uint8_t> gPreview;     // 320*320*3 BGR，已画框

// 四个日志框（0 UI / 1 抓屏 / 2 推理 / 3 自瞄）
static std::mutex gLogQMx;
static std::deque<std::string> gLogs[4];
static void PushLog(int ch, const std::string& line) {
    std::lock_guard<std::mutex> lk(gLogQMx);
    auto& q = gLogs[ch];
    q.push_back(line);
    while (q.size() > 300) q.pop_front();
}

static int gTab = 1;            // 0 高级 / 1 基础 / 2 信息
static bool gCapturingKey = false;
static std::string gCfgPath;
static std::string gCapInfo = "未启动";
static float gFpsLimitF = 240.f;

static void SaveConfigToJson();

static HWND gMain = nullptr;
static HFONT gFontUI = nullptr, gFontSm = nullptr, gFontTab = nullptr, gFontMono = nullptr;
static std::vector<Hit> gHits;
static std::vector<Slider> gSliders;
static int gDragId = -1;

// ============================================================ 绘图小工具
static void FillRound(HDC dc, RECT r, int rad, COLORREF fill, COLORREF border = (COLORREF)-1) {
    HBRUSH br = CreateSolidBrush(fill);
    HPEN pn = CreatePen(PS_SOLID, 1, border == (COLORREF)-1 ? fill : border);
    HGDIOBJ ob = SelectObject(dc, br), op = SelectObject(dc, pn);
    RoundRect(dc, r.left, r.top, r.right, r.bottom, rad, rad);
    SelectObject(dc, ob); SelectObject(dc, op);
    DeleteObject(br); DeleteObject(pn);
}

static void FillRectC(HDC dc, RECT r, COLORREF fill) {
    HBRUSH br = CreateSolidBrush(fill);
    FillRect(dc, &r, br);
    DeleteObject(br);
}

static void Text(HDC dc, HFONT f, COLORREF col, RECT r, const std::wstring& s,
    UINT fmt = DT_LEFT | DT_VCENTER | DT_SINGLELINE) {
    HGDIOBJ of = SelectObject(dc, f);
    SetTextColor(dc, col);
    SetBkMode(dc, TRANSPARENT);
    DrawTextW(dc, s.c_str(), (int)s.size(), &r, fmt);
    SelectObject(dc, of);
}

static void TextA(HDC dc, HFONT f, COLORREF col, RECT r, const std::string& s, UINT fmt = DT_LEFT | DT_VCENTER | DT_SINGLELINE) {
    Text(dc, f, col, r, WFromU8(s), fmt);
}

static void W2(char* out, size_t n, const wchar_t* fmt, ...) {
    (void)out; (void)n; (void)fmt;
}
static std::string F1(double v, int dec = 1) {
    char b[64];
    if (dec == 0) snprintf(b, sizeof b, "%.0f", v);
    else if (dec == 2) snprintf(b, sizeof b, "%.2f", v);
    else snprintf(b, sizeof b, "%.1f", v);
    return b;
}

// ============================================================ 参数滑条集合
struct PageSliders { std::vector<Slider> items; };

static void AddSlider(int id, int x, int y, int w, int h, float mn, float mx, float* v, int dec, float step = 0.f) {
    gSliders.push_back(Slider{ id, RECT{ x, y, x + w, y + h }, mn, mx, v, dec, step });
}
static void AddHit(int id, RECT r) { gHits.push_back(Hit{ id, r }); }
static void AddHit(int id, int x, int y, int w, int h) { AddHit(id, RECT{ x, y, x + w, y + h }); }

static void DrawCheck(HDC dc, int x, int y, bool on, const std::wstring& label, COLORREF text = C_TEXT) {
    RECT box{ x, y + 3, x + 14, y + 17 };
    FillRound(dc, box, 6, on ? C_ACCENT : C_BOXBG, on ? C_ACCENT : C_LINE);
    if (on) {
        HPEN pen = CreatePen(PS_SOLID, 2, RGB(255, 255, 255));
        HGDIOBJ op = SelectObject(dc, pen);
        MoveToEx(dc, x + 4, y + 10, nullptr);
        LineTo(dc, x + 7, y + 13);
        LineTo(dc, x + 11, y + 6);
        SelectObject(dc, op); DeleteObject(pen);
    }
    RECT tr{ x + 21, y, x + 21 + 260, y + 20 };
    Text(dc, gFontUI, text, tr, label);
}

static void DrawSymbol(HDC dc, int x, int y, int size, int kind, COLORREF col) {
    HPEN pen = CreatePen(PS_SOLID, 1, col);
    HGDIOBJ op = SelectObject(dc, pen);
    HGDIOBJ ob = SelectObject(dc, GetStockObject(NULL_BRUSH));
    if (kind == 0) {
        Arc(dc, x, y, x + size, y + size, x, y + size / 2, x + size / 2, y);
    }
    else {
        int cx = x + size / 2, cy = y + size / 2;
        Rectangle(dc, x + 2, y + 2, x + size - 2, y + size - 2);
        MoveToEx(dc, cx - 3, cy, nullptr); LineTo(dc, cx + 3, cy);
        MoveToEx(dc, cx, cy - 3, nullptr); LineTo(dc, cx, cy + 3);
    }
    SelectObject(dc, ob);
    SelectObject(dc, op);
    DeleteObject(pen);
}

static void DrawSlider(HDC dc, const Slider& s) {
    int cy = (s.rc.top + s.rc.bottom) / 2;
    RECT gr{ s.rc.left, cy - 2, s.rc.right, cy + 2 };
    FillRound(dc, gr, 4, C_GROOVE);
    float v = *s.val;
    if (v < s.mn) v = s.mn;
    if (v > s.mx) v = s.mx;
    float t = (s.mx > s.mn) ? (v - s.mn) / (s.mx - s.mn) : 0.f;
    int hx = s.rc.left + (int)(t * (s.rc.right - s.rc.left));
    if (hx > s.rc.left) {
        RECT fr{ s.rc.left, cy - 2, hx, cy + 2 };
        FillRound(dc, fr, 4, C_ACCENT);
    }
    RECT knob{ hx - 7, cy - 7, hx + 7, cy + 7 };
    FillRound(dc, knob, 14, RGB(0xf2, 0xf4, 0xf7), C_ACCENT_D);
}

static void DrawLcd(HDC dc, int x, int y, int w, int h, const std::string& s) {
    RECT r{ x, y, x + w, y + h };
    FillRound(dc, r, 6, C_BOXBG, C_LINE);
    RECT tr{ x + 4, y, x + w - 6, y + h };
    TextA(dc, gFontSm, RGB(0xd8, 0xdb, 0xdf), tr, s, DT_RIGHT | DT_VCENTER | DT_SINGLELINE);
}

static void DrawCombo(HDC dc, int x, int y, int w, int h, const std::wstring& cur) {
    RECT r{ x, y, x + w, y + h };
    FillRound(dc, r, 6, C_PANEL2, C_LINE);
    RECT tr{ x + 10, y, x + w - 22, y + h };
    Text(dc, gFontUI, C_TEXT, tr, cur);
    int cx = x + w - 14, cy = y + h / 2;
    POINT p[3] = { {cx - 4, cy - 2}, {cx + 4, cy - 2}, {cx, cy + 3} };
    HBRUSH br = CreateSolidBrush(C_TEXT_DIM);
    HGDIOBJ ob = SelectObject(dc, br);
    HGDIOBJ op = SelectObject(dc, GetStockObject(NULL_PEN));
    Polygon(dc, p, 3);
    SelectObject(dc, ob); SelectObject(dc, op);
    DeleteObject(br);
}

static void DrawBtn(HDC dc, RECT r, const std::wstring& label, bool accent = false, bool disabled = false) {
    COLORREF bg = disabled ? RGB(0x20, 0x21, 0x25) : (accent ? C_ACCENT : C_PANEL2);
    COLORREF bd = disabled ? C_LINE : (accent ? C_ACCENT : C_LINE);
    FillRound(dc, r, 10, bg, bd);
    COLORREF tc = disabled ? C_TEXT_DIM : (accent ? RGB(0x08, 0x14, 0x22) : C_TEXT);
    Text(dc, gFontUI, tc, r, label, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
}

static void DrawSectionLabel(HDC dc, int x, int y, const std::wstring& s) {
    RECT r{ x, y, x + 320, y + 18 };
    Text(dc, gFontSm, C_TEXT_DIM, r, s);
}

static void DrawBadge(HDC dc, int x, int y, bool active, const std::wstring& txt) {
    RECT r{ x, y, x + 104, y + 26 };
    FillRound(dc, r, 13, RGB(0x20, 0x22, 0x26), C_LINE);
    RECT dr{ x + 10, y + 9, x + 20, y + 19 };
    FillRound(dc, dr, 10, active ? C_GOOD : RGB(0x5a, 0x5f, 0x67));
    RECT tr{ x + 24, y, x + 100, y + 26 };
    Text(dc, gFontSm, active ? C_TEXT : C_TEXT_DIM, tr, txt);
}

static void DrawLogBox(HDC dc, int ch, int x, int y, int w, int h) {
    RECT r{ x, y, x + w, y + h };
    FillRound(dc, r, 8, C_BOXBG, C_LINE);
    std::vector<std::string> lines;
    {
        std::lock_guard<std::mutex> lk(gLogQMx);
        for (auto& s : gLogs[ch]) lines.push_back(s);
    }
    int lineH = 15, maxLines = (h - 10) / lineH;
    int start = (int)lines.size() > maxLines ? (int)lines.size() - maxLines : 0;
    int yy = y + 5;
    for (int i = start; i < (int)lines.size(); ++i) {
        RECT tr{ x + 7, yy, x + w - 7, yy + lineH };
        TextA(dc, gFontMono, C_LOGTXT, tr, lines[i], DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS);
        yy += lineH;
    }
}

// ============================================================ 后台工作线程
struct Worker {
    std::thread th;
    void Start() {
        if (gRunning) return;
        gRunning = true;
        th = std::thread([this] { Loop(); });
    }
    void Stop() {
        gRunning = false;
        if (th.joinable()) th.join();
    }

    void Loop() {
        Config cfg;
        { std::lock_guard<std::mutex> lk(gCfgMx); cfg = gCfg; }

        PushLog(1, "[抓屏] 正在初始化…");
        Capture cap;
        if (!cap.Init()) { PushLog(1, "[抓屏] 初始化失败（DXGI/GDI 都没起来）"); gRunning = false; return; }

        std::string model = ResolveModelPath(cfg.model_file);
        if (model.empty()) {
            PushLog(1, "[推理] 找不到模型：请把 320 的 onnx 放到 models\\yolov8n_320.onnx，或在界面里选模型");
            gRunning = false; return;
        }
        if (model != cfg.model_file) PushLog(2, "[推理] 配置里的模型读不到，改用 " + model);
        PushLog(2, "[推理] 加载模型 " + model);
        Engine eng;
        if (!eng.Load(model, cfg.dml_device, false, true)) {   // 关掉 DML 图捕获：否则输出冻在第一帧
            PushLog(2, "[推理] 模型加载失败");
            gRunning = false; return;
        }
        // 和 ais.exe 一致：非 320 模型回退到内置 320 模型，否则预处理张量长度对不上 -> 永远 0 框
        if (eng.InputSide() != 320) {
            std::string alt = ExeDirPath() + "\\models\\" + kBundledModel;
            PushLog(1, "[推理] 模型输入不是 320，回退 " + alt);
            if (!(FileSizeAt(alt) > 1024 && eng.Load(alt, cfg.dml_device, false, true) && eng.InputSide() == 320)) {
                PushLog(1, "[推理] 没有可用 320 模型"); gRunning = false; return;
            }
        }
        // COCO 80 类模型里类 1 是 bicycle，不是"头"：多类别选择会乱套，收窄成只认人
        if (eng.NumClasses() >= 80) {
            gNarrowPerson = true;
            PushLog(2, "[推理] 80 类 COCO 模型：目标类别收窄为 0(人)");
        }
        AimController aim; aim.cfg = &cfg;

        Overlay ov;
        int roi = 320;
        int offX = GetSystemMetrics(SM_CXSCREEN) / 2 - roi / 2;
        int offY = GetSystemMetrics(SM_CYSCREEN) / 2 - roi / 2;
        if (gOverlayOn) ov.Init(offX, offY, roi, roi);

        std::vector<float> input(3 * roi * roi);
        std::vector<float> out;
        std::vector<int64_t> oshape;
        std::vector<Box> boxes;
        std::vector<uint8_t> prev(roi * roi * 3);

        long long frames = 0, fpsN = 0;
        double tStat = NowMs(), fpsT = NowMs();
        double sumCap = 0, sumPre = 0, sumInf = 0, sumPost = 0, sumAim = 0, sumTot = 0;
        int sumBoxes = 0;

        while (gRunning) {
            if (gReload) {
                gReload = false;
                std::lock_guard<std::mutex> lk(gCfgMx);
                float spd = gCfg.aim_speed;
                cfg = gCfg; cfg.aim_speed = spd;
                PushLog(2, "[推理] 配置已重载");
            }
            { std::lock_guard<std::mutex> lk(gCfgMx); cfg.conf = gCfg.conf; cfg.iou = gCfg.iou; cfg.aim_range = gCfg.aim_range;
              cfg.lock_speed = gCfg.lock_speed; cfg.lock_power = gCfg.lock_power; cfg.classes = gCfg.classes;
              cfg.recoil = gCfg.recoil; cfg.recoil_strength = gCfg.recoil_strength;
              cfg.recoil_delay_ms = gCfg.recoil_delay_ms; cfg.recoil_angle_deg = gCfg.recoil_angle_deg;
              cfg.lock_key = gCfg.lock_key; cfg.counts_per_pixel = gCfg.counts_per_pixel; }
            if (gNarrowPerson && cfg.classes.size() > 1) cfg.classes.assign(1, 0);   // COCO 模型只认人

            double t0 = NowMs();
            const uint8_t* px = nullptr; int pitch = 0;
            gStage = 10;
            if (!cap.Grab(&px, &pitch)) { if (gRunning) Sleep(4); continue; }
            if (frames == 20 && !cap.useGdi && !cap.MatchesGdi(px, pitch)) cap.SwitchToGdi();
            double t1 = NowMs();
            if (cap.lastCached) Sleep(4);

            gStage = 20;
            Preprocess(px, pitch, roi, roi, input.data());
            double t2 = NowMs();

            gStage = 30;
            if (!eng.Run(input.data(), out, oshape)) { Sleep(2); continue; }
            double t3 = NowMs();

            float maxAny = 0.f;
            boxes.clear();
            gStage = 40;
            Decode(out, oshape, cfg.conf, cfg.iou, cfg.classes, boxes, &maxAny);
            double t4 = NowMs();

            float cx = roi * 0.5f, cy = roi * 0.5f;
            TargetPick tp = SelectTarget(boxes, cx, cy, cfg.aim_range, -1, 0.f);

            static bool lockPrev = false;
            int lk = VkFromName(cfg.lock_key);
            bool lockNow = (lk && KeyDown(lk));
            if (lockNow && !lockPrev) gAimOn = !gAimOn;
            lockPrev = lockNow;

            double t5 = NowMs();
            gStage = 50;
            if (gAimOn) {
                aim.Step(tp, (float)(t3 - t2) / 1000.f, lockNow);
                if (cfg.recoil) aim.Recoil((float)(t3 - t2) / 1000.f);
            }

            // 预览
            gStage = 70;
            if (frames % 2 == 0) {
                for (int y = 0; y < roi; ++y) {
                    const uint8_t* s = px + (size_t)y * pitch;
                    uint8_t* d = prev.data() + (size_t)y * roi * 3;
                    for (int x = 0; x < roi; ++x) { d[x * 3 + 0] = s[x * 4 + 0]; d[x * 3 + 1] = s[x * 4 + 1]; d[x * 3 + 2] = s[x * 4 + 2]; }
                }
                static const COLORREF pal[6] = { RGB(0,255,0), RGB(255,220,0), RGB(0,200,255), RGB(255,120,0), RGB(200,0,255), RGB(255,255,255) };
                for (size_t i = 0; i < boxes.size(); ++i) {
                    const Box& b = boxes[i];
                    int x1 = (int)b.x1, y1 = (int)b.y1, x2 = (int)b.x2, y2 = (int)b.y2;
                    bool tgt = ((int)i == tp.idx);
                    uint8_t r = 0, g = 255, bl = 0;
                    if (tgt) { r = 255; g = 60; bl = 60; }
                    auto setp = [&](int x, int y) {
                        if (x < 0 || y < 0 || x >= roi || y >= roi) return;
                        uint8_t* p = prev.data() + ((size_t)y * roi + x) * 3;
                        p[0] = bl; p[1] = g; p[2] = r;
                    };
                    for (int x = x1; x <= x2; ++x) { setp(x, y1); setp(x, y2); }
                    for (int y = y1; y <= y2; ++y) { setp(x1, y); setp(x2, y); }
                }
                float lum = QuickLum(px, pitch, roi);
                {
                    // 注意：不能 swap——swap 后 prev 会拿到 UI 侧的旧缓冲（可能长度不符），
                    // 下一帧按 320*320*3 写就越界了
                    std::lock_guard<std::mutex> lk(gPrevMx);
                    if (gPreview.size() != prev.size()) gPreview.resize(prev.size());
                    memcpy(gPreview.data(), prev.data(), prev.size());
                }
                { std::lock_guard<std::mutex> sl(gStatMx); gStat.lum = lum; }
            }

            gStage = 60;
            if (gOverlayOn) ov.Draw(boxes, tp, 0, 0, cx, cy, gAimOn, maxAny, 0.f);

            double t6 = NowMs();
            sumCap += t1 - t0; sumPre += t2 - t1; sumInf += t3 - t2; sumPost += t4 - t3;
            sumAim += t6 - t5; sumTot += t6 - t0;
            sumBoxes += (int)boxes.size();
            ++frames; ++fpsN;

            double now = NowMs();
            if (now - tStat >= 1000.0) {
                std::lock_guard<std::mutex> lk(gStatMx);
                double n = (double)fpsN;
                gStat.fps = n * 1000.0 / (now - fpsT);
                gStat.cap = sumCap / n; gStat.pre = sumPre / n; gStat.inf = sumInf / n;
                gStat.post = sumPost / n; gStat.aim = sumAim / n; gStat.tot = sumTot / (n * 1.0) ;
                gStat.tot = sumTot / n;
                gStat.boxes = (int)(sumBoxes / n);
                gStat.target = tp.idx;
                gStat.maxAny = maxAny;
                gStat.locked = aim.locked;
                char bl[320];
                snprintf(bl, sizeof bl, "[perf] %.0f FPS | 抓 %.1f 预 %.2f 推 %.2f 后 %.2f 瞄 %.2f 总 %.2f ms | 框 %d p=%.2f",
                    gStat.fps, gStat.cap, gStat.pre, gStat.inf, gStat.post, gStat.aim, gStat.tot, gStat.boxes, gStat.maxAny);
                PushLog(2, bl);
                // 连续没检出时给一句人话，省得以为是程序坏了
                static int zeroSec = 0;
                if (gStat.boxes > 0) zeroSec = 0; else ++zeroSec;
                if (zeroSec == 5) {
                    char tip[320];
                    snprintf(tip, sizeof tip,
                             "[提示] 准星区连续 5 秒没检出（最高分 p=%.2f，亮度 %.0f）。先看："
                             "1) 窗口有没有挡住屏幕正中 2) 游戏是否全屏独占（改无边框）3) 高级页把置信度调到 0.15 试试",
                             gStat.maxAny, gStat.lum);
                    PushLog(2, tip);
                }
                tStat = now; fpsT = now;
                sumCap = sumPre = sumInf = sumPost = sumAim = sumTot = 0; sumBoxes = 0; fpsN = 0;
            }
            { std::lock_guard<std::mutex> sl(gStatMx); gStat.capInfo = cap.useGdi ? "GDI BitBlt" : "DXGI 桌面复制"; gCapInfo = gStat.capInfo; }
        }
        PushLog(1, "[抓屏] 已停止");
        gRunning = false;
    }
};

static Worker gWorker;

// ============================================================ 布局（坐标来自 Python 界面 dump）
static const int UIW = 1290, UIH = 585;

static void BuildHits() {
    gHits.clear(); gSliders.clear();
    AddHit(ID_TAB_ADV, 570, 22, 75, 34);
    AddHit(ID_TAB_BASIC, 660, 22, 85, 34);
    AddHit(ID_TAB_INFO, 760, 22, 95, 34);
    AddHit(ID_BTN_REMOTE, 410, 530, 110, 51);
    AddHit(ID_BTN_PREVIEW, 540, 530, 141, 51);
    AddHit(ID_BTN_YOLO, 690, 530, 141, 51);
    AddHit(ID_BTN_GEAR, 840, 530, 51, 51);

    if (gTab == 1) {
        AddHit(ID_CHK_AIM, 545, 68, 135, 26);
        AddHit(ID_CHK_SIDE, 680, 68, 200, 26);
        AddHit(ID_COMBO_TRIGGER, 640, 104, 110, 31);
        AddHit(ID_BTN_HOTKEY, 640, 140, 120, 31);
        AddHit(ID_CHK_RECOIL, 549, 202, 110, 24);
        AddHit(ID_BTN_RECOILCFG, 668, 202, 24, 24);
        AddHit(ID_CHK_SMOOTH, 549, 232, 110, 24);
        AddHit(ID_BTN_SMOOTHCFG, 668, 232, 24, 24);
        AddHit(ID_CHK_PREFAST, 700, 232, 190, 24);
        AddSlider(ID_SLD_SPDX, 640, 287, 165, 22, 1.f, 30.f, &gCfg.aim_speed, 1, 0.5f);
        AddSlider(ID_SLD_SPDY, 640, 319, 165, 22, 1.f, 30.f, &gCfg.lock_speed, 1, 0.5f);
        AddSlider(ID_SLD_RANGE, 640, 351, 165, 22, 40.f, 400.f, &gCfg.aim_range, 0, 4.f);
    }
    else if (gTab == 0) {
        AddHit(ID_COMBO_TARGET, 185, 70, 145, 31);
        AddSlider(ID_SLD_CONF, 185, 117, 161, 20, 0.05f, 0.95f, &gCfg.conf, 2, 0.01f);
        AddSlider(ID_SLD_IOU, 185, 157, 161, 20, 0.30f, 0.90f, &gCfg.iou, 2, 0.01f);
        AddSlider(ID_SLD_FPS, 185, 197, 161, 20, 30.f, 240.f, &gFpsLimitF, 0, 5.f);
        AddSlider(ID_SLD_LOCKPOWER, 185, 237, 161, 20, 0.5f, 3.f, &gCfg.lock_power, 2, 0.05f);
        AddSlider(ID_SLD_CPP, 185, 277, 161, 20, 0.2f, 5.f, &gCfg.counts_per_pixel, 2, 0.05f);
        AddHit(ID_CHK_OVERLAY, 60, 314, 160, 24);
        AddHit(ID_BTN_MODEL, 400, 352, 90, 30);
        AddHit(ID_BTN_SAVE, 170, 412, 165, 32);
        AddHit(ID_BTN_RELOAD, 350, 412, 165, 32);
    }
}

// ============================================================ 绘制
static void PaintPreviewArea(HDC dc) {
    gStage = 90;
    RECT panel{ 10, 10, 10 + 511, 10 + 511 };
    FillRound(dc, panel, 14, C_PANEL, C_FRAME);

    std::vector<uint8_t> prev;
    { std::lock_guard<std::mutex> lk(gPrevMx); if (!gPreview.empty()) prev = gPreview; }

    if (gPreviewOn && gRunning && !prev.empty()) {
        BITMAPINFO bi{};
        bi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
        bi.bmiHeader.biWidth = 320; bi.bmiHeader.biHeight = -320;
        bi.bmiHeader.biPlanes = 1; bi.bmiHeader.biBitCount = 32; bi.bmiHeader.biCompression = BI_RGB;
        void* bits = nullptr;
        HDC mem = CreateCompatibleDC(dc);
        HBITMAP bmp = CreateDIBSection(dc, &bi, DIB_RGB_COLORS, &bits, nullptr, 0);
        HGDIOBJ ob = SelectObject(mem, bmp);
        if (bits) {
            uint8_t* d = (uint8_t*)bits;
            for (int y = 0; y < 320; ++y)
                for (int x = 0; x < 320; ++x) {
                    const uint8_t* s = prev.data() + ((size_t)y * 320 + x) * 3;
                    uint8_t* q = d + ((size_t)y * 320 + x) * 4;
                    q[0] = s[0]; q[1] = s[1]; q[2] = s[2]; q[3] = 255;
                }
            gStage = 95;
            SetStretchBltMode(dc, COLORONCOLOR);
            StretchBlt(dc, 10, 10, 511, 511, mem, 0, 0, 320, 320, SRCCOPY);
        }
        SelectObject(mem, ob);
        DeleteObject(bmp);
        DeleteDC(mem);
    }
    else {
        RECT tr{ 10, 10, 521, 521 };
        Text(dc, gFontUI, C_TEXT_DIM, tr, L"预览已关闭", DT_CENTER | DT_VCENTER | DT_SINGLELINE);
    }

    bool aimOn = gAimOn && gRunning;
    DrawBadge(dc, 24, 24, aimOn, aimOn ? L"自瞄 运行中" : L"自瞄 待机");
    DrawBadge(dc, 136, 24, gCfg.recoil && gRunning, (gCfg.recoil && gRunning) ? L"压枪 已开启" : L"压枪 待机");
}

static void PaintTabs(HDC dc) {
    RECT frame{ 530, 10, 530 + 371, 10 + 71 };
    FillRound(dc, frame, 14, C_PANEL, C_FRAME);
    const wchar_t* names[3] = { L"高级设置", L"基础设置", L"软件信息" };
    int xs[3] = { 570, 660, 760 }, ws[3] = { 75, 85, 95 };
    for (int i = 0; i < 3; ++i) {
        RECT tr{ xs[i], 26, xs[i] + ws[i], 26 + 26 };
        Text(dc, gFontTab, gTab == i ? RGB(0xff, 0xff, 0xff) : C_TEXT_DIM, tr, names[i],
            DT_CENTER | DT_VCENTER | DT_SINGLELINE);
        if (gTab == i) {
            RECT ul{ xs[i] + 6, 52, xs[i] + ws[i] - 6, 55 };
            FillRound(dc, ul, 3, C_ACCENT);
        }
        AddHit(ID_TAB_ADV + i, RECT{ xs[i], 20, xs[i] + ws[i], 58 });
    }
}

static void PaintBasicPage(HDC dc) {
    RECT inner{ 530, 81, 901, 520 };
    DrawCheck(dc, 545, 68, gAimOn, L"自瞄总开关");
    DrawCheck(dc, 680, 68, false, L"鼠标侧键瞄准", C_TEXT_DIM);

    RECT l1{ 545, 104, 640, 104 + 31 };
    Text(dc, gFontUI, C_TEXT, l1, L"触发方式:");
    DrawCombo(dc, 640, 104, 110, 31, L"按下");

    RECT l2{ 545, 140, 640, 140 + 31 };
    Text(dc, gFontUI, C_TEXT, l2, L"触发热键:");
    RECT bf{ 640, 140, 760, 171 };
    FillRound(dc, bf, 8, gCapturingKey ? C_ACCENT_D : C_PANEL2, gCapturingKey ? C_ACCENT : C_LINE);
    RECT bt{ 640, 140, 760, 171 };
    Text(dc, gFontUI, gCapturingKey ? RGB(255, 255, 255) : C_TEXT, bt,
        gCapturingKey ? L"按任意键…" : WFromU8(gCfg.lock_key), DT_CENTER | DT_VCENTER | DT_SINGLELINE);

    DrawSectionLabel(dc, 550, 180, L"辅助功能");
    DrawCheck(dc, 549, 202, gCfg.recoil, L"辅助压枪");
    RECT d1{ 668, 202, 692, 226 };
    FillRound(dc, d1, 6, C_PANEL2, C_LINE);
    Text(dc, gFontSm, C_TEXT_DIM, d1, L"...", DT_CENTER | DT_VCENTER | DT_SINGLELINE);

    DrawCheck(dc, 549, 232, gCfg.smooth, L"平滑瞄准");
    RECT d2{ 668, 232, 692, 256 };
    FillRound(dc, d2, 6, C_PANEL2, C_LINE);
    Text(dc, gFontSm, C_TEXT_DIM, d2, L"...", DT_CENTER | DT_VCENTER | DT_SINGLELINE);
    DrawCheck(dc, 700, 232, true, L"优先瞄准大目标");

    DrawSectionLabel(dc, 550, 264, L"瞄准参数");
    RECT a1{ 545, 284, 635, 315 };
    Text(dc, gFontUI, C_TEXT, a1, L"瞄准速度X:");
    RECT a2{ 545, 316, 635, 347 };
    Text(dc, gFontUI, C_TEXT, a2, L"瞄准速度Y:");
    RECT a3{ 545, 348, 635, 379 };
    Text(dc, gFontUI, C_TEXT, a3, L"瞄准范围:");

    for (auto& s : gSliders) DrawSlider(dc, s);
    DrawLcd(dc, 813, 286, 64, 23, F1(gCfg.aim_speed, 1));
    DrawLcd(dc, 813, 318, 64, 23, F1(gCfg.lock_speed, 1));
    DrawLcd(dc, 813, 350, 64, 23, F1(gCfg.aim_range, 0));

    DrawSectionLabel(dc, 550, 408, L"使用步骤");
    RECT tb{ 550, 426, 890, 508 };
    FillRound(dc, tb, 8, RGB(0x18, 0x19, 0x1d), C_LINE);
    const wchar_t* steps =
        L"1. 选好模型 → 点「开启 YOLO」出画面\n"
        L"2. 按住热键（默认侧键）才自瞄\n"
        L"3. 目标框中心进蓝圈才生效\n"
        L"4. 甩太快/手抖 → 调「平滑瞄准」\n"
        L"5. 游戏用无边框窗口，独占全屏抓不到";
    RECT st{ 560, 430, 884, 504 };
    Text(dc, gFontSm, C_TEXT_DIM, st, steps, DT_LEFT | DT_TOP | DT_WORDBREAK);
}

static void PaintAdvancedPage(HDC dc) {
    RECT l0{ 60, 70, 180, 101 };
    Text(dc, gFontUI, C_TEXT, l0, L"检测目标:");
    DrawCombo(dc, 185, 70, 145, 31,
        (gCfg.classes.size() == 2 ? L"身体+头部" : (gCfg.classes.size() == 1 && gCfg.classes[0] == 0 ? L"身体" : L"头部")));

    const wchar_t* names[5] = { L"YOLO 置信度:", L"NMS 阈值 iou:", L"帧率上限:", L"锁定力度:", L"计数/像素:" };
    int ys[5] = { 110, 150, 190, 230, 270 };
    for (int i = 0; i < 5; ++i) {
        RECT r{ 60, ys[i], 180, ys[i] + 31 };
        Text(dc, gFontUI, C_TEXT, r, names[i]);
    }
    for (auto& sl : gSliders) DrawSlider(dc, sl);
    DrawLcd(dc, 358, 113, 64, 23, F1(gCfg.conf, 2));
    DrawLcd(dc, 358, 153, 64, 23, F1(gCfg.iou, 2));
    DrawLcd(dc, 358, 193, 64, 23, F1(gFpsLimitF, 0));
    DrawLcd(dc, 358, 233, 64, 23, F1(gCfg.lock_power, 2));
    DrawLcd(dc, 358, 273, 64, 23, F1(gCfg.counts_per_pixel, 2));

    DrawCheck(dc, 60, 314, gOverlayOn, L"显示叠加层");

    RECT ml{ 60, 352, 390, 378 };
    Text(dc, gFontSm, C_TEXT_DIM, ml, L"YOLO 模型：");
    std::string shortModel = gCfg.model_file;
    size_t pos = shortModel.find_last_of("\\/");
    if (pos != std::string::npos) shortModel = shortModel.substr(pos + 1);
    RECT mv{ 60, 376, 390, 400 };
    TextA(dc, gFontSm, C_TEXT, mv, shortModel, DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS);
    DrawBtn(dc, RECT{ 400, 352, 490, 382 }, L"选择");

    DrawBtn(dc, RECT{ 170, 412, 335, 444 }, L"写回 settings.json");
    DrawBtn(dc, RECT{ 350, 412, 515, 444 }, L"从文件重载");
}

static void PaintInfoPage(HDC dc) {
    RECT hd{ 40, 40, 320, 70 };
    Text(dc, gFontUI, RGB(0xff, 0xff, 0xff), hd, L"软件信息");

    struct Row { const wchar_t* k; std::wstring v; };
    std::string backend = "-";
    { if (!gCapInfo.empty()) backend = gCapInfo; }
    double fps = 0, tot = 0; int bx = 0; float p = 0;
    { std::lock_guard<std::mutex> lk(gStatMx); fps = gStat.fps; tot = gStat.tot; bx = gStat.boxes; p = gStat.maxAny; }

    Row rows[] = {
        { L"渠道：", L"C++ 原生版" },
        { L"当前版本：", L"ais-cpp 1.0.0" },
        { L"构建时间：", WFromU8(std::string(__DATE__) + " " + __TIME__) },
        { L"推理后端：", WFromU8(backend) },
        { L"模型文件：", WFromU8(gCfg.model_file) },
        { L"实测帧率：", WFromU8(F1(fps, 0) + " FPS / " + F1(tot, 2) + " ms") },
        { L"本帧检出：", WFromU8(F1(bx, 0) + " 框 / 最高分 " + F1(p, 2)) },
        { L"作者：", L"PASSER（C++ 复刻）" },
    };
    int y = 70;
    for (auto& r : rows) {
        RECT kr{ 40, y, 130, y + 22 };
        Text(dc, gFontSm, C_TEXT_DIM, kr, r.k);
        RECT vr{ 130, y, 500, y + 22 };
        Text(dc, gFontSm, C_TEXT, vr, r.v, DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS);
        y += 30;
    }

    RECT ab{ 40, 330, 500, 470 };
    FillRound(dc, ab, 8, RGB(0x18, 0x19, 0x1d), C_LINE);
    const wchar_t* note =
        L"· C++ 版与 Python 版共用 Data\\settings.json\n"
        L"· 抓屏：DXGI 桌面复制（主屏必选，虚拟屏会抓错）\n"
        L"· 推理：DML + 图捕获，单帧 0.2~1.5ms\n"
        L"· 静态画面（看图/菜单）复用上一帧，照样识别\n"
        L"· 全屏独占抓不到 → 游戏改成无边框窗口";
    RECT nt{ 52, 340, 492, 462 };
    Text(dc, gFontSm, C_TEXT_DIM, nt, note, DT_LEFT | DT_TOP | DT_WORDBREAK);
}

static void PaintLogs(HDC dc) {
    gStage = 80;
    RECT frame{ 910, 10, 910 + 371, 10 + 561 };
    FillRound(dc, frame, 14, C_PANEL, C_FRAME);
    const wchar_t* titles[4] = { L"进程0: UI主进程", L"进程1: 抓屏", L"进程2: 推理", L"进程3: 自瞄" };
    int ys[4] = { 30, 150, 270, 390 };
    for (int i = 0; i < 4; ++i) {
        RECT tr{ 930, ys[i], 1100, ys[i] + 16 };
        Text(dc, gFontSm, C_TEXT_DIM, tr, titles[i]);
        DrawLogBox(dc, i, 930, ys[i] + 20, 331, 91);
    }
}

static void PaintAll(HDC dc, int w, int h) {
    FillRectC(dc, RECT{ 0, 0, w, h }, C_BG);
    BuildHits();

    PaintPreviewArea(dc);
    PaintTabs(dc);

    RECT midBg{ 530, 81, 901, 521 };
    FillRound(dc, midBg, 12, C_PANEL, C_FRAME);
    if (gTab == 1) PaintBasicPage(dc);
    else if (gTab == 0) PaintAdvancedPage(dc);
    else PaintInfoPage(dc);

    PaintLogs(dc);

    DrawBtn(dc, RECT{ 410, 530, 520, 581 }, L"手机遥控");
    DrawBtn(dc, RECT{ 540, 530, 681, 581 }, gRunning ? L"关闭视频预览" : L"打开视频预览");
    DrawBtn(dc, RECT{ 690, 530, 831, 581 }, gAimOn ? L"关闭 YOLO" : L"开启 YOLO", true);
    DrawBtn(dc, RECT{ 840, 530, 891, 581 }, L"⚙");
}

// ============================================================ 交互
static void ApplySlider(const Slider& s, int mx) {
    float t = (float)(mx - s.rc.left) / (float)(s.rc.right - s.rc.left);
    if (t < 0) t = 0; if (t > 1) t = 1;
    float v = s.mn + t * (s.mx - s.mn);
    if (s.step > 0) v = s.mn + floorf((v - s.mn) / s.step + 0.5f) * s.step;
    *s.val = v;
}

static void OnClick(int id, int mx, int my) {
    switch (id) {
    case ID_TAB_ADV: gTab = 0; break;
    case ID_TAB_BASIC: gTab = 1; break;
    case ID_TAB_INFO: gTab = 2; break;
    case ID_BTN_PREVIEW:
        if (gRunning) { gWorker.Stop(); PushLog(0, "[UI] 已停止"); }
        else { gWorker.Start(); PushLog(0, "[UI] 已启动；把窗口挪到不挡准星的位置，F7 可随时叫回"); }
        break;
    case ID_BTN_YOLO: gAimOn = !gAimOn; PushLog(0, gAimOn ? "[UI] 自瞄 开" : "[UI] 自瞄 关"); break;
    case ID_BTN_GEAR: gTab = 0; break;
    case ID_BTN_REMOTE: PushLog(0, "[UI] 手机遥控：C++ 版没做网页端，用 Python 版那个"); break;
    case ID_CHK_AIM: gAimOn = !gAimOn; break;
    case ID_CHK_RECOIL: gCfg.recoil = !gCfg.recoil; break;
    case ID_CHK_SMOOTH: gCfg.smooth = !gCfg.smooth; break;
    case ID_CHK_OVERLAY: gOverlayOn = !gOverlayOn; break;
    case ID_COMBO_TRIGGER: break;
    case ID_COMBO_TARGET:
        if (gCfg.classes.size() == 2) gCfg.classes = { 0 };
        else if (gCfg.classes.size() == 1 && gCfg.classes[0] == 0) gCfg.classes = { 1 };
        else gCfg.classes = { 0, 1 };
        break;
    case ID_BTN_HOTKEY: gCapturingKey = true; break;
    case ID_BTN_MODEL: {
        wchar_t buf[MAX_PATH] = L"";
        OPENFILENAMEW ofn{};
        ofn.lStructSize = sizeof(ofn);
        ofn.hwndOwner = gMain;
        ofn.lpstrFilter = L"ONNX 模型 (*.onnx)\0*.onnx\0所有文件\0*.*\0";
        ofn.lpstrFile = buf;
        ofn.nMaxFile = MAX_PATH;
        if (GetOpenFileNameW(&ofn)) { gCfg.model_file = U8FromW(buf); gReload = true; PushLog(2, "[UI] 换模型（重启生效）: " + gCfg.model_file); }
        break;
    }
    case ID_BTN_SAVE: SaveConfigToJson(); break;
    case ID_BTN_RELOAD: LoadConfig(gCfgPath, gCfg); gReload = true; PushLog(0, "[UI] 已从 settings.json 重载"); break;
    }
}

// ============================================================ JSON 写回
static void JsonPut(std::string& js, const std::string& key, const std::string& val, bool quoted) {
    std::string pat = "\"" + key + "\"";
    size_t p = js.find(pat);
    if (p == std::string::npos) return;
    size_t c = js.find(':', p);
    if (c == std::string::npos) return;
    size_t v0 = c + 1;
    while (v0 < js.size() && (js[v0] == ' ' || js[v0] == '\t')) ++v0;
    if (quoted) {
        size_t e = v0 + 1;
        while (e < js.size() && js[e] != '"') { if (js[e] == '\\') ++e; ++e; }
        if (e >= js.size()) return;
        js = js.substr(0, v0) + "\"" + val + "\"" + js.substr(e + 1);
    }
    else {
        size_t e = v0;
        while (e < js.size() && js[e] != ',' && js[e] != '}' && js[e] != '\n' && js[e] != '\r') ++e;
        size_t ve = e;
        while (ve > v0 && (js[ve - 1] == ' ' || js[ve - 1] == '\t')) --ve;
        js = js.substr(0, v0) + val + js.substr(ve);
    }
}

static void SaveConfigToJson() {
    std::string js = ReadAll(gCfgPath);
    if (js.empty()) { PushLog(0, "[UI] settings.json 读不出来，写回失败"); return; }
    char b[64];
    JsonPut(js, "model_file", gCfg.model_file, true);
    snprintf(b, sizeof b, "%.3f", gCfg.conf); JsonPut(js, "confidence", b, false);
    snprintf(b, sizeof b, "%.3f", gCfg.iou); JsonPut(js, "iou", b, false);
    snprintf(b, sizeof b, "%.1f", gCfg.aim_range); JsonPut(js, "aim_range", b, false);
    snprintf(b, sizeof b, "%.2f", gCfg.aim_speed); JsonPut(js, "aim_speed_x", b, false);
    snprintf(b, sizeof b, "%.2f", gCfg.aim_speed); JsonPut(js, "aim_speed_y", b, false);
    snprintf(b, sizeof b, "%.2f", gCfg.lock_speed); JsonPut(js, "lockSpeed", b, false);
    snprintf(b, sizeof b, "%.2f", gCfg.lock_power); JsonPut(js, "aim_lock_power", b, false);
    snprintf(b, sizeof b, "%.2f", gCfg.counts_per_pixel); JsonPut(js, "mouse_counts_per_pixel", b, false);
    JsonPut(js, "recoil_assist_switch", gCfg.recoil ? "true" : "false", false);
    JsonPut(js, "smooth_aim_switch", gCfg.smooth ? "true" : "false", false);
    JsonPut(js, "lockKey", gCfg.lock_key, true);
    FILE* f = FOpenUtf8(gCfgPath, "wb");
    if (!f) { PushLog(0, "[UI] 写回失败（文件被占用？）"); return; }
    fwrite(js.data(), 1, js.size(), f);
    fclose(f);
    PushLog(0, "[UI] 已写回 " + gCfgPath);
}

// ============================================================ 崩溃定位
static LONG WINAPI CrashFilter(EXCEPTION_POINTERS* ep) {
    Log("[crash] stage=%d code=%08lx addr=%p rva?=1", (int)gStage,
        (unsigned long)ep->ExceptionRecord->ExceptionCode, (void*)ep->ExceptionRecord->ExceptionAddress);
    return EXCEPTION_CONTINUE_SEARCH;
}

// ============================================================ 窗口过程
static LRESULT CALLBACK WndProc(HWND h, UINT m, WPARAM wp, LPARAM lp) {
    switch (m) {
    case WM_CREATE: {
        gMain = h;
        gFontUI = CreateFontW(-15, 0, 0, 0, FW_NORMAL, 0, 0, 0, DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, L"Microsoft YaHei UI");
        gFontSm = CreateFontW(-13, 0, 0, 0, FW_NORMAL, 0, 0, 0, DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, L"Microsoft YaHei UI");
        gFontTab = CreateFontW(-15, 0, 0, 0, FW_NORMAL, 0, 0, 0, DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, L"Microsoft YaHei UI");
        gFontMono = CreateFontW(-11, 0, 0, 0, FW_NORMAL, 0, 0, 0, DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, L"Consolas");
        if (!RegisterHotKey(h, 1, 0, VK_F7)) Log("[gui] F7 注册失败");
        SetTimer(h, 1, 60, nullptr);
        PushLog(0, "[UI] 就绪，点「打开视频预览」开始");
        PushLog(1, "[抓屏] 待启动");
        PushLog(2, "[推理] 待启动");
        PushLog(3, "[自瞄] 待启动");
        return 0;
    }
    case WM_ERASEBKGND: return 1;
    case WM_PAINT: {
        PAINTSTRUCT ps;
        HDC dc = BeginPaint(h, &ps);
        RECT rc; GetClientRect(h, &rc);
        HDC mem = CreateCompatibleDC(dc);
        HBITMAP bmp = CreateCompatibleBitmap(dc, rc.right, rc.bottom);
        HGDIOBJ ob = SelectObject(mem, bmp);
        PaintAll(mem, rc.right, rc.bottom);
        BitBlt(dc, 0, 0, rc.right, rc.bottom, mem, 0, 0, SRCCOPY);
        SelectObject(mem, ob); DeleteObject(bmp); DeleteDC(mem);
        EndPaint(h, &ps);
        return 0;
    }
    case WM_TIMER: {
        static int cnt = 0;
        if (++cnt % 4 == 0) gCapInfo = gStat.capInfo;
        InvalidateRect(h, nullptr, FALSE);
        return 0;
    }
    case WM_LBUTTONDOWN: {
        POINT cp{}; GetCursorPos(&cp); ScreenToClient(h, &cp);
        int mx = cp.x, my = cp.y;
        if (gCapturingKey) { gCapturingKey = false; }
        for (auto& s : gSliders) {
            if (mx >= s.rc.left - 8 && mx <= s.rc.right + 8 && my >= s.rc.top - 6 && my <= s.rc.bottom + 6) {
                gDragId = s.id;
                ApplySlider(s, mx);
                InvalidateRect(h, nullptr, FALSE);
                return 0;
            }
        }
        for (auto it = gHits.rbegin(); it != gHits.rend(); ++it) {
            if (mx >= it->rc.left && mx <= it->rc.right && my >= it->rc.top && my <= it->rc.bottom) {
                OnClick(it->id, mx, my);
                InvalidateRect(h, nullptr, FALSE);
                return 0;
            }
        }
        return 0;
    }
    case WM_MOUSEMOVE: {
        if (gDragId < 0) return 0;
        POINT cp{}; GetCursorPos(&cp); ScreenToClient(h, &cp);
        int mx = cp.x;
        for (auto& s : gSliders) if (s.id == gDragId) { ApplySlider(s, mx); InvalidateRect(h, nullptr, FALSE); }
        return 0;
    }
    case WM_LBUTTONUP: gDragId = -1; return 0;
    case WM_KEYDOWN: {
        if (gCapturingKey) {
            gCapturingKey = false;
            char nm[16];
            if (wp >= 'A' && wp <= 'Z') snprintf(nm, sizeof nm, "VK_%c", (char)wp);
            else snprintf(nm, sizeof nm, "VK_%02X", (unsigned)wp);
            gCfg.lock_key = nm;
            PushLog(3, std::string("[自瞄] 热键改为 ") + nm);
            InvalidateRect(h, nullptr, FALSE);
        }
        return 0;
    }
    case WM_HOTKEY:
        if (wp == 1) { ShowWindow(h, SW_RESTORE); SetForegroundWindow(h); }
        return 0;
    case WM_CLOSE: {
        gRunning = false;
        if (gWorker.th.joinable()) gWorker.th.detach();
        DestroyWindow(h);
        return 0;
    }
    case WM_DESTROY:
        UnregisterHotKey(h, 1);
        KillTimer(h, 1);
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(h, m, wp, lp);
}

int WINAPI WinMain(HINSTANCE hInst, HINSTANCE, LPSTR, int) {
    // 优先 Per-Monitor v2，退回 system aware；否则客户区会被 DPI 缩放
    typedef BOOL(WINAPI* SetCtx)(HANDLE);
    HMODULE u32 = GetModuleHandleW(L"user32.dll");
    auto setCtx = (SetCtx)GetProcAddress(u32, "SetProcessDpiAwarenessContext");
    SetUnhandledExceptionFilter(CrashFilter);
    BOOL okCtx = setCtx ? setCtx((HANDLE)-4) : FALSE;
    if (!okCtx) SetProcessDPIAware();
    {
        int da = 99; HMODULE shc = LoadLibraryW(L"shcore.dll");
        typedef HRESULT(WINAPI* GetAw)(HANDLE, int*);
        if (shc) { auto ga = (GetAw)GetProcAddress(shc, "GetProcessDpiAwareness");
            if (ga) ga(nullptr, &da); }
        Log("[dpi] okCtx=%d awareness=%d", (int)okCtx, da);
    }
    gLog = FOpenUtf8("aisgui.log", "w");
    gCfgPath = ResolveConfigPath();
    LoadConfig(gCfgPath, gCfg);
    Log("[gui] 配置 %s 模型=%s", gCfgPath.c_str(), gCfg.model_file.c_str());

    WNDCLASSEXW wc{};
    wc.cbSize = sizeof(wc);
    wc.style = CS_HREDRAW | CS_VREDRAW;
    wc.lpfnWndProc = WndProc;
    wc.hInstance = hInst;
    wc.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
    wc.hbrBackground = nullptr;
    wc.lpszClassName = L"aisgui_clone";
    RegisterClassExW(&wc);

    RECT wr{ 0, 0, UIW, UIH };
    AdjustWindowRect(&wr, WS_OVERLAPPEDWINDOW & ~WS_THICKFRAME & ~WS_MAXIMIZEBOX, FALSE);
    HWND h = CreateWindowExW(0, wc.lpszClassName, L"RookieAI  |  C++ 版调参台",
        WS_OVERLAPPEDWINDOW & ~WS_THICKFRAME & ~WS_MAXIMIZEBOX,
        CW_USEDEFAULT, CW_USEDEFAULT,
        wr.right - wr.left, wr.bottom - wr.top, nullptr, nullptr, hInst, nullptr);
    // 校正客户区到设计尺寸 1290x585（不同 DPI 下窗口外框会被缩放）
    RECT cr{}; GetClientRect(h, &cr);
    RECT wrr{}; GetWindowRect(h, &wrr);
    int dw = UIW - (cr.right - cr.left), dh = UIH - (cr.bottom - cr.top);
    if (dw || dh)
        SetWindowPos(h, nullptr, 0, 0, (wrr.right - wrr.left) + dw, (wrr.bottom - wrr.top) + dh, SWP_NOMOVE | SWP_NOZORDER);
    ShowWindow(h, SW_SHOW);
    UpdateWindow(h);
    {
        RECT c2{}; GetClientRect(h, &c2);
        RECT w2{}; GetWindowRect(h, &w2);
        typedef UINT(WINAPI* GetDpi)(HWND);
        auto gd = (GetDpi)GetProcAddress(GetModuleHandleW(L"user32.dll"), "GetDpiForWindow");
        Log("[dpi] 显示后 client=%ldx%ld window=%ldx%ld dpi=%u",
            (long)(c2.right - c2.left), (long)(c2.bottom - c2.top),
            (long)(w2.right - w2.left), (long)(w2.bottom - w2.top), gd ? gd(h) : 0);
    }

    MSG msg;
    while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }
    if (gWorker.th.joinable()) gWorker.th.detach();
    if (gLog) fclose(gLog);
    return 0;
}
