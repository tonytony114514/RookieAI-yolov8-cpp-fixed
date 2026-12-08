# 环境档案（换平台迁移用）

> 生成时间：2026-10-18 ｜ 项目版本：`v3.0.0.14`
> 本文档记录「本机实测环境」+「换平台时需要带走的东西」。

---

## 1. 本机实测环境

| 项目 | 实测值 |
|---|---|
| 操作系统 | Windows 11 专业版 10.0.22621 |
| Python | 3.12.10 (MSC v.1943 64-bit, AMD64) |
| Python 路径 | `C:\Users\ADMIN\AppData\Local\Programs\Python\Python312\python.exe` |
| pip | 25.0.1 |
| 包管理器 | 无 conda；原本所有包装在全局环境，**本次已另建 `.venv` 隔离** |
| GPU | NVIDIA GeForce RTX 3060 Laptop GPU · 6 GB · 驱动 617.42 (CUDA UMD 13.4) |
| 核显/虚拟 | AMD Radeon Graphics、MuMu Virtual Display Adapter |
| VC++ 运行库 | vcruntime140 / msvcp140 齐全 |

> ⚠️ 全局环境里是旧版本（torch 2.3.1 / numpy 2.5.4 / opencv 5.0 / PyQt6），
> 项目实际跑在新隔离的 `.venv` 里。换平台请照第 5 节用 venv，别往全局环境里堆包。

---

## 2. 现状体检：能跑吗？

**体检结论：原始状态下这台机器跑不起来** —— 全局环境缺 10 个 Python 包，且 torch 与 numpy ABI 打架。

**现在**：已在隔离的 `.venv` 里补齐（原生 DLL / 模型本来就齐），`smoke_test.py` **5/5 全部通过**。

### 2.1 已装且可用
`torch 2.3.1+cu121`（CUDA 可用，1 张卡）、`torchvision 0.18.1+cu121`、`opencv-python 5.0.0.93`、`numpy 2.5.4`、`mss 10.2.0`、`pillow 10.2.0`、`PyQt6 6.11.0`、`PySide6 6.11.2`、`pyinstaller 6.22.3`

### 2.2 体检时缺失（`import` 直接报 ModuleNotFoundError）

