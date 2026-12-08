// ============================================================================
//  AIS-CPP —— 三角洲行动 自瞄核心（C++ / DXGI / ONNX Runtime DirectML）
//  单进程紧循环，无 Python、无 GIL、无队列、无 UI 定时器。
//  流水线：DXGI 桌面复制 → 320x320 中心裁切 → 回读 → BGRA→RGB NCHW
//          → ORT DML（FP16 + graph capture）→ YOLOv8 解码 → NMS → 选目标
//          → SendInput 相对位移注入
// ============================================================================
#define NOMINMAX
#include <windows.h>
#include <d3d11.h>
#include <dxgi1_2.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cstdint>
#include <string>
#include <vector>
#include <array>
#include <cmath>
#include <chrono>
#include <algorithm>
#include <numeric>
#include <memory>

#define ORT_API_MANUAL_INIT
#include "onnxruntime_cxx_api.h"

#pragma comment(lib, "d3d11.lib")
#pragma comment(lib, "dxgi.lib")
#pragma comment(lib, "user32.lib")

// ---------------------------------------------------------------- 计时
static inline double NowMs() {
    using namespace std::chrono;
    return duration<double, std::milli>(steady_clock::now().time_since_epoch()).count();
}
struct Stats {
    std::vector<double> v;
    void add(double x) { v.push_back(x); if (v.size() > 600) v.erase(v.begin()); }
    double avg() const { return v.empty() ? 0 : std::accumulate(v.begin(), v.end(), 0.0) / v.size(); }
    double pct(double p) const {
        if (v.empty()) return 0;
        std::vector<double> c = v; std::sort(c.begin(), c.end());
        return c[(size_t)std::min<double>(c.size() - 1, p * (c.size() - 1))];
    }
    void clear() { v.clear(); }
};

// ---------------------------------------------------------------- 配置
// 用户指定的模型（原仓库，不在 - 副本 里）
static const char* kDefaultModel = "C:\\Users\\ADMIN\\Desktop\\ai玩耍\\三角洲外挂\\new\\20260406_v8s_320.onnx";

struct Config {
    std::string model_file = kDefaultModel;
    float conf = 0.30f;
    float iou = 0.45f;
    std::vector<int> classes{ 0, 1 };      // target_class，0=身体 1=头
    float aim_range = 208.0f;              // 视为可锁定半径（ROI 像素）
    float aim_speed = 10.0f;
    float lock_speed = 5.5f;
    float lock_power = 2.0f;
    std::string lock_key = "VK_T";
    bool smooth = true;
    int dml_device = -1;                   // -1 = 自动挑独显
    int fps_limit = 0;                     // 0 = 不限制
    bool overlay = true;
    bool aim_enabled = true;
    float counts_per_pixel = 1.0f;          // 像素误差 → 鼠标计数
    int screen_pixels_360 = 6550;
    bool recoil = false;                    // 压枪开关
    float recoil_strength = 12.75f;         // 每 100ms 下拉多少像素
    float recoil_delay_ms = 20.0f;          // 开火后多久开始压
    float recoil_angle_deg = 0.0f;          // 负=向左偏
};

// 极简 JSON 取值（只认 key: number / "string" / true|false）
// UTF-8 路径 → 宽字符 fopen：源码里写中文路径也能打开
static FILE* FOpenUtf8(const std::string& path, const char* mode) {
    wchar_t wp[1024], wm[8];
    if (MultiByteToWideChar(CP_UTF8, 0, path.c_str(), -1, wp, 1024) > 0 &&
        MultiByteToWideChar(CP_UTF8, 0, mode, -1, wm, 8) > 0) {
        FILE* f = _wfopen(wp, wm);
        if (f) return f;
    }
    return fopen(path.c_str(), mode);
}

static std::string ReadAll(const std::string& path) {
    FILE* f = FOpenUtf8(path, "rb");
    if (!f) return {};
    fseek(f, 0, SEEK_END); long n = ftell(f); fseek(f, 0, SEEK_SET);
    std::string s; s.resize((size_t)std::max(0L, n));
    if (n > 0) fread(&s[0], 1, (size_t)n, f);
    fclose(f);
    return s;
}
static const char* JsonFind(const std::string& js, const std::string& key) {
    std::string pat = "\"" + key + "\"";
    size_t p = js.find(pat);
    if (p == std::string::npos) return nullptr;
    p = js.find(':', p + pat.size());
    if (p == std::string::npos) return nullptr;
    ++p;
    while (p < js.size() && (js[p] == ' ' || js[p] == '\t' || js[p] == '\n' || js[p] == '\r')) ++p;
    return js.c_str() + p;
}
static float JsonNum(const std::string& js, const std::string& key, float def) {
    const char* p = JsonFind(js, key);
    return p ? (float)atof(p) : def;
}
static std::string JsonStr(const std::string& js, const std::string& key, const std::string& def) {
    const char* p = JsonFind(js, key);
    if (!p || *p != '"') return def;
    ++p;
    std::string out;
    for (; *p && *p != '"'; ++p) {
        if (*p == '\\' && p[1]) {
            ++p;
            switch (*p) {
            case 'n': out += '\n'; break;
            case 't': out += '\t'; break;
            case 'r': out += '\r'; break;
            case 'u': if (p[1] && p[2] && p[3] && p[4]) p += 4; break;   // 简化：非 ASCII 走原文
            default: out += *p; break;                                    // \\ 和 \" 都落到这里
            }
        } else out += *p;
    }
    return out;
}
static bool JsonBool(const std::string& js, const std::string& key, bool def) {
    const char* p = JsonFind(js, key);
    if (!p) return def;
    return strncmp(p, "true", 4) == 0;
}
static void LoadConfig(const std::string& path, Config& c) {
    std::string js = ReadAll(path);
    if (js.empty()) { printf("[配置] 读不到 %s，用默认值\n", path.c_str()); return; }
    c.model_file = JsonStr(js, "model_file", c.model_file);
    c.conf = JsonNum(js, "confidence", c.conf);
    c.aim_range = JsonNum(js, "aim_range", c.aim_range);
    c.aim_speed = JsonNum(js, "aim_speed_x", c.aim_speed);
    c.lock_speed = JsonNum(js, "lockSpeed", c.lock_speed);
    c.lock_power = JsonNum(js, "aim_lock_power", c.lock_power);
    c.lock_key = JsonStr(js, "lockKey", c.lock_key);
    c.smooth = JsonBool(js, "smooth_aim_switch", c.smooth);
    c.screen_pixels_360 = (int)JsonNum(js, "screen_pixels_for_360_degrees", (float)c.screen_pixels_360);
    c.recoil = JsonBool(js, "recoil_assist_switch", c.recoil);
    c.recoil_strength = JsonNum(js, "recoil_strength_per_100ms", c.recoil_strength);
    c.recoil_delay_ms = JsonNum(js, "recoil_start_delay_ms", c.recoil_delay_ms);
    c.recoil_angle_deg = JsonNum(js, "recoil_angle_deg", c.recoil_angle_deg);
    std::string tc = JsonStr(js, "target_class", "0,1");
    c.classes.clear();
    for (char ch : tc) if (ch >= '0' && ch <= '9') c.classes.push_back(ch - '0');
    if (c.classes.empty()) c.classes = { 0, 1 };
    printf("[配置] 模型=%s conf=%.2f 类别=%zu 个 瞄准半径=%.0f 速度=%.1f\n",
           c.model_file.c_str(), c.conf, c.classes.size(), c.aim_range, c.aim_speed);
}
// 常量（与 Python 版对齐）
static const float AIM_MAX_GAIN = 0.30f;
static const float AIM_ACQUIRE_GAIN = 0.34f;
static const float AIM_GAIN_CEIL_HARD = 0.34f;
static const float AIM_MAX_PIXELS = 150.0f;
static const float AIM_MAX_PX_PER_SEC = 4000.0f;
static const float AIM_ENGAGE_PX = 3.0f;
static const float AIM_LEAD_MS = 90.0f;
static const float AIM_LEAD_MAX_PX = 40.0f;
static const float AIM_TRACK_MEMORY_MS = 260.0f;

// ---------------------------------------------------------------- 抓屏
struct Capture {
    ID3D11Device* dev = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    IDXGIOutputDuplication* dup = nullptr;
    ID3D11Texture2D* staging = nullptr;
    int W = 0, H = 0, roi = 320, roiX = 0, roiY = 0;
    bool useGdi = false;
    HDC gdiDc = nullptr, gdiMem = nullptr;
    HBITMAP gdiBmp = nullptr;
    void* gdiBits = nullptr;
    std::string info;

