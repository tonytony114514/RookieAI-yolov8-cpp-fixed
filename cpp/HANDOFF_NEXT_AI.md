# 交接文档：C++ 版（`cpp/`）到底为什么「识别不到人」，以及另一台机器的三角洲专用模型怎么接进来

> 读者：下一个接手这个仓库的 AI / 人。
> 写于：把这台机器上的 `cpp/ais.exe` 修到「实时框 2 个目标、框跟着画面动」之后。
> 所有结论都有可复现的命令和打印，不接受「我觉得」——先跑第 4 节。

---

## 0. 一句话结论

真凶不在模型、不在路径、不在 DPI、不在黑帧，而在 `cpp/src/ais.cpp` 的 `Engine::Run()`：

**它用了 IoBinding，却从不重新绑定输入 `Value`、也从不 `SynchronizeOutputs()`。**

后果：DirectML 侧拿到的输入显存永远停在第一帧张量上的内容。

- 程序启动时画面里没人 → 之后**永远 0 框**（这就是「识别不到人」）；
- 程序启动时画面里有人 → 框**永远冻在第一帧的位置**（这就是「图像移动时识别框不会移动」）。

两个看似不同的 bug，同一个根因。

---

## 1. 上一任 AI 的错误结论（已被实测推翻，别再重复）

| 当时的结论 | 为什么错 / 反驳证据 |
| --- | --- |
| 「`kDefaultModel` 指向作者机器路径 `C:\Users\ADMIN\...\20260406_v8s_320.onnx`，所以读不到模型」 | 路径确实是坑（已修），但**修好之后仍然 0 框**。证据：模型已解析到 `cpp\models\yolov8n_320.onnx`，`--bmp` 离线能出 2 框，实时仍然 0 框。路径不是根因。 |
| 「DPI 未感知，坐标/ROI 对不上」 | `main()` 一开始就 `SetProcessDPIAware()`；GDI 抓图亮度正常、框坐标量级也对。 |
| 「抢前台导致抓到黑帧，`lum≈12`」 | 实测 `亮度=78~103`，F8 存下来的 `cap_0001.bmp` 里人像清清楚楚（见 `cpp/shots/ais_sees.png`）。 |
| 「DirectML `graph_capture` 冻结输出，关掉就好」 | `--gc` / `--no-gc` 两种都试过，**都还是 0 框**。真正的冻结发生在 binding 层，不在 graph capture 层。 |
| 「换个 416/640 的大模型就能上分」 | 320 是整条管线写死的（见第 5 节清单），非 320 模型会直接被回退；而且换模型解决不了 binding 缺陷。 |
| 「框不跟随是因为 DXGI 抓屏超时后复用旧帧」 | 这条**部分正确但不完整**：超时复用确实存在（`AcquireNextFrame(2ms)` 在 60Hz 合成器上经常 `DXGI_ERROR_WAIT_TIMEOUT`），已修（超时改 6ms + GDI 兜底 + `RebuildDxgi`）；但**只修它框还是不动**，决定性的一刀是 binding。 |

**一句可复用的判据**：如果「离线 `--bmp` 有框 / 实时 0 框」，且「F8 抓到的图肉眼能看到人」，那问题一定在「送进模型的张量」或「取出来的张量」，不在抓屏、不在模型、不在阈值。

---

## 2. 这一轮到底改了什么（文件级）

### `cpp/src/ais.cpp`

1. **`Engine::Run()`（约 612–640 行）** —— 根因修复：
   ```cpp
   // 每帧重建输入 Value 并重新 BindInput（IoBinding 不会自己更新指针内容）
   inValue_ = Ort::Value::CreateTensor<float>(memInfo_, input.data(), inElems_, inShape_.data(), inShape_.size());
   binding_->BindInput(inName.c_str(), inValue_);
   session->Run(Ort::RunOptions{ nullptr }, binding_->GetInputNames().data(),
                &inValue_, 1, binding_->GetOutputNames().data(),
                binding_->GetOutputNames().size());
   binding_->SynchronizeOutputs();   // 等 GPU 真正落地，否则读到上一轮/烧胎数据
   ```
