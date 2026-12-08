// 自瞄控制器闭环仿真：不开游戏，用假目标量「拉枪时间 / 过冲 / 稳态误差 / 跟踪滞后」
// 编译：zig c++ -O2 -std=c++20 -w src\tests\aim_test.cpp -o tests_aim.exe -I.deps\ort\build\native\include -ld3d11 -ldxgi -luser32 -lgdi32
#define main ais_cli_main
#include "../ais.cpp"
#undef main

#include <cstdio>

struct Sim {
    float pxPerCount = 0.5f;    // 1 个鼠标计数 = 画面移动多少 ROI 像素
    float tx = 160, ty = 160;   // 目标在 ROI 里的位置
    float vx = 0, vy = 0;       // 目标速度 px/s
    float lo = 40.0f, hi = 280.0f;   // 目标在镜头里来回横移，不跑出画面
    void Advance(float dt) {
        tx += vx * dt; ty += vy * dt;
        if (vx != 0.0f) {
            if (tx < lo) { tx = lo; vx = -vx; }
            if (tx > hi) { tx = hi; vx = -vx; }
        }
        if (vy != 0.0f) {
            if (ty < lo) { ty = lo; vy = -vy; }
            if (ty > hi) { ty = hi; vy = -vy; }
        }
    }
};

static void Sink(int dx, int dy, void* ctx) {
    Sim* s = (Sim*)ctx;
    s->tx -= dx * s->pxPerCount;
    s->ty -= dy * s->pxPerCount;
}

struct Result { float lockMs, overshoot, steadyErr, maxErr, pxPerCount; };

static float gMin = 0, gMax = 0;
static Result Run(Sim sim, int frames, float dt, float offX, float offY) {
    Config cfg;
    cfg.aim_speed = 10.0f; cfg.lock_power = 2.0f; cfg.smooth = true;
    cfg.aim_range = 208.0f; cfg.counts_per_pixel = 1.0f;

    AimController aim;
    aim.cfg = &cfg;
    aim.countsPerPixel = cfg.counts_per_pixel;
    aim.sink = &Sink;
    aim.sinkCtx = &sim;

    sim.tx = 160.0f + offX;
    sim.ty = 160.0f + offY;

    const float cx = 160.0f, cy = 160.0f;
    int lockFrame = -1;
    float maxErr = 0.f, over = 0.f, errAcc = 0.f;
    int errN = 0;
    float prevDist = 1e9f; float tmin = 1e9f, tmax = -1e9f;
    bool wasInside = false;

    for (int f = 0; f < frames; ++f) {
        float ex = sim.tx - cx, ey = sim.ty - cy;
        float dist = std::hypot(ex, ey);
        maxErr = std::max(maxErr, dist);

        TargetPick tp;
        tp.idx = 0; tp.dx = ex; tp.dy = ey; tp.dist = dist;
        // 和真实主循环一样：先更新目标速度（供前馈用），再做速度预测
        aim.UpdateVelocity(sim.tx, sim.ty, (int)(f * dt * 1000.f));
        float leadS = AIM_LEAD_MS / 1000.0f;
        tp.dx += std::clamp(aim.vx * leadS, -AIM_LEAD_MAX_PX, AIM_LEAD_MAX_PX);
        tp.dy += std::clamp(aim.vy * leadS, -AIM_LEAD_MAX_PX, AIM_LEAD_MAX_PX);
        aim.Step(tp, dt, true);
        sim.Advance(dt);

        float after = std::hypot(sim.tx - cx, sim.ty - cy);
        if (after <= AIM_ENGAGE_PX && lockFrame < 0) lockFrame = f;
        if (after <= AIM_ENGAGE_PX) wasInside = true;
        // 过冲：进过 3px 之后又跑出去的距离
        if (wasInside && after > prevDist + 0.01f) over = std::max(over, after - AIM_ENGAGE_PX);
        prevDist = std::min(prevDist, after);
        if (f >= frames / 2) { errAcc += after; ++errN; }
        tmin = std::min(tmin, sim.tx); tmax = std::max(tmax, sim.tx);
    }
    gMin = tmin; gMax = tmax;
    Result r;
    r.lockMs = (lockFrame < 0) ? -1.f : lockFrame * dt * 1000.f;
    r.overshoot = over;
    r.steadyErr = errN ? errAcc / errN : -1.f;
    r.maxErr = maxErr;
    r.pxPerCount = aim.pxPerCount;
    return r;
}

int main() {
    const float dt = 1.0f / 75.0f;
    printf("[build] %s %s\n", __DATE__, __TIME__);
    printf("=== 自瞄控制器闭环仿真（1 帧 = %.1f ms）===\n", dt * 1000.f);
    printf("%-26s %10s %10s %12s %10s\n", "场景", "命中(ms)", "过冲(px)", "后段误差(px)", "标定px/计数");
    for (float off : {20.f, 60.f, 120.f}) {
        Sim s; s.pxPerCount = 0.5f;
        Result r = Run(s, 90, dt, off, 0.f);
        char nm[64]; snprintf(nm, sizeof(nm), "静止目标 偏移%.0fpx", off);
        printf("%-26s %10.1f %10.2f %12.2f %10.3f   目标x %.0f~%.0f\n", nm, r.lockMs, r.overshoot, r.steadyErr, r.pxPerCount, gMin, gMax);
    }
    for (float v : {100.f, 300.f, 600.f}) {
        Sim s; s.pxPerCount = 0.5f; s.vx = v;
        Result r = Run(s, 150, dt, 60.f, 0.f);
        char nm[64]; snprintf(nm, sizeof(nm), "横移 %.0fpx/s", v);
        printf("%-26s %10.1f %10.2f %12.2f %10.3f   目标x %.0f~%.0f\n", nm, r.lockMs, r.overshoot, r.steadyErr, r.pxPerCount, gMin, gMax);
    }
    // 不同鼠标灵敏度，验证在线标定能自适应
    for (float ppc : {0.25f, 0.5f, 1.0f, 2.0f}) {
        Sim s; s.pxPerCount = ppc;
        Result r = Run(s, 90, dt, 80.f, 0.f);
        char nm[64]; snprintf(nm, sizeof(nm), "灵敏度 %.2f px/计数", ppc);
        printf("%-26s %10.1f %10.2f %12.2f %10.3f   目标x %.0f~%.0f\n", nm, r.lockMs, r.overshoot, r.steadyErr, r.pxPerCount, gMin, gMax);
    }
    return 0;
}