    // 只认“主显示器那块”的输出：多显示器/虚拟屏（模拟器的 1536x864）经常排在
    // EnumOutputs(0)，抓它等于抓错屏，模型当然什么都看不到。
    bool InitDxgi() {
        IDXGIFactory1* fac = nullptr;
        if (FAILED(CreateDXGIFactory1(__uuidof(IDXGIFactory1), (void**)&fac)) || !fac) return false;

        IDXGIAdapter1* pickAdapter = nullptr;
        IDXGIOutput* pickOutput = nullptr;
        const int scrW = GetSystemMetrics(SM_CXSCREEN);
        const int scrH = GetSystemMetrics(SM_CYSCREEN);

        for (UINT ai = 0; !pickOutput; ++ai) {
            IDXGIAdapter1* ad = nullptr;
            if (fac->EnumAdapters1(ai, &ad) == DXGI_ERROR_NOT_FOUND) break;
            if (!ad) break;
            for (UINT oi = 0;; ++oi) {
                IDXGIOutput* out = nullptr;
                if (ad->EnumOutputs(oi, &out) == DXGI_ERROR_NOT_FOUND) break;
                if (!out) break;
                DXGI_OUTPUT_DESC od{};
                if (SUCCEEDED(out->GetDesc(&od))) {
                    const RECT& r = od.DesktopCoordinates;
                    // 主显示器 = 左上角在 (0,0) 且尺寸等于主屏分辨率
                    if (r.left == 0 && r.top == 0 &&
                        (r.right - r.left) == scrW && (r.bottom - r.top) == scrH) {
                        pickOutput = out;
                        ad->AddRef();
                        pickAdapter = ad;
                        break;
                    }
                    // 退一步：只要覆盖了 (0,0) 也算
                    if (!pickOutput && r.left <= 0 && r.top <= 0 && r.right > 0 && r.bottom > 0) {
                        pickOutput = out;
                        ad->AddRef();
                        pickAdapter = ad;
                        break;
                    }
                }
                out->Release();
            }
            if (!pickOutput) ad->Release();
            if (pickOutput) break;
        }

        if (!pickOutput) { fac->Release(); return false; }   // 找不到主屏输出 → 交给 GDI

        D3D_FEATURE_LEVEL fl{};
        HRESULT hr = D3D11CreateDevice(pickAdapter, D3D_DRIVER_TYPE_UNKNOWN, nullptr,
                                       D3D11_CREATE_DEVICE_BGRA_SUPPORT, nullptr, 0,
                                       D3D11_SDK_VERSION, &dev, &fl, &ctx);
        if (FAILED(hr)) {
            pickOutput->Release(); pickAdapter->Release(); fac->Release();
            // 该适配器建不出设备就退回默认适配器 + GDI 路线
            return false;
        }

        DXGI_OUTPUT_DESC od{};
        pickOutput->GetDesc(&od);
        W = od.DesktopCoordinates.right - od.DesktopCoordinates.left;
        H = od.DesktopCoordinates.bottom - od.DesktopCoordinates.top;
        roiX = (W - roi) / 2; roiY = (H - roi) / 2;

        IDXGIOutput1* out1 = nullptr;
        pickOutput->QueryInterface(__uuidof(IDXGIOutput1), (void**)&out1);
        if (!out1) { pickOutput->Release(); pickAdapter->Release(); fac->Release(); return false; }
        hr = out1->DuplicateOutput(dev, &dup);
        out1->Release(); pickOutput->Release(); pickAdapter->Release(); fac->Release();
        if (FAILED(hr)) { dup = nullptr; return false; }

        D3D11_TEXTURE2D_DESC sd{};
        sd.Width = roi; sd.Height = roi; sd.MipLevels = 1; sd.ArraySize = 1;
        sd.Format = DXGI_FORMAT_B8G8R8A8_UNORM; sd.SampleDesc.Count = 1;
        sd.Usage = D3D11_USAGE_STAGING; sd.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        if (FAILED(dev->CreateTexture2D(&sd, nullptr, &staging))) return false;
        info = "DXGI 桌面复制 " + std::to_string(W) + "x" + std::to_string(H) +
               " ROI " + std::to_string(roi) + "x" + std::to_string(roi) +
               " @(" + std::to_string(roiX) + "," + std::to_string(roiY) + ")";
        return true;
    }

    bool InitGdi() {
        HDC screen = GetDC(nullptr);
        W = GetSystemMetrics(SM_CXSCREEN);
        H = GetSystemMetrics(SM_CYSCREEN);
        roiX = (W - roi) / 2; roiY = (H - roi) / 2;
        gdiDc = screen;
        gdiMem = CreateCompatibleDC(screen);
        BITMAPINFO bi{};
        bi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
        bi.bmiHeader.biWidth = roi; bi.bmiHeader.biHeight = -roi;   // 自上而下
        bi.bmiHeader.biPlanes = 1; bi.bmiHeader.biBitCount = 32;
        bi.bmiHeader.biCompression = BI_RGB;
        gdiBmp = CreateDIBSection(gdiMem, &bi, DIB_RGB_COLORS, &gdiBits, nullptr, 0);
        if (!gdiBmp) return false;
        SelectObject(gdiMem, gdiBmp);
        useGdi = true;

        info = "GDI BitBlt " + std::to_string(W) + "x" + std::to_string(H) +
               " ROI " + std::to_string(roi) + "x" + std::to_string(roi);
        return true;
    }

    // 和 GDI 抓的同一帧对比：差太多说明 DXGI 抓的不是用户看到的画面（抓错输出/被覆盖层骗了）
    bool MatchesGdi(const uint8_t* px, int pitch, double thresh = 12.0) {
        static HDC mem = nullptr;
        static HBITMAP bmp = nullptr;
        static void* bits = nullptr;
        if (!mem) {
            HDC screen = GetDC(nullptr);
            mem = CreateCompatibleDC(screen);
            BITMAPINFO bi{};
            bi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
            bi.bmiHeader.biWidth = roi; bi.bmiHeader.biHeight = -roi;
            bi.bmiHeader.biPlanes = 1; bi.bmiHeader.biBitCount = 32;
            bi.bmiHeader.biCompression = BI_RGB;
            bmp = CreateDIBSection(mem, &bi, DIB_RGB_COLORS, &bits, nullptr, 0);
            SelectObject(mem, bmp);
            ReleaseDC(nullptr, screen);
        }
        if (!bits || !px) return true;
        BitBlt(mem, 0, 0, roi, roi, GetDC(nullptr), roiX, roiY, SRCCOPY | CAPTUREBLT);
        GdiFlush();
        const uint8_t* b = (const uint8_t*)bits;
        long long sum = 0; int n = 0;
        for (int y = 0; y < roi; y += 2) {
            const uint8_t* ra = px + (size_t)y * pitch;
            const uint8_t* rb = b + (size_t)y * roi * 4;
            for (int x = 0; x < roi; x += 2) {
                sum += std::abs((int)ra[x * 4] - (int)rb[x * 4]);
                sum += std::abs((int)ra[x * 4 + 1] - (int)rb[x * 4 + 1]);
                sum += std::abs((int)ra[x * 4 + 2] - (int)rb[x * 4 + 2]);
                n += 3;
            }
        }
        double d = n ? (double)sum / n : 0.0;
        bool same = d <= thresh;
        if (!same) printf("[抓屏] DXGI 与 GDI 画面差 %.1f（>%.0f），DXGI 抓的不是这块屏，切 GDI\n", d, thresh);
        return same;
    }

    int darkStreak = 0;

    bool Init() {
        if (InitDxgi()) return true;
        printf("[抓屏] DXGI 桌面复制不可用，退回 GDI BitBlt（会更慢）\n");
        return InitGdi();
    }

    // 独占全屏 / 受保护画面的典型症状：DXGI 只给黑帧，GDI BitBlt 反而正常
    void SwitchToGdi() {
        if (useGdi) return;
        if (dup) { dup->Release(); dup = nullptr; }
        if (staging) { staging->Release(); staging = nullptr; }
        if (ctx) { ctx->Release(); ctx = nullptr; }
        if (dev) { dev->Release(); dev = nullptr; }
        InitGdi();
        darkStreak = 0;
    }

    // 返回 false = 这一帧桌面没更新，不必推理
    // GDI 兜底之后，隔一阵再试试 DXGI（切前台那几帧会黑，别一黑就一直用慢的）
    bool TryDxgiAgain() {
        if (!useGdi) return false;
        if (gdiBmp) { DeleteObject(gdiBmp); gdiBmp = nullptr; }
        if (gdiMem) { DeleteDC(gdiMem); gdiMem = nullptr; }
        if (gdiDc) { ReleaseDC(nullptr, gdiDc); gdiDc = nullptr; }
        gdiBits = nullptr;
        useGdi = false;
        if (InitDxgi()) return true;
        InitGdi();
        return false;
    }

    // 上一帧的稳定副本：DXGI 的 Map 内存在 Unmap 后失效，而且静态画面时根本没有新帧
    std::vector<uint8_t> buf;
    int bufPitch = 0;
    bool haveBuf = false;
    bool lastCached = false;      // true = 这帧是复用的旧画面（桌面没更新）
    int  cachedStreak = 0;        // 连续复用旧帧的次数；>0 = DXGI 一直没给新帧
    int  statCached = 0, statFrames = 0;
    long long lastHr = 0;         // 最近一次 AcquireNextFrame 的返回码，诊断用
    int  timeoutMs = 6;           // 2ms 在集显 + 60Hz 合成器上太短，超时会被误判成"画面没更新"
    bool gdiOnTimeout = true;     // 超时时用 GDI 抓真实画面兜底，保证框跟手

    // 一次性 GDI 抓取（不改变 useGdi）：DXGI 说没新帧时，用它拿当前真实画面。
    // 这是「画面在动、框不动」的核心修复：GDI BitBlt 永远给的是此刻的屏幕。
    bool GrabGdiRaw(const uint8_t** data, int* pitch) {
        static HDC mem = nullptr;
        static HBITMAP bmp = nullptr;
        static void* bits = nullptr;
        if (!mem) {
            HDC screen = GetDC(nullptr);
            mem = CreateCompatibleDC(screen);
            ReleaseDC(nullptr, screen);
            BITMAPINFO bi{};
            bi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
            bi.bmiHeader.biWidth = roi; bi.bmiHeader.biHeight = -roi;
            bi.bmiHeader.biPlanes = 1; bi.bmiHeader.biBitCount = 32; bi.bmiHeader.biCompression = BI_RGB;
            bmp = CreateDIBSection(mem, &bi, DIB_RGB_COLORS, &bits, nullptr, 0);
            if (!bmp) return false;
            SelectObject(mem, bmp);
        }
        if (!bits) return false;
        HDC screen = GetDC(nullptr);
        BOOL ok = BitBlt(mem, 0, 0, roi, roi, screen, roiX, roiY, SRCCOPY | CAPTUREBLT);
        ReleaseDC(nullptr, screen);
        if (!ok) return false;
        GdiFlush();
        *data = (const uint8_t*)bits;
        *pitch = roi * 4;
        return true;
    }