2. **模型解析**：新增 `kBundledModel = "yolov8n_320.onnx"`、`ExeDirPath()`、`FileSizeAt()`、`ModelCandidates()`、`ResolveModelPath()`。搜索顺序：
   `settings.json 的 model_file` → `..\<model_file>` → `exe目录\models\yolov8n_320.onnx` → `models\yolov8n_320.onnx` → `..\cpp\models\yolov8n_320.onnx` → 旧的 `kDefaultModel`。
   全失败时逐个打印候选路径并 `return 3`，不再静默用坏模型。
3. **尺寸安全网**：`Engine::InputSide()` / `Engine::NumClasses()`；`main()` 里 `if (eng.InputSide() != 320)` → 打印提示并回退内置 320 模型，回退失败 `return 3`。
4. **COCO 收窄**：`if (eng.NumClasses() >= 80 && cfg.classes.size() > 1) cfg.classes.assign(1, 0);`
   理由：老配置 `target_class = {0,1}` 意思是「0=身体、1=头」，但 COCO 的类 1 是 bicycle，`SelectTarget` 还会给 cls==1 打 0.75 权重（当它是头），会优先锁自行车。
5. **抓屏**：`AcquireNextFrame` 超时 2ms → **6ms**；超时后走新增的 `Capture::GrabGdiRaw()`（BitBlt + CAPTUREBLT + GdiFlush）；`DXGI_ERROR_ACCESS_LOST(0x887A0026)` / `DXGI_ERROR_INVALID_CALL` 时调 `Capture::RebuildDxgi()` 重建，失败再退 GDI。
6. **`--trace`**：每 5 帧打印 `抓屏=DXGI/GDI  hr 框=N 最高分 亮度 首框中心 累计复用=a/b`。排障先看它。
7. 注释修正：`0x000000FF` 在 BGRA 缓冲里是**纯蓝**（身体），`0x0000FF00` 是**绿**（头）。原注释「身红」与代码不符。

### `cpp/src/gui.cpp`
- 同样接 `ResolveModelPath()`，非 320 自动回退内置模型，COCO 模型自动把 `cfg.classes` 收窄成 `{0}`（`gNarrowPerson`）。
- 它通过 `#define main ais_cli_main` + `#include "ais.cpp"` 复用全部实现，改 `ais.cpp` 就是改它。

### `cpp/build.bat`
- zig 路径修正为 `.deps\zig\zig.exe`（原来写的是 `.deps\zig\ziglang\zig.exe`）；
- 补 SAL 空宏（否则 `zig c++` 报 `unknown type name '_Frees_ptr_opt_'`）；
- 自动从 `.deps` 递归拷贝 `onnxruntime.dll` 到输出目录；
- 缺 `models\yolov8n_320.onnx` 时给告警。

---

## 3. 另一台机器上的「三角洲专用模型」怎么让它生效

前提：那台机器上已经有训练/导出的 `*.onnx`（专用模型通常 2 类：0=身体、1=头）。

### 3.1 最少操作（99% 的情况够用）

```
1) 把专用模型复制成   cpp\models\yolov8n_320.onnx
   （或者保留原名，但要在 Data\settings.json 里写 "model_file": "models\\你模型名.onnx"，
     或者启动时 ais.exe --model models\你模型名.onnx）
2) 确认输入尺寸是 320x320x3 —— 见 3.2
3) cmd /c build.bat        （重编，若二进制没变可跳过）
4) ais.exe --bmp tools\sample_game.bmp --no-aim --no-overlay
   期望看到：[ORT] 就绪 ... 输入=320x320   然后 [bmp] 阈值 0.30 下解出 N 个框
5) ais.exe --no-aim --trace     实时看 [trace] 框数/最高分
```

判断模型「到底进没进去」看这一行：

```
[ORT] 就绪 204ms  设备=0  graph_capture=关  模型=C:\...\cpp\models\xxx.onnx  输入=320x320
[模型] 80 类 COCO 模型：目标类别自动收窄为 0(人)     ← 只有 COCO 模型才有这行
```

