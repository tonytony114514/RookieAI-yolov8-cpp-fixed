# RookieAI-yolov8 · C++ 版（DirectML）修复分支

本仓库是 [RookieAI_yolov8](https://github.com/Passer1072/RookieAI_yolov8) 的 C++ 移植版（`cpp/`）的一个**修复快照**：
把「C++ 版识别不到人 / 识别框不跟随」这个长期问题定位到根因并修掉，另外补齐模型解析、抓屏可靠性与排查工具。

> 给下一个接手的人/AI：**先读 [`cpp/HANDOFF_NEXT_AI.md`](cpp/HANDOFF_NEXT_AI.md)**，那里写了上一轮排障的错误结论、真凶、以及「三角洲专用模型怎么接进来」。

## 核心修复

`cpp/src/ais.cpp` 的 `Engine::Run()` 用了 Ort 的 IoBinding，却（1）从不重新 `BindInput`、（2）从不 `SynchronizeOutputs()`。
DirectML 侧的输入显存因此永远停在第一帧张量上：

- 启动时画面里没人 → 之后**永远 0 框**（表现为「识别不到人」）
- 启动时画面里有人 → 框**永远冻在第一帧位置**（表现为「图像动、框不动」）

修法：每帧重建输入 `Value` 并重新绑定，`Run()` 之后同步输出。同时附带：

- 模型解析链 `ResolveModelPath()`（settings → `..\` → `exe\models\` → `models\` → 旧默认路径），全失败时逐条打印并退出，不再静默用坏模型
- 非 320 输入自动回退内置 320 模型（整条管线按 320 写死）
- COCO(80 类) 模型自动把 `target_class` 收窄成 `{0}`（老配置的类 1 在 COCO 里是 bicycle）
- 抓屏：`AcquireNextFrame` 超时 2ms → 6ms，超时走 GDI `BitBlt` 兜底，`DXGI_ERROR_ACCESS_LOST` 时重建 duplication
- `--trace`：每 5 帧打印 `框数 / 最高分 / 亮度 / 首框中心 / 复用次数`，排障第一入口

## 效果

![effect](cpp/shots/effect_zoom.png)

## 构建

```bat
cd cpp
build.bat
```

依赖（本机实测组合）：

| 组件 | 版本 / 位置 |
| --- | --- |
| zig | 0.13.0 → `cpp\.deps\zig\zig.exe` |
| ONNX Runtime | `Microsoft.ML.OnnxRuntime.DirectML 1.20.1`（头文件进 `.deps\ort\build\native\include`，`onnxruntime.dll` 放 `cpp\`） |
| DirectML | 系统自带 `C:\Windows\System32\DirectML.dll` |
| 模型 | `cpp\models\yolov8n_320.onnx`（由仓库根 `yolov8n.pt` 用 `cpp\tools\export_320.py` 导出） |

## 换成自己的模型（例如三角洲专用模型）

```bat
:: 方式一：直接放成这个名字
copy 你的模型.onnx cpp\models\yolov8n_320.onnx
:: 方式二：保留原名，指定路径
ais.exe --model models\你的模型.onnx
:: 方式三：写进 Data\settings.json 的 "model_file"
```

**硬条件**：输入 `1x3x320x320` float32、0–1 归一化、无 letterbox；类别 0=身体、1=头。
模型没生效会在日志里看到 `[模型] 输入 640x640，C++ 管线只支持 320`（此时程序回退内置 320 模型）。
不是 320 的话，要么用 `export_320.py` 重新导出成 320，要么按交接文档第 5 节把管线改成动态尺寸。

## 验证

```bat
ais.exe --bmp tools\sample_game.bmp --no-aim --no-overlay   :: 离线单图，应解出 2 个框(0.906 / 0.726)
ais.exe --no-aim --trace                                    :: 实时，50-66FPS / 推 11-14ms / 框 2
tests_decode.exe & tests_aim.exe                            :: 单元测试
```

判定表见 [`cpp/HANDOFF_NEXT_AI.md`](cpp/HANDOFF_NEXT_AI.md) 第 4 节。

## 说明

- 本分支只改了 `cpp/`（Python 侧的 `RookieAI.py`、`Module/`、`Utils/`、`UI/` 未改动）。
- 未上传：`.deps/`（512MB 工具链）、`*.exe/*.pdb/*.lib`、`*.log/*.out`、`*.bmp`、`.github/workflows/`（OAuth token 缺 workflow scope）。