    // dup 一旦 ACCESS_LOST（独占全屏切换/改分辨率/换显示器）就永久失效，
    // 不重建的话每帧都走 UseLast，框会彻底冻住——这是第二个「框不动」的成因。
    bool RebuildDxgi() {
        if (dup) { dup->Release(); dup = nullptr; }
        if (staging) { staging->Release(); staging = nullptr; }
        if (ctx) { ctx->Release(); ctx = nullptr; }
        if (dev) { dev->Release(); dev = nullptr; }
        useGdi = false;
        if (InitDxgi()) {
            printf("[抓屏] DXGI 重建成功（原 duplication 已失效）\n");
            cachedStreak = 0;
            lastCached = false;
            return true;
        }
        printf("[抓屏] DXGI 重建失败，切 GDI 路线\n");
        InitGdi();
        return false;
    }

    bool UseLast(const uint8_t** data, int* pitch) {
        if (!haveBuf) return false;
        *data = buf.data();
        *pitch = bufPitch;
        lastCached = true;
        return true;
    }

    bool Grab(const uint8_t** data, int* pitch) {
        if (useGdi) {
            BitBlt(gdiMem, 0, 0, roi, roi, gdiDc, roiX, roiY, SRCCOPY | CAPTUREBLT);
            GdiFlush();                     // DIB 被选进 DC 后必须刷一次，否则读出来可能是黑的
            *data = (const uint8_t*)gdiBits;
            *pitch = roi * 4;
            lastCached = false;
            return true;
        }
        IDXGIResource* res = nullptr;
        DXGI_OUTDUPL_FRAME_INFO fi{};
        HRESULT hr = dup->AcquireNextFrame(timeoutMs, &fi, &res);
        ++statFrames;
        if (FAILED(hr)) {
            lastHr = (long long)hr;
            ++cachedStreak; ++statCached;
            // 独占全屏切换 / 改分辨率 / 热插拔：duplication 已死，必须重建，否则永远拿到旧帧
            if (hr == DXGI_ERROR_ACCESS_LOST || hr == DXGI_ERROR_INVALID_CALL) RebuildDxgi();
            if (useGdi) return Grab(data, pitch);              // 重建失败 → 走 GDI 分支
            if (gdiOnTimeout && GrabGdiRaw(data, pitch)) {     // 没新帧也要跟随：GDI 拿当前真实画面
                lastCached = false;
                return true;
            }
            return UseLast(data, pitch);                       // 静态画面（看图/菜单）没有新帧
        }
        ID3D11Texture2D* tex = nullptr;
        res->QueryInterface(__uuidof(ID3D11Texture2D), (void**)&tex);
        res->Release();
        lastHr = 0;            // 本帧真拿到了新画面
        if (!tex) { dup->ReleaseFrame(); return UseLast(data, pitch); }
        D3D11_BOX box{ (UINT)roiX, (UINT)roiY, 0, (UINT)(roiX + roi), (UINT)(roiY + roi), 1 };
        ctx->CopySubresourceRegion(staging, 0, 0, 0, 0, tex, 0, &box);
        tex->Release();
        dup->ReleaseFrame();
        D3D11_MAPPED_SUBRESOURCE m{};
        hr = ctx->Map(staging, 0, D3D11_MAP_READ, 0, &m);
        if (FAILED(hr)) return UseLast(data, pitch);
        if ((int)buf.size() < (int)((size_t)m.RowPitch * roi)) buf.resize((size_t)m.RowPitch * roi);
        for (int y = 0; y < roi; ++y)
            memcpy(buf.data() + (size_t)y * m.RowPitch, (const uint8_t*)m.pData + (size_t)y * m.RowPitch, (size_t)roi * 4);
        bufPitch = (int)m.RowPitch;
        haveBuf = true;
        lastCached = false;
        cachedStreak = 0;
        *data = buf.data();
        *pitch = bufPitch;
        return true;
    }
    void Unmap() { if (!useGdi && staging) ctx->Unmap(staging, 0); }
};

// ---------------------------------------------------------------- 预处理
// BGRA → RGB float32 NCHW，[0,1]
static float QuickLum(const uint8_t* src, int pitch, int n) {
    unsigned long long sum = 0; int c = 0;
    for (int y = 0; y < n; y += 8) {
        const uint8_t* row = src + (size_t)y * pitch;
        for (int x = 0; x < n; x += 8) { const uint8_t* q = row + (size_t)x * 4; sum += q[0] + q[1] + q[2]; c += 3; }
    }
    return c ? (float)(sum / c) : 0.f;
}

static void Preprocess(const uint8_t* src, int pitch, int w, int h, float* dst) {
    const size_t plane = (size_t)w * h;
    float* r = dst;
    float* g = dst + plane;
    float* b = dst + 2 * plane;
    const float k = 1.0f / 255.0f;
    for (int y = 0; y < h; ++y) {
        const uint8_t* row = src + (size_t)y * pitch;
        size_t o = (size_t)y * w;
        for (int x = 0; x < w; ++x) {
            const uint8_t* p = row + (size_t)x * 4;
            b[o + x] = p[0] * k;
            g[o + x] = p[1] * k;
            r[o + x] = p[2] * k;
        }
    }
}

// ---------------------------------------------------------------- 推理引擎
struct Box {
    float x1, y1, x2, y2;
    float score;
    int cls;
    float cx() const { return (x1 + x2) * 0.5f; }
    float cy() const { return (y1 + y2) * 0.5f; }
};

struct Engine {
    HMODULE hOrt = nullptr;
    const OrtApi* api = nullptr;
    Ort::Env* env = nullptr;
    Ort::Session* session = nullptr;
    Ort::MemoryInfo* memInfo = nullptr;
    std::string inName, outName;
    std::array<int64_t, 4> inShape{ 1, 3, 320, 320 };
    bool graphCapture = false;
    int deviceId = 0;
    size_t inElems_ = (size_t)3 * 320 * 320;

    // 模型输入边长（正方形假设成立；C++ 版管线固定按这个尺寸裁图/预处理）
    int InputSide() const { return (int)(inShape[2] > 0 ? inShape[2] : 320); }

    // 输出类别数：YOLOv8 输出 [1, 4+nc, N]；拿不到就回 -1
    int NumClasses() const {
        if (outShapeFix_.size() >= 3) return (int)(outShapeFix_[1] - 4);
        if (outShapeFix_.size() == 2) return (int)(outShapeFix_[0] - 4);
        return -1;
    }

    bool Load(const std::string& modelPath, int preferDevice, bool gc, bool spin = true) {
        hOrt = LoadLibraryA("onnxruntime.dll");
        if (!hOrt) {
            printf("[ORT] 载入 onnxruntime.dll 失败 %lu —— 把 NuGet 包\n"
                   "      microsoft.ml.onnxruntime.directml 里的 runtimes\\win-x64\\native\\onnxruntime.dll\n"
                   "      复制到 ais.exe 同目录即可（build.bat 会自动做）\n", GetLastError());
            return false;
        }
        auto getBase = (const OrtApiBase * (*)(void))GetProcAddress(hOrt, "OrtGetApiBase");
        if (!getBase) { printf("[ORT] 缺少 OrtGetApiBase\n"); return false; }
        api = getBase()->GetApi(ORT_API_VERSION);
        if (!api) { printf("[ORT] API 版本 %d 不支持\n", ORT_API_VERSION); return false; }
        Ort::InitApi(api);

        deviceId = preferDevice >= 0 ? preferDevice : PickGpu();
        env = new Ort::Env(ORT_LOGGING_LEVEL_ERROR, "ais");
        Ort::SessionOptions so;
        so.SetGraphOptimizationLevel(GraphOptimizationLevel::ORT_ENABLE_ALL);
        if (gc) so.AddConfigEntry("ep.dml.enable_graph_capture", "1");
        // 自旋等待 GPU 完成：延迟最低，但会白烧一个核；--no-spin 关掉换低 CPU
        so.AddConfigEntry("ep.dml.enable_cpu_sync_spinning", spin ? "1" : "0");
        using FnDml = OrtStatus * (*)(OrtSessionOptions*, int);
        auto appendDml = (FnDml)GetProcAddress(hOrt, "OrtSessionOptionsAppendExecutionProvider_DML");
        if (!appendDml) { printf("[ORT] 找不到 DML 导出，将使用 CPU（会极慢）\n"); }
        else {
            OrtStatus* st = appendDml(so, deviceId);
            if (st) {
                printf("[ORT] DML 追加失败: %s\n", api->GetErrorMessage(st));
                api->ReleaseStatus(st);
            }
        }
        try {
            wchar_t wp[MAX_PATH];
            MultiByteToWideChar(CP_UTF8, 0, modelPath.c_str(), -1, wp, MAX_PATH);
            double t0 = NowMs();
            session = new Ort::Session(*env, wp, so);
            double ms = NowMs() - t0;
            Ort::AllocatorWithDefaultOptions alloc;
            inName = session->GetInputNameAllocated(0, alloc).get();
            outName = session->GetOutputNameAllocated(0, alloc).get();
            auto is = session->GetInputTypeInfo(0).GetTensorTypeAndShapeInfo().GetShape();
            if (is.size() == 4) { inShape = { is[0], is[1], is[2], is[3] }; }
            inElems_ = 1;
            for (auto d : inShape) inElems_ *= (size_t)std::max<int64_t>(1, d);
            outShapeFix_ = session->GetOutputTypeInfo(0).GetTensorTypeAndShapeInfo().GetShape();
            memInfo = new Ort::MemoryInfo(Ort::MemoryInfo::CreateCpu(OrtArenaAllocator, OrtMemTypeDefault));
            graphCapture = gc;
            printf("[ORT] 就绪 %.0fms  设备=%d  graph_capture=%s  模型=%s  输入=%lldx%lld\n",
                   ms, deviceId, gc ? "开" : "关", modelPath.c_str(),
                   (long long)inShape[2], (long long)inShape[3]);
            return true;
        } catch (const std::exception& e) {
            printf("[ORT] 创建会话失败: %s\n", e.what());
            return false;
        }
    }

