# =============================================================================
#  RookieAI_yolov8 环境引导脚本 (Windows x64)
#  用法:  powershell -ExecutionPolicy Bypass -File .\setup_env.ps1
#         powershell -ExecutionPolicy Bypass -File .\setup_env.ps1 -Cuda
# =============================================================================
param(
    [switch]$Cuda,             # 装 CUDA 版 torch（cu126，需 NVIDIA 显卡）
    [switch]$CpuOnly,          # 装 CPU 版 torch（PyPI 默认就是 CPU，此开关仅为语义清晰）
    [switch]$SkipNativeCheck   # 跳过 DLL / 模型文件检查
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

# Windows PowerShell 5.1 默认按 GBK 解码子进程 stdout，中文会变 "??"，这里强制 UTF-8
try { [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false) } catch { }
$env:PYTHONIOENCODING = 'utf-8'

function Info($m) { Write-Host "[ ] $m" -ForegroundColor Cyan }
function Ok($m)   { Write-Host "[OK] $m" -ForegroundColor Green }
function Warn($m) { Write-Host "[!!] $m" -ForegroundColor Yellow }
function Die($m)  { Write-Host "[XX] $m" -ForegroundColor Red; exit 1 }

Write-Host ""
Write-Host "RookieAI_yolov8 - 环境引导" -ForegroundColor White
Write-Host "----------------------------"

# ---------------------------------------------------------------- 1. 版本检查
Info "查找 CPython 3.12 (64-bit) ..."
$probe = "import sys,platform;print(sys.version_info.major,sys.version_info.minor,platform.architecture()[0].replace('bit',''),sep='|')"
$pyExe = $null
$pyArgs = @()

foreach ($cand in @(@('py', '-3.12'), @('python'))) {
    $exe = $cand[0]
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
    $extra = @()
    if ($cand.Length -gt 1) { $extra = $cand[1..($cand.Length - 1)] }

    $out = & $exe @extra -c $probe 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $out) { continue }

    $v = "$out".Trim().Split('|')
    if ($v[0] -eq '3' -and $v[1] -eq '12' -and $v[2] -eq '64') {
        $pyExe = $exe
        $pyArgs = $extra
        break
    }
}

if (-not $pyExe) {
    Die "没找到 Python 3.12 64 位。请先安装 https://www.python.org/downloads/release/python-31210/ (勾选 Add to PATH)。本脚本按 3.12 校准；若你已有 3.10/3.11/3.13，可手动建 venv（仓库里 pyd 齐全），但依赖版本需自行复核。"
}
Ok "使用 Python: $pyExe $($pyArgs -join ' ')"

# ---------------------------------------------------------------- 2. 虚拟环境
$venvDir = Join-Path $root '.venv'
$venvPy  = Join-Path $venvDir 'Scripts\python.exe'

if (Test-Path $venvPy) {
    Ok "复用已有虚拟环境 .venv"
} else {
    Info "创建虚拟环境 .venv ..."
    & $pyExe @pyArgs -m venv $venvDir
    if ($LASTEXITCODE -ne 0) { Die "创建 venv 失败" }
    Ok "已创建 .venv"
}

# ---------------------------------------------------------------- 3. 升级 pip
Info "升级 pip / setuptools / wheel ..."
& $venvPy -m pip install --upgrade pip setuptools wheel --quiet
if ($LASTEXITCODE -ne 0) { Warn "pip 升级失败，继续尝试安装依赖" }

# ---------------------------------------------------------------- 4. 安装依赖
Info "安装 requirements.txt（torch 约 2.5 GB，请耐心等待）..."
$req = Join-Path $root 'requirements.txt'
& $venvPy -m pip install -r $req
if ($LASTEXITCODE -ne 0) { Die "依赖安装失败，请查看上面的报错" }
Ok "运行依赖安装完成"

if ($Cuda) {
    Info "改装 CUDA 版 torch (cu126) ..."
    & $venvPy -m pip install --force-reinstall torch==2.7.1 torchvision==0.22.1 --index-url https://download.pytorch.org/whl/cu126
    if ($LASTEXITCODE -ne 0) { Warn "CUDA 版 torch 安装失败" } else { Ok "CUDA 版 torch 就绪" }
} elseif ($CpuOnly) {
    Info "改装 CPU 版 torch ..."
    & $venvPy -m pip install --force-reinstall torch==2.7.1 torchvision==0.22.1 --index-url https://download.pytorch.org/whl/cpu
    if ($LASTEXITCODE -ne 0) { Warn "CPU 版 torch 安装失败" } else { Ok "CPU 版 torch 就绪" }
}