如果打印的是 `[模型] 输入 640x640，C++ 管线只支持 320`，说明这个模型**没生效**，程序回退了内置 320 模型——别以为它在用你的专用模型。

### 3.2 专用模型的尺寸/类别要求

| 项目 | 要求 | 不满足会怎样 |
| --- | --- | --- |
| 输入 | `1x3x320x320` float32 NCHW，0–255 归一化到 0–1 | 非 320 直接回退内置模型（`InputSide()!=320` 分支） |
| 预处理 | 无 letterbox padding，直接 320ROI→320 等比拉伸 | 与训练时的 `imgsz=320` + ultralytics letterbox 等价；若训练用了别的预处理，框会偏 |
| 输出 | 任意 `[1, 4+nc, N]` 或 `[1, N, 4+nc]`（`Decode()` 会自动判「短轴=通道」） | 如果是 YOLOv8 `[1,84,2100]` 这种也行，已适配 |
| 类别 | 0=身体、1=头（与老配置 `target_class={0,1}` 和 `SelectTarget` 里 `cls==1?0.75` 一致） | 类别语义反了 → 会「瞄头当身体」，权重错 |
| 层 | 纯 CNN / 全卷积，DirectML 能算子全支持 | 有 DML 不支持算子会退化到 CPU，帧率暴跌（本机 Intel UHD 上 CPU EP 是 200ms/帧） |

**如果专用模型不是 320**（比如 640 训练），两条路：

- **推荐**：重新导出成 320 ——
  ```bash
  python -c "from ultralytics import YOLO; YOLO('你的.pt').export(format='onnx', imgsz=320, opset=12, simplify=True, dynamic=False)"
  ```
  （`cpp/tools/export_320.py` 就是干这个的，改一下权重路径即可。）
- **或者按第 5 节把管线改成动态尺寸**。`Decode()` 本身是通用的，`Engine::Load()` 会读真实 shape，真正卡人的是预处理和 ROI 那一堆写死的 320。

### 3.3 `settings.json` 里和模型相关的键

```json
{
  "model_file": "models\\yolov8n_320.onnx",
  "confidence": 0.30,
  "iou": 0.45,
  "target_class": [0, 1],
  "dml_device": -1,
  "lockKey": "VK_T",
  "aim_range": 208,
  "aim_speed": 10
}
```

- `target_class = [0,1]`：0=身体、1=头（专用模型的语义）。
- 用 COCO 模型时，程序会自动收窄成 `[0]`，不会去锁自行车。
- `dml_device = -1` 是自动挑适配器；多显卡机器想指定，填适配器序号（启动时 `[ORT] 适配器 0: ...` 会列出来）。

---

## 4. 验证清单（照抄，别凭感觉）

```bat
cd cpp

:: 1) 离线单图，验证「模型 + 解码」这条链路
ais.exe --bmp tools\sample_game.bmp --no-aim --no-overlay
::   这机器上的实测输出（320x320 32bpp 输入）：
::   [bmp] 亮度 R=71.3 G=69.4 B=67.2
::   [bmp] 通道=84 类别=80 最高类别分=0.906
::   [bmp] 阈值 0.30 下解出 2 个框
::         cls=0 score=0.906  center=(179,152)  193x286
::         cls=0 score=0.726  center=(284,123)  71x181

:: 2) 实时，验证「抓屏 + 推理 + 框跟随」
ais.exe --no-aim --trace
::   期望（Intel UHD / DirectML）：[ 50-66 FPS] 抓 1.5 | 推 11-14 | 总 14-16 ms | 框 2 目标 0
::   [trace] 每 5 帧一行，画面动的时候「首框中心」必须跟着变；
::   如果 框=0 且 亮度 恒定不变 → 十有八九又回到 binding 那个坑，或者抓屏被挡（锁屏/独占全屏）

:: 3) 让程序自己存一张它「看见」的图，肉眼确认没抓错区域
::   运行中按 F8 → 生成 cap_0001.bmp；再用 --bmp 喂回去应该出同样的框
ais.exe --bmp cap_0001.bmp --no-aim --no-overlay

:: 4) 单元测试
tests_decode.exe
tests_aim.exe
```