    static int PickGpu() {
        IDXGIFactory1* fac = nullptr;
        CreateDXGIFactory1(__uuidof(IDXGIFactory1), (void**)&fac);
        if (!fac) return 0;
        int best = 0, bestScore = -1;
        for (UINT i = 0;; ++i) {
            IDXGIAdapter1* a = nullptr;
            if (fac->EnumAdapters1(i, &a) == DXGI_ERROR_NOT_FOUND) break;
            DXGI_ADAPTER_DESC1 d{}; a->GetDesc1(&d);
            char n[256] = {0};
            WideCharToMultiByte(CP_UTF8, 0, d.Description, -1, n, 255, nullptr, nullptr);
            a->Release();
            if (d.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) continue;
            int score = (int)(d.DedicatedVideoMemory / (1024 * 1024));
            if (strstr(n, "NVIDIA") || strstr(n, "GeForce") || strstr(n, "Radeon RX")) score += 100000;
            printf("[ORT] 适配器 %u: %s  %lluMB\n", i, n, (unsigned long long)(d.DedicatedVideoMemory / (1024 * 1024)));
            if (score > bestScore) { bestScore = score; best = (int)i; }
        }
        fac->Release();
        return best;
    }

    bool Run(const float* input, std::vector<float>& output, std::vector<int64_t>& outShape) {
        try {
            // 每帧重建输入 Value 并重新 BindInput：
            // DML 下把同一个 Value 长期复用，显存里的输入可能一直停在第一帧（表现为
            // 框永远不动 / 首帧没人的话永远 0 框），必须每帧重新绑定才拿到新画面。
            inValue_ = Ort::Value::CreateTensor<float>(*memInfo, const_cast<float*>(input),
                                                       inElems_, inShape.data(), inShape.size());
            if (!binding_) {
                binding_ = std::make_unique<Ort::IoBinding>(*session);
                // 输出预先绑到固定缓冲，避免每帧分配（图捕获也要求绑定输出）
                size_t elems = 1;
                for (auto d : outShapeFix_) elems *= (size_t)std::max<int64_t>(1, d);
                outBuf_.assign(elems, 0.f);
                outVal_ = Ort::Value::CreateTensor<float>(*memInfo, outBuf_.data(), outBuf_.size(),
                                                          outShapeFix_.data(), outShapeFix_.size());
                binding_->BindOutput(outName.c_str(), outVal_);
            }
            binding_->BindInput(inName.c_str(), inValue_);
            session->Run(Ort::RunOptions{ nullptr }, *binding_);
            binding_->SynchronizeOutputs();     // 等 GPU 落地，否则读到的是上一轮/烧胎数据
            outShape = outShapeFix_;
            output.assign(outBuf_.begin(), outBuf_.end());
            return true;
        } catch (const std::exception& e) {
            printf("[ORT] 推理异常: %s\n", e.what());
            return false;
        }
    }
    Ort::Value inValue_{ nullptr };
    const float* boundBuf_ = nullptr;
    std::unique_ptr<Ort::IoBinding> binding_;
    Ort::Value outVal_{ nullptr };
    std::vector<float> outBuf_;
    std::vector<int64_t> outShapeFix_;
    bool useBinding = true;
};

// ---------------------------------------------------------------- 后处理
static inline float IoU(const Box& a, const Box& b) {
    float xx1 = std::max(a.x1, b.x1), yy1 = std::max(a.y1, b.y1);
    float xx2 = std::min(a.x2, b.x2), yy2 = std::min(a.y2, b.y2);
    float w = std::max(0.0f, xx2 - xx1), h = std::max(0.0f, yy2 - yy1);
    float inter = w * h;
    float ua = (a.x2 - a.x1) * (a.y2 - a.y1) + (b.x2 - b.x1) * (b.y2 - b.y1) - inter;
    return ua > 0 ? inter / ua : 0.0f;
}

// YOLOv8 原始输出 → 过滤 + NMS。支持 [1,4+nc,N] 与 [1,N,4+nc]
static void Decode(const std::vector<float>& out, const std::vector<int64_t>& shape,
                   float conf, float iou, const std::vector<int>& want,
                   std::vector<Box>& boxes, float* maxAny = nullptr) {
    boxes.clear();
    if (shape.size() != 3) return;
    // 通道轴 = 短的那一维（4+nc，通常 10~90），锚点轴 = 长的那一维（2100/8400）
    int64_t d1 = shape[1], d2 = shape[2];
    bool chFirst = (d1 <= d2);                  // true: [1, 4+nc, N]
    int64_t C = chFirst ? d1 : d2;
    int64_t N = chFirst ? d2 : d1;
    int nc = (int)C - 4;
    if (nc <= 0 || N <= 0) return;
    const float* d = out.data();
    auto at = [&](int64_t anchor, int64_t ch) -> float {
        return chFirst ? d[ch * N + anchor] : d[anchor * C + ch];
    };
    for (int64_t i = 0; i < N; ++i) {
        float bestS = 0.f; int bestC = -1;
        for (int c = 0; c < nc; ++c) {
            if (!want.empty() && std::find(want.begin(), want.end(), c) == want.end()) continue;
            float s = at(i, 4 + c);
            if (s > bestS) { bestS = s; bestC = c; }
        }
        if (maxAny && bestC >= 0 && bestS > *maxAny) *maxAny = bestS;   // 诊断用：不过阈值也记最高分
        if (bestC < 0 || bestS < conf) continue;
        float cx = at(i, 0), cy = at(i, 1), w = at(i, 2), h = at(i, 3);
        Box b{ cx - w * 0.5f, cy - h * 0.5f, cx + w * 0.5f, cy + h * 0.5f, bestS, bestC };
        if (w < 4 || h < 4) continue;
        boxes.push_back(b);
    }
    std::sort(boxes.begin(), boxes.end(), [](const Box& a, const Box& b) { return a.score > b.score; });
    std::vector<Box> keep;
    std::vector<bool> dead(boxes.size(), false);
    for (size_t i = 0; i < boxes.size(); ++i) {
        if (dead[i]) continue;
        keep.push_back(boxes[i]);
        for (size_t j = i + 1; j < boxes.size(); ++j) {
            if (dead[j] || boxes[j].cls != boxes[i].cls) continue;
            if (IoU(boxes[i], boxes[j]) > iou) dead[j] = true;
        }
        if (keep.size() >= 64) break;
    }
    boxes.swap(keep);
}

// ---------------------------------------------------------------- 选目标
struct TargetPick {
    int idx = -1;
    float dist = 0;
    float dx = 0, dy = 0;   // 相对准星
};

static TargetPick SelectTarget(const std::vector<Box>& boxes, float cx, float cy,
                               float range, int prevIdx, float) {
    TargetPick best;
    float bestScore = 1e9f;
    for (size_t i = 0; i < boxes.size(); ++i) {
        const Box& b = boxes[i];
        float bx = b.cx(), by = b.cy();
        float d = std::hypot(bx - cx, by - cy);
        if (d > range) continue;
        // 头部优先：头部距离按 0.75 折算，身体按 1.0
        float w = (b.cls == 1) ? 0.75f : 1.0f;
        if ((int)i == prevIdx) w *= 0.85f;          // 保持锁定的惯性
        float s = d * w;
        if (s < bestScore) { bestScore = s; best.idx = (int)i; best.dist = d; best.dx = bx - cx; best.dy = by - cy; }
    }
    return best;
}

// ---------------------------------------------------------------- 注入
// v2 自瞄控制器：
//   1) 在线估计「1 个鼠标计数 = 多少 ROI 像素」，不依赖游戏内灵敏度设置
//   2) 距离分档增益：远距离猛拉、近距离细调，避免过冲
//   3) 目标速度预测（lead），打移动目标不落后
//   4) 命中判断带滞回，避免在 3px 附近抖动
struct AimController {
    float fracX = 0, fracY = 0;
    float countsPerPixel = 1.0f;      // 游戏内设置给的初值，之后由 pxPerCount 覆盖
    Config* cfg = nullptr;
    bool locked = false;

    // --- 在线标定：pxPerCount = 每 1 个鼠标计数让画面目标移动多少 ROI 像素 ---
    float pxPerCount = 0.0f;          // 0 = 还没标定出来
    int   lastIdx = -1;
    float lastErrX = 0, lastErrY = 0;
    int   lastIx = 0, lastIy = 0;     // 上一帧实际注入的计数
    // --- 目标速度（ROI 像素/秒，EMA）---
    float vx = 0, vy = 0;
    float lastTargetX = 0, lastTargetY = 0;
    int   lastSeenMs = 0;

    // 注入出口。默认走 SendInput；测试时把 sink 指过去，就能脱离游戏做闭环仿真
    void (*sink)(int dx, int dy, void* ctx) = nullptr;
    void* sinkCtx = nullptr;

    void Move(int dx, int dy) {
        if (dx == 0 && dy == 0) return;
        if (sink) { sink(dx, dy, sinkCtx); return; }
        INPUT in{};
        in.type = INPUT_MOUSE;
        in.mi.dx = dx; in.mi.dy = dy;
        in.mi.dwFlags = MOUSEEVENTF_MOVE;
        SendInput(1, &in, sizeof(INPUT));
    }

    // 压枪：按住左键满 delay 之后按 每100ms 强度 匀速下拉，可带角度
    float fireT = 0.0f;
    void Recoil(float dt) {
        if (!cfg || !cfg->recoil) { fireT = 0.0f; return; }
        bool fire = (GetAsyncKeyState(VK_LBUTTON) & 0x8000) != 0;
        if (!fire) { fireT = 0.0f; return; }
        fireT += dt * 1000.0f;
        if (fireT < cfg->recoil_delay_ms) return;
        float v = cfg->recoil_strength * (dt * 1000.0f / 100.0f);
        float a = cfg->recoil_angle_deg * 3.14159265358979f / 180.0f;
        fracX += std::sin(a) * v;
        fracY += std::cos(a) * v;
        int ix = (int)std::trunc(fracX), iy = (int)std::trunc(fracY);
        if (ix || iy) { Move(ix, iy); fracX -= (float)ix; fracY -= (float)iy; }
    }