| 缺失包 | 被谁用到 |
|---|---|
| `pyautogui` | RookieAI.py |
| `pywin32`（win32api/win32con） | RookieAI.py、Module/control.py、diag_hotkey.py |
| `mouse` | Module/control.py |
| `pynput` | Module/keyboard.py |
| `colorama` | Module/logger.py |
| `requests` | Utils/revision.py |
| `psutil` | ultralytics 依赖链 |
| `ultralytics` | RookieAI.py、Tools/PT_to_TRT.py |
| `onnxruntime` | **默认模型是 .onnx，必须靠它推理** |
| `onnx` | 见 2.5：ultralytics 的隐藏硬依赖 |
| `PyQt5` | RookieAI.py、customLib/*（代码要的是 Qt5，装的却是 Qt6） |

### 2.3 原生文件（DLL / 模型）：**实测齐全**

`Module/control.py` 在**模块级**无保护地加载三个原生文件，缺一个就崩：

```python
msdk_dll = ctypes.windll.LoadLibrary(f"{Root}/DLLs/x64_msdk.dll")          # 第 55 行
LG_driver = ctypes.CDLL(f"{Root}/DLLs/LGmouseControl/MouseControl.dll")    # 第 59 行
kmNet = path_import("kmNet")                                               # 第 61 行
```

实测这些文件**都在**，无需额外补：

| 文件 | 状态 |
|---|---|
| `DLLs/x64_msdk.dll` | ✅ |
| `DLLs/LGmouseControl/MouseControl.dll` | ✅（同目录还有 Ghub64/ghub_device/logitech.driver 等罗技 DLL 与安装包 7z） |
| `DLLs/python_pyd/kmNet.cp310 / cp311 / cp312 / cp313-win_amd64.pyd` | ✅ 四个 Python 版本全带 |
| `new/20260406_v8s_320 / _416 / _640.onnx` | ✅ 各约 43 MB |
| `Model/YOLOV10SwarzoneLOCK420.engine`、`Model/YOLOv8s_apex_teammate_enemy.pt` | ✅ |
| `yolov8n.pt`（根目录） | ✅ 6.5 MB |

实测 `from Module.control import kmNet` **成功**，加载的是
`DLLs\python_pyd\kmNet.cp312-win_amd64.pyd`。

> 🐛 **源码里有个会误导排查的坑**（不建议改，知道就行）：
> `path_import()` 第 28-31 行拼出的文件名是 `kmNet.cp312-windows_64bit.pyd`
> （因为 `platform.architecture()[0]` 返回 `"64bit"`），**和实际文件名 `win_amd64` 对不上**。
> 真正生效的是第 41 行 `FileFinder.find_spec("kmNet")` —— 它按
> `EXTENSION_SUFFIXES = ['.cp312-win_amd64.pyd', '.pyd']` 去匹配，所以能加载。
> 一旦真报错，第 45 行的错误信息会显示那个不存在的 `windows_64bit` 名字，别被带偏。

**换平台时仍要一起拷走**（不随 pip 安装）：

```
DLLs/                                       整个目录（含 python_pyd 下 4 个 pyd）
Model/                                       .engine / .pt 模型
new/                                         .onnx 模型（Config 默认指向这里）
yolov8n.pt
Data/settings.json                          ← 可选：你自己的调参配置
```

### 2.4 ⚠️ 隐藏地雷：torch 与 numpy 版本打架

实测复现：

```
$ python -c "import numpy, torch; torch.from_numpy(numpy.zeros(4))"
A module that was compiled using NumPy 1.x cannot be run in NumPy 2.5.4 ...
UserWarning: Failed to initialize NumPy: _ARRAY_API not found
RuntimeError: Numpy is not available
```

`torch 2.3.1` 是针对 NumPy 1.x 编译的，而 `numpy 2.5.4` 是 2.x。
主程序的数据流是 `mss 截图 → numpy → torch`，这条链现在就断在中间。
`requirements.txt` 里已用 `torch 2.7.1 + numpy 2.2.6` 消除该问题。

### 2.5 ⚠️ `onnx` 是隐藏硬依赖，且 ultralytics 会自己偷偷装

源码里 **没有** `import onnx`，但第一次用 `YOLO("xxx.onnx")` 推理时，
ultralytics 会执行 `check_requirements('onnx')`，缺了就**联网自动 pip 安装**。
实测日志：

```
requirements: Ultralytics requirement ['onnx'] not found, attempting AutoUpdate...
Successfully installed ml_dtypes-0.6.0 onnx-1.23.2 protobuf-7.36.2
```

坑在于：它调的是 `pip`（走 PATH），**装进了全局 Python 而不是当前 venv**
（实测 venv 里没有，全局 `site-packages` 里多出了 onnx / ml_dtypes / protobuf）。
后果：

- 离线换平台 → 直接卡在模型加载；
- 干净 venv 里会「假装」能跑，实际依赖跑到全局去了，打包/迁移时漏掉。

所以 `requirements.txt` 已把 `onnx==1.23.2` 显式钉住，不要再依赖自动安装。

### 2.6 🐛 mss 10.x 截屏后端崩溃（已修）

现象：启动后界面弹红色提示
**「获取视频信号时发生错误: Backend 'directx' not (yet?) implemented.」**

根因：`mss 10.x` **并没有删除** `backend` 参数，而是只实现了 `gdi`。
传 `directx` / `wgc` 会抛 `ScreenShotError`（不是 `TypeError`），
而旧版 `_create_mss()` 只 `except TypeError`，兜不住 → 异常冒到进程循环 → 弹提示。

实测 mss 10.2.0：

| 调用 | 结果 |
|---|---|
| `mss.mss(backend='directx')` | ❌ `ScreenShotError: Backend 'directx' not (yet?) implemented.` |
| `mss.mss(backend='wgc')` | ❌ 同上 |
| `mss.mss(backend='gdi')` | ✅ 正常 |
| `mss.mss()` | ✅ 正常（默认 gdi，但 10.2 起标记弃用） |

修复：`RookieAI.py` 的 `_create_mss()` 改为「directx → gdi → 无参」逐级回退，
并且用 `mss.MSS` 替代已弃用的 `mss.mss`。实测修复后 `grab()` 拿到 1920×1080 正常帧。

> 顺带确认：`_extracted_from_open_screen_video_11` 里
> `frombuffer(img.rgb)` 之后再 `cv2.cvtColor(..., COLOR_BGRA2RGB)` 看着多余，
> **但其实是对的** —— `COLOR_BGRA2RGB` 的枚举值是 3，等同 `COLOR_RGBA2BGR`，
> 作用在 3 通道上就是 R/B 互换，最终得到 **BGR**，正好是 YOLO 期望的输入格式；
> 显示端再 `BGR2RGB` 也自洽。**别"优化"掉它**，否则颜色通道会整体翻转。

### 2.7 🐛 换机器后「模型路径失效 + 假初始化失败」（已修）

现象：

```
[WARNING] 模型文件 'C:/Users/18721/Desktop/RookieAI_yolov8/new/20260406_v8s_320.onnx' 未找到…
[ERROR] 一般错误，软件初始化失败
```

两个独立问题：

**① 路径不是本机的。** `Data/settings.json` 里存的是**绝对路径**，分享/搬移目录后
必然指向别人的 `C:/Users/xxx/...`。

**② 明明回退成功了，却报「初始化失败」。** 旧代码在回退到 `yolov8n.pt` **之前**
就发了 `loading_error`，通信进程据此打印「一般错误，软件初始化失败」——
可实际上模型已经换成兜底模型、程序能正常跑。属于**假警报**。

顺带修的连带问题：

| 问题 | 原因 |
|---|---|
| 界面一直停在「加载中...」 | 多进程路径里初始化抛异常时**什么都没发**，UI 永远等不到结果 |
| 一边报错一边显示「加载完毕」 | 单进程路径不管 `initialization_Yolo` 返回 `None` 都发 `loading_complete` |

现在的行为：

| 情况 | 信号 | 界面 |
|---|---|---|
| 路径失效但能按文件名找到同名模型 | 无（静默修正） | 正常启动 |
| 同名模型也没有 → 用 `yolov8n.pt` | `loading_warning` | 黄色提示，**不算失败**，继续启动 |
| 连兜底模型都没有 / YOLO 加载抛异常 | `loading_error` → 红 | 红色常驻「软件初始化失败: 原因」 |

路径解析顺序（`_resolve_model_path()`）：

```
原值（绝对且存在） → Root/原值 → Root/new/文件名 → Root/Model/文件名 → Root/文件名
```

命中后就 **自动写回配置**为相对路径（`new/xxx.onnx`），下次换机器不会再错。
本次已经把这台机器的 `Data/settings.json` 从
`C:/Users/18721/.../new/20260406_v8s_320.onnx` 修正成 `new/20260406_v8s_320.onnx`。

### 2.8 🐛 推理报 `'float' object has no attribute 'put'`（已修）

现象（多进程模式下点「开启 YOLO」后才出现）：

```
[ERROR] YOLO 推理失败: 'float' object has no attribute 'put'
```

根因是**位置参数错位**。`YOLO_process_frame` 的定义是：

```python
def YOLO_process_frame(model, frame, accessibilityProcessSignal_queue, yolo_confidence=0.1, ...)
```

而 `video_processing()` 里（多进程路径）调用成了：

```python
YOLO_process_frame(model, frame, yolo_confidence, ...)   # ← 队列位置塞了个 float
```

于是 `accessibilityProcessSignal_queue` 变成了 `0.98` 这样的浮点数，函数内部
`accessibilityProcessSignal_queue.put(...)` 直接炸。副作用：`yolo_confidence`
一直取默认值 `0.1`，**界面上调置信度其实没生效**。
（单进程路径 `start_capture_process_single` 的调用是对的，所以只有多进程模式会中招。）

顺手发现并修掉的另一个功能 bug：

> `YOLO_process_frame` 里还发了一份写死的 `("Trigger_conditions", False)`，
> 和 `mouse_move_prosses` 里按 `automatic_trigger_range` 算出来的真值
> 往同一个 key 上互相覆盖 —— **自动扳机会永远收到 False，等于不工作**。
> 现在 `Trigger_conditions` 只由 `mouse_move_prosses` 一个进程发送。

验证方式：直接构造 `multiprocessing.Queue` + 320 模型 + 全黑帧调用
`YOLO_process_frame`，返回 `(320,320,3) uint8`、队列无残留；
传错队列类型时异常被兜住并返回原始帧，不会把进程带崩。
另外用 AST 把本文件里所有 `Process(target=..., args=(...))` 和函数调用点
逐个比对了形参顺序，其余 4 处进程启动参数均正确。

### 2.9 🐛 按住左键鼠标左右乱飘 / 压枪不生效（已修）

现象：**一直按着鼠标左键，鼠标就左右移动，跟有没有识别到目标无关。**

这不是自瞄，是**辅助压枪**——它按设计「独立于目标循环」，只看
`GetAsyncKeyState(VK_LBUTTON)` 是否按下，所以没识别到人也会动。
但实现里有两个 bug，导致表现异常：

```python
_delta_y = recoil_strength_per_100ms * (_tick_gap / 100.0)  # 2.0 × 5/100 = 0.1
_delta_y_int = round(_delta_y)                              # round(0.1) == 0  ← 恒为 0
_delta_x = round(random.uniform(-2, 2))                     # 每 5ms 都真随机 ±2
```

| 问题 | 后果 |
|---|---|
| 垂直位移每次只有 0.1px，`round()` 后恒为 0 | **压枪完全没效果**，只有横向在动 |
| 水平抖动每个 5ms tick 都抖一次 | 约 **200 次/秒**的随机横移 → 看着就是"左右乱飘" |

修复（`_recoil_accumulate()`，纯函数便于测试）：

- 垂直：做**亚像素累积**，不足 1px 的部分留到下一帧
- 水平：按 **100ms 节奏**最多抖一次，幅度 ±`recoil_jitter_px`

仿真对比（5ms 一轮、强度 2.0、抖动 2px）：

| 指标 | 旧实现 | 新实现 |
|---|---|---|
| 2 秒内横向抖动次数 | 298 次 | 14 次 |
| 2 秒内垂直下压 | 0px（round 掉了） | 39px |
| 30 秒内垂直下压 | 0px | 599px（理论 600） |
| `recoil_jitter_px = 0` | 仍会抖（不受控） | 横向位移严格为 0 |

**不想要这个左右抖动**：压枪设置里把「水平随机抖动(px)」设为 `0`，
或直接关掉「辅助压枪」。注意修完之后**垂直下压是真的会生效了**
（约 2px/100ms ≈ 20px/s），如果不需要压枪就把它关掉，否则连发时准星会往下走。

> 自瞄本身已确认无目标时不会移动：`control.move()` 只写在
> `if unique_id != last_unique_id` 且 box 非全零的分支里，
> 目标消失后 `unique_id` 归 0、`box_array` 清零，不会再发移动指令。

### 2.10 🐛 BitBlt 报错后采集直接停摆（已修）

现象：

```
[WARNING] 捕获或处理时出错: Windows graphics function failed: BitBlt:
由于线程退出或应用程序请求，已中止 I/O 操作。
```

这是 `ERROR_OPERATION_ABORTED`（错误码 995），**基本都是一次性的**：

- 游戏切到 / 退出全屏，或切换分辨率、刷新率
- UAC 弹窗（安全桌面）、锁屏、远程桌面断连重连
- 显卡驱动重置（TDR）
- 采集目标窗口被销毁

原来的代码在抓屏处**没有兜底**，单进程那条更是直接：

```python
except Exception as e:
    logger.warn(f"捕获或处理时出错: {e}")
    ...
    break          # ← 一次 BitBlt 失败就把整个采集循环干掉
```

于是预览画面定格、YOLO 停止，但程序看起来还活着 —— 很难自己察觉。

修复：

| 位置 | 改法 |
|---|---|
| `_grab_with_retry()` | 抓屏失败 → `close()` 旧实例 → 重建 mss → 重试，最多 3 次 |
| 两条采集循环 | 重试仍失败只跳过本帧（`sleep(0.2)` + `continue`），不再退出循环 |
| 单进程外层 except | 改成计数：连续异常 30 次才 `break`，成功一帧就清零 |

验证（mock 三种场景 + 真实抓帧）：

| 场景 | 结果 |
|---|---|
| 原实例失败 1 次 | 自动换新实例并成功，重试回调 1 次 |
| 一直失败 | 正好尝试 3 次后抛错，不会无限循环 |
| 连重建都失败 | 正常抛出，不死循环 |
| 真实 mss | 抓到 32×32 / 3072 字节 |

> 💡 **减少这类报错的根本办法**：游戏用**无边框窗口**模式。
> GDI BitBlt 抓不到 D3D 独占全屏表面，切全屏的过程必然反复 abort，
> 抓到的画面还可能是黑的。

---

## 3. 源码实际依赖 → PyPI 包 对照表

| import 的模块 | 需要安装 | 是否已写进 requirements.txt |
|---|---|---|
| `PyQt5`、`PyQt5.uic` | `PyQt5` | ✅ |
| `cv2` | `opencv-python` | ✅ |
| `numpy` | `numpy` | ✅ |
| `PIL`（ultralytics 内部） | `pillow` | ✅ |
| `torch`、`torchvision` | `torch`、`torchvision` | ✅ |
| `ultralytics` | `ultralytics` | ✅ |
| `onnxruntime`（ultralytics 后端） | `onnxruntime` | ✅ |
| （无显式 import） | `onnx` — ultralytics 加载 .onnx 时硬要求，见 2.5 | ✅ |
| `mss` | `mss` | ✅ |
| `pyautogui` | `pyautogui` | ✅ |
| `win32api`、`win32con` | `pywin32` | ✅ |
| `mouse` | `mouse` | ✅ |
| `pynput` | `pynput` | ✅ |
| `colorama` | `colorama` | ✅ |
| `requests` | `requests` | ✅ |
| `psutil` | `psutil`（ultralytics 也会拉） | ✅ |
| `tkinter` | **标准库自带**，无需安装 | — |
| `ctypes`、`queue`、`threading`… | 标准库 | — |

**源码里没有直接 import、但必须装**：`onnx`、`onnxruntime`（ultralytics 的后端，见 2.5）、
`pillow`（提供 `PIL`）。

**已无用处（历史残留）**：`dxcam`、`chardet` —— 只在 `build.py` / `.spec` 的 hidden-import 里出现。

---

## 4. 配置里的不一致（本次已修 2 项）

| 位置 | 问题 |
|---|---|
| `pyproject.toml` | 原声明 `pyqt6`（代码全是 `PyQt5`）、漏 `torch`/`colorama`/`onnxruntime`、`mss` 锁 `==6.1.0` → **本次已按 requirements.txt 重写** |
| `smoke_test.py:123` | 原为 `from PyQt6 import ...`，第 5 步必然失败 → **本次已改为 `PyQt5`** |
| `customLib/animated_status/animated_status_test_ui.py:6` | 同样还是 `PyQt6`（独立测试脚本，不影响主程序） |
| `Tools/launcher.py` | 用 `PySide6` 写启动器，与主程序的 PyQt5 不是一套；同时装两者会让 PyInstaller 报多种 Qt 绑定 |
| `build.py:54` | `--hidden-import dxcam` 指向一个不存在的包，PyInstaller 只会告警，可删 |

主程序本身已统一到 **PyQt5**（`UI/RookieAiWindow.ui` 的枚举已由 `Qt::AlignmentFlag::AlignCenter`
改写为 `Qt::AlignCenter`，原始 Qt6 版本留在 `UI/RookieAiWindow.ui.qt6bak`）。

---

## 5. 换平台操作步骤

### 5.1 目标机器前提
- Windows 10/11 **x64**
- **CPython 3.10 ~ 3.13 64 位**均可（`DLLs/python_pyd/` 自带 cp310 / cp311 / cp312 / cp313 四个 pyd）。
  **推荐 3.12** —— 本文件与 `requirements.txt` 的版本组合都是在 3.12.10 上实测的。
- 若要用 GPU：NVIDIA 驱动 ≥ 对应 CUDA 12.x 的版本

### 5.2 一键脚本
```powershell
# 在项目根目录。默认装 CPU 版 torch（PyPI 的 Windows 轮子就是 CPU 版）
powershell -ExecutionPolicy Bypass -File .\setup_env.ps1

# 想给 .pt 模型上显卡，加 -Cuda（装 cu126 版 torch）
powershell -ExecutionPolicy Bypass -File .\setup_env.ps1 -Cuda
```

> 脚本只认 **Python 3.12**。要用 3.10/3.11/3.13，请照 5.3 手动建 venv
> （pyd 仓库里都有，但依赖版本需自己复核）。
>
> 若直接 `.\setup_env.ps1` 报 *running scripts is disabled on this system*，就是执行策略拦的，
> 必须带 `-ExecutionPolicy Bypass`（本机默认策略为 Restricted）。
> 脚本已存为 **UTF-8 with BOM** —— 没有 BOM 的话 Windows PowerShell 会把中文注释按 GBK 解码，
> 导致 `param()` 块语法报错。

### 5.3 手动步骤
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -U pip
python -m pip install -r requirements.txt
```

### 5.4 原生文件
本机已齐（见 2.3），**换新机器/新目录时才需要**从旧机器拷 `DLLs/`、`Model/`、`new/`、`yolov8n.pt`。
`smoke_test.py` 会校验 `new/*.onnx` 在不在。

### 5.5 验证
```powershell
python smoke_test.py        # 5/5 全过才算环境 OK（本机已实测通过）
python run_app.py           # 真正启动 GUI
python diag_hotkey.py       # 排查热键/侧键
```

### 5.6 实测装出来的关键版本（`.venv` 里 `pip freeze` 摘录）
```
numpy==2.2.6
opencv-python==4.14.0.94
pillow==12.1.1
ultralytics==8.3.253
torch==2.7.1+cpu        # ← Windows 上 PyPI 只给 CPU 版，要显卡得换 cu126 索引
torchvision==0.22.1
onnxruntime==1.31.0
onnx==1.23.2
PyQt5==5.15.11
mss==10.2.0
pyautogui==0.9.54
pywin32==312
mouse==0.7.1
pynput==1.8.2
psutil==7.2.2
colorama==0.4.6
requests==2.34.2
```

自检通过（`setup_env.ps1` 第 6 步）：17 个模块全部 import 成功，
且 `torch.from_numpy(...)` 正常 —— 即 2.4 节那个 ABI 地雷已排除。

**端到端验证**：`python smoke_test.py` → **5/5 全部通过**
（配置/模型存在性、多类别解析、ONNX 模型加载、PyQt5 导入）。
实测 ONNX Runtime 1.31.0 `CPUExecutionProvider`：首帧约 **19 s**（含图优化），
热身后单帧约 **350 ms** —— 这就是 CPU 推理的天花板，想上高帧只能走第 6 节的 GPU 方案。

---

## 6. 显卡 / 性能相关（容易误判，重点看）

**默认这条链路根本不碰显卡**：

```
mss 截屏 → numpy → ultralytics(YOLO onnx) → onnxruntime(CPU) → 结果
```

所以「装了 CUDA 版 torch」并不会让默认的 `.onnx` 模型变快 ——
ONNX 推理走的是 onnxruntime，跟 torch 无关。要让显卡干活有两条路：

| 方案 | 怎么做 | 代价 |
|---|---|---|
| A. GPU 版 ONNX Runtime | 卸 `onnxruntime`，装 `onnxruntime-gpu==1.22.0` | 需系统装 CUDA 12.x + cuDNN 9；1.23+ 要 CUDA 13，与 cu126 torch 混用易崩 |
| B. TensorRT `.engine`（推荐） | `Tools/PT_to_TRT.py` 把模型转 engine，用它替代 `.onnx` | 需装 TensorRT；换显卡要重新转（engine 绑 GPU 架构） |

其他：
- 想用 `.pt` 模型跑显卡，才需要 CUDA 版 torch：
  `pip install torch==2.7.1 torchvision==0.22.1 --index-url https://download.pytorch.org/whl/cu126`，
  然后把 `Data/settings.json` 的 `yolo_device` 设为 `"0"`。
- `yolo_device` 可设 `auto` / `cpu` / `0` / `cuda:0`。
- 本项目只做 Windows 模拟输入（`win32api.mouse_event`），**不支持 Linux/macOS 迁移**；
  「换平台」只能指换另一台 Windows 机器。

---

## 7. 本次实际动过的文件

| 文件 | 动作 |
|---|---|
| `requirements.txt` | **新建** · 运行时依赖，全部锁定且校验过 cp312/win_amd64 轮子存在 |
| `ENVIRONMENT.md` | **新建** · 本文件 |
| `setup_env.ps1` | **新建** · 一键建 venv + 装依赖 + 查原生文件 + 自检（UTF-8 BOM） |
| `pyproject.toml` | **改** · `pyqt6`→`pyqt5`，补 torch/colorama/onnxruntime/onnx，删 dxcam/chardet，`requires-python` → `>=3.10,<3.14` |
| `smoke_test.py` | **改** · 第 5 步 `PyQt6`→`PyQt5`（原来必然失败） |
| `RookieAI.py` | **改** · ① `_create_mss()` 修 mss 10.x 截屏后端崩溃（2.6）；② 加 `_load_theme()` 并 `app.setStyleSheet()`；③ 页签 `active` 属性同步（8）；④ `_resolve_model_path()` / `_prepare_model_file()` 修路径与假失败（2.7）；⑤ 修 `YOLO_process_frame` 位置参数错位 + `Trigger_conditions` 双写（2.8）；⑥ 辅助压枪亚像素累积 + 抖动降频（2.9）；⑦ `_grab_with_retry()` 让 BitBlt 失败不再终止采集（2.10）；⑧ 预览状态徽标 + 压枪状态上报（10）；⑨ `_fix_qt_plugin_path()` 修中文路径下启动闪退（12） |
| `UI/theme.qss` | **新建** · 深色主题样式表（唯一改配色的地方） |
| `UI/ico/chevron_down.png`、`chevron_up.png`、`check.png` | **新建** · 主题用的小图标（下拉箭头 / 勾选） |
| `UI/RookieAiWindow.ui` 等 5 个 .ui | **改** · 内联 styleSheet 全部移除、redLine 去红图、分隔标题清理、抽屉高度对齐 |
| `Tools/migrate_ui_theme.py` | **新建** · 上述 .ui 迁移脚本（幂等，可重复跑） |
| `.gitignore` | **改** · 忽略 `.venv`、`venv`、`*.qt6bak` |
| `.venv/` | **新建** · 隔离环境，已装齐并通过 smoke_test 5/5 |

> 改版前的界面备份在 `UI/RookieAiWindow.ui.pretheme`，确认没问题后可以删。

> ⚠️ **全局环境被动过一点**：跑 smoke_test 时 ultralytics 的 AutoUpdate
> 往全局 `site-packages` 装了 `onnx 1.23.2`、`ml_dtypes 0.6.0`、`protobuf 7.36.2`（见 2.5）。
> 原有的 torch 2.3.1 / numpy 2.5.4 / opencv 5.0 / PyQt6 / PySide6 **没变**。
> 想彻底清掉就 `python -m pip uninstall onnx ml_dtypes protobuf`（不影响 `.venv`）。

---

## 8. 界面主题（2026-10 改版）

对比图：`images/ui_before.png` → `images/ui_after.png`（抽屉展开：`images/ui_after_panel.png`）

### 8.1 原来的问题

| 现象 | 原因 |
|---|---|
| 控件是 Windows 默认外观（白底下拉框、方块复选框、默认按钮） | .ui 里只有零星几处内联 `background-color`，没有统一样式 |
| 文字被截断：`自动急停…`、`YOLO置信`、`解锁窗口大`、`单进程模` | 面板字体 12pt，但标签宽度是按更小字号给的 |
| 页签下面一条红杠 | `redLine` 是一张红色 PNG，改成普通 QLabel 才能换色 |
| 分区标题是 `———————————YOLO设置———————————` | 用破折号字符硬拼出来的 |

### 8.2 现在的做法

```
UI/theme.qss        唯一的样式源（370+ 行，按控件分区，中文注释）
UI/ico/*.png        下拉箭头 / 勾选 / 上箭头，用 Pillow 生成
UI/*.ui             只保留布局与几何，不含任何 styleSheet
```

- `RookieAI._load_theme()` 读取 qss，把 `@ROOT@` 换成项目根目录绝对路径
  （QSS 的 `url()` 是相对工作目录的，换绝对路径就不会因为启动位置不同而丢图标），
  然后 `app.setStyleSheet(...)` —— 所以 **customLib 下的对话框也会一起变色**。
- 必须在 `uic.loadUi()` **之前**设置，否则会闪一下默认外观。
- `.ui` 里的内联样式必须先去掉：Qt 里控件级样式优先级高于 `app.setStyleSheet()`，
  留着就会盖住主题。`Tools/migrate_ui_theme.py` 负责这件事，可重复运行。

### 8.3 改配色

打开 [UI/theme.qss](UI/theme.qss)，顶部的取色是：

| 用途 | 取值 |
|---|---|
| 窗口底色 | `#16171b` |
| 卡片 / 面板 | `#1e2026`、`#1b1d23` |
| 边框 | `#2d3038` / `#343842` |
| 主文字 / 次文字 | `#e7eaf0` / `#9aa3b2` |
| 强调色（按钮、滑块、勾选、页签） | `#4cc2ff` |
| 错误红 | `#d93b3b` |

**换强调色**只需把 `#4cc2ff` 全部替换掉：

```powershell
(Get-Content UI/theme.qss -Raw) -replace '#4cc2ff', '#a78bfa' | Set-Content UI/theme.qss -Encoding utf8
```

其余派生色（`#74d3ff` 悬停、`#33aee8` 按下）也建议一并换。改完重启程序生效。

### 8.4 页签高亮

`RookieAI.on_item_button_clicked()` 里给三个页签按钮同步了一个动态属性：

```python
button.setProperty("active", button is target_button)
button.style().unpolish(button); button.style().polish(button)
```

QSS 用 `#basicSettingsPushButton[active="true"] { color: #4cc2ff; }` 命中。
以后加页签照这个模式来即可。

### 8.5 注意

- **Qt Designer 里打开 .ui 会显得很"素"**，这是正常的 —— 样式全在 qss 里。
- 主要控件是靠 `objectName` 选中的（`#OpYoloButton`、`#frame_3`…），
  在 Designer 里改名会导致对应样式失效。
- `output` 那几个 `QTextEdit` 的正文颜色、字体在 qss 的 `QTextEdit` 段里；
  如果你在代码里给它们 `setHtml()` 带内联颜色，以代码为准。

---

## 9. 设置页整理（去「假控件」+ 教学）

### 9.1 判断标准

用 AST 把 `self.window.<name>` 全部提取出来，与 `.ui` 里的控件名双向比对
（脚本思路见本节末尾）。凡是在代码里 **0 次引用** 的交互控件，就是"拖了没反应"的假控件。

### 9.2 删掉的东西

| 位置 | 控件 | 为什么删 |
|---|---|---|
| 基础设置 | 移速补偿（slider/LCD/label） | 代码零引用，拖了无效果 |
| 基础设置 | 减速区域（slider/LCD/label） | 同上 |
| 基础设置 | 自动扳机（复选框 + `...`） | 与「高级设置」页重复，代码靠双向同步打补丁 |
| 高级设置 | 自动急停（复选框 + `...`） | 代码零引用 |
| 高级设置 | 鼠标连点（复选框 + `...`） | 代码零引用 |
| 模型设置面板 | YOLO 锁帧 + 无上限 | 代码零引用（截图是写死的 20 FPS） |
| 模型设置面板 | 随机窗口名 | 代码零引用 |
| 页签两侧 | ◀ ▶ 箭头 | 没有点击处理，纯装饰却看着能翻页 |

合计 **19 个控件**（8 + 11）。全部零引用，删除不影响任何逻辑。

> 注意：`near_speed_multiplier` / `slow_zone_radius` 这两个**后端参数仍然有效**
> （来自 `Data/settings.json`，默认 2.5 和 0），只是不再有 UI 滑块。
> 想调就直接改配置文件；若希望它们能调，需要另接到某个弹窗里。

### 9.3 基础设置页新结构

```
自瞄总开关            鼠标侧键瞄准
触发方式: [下拉]      触发热键: [按钮]
──── 辅助功能 ────
辅助压枪 [...]        平滑瞄准 [...]
──── 瞄准参数 ────
瞄准速度X / Y / 瞄准范围  (滑块 + 数码读数)
──── 使用步骤 ────
1. 选好模型 → 点「开启 YOLO」出画面
2. 按住热键（默认侧键）才自瞄
3. 目标框中心进蓝圈才生效
4. 甩太快 / 手抖 → 调「平滑瞄准」
5. 游戏用无边框窗口，独占全屏抓不到
```

其他调整：

- 「Aimbot」→ **自瞄总开关**（原来中英混排）
- 「鼠标侧键瞄准开关」→ **鼠标侧键瞄准**（少两个字，避免和旁边的复选框挤）
- 分组标题用 `#basicSectionAssist / #basicSectionAim / #basicSectionTutorial`
  统一上色 + 下划线（qss 里和抽屉的 `label_17/19` 是同一组规则）

### 9.4 教学文案的坑

QLabel 的富文本**不要用 `line-height`** 压行距 —— 实测反而更高：

| 写法 | 5 行文字高度 |
|---|---|
| `<body style='line-height:135%'>` + `<br>` | **122px**（被裁掉） |
| `<p style='margin:0'>` 每行一段 | **94px** ✅ |
| 纯 `<br>` 无样式 | 94px |

最终用 `<p style='margin:0'>`，容器给 108px 高，5 行全部可见。

### 9.5 回归脚本

改完控件后建议跑一次（临时脚本，没留在仓库里）：

```python
# 提取 self.window.<name> 与 .ui 控件名比对，排除方法调用与运行时属性
# 有悬空引用 → 启动必崩 AttributeError，务必先跑这个再启动程序
```

本次结果：代码引用 55 个控件，全部匹配，无悬空引用。

---

## 10. 预览状态徽标 + 压枪可见性

### 10.1 徽标

原来热键状态只显示在**屏幕右上角的独立小窗**（`hotkey_indicator`，置顶无边框），
程序窗口里看不到。现在视频预览左上角放了**两个独立徽标**：

![徽标状态](images/badge_states.png)

| 状态 | 自瞄徽标 | 压枪徽标 | 预览边框 |
|---|---|---|---|
| 都空闲 | `○ 自瞄 待机`（灰） | `○ 压枪 待机`（灰） | 普通 1px |
| 只有自瞄 | `● 自瞄 开启`（绿） | `○ 压枪 待机`（灰） | **绿 2px** |
| 只有压枪 | `○ 自瞄 待机`（灰） | `● 压枪 37px`（橙） | 橙 2px |
| 同时触发 | `● 自瞄 开启`（绿） | `● 压枪 52px`（橙） | 绿 2px（自瞄优先） |

**为什么拆成两个**：之前是一个徽标把状态拼成一句话（`● 自瞄 · 压枪 12px`），
自瞄和压枪是两条独立链路，混在一起就分不清"到底是谁在触发"。
拆开后各自亮各自的颜色，任意一个被触发都能立刻看出来。

实现要点：

- 两个徽标都是 `show_video` 的**子控件**，父控件 `setPixmap()` 刷新画面不会把它们刷掉
- 状态用 Qt 动态属性（`on`）+ QSS 属性选择器（`#aimBadge[on="true"]`），
  改属性后必须 `unpolish()/polish()` 才会重新匹配样式
- 两者同时发生时预览边框以绿（自瞄）为准（`[recoil="true"][aim="false"]` 才走橙），
  避免边框来回跳
- 数据来源：`mouse_move_prosses` 发的 `hotkey_status`（自瞄）和
  `recoil_status`（压枪，最多约 8 次/秒节流）
- 自瞄状态另外还有一条 **200ms 心跳** `aim_state`：早期只在 `should_move` 跳变时
  通知一次，一旦漏掉，徽标就会永远停在「待机」（踩过这个坑），心跳可以自动纠正

### 10.2 「压枪好像没反应」的真相

不是没生效，是**幅度小 + 没有任何反馈**。按当前配置算一下：

```
下拉强度 2.0 px/100ms  →  20 px/秒
screen_pixels_for_360_degrees = 6550  →  20 / 6550 × 360 ≈ 1.1°/秒
```

一个 30 发弹匣打空约 3 秒 → 累计约 **3.3°**。手感上就是"几乎看不出来"。

现在做了三件事让它可观测：

1. 预览徽标显示 `压枪中 Npx`（本次按下累计下拉的像素）
2. 日志在按下 / 松开各打一条 **info**：
   ```
   [INFO] 辅助压枪开始: 强度 2.0px/100ms 抖动 2px 延迟 40ms
   [INFO] 辅助压枪结束: 本次累计下拉 47px
   ```
   看到这两行就说明压枪链路正常，只是强度的问题。
3. 强度滑块的取值范围是 **0 ~ 6 px/100ms**（即 0 ~ 60 px/秒）。
   觉得不够就拉到 4~6，比现在的默认值强 2~3 倍。

> 顺带确认：压枪和自瞄是**两条独立链路**，压枪只看左键是否按住，
> 跟有没有识别到目标无关 —— 所以"没识别到人也会动"是设计如此。
> 不想要就把「水平随机抖动」设 0 并关掉辅助压枪。

---

## 11. 「进了游戏就不触发」排查

### 11.1 现象

鼠标在 RookieAI 自己的窗口里时鼠标会动，切到游戏（无边框）就完全没反应。

按键检测本身不是原因：所有热键都走 `win32api.GetAsyncKeyState`（读硬件状态，与窗口焦点无关），
代码里已经没有会受焦点影响的 `GetKeyState` 了。

真正的原因通常是下面两个之一：

| 原因 | 机理 |
|---|---|
| **权限不匹配（UIPI）** | 游戏以管理员运行、本程序不是 → Windows 丢弃低权限进程注入的合成鼠标输入 |
| **游戏过滤合成输入** | 游戏用 RawInput / 反作弊会识别并忽略 `mouse_event` / `SendInput` 的注入事件 |

### 11.2 先诊断，别猜

```
1. 启动游戏，把游戏窗口切到前台
2. 运行： python diag_input.py
3. 等 5 秒，它会打印：
     本程序是否管理员运行: 否
     前台窗口 : 'xxx' (PID 1234)
     是否提权 : 是（管理员）
     结论：❌ 权限不匹配 …
```

结论会直接告诉你属于哪种情况。

### 11.3 解决

**情况 A：权限不匹配** —— 用管理员身份启动：

```powershell
# 双击即可（会弹 UAC）
run_as_admin.bat

# 或者
python Tools/run_app_admin.py
```

程序启动时也会自检，未提权会在日志里打 WARN 并弹一条黄色提示。

> 注意：改完要**连游戏一起重启**，避免两边 UAC 会话不一致。

**情况 B：权限一致但仍不触发** —— 说明游戏在过滤合成输入，必须换**硬件级**移动方式：

在「高级设置 → 移动方式」里改成：

| 方式 | 需要 |
|---|---|
| `KmBoxNet` | KmBox 盒子；IP/端口/MAC 写死在 `RookieAI.py` L1570-1572（`192.168.2.188` / `1244` / `84FF7019`），按你的盒子改 |
| `飞易来USB` | 飞易来硬件（`DLLs/x64_msdk.dll`） |
| `Logitech` | 罗技驱动（`DLLs/LGmouseControl/MouseControl.dll`） |

这三种走的是硬件/驱动层，不经过 Windows 输入注入，游戏无法区分。

### 11.4 相关文件

| 文件 | 作用 |
|---|---|
| `diag_input.py` | 诊断：当前进程是否提权、前台窗口所属进程是否提权、注入是否可用 |
| `run_as_admin.bat` | 双击以管理员重启（自动找 `.venv` 里的 python） |
| `Tools/run_app_admin.py` | 上面 bat 实际调用的 Python 实现（`ShellExecuteW runas`） |

---

## 12. 启动闪退：找不到 Qt 平台插件（已修）

### 12.1 现象

双击启动后控制台只剩两行就闪退：

```
qt.qpa.plugin: Could not find the Qt platform plugin "windows" in ""
This application failed to start because no Qt platform plugin could be initialized.
```

### 12.2 原因

**安装路径里带中文**（`C:\Users\ADMIN\Desktop\ai玩耍\...`）。

Windows 版 Qt5 在计算插件目录时会经过本地代码页转换，路径含非 ASCII 字符时
算出来的搜索路径是**空字符串**（注意报错里的 `in ""`），于是 `platforms/qwindows.dll`
虽然就在磁盘上却加载不到。Qt6 修了这个问题，Qt5 没有。

### 12.3 修复

在 `import PyQt5.QtWidgets` **之前**把插件路径显式塞进环境变量：

```python
def _fix_qt_plugin_path():
    if os.environ.get("QT_PLUGIN_PATH"):
        return
    import PyQt5
    plugins = os.path.join(os.path.dirname(PyQt5.__file__), "Qt5", "plugins")
    os.environ["QT_PLUGIN_PATH"] = plugins
    os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = os.path.join(plugins, "platforms")

_fix_qt_plugin_path()     # 必须写在 from PyQt5 import QtWidgets 之前
```

关键是**时机**：`QApplication` 创建之后再设就无效了；必须在导入 `QtWidgets` 前。

### 12.4 验证

- 清空 `QT_PLUGIN_PATH` 环境变量后 `import RookieAI` → `QApplication()` 创建成功、窗口正常渲染
- **真实启动 `run_app.py` 15 秒**：无 Qt 报错，日志出现
  `YOLO 模型 '...' 已加载` / `软件初始化完毕`，进程稳定存活

### 12.5 建议

新建目录、拷贝项目、PyInstaller 打包时，**优先用纯英文路径**（如 `C:\RookieAI`）。
虽然本修复让中文路径也能跑，但 Qt5 / 某些 CUDA 组件对非 ASCII 路径仍然比较脆弱，
换机器时少一个变量就少一类玄学问题。

---

## 13. 「自瞄总是不触发」排查（已修 3 个问题）

### 13.1 触发条件链

多进程 / 单进程都一样，判定在 `mouse_move_prosses` 里：

```
should_move = 自瞄总开关(aimbot_switch)
             AND 目标在瞄准范围内 (distance < aim_range)
             AND (配置的热键按下 OR (侧键开关开启 AND 鼠标侧键按下))
```

任何一环为假都不会动。而且这段逻辑只在**有新检测框**时才算一次。

### 13.2 本次修掉的问题

| # | 问题 | 影响 |
|---|---|---|
| 1 | **总开关的槽函数只往子进程队列 put，没有同步 `self.aimbot_switch`、也不写回配置** | 界面上勾了、当次能用；重启后又回到配置里的 `false` → 「总是不触发」 |
| 2 | `stateChanged` 里把 `1`（PartiallyChecked 半选）当成「已选中」 | 两态复选框不会触发，但逻辑是错的；已改成 `state != 0` |
| 3 | 「侧键独立触发」那段**没有检查总开关** | 总开关关了，按侧键照样自瞄 —— 总开关形同虚设；现已门控 |

修法：两个开关的槽函数现在会 **同步内存变量 + 立即 `Config.update()` 落盘 + 刷新徽标**，
不会再被旧配置覆盖。

### 13.3 徽标多了「已关闭」状态

![关闭状态](images/badge_off_states.png)

以前总开关关着时也只显示 `○ 自瞄 待机`，很容易误以为"在等目标"。
现在三种状态分得很清楚：

| 状态 | 徽标 |
|---|---|
| 总开关关闭 | `✕ 自瞄 已关闭`（灰） |
| 已开启但没触发 | `○ 自瞄 待机`（灰） |
| 正在触发 | `● 自瞄 开启`（绿） |

### 13.4 新增「自瞄诊断」日志

热键按住时，鼠标进程**每秒**打一条 info：

```
[INFO] 自瞄诊断: 总开关=True 模式=press 热键=True 侧键开关=False 侧键=False
       距离=87/150 在范围=True → 触发=True
```

哪个字段是 `False` 就知道卡在哪一环：

- `总开关=False` → 基础设置里勾上「自瞄总开关」
- `热键=False` → 你按的键不是配置的那个（看「触发热键」按钮上写的名字）
- `在范围=False` → 目标框中心离画面中心太远，调大「瞄准范围」
- 一条都没有 → 根本没检测到目标，先确认预览里有没有框

### 13.5 注意你当前的配置

| 项 | 值 | 含义 |
|---|---|---|
| `lockKey` | `VK_NUMPAD2` | 触发热键是**小键盘 2** |
| `mouse_Side_Button_Witch` | `False` | 侧键瞄准是**关**的 |

也就是说：**只有按小键盘 2 才会触发**；按鼠标侧键不会有任何反应。
如果键盘没有小键盘（笔记本），需要点「触发热键」重新绑定一个能按到的键，
或者把「鼠标侧键瞄准」打开。

---

## 14. 帧率优化：10 → 60+ FPS

### 14.1 先量，再优化

同一台机器、同一模型（`20260406_v8s_320.onnx`）、同一输入实测：

| 方案 | 耗时/帧 | FPS |
|---|---|---|
| ultralytics + CPU 版 onnxruntime（**改前**） | 281~294 ms | **3.4** |
| 纯 ORT CPU，默认线程 | 177 ms | 5.6 |
| 纯 ORT CPU，`intra_op=2` | 89~112 ms | 9~11 |
| ultralytics + DirectML（GPU） | 38~59 ms | 17~26 |
| **FastOnnxEngine + DirectML** | **8.8~10 ms** | **100+** |
| **+ 采集并行（现在整条产线）** | — | **75~86** |

抓屏（mss）约 1~2ms、画框 <1ms，整环 ≈12ms → **60~80 FPS 可期**。

结论：**瓶颈从来不是抓屏，而是推理**。CPU 推理的物理上限就是 ~11 FPS，
想上 60 必须走显卡。

### 14.2 做了三件事

**① 换上 DirectML 版 ONNX Runtime（不需要 CUDA/cuDNN）**

```powershell
pip uninstall -y onnxruntime
pip install onnxruntime-directml==1.24.4
```

DirectML 走 Windows 的 DX12，NVIDIA / AMD / Intel 核显都能用，
不用装 CUDA Toolkit 和 cuDNN —— 对这台 3060 笔记本是最省事的路。

**② 绕过 ultralytics 的前后处理：`Module/fast_onnx.py`**

ultralytics 的 ONNX 后端里推理只占 8ms，剩下 **30~50ms 全耗在
letterbox + torch NMS + Results 对象构造**上。`FastOnnxEngine` 自己实现：

```
BGR→RGB + /255 + CHW（本项目截图就是 320×320，不需要 letterbox）
        → ORT session.run
        → 解码 (1, 4+nc, N) / (1, N, 4+nc) 两种排布
        → 按类别分组的 numpy NMS
```

配置项 `fast_onnx`（默认 `true`）控制；`.pt` / `.engine` 或初始化失败会自动回退 ultralytics。

**③ 管线计时**

单进程采集循环每 5 秒打一条：

```
[性能] 采集  76.9FPS(16.8ms) | 推理  10.3ms | 等待  2.4ms | 其他  0.5ms  →   75.3 FPS
```

**④ 采集与推理并行**

推理快了以后，**抓屏反而成了新瓶颈**：实测 mss(GDI) 抓 320×320 中位 22ms
（应用内 12ms），和推理串行时整环 12+9.5=21ms → 只有 45 FPS。

于是把抓屏挪到独立线程（`_capture_worker`），用 `Condition` 发布最新帧，
主循环只取最新帧做推理：

```
串行：抓屏 12ms + 推理 9.5ms          → 45 FPS
并行：max(抓屏 12ms, 推理 9.5ms)      → 实测 85.6 FPS（685 帧 / 8 秒）
```

> mss 实例必须**在采集线程内创建和使用**（跨线程使用会出问题），
> 线程退出时会正常 close。

### 14.2.1 顺带修掉的一个隐患

`screen_capture_and_yolo_processing` 里 `target_class` / `aim_range` 只在收到
配置消息时才赋值，**没有初值**。一旦 UI 没在启动时把 `aim_range` 推过来，
第一帧就抛 `cannot access local variable 'aim_range'`，连报 30 次后采集循环直接退出
（表现为预览黑屏、不检测）。现在都给了默认值（`"ALL"` / `150`）。

### 14.3 两个必须注意的坑

**坑 1：`onnxruntime` 必须在 PyQt5 之前导入**

```
python -c "from PyQt5 import QtWidgets; import onnxruntime"   # ❌ DLL load failed
python -c "import onnxruntime; from PyQt5 import QtWidgets"   # ✅ 正常
```

PyQt5 的 Qt5 运行库先加载后，ORT 的 pybind 模块就初始化失败。
现在 `RookieAI.py` 顶部（**所有 Qt / ultralytics 导入之前**）先 `import onnxruntime`。

**坑 2：ultralytics 会偷偷往「全局 Python」装包**

它每次 `predict` 都跑一遍 `check_requirements`，缺 `onnxruntime` 就 `pip install`，
装的是 PATH 上的全局 pip，单帧能拖到 2.5 秒。现在开头直接：

```python
os.environ.setdefault("YOLO_AUTOINSTALL", "false")
```

### 14.4 相关配置

| 配置项 | 默认 | 说明 |
|---|---|---|
| `fast_onnx` | `true` | 是否用 FastOnnxEngine（仅对 .onnx 生效） |
| `ort_threads` | `2` | CPU 推理线程数。实测 2 最快，4 略差，8 以上反而明显变慢 |
| `yolo_device` | `auto` | 只影响 ultralytics 路径（.pt/.engine），对 FastOnnxEngine 无效 |

> 想看纯 CPU 对照，把 `onnxruntime-directml` 换成 `onnxruntime==1.31.0` 即可，
> 代码无需改动（`FastOnnxEngine` 会自动只用 `CPUExecutionProvider`）。

---

## 15. 瞄准偏移支持负值

原来的映射：

- X 轴：滑块 0~100 → `1 - v/50`，**本来就是 -1~+1**
- Y 轴：滑块 0~100 → `v/100`，**只有 0~1，压不到目标框中心以下**

现在 Y 轴改成和 X 一样的双极性：

```python
_slider_to_offset(v) = (v - 50) / 50     # 0~100 → -1.00~+1.00
_offset_to_slider(o) = (o + 1) * 50      # 反向，启动时回填滑块
```

| 滑块 | 偏移 | 瞄点位置 |
|---|---|---|
| 0 | -1.00 | 框**最下沿**（压得最低） |
| 25 | -0.50 | 中心偏下 |
| 50 | 0.00 | 框中心 |
| 88 | +0.76 | 中心偏上（≈ 原默认 0.75，瞄头） |
| 100 | +1.00 | 框最上沿 |

**负偏移的用途**：高后座力武器开火时枪口上跳，先把瞄点压到偏下位置，
连发时弹道正好回到身体。配合「辅助压枪」一起调效果更好。

配置文件里的 `offset_centery` 语义没变（仍存 -1~1 的小数），
旧配置（如 0.75）加载后自动落到滑块 88，不需要手工迁移。

---

## 16. 「拉枪回正幅度太大」——帧率无关的瞄准位移

### 16.1 现象

帧率从 10 提到 60+ 之后，自瞄一触发就猛甩，拉过头再弹回来，手感完全没法用。

### 16.2 原因：位移是按「每帧」算的

旧代码：

```python
move_x = angle_offset_x * last_aim_speed_x * 2   # 角度 × 速度 = 每帧位移
...
move_x_int = round(move_x / 2)
```

也就是说 **帧率翻 6 倍，同样的目标偏移一次按键就走 6 倍距离**。
再叠加「近点加速 2.5 倍」，单帧增益会到 0.92（几乎一步跨完）：

| 情况 | 每帧增益 | 100FPS 下收敛 |
|---|---|---|
| 基础速度 6.7 | 0.368 | 110 ms |
| 近点 ×2.5 | **0.92** | **20 ms（等于瞬移）** |

瞬移 + 目标坐标本身有几帧延迟 → 必然甩过头，这就是「拉枪回正幅度太大」。

### 16.3 修复：按 dt 指数逼近

```python
gain = 1 - exp(-k · dt)          # dt 为本帧真实耗时
move = 剩余距离 × gain
```

- `k = 60 × 瞄准速度 / 每度像素`，保持原滑块语义（以 60FPS 手感为基准）
- **gain 恒小于 1 → 数学上不可能冲过头**
- 按 dt 计算 → 10FPS 与 100FPS 收敛速度一致
- 额外两道限幅：`gain ≤ 0.35`、单帧位移 ≤ 60px

修复后（近点加速最坏情况）：首帧从 110px 降到 42px，收敛从 20ms 变成 120~200ms 平滑逼近。

模拟验证（10/30/60/100/144 FPS × 3 档速度）**全部零过冲**：

```
旧 100FPS 近点: 首帧 110.5px  收敛  20ms   ← 瞬移
新 100FPS 近点: 首帧  42.0px  收敛 120ms   ← 平滑
```

### 16.4 还想更慢/更快怎么调

| 想要 | 做法 |
|---|---|
| 更慢更稳 | 调小「瞄准速度 X / Y」 |
| 更快更跟手 | 调大「瞄准速度 X / Y」 |
| 远处也快 | 调大「近点加速倍率」 |
| 彻底平滑 | 打开「平滑瞄准」，调 `smooth_aim_alpha` |

---

## 17. 优先瞄准大目标（基础设置开关）

### 17.1 位置

「基础设置 → 辅助功能」这一行，平滑瞄准右侧：

![基础设置](images/basic_page_with_prefer.png)

配置文件项：`prefer_large_target`（默认 `false`）。

### 17.2 两种选目标策略

| 开关 | 选中谁 | 适合 |
|---|---|---|
| 关（默认） | 离画面中心（准星）**最近**的框 | 一般瞄准，视线内优先 |
| 开 | 瞄准范围内**面积最大**的框 | 近战/高后座武器，先打最近的敌人 |

原理：同一画面里，敌人检测框越大 = 离你越近。

### 17.3 边界行为

- 只在 `aim_range`（瞄准范围）内的框里挑最大的
- 范围内一个都没有 → 退回「最近」的，不会因为开关导致完全不瞄
- 空画面 → 不选目标（和原来一致）

### 17.4 链路

```
基础设置勾选
  → on_preferLargeTarget_state_changed()
  → YoloSignal_queue.put(("prefer_large_target", bool))   # 推理进程在另一进程里
  → 采集/推理循环里的 prefer_large_target 变量
  → YOLO_process_frame(..., prefer_large=True)
  → _select_target_index() 选框
```

同时立即写入 `Data/settings.json`，重启后保持。

### 17.5 验证

- 选择逻辑单测：最近/最大（范围内）/最大（全部在范围）/全部超出（退回最近）/空画面，
  5 个用例全部通过
- 开关链路单测：队列消息、内存变量、配置落盘三项一致
- 界面渲染确认新复选框不与「平滑瞄准」「瞄准参数」重叠

---

## 18. 识别框整体偏移（坐标空间没换算，已修）

### 18.1 现象

框的大小看着还行，但整体位置和敌人对不上。

### 18.2 根因：模型输入尺寸 ≠ 采集尺寸

模型换成了 **640×640**（`new/20260406_v8s_640.onnx`），而画面裁剪一直是 **320×320**。

`Module/fast_onnx.py` 会把 320 的帧拉伸到 640 做推理，**输出框自然在 640 坐标系里**，
但代码直接把它画在 320 的画面上 —— 相当于所有坐标乘了 2，整体偏移。

> ultralytics 的 `predict` 会自动做「letterbox → 推理 → 映射回原图」，
> 所以走回退路径时看不出这个问题；自研引擎当时漏了最后一步映射。

### 18.3 修复

```python
# _preprocess：记录缩放比
self._sx = self.input_w / frame_w
self._sy = self.input_h / frame_h

# infer：把框换算回原始帧坐标
det[:, [0, 2]] /= self._sx
det[:, [1, 3]] /= self._sy
```

这样无论模型是 320 / 416 / 640，`infer()` 返回的都是**原始帧坐标系**，
画框、共享内存、瞄准全部一致。

### 18.4 验证

| 场景 | 结果 |
|---|---|
| 320 模型 + 320 输入 vs ultralytics | 5 个框全配对，最大坐标差 **0.00 px** |
| 640 模型 + 320 输入 vs ultralytics | 5 个框全配对，最大坐标差 **0.03 px**，缩放比恰为 0.5 |
| 视觉检查（bus.jpg） | 框贴合公交车与行人，无偏移 |

### 18.5 性能代价

640 模型的算力是 320 的 4 倍：

| 模型 | 推理耗时 | 帧率上限 |
|---|---|---|
| `v8s_320.onnx` | 8.4 ms | ~119 FPS |
| `v8s_640.onnx` | 17.5 ms | ~57 FPS |

整环受「采集 12ms 与推理 17.5ms 取较大值」限制，实际约 **45~55 FPS**。
更在意帧率就换回 320 模型，更在意远处识别率就留在 640。

### 18.6 诊断工具

```
python Tools/diag_boxes.py
```

游戏画面对着目标时运行，会输出：

- `images/diag_crop.png` —— 320 裁剪图 + 模型画的框（看框是否贴合敌人）
- `images/diag_screen_ctx.png` —— 整屏缩略图 + 红框标出裁剪区（看是否套住准星）
- 控制台：屏幕尺寸、`pyautogui.size()` 与 `mss.monitors` 是否一致（DPI 检查）、
  裁剪区中心、每个框的坐标与置信度

判断方法：

- 裁剪图里框贴着敌人，但整屏图的红框没套住准星 → **裁剪区域偏了**（DPI / 多屏 / 游戏窗口不居中）
- 裁剪图里框本身就偏 → 模型或前处理问题，把那张图发我

---

## 19. 跳变抑制「触发一次就再也不自瞄」（已修）

### 19.1 现象

开了「跳变抑制」后，只要触发一次，自瞄就彻底不工作，必须松开热键重按才恢复。

### 19.2 根因：状态锁死

旧的 `check_target_switching`：

```python
if last_offset_distance is not None and not target_switching:   # ← 关键
    if offset_distance > last_offset_distance + fluctuation_range:
        target_switching = True     # 判定跳变，置 True
```

一旦置成 `True`，下一次调用时开头的 `not target_switching` 直接为假，
**整个判断体被跳过**，于是状态永远停在 `True`：

```
第 2 帧：判定跳变 → True  → 不移动
第 3 帧：not True 为假，跳过判断 → 仍是 True → 不移动
第 4 帧、第 5 帧 …… 永远 True → 永远不移动
```

只有松开热键（`should_move=False` 分支把它重置）才能解开。
实测 60 帧 / 720ms 里**连续抑制 58 帧，直到结束都没恢复**。

### 19.3 修复：跳变后暂停 N 毫秒，自动恢复

`Module/jump_detection.py` 改成无状态判断（`is_target_jump`），
「暂停多久」交给调用方用时间控制：

```python
if 开启跳变检测 and 有时间基准 and 已经过了暂停窗口:
    if is_target_jump(...):
        _jump_resume_at = now + jump_suppress_ms / 1000     # 暂停 200ms
target_switching = now < _jump_resume_at                     # 到期自动变 False
```

- 暂停期间**不移动**，但仍然持续更新 `last_offset_distance`（基线跟着走）
- 松开热键立刻清零，下次按下是干净的初始状态
- 修复后同样的序列：只抑制 **17 帧 ≈ 204ms**，随后恢复瞄准

### 19.4 配置

| 配置项 | 默认 | 说明 |
|---|---|---|
| `jump_suppression_switch` | `false` | 高级设置里的「跳变抑制」开关 |
| `jump_suppression_fluctuation_range` | `18` | 允许的正常波动（像素），超过就判定跳变 |
| `jump_suppress_ms` | `200` | 判定跳变后暂停多少毫秒（0~1000） |

调参建议：

- 老是被误判（正常追枪也被暂停）→ 调大 `fluctuation_range`
- 暂停太久（切人后反应慢）→ 调小 `jump_suppress_ms`
- 暂停太短（还是会甩一下）→ 调大 `jump_suppress_ms`，但别超过 400ms

日志里会有一条：

```
[INFO] 目标跳变，暂停瞄准 200ms (32 → 70px)
```

---

## 20. 手机遥控面板（局域网，不用装 App）

### 20.1 用法

程序启动后，**右下角会多出一个「手机遥控」按钮**（`打开视频预览` 左边）：

![手机遥控按钮](images/remote_button.png)

点它 → 弹出地址窗口：

- 地址框（只读，可选中）
- **复制链接** —— 一键复制到剪贴板
- **在本机打开** —— 先用电脑浏览器验证服务是否正常

手机连**同一个 Wi-Fi**，浏览器打开这个地址即可。

三个地方能看到地址：

1. 窗口标题栏：`RookieAI | 手机遥控 http://192.168.0.2:8765/?t=xxxxxx`
2. 启动时右上角日志区：`手机遥控地址: http://...`
3. `logs/当天日期.log` 里的 `手机遥控面板已启动: http://...`

> ⚠️ 地址里的 `t=xxxxxx` 是**每次启动随机生成**的，重启后要重新看一眼。
> ⚠️ 首次启动 Windows 会弹防火墙提示，选「**允许访问**」（至少勾专用网络），
> 否则手机连不上。

![手机面板](images/phone_panel.png)

### 20.2 能做什么

| 区域 | 功能 |
|---|---|
| 顶部徽标 | 自瞄 / 压枪 实时状态（颜色与桌面端一致） |
| 预览 | 实时识别画面（含框、瞄准圈、距离），约 12fps |
| 按钮 | **打开视频预览 / 开启 YOLO**（两个都要，见下） |
| 开关 | 自瞄总开关、鼠标侧键瞄准、优先瞄准大目标、辅助压枪、平滑瞄准、跳变抑制 |
| 滑块 | 瞄准速度 X/Y、瞄准范围、压枪强度 |

改动会**立即生效并落盘**，和桌面端点控件的效果完全一样。

### 20.2.1 ⚠️ 「开启 YOLO」不等于有画面

电脑端有两个互相独立的动作：

| 动作 | 作用 |
|---|---|
| **打开视频预览** | 启动抓屏，画面开始进入 `processedVideo_queue` |
| **开启 YOLO** | 在画面上跑推理 |

只点「开启 YOLO」不会抓屏 → 没有任何帧 → 手机端就是黑的。
（之前用户就是卡在这里，日志里只有 `[遥控] 切换 YOLO`，没有任何 `[性能]` 行。）

现在做了两层兜底：

1. 手机端有两个按钮，报错文字直接告诉你缺哪一步
2. **点「开启 YOLO」时如果预览没起来，会自动先启动预览**

而且**没有画面时不再给黑屏**，服务端会推一张说明图：

| 状态 | 手机上看到的 |
|---|---|
| 预览没开 | `预览未开启 / 点下面「打开视频预览」` |
| 预览开了、YOLO 没开 | `YOLO 未开启 / 点下面「开启 YOLO」` |
| 都在跑但还没拿到帧 | `等待画面…（正在运行，稍等）` |

![没有画面时的提示](images/phone_noframe.png)

### 20.3 实现要点

- **零新依赖**：只用标准库 `http.server`
  - 状态推送 → SSE（`EventSource`）
  - 预览 → MJPEG（`multipart/x-mixed-replace`，`<img>` 直接显示）
  - 指令 → `POST /api/cmd`
- **线程安全**：HTTP/SSE/MJPEG 都跑在服务线程里，只碰队列和锁，**绝不直接操作 Qt 控件**；
  指令进队列，由 UI 线程的 10Hz `QTimer` 取出执行
- **省 CPU**：预览只在有客户端观看时才做 JPEG 编码，且限速 12fps、质量 60；
  没人看时开销为 0
- **打开即正确**：服务端把当前状态直接注入页面（`const INITIAL = {...}`），
  不依赖 SSE 第一帧，避免"先闪一下默认值"
- **不抢手指**：刚点过的开关 1.2 秒内不接受服务端回填

### 20.4 安全

- 每次启动随机生成 6 位 token，页面地址带 `?t=xxx`；`/api/*` 无 token 一律 401
- 局域网里别人不知道 token 就改不了你的设置
- 不想开就用配置关掉：

| 配置项 | 默认 | 说明 |
|---|---|---|
| `remote_panel` | `true` | 是否启动手机面板 |
| `remote_port` | `8765` | 端口，被占用时改这里 |

### 20.5 ⚠️ 顺手修掉的一个大坑

`main()` 里原来是：

```python
self.show()                 # show() 内部是 sys.exit(self.app.exec())
self._start_process_watchdog()   # ← 永远执行不到
```

`show()` 一调用就进入 Qt 事件循环、直到程序退出才返回，
**写在它后面的代码永远不执行** —— 上一版加的子进程看门狗因此从来没跑过一次。

现在所有启动动作都移到 `self.show()` **之前**：

```python
self._start_process_watchdog()   # 看门狗（终于真的生效了）
self._start_remote_panel()       # 手机面板
self.show()                      # 最后进入事件循环
```

### 20.6 验证

| 项 | 结果 |
|---|---|
| `GET /` | 200，含标题 / EventSource / stream 地址 / 注入的初始状态 |
| 鉴权 | 无 token → 401；带 token → 200 |
| 指令 | `POST /api/cmd` → 入队；空 key → 400 |
| SSE | 收到状态消息，内容为最新值 |
| MJPEG | 收到 `--frame` 分块 + JPEG 头 |
| UI 侧映射 | 6 个开关 + 3 个滑块 + 压枪强度 + 越界钳制 + 状态快照字段，全部通过 |
| 真实启动 | 日志打印面板 URL，8765 端口监听，`GET /` 返回 200 |

---

## 21. 手机投屏 + PC 识别（探针，已验证）

### 21.1 现状

链条前半段（投屏 -> 抓帧 -> 推理）**已跑通并实测**：

| 环节 | 方案 | 实测 |
|---|---|---|
| 投屏 | scrcpy v5.0.1 / USB | 1080 档，864x388，60fps |
| 抓帧 | `PrintWindow(PW_CLIENTONLY|PW_RENDERFULLCONTENT)` | **7~13 ms** |
| 推理 | 现有 FastOnnxEngine / DirectML | **6~8 ms** |
| 整环 | | **~70 FPS** |

关键结论：**必须用 PrintWindow 抓窗口，不能用 mss 抓屏幕区域** ——
mss 抓的是屏幕像素，scrcpy 窗口被遮挡时抓到的是别的程序；
PrintWindow 能直接拿到窗口的渲染内容，不需要置顶、不需要抢焦点。

### 21.2 用法

`at
REM 1) 启动投屏
Tools\scrcpy-win64-v5.0.1\scrcpy.exe --max-size 1080 --no-audio --window-title PhoneMirror --keyboard=disabled

REM 2) 跑探针（只读，不控制手机）
python Tools\phone_spike.py --seconds 10
python Tools\phone_spike.py --show --conf 0.35
`

输出：

`
[  1.0s] cap   7.2ms  inf   7.8ms   70.6 FPS  框: 0
`

### 21.3 ⚠️ 当前最大的障碍：模型不匹配

手机跑的是《妮姬》，而 `new/20260406_v8s_320.onnx` 是 PC 游戏训练的
（类别 shen/tou/duiyou/boot/daodi/dg），**在手游画面上检出 0 个框**。

这不是代码问题，是模型问题 —— 要做这条链路必须有目标手游的数据集重新训练。
在此之前，投屏和推理能跑，但"识别出敌人"这一步不成立。

### 21.4 回控（未做）

原理可行，两条路：

| 方式 | 延迟 | 代价 |
|---|---|---|
| 往 scrcpy 窗口注入鼠标拖拽 | 中 | 需要窗口聚焦，会抢鼠标 |
| 直连 scrcpy-server 的控制 socket | 低 | 要实现它的二进制协议（约 100 行） |

第二条才是正解（不抢焦点、可后台跑），但需要单独启动 scrcpy-server 并自己握手。

### 21.5 环境备注

- adb / scrcpy 都在 `Tools\scrcpy-win64-v5.0.1\`（scrcpy 自带 adb）
- 手机：vivo V2199A / Android 14 / 1080x2400（横屏时 2400x1080）
- 基线对比：`adb screencap` 单帧 640~1300ms（1.2 FPS）、`adb input swipe` 104~168ms
  —— 都远不够用，所以必须走 scrcpy
### 21.6 回控：已验证可用（scrcpy 鼠标拖动 = 手指滑动）

实测三种落点（窗口 1280x576）：

| 落点（窗口比例） | 设备坐标 | 视角变化 |
|---|---|---|
| 0.70, 0.30 | ≈(1920,547) | **64.3%** ✓ |
| 0.72, 0.50 | ≈(1966,765) | **62.7%** ✓ |
| 0.50, 0.45 | ≈(1440,710) | **49.5%** ✓ |

对照：`adb shell input swipe` 也能转（53%），说明游戏本身完全接受触摸。

**两个关键发现：**

1. **必须给 scrcpy 窗口焦点**，否则注入的鼠标事件被丢弃（表现为"拖了没反应"）。
   `SetForegroundWindow` 单独用会被 Windows 拒绝，要用 `AttachThreadInput` 绕过：
   实测不抢焦点时变化只有 1~2%，抢到焦点后 49~64%。
2. **在视角区按左键拖动不会开火**（三次测试均未触发射击），
   所以不会和"左键开火"冲突，只要落点避开开火按钮。

`--mouse=uhid`（把 scrcpy 当真实鼠标）**无效**：画面只变化 1.67%，游戏不认。

### 21.7 工具

| 文件 | 作用 |
|---|---|
| `Tools\启动投屏.bat` | 大视野投屏（默认 1600x720 无边框，改 WIN_W/WIN_H 即可） |
| `Tools\phone_spike.py` | 投屏 + 识别探针；`--scan-models` 一键扫描所有模型 |
| `Tools\phone_aim.py` | 瞄准循环（干跑/实跑） |

### 21.8 瞄准工具用法

`at
REM 干跑：只打印偏差，不动鼠标
python Tools\phone_aim.py --dry-run

REM 实跑：按住 F 辅助瞄准
python Tools\phone_aim.py --key F --gain 0.55
`

参数：

| 参数 | 默认 | 说明 |
|---|---|---|
| `--key` | F | 按住这个键才辅助 |
| `--gain` | 0.55 | 每次修正比例，大了容易冲过头 |
| `--deadzone` | 6 | 偏差小于它不动（像素，窗口坐标系） |
| `--max-step` | 45 | 单次最大位移 |
| `--anchor-x/y` | 0.62 / 0.35 | 拖动落点（避开开火按钮） |
| `--head-pref` | 1 | 优先瞄头 |
| `--dry-run` | 关 | 只算不动 |

安全措施：松开热键 / Ctrl+C / 异常退出时都会释放左键。

### 21.9 识别效果

1280x576 抓帧下，`new/20260406_v8s_320.onnx`：

- head 置信度 **0.68**、body **0.68**，框贴合假人头部
- 640 模型反而更差（0.43），**用 320 那版**
- 800x388 时只有 0.43 → **投屏窗口越大，识别越准**

### 21.10 还没做的

- 拖动边界的自动重锚（鼠标快拖出窗口时要抬起重新落点）
- 开镜（右键）状态下的灵敏度差异
- 多人目标时的优先策略（现在固定"最近的头部"）
---

## 22. 压枪"完全没效果"排查（已修 3 处）

### 22.1 现象

选了枪械定制没反应；而且无论哪种模式，压枪都像没有。

### 22.2 日志证据

`
14:02:34 辅助压枪开始: 强度 6.0px/100ms 延迟 42ms
14:02:34 辅助压枪结束: 本次累计下拉 2px
`

每次按下只下拉 2~4 px —— 等于没有。

### 22.3 三个原因

**① 选中的枪根本没下发（真 bug）**

WeaponStore.current() 已经是 `MK47`，但运行日志里从来没有
`枪械定制已更新`，一直走默认线性压枪。

原因：对话框改完后靠 `parent()` 往上找主程序对象来通知它，
但 `RookieAiAPP` 是**普通 Python 类，不在 Qt 的父子链里**，永远找不到。

修法：改成显式回调

`python
# RookieAI.py
self.recoilAssistSetDialog.on_weapon_profile_changed = self._reload_weapon_profile
`

**② 强度上限太低**

原来滑块 0~120 → 强度 0~6 px/100ms = 60 px/s。
按 6550px=360° 换算只有 **3.3°/s**，而步枪后坐力通常 10~15°/s，差 3~4 倍。

现在：滑块 0~120 → **0~30 px/100ms**（最大 300 px/s ≈ 16°/s），
当前值从 6.0 调到 **18.0**。

**③ 开火延迟吃掉大半**

延迟 42ms，而一次点射只有约 100ms → 40% 时间在干等。
默认改成 **20ms**。

### 22.4 修复前后对比

| 按住时长 | 修复前 | 现在（线性 18px/100ms） | 现在（MK47 弹道） |
|---|---|---|---|
| 100 ms | 2~4 px | 14 px | 20 px |
| 200 ms | — | 32 px | 45 px |
| 400 ms | — | 68 px | 93 px |
| 800 ms | — | 140 px | 191 px |
| 2000 ms | — | — | 398 px |

### 22.5 现在怎么验证

1. 启动后日志应出现：`枪械定制: 已下发 MK47`
2. 进靶场按住左键 1 秒，日志会出现
   `辅助压枪开始: 强度 18.0px/100ms ...`，松手时
   `辅助压枪结束: 本次累计下拉 XXXpx` —— **XXX 应该在 100 以上**（原来只有 2~4）
3. 如果 MK47 的曲线不合适，在「枪械定制」里调 **整弹匣下拉**（当前 1000px）
---

## 23. 枪械定制功能已移除

按需求把「枪械定制（导入弹道图按弹道压枪）」整套删掉了，压枪回到原来的
「固定强度 + 水平抖动 + 开火延迟」线性模式。

### 删掉的东西

| 文件 | 说明 |
|---|---|
| `Module/recoil_pattern.py` | 弹道图解析（亮度极大值 + 最近邻串联） |
| `Module/weapon_store.py` | 枪械配置存储（Data/weapons.json） |
| `customLib/weapon_profile_dialog/` | 定制界面 |
| `Data/weapons.json`、`Data/weapons/` | 配置与弹道图 |
| `docs_weapon_profile.md` | 说明文档 |

RookieAI.py 里对应删除：`_recoil_pattern_follow`、`_recoil_profile` 及其
消息处理、压枪分支、`_reload_weapon_profile`、启动时的下发；
压枪设置窗口里的「枪械定制…」按钮也去掉了（窗口恢复 420x310）。

### 保留下来的两处修复（和定制功能无关）

| 改动 | 原值 | 现值 | 原因 |
|---|---|---|---|
| 压枪强度范围 | 0~6 px/100ms | **0~30 px/100ms** | 6px/100ms 只有 ~3.3°/s，压不住步枪 |
| 开火延迟默认 | 42 ms | **20 ms** | 点射时延迟吃掉近一半时间 |

这两个才是"压枪没效果"的主因，保留。

### 验证

- 全项目搜索 `weapon_store / weapon_profile / recoil_pattern / 枪械定制` → 无残留
- `py_compile` + `smoke_test` 通过
- 真实启动日志：无任何「枪械定制」字样，正常走到 `软件初始化完毕`
---

## 13. 压枪：目标门控 / 倾斜角 / 方案保存

三个功能叠在同一个调用链上，从 UI 到注入的顺序是：

```
设置窗口 → RookieAiAPP（内存值 + 队列 + 落盘） → 鼠标进程 → _recoil_accumulate
```

### 13.1 只在识别到目标时压枪

| 项 | 值 | 位置 |
|---|---|---|
| 判定窗口 | `_RECOIL_TARGET_HOLD_MS = 300` ms | `RookieAI.py` 常量区 |
| 状态位 | `_recoil_require_target` / `_recoil_target_seen_ms` | `RookieAI.py` 初始化段 |
| 门控点 | `if self._recoil_require_target and 目标已过期: 直接 return` | 压枪分支开头 |

帧里只要出现任意目标就刷新 `_recoil_target_seen_ms`；目标消失超过 300ms 就停压。
300ms 是"人还在、但模型漏检一两帧"的容忍度，比单帧判定稳，又不会在日常打墙时误压。

### 13.2 倾斜角（下拉方向）

总下拉强度不变，角度只决定往两轴怎么分：

```python
step = strength_per_100ms * gap_ms / 100.0
acc_x += step * sin(angle)
acc_y += step * cos(angle)
```

两轴各自独立累积亚像素。**不能**先算总长再按角度取整 —— 斜着压时舍入误差会把整段倾斜吃掉，
表现就是"设了 15° 其实还在竖直压"。

实测（强度 18px/100ms，按 1 秒）：0°→(0,179)、30°→(89,155)、45°→(127,127)、-60°→(-155,90)，
角度误差 ≤ 0.1°，总长不随角度衰减。

### 13.3 方案保存

- 存储：`Data/settings.json` 的 `recoil_profiles`，形如
  `{"AKM": {"strength": 18.0, "jitter": 2, "delay": 20, "angle": 0}}`
- 下拉框第一项是占位 `— 选择方案 —`（`itemData` 为 `None`），选中它不套用参数
- 套用顺序：先改内存值 → 再回写滑块（`blockSignals` 防止二次触发）→ 再下发鼠标进程 → 最后落盘
- 滑块被 `blockSignals` 屏蔽后不会自动发消息，所以下发是**显式**做的，漏了就只改 UI 不改行为
- 同名保存走二次确认覆盖；删除也二次确认

### 验证

- `py_compile` + 真实启动 14s，无 Traceback / AttributeError
- 用真实方法（`_refresh_recoil_profile_combo` / `_on_recoil_profile_selected` / `_apply_recoil_profile`）
  跑桩对象：选中 M4 → 内存 12.5/3/30/-15、滑块 50/3/30/-15、队列 4 条消息、配置回读一致
- 占位项不套用：选中后 `strength` 保持原值

---

## 24. 模拟器 / 投屏：画面模糊与鼠标加速（配置侧）

> 说明：这一节曾经包含代码侧的「抗振荡限速」与 `Module/frame_enhance.py` 画面增强，
> 由于体验不佳已按用户要求**整套回退**（连同电脑/模拟器双模式）。现在自瞄代码就是
> 「帧率无关位移 + 增益上限 0.22 + 目标点低通 + 滞回」那一套，没有额外分支。
> 下面保留的是**仍然有效、且不涉及代码**的配置结论。

### 24.1 TC Games 侧配置（改完手感立即变好）

`D:\TC Games` 是 .NET 模拟器（`app/tcclient.exe` + `bin/adb.exe`）。
配置文件在 `D:\TC Games\config\`，**退出时会回写，所以必须在没运行时改**。

已改（原件备份为 `*.bak_20261101_151008`）：

| 文件 | 键 | 改前 → 改后 | 为什么 |
|---|---|---|---|
| `global_config.json` | `IsOpenMouseAddSpeed` | true → **false** | 指针加速 = 非线性位移，自瞄的「像素→角度」换算必然失真，会冲过头再弹回 |
| `global_config.json` | `IsOpenSmoothMouse` | false → **true** | 模拟器的鼠标平滑会把小步位移抹平 |
| `devices_config.json` | 分辨率 | 640p → **1080p** | 画面越糊识别越差 |
| `CAST_SETTING.INI` | `dynamicPictureQuality` | 30 → **100** | 动态画质 30% 等于随时降码率，这是「糊」的直接来源 |
| `CAST_SETTING.INI` | `pictureQuality` | 0 → **2** | 静态画质档位调高 |

**鼠标加速这一条最关键**：不开加速时，「移动 N 像素 → 转多少度」是线性的，
自瞄的增益换算才成立；一开加速，同样的位移在不同速度下转角不同，
控制环就会变成「冲过头 → 反向追 → 再冲过头」，肉眼看就是大幅度抖。

### 24.2 「手机画面糊 → 识别异常」的实测结论

用同一张靶场截图扫描不同模糊程度做了 A/B（模型 `20260406_v8s_320.onnx`）：

| 处理 | 清晰图最高置信度 | 模糊图最高置信度 |
|---|---|---|
| 原图 | 0.595 | 0.439 |
| 锐化 0.3（在 1280 原图上） | 0.578 | **0.467（+6%）** |
| 锐化 + CLAHE 2.0/0.5 | 0.395 | 0.474 |
| 锐化 0.8 + CLAHE（在 320 输入上） | **0.543（-9%）** | 0.403 |

结论：

1. **在模型输入上做图像增强收益不稳定**，CLAHE 反而有害（把清晰图置信度从 0.595
   打到 0.36~0.51，还多出误检框）。所以这条路没有保留代码。
2. 真正常有效的手段是**把投屏分辨率和码率提上去**（§24.1 的 1080p +
   `dynamicPictureQuality=100`），这属于配置层面，已经落地。
3. 串流链路本身（编码→传输→解码）才是模糊的主因，软件端二次锐化救不回来。

### 24.3 建议的使用顺序

1. 模拟器/投屏先开到 **1080p、关鼠标加速、关动态降码率**（§24.1 已做）。
2. 进游戏后先用预览窗口或 `Tools/diag_boxes.py` 看框准不准、稳不稳。
3. 还抖就调低「瞄准速度」、或打开「平滑瞄准」（基础设置页），
   这两个都是原有的常规参数，不需要切模式。

## 26. 跟枪太差：「稍微动一下就锁不到」（已修）

**现象**：自动瞄准锁住人以后，目标一横向走动就跟丢，准星甩到别处或直接不动。

**根因（三处叠加）**

1. **每帧重新挑目标**。视频侧原来固定走
   `_select_target_index(boxes, distances, ...)`，内部是 `np.argmin(distances)`，
   即「选离准星最近的框」。目标一走动，旁边另一个框更靠近准星就会被抢走，
   表现为「锁着锁着突然换人 / 跳一下」。
2. **检测掉一帧就放弃**。目标被掩体挡一下、或模型漏检一两帧，
   立刻没有框可追，瞄准立刻解锁。
3. **平滑系数太黏**。`_AIM_TARGET_SMOOTH = 0.40` 的低通在目标快速移动时
   产生明显滞后（60fps 下 300px/s 的目标稳态滞后约 7.5px），
   相当于准星永远差一截，越追越偏。

**修法**

- 新增目标跟踪状态 `_TARGET_TRACK`（box / cx / cy / vx / vy / ts / miss / hits）
  与四个函数：
  - `_box_iou(a, b)`：交并比；
  - `_associate_target(boxes, prev_box)`：IoU > 0.15 或中心位移 < `max(18, 对角线×0.75)`
    即认为是同一个目标；
  - `_update_target_track(box, now)`：更新位置/速度（第二帧直接采信，之后 EMA 0.6/0.4）；
  - `_dead_reckon_box(now)`：丢失时按 `位置 + 速度×Δt` 外推，超过
    `_AIM_TRACK_MEMORY_MS = 260ms` 就返回 `None`。
- `YOLO_process_frame` 改为：先用 `_associate_target` 粘住上一帧目标，
  粘不上（首次/真正丢失）才回退 `_select_target_index` 重新挑；
  一帧都没有检测时用 `_dead_reckon_box` 顶着。
- 鼠标侧平滑系数按**目标速度自适应**：
  `alpha = 0.40 + (0.92 - 0.40) × min(1, 目标速度 / 260px/s)`。
  慢速 → 0.40 保持稳；快速 → 拉到 0.92，跟随滞后降到约 0.4px。
- 瞄准范围判定放宽 25%（`_AIM_RANGE_MARGIN = 1.25`），目标滑到圈边不再直接放弃；
- 单帧位移上限 `_AIM_MAX_PIXELS` 60 → 110px，跟得上快速转身。

**验证**：`_test_tracking.py` 五个场景全通过 —
干扰框抢不走、连丢 3 帧仍外推、超过 260ms 停止外推、目标瞬移后能重新选中、
速度估计 300px/s 准确（外推 50ms 后误差 0）。
临时测试脚本已删；`py_compile` + 16s 真实启动无 Traceback。

**可调项**（都在 `RookieAI.py` 顶部常量区，改了要重启程序）：

| 常量 | 默认 | 作用 |
| --- | --- | --- |
| `_AIM_SMOOTH_FAST` | 0.96 | 目标快速移动时的平滑上限，越大越跟手 |
| `_AIM_TARGET_FAST_PX_S` | 150 | 多少 px/s 算「快速」 |
| `_AIM_TRACK_MEMORY_MS` | 260 | 丢失后外推多久 |
| `_AIM_RANGE_MARGIN` | 1.25 | 瞄准范围放宽倍数 |
| `_AIM_MAX_PIXELS` | 150 | 单帧最大位移 |
| `_AIM_ENGAGE_PX` | 5.0 | 误差超过多少才开始追 |
| `_AIM_RELEASE_PX` | 1.5 | 追到多近就停手（滞回下界） |

## 27. 设置键关不掉 + 调完的数值没保存（已修）

### 27.1 点设置键关不掉

**现象**：点设置键能打开面板，但再点一次没反应，只能点面板里的关闭键。

**原因**：设置键原先只连了 `show_settings`。面板一打开，`overlay`（半透明遮罩）
就被 `show()` 且 `setGeometry(0, 0, width, height)` 铺满整个窗口，
并且 `WA_TransparentForMouseEvents` 设成 `False` —— 它会把所有鼠标事件吞掉，
连下面的设置键也一起挡住了。

**修法**：

- 新增 `toggle_settings()`：`_settings_open` 为真就 `hide_settings()`，否则 `show_settings()`；
  设置键改连 `toggle_settings`。
- `show_settings()` 末尾调用 `self.window.settingsYoloButton.raise_()`，
  把设置键抬到遮罩之上的层级，这样面板开着时它依然可以点。

### 27.2 「每次退出保存的是上次的数值」

**现象**：把瞄准速度/范围/偏移等滑块调好，直接关程序；下次启动又回到旧值。

**原因**：滑块的 `value_changed` 只把值写进内存变量（`self.lock_speed_x` 等）
并往鼠标进程发信号，**从来没有落盘**。整个程序里 `save_settings()` 只被 SAVE 按钮调用，
而 `closeEvent` / `aboutToQuit` 都没接 —— 所以不点 SAVE 就等于白调。

**修法**：

- `__init__` 里 `self.app.aboutToQuit.connect(self._save_on_exit)`；
- `_save_on_exit()` 包一层 try/except 调 `save_settings()`，失败只记 warning 不影响退出；
- `hide_settings()`（关闭设置面板）里也调一次 `save_settings()`，
  这样「调完直接关面板」也能存住。

**验证**：`_test_settings_toggle_ui.py` 用真实 UI + 真实动画代码跑了两次 toggle ——
第 1 次面板/遮罩显示、`_settings_open=True`；第 2 次都隐藏、`_settings_open=False`、
`save_settings` 被调用 1 次。静态检查确认 `save_settings()` 里
`self.lock_speed_x = value` 这类内存变量**在滑块一变就更新**，
所以退出时保存的是最新值而不是启动时的旧值。

### 27.3 「不够跟手」的进一步调整

在 §26 基础上再往跟手方向推了一档（都在 `RookieAI.py` 顶部常量区）：

| 常量 | 改前 | 改后 | 效果 |
| --- | --- | --- | --- |
| `_AIM_SMOOTH_FAST` | 0.92 | **0.96** | 60fps/300px/s 跟随滞后 0.4px → 0.2px |
| `_AIM_TARGET_FAST_PX_S` | 260 | **150** | 更早进入跟手模式（日常横移就够了） |
| `_AIM_MAX_PIXELS` | 110 | **150** | 大角度甩枪不被单帧上限拖住 |
| `_AIM_ENGAGE_PX` | 8.0 | **5.0** | 小偏差也肯修 |
| `_AIM_RELEASE_PX` | 2.5 | **1.5** | 停手更贴近目标 |

再想更跟手就只调 `_AIM_SMOOTH_FAST`（最大 0.98）与 `_AIM_TARGET_FAST_PX_S`（可低到 80）；
但 `_AIM_SMOOTH_FAST` 超过 0.97 后，检测框的 ±2~5px 抖动会开始传到准星上，表现为轻微「蹭」。

## 28. 模型设置面板改不了（控件被遮罩挡住，已修）

**现象**：点设置键把「模型设置面板」拉出来以后，里面的窗口置顶、解锁窗口大小、
YOLO 模型「选择」、置信度滑块、推理进程模式**全都没反应**。

**原因**：不是控件没连线（它们都连着槽函数），而是**被遮罩盖住了**。
`UI/RookieAiWindow.ui` 里 `overlay` 排在 `settingsPanel` **之后**创建，
Qt 的兄弟控件 z 序就是创建顺序，所以 overlay 在面板更上层；
而 `show_settings()` 把 overlay 铺满整个窗口并 `WA_TransparentForMouseEvents=False`，
于是面板上所有点击都被 overlay 吃掉。用 `childAt()` 可以复现：

```
窗口坐标 (60, 60)  -> overlay      # 本该是 settingsPanel
窗口坐标 (200,300) -> overlay      # 本该是 modelFileLabel
```

**修法**：`show_settings()` 里在 `animation.start()` 之后调用
`self.window.settingsPanel.raise_()`，把面板抬到遮罩之上
（随后再把 `settingsYoloButton.raise_()`，让设置键也不被遮罩挡住）。

**验证**（真实 UI，面板 x=0 + 遮罩全屏显示后逐个控件做命中测试）：

| 控件 | 命中 |
| --- | --- |
| `topWindowCheckBox` | OK |
| `unlockWindowSizeCheckBox` | OK |
| `modelFileLabel` | OK |
| `chooseModelButton` | OK |
| `confSlider` | OK |
| `ProcessModeComboBox` | OK |
| `reloadModelButton` | OK |
| `closeYoloSettingsButton` | OK |

被遮挡的控件：无。截图见 `images/model_panel_clickable.png`（面板是亮的、外面被压暗）。

## 29. 莫名乱识别 + 进游戏超级卡（已修）

用户原话：「莫名乱识别角色，进游戏超级卡」。两条线分开处理。

### 29.1 乱识别：置信度太低 + 没有尺寸约束

当时的 `Data/settings.json` 是 `confidence: 0.3`、`target_class: "0,1"`。
0.3 对这两个模型来说非常松：模型会把**栏杆、文字条、背景块、几个像素的噪点**
都当成「人」。而老代码只要拿到框就无条件写进共享内存让鼠标进程瞄准，
所以表现就是「画面里没人，准星自己乱甩」。

**修法一：加尺寸/长宽比约束**（`RookieAI.py` 常量区 L374-381，过滤在
`YOLO_process_frame` 里 `boxes = boxes_np` 之后）

| 常量 | 值 | 作用 |
| --- | --- | --- |
| `_BOX_MIN_SIDE` | 8.0 | 宽或高 < 8px 直接丢（噪点） |
| `_BOX_MIN_AREA` | 150.0 | 面积下限，滤掉残渣 |
| `_BOX_MIN_RATIO` | 0.18 | 宽/高下限（窄高的人体约 0.25~0.5） |
| `_BOX_MAX_RATIO` | 5.0 | 宽/高上限（扁长条 = 栏杆/枪管/文字，不是人） |
| 宽高上限 | 帧尺寸 × 0.95 | 几乎铺满画面的大块是背景误判 |

合成框验证（320×320 帧）：40×90 的人**保留**、14×30 的远处目标**保留**；
4×5 噪点、90×6 文字条、300×10 栏杆、318×318 全屏块**全部丢弃**。
真帧验证（`images/drag_after.png` 等三张有人的画面，conf 0.15/0.2/0.3）：
模型给出的 2 个框（38×32 头、65×39 身）**全部保留，零误杀**。

**修法二：单帧不算数**（`_BOX_CONFIRM_HITS = 2`）

共享内存写入处（`RookieAI.py` 约 L1448）加判据：`_TARGET_TRACK["hits"] >= 2`
才把真实距离写进去。没确认时仍然写框坐标（预览里能看到模型在盯什么），
但把距离写成 `1e6`，鼠标进程的 `distance < aim_range` 自然不触发。
代价是开火/自瞄延迟 1 帧（16ms），换来单帧误检完全不会动准星。

> 更根本的办法是把置信度调回 0.45~0.5：模型本身没问题，是阈值放得太松。

### 29.2 卡顿：推理帧率没有上限

抓屏循环不限速时实测 **90~95 FPS**（采集 130+ FPS，推理 10~13ms/帧），
单核直接吃满。游戏本体和抓屏抢 CPU，进游戏就开始掉帧。

**修法**：新增配置 `max_infer_fps`（默认 60，0 = 不限）。
两个循环都加限速（`start_capture_process_single` 的 `screen_capture_and_yolo_processing`
约 L1004、`video_processing` 约 L1172）：

```python
if _max_infer_fps > 0:
    _budget = 1.0 / _max_infer_fps
    _spent = time.perf_counter() - _frame_t0
    if _spent < _budget:
        time.sleep(_budget - _spent)
```

启动日志会打印 `推理帧率上限: 60 FPS（0 = 不限）`，日志里每 5 秒一条
`[性能] …→ xx FPS` 可自查有没有生效。实测同一台机器：不限速 90~95 FPS（用户日志
22:08），限到 60 后采样到 **52.6 FPS** —— 说明限速真的在起作用。

> 60 已经远超游戏自身帧率，再高对瞄准没有收益，只会抢 CPU。

### 29.3 顺带发现的坑

- 程序刚启动（约 1~10 秒内）就点「打开视频预览」，会报
  `[ERROR] 管道通信错误:`，抓屏进程根本没起来。等界面日志出现
  「压枪热键: VK_F8」之后再点就正常。手动点按钮基本不会踩到，脚本自动化容易踩。
- `mss` 抓一次约 5~21ms，所以「仅采集不开 YOLO」时循环天然只有 ~47 FPS，
  这时的 FPS 读数不代表推理性能。

---

## 30. 「按热键不触发」（已修）

### 30.1 现象

上一版（4c62ad0 加的可疑框过滤 + 连续确认）上线后，按住自瞄热键完全不动，
日志里没有任何 ERROR —— 说明不是异常，是门控逻辑把目标挡掉了。

### 30.2 根因

为了压「莫名乱识别」，当时要求**同一目标连续 2 帧被检出**才允许瞄准：

```python
_confirmed = _TARGET_TRACK.get("hits", 0) >= _BOX_CONFIRM_HITS   # 2
if closest_box is not None and _confirmed:   # 写真实距离
    ...
elif closest_box is not None:                # 写 1e6，等于「不在范围」
    box_array[0, 4] = np.float32(1e6)
```

但 conf 0.3 时远处敌人漏检率很高，实际是一帧有一帧没有：`hits` 长期停在 1，
距离永远是 1e6，鼠标进程 `distance < aim_range * 1.25` 一直不成立 → 不动。

### 30.3 两次尝试与最终方案

**第一版（已回退）**：新增 `_BOX_CONFIRM_CONF = 0.50`，单帧置信度够就直接算确认。
结果用户实测反馈「单帧拉枪…错误瞄准严重影响我的体验」——
单帧误检（conf 0.5 以上的假人）会被立刻当成目标拉枪，比漏检更伤手感。

**最终方案**（现在线上就是这套）：

1. 重新要求 **同一个目标连续 `_BOX_CONFIRM_HITS`（2）帧** 才允许瞄准 —— 单帧的框一律不瞄；
2. 关键补丁：`_associate_target` 认不出上一帧那个框时（等于换了个新目标），
   把 `_TARGET_TRACK["hits"]` 和速度清零重新攒：

```python
_idx = _associate_target(boxes, _TARGET_TRACK["box"])
if _idx is None:
    _idx = _select_target_index(boxes, distances, prefer_large, aim_range)
    _TARGET_TRACK["hits"] = 0      # 换框 = 重新确认
    _TARGET_TRACK["vx"] = _TARGET_TRACK["vy"] = 0.0
```

原来这里不清零，导致「第 1 帧误检框 A + 第 2 帧误检框 B」也能凑够 2 帧去瞄，
这是瞄错人的另一条主要路径。清零后 `hits >= 2` 的含义变成「**同一个人**连着出现两次」。

实测两种情形：

| 喂入 | hits | 允许瞄准 |
|---|---|---|
| 同一目标连跑 4 帧 | 2 → 4 | 是（第 2 帧起） |
| 每帧都是新框（模拟连续误检） | 恒为 1 | **否** |

取舍写清楚：**宁可漏一枪，也不瞄错人**。

### 30.4 若还是不动，先看这行日志

按住热键时鼠标进程每秒打一条（`RookieAI.py` 自瞄诊断段）：

```
自瞄诊断: 总开关=True 模式=press 热键=True 侧键开关=False 侧键=False 距离=42/180 在范围=True → 触发=True
```

逐项对：
- `总开关=False` → 基础设置的「自瞄总开关」没开，热键本来就不该生效
- `热键=False` → 按的不是设置里那个键（`lockKey`），去软件设置里对一下
- `在范围=False` → 距离超过 `aim_range × 1.25`，画面里没有人或目标太靠边
- `触发=True` 但准星不动 → 多半是权限：程序没以管理员运行，而游戏是管理员，
  Windows UIPI 会直接丢弃注入的鼠标输入（日志里会有「权限自检」WARNING）

---

## 32. 「鼠标操作延迟严重」：鼠标进程空转 + 多开抢 GPU

### 32.1 根因一：鼠标进程是个零 sleep 的忙等循环

`mouse_move_prosses` 的主循环原来长这样：

```python
while True:
    # 读共享内存 → 判断 unique_id → 算瞄准 → 压枪 → 循环
```

**里面一次 `time.sleep` 都没有**。它每秒空转几千次，每次都执行
`box_array.copy()`（还要拿 `box_lock`）、`GetAsyncKeyState()` 一堆系统调用。
实测这个进程单独就吃掉 **半个 CPU 核心**，而且一直在跟游戏的输入栈抢时间片。

修法（`RookieAI.py`，`mouse_move_prosses` 循环开头）：

```python
if box_data_event is not None:
    box_data_event.wait(0.002)   # 有新帧立即返回，没有最多等 2ms
    box_data_event.clear()
```

用 `Event.wait` 而不是 `time.sleep`，因为 **Windows 默认时钟精度是 15.6ms**，
`sleep(0.002)` 实际会睡 15ms，反而把自瞄延迟拉长；而内核事件的唤醒是及时的。

### 32.2 A/B 实测（单实例、6 秒采样、16 逻辑核）

| 版本 | 进程总占用（8 秒采样） |
|---|---|
| 不加等待（旧代码） | **237% 单核**（14.8% 全机） |
| 加帧等待 | **170% 单核**（10.6% 全机） |

去掉空转省下 **约 67% 单核**，输入栈竞争随之消失。

> ⚠️ 踩坑：这个 `box_data_event` 一开始没传给 `mouse_move_prosses`
> （它的签名里只有 `box_lock`），加进去后子进程直接
> `NameError: name 'box_data_event' is not defined` 崩掉，
> 被看门狗反复重启 —— 表现成「热键又不起效果了」。
> **子进程崩溃不会出现在主进程的 stderr 里**，要从日志里搜
> `鼠标移动进程已退出`，或在 stderr 里找 `Process Process-N:` 开头的段。
> 后来把 `box_data_event` 加进函数签名和 `_mouse_kwargs` 才真正生效。

### 32.3 根因二：多开

每个实例都会各自抓屏 + 各跑一遍推理。两个实例就是 GPU 抢两遍，
帧率腰斩、游戏卡、鼠标跟着卡 —— 但很多人不会意识到是自己开了两份
（崩溃重开最容易留下孤儿进程）。

现在加了单实例互斥锁（`_acquire_single_instance()`）：

- 用 `CreateMutexW` 建命名互斥体，`GetLastError() == 183`（ERROR_ALREADY_EXISTS）判定重复
- 检测到已经有一个实例在跑 → 弹提示框说明原因 → 退出
- 进程退出（含崩溃）时系统自动释放 mutex，不会留下假占用
- 必须放在 `if __name__ == '__main__':` 里，否则 multiprocessing 的 spawn 子进程
  会因为重复拿锁而全部退出

### 32.4 如果还觉得延迟

按这个顺序排：

1. **任务管理器看 python.exe 有几个** —— 多于一组（约 6 个）就是多开了
2. **日志里的帧率**：`[性能] 采集 52.0FPS(12.3ms) | 推理循环 45.1 FPS`
   - 采集 ms 变大 → 抓屏被拖慢（外接屏/镜像/录屏软件）
   - 采集正常但推理掉 → GPU 被抢（游戏画质、其他显卡程序）
3. **游戏内鼠标加速**关掉（Windows「提高指针精确度」也关）
4. **别用镜像接法**外接屏（Win+P 选「仅第二屏幕」或「扩展」）

## 33. 「松了左键，枪还在打」——左键被卡在按下状态

**现象**：自动扳机开着，松开鼠标左键后游戏还在持续开火，得再点一下鼠标才停。

**根因**（两条，都跟"注入按下和抬起不对称"有关）：

1. **扳机条件会永久卡在 True**
   `mouse_move_prosses` 里下发条件是这么写的：

   ```python
   new_data = ("Trigger_conditions", Trigger_conditions)
   if new_data != last_put_data:          # ← 只在值变化时发
       accessibilityProcessSignal_queue.put(new_data, timeout=0.1)
   ```

   `accessibility_process` 只负责**接收并保存**。于是只要鼠标进程在
   `Trigger_conditions=True` 之后退出（崩溃、被看门狗重启），
   扳机条件就永远停在 True —— 自动扳机一直点下去。

2. **按下与抬起之间没有任何兜底**
   `control.click("win32")` 是 `LEFTDOWN → sleep(0.12~0.17) → LEFTUP`。
   进程如果在那 120~170ms 的 sleep 里被杀，`LEFTUP` 永远不会发出，
   左键就留在按下状态。

**修法**（`RookieAI.py` + `Module/control.py`）：

| 位置 | 改动 |
|---|---|
| `accessibility_process` 开头 | 新增 `_TRIGGER_STALE_MS = 250`、`_trigger_ts_ms`；收到条件时打时间戳 |
| 扳机判定前 | 超过 250ms 没收到新条件 → 判定条件失效，并打一次 WARNING `扳机条件已 250ms 没更新…` |
| 扳机判定后 | `_firing_prev and not _firing_now` → 补发一次 `release_left()`（每轮开火结束都兜一下） |
| `accessibility_process` 启动 | `control.release_left(mouseMoveMode)` 复位上一次可能残留的按下状态 |
| `_save_on_exit`（UI 退出） | 再补一次 `release_left()`，日志 `退出前已松开鼠标左键（模式 win32）` |
| `control.click` win32 分支 | `try/finally` 包住 sleep，异常也一定发 `LEFTUP` |
| `control.release_left(mode)` | 新增，五种后端各实现一遍"无条件抬起" |
| `accessibility_process` 循环尾 | 加 `time.sleep(0.002)`（原来完全空转，吃满一个核） |

**验证**：
- 保鲜期 6 个用例：10ms→开火、200ms→开火、300ms→停、5s→停、收到 False→停、从未收到→停
- 停火补抬起 4 个用例：正常打一串→抬起 1 次、条件突然失效→1 次、松开侧键→1 次、从没开火→0 次
- 真实启动 16s：6 个进程齐、日志零次「进程已退出」、stderr 无异常
- 优雅关闭：日志出现 `退出前已松开鼠标左键（模式 win32）`

> 排查口诀：出现"停不下来"先看日志有没有
> `扳机条件已 250ms 没更新` —— 有的话就是鼠标进程没了、条件卡住。

## 34. 远距离目标「准心和识别框乱飘」

**现象**：打远处的人时准星一直小幅度抖，识别框也在飘；头一丢画面就乱动。

**根因**（三条叠加）：

1. **跟手系数被噪声顶满**
   目标点低通是自适应的：

   ```python
   _tgt_spd = hypot(target - prev) / dt          # px/s
   alpha = 0.40 + (0.96 - 0.40) * min(1, _tgt_spd / 150)
   ```

   远距离目标框只有 12~20px，检测中心抖 1~3px 是常态，
   换算成速度就是 **60~180 px/s**，直接顶到 150 的阈值 →
   `alpha` 每帧都拉满 0.96 → 等于不做低通，准星跟着噪声抖。

2. **头框/身框被当成两个目标**
   `_associate_target` 只看 IoU(>0.15) 和中心位移(<max(18, 对角线×0.75))。
   同一个人的**头框和身框 IoU 只有 0.11**、中心也差得远，
   于是「头冒出来」被判成新目标 → `hits` 清零 → 不瞄；
   「头消失」又切回身子 → 准星在头/身之间来回跳。

3. **丢失外推没有门槛**
   `_dead_reckon_box` 只要 `age < 260ms` 就用「上一位置 + 速度×时间」推框。
   刚冒出来的框 `hits` 只有 1~2 帧，速度全是噪声，推出去就是乱飘；
   而且没有位移上限，速度估歪了能推出很远。

**修法**（`RookieAI.py`）：

| 位置 | 改动 |
|---|---|
| 常量 | 新增 `_AIM_SMOOTH_CAP_MIN = 0.55`、`_AIM_SMOOTH_REF_W = 70.0`；`_AIM_TARGET_FAST_PX_S` **150 → 380** |
| 常量 | 新增 `_AIM_TRACK_MIN_HITS = 4`、`_AIM_TRACK_MAX_SPEED = 1200`、`_AIM_TRACK_MAX_DRIFT = 20` |
| 鼠标侧 | 位移小于 `max(1.2, 框宽×5%)` 视为没动；速度做 EMA(0.6/0.4) 抑制单帧尖峰 |
| 鼠标侧 | `alpha` 再加一道上限：`min(0.55 + 0.41×框宽/70, ...)`，框越小（越远）越不跟噪声 |
| `_associate_target` | 加「包含关系」：新框中心落在旧框内（或反之）就算同一个人 → 头/身不再互相顶掉 |
| `_dead_reckon_box` | 要求 `hits >= 4`；速度 > 1200px/s 不推；位移封顶 `min(对角线×0.6, 20px)` |
| 预览绘制 | 绿色目标框加一层低通 `_PREVIEW_BOX_SMOOTH = 0.45`，画面上不再「框在飘」 |

**实测（复刻数学仿真，120 帧）**：

| 场景 | 旧 | 新 |
|---|---|---|
| 远目标 16px 框、抖 ±2.5px | 每帧输出抖动 2.30px | **1.31px（-43%）** |
| 远目标缓慢横移 0.5px/帧 | 2.37px | 1.55px |
| 近目标 90px 框、横移 6px/帧 | 6.06px | 6.09px（跟手没变钝） |

外推门槛 5 个用例全过：hits=2 不推、hits=6 正常推、速度 1500 不推、
推 200ms 被 20px 上限卡住、丢失 400ms 不推。
头/身关联：上一帧头、这帧头身都在 → 依然锁在头上（IoU 0.11 旧逻辑会判成新目标）。

## 35. 「运动的人物跟枪乏力」——打提前量

用户原话：「感觉对于运动的人物跟枪有些乏力」。表现是目标横向跑动时准星总落在它后面。

### 35.1 为什么一定落后

整条链路每帧都有延迟：抓屏 → 推理 → 共享内存 → 鼠标进程平滑 → 注入 → 游戏响应，
再加上鼠标是「每帧逼近目标点 ×0.22」的指数收敛（时间常数约 4.5 帧 ≈ 75ms）。

仿真（60FPS、300px/s 横移、远处 20px 小框、3 帧链路延迟）：

| 方案 | 稳态落后 |
|---|---|
| 旧逻辑 | 33.1px |
| 只改平滑（噪声门限+速度自适应） | 33.2px（几乎无变化） |
| + 提前量 30ms | 23.2px |
| + 提前量 45ms | 18.3px |
| + 提前量 60ms | 13.4px |
| + 提前量 75ms | 10.0px |
| + 提前量 90ms | **9.4px（比旧逻辑好 72%）** |
| + 提前量 110ms（已到 40px 上限） | 9.3px |

600px/s 冲刺（近处 90px 大框）：65.9px → **41.9px（好 36%）**。
目标突然停下：停后 0.5 秒平均误差 2.4px → 1.8px，没有冲过头。
静止目标：0.79px，说明提前量没带来抖动。

### 35.2 实现在哪

`RookieAI.py` 顶部常量：

```python
_AIM_LEAD_MS = 90.0        # 提前量（毫秒）= 整条链路延迟估计
_AIM_LEAD_MAX_PX = 40.0    # 提前量最多送 40px
_AIM_LEAD_MIN_SPD = 40.0   # 速度低于 40px/s 不送（静止目标不该被推）
```

`YOLO_process_frame` 写共享内存前，把框整体平移 `速度 × 90ms`（封顶 40px），
并把「距离」按平移后的框重算 —— 否则瞄准范围的判定会差一个提前量。

`_update_target_track` 的速度估计加了两道保护：

- **位移噪声门限** `max(1.2px, 框宽×5%)`：小于它的位移记作 0，避免小框的检测抖动变成假速度；
- **速度上限** `_AIM_TRACK_MAX_SPEED(1200px/s)`：一帧跳变的离谱速度直接截断。

### 35.3 跟手上限也放开了

原来的自适应低通上限只看框宽（小框封顶 0.55），导致远距离追快速目标时被压着。
现在上限随「速度 ramp」放开：静止时仍是 0.55 保稳，真的在跑时逐步放到 0.96。

### 35.4 验证

- 摘函数跑的四组用例：静止+抖动 估速 28px/s（< 40 不送提前量）；匀速 600px/s 估速 600.0；
  提前量 40px 封顶正确；一帧跳 180px 后速度 586px/s（未超 1200 上限）。
- 真实启动 16 秒：无 Traceback，采集 113~131FPS / 推理 25ms / 约 37~39 FPS。

### 35.5 调参

| 现象 | 调法 |
|---|---|
| 还是落在后面 | `_AIM_LEAD_MS` 加大（100~120），或 `_AIM_LEAD_MAX_PX` 提到 50 |
| 反而冲到前面 / 停下后抖一下 | `_AIM_LEAD_MS` 减到 60~70 |
| 静止画面准星轻微漂 | `_AIM_LEAD_MIN_SPD` 提到 60~80 |

## 36. 「锁人太不丝滑和迅速」

用户原话：「锁人太不丝滑和迅速了」。

### 36.1 三个原因

1. **单帧增益上限 0.22 太低**：增益 0.22 在 39FPS 下的时间常数约 113ms，
   从 150px 拉到 2px 要 **18 帧 ≈ 460ms**，视觉上就是「慢慢蹭过去」。
2. **round() 把小数全丢了**：误差 1.4px 时每帧位移才 0.42px，`round(0.42)=0`，
   20 帧原地不动；旧代码用「强制至少 1px」硬顶，结果变成**每 2~3 帧蹦 1px**
   （再叠加 10Hz 慢速爬行），这就是「不丝滑」的来源。
3. **模型是 640**：同一台机器实测 DirectML 推理
   | 模型 | 推理 | 上限帧率 |
   |---|---|---|
   | v8s_320 | 14.4ms | 69.5 FPS |
   | v8s_416 | 19.6ms | 51.1 FPS |
   | v8s_640 | **32.9ms** | **30.4 FPS** |

   640 比 320 慢 2.3 倍，输出帧率直接砍半 —— 每一帧都是延迟。

### 36.2 改法

**① 抢帧（快速咬住）**：刚锁上目标的头 3 帧用大增益 0.34，之后回到 0.30。

为什么不是一直用大增益：链路延迟 3 帧，单帧增益 × 延迟帧数 > 1 就会过冲震荡。
`0.34 × 3 ≈ 1.0` 刚好卡在不过冲的边界上。

```python
_AIM_MAX_GAIN = 0.30       # 0.22 → 0.30
_AIM_ACQUIRE_GAIN = 0.34   # 抢帧增益
_AIM_ACQUIRE_FRAMES = 3    # 最多抢 3 帧
_AIM_ACQUIRE_PX = 45.0     # 每 45px 误差多抢 1 帧
```

**② 亚像素累积**：把每帧不足 1px 的小数留到下一帧，攒够 1px 再发。
删掉了「强制至少 1px」和 10Hz 慢速爬行两段补丁。

**③ 模型换回 320**（`Data/settings.json` 的 `model_file`）。

### 36.3 实测

闭环仿真（39FPS、链路延迟 3 帧、初始误差 150px）：

| 方案 | 锁定用时 | 过冲 |
|---|---|---|
| 旧（0.22 匀速） | 18 帧 / 462ms | 0% |
| 新（0.34×3 + 0.30） | **12 帧 / 308ms（快 33%）** | 0% |

移动目标 200px/s 的稳态落后：23.3px → **17.1px**。
亚像素对比：每帧 0.42px 时，旧 `round()` **20 帧走 0px**，新累积走 8px（真值 8.4px）。

启动 15 秒无异常、无进程退出。

### 36.4 还嫌慢的话

| 现象 | 调法 |
|---|---|
| 想更快 | `_AIM_ACQUIRE_FRAMES` 3 → 4（会轻微过冲） |
| 想更稳 | `_AIM_MAX_GAIN` 0.30 → 0.26 |
| 远处小目标漏检 | 模型换 416，配 `_AIM_ACQUIRE_FRAMES` 保持 3 |
| 整体帧率不够 | 确认没在用 640 模型（30FPS） |

## 37. 严重回归：`_PREVIEW_BOX` 未定义，导致自瞄整体失效

### 37.1 现象

日志刷屏：

```
[ERROR] YOLO 推理失败: name '_PREVIEW_BOX' is not defined
```

一秒几十条。而且**只要画面里出现目标就炸**，`closest_box is None` 的帧反而正常 ——
所以表现是「平时没事，一看到人就完全不动」，用户描述成
「锁人太不丝滑和迅速了」「跟枪乏力」。

### 37.2 根因

m04835 那次修「远距离准星乱飘」时，为了压住预览绿框的抖动，在
`YOLO_process_frame` 里加了这段：

```python
_cb = tuple(float(v) for v in closest_box[:4])
if _PREVIEW_BOX["box"] is None:          # ← 这个名字从来没定义过
    _PREVIEW_BOX["box"] = _cb
else:
    _a = _PREVIEW_BOX_SMOOTH             # ← 这个也没有
    _PREVIEW_BOX["box"] = tuple(
        _a * v + (1.0 - _a) * o for v, o in zip(_cb, _PREVIEW_BOX["box"]))
```

常量 `_PREVIEW_BOX_SMOOTH` 和状态 `_PREVIEW_BOX` 只被引用、从未定义。
`py_compile` 抓不到（NameError 是运行时的），单元测试也跑不到这条分支。

### 37.3 同类隐患（一并修掉）

`mouse_move_prosses` 里两处 `put_nowait` 的元组带了未定义的 `classes`：

```python
..., round(offset_distance, 1), aim_range, classes
```

它被 `except Exception: pass` 吞掉，所以**「切换模式」和「自瞄启动」的浮窗提示
从来没显示过**，而且无声无息。已改成 `None`（下游只取前 5 个元素，用不到）。

### 37.4 修法

1. 在 `YOLO_process_frame` 之前补上模块级定义：

```python
_PREVIEW_BOX_SMOOTH = 0.45
_PREVIEW_BOX = {"box": None}
```

2. 新增 `Tools/check_undefined.py`：AST 静态检查「函数里引用的全局名是否真的存在」。
   这个检查器能直接抓到上面两个 bug —— 用反例验证过，会打印
   `broken() 用到 _PREVIEW_BOX  L2` 并以退出码 1 失败。

   ```powershell
   .\.venv\Scripts\python.exe Tools\check_undefined.py
   ```

### 37.5 验证

- `Tools/check_undefined.py`：通过（修复前会报 `_PREVIEW_BOX`、`classes`）。
- 重启后 20 秒：`推理失败` **0 条**、`[ERROR]` **0 条**；最后一条 `_PREVIEW_BOX` 错误停在
  修复前的 21:10:47。帧率 45.1 FPS（推理 18.3ms）。

### 37.6 教训

**以后改 RookieAI.py，除了 `py_compile`，必须再跑一次 `Tools/check_undefined.py`。**
这个文件里大量分支（鼠标进程、视频进程）在开发机上根本跑不到，
只有运行时才会炸，而炸了以后被 `except Exception` 吞掉，日志里只剩一行
`YOLO 推理失败`，极难定位。

---

## 38. 自动扳机功能已移除

用户要求「把自动扳机删了」。这个功能从 v3 起就一直在闯祸（松开左键还在开枪、
扳机条件卡在 True、误判导致乱开火），而且和真正好用的「辅助压枪 + 自瞄」不冲突，
所以整块删掉。

### 38.1 删掉的东西

| 位置 | 内容 |
|---|---|
| `UI/RookieAiWindow.ui` | 高级设置页的「自动扳机」复选框 + 右侧 `...` 设置按钮（跳变抑制整组上移 30px 补位） |
| `customLib/automatic_trigger_set_dialog/` | 整个设置窗（`automaticTrigger_set.ui`、`automaticEmergencyStop_set.ui`、`__init__.py`） |
| `RookieAI.py` | `AutomaticTriggerSetDialog` 导入与实例、三个滑块的初始化与信号、`show_automatic_trigger_set_dialog`/`hide_...`/`on_button_clicked`/`update_automatic_trigger_state`/`_on_click_mode_changed`/`_set_effective_mode_ui`、扳机范围圈计算 `automatic_trigger_range = 框宽 × 系数 / 2`、`("Trigger_conditions", ...)` 下发 |
| `accessibility_process` | 开火门控 `_firing_now`、250ms 保鲜期、`click_mode` 三档、`Effective_mode` 两档、`control.click()` 调用 |
| `Module/config.py` | `automatic_trigger_switch` / `_range_scale_factor` / `_effective_mode` / `_click_mode` 四个默认值 |
| `Data/settings.json` | 同上四个键（已从现有配置里物理删除） |

`accessibility_process` 本身**没有删**：它还负责两件事——
进程启动时 `control.release_left()` 的安全复位（上次崩溃把左键留在按下状态）
和 KmBoxNet 的 `kmNet.init/monitor`。急停 `emergenc_stop_switch` 分支也保留（目前没人发这个指令）。

### 38.2 顺带的好处

- 少了一个「可能让枪停不下来」的注入路径：现在左键只由物理鼠标产生。
- 主循环里那句 `control.click()` 每轮最多 8 次 `mouse_event` 也没了。

### 38.3 验证

- `py_compile` 通过；`Tools/check_undefined.py` 通过（所有函数引用的全局名都存在）。
- 控件交叉检查：`self.window.*` 引用 72 处，无一指向已删除控件。
- `RookieAI.py` / `Module/*.py` / `*.ui` / `settings.json` 里 `automatic_trigger|自动扳机|Trigger_conditions` 残留 0 处。
- 真机启动 14s：`FastOnnxEngine 就绪`（DirectML）→ `软件初始化完毕`，stderr 无 Traceback，退出后日志无「鼠标移动进程已退出」。
- 截图 `images/advanced_no_trigger.png`（371x461）确认高级设置页布局正常。

### 38.4 想加回来怎么办

`git revert <本次提交>`。自动扳机依赖的 `Module/control.py::click()` 与 `left_down()`
仍然保留（没有被删），所以回退后可以立刻工作。

## 39. 「锁的还是太保守」→ 锁定力度（可调倍数）

### 39.1 为什么调大瞄准速度没用

`瞄准速度 X/Y` 滑块（`aim_speed_x/y`）换算成单帧增益后，会被 `RookieAI.py:349`
的 `_AIM_MAX_GAIN = 0.30` **夹死**：

```
k = 60 × aim_speed / pixels_per_degree
  = 60 × 8.2 / (6550/360) ≈ 27 /s
单帧增益 = 1 - exp(-k × dt)，dt = 5ms → 0.126
```

45~60 FPS 下算出来远大于 0.30 时会被截断，所以**滑杆往上拖不再有变化**，
手感就一直停在「0.30 上限」这一档。这就是「保守」的真正原因，不是滑杆坏了。

### 39.2 改法：乘一个「锁定力度」倍数

新增常量（`RookieAI.py:390-397`）：

| 常量 | 值 | 含义 |
|---|---|---|
| `_AIM_LOCK_POWER_DEFAULT` | `1.6` | 默认档（比原来快约 40%） |
| `_AIM_LOCK_POWER_MIN` | `0.6` | 最稳（接近原来的保守手感） |
| `_AIM_LOCK_POWER_MAX` | `2.0` | 最激进 |
| `_AIM_GAIN_CEIL` | `0.62` | 叠加后的单帧增益硬上限（防摆） |

普通增益与抢帧增益都乘这个倍数，再各自被 `_AIM_GAIN_CEIL` 夹住：

```python
gain_x = min(_AIM_GAIN_CEIL, gain_x * aim_lock_power)
_acq_gain = min(_AIM_GAIN_CEIL, _AIM_ACQUIRE_GAIN * aim_lock_power)
```

**为什么做成倍数而不是直接把 0.30 改大**：链路延迟（抓帧 → 推理 → 注入 → 游戏响应）
因机器而异，同一个增益在桌面版稳、在投屏/模拟器上就可能左右摆。
留一个滑杆，让用户在自己机器上找「最快且不摆」的那一点。

### 39.3 换算表（k=27/s、识别 45Hz）

| 力度 | 单 tick 增益 | 一个识别周期吃掉剩余误差 | 150px→2px 约 |
|---|---|---|---|
| 0.6 | 0.076 | 29.5% | 289 ms |
| 1.0（改之前） | 0.126 | 45.1% | 178 ms |
| 1.3 | 0.164 | 54.9% | 133 ms |
| **1.6（新默认）** | 0.202 | 63.3% | 111 ms |
| 2.0 | 0.253 | 72.6% | 89 ms |

顺手把滞回调紧：`_AIM_ENGAGE_PX` 5.0 → **3.0**、`_AIM_RELEASE_PX` 1.5 → **1.0**，
原来误差小于 5px 就完全不动，准星最多能停在离目标 5px 的地方。

### 39.4 界面

`customLib/smooth_aim_set_dialog/smooth_aim_set.ui` 加第 4 行「锁定力度」：
`lockPowerSlider`（60~200，步进 5）+ `lockPowerNumber`（显示 1.6 这种一位小数），
窗口仍是 420x350；提示文字补了这行说明。

配置键 `aim_lock_power`，默认 `1.6`，存 `Data/settings.json`；
热更新走 `("aim_lock_power", 值)` → 鼠标进程日志 `锁定力度设置为: 1.60x`。

### 39.5 验证

- `py_compile` 通过；`Tools/check_undefined.py` 通过。
- 用 AST 把 `_clamp_lock_power` / `_aim_gain_per_frame` 摘出来单测：
  夹取 9 个用例全过（0.5→0.6、2.5→2.0、`"bad"`/`None`/`NaN`→1.6）；
  增益在 5ms / 60FPS / 20FPS 三档下均不超过 `_AIM_GAIN_CEIL`。
- 渲染截图 `images/lock_power_dialog.png`（420x350）确认排版。
- **注意**：当前跑着的实例是管理员权限的旧代码，改完必须关掉重开才生效。


## 40. 帧率太低（采集写死 20FPS）+ 全屏闪屏 + 松开左键还在开火

### 40.1 帧率：瓶颈在采集，不在推理
日志一直是 `[性能] 推理循环  19.8 FPS（上限 60，单进程模式）`，而推理本身只要 14ms（DirectML）。
根因：`RookieAI.py` 采集函数 `_extracted_from_open_screen_video_11()` 里写死
```python
frame_interval = 0.05     # → 每秒最多 20 帧
```
推理再快也只能拿到 20 帧/秒，`max_infer_fps=60` 形同虚设。

修法：采集间隔跟随配置
```python
_cap_fps = float(Config.get("max_infer_fps", _DEFAULT_MAX_INFER_FPS) or 0)
if _cap_fps <= 0 or _cap_fps > 144:
    _cap_fps = 144.0
frame_interval = 1.0 / _cap_fps
```
同时把超时告警从 `logger.warn`（弃用）改成 `logger.warning`，并且只有超过目标间隔 1.5 倍才记录，
避免 60FPS 下每帧刷一条 `视频帧处理时间 0.0520 秒超过目标间隔 0.0500 秒`。

要更快就把 `max_infer_fps` 调大（例如 90 / 120）；调 0 表示 144 上限不限。

### 40.2 整屏偶尔黑一下（闪屏）
典型原因是**游戏跑在独占全屏**：任何置顶窗口、抓屏动作都会让 DWM 重新接管，
表现就是整屏黑一下再回来。可逐一排除：
1. 游戏画面设置改「无边框窗口 / 窗口化全屏」—— 最有效，也最不影响抓屏。
2. 关掉右上角那个置顶提示窗（`🎯 自瞄已开启`）：`Data/settings.json` 里
   `"hotkey_indicator_enabled": false`，重启程序生效（日志会打印「右上角热键提示窗已禁用」）。
3. 显示器开了 HDR / FreeSync / 超频 → 先关掉试试。
4. 接了外屏时别用「复制」模式（Win+P 选「扩展」或「仅第二屏幕」）。

### 40.3 松开左键枪还在打
本版本已把「自动扳机」整块删除，全项目**没有任何按下左键的代码**，只剩三处「松左键」：
`RookieAI.py` 的 `accessibility_process` 启动复位、`_save_on_exit`、看门狗重启前复位。
也就是说程序没有能力让枪一直响。定位方法（5 秒判定）：
1. 完全退出本程序（不启动），进游戏按住左键再松开 —— 若仍然继续开火，与本程序无关。
2. 检查鼠标驱动（罗技 G HUB / 雷蛇等）有没有「按住连发」类宏。
3. 检查游戏里是否有「切换开火 / 连发」选项。
4. 若用的是 KmBox/飞易来硬件盒子，断开盒子再试（硬件盒子上一次 `left(1)` 没松开就会一直按着）。

## 41. 回退到 7560a40 + 修「松开左键枪还在打」

### 41.1 回退
按用户要求，把 `RookieAI.py` / `ENVIRONMENT.md` 恢复到提交 `7560a40`
（「帧率太低 / 停不下开火 / 闪屏」那一版），撤掉之后的所有改动：
`7bf5206`(增益上限)、`b6a649a`(丢帧冻结)、`d45ebf1`/`e6a0b74`/`cca97a6`(头部优先与头框门槛)、
`6058a24`(滞回时间化)、`9224a1b`(强制关闭鼠标加速)。

回退后关键常量：`_AIM_MAX_GAIN = 0.30`、`_AIM_GAIN_CEIL = 0.62`。

> 注意：`9224a1b` 那条改的是**系统鼠标加速**，代码撤了，但本机注册表里
> 加速已经是关闭状态（`MouseSpeed=0`），不会自己变回去。

### 41.2 「松开左键还在开火」的事实与修法
先确认事实：**本程序里没有任何一处按下左键**。

- `Module/control.py:120 left_down(mode)` 只有定义，**全项目 0 处调用**；
- `MOUSEEVENTF_LEFTDOWN` 只出现在 `left_down()` 内部；
- 自动扳机功能已在 `ef9b88b` 整块删除；
- 全项目只有 4 处 `release_left`（启动复位 / 松键兜底 / 退出 / 看门狗重启）。

所以「一直开火」不是我们按下去的。但**很可能是我们没"抬起干净"**：
游戏一旦漏掉一次抬起事件（注入事件被原始输入过滤、焦点切换、DWM/独占全屏切换），
它的按键状态就永远停在「按住」，表现就是松手了还在打。

修法：在鼠标进程里检测物理左键 `1 → 0` 的那一刻，**补发一次 `LEFTUP`**。

```python
if _left_prev_down and not left_down and _release_on_up:
    control.release_left(mouseMoveMode)     # 幂等：游戏已处理过就什么也不发生
_left_prev_down = left_down
```

配置开关：`Data/settings.json` 里 `"release_left_on_mouse_up": false` 可关掉。
**什么时候该关**：如果游戏里开的是「点击开火 / 切换开火」（按一下开始打、再按一下停），
额外补发的抬起会被当成又一次点击，反而重新开火 —— 那种模式要把它设成 `false`。

### 41.3 还压不住时的排查顺序
1. 完全退出本程序，进游戏按住左键再松开：
   - 仍继续开火 → **与本程序无关**：查鼠标驱动宏（罗技/雷蛇的宏）、
     游戏设置里的开火模式、KmBox/飞易来硬件盒子、鼠标微动双击。
2. 只有开着本程序才复现 → 把 `release_left_on_mouse_up` 反过来试一次，
   并看日志里有没有 `检测到松开左键，补发一次 LEFTUP 兜底`。
3. 日志里搜 `鼠标移动进程已退出` —— 子进程崩过会中断兜底。

### 41.4 帧率上限恢复为 60
回退到 `7560a40` 后，`Data/settings.json` 里还留着之前「去掉上限」时写的
`"max_infer_fps": 0`（= 不限），于是采集/推理都会吃满一个核。已改回：

```json
"max_infer_fps": 60
```

- 采集侧（`RookieAI.py:835`）读同一个键：`frame_interval = 1 / 60 ≈ 16.7ms`；
- 推理侧（`RookieAI.py:921` / `1157`）用 `_budget = 1 / 60` 控节拍；
- 日志现在会打印 `推理帧率上限: 60 FPS`（原来是 `0 FPS（0 = 不限）`，容易误读）。

想再改：直接编辑 `Data/settings.json` 的 `max_infer_fps`（0 = 不限），重启程序生效。

## 42. 「越改越抖」：把增益拉回稳定区 + 自适应阻尼

### 42.1 为什么回退后反而更抖
回退到 `7560a40` 等于把增益上限从 `0.26` 放回 **`0.62`**，而链路延迟没变（2~3 帧）。
自瞄是闭环：稳定条件是 **单帧增益 × 延迟帧数 < 1**。

| 单帧增益 | 2 帧延迟 | 3 帧延迟 |
|---|---|---|
| 0.62（回退后） | 1.24 → 抖 | **1.86 → 必抖** |
| 0.30 | 0.60 → 稳 | 0.90 → 稳 |

另外还有一处放大器：平滑分支里「不足 1px 就强制走 1px」，
误差 1~2px 时就是每秒几十次的 ±1px 抽搐。这次一并去掉（小数位移由
`_aim_frac_x/_aim_frac_y` 累积，不会丢精度）。

### 42.2 改了什么
1. `_AIM_GAIN_CEIL` **0.62 → 0.30**，新增 `_AIM_GAIN_CEIL_HARD = 0.34`（力度拉满也不许超过）。
2. 上限随「锁定力度」只小幅上浮：`cap = min(0.34, 0.30 × 力度/1.6)`，不再线性放大。
3. 近端衰减：`ratio = clamp((误差-2)/24, 0.12, 1)`，小误差时只给很小比例 ——
   远距离照旧敢冲，对准后不再抽。
4. **自适应阻尼**：不再依赖"假设延迟是几帧"，直接看两个过冲信号：
   - 误差方向 150ms 内翻转 ≥3 次 → 增益 ×0.70
   - 误差连续 2 帧反而变大 15% 以上（正在发散）→ 增益 ×0.60
   - 没触发时缓慢恢复（每帧 +0.4%），松键复位。
5. 去掉 ±1px 强制位移。

### 42.3 仿真结果（60FPS，检测框噪声 ±2.5px，峰峰值 px）
| 链路延迟 | 原 0.62 | 现在 |
|---|---|---|
| 2 帧 | 11.2 | **0.29** |
| 3 帧 | 728.8（发散） | **0.58** |
| 4 帧 | 1041.9（发散） | **0.58** |
| 5 帧 | 1214.2（发散） | **0.68** |
| 7 帧 | 1809.5（发散） | **0.30** |

收敛速度没变差：起始偏移 150px → 收到 2px 内 **250~470ms**。

### 42.4 可调项
「锁定力度」滑杆（0.6~2.0）现在只在上限附近小幅调整（0.30 → 0.34）。
**如果还嫌慢**：优先级是 ① 提高游戏/投屏帧率（延迟帧数才是最关键的）② 调力度滑杆到 2.0。
再往上加增益没意义 —— 会重新越过稳定边界，回到"越改越抖"。

## 47. 辅助压枪抽成独立模块，并改回「左键按下即压」

### 47.1 为什么抽出去

压枪原先整块写在鼠标进程的循环体里（约 70 行内联状态机：亚像素累积、抖动节奏、延迟、
倾斜角分解、UI 上报、日志全混在一起），改一个数就要在一大段缩进里挑，而且没法单独测试。

现在逻辑搬到 `Module/recoil_engine.py`，鼠标进程只保留「读按键 → 调引擎 → 注入位移」三件事。

### 47.2 模块接口

```python
from Module.recoil_engine import RecoilEngine

eng = RecoilEngine()
eng.press(now_ms)                 # 左键按下的那一拍
dx, dy = eng.update(now_ms, strength_per_100ms, jitter_px, angle_deg, start_delay_ms)
eng.release()                     # 左键松开，返回本次累计下拉
eng.pause(now_ms, "原因")          # 开着但这一拍不该压（保留给未来的门控）
eng.total_px                      # 本次按住累计下拉（给 UI）
eng.take_log()                    # 取走待打印日志（开始/暂停/结束）
```

纯函数 `accumulate_single_tick(...)` 单独暴露，方便不建对象直接算一拍。

### 47.3 触发条件改回「左键按下就压」

删掉了上一版加的 `_recoil_require_target` 目标门控（以及 `_recoil_target_seen_ms`、
`_RECOIL_TARGET_HOLD_MS`、`_recoil_acc_x/_y`、`_recoil_jitter_acc_ms`、`_recoil_logged_press`、
`_recoil_last_tick_ms` 等状态变量，共清掉死代码 60 余行），行为回到最早那版：
**只要辅助压枪开关是开的、左键按住，就按强度/角度往下拉**，与画面里有没有目标无关。

### 47.4 修复/修正的两个细节

1. `press_ms == 0` 不能当「没按下」的哨兵（时间戳可能真是 0）→ 引擎另用 `pressed` 布尔量。
2. 抖动应当只作用在水平轴（弹道左右不规则）。原实现把随机量加在「强度矢量」上，
   `angle=0` 时随机量全跑到 Y 轴去了，表现为竖直方向一跳一跳 —— 已改为只加 `step_x`。

### 47.5 验证

`_test_recoil_engine.py`（临时脚本，已删）7 组断言全过：

| 用例 | 结果 |
|---|---|
| 强度 15px/100ms 按住 1 秒 | 150px（竖直，无水平位移） |
| 延迟 20ms | 前 20ms 位移为 0 |
| 角度 -9° | dx=-23px、dy=148px，|dx|/dy=0.155（tan9°=0.158） |
| release 后 | 状态清零 |
| 抖动 jitter=2 | 8 次/秒（100ms 节奏上限 10 次） |
| 未按下时 update | 返回 (0, 0) |
| 开始日志 | 只出一次 |

`py_compile` OK、`Tools/check_undefined.py` OK。
注意：真机冒烟没法做——用户当时有实例在跑，新进程被单实例互斥锁挡在 MessageBox 上。
