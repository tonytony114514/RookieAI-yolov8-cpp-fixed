// probe.cpp —— 一次性验证 DXGI 抓屏 + ORT DirectML 推理 的真实耗时
#include <windows.h>
#include <d3d11.h>
#include <dxgi1_2.h>
#include <cstdio>
#include <chrono>
#include <vector>
#include <string>
#include <numeric>
#include <algorithm>

#pragma comment(lib, "d3d11.lib")
#pragma comment(lib, "dxgi.lib")

#define ORT_API_MANUAL_INIT
#include "onnxruntime_cxx_api.h"

static double NowMs() {
    using namespace std::chrono;
    return duration<double, std::milli>(steady_clock::now().time_since_epoch()).count();
}

struct Stats {
    std::vector<double> v;
    void add(double x) { v.push_back(x); }
    double avg() const { return v.empty() ? 0 : std::accumulate(v.begin(), v.end(), 0.0) / v.size(); }
    double pct(double p) const {
        if (v.empty()) return 0;
        std::vector<double> c = v;
        std::sort(c.begin(), c.end());
        size_t i = (size_t)std::min<double>(c.size() - 1, p * (c.size() - 1));
        return c[i];
    }
    double mn() const { return v.empty() ? 0 : *std::min_element(v.begin(), v.end()); }
    double mx() const { return v.empty() ? 0 : *std::max_element(v.begin(), v.end()); }
};

// ---------------- DXGI 抓屏 ----------------
struct Capture {
    ID3D11Device* dev = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    IDXGIOutputDuplication* dup = nullptr;
    ID3D11Texture2D* staging = nullptr;
    int W = 0, H = 0, roiW = 0, roiH = 0, roiX = 0, roiY = 0;
    std::string info;

    bool Init(int roi) {
        roiW = roiH = roi;
        DXGI_FORMAT fmt = DXGI_FORMAT_B8G8R8A8_UNORM;
        D3D_FEATURE_LEVEL fl;
        UINT flags = D3D11_CREATE_DEVICE_BGRA_SUPPORT;
        HRESULT hr = D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, flags, nullptr, 0,
                                       D3D11_SDK_VERSION, &dev, &fl, &ctx);
        if (FAILED(hr)) { info = "D3D11CreateDevice 失败 hr=" + std::to_string(hr); return false; }

        IDXGIDevice* dxgiDev = nullptr;
        dev->QueryInterface(__uuidof(IDXGIDevice), (void**)&dxgiDev);
        IDXGIAdapter* adapter = nullptr;
        dxgiDev->GetAdapter(&adapter);
        DXGI_ADAPTER_DESC ad{}; adapter->GetDesc(&ad);
        char nm[256] = {0};
        WideCharToMultiByte(CP_UTF8, 0, ad.Description, -1, nm, 255, nullptr, nullptr);
        info = std::string("适配器=") + nm;

        IDXGIOutput* output = nullptr;
        HRESULT ho = adapter->EnumOutputs(0, &output);
        if (FAILED(ho)) { info += " EnumOutputs 失败"; return false; }
        DXGI_OUTPUT_DESC od{}; output->GetDesc(&od);
        W = od.DesktopCoordinates.right - od.DesktopCoordinates.left;
        H = od.DesktopCoordinates.bottom - od.DesktopCoordinates.top;
        roiX = (W - roiW) / 2; roiY = (H - roiH) / 2;
        info += " 输出=" + std::to_string(W) + "x" + std::to_string(H);

        IDXGIOutput1* output1 = nullptr;
        output->QueryInterface(__uuidof(IDXGIOutput1), (void**)&output1);
        hr = output1->DuplicateOutput(dev, &dup);
        output1->Release(); output->Release(); adapter->Release(); dxgiDev->Release();
        if (FAILED(hr)) { info += " DuplicateOutput 失败 hr=" + std::to_string(hr); return false; }

        D3D11_TEXTURE2D_DESC sd{};
        sd.Width = roiW; sd.Height = roiH; sd.MipLevels = 1; sd.ArraySize = 1;
        sd.Format = fmt; sd.SampleDesc.Count = 1; sd.Usage = D3D11_USAGE_STAGING;
        sd.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        hr = dev->CreateTexture2D(&sd, nullptr, &staging);
        if (FAILED(hr)) { info += " staging 创建失败"; return false; }
        return true;
    }

    // 抓一帧到 staging 并返回 CPU 指针（BGRA）
    bool Grab(const BYTE** out, int* pitch) {
        IDXGIResource* res = nullptr;
        DXGI_OUTDUPL_FRAME_INFO fi{};
        HRESULT hr = dup->AcquireNextFrame(0, &fi, &res);
        if (hr == DXGI_ERROR_WAIT_TIMEOUT) return false;
        if (FAILED(hr)) return false;
        ID3D11Texture2D* tex = nullptr;
        res->QueryInterface(__uuidof(ID3D11Texture2D), (void**)&tex);
        res->Release();
        if (!tex) { dup->ReleaseFrame(); return false; }
        D3D11_BOX box{ (UINT)roiX, (UINT)roiY, 0, (UINT)(roiX + roiW), (UINT)(roiY + roiH), 1 };
        ctx->CopySubresourceRegion(staging, 0, 0, 0, 0, tex, 0, &box);
        tex->Release();
        dup->ReleaseFrame();
        D3D11_MAPPED_SUBRESOURCE m{};
        hr = ctx->Map(staging, 0, D3D11_MAP_READ, 0, &m);
        if (FAILED(hr)) return false;
        *out = (const BYTE*)m.pData;
        *pitch = (int)m.RowPitch;
        return true;
    }
    void Unmap() { ctx->Unmap(staging, 0); }
};