    void Reset() {
        locked = false; fracX = fracY = 0; lastIdx = -1;
        lastIx = lastIy = 0; vx = vy = 0; lastSeenMs = 0; seenFrames = 0;
    }

    // 每帧更新目标速度。关键：ROI 跟着镜头走，所以我们自己注入的鼠标也会让目标在画面里位移，
    // 必须把「上一帧注入造成的那部分位移」扣掉，剩下的才是目标真实速度（否则前馈会自己打自己）。
    void UpdateVelocity(float tx, float ty, int nowMs) {
        if (lastSeenMs > 0) {
            float dts = (nowMs - lastSeenMs) / 1000.0f;
            float ppc = (pxPerCount > 0.05f) ? pxPerCount : 1.0f / std::max(0.05f, countsPerPixel);
            if (dts > 0.001f && dts < 0.25f) {
                float inst_x = ((tx - lastTargetX) + (float)lastIx * ppc) / dts;
                float inst_y = ((ty - lastTargetY) + (float)lastIy * ppc) / dts;
                // 目标瞬移（换人/误检）时不要污染速度
                if (std::fabs(inst_x) < 4000.0f && std::fabs(inst_y) < 4000.0f) {
                    vx += (inst_x - vx) * 0.35f;
                    vy += (inst_y - vy) * 0.35f;
                }
            }
        }
        lastTargetX = tx; lastTargetY = ty; lastSeenMs = nowMs;
    }

    // 用「上帧误差 → 本帧误差」的变化反推 pxPerCount
    // 注入量自适应（在 pxPerCount 之外再套一层倍率）：
    // 误差长期压不下去 = 每计数位移被低估 → 加码；来回翻 = 过冲 → 减码
    float cppScale = 1.0f;
    int notConverged = 0;
    int flips = 0;
    float lastErrSigned = 0.0f;

    int calibSamples = 0;
    int seenFrames = 0;
    void Calibrate(float errX, float errY) {
        // 标定只在「目标基本静止 + 注入量够大」时做；收敛后只做极慢跟踪，
        // 否则移动目标的位移会被误当成灵敏度误差，把 pxPerCount 带跑偏
        if (calibSamples > 14) return;
        int ix = lastIx, iy = lastIy;
        if (std::abs(ix) >= 3) {
            float est = -(errX - lastErrX) / (float)ix;      // 注入了 ix，误差应减少 ix*pxPerCount
            if (est > 0.05f && est < 12.0f) {
                pxPerCount = (pxPerCount <= 0.0f) ? est : (pxPerCount * 0.75f + est * 0.25f);
                ++calibSamples;
            }
        }
        if (std::abs(iy) >= 3) {
            float est = -(errY - lastErrY) / (float)iy;
            if (est > 0.05f && est < 12.0f) {
                pxPerCount = (pxPerCount <= 0.0f) ? est : (pxPerCount * 0.75f + est * 0.25f);
                ++calibSamples;
            }
        }
    }

    // 距离分档增益：越远越猛，越近越稳
    static float GainFor(float dist, float base, float lockPower, bool smooth) {
        float g;
        if (dist > 90.0f)      g = 0.46f;    // 远处：一把拉过去
        else if (dist > 40.0f) g = 0.36f;
        else if (dist > 16.0f) g = 0.28f;
        else                   g = 0.22f;    // 近距离细调，别抖
        g *= base;
        g *= (1.0f + 0.12f * std::max(0.0f, lockPower - 1.0f));
        if (smooth) g *= 0.92f;
        return std::min(g, AIM_GAIN_CEIL_HARD);
    }

    // tp.dx/dy 已经带上了速度预测（见调用处）
    void Step(const TargetPick& tp, float dt, bool hotkeyDown) {
        if (!hotkeyDown || tp.idx < 0) { Reset(); return; }

        // 换目标时清掉标定用的上帧数据，避免拿别人的位移去算
        if (tp.idx != lastIdx) { lastIx = lastIy = 0; lastErrX = tp.dx; lastErrY = tp.dy; }

        float errX = tp.dx, errY = tp.dy;
        float dist = std::hypot(errX, errY);
        if (dist <= AIM_ENGAGE_PX) {                 // 已经在准星上，停手（不加计数，避免抖动）
            locked = true; fracX = fracY = 0;
            lastErrX = errX; lastErrY = errY; lastIx = lastIy = 0; lastIdx = tp.idx;
            return;
        }
        if (dist > cfg->aim_range) { Reset(); return; }

        if (std::hypot(vx, vy) < 15.0f) Calibrate(errX, errY);

        float base = cfg->aim_speed / 10.0f;
        float gain = GainFor(dist, base, cfg->lock_power, cfg->smooth);

        // 前馈（跟住目标速度）+ 比例（消残差）：只靠比例项会留下 v*dt/gain 的稳态滞后
        float stepX = errX * gain + vx * dt;
        float stepY = errY * gain + vy * dt;
        float maxStep = AIM_MAX_PX_PER_SEC * dt;
        stepX = std::clamp(stepX, -maxStep, maxStep);
        stepY = std::clamp(stepY, -maxStep, maxStep);
        stepX = std::clamp(stepX, -AIM_MAX_PIXELS, AIM_MAX_PIXELS);
        stepY = std::clamp(stepY, -AIM_MAX_PIXELS, AIM_MAX_PIXELS);

        // 像素 → 计数：标定完成就用实测值，否则退回配置里的 counts_per_pixel
        float cpp = ((pxPerCount > 0.05f) ? (1.0f / pxPerCount) : countsPerPixel) * cppScale;

        fracX += stepX * cpp;
        fracY += stepY * cpp;
        int ix = (int)std::trunc(fracX);
        int iy = (int)std::trunc(fracY);
        // 按 ≤10 计数分块，模拟原版手感
        int n = std::max(1, (std::max(abs(ix), abs(iy)) + 9) / 10);
        for (int k = 0; k < n; ++k) {
            int sx = ix / n, sy = iy / n;
            if (k == n - 1) { sx = ix - (n - 1) * (ix / n); sy = iy - (n - 1) * (iy / n); }
            Move(sx, sy);
        }
        fracX -= (float)ix; fracY -= (float)iy;

        lastErrX = errX; lastErrY = errY; lastIx = ix; lastIy = iy; lastIdx = tp.idx;
        locked = true;
    }
};

// ---------------------------------------------------------------- 叠加层
struct Overlay {
    HWND hwnd = nullptr;
    HDC memDC = nullptr;
    HBITMAP bmp = nullptr;
    void* bits = nullptr;
    int w = 320, h = 320;
    static LRESULT CALLBACK WndProc(HWND h, UINT m, WPARAM w, LPARAM l) {
        if (m == WM_DESTROY) return 0;
        return DefWindowProcW(h, m, w, l);
    }
    bool Init(int x, int y, int ww, int hh) {
        w = ww; h = hh;
        WNDCLASSEXW wc{ sizeof(wc) };
        wc.lpfnWndProc = WndProc;
        wc.hInstance = GetModuleHandleW(nullptr);
        wc.lpszClassName = L"ais_overlay";
        RegisterClassExW(&wc);
        hwnd = CreateWindowExW(WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
                               L"ais_overlay", L"ais", WS_POPUP, x, y, w, h,
                               nullptr, nullptr, wc.hInstance, nullptr);
        if (!hwnd) return false;
        SetLayeredWindowAttributes(hwnd, RGB(255, 0, 255), 0, LWA_COLORKEY);
        ShowWindow(hwnd, SW_SHOWNOACTIVATE);
        HDC screen = GetDC(nullptr);
        memDC = CreateCompatibleDC(screen);
        BITMAPINFO bi{};
        bi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
        bi.bmiHeader.biWidth = w; bi.bmiHeader.biHeight = -h;
        bi.bmiHeader.biPlanes = 1; bi.bmiHeader.biBitCount = 32;
        bi.bmiHeader.biCompression = BI_RGB;
        bmp = CreateDIBSection(memDC, &bi, DIB_RGB_COLORS, &bits, nullptr, 0);
        SelectObject(memDC, bmp);
        ReleaseDC(nullptr, screen);
        return bmp != nullptr;
    }
    void Draw(const std::vector<Box>& boxes, const TargetPick& tp, float fps, float ms,
              float cx, float cy, bool aimOnNow, float maxAny, float meanLum) {
        if (!hwnd) return;
        // 清成色键
        uint32_t* p = (uint32_t*)bits;
        std::fill(p, p + (size_t)w * h, 0x00FF00FFu);
        auto line = [&](int x0, int y0, int x1, int y1, uint32_t c) {
            int dx = abs(x1 - x0), dy = abs(y1 - y0);
            int sx = x0 < x1 ? 1 : -1, sy = y0 < y1 ? 1 : -1;
            int err = dx - dy;
            for (;;) {
                if (x0 >= 0 && x0 < w && y0 >= 0 && y0 < h) p[(size_t)y0 * w + x0] = c;
                if (x0 == x1 && y0 == y1) break;
                int e2 = 2 * err;
                if (e2 > -dy) { err -= dy; x0 += sx; }
                if (e2 < dx) { err += dx; y0 += sy; }
            }
        };
        for (size_t i = 0; i < boxes.size(); ++i) {
            const Box& b = boxes[i];
            uint32_t c = (b.cls == 1) ? 0x0000FF00u : 0x000000FFu;   // 头绿 身蓝（缓冲是 BGRA，字节序 B,G,R,A → 0x000000FF 就是纯蓝）
            int x1 = (int)b.x1, y1 = (int)b.y1, x2 = (int)b.x2, y2 = (int)b.y2;
            line(x1, y1, x2, y1, c); line(x2, y1, x2, y2, c);
            line(x2, y2, x1, y2, c); line(x1, y2, x1, y1, c);
        }
        // 准星
        line((int)cx - 8, (int)cy, (int)cx + 8, (int)cy, 0x00FFFFFFu);
        line((int)cx, (int)cy - 8, (int)cx, (int)cy + 8, 0x00FFFFFFu);
        if (tp.idx >= 0 && tp.idx < (int)boxes.size()) {
            const Box& b = boxes[tp.idx];
            line((int)b.cx() - 3, (int)b.cy(), (int)b.cx() + 3, (int)b.cy(), 0x0000FFFFu);
            line((int)b.cx(), (int)b.cy() - 3, (int)b.cx(), (int)b.cy() + 3, 0x0000FFFFu);
        }
        HDC dc = GetDC(hwnd);
        BitBlt(dc, 0, 0, w, h, memDC, 0, 0, SRCCOPY);
        wchar_t txt[128];
        swprintf_s(txt, L"%s %.0fFPS %.2fms box=%zu p=%.2f lum=%.0f %s%s", aimOnNow ? L"自瞄开" : L"自瞄关",
                   fps, ms, boxes.size(), maxAny, meanLum,
                   (tp.idx >= 0) ? L"锁定" : L"搜索", (meanLum < 3.f) ? L" 黑屏!" : L"");
        // 黑底，免得叠在浅色画面上看不清
        RECT rc{ 4, 2, 4 + 8 * (LONG)wcslen(txt) + 8, 20 };
        HBRUSH bk = CreateSolidBrush(RGB(0, 0, 0));
        FillRect(dc, &rc, bk);
        DeleteObject(bk);
        SetBkMode(dc, TRANSPARENT);
        SetTextColor(dc, RGB(0, 255, 255));
        TextOutW(dc, 8, 4, txt, (int)wcslen(txt));
        ReleaseDC(hwnd, dc);
    }
};