# ---------------------------------------------------------------- 5. 原生文件检查
if (-not $SkipNativeCheck) {
    Info "检查原生 DLL / 模型文件 ..."
    $missing = @()

    $needed = @(
        'DLLs\x64_msdk.dll',
        'DLLs\LGmouseControl\MouseControl.dll',
        'DLLs\python_pyd\kmNet.cp312-win_amd64.pyd',
        'new\20260406_v8s_416.onnx',
        'new\20260406_v8s_320.onnx',
        'new\20260406_v8s_640.onnx'
    )
    foreach ($f in $needed) {
        if (-not (Test-Path (Join-Path $root $f))) { $missing += $f }
    }

    if ($missing.Count -gt 0) {
        Warn "以下文件缺失，程序会无法启动（pip 装不到，必须从旧机器拷过来）:"
        $missing | ForEach-Object { Write-Host "       - $_" -ForegroundColor Yellow }
        Write-Host "     提示: Module/control.py 在 import 阶段就 LoadLibrary，缺 DLL 即崩。" -ForegroundColor DarkGray
        Write-Host "     kmNet 的 pyd: https://github.com/kvmaibox/kmboxnet/tree/main/python_pyd" -ForegroundColor DarkGray
    } else {
        Ok "原生文件齐全"
    }
}

# ---------------------------------------------------------------- 6. 冒烟自检
# 注意: PowerShell 5.1 解码子进程 stdout 不可靠（中文会变 ??），
#       所以让 Python 把结果写成 UTF-8 文件，再由 PowerShell 按 UTF-8 读回来显示。
Info "自检关键 import ..."
$reportPath = Join-Path $env:TEMP ("rookieai_selfcheck_{0}.txt" -f $PID)
$env:ROOKIEAI_REPORT = $reportPath
$selfCheck = @'
import os, sys
report = os.environ["ROOKIEAI_REPORT"]
lines, bad = [], []
mods = ["cv2", "numpy", "mss", "pyautogui", "win32api", "win32con", "mouse", "pynput",
        "psutil", "colorama", "requests", "torch", "torchvision", "ultralytics",
        "onnxruntime", "onnx", "PyQt5"]
for m in mods:
    try:
        __import__(m)
    except Exception as e:
        bad.append("%s: %s" % (m, type(e).__name__))
import numpy as np
import torch
lines.append("  numpy: %s | torch: %s" % (np.__version__, torch.__version__))
try:
    torch.from_numpy(np.zeros(4, dtype=np.float32))
    lines.append("  torch <-> numpy 互操作: OK")
except Exception as e:
    lines.append("  torch <-> numpy 互操作: FAIL - %s" % e)
    bad.append("torch/numpy ABI")
if bad:
    lines.append("  失败: " + ", ".join(bad))
else:
    lines.append("  全部 import 正常")
lines.append("  torch CUDA build: %s" % (torch.version.cuda or "无 (CPU 版)"))
if torch.version.cuda is None:
    lines.append("  提示: 默认 .onnx 走 onnxruntime(CPU)，本来就吃不到显卡；")
    lines.append("        要用显卡请参考 requirements.txt 末尾的可选方案。")
with open(report, "w", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n")
sys.exit(1 if bad else 0)
'@
# PowerShell 5.1 把字符串用 ASCII 编码塞给子进程 stdin（$OutputEncoding 默认 ASCII），
# 中文会被替换成 '?'，所以先把检查脚本写成真正的 UTF-8 .py 文件再执行。
$selfCheckPy = Join-Path $env:TEMP ("rookieai_selfcheck_{0}.py" -f $PID)
[System.IO.File]::WriteAllText($selfCheckPy, $selfCheck, [System.Text.UTF8Encoding]::new($false))
& $venvPy $selfCheckPy
$selfCheckCode = $LASTEXITCODE
Remove-Item $selfCheckPy -Force -ErrorAction SilentlyContinue
if (Test-Path $reportPath) {
    Get-Content $reportPath -Encoding UTF8 | ForEach-Object { Write-Host $_ }
    Remove-Item $reportPath -Force -ErrorAction SilentlyContinue
}
if ($selfCheckCode -ne 0) { Warn "自检未通过" } else { Ok "自检通过" }

# ---------------------------------------------------------------- 7. 收尾
Write-Host ""
Write-Host "后续步骤:" -ForegroundColor White
Write-Host "  1) 激活环境:  .\.venv\Scripts\Activate.ps1"
Write-Host "  2) 启动程序:  python run_app.py"
Write-Host "  3) 排查热键:  python diag_hotkey.py"
Write-Host "  4) 打包 exe:  pip install pyinstaller ; python build.py"
Write-Host ""