// ---------------- 预处理 BGRA -> RGB float NCHW ----------------
static void Preprocess(const BYTE* src, int pitch, int w, int h, float* dst) {
    const size_t plane = (size_t)w * h;
    float* r = dst, *g = dst + plane, *b = dst + 2 * plane;
    for (int y = 0; y < h; ++y) {
        const BYTE* row = src + (size_t)y * pitch;
        for (int x = 0; x < w; ++x) {
            const BYTE* p = row + x * 4;
            *b++ = p[0] * (1.0f / 255.0f);
            *g++ = p[1] * (1.0f / 255.0f);
            *r++ = p[2] * (1.0f / 255.0f);
        }
    }
}

int main(int argc, char** argv) {
    int iters = argc > 1 ? atoi(argv[1]) : 50;
    int devId = argc > 3 ? atoi(argv[3]) : 0;
    const char* modelPath = argc > 2 ? argv[2] : "..\\new\\20260406_v8s_320.onnx";

    printf("== 1) DXGI 抓屏 ==\n");
    Capture cap;
    if (!cap.Init(320)) { printf("抓屏初始化失败: %s\n", cap.info.c_str()); return 1; }
    printf("%s\n", cap.info.c_str());

    Stats s_grab, s_map, s_pre;
    std::vector<float> input(3 * 320 * 320);
    int okFrames = 0;
    for (int i = 0; i < 60; ++i) {
        double t0 = NowMs();
        const BYTE* p = nullptr; int pitch = 0;
        if (!cap.Grab(&p, &pitch)) { Sleep(2); continue; }
        double t1 = NowMs();
        Preprocess(p, pitch, 320, 320, input.data());
        double t2 = NowMs();
        cap.Unmap();
        double t3 = NowMs();
        s_grab.add(t1 - t0);
        s_pre.add(t2 - t1);
        s_map.add(t3 - t2);
        okFrames++;
        Sleep(1);
    }
    printf("抓屏 %d 帧: AcquireNextFrame+CopySubresourceRegion %.2fms(p95 %.2f) | CPU 预处理 %.2fms | Unmap %.2fms\n",
           okFrames, s_grab.avg(), s_grab.pct(0.95), s_pre.avg(), s_map.avg());

    printf("== 2) 枚举适配器（DML device_id 顺序） ==\n");
    {
        IDXGIFactory1* fac = nullptr;
        CreateDXGIFactory1(__uuidof(IDXGIFactory1), (void**)&fac);
        if (fac) {
            for (UINT i = 0;; ++i) {
                IDXGIAdapter1* a = nullptr;
                if (fac->EnumAdapters1(i, &a) == DXGI_ERROR_NOT_FOUND) break;
                DXGI_ADAPTER_DESC1 d{};
                a->GetDesc1(&d);
                char n[256] = {0};
                WideCharToMultiByte(CP_UTF8, 0, d.Description, -1, n, 255, nullptr, nullptr);
                printf("  device_id %u: %s  (VRAM %llu MB, flags=%u)\n", i, n,
                       (unsigned long long)(d.DedicatedVideoMemory / (1024 * 1024)), d.Flags);
                a->Release();
            }
            fac->Release();
        }
    }

    printf("== 3) ORT DirectML ==\n");
    HMODULE hOrt = LoadLibraryA("onnxruntime.dll");
    if (!hOrt) { printf("LoadLibrary onnxruntime.dll 失败 %lu\n", GetLastError()); return 1; }
    auto getApiBase = (const OrtApiBase * (__stdcall*)(void))GetProcAddress(hOrt, "OrtGetApiBase");
    if (!getApiBase) { printf("找不到 OrtGetApiBase\n"); return 1; }
    const OrtApi* api = getApiBase()->GetApi(ORT_API_VERSION);
    if (!api) { printf("GetApi(%d) 返回空\n", ORT_API_VERSION); return 1; }
    Ort::InitApi(api);
    printf("ORT 版本 %s / API %d\n", getApiBase()->GetVersionString(), ORT_API_VERSION);

    try {
        Ort::Env env(ORT_LOGGING_LEVEL_WARNING, "probe");
        Ort::SessionOptions so;
        so.SetGraphOptimizationLevel(GraphOptimizationLevel::ORT_ENABLE_ALL);
        bool prof = getenv("PROBE_PROF") != nullptr;
        if (prof) so.EnableProfiling(L"probe_prof");
        bool nmp = (argc > 4 && std::string(argv[4]) == "nmp");
        if (nmp) so.DisableMemPattern();
        if (argc > 4 && std::string(argv[4]) == "gc") {
            so.AddConfigEntry("ep.dml.enable_graph_capture", "1");
            so.AddConfigEntry("ep.dml.enable_cpu_sync_spinning", "1");
            printf("已开启 DML graph capture + cpu sync spinning\n");
        }
        {
            // 1.24 里 DML 走 dml_provider_factory 的导出函数（OrtDmlApi 首成员）
            using FnDmlAppend = OrtStatus * (*)(OrtSessionOptions*, int);
            auto fn = (FnDmlAppend)GetProcAddress(hOrt, "OrtSessionOptionsAppendExecutionProvider_DML");
            if (!fn) {
                printf("找不到 DML 导出函数，退回 CPU\n");
            } else {
                OrtStatus* st = fn(so, devId);
                if (st) {
                    printf("DML 追加失败: %s\n", api->GetErrorMessage(st));
                    api->ReleaseStatus(st);
                } else {
                    printf("DML EP 已追加 device_id=%d\n", devId);
                }
            }
        }
        wchar_t wmodel[MAX_PATH];
        MultiByteToWideChar(CP_UTF8, 0, modelPath, -1, wmodel, MAX_PATH);
        double t0 = NowMs();
        Ort::Session session(env, wmodel, so);
        printf("会话创建 %.1fms\n", NowMs() - t0);

        Ort::AllocatorWithDefaultOptions alloc;
        auto inName = session.GetInputNameAllocated(0, alloc);
        auto outName = session.GetOutputNameAllocated(0, alloc);
        auto inInfo = session.GetInputTypeInfo(0).GetTensorTypeAndShapeInfo();
        auto outInfo = session.GetOutputTypeInfo(0).GetTensorTypeAndShapeInfo();
        auto inShape = inInfo.GetShape();
        auto outShape = outInfo.GetShape();
        printf("输入 %s [", inName.get());
        for (auto d : inShape) printf("%lld ", (long long)d);
        printf("]  输出 %s [", outName.get());
        for (auto d : outShape) printf("%lld ", (long long)d);
        printf("]\n");

        std::array<int64_t, 4> shape{ 1, 3, 320, 320 };
        auto memInfo = Ort::MemoryInfo::CreateCpu(OrtArenaAllocator, OrtMemTypeDefault);

        // 预热
        for (int i = 0; i < 3; ++i) {
            Ort::Value in = Ort::Value::CreateTensor<float>(memInfo, input.data(), input.size(), shape.data(), shape.size());
            const char* ins[] = { inName.get() };
            const char* outs[] = { outName.get() };
            session.Run(Ort::RunOptions{ nullptr }, ins, &in, 1, outs, 1);
        }
        double wall0 = NowMs();
        Stats s_inf;
        for (int i = 0; i < iters; ++i) {
            double a = NowMs();
            Ort::Value in = Ort::Value::CreateTensor<float>(memInfo, input.data(), input.size(), shape.data(), shape.size());
            const char* ins[] = { inName.get() };
            const char* outs[] = { outName.get() };
            auto out = session.Run(Ort::RunOptions{ nullptr }, ins, &in, 1, outs, 1);
            s_inf.add(NowMs() - a);
        }
        printf("吞吐(总墙钟/次) %.2fms | ", (NowMs() - wall0) / iters);
        printf("推理 %d 次: 平均 %.2fms  最小 %.2f  中位 %.2f  p95 %.2f  最大 %.2f\n",
               iters, s_inf.avg(), s_inf.mn(), s_inf.pct(0.5), s_inf.pct(0.95), s_inf.mx());

        if (prof) { Ort::AllocatorWithDefaultOptions a2; char* p = nullptr; api->SessionEndProfiling(session, a2, &p); if (p) { printf("prof -> %s\n", p); api->AllocatorFree(a2, p); } }
        double total_avg = s_grab.avg() + s_pre.avg() + s_map.avg() + s_inf.avg();
        printf("== 合计 %.2fms/帧 ≈ %.0f FPS ==\n", total_avg, 1000.0 / total_avg);
    } catch (const std::exception& e) {
        printf("ORT 异常: %s\n", e.what());
        return 1;
    }
    return 0;
}