// 把 320x320 BGRA 帧存成 24 位 BMP（手写头，不依赖 GDI+）
static bool SaveBmp320(const std::string& path, const uint8_t* px, int pitch) {
    FILE* f = FOpenUtf8(path, "wb");
    if (!f) return false;
    const int w = 320, h = 320, rowsz = w * 3, filesz = 54 + rowsz * h;
    uint8_t hd[54]{};
    hd[0] = 'B'; hd[1] = 'M';
    memcpy(&hd[2], &filesz, 4);
    int off = 54; memcpy(&hd[10], &off, 4);
    int bisz = 40; memcpy(&hd[14], &bisz, 4);
    memcpy(&hd[18], &w, 4); memcpy(&hd[22], &h, 4);
    short planes = 1, bpp = 24;
    memcpy(&hd[26], &planes, 2); memcpy(&hd[28], &bpp, 2);
    memcpy(&hd[34], &rowsz, 4);
    fwrite(hd, 1, 54, f);
    std::vector<uint8_t> row((size_t)rowsz);
    for (int y = h - 1; y >= 0; --y) {                 // BMP 自下而上
        const uint8_t* s = px + (size_t)y * pitch;
        for (int x = 0; x < w; ++x) { row[x * 3] = s[x * 4]; row[x * 3 + 1] = s[x * 4 + 1]; row[x * 3 + 2] = s[x * 4 + 2]; }
        fwrite(row.data(), 1, row.size(), f);
    }
    fclose(f);
    return true;
}
// ---------------------------------------------------------------- 热键
static int VkFromName(const std::string& n) {
    if (n.size() > 2 && (n[0] == 'V' || n[0] == 'v') && (n[1] == 'K' || n[1] == 'k')) {
        char c = n[2];
        if (c >= '0' && c <= '9') return '0' + (c - '0');
        if (c >= 'A' && c <= 'Z') return c;
        if (c >= 'a' && c <= 'z') return c - 'a' + 'A';
    }
    return 'T';
}
static bool KeyDown(int vk) { return (GetAsyncKeyState(vk) & 0x8000) != 0; }

// ---------------------------------------------------------------- 主程序
// 读一张 BMP（24/32bpp 未压缩），必要时最近邻缩放到 320x320，输出 BGRA 缓冲。
// 用来把截图喂进同一条 Preprocess -> Run -> Decode 流水线做离线回归。
static bool LoadBmp320(const std::string& path, std::vector<uint8_t>& outBgra) {
    FILE* f = FOpenUtf8(path, "rb");
    if (!f) { printf("[bmp] 打不开 %s\n", path.c_str()); return false; }
    fseek(f, 0, SEEK_END); long n = ftell(f); fseek(f, 0, SEEK_SET);
    if (n < 54) { fclose(f); printf("[bmp] file too small\n"); return false; }
    std::vector<uint8_t> buf((size_t)n);
    if (fread(buf.data(), 1, buf.size(), f) != buf.size()) { fclose(f); printf("[bmp] read fail\n"); return false; }
    fclose(f);
    if (buf[0] != 'B' || buf[1] != 'M') { printf("[bmp] not a BMP\n"); return false; }
    int off = 0, w = 0, hh = 0, comp = 0;
    short bpp = 0;
    memcpy(&off, &buf[10], 4);
    memcpy(&w, &buf[18], 4);
    memcpy(&hh, &buf[22], 4);
    memcpy(&bpp, &buf[28], 2);
    memcpy(&comp, &buf[30], 4);
    if (w <= 0 || hh == 0 || (bpp != 24 && bpp != 32) || comp != 0) {
        printf("[bmp] need uncompressed 24/32bpp, got w=%d h=%d bpp=%d comp=%d\n", w, hh, (int)bpp, comp);
        return false;
    }
    bool bottomUp = hh > 0;
    int h = bottomUp ? hh : -hh;
    int stride = ((w * bpp / 8) + 3) & ~3;
    outBgra.assign((size_t)320 * 320 * 4, 0);
    for (int y = 0; y < 320; ++y) {
        int sy = (h == 320) ? y : (int)((long long)y * h / 320);
        int yy = bottomUp ? (h - 1 - sy) : sy;
        const uint8_t* row = buf.data() + off + (size_t)yy * stride;
        for (int x = 0; x < 320; ++x) {
            int sx = (w == 320) ? x : (int)((long long)x * w / 320);
            const uint8_t* q = row + (size_t)sx * (bpp / 8);
            uint8_t* d = &outBgra[((size_t)y * 320 + x) * 4];
            d[0] = q[0]; d[1] = q[1]; d[2] = q[2]; d[3] = 255;
        }
    }
    printf("[bmp] %s  %dx%d %dbpp\n", path.c_str(), w, h, (int)bpp);
    return true;
}

// 先声明 DPI 感知再建 DXGI：否则进程是「DPI 不感知」的，DXGI 报给你的输出尺寸是
// 缩放后的逻辑尺寸（本机 1920x1080 会变成 1536x864），算出来的 ROI 中心就偏了，
// 抓到的是屏幕左上一块「别的地方」，模型自然什么都看不见。
static void EnableDpiAwareness() {
    static bool done = false;
    if (done) return;
    done = true;
    typedef BOOL(WINAPI* SetCtx)(HANDLE);
    HMODULE u32 = GetModuleHandleW(L"user32.dll");
    auto setCtx = u32 ? (SetCtx)GetProcAddress(u32, "SetProcessDpiAwarenessContext") : nullptr;
    BOOL ok = setCtx ? setCtx((HANDLE)-4) : FALSE;      // Per-Monitor v2
    if (!ok) SetProcessDPIAware();
}

// ---------------------------------------------------------------- 模型路径解析
// ais.exe 和 aisgui.exe（gui.cpp 直接 #include 本文件）共用这一套。
// 顺序按"本机能读到的概率"排，最后才回落到作者机器上的绝对路径：
//   1. settings.json / --model 给的路径（Python 版写的就是这个字段，可能是 416 模型）
//   2. "..\" 前缀（老配置里相对仓库根写的写法）
//   3. exe 同级 models\yolov8n_320.onnx —— 仓库自带，C++ 版的兜底
//   4. models\ 相对当前工作目录
//   5. ..\cpp\models\（从仓库根启动时）
//   6. 作者机器上的绝对路径（历史遗留，别人机器永远读不到，只留作最后一条）
static const char* kBundledModel = "yolov8n_320.onnx";

static std::string ExeDirPath() {
    char p[MAX_PATH] = {0};
    GetModuleFileNameA(nullptr, p, MAX_PATH);
    std::string s(p);
    size_t k = s.find_last_of("\\/");
    return k == std::string::npos ? std::string(".") : s.substr(0, k);
}

static long long FileSizeAt(const std::string& path) {
    WIN32_FILE_ATTRIBUTE_DATA d{};
    if (!GetFileAttributesExA(path.c_str(), GetFileExInfoStandard, &d)) return -1;
    return ((long long)d.nFileSizeHigh << 32) | (long long)d.nFileSizeLow;
}

static std::vector<std::string> ModelCandidates(const std::string& cfgModel) {
    std::vector<std::string> v;
    if (!cfgModel.empty()) { v.push_back(cfgModel); v.push_back("..\\" + cfgModel); }
    v.push_back(ExeDirPath() + "\\models\\" + kBundledModel);
    v.push_back(std::string("models\\") + kBundledModel);
    v.push_back(std::string("..\\cpp\\models\\") + kBundledModel);
    v.push_back(kDefaultModel);
    return v;
}

// 空串 = 一个候选都读不到（这时识别必然是 0 框，调用方要给出明确提示）
static std::string ResolveModelPath(const std::string& cfgModel) {
    for (auto& c : ModelCandidates(cfgModel))
        if (FileSizeAt(c) > 1024) return c;
    return std::string();
}

