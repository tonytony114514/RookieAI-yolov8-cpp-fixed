// Decode 单元测试：验证 [1,C,N] 与 [1,N,C] 两种布局都能正确解析
// 编译：zig c++ -O2 -std=c++20 -w src\tests\decode_test.cpp -o tests_decode.exe -I.deps\ort\build\native\include -ld3d11 -ldxgi -luser32 -lgdi32
#define main app_main
#include "../ais.cpp"
#undef main

#include <cstdio>

static int g_fail = 0;
#define CHECK(cond, msg) do { if (!(cond)) { printf("  [FAIL] %s\n", msg); g_fail++; } } while (0)

// 在给定布局的缓冲里写一个框
static void PutBox(std::vector<float>& d, bool chFirst, int64_t C, int64_t N,
                   int64_t anchor, float cx, float cy, float w, float h,
                   int cls, float score, int nc) {
    auto at = [&](int64_t a, int64_t ch) -> float& {
        return chFirst ? d[(size_t)(ch * N + a)] : d[(size_t)(a * C + ch)];
    };
    at(anchor, 0) = cx; at(anchor, 1) = cy; at(anchor, 2) = w; at(anchor, 3) = h;
    for (int c = 0; c < nc; ++c) at(anchor, 4 + c) = (c == cls) ? score : 0.02f;
}

static void RunCase(bool chFirst, const char* name) {
    const int64_t C = 10, N = 2100, nc = 6;
    std::vector<float> d((size_t)C * N, 0.0f);
    // 背景锚点：把自己当坐标填成随机值但分数很低
    for (int64_t a = 0; a < N; ++a) {
        if (a == 100 || a == 900 || a == 1500) continue;
        PutBox(d, chFirst, C, N, a, 160.f, 160.f, 8.f, 8.f, 0, 0.01f, nc);
    }
    PutBox(d, chFirst, C, N, 100, 160.f, 200.f, 30.f, 60.f, 1, 0.92f, nc);  // 头
    PutBox(d, chFirst, C, N, 900, 120.f, 180.f, 50.f, 100.f, 0, 0.55f, nc); // 身体
    PutBox(d, chFirst, C, N, 1500, 300.f, 100.f, 40.f, 80.f, 2, 0.99f, nc); // 队友(不想要)

    std::vector<int64_t> shape = chFirst ? std::vector<int64_t>{1, C, N}
                                         : std::vector<int64_t>{1, N, C};
    std::vector<Box> boxes;
    std::vector<int> want{0, 1};
    Decode(d, shape, 0.30f, 0.45f, want, boxes);

    printf("[%s] shape=[1,%lld,%lld] → 框 %zu 个\n", name,
           (long long)shape[1], (long long)shape[2], boxes.size());
    CHECK(boxes.size() == 2, "应只留下 2 个框（队友类被过滤）");
    if (boxes.size() == 2) {
        // 排序后第一个应是头（0.92）
        CHECK(boxes[0].cls == 1, "第一名应是头");
        CHECK(std::fabs(boxes[0].cx() - 160.f) < 0.01f, "头 cx 应为 160");
        CHECK(std::fabs(boxes[0].cy() - 200.f) < 0.01f, "头 cy 应为 200");
        CHECK(std::fabs(boxes[0].score - 0.92f) < 0.001f, "头 score 应为 0.92");
        CHECK(boxes[1].cls == 0, "第二名应是身体");
        CHECK(std::fabs(boxes[1].cx() - 120.f) < 0.01f, "身体 cx 应为 120");
    }
    printf("      最高分=%.3f cls=%d 中心=(%.1f, %.1f)\n", boxes.empty() ? 0.f : boxes[0].score,
           boxes.empty() ? -1 : boxes[0].cls, boxes.empty() ? 0.f : boxes[0].cx(),
           boxes.empty() ? 0.f : boxes[0].cy());
}

int main() {
    printf("== Decode 布局测试 ==\n");
    RunCase(true, "通道在前 [1,C,N]");
    RunCase(false, "锚点在前 [1,N,C]");
    printf(g_fail ? "== 失败 %d 项 ==\n" : "== 全部通过 ==\n", g_fail);
    return g_fail ? 1 : 0;
}