判据表：

| 现象 | 指向 |
| --- | --- |
| `--bmp` 有框、`--trace` 实时 0 框 | 抓屏/张量投递（先看 F8 存图有没有人） |
| `--bmp` 也 0 框 | 模型/阈值/类别语义（先看 `最高类别分`） |
| `[模型] 输入 ... 只支持 320` | 专用模型没生效，被回退了 |
| 框数对但框不跟随 | `Engine::Run` 的 BindInput / SynchronizeOutputs 又被改回去了 |

---

## 5. 还没做的事（TODO，下一个 AI 接着干）

1. **`SelectTarget()` 没有滞回**：两个目标分接近时瞄点会在两人之间来回跳。`aimbot/aim_core.py` 里 `sticky + switch_margin=1.18` 是更好的写法；同一份文件里二阶弹簧控制律（`v += (wn²e - 2ζwn·v)dt`）、软死区、`AlphaBeta` 速度预测也值得移植过来（实测 300px 阶跃 125ms 收敛到 0.86 counts，而当前 `AimController` 在 600px/s 横移下过冲 75px）。
2. **320 写死点收敛**：`ais.cpp:907/992/1050-1058/1185/1218/1246/1313/1336-1348`、`gui.cpp:347/551-567`（预览固定 511x511）、`scan.cpp:57/67/78`。要做 640 就必须把这些统一成 `kInput` 常量，`gui` 的 `StretchBlt` 目标尺寸按比例算。
3. **`scan.cpp` 还在用旧的三候选模型解析**（没接 `ResolveModelPath()`）。
4. **`tools/demo_move.py`**（真机验证「图动→鼠标动」）的视角补偿/光标回中刚修完，尚未在解锁桌面上跑过；跑法见文件头注释。
5. 抓屏在**锁屏 / 独占全屏（真全屏）**下会失效：锁屏时 `CopyFromScreen` 报 `The handle is invalid`，抓到的亮度恒定不变，看起来就像「识别不到人」。看到「亮度恒定 + 框全 0」先怀疑这个。

---

## 6. 环境与重建

| 组件 | 位置 / 版本 |
| --- | --- |
| 编译器 | `cpp\.deps\zig\zig.exe`（zig 0.13.0，用 pip `ziglang==0.13.0` 装的） |
| ORT 头文件 | `cpp\.deps\ort\build\native\include`（NuGet `Microsoft.ML.OnnxRuntime.DirectML 1.20.1`） |
| ORT 运行时 | `cpp\onnxruntime.dll`（同包 `runtimes\win-x64\native`），`build.bat` 会自动拷贝 |
| DirectML | 系统自带 `C:\Windows\System32\DirectML.dll` |
| 模型 | `cpp\models\yolov8n_320.onnx`（由仓库根的 `yolov8n.pt` 用 `tools\export_320.py` 导出，12.1MB） |
| 本机显卡 | Intel UHD Graphics（无独显）→ DirectML 推理 11–14ms |

重建：

```bat
cd cpp
build.bat
```

`build.bat` 会产出 `ais.exe`（命令行）、`aisgui.exe`（调参台）、`tests_decode.exe`、`tests_aim.exe`。

---

## 7. 给下一个 AI 的硬规矩

1. 先跑第 4 节，别先读代码就下结论。这仓库里已经有过一轮「猜 DPI / 猜黑帧 / 猜 graph_capture」的无效排障。
2. 任何「识别不到人」的问题，第一步永远是：`F8 存图` → 肉眼看图里有没有人 → `--bmp` 喂回去看离线框数。三步之内能定位到「抓屏 / 模型 / 张量投递」哪一层。
3. 改 `Engine::Run()` 的时候，`BindInput` 和 `SynchronizeOutputs()` 两行一个字都别删。
4. `0x000000FF` 在这份代码的 BGRA 缓冲里是**蓝**，不是红。