int main(int argc, char** argv) {
    EnableDpiAwareness();
    SetConsoleOutputCP(CP_UTF8);
    setvbuf(stdout, nullptr, _IONBF, 0);   // 不缓冲：重定向到文件也能实时看到输出
    std::string cfgPath = "..\\Data\\settings.json";
    std::string modelOverride;
    int benchFrames = 0;
    bool noAim = false, noOverlay = false, noGc = false, dumpMode = false, noSpin = false, holdMode = false, traceMode = false;
    bool forceGdi = false;
    bool gcOn = false;
    std::string bmpPath;
    std::string shotPath;
    std::vector<uint8_t> shotBuf;
    int shotCount = 0;
    Config cfg;
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "--config" && i + 1 < argc) cfgPath = argv[++i];
        else if (a == "--model" && i + 1 < argc) modelOverride = argv[++i];
        else if (a == "--gpu" && i + 1 < argc) cfg.dml_device = atoi(argv[++i]);
        else if (a == "--fps" && i + 1 < argc) cfg.fps_limit = atoi(argv[++i]);
        else if (a == "--bench" && i + 1 < argc) benchFrames = atoi(argv[++i]);
        else if (a == "--sens" && i + 1 < argc) cfg.counts_per_pixel = (float)atof(argv[++i]);
        else if (a == "--no-aim") noAim = true;
        else if (a == "--no-overlay") noOverlay = true;
        else if (a == "--gdi") forceGdi = true;
        else if (a == "--no-gc") noGc = true;
        else if (a == "--no-spin") noSpin = true;
        else if (a == "--hold") holdMode = true;
        else if (a == "--gc") gcOn = true;
        else if (a == "--dump") dumpMode = true;
        else if (a == "--trace") traceMode = true;
        else if (a == "--shot" && i + 1 < argc) shotPath = argv[++i];
        else if (a == "--bmp" && i + 1 < argc) bmpPath = argv[++i];
        else if (a == "--help") {
            printf("用法: ais.exe [--config PATH] [--model PATH] [--gpu N] [--fps N]\n"
                   "             [--bench N] [--sens X] [--no-aim] [--no-overlay] [--no-gc]\n"
                   "             [--dump] [--shot out.bmp] [--no-spin] [--hold] [--gdi]\n"
                   "热键: lockKey（默认 T）或 F9 切换自瞄 / F8 存一张截图 / F10 退出\n"
                   "      --hold 改成按住才瞄准（默认是切换）\n");
            return 0;
        }
    }
    LoadConfig(cfgPath, cfg);
    if (!modelOverride.empty()) cfg.model_file = modelOverride;

    // 模型路径解析（顺序很重要：先找能真读到的，最后才回落到作者机器的绝对路径）
    std::string modelPath = ResolveModelPath(cfg.model_file);
    if (modelPath.empty()) {
        printf("[模型] 全部候选都读不到，识别必然是 0 框：\n");
        for (auto& c : ModelCandidates(cfg.model_file)) printf("        × %s\n", c.c_str());
        printf("      把任意 yolov8s-320.onnx 复制成 %s\\models\\%s 即可\n",
               ExeDirPath().c_str(), kBundledModel);
        return 3;
    }
    if (modelPath != cfg.model_file)
        printf("[模型] 配置里是 %s，实际用 %s\n", cfg.model_file.c_str(), modelPath.c_str());
    // 默认就用 settings.json 里那个 FP32 模型（和 Python 版完全同一个文件）：
    // 实测 FP32 + DML 图捕获 推理 0.5ms，和 FP16 一样快，所以没必要冒量化掉精度的风险。
    // 想省显存可以手动加：--model models\v8s_320_fp16.onnx

    printf("=== AIS-CPP 启动 ===\n");
    Capture cap;
    cap.roi = 320;
    if (forceGdi) { if (!cap.InitGdi()) { printf("GDI 抓屏初始化失败\n"); return 1; } }
    else if (!cap.Init()) { printf("抓屏初始化失败\n"); return 1; }
    printf("[抓屏] %s\n", cap.info.c_str());

    Engine eng;
    // 重要：DML graph_capture 在「输入走 CPU 缓冲」的用法下会把输出冻在第一帧，
    // 之后 p/框 全是旧值（实测 p=0.013 恒定、旋转视角也不变）。所以默认关掉，
    // 需要实验性提速时显式加 --gc。
    if (!eng.Load(modelPath, cfg.dml_device, gcOn, !noSpin)) return 1;

    // 输入尺寸校验：本文件整条管线按 320 裁图/预处理（Capture::roi / Preprocess / input 缓冲），
    // 一旦模型是 416/640，喂进去的张量长度对不上 -> ORT 每帧抛异常 -> 表现为"识别不到人"。
    if (eng.InputSide() != 320) {
        printf("[模型] 输入 %lldx%lld，C++ 管线只支持 320 —— 换回 320 模型\n",
               (long long)eng.inShape[2], (long long)eng.inShape[3]);
        std::string alt = ExeDirPath() + "\\models\\" + kBundledModel;
        bool ok = FileSizeAt(alt) > 1024 && eng.Load(alt, cfg.dml_device, gcOn, !noSpin)
                  && eng.InputSide() == 320;
        if (!ok) { printf("[模型] 没有可用的 320 模型：--model models\\xxx_320.onnx\n"); return 3; }
        printf("[模型] 已回退到内置 320 模型 %s\n", alt.c_str());
    }

    // 用 COCO 80 类模型（比如仓库自带的 yolov8n）时，类 1 是 bicycle 而不是"头"。
    // 老配置默认 classes={0,1}，会把自行车/大巴之类的框当头部目标，表现为"乱瞄、不认人"。
    if (eng.NumClasses() >= 80 && cfg.classes.size() > 1) {
        cfg.classes.assign(1, 0);
        printf("[模型] %d 类 COCO 模型：目标类别自动收窄为 0(人)\n", eng.NumClasses());
    }

        if (!bmpPath.empty()) {          // 离线：读一张图 -> 预处理 -> 推理 -> 解码，打完就退
        std::vector<uint8_t> bgra;
        if (!LoadBmp320(bmpPath, bgra)) return 2;
        std::vector<float> in(3 * 320 * 320, 0.f);
        Preprocess(bgra.data(), 320 * 4, 320, 320, in.data());
        std::vector<float> out; std::vector<int64_t> osh;
        eng.Run(in.data(), out, osh);
        float maxAny = 0.f;
        std::vector<Box> boxes;
        Decode(out, osh, cfg.conf, cfg.iou, cfg.classes, boxes, &maxAny);
        double sr = 0, sg = 0, sb = 0;
        for (int i = 0; i < 320 * 320; ++i) { sb += bgra[i * 4]; sg += bgra[i * 4 + 1]; sr += bgra[i * 4 + 2]; }
        printf("[bmp] 亮度 R=%.1f G=%.1f B=%.1f\n", sr / (320 * 320), sg / (320 * 320), sb / (320 * 320));
        int nch = (osh.size() > 2 && osh[1] < osh[2]) ? 1 : 2;
        int nc = (int)osh[nch] - 4;
        printf("[bmp] 通道=%d 类别=%d 最高类别分=%.3f\n", (int)osh[nch], nc, maxAny);
        printf("[bmp] 阈值 %.2f 下解出 %zu 个框\n", cfg.conf, boxes.size());
        for (auto& b: boxes) printf("        cls=%d score=%.3f  center=(%.0f,%.0f)  %.0fx%.0f\n",
                                    b.cls, b.score, (b.x1 + b.x2) * 0.5f, (b.y1 + b.y2) * 0.5f, b.x2 - b.x1, b.y2 - b.y1);
        return 0;
    }

Overlay ov;
    bool overlayOk = false;
    if (cfg.overlay && !noOverlay) overlayOk = ov.Init(cap.roiX, cap.roiY, cap.roi, cap.roi);

    AimController aim; aim.cfg = &cfg; aim.countsPerPixel = cfg.counts_per_pixel;
    const int lockVk = VkFromName(cfg.lock_key);
    printf("[瞄准] 热键=0x%02X  灵敏度=%.2f 计数/像素  自瞄=%s\n", lockVk, aim.countsPerPixel,
           (cfg.aim_enabled && !noAim) ? "开" : "关");

    std::vector<float> input((size_t)3 * 320 * 320, 0.f);
    std::vector<float> output;
    std::vector<int64_t> outShape;
    std::vector<Box> boxes;
    TargetPick tp;
    int prevIdx = -1;
    bool aimOn = !noAim;                  // 软件层允许自瞄（--no-aim 关）
    bool aimActive = !noAim;              // 用户当前开没开（T / F9 切换）
    float maxAny = 0.f;                   // 本帧最高类别分（诊断）
    float meanLum = 255.f;                // 抓屏画面平均亮度（黑屏诊断）
    bool shotNow = false;
    int shotSeq = 1;
    bool running = true;
    Stats sCap, sPre, sInf, sPost, sTotal, sAim;
    int frames = 0, detFrames = 0, reuseFrames = 0, statFrames = 0;
    long long totalFrames = 0;   // 累计帧数（frames 每秒会被清零，用于统计打印）
    const int WARMUP = 20;   // 前 20 帧含图捕获录图，不计入统计
    bool haveInput = false;
    double statT0 = NowMs();
    double frameT0 = NowMs();
    const float CX = 160.f, CY = 160.f;
    int emptyFrames = 0;

    while (running) {
        if (KeyDown(VK_F10)) break;
        static bool f9prev = false;
        bool f9 = KeyDown(VK_F9);
        if (f9 && !f9prev) {
            aimActive = !aimActive;
            printf("[瞄准] %s（F9）\n", aimActive ? "开" : "关");
        }
        f9prev = f9;
        static bool lockPrev = false;
        bool lockNow = KeyDown(lockVk);
        if (!holdMode && lockNow && !lockPrev) {
            aimActive = !aimActive;
            printf("[瞄准] %s（切换键 0x%02X）\n", aimActive ? "开" : "关", lockVk);
        }
        lockPrev = lockNow;
        static bool f8prev = false;
        bool f8 = KeyDown(VK_F8);
        if (f8 && !f8prev) { shotNow = true; }
        f8prev = f8;

        double t0 = NowMs();
        const uint8_t* px = nullptr; int pitch = 0;
        if (!cap.Grab(&px, &pitch)) {
            emptyFrames++;
            if (benchFrames > 0 && haveInput) {
                // 基准模式：桌面没更新就复用上一帧输入，保证能测满帧数
                reuseFrames++;
            } else {
                if (overlayOk) ov.Draw(boxes, tp, 0.f, sTotal.avg(), CX, CY, aimActive && aimOn, maxAny, meanLum);
                Sleep(1);
                continue;
            }
        } else {
            haveInput = true;
        }
        double t1 = NowMs();
        if (cap.lastCached) Sleep(4);      // 画面没更新，慢一点跑，别白烧 GPU

        if (px && !cap.useGdi && totalFrames == 20 && !cap.MatchesGdi(px, pitch)) cap.SwitchToGdi();
        if (cap.useGdi && totalFrames > 0 && (totalFrames % 1200) == 0) {
            if (cap.TryDxgiAgain()) printf("[抓屏] DXGI 重新接上了\n");
        }
        if (px && !cap.useGdi) {                 // DXGI 给黑帧（独占全屏）→ 切 GDI
            if (QuickLum(px, pitch, 320) < 2.0f) {
                if (++cap.darkStreak >= 120) {
                    printf("[抓屏] DXGI 连续 120 帧全黑（游戏可能独占全屏），切 GDI BitBlt\n");
                    cap.SwitchToGdi();
                    cap.darkStreak = 0;
                    continue;
                }
            } else cap.darkStreak = 0;
        }
        if (px && !shotPath.empty()) {          // --shot：等 90 帧（叠加层已画上去）再存
            if (++shotCount >= 90) {
                if (SaveBmp320(shotPath, px, pitch)) printf("[shot] 已写出 %s\n", shotPath.c_str());
                break;
            }
        }
        if (px && shotNow) {                    // F8：手动存一张，用来诊断「为什么没识别到」
            char nm[64];
            snprintf(nm, sizeof(nm), "cap_%04d.bmp", shotSeq++);
            if (SaveBmp320(nm, px, pitch)) printf("[截图] %s（上一帧框 %zu 个）\n", nm, boxes.size());
            shotNow = false;
        }
        if (px && (totalFrames % 15 == 0)) {          // 抽样子采样估亮度，用来判断抓到的画面是不是黑的
            unsigned long long sum = 0; int n = 0;
            for (int y = 0; y < 320; y += 8)
                for (int x = 0; x < 320; x += 8) {
                    const uint8_t* q = px + (size_t)y * pitch + x * 4;
                    sum += q[0] + q[1] + q[2]; n += 3;
                }
            meanLum = n ? (float)(sum / n) : 0.f;
        }
        if (px) Preprocess(px, pitch, 320, 320, input.data());
        double t2 = NowMs();
        if (px) cap.Unmap();
        const bool doDump = dumpMode && totalFrames == 40;   // 跳过启动那几帧黑屏/旧帧
        if (doDump) {
            double sr = 0, sg = 0, sb = 0; const double npx = 320.0 * 320.0;
            for (int i = 0; i < 320 * 320; ++i) { sr += input[i]; sg += input[320 * 320 + i]; sb += input[2 * 320 * 320 + i]; }
            printf("[dbg] 第 %lld 帧 输入均值 R=%.1f G=%.1f B=%.1f 抓屏亮度=%.1f\n",
                   (long long)totalFrames, sr / npx * 255, sg / npx * 255, sb / npx * 255, meanLum);
            FILE* f = fopen("dump_input.bin", "wb");
            fwrite(input.data(), sizeof(float), input.size(), f);
            fclose(f);
        }
        if (!eng.Run(input.data(), output, outShape)) break;
        double t3 = NowMs();
        maxAny = 0.f;                                  // 每帧重置诊断分
        Decode(output, outShape, cfg.conf, cfg.iou, cfg.classes, boxes, &maxAny);
        if (traceMode && (totalFrames % 5) == 0) {
            printf("[trace] f=%lld 抓屏=%s%s hr=0x%08llX 框=%zu 最高分=%.3f 亮度=%.0f", (long long)totalFrames,
                   cap.useGdi ? "GDI" : "DXGI", cap.lastCached ? "(复用旧帧)" : "",
                   (unsigned long long)cap.lastHr, boxes.size(), maxAny, meanLum);
            if (!boxes.empty()) printf(" 首框中心=(%.1f,%.1f) 分=%.2f", boxes[0].cx(), boxes[0].cy(), boxes[0].score);
            printf(" 累计复用=%d/%d\n", cap.statCached, cap.statFrames);
            fflush(stdout);
        }
        tp = SelectTarget(boxes, CX, CY, cfg.aim_range, prevIdx, 0.f);
        if (tp.idx >= 0 && tp.idx < (int)boxes.size()) {
            const Box& tb = boxes[tp.idx];
            aim.UpdateVelocity(tb.cx(), tb.cy(), (int)NowMs());
            // 速度预测：按 AIM_LEAD_MS 往前推，封顶 AIM_LEAD_MAX_PX，打横移目标不落后
            float leadS = AIM_LEAD_MS / 1000.0f;
            tp.dx += std::clamp(aim.vx * leadS, -AIM_LEAD_MAX_PX, AIM_LEAD_MAX_PX);
            tp.dy += std::clamp(aim.vy * leadS, -AIM_LEAD_MAX_PX, AIM_LEAD_MAX_PX);
        }
        prevIdx = tp.idx;
        double t4 = NowMs();
        if (doDump) {
            float mout = 0.f;
            for (float v : output) if (v > mout) mout = v;
            printf("[dbg] 输出元素 %zu 个 最大原始值 %.3f 类别段最大 %.3f\n", output.size(), mout, maxAny);
            FILE* f = fopen("dump_output.bin", "wb");
            fwrite(output.data(), sizeof(float), output.size(), f);
            fclose(f);
            f = fopen("dump_meta.txt", "w");
            fprintf(f, "out_shape");
            for (auto d : outShape) fprintf(f, " %lld", (long long)d);
            fprintf(f, "\nboxes %zu\n", boxes.size());
            for (auto& b : boxes)
                fprintf(f, "%.2f %.2f %.2f %.2f %.4f %d\n", b.x1, b.y1, b.x2, b.y2, b.score, b.cls);
            fprintf(f, "target %d dx=%.2f dy=%.2f\n", tp.idx, tp.dx, tp.dy);
            fclose(f);
            printf("[dump] 已写出 dump_input.bin / dump_output.bin / dump_meta.txt，框 %zu 个\n", boxes.size());
            break;
        }

        bool hot = holdMode ? (lockNow && aimOn) : (aimActive && aimOn);
        float dt = (float)((t4 - frameT0) / 1000.0);
        if (dt <= 0 || dt > 0.5f) dt = 1.0f / 120.0f;
        double ta0 = NowMs();
        aim.Step(tp, dt, hot);
        aim.Recoil(dt);
        double ta1 = NowMs();

        if (totalFrames >= WARMUP) {
            sCap.add(t1 - t0); sPre.add(t2 - t1); sInf.add(t3 - t2);
            sPost.add(t4 - t3); sAim.add(ta1 - ta0); sTotal.add(t4 - t0 + (ta1 - ta0));
            statFrames++;
            if (!boxes.empty()) detFrames++;
        }
        frames++;
        totalFrames++;

        if (overlayOk && (totalFrames % 2 == 0)) {
            double fps = 1000.0 / std::max(0.001, sTotal.avg());
            ov.Draw(boxes, tp, (float)fps, (float)sTotal.avg(), CX, CY, aimActive && aimOn, maxAny, meanLum);
        }

        if (benchFrames > 0 && totalFrames >= benchFrames) {
            printf("\n=== 基准 %d 帧（前 %d 帧热身不计）===\n", statFrames, WARMUP);
            printf("抓屏       %.2f ms (p95 %.2f)\n", sCap.avg(), sCap.pct(0.95));
            printf("预处理     %.2f ms\n", sPre.avg());
            printf("推理       %.2f ms (p95 %.2f)\n", sInf.avg(), sInf.pct(0.95));
            printf("后处理     %.2f ms\n", sPost.avg());
            printf("瞄准注入   %.2f ms\n", sAim.avg());
            printf("合计       %.2f ms  →  %.0f FPS\n", sTotal.avg(), 1000.0 / std::max(0.001, sTotal.avg()));
            printf("有检出帧   %d / %d（其中复用输入 %d 帧）\n", detFrames, statFrames, reuseFrames);
            break;
        }

        double now = NowMs();
        if (now - statT0 >= 1000.0) {
            double fps = frames * 1000.0 / (now - statT0);
            printf("[%3.0f FPS] 抓 %.2f | 预 %.2f | 推 %.2f | 后 %.2f | 瞄 %.2f | 总 %.2f ms | 框 %zu 目标 %d\n",
                   fps, sCap.avg(), sPre.avg(), sInf.avg(), sPost.avg(), sAim.avg(), sTotal.avg(),
                   boxes.size(), tp.idx);
            sCap.clear(); sPre.clear(); sInf.clear(); sPost.clear(); sAim.clear(); sTotal.clear();
            frames = 0; detFrames = 0; statT0 = now;
        }
        frameT0 = t4;

        if (cfg.fps_limit > 0) {
            double spent = NowMs() - t0;
            double budget = 1000.0 / cfg.fps_limit;
            if (spent < budget) Sleep((DWORD)std::max(0.0, budget - spent - 0.3));
        }
    }
    printf("[退出] 共 %lld 帧，空转 %d 次\n", totalFrames, emptyFrames);
    return 0;
}
