# 一键构建 C++ 版（ais.exe / aisgui.exe / tests_*），不依赖 MSVC
# 用法: powershell -ExecutionPolicy Bypass -File build.ps1 [-Only ais]
param([string]$Only = "")
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$zig = Join-Path $PSScriptRoot ".deps\zig\zig.exe"
if (-not (Test-Path $zig)) { Write-Host "zig.exe 不在 $zig（pip install ziglang==0.13.0 后从 site-packages\ziglang 复制过来）"; exit 1 }
$inc = "-I.deps\ort\build\native\include"
$libs = @("-ld3d11", "-ldxgi", "-luser32", "-lgdi32")
# ORT 头文件用了 MSVC 的 SAL 注解宏，zig/clang 不认，全部定义成空
$sal = @("-D_Frees_ptr_opt_=", "-D_Check_return_=", "-D_Outptr_=", "-D_Outptr_opt_=", "-D_In_=",
         "-D_Out_=", "-D_Inout_=", "-D_In_z_=", "-D_Out_z_=", "-D_Ret_maybenull_=",
         "-D_Must_inspect_result_=", "-D_Printf_format_string_=", "-D_Success_=")

if (-not (Test-Path "onnxruntime.dll")) {
    $cand = Get-ChildItem -Recurse -Filter onnxruntime.dll ".deps" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cand) { Copy-Item $cand.FullName "onnxruntime.dll"; Write-Host "已复制 onnxruntime.dll" }
    else { Write-Host "[!] 缺 onnxruntime.dll，ais.exe 跑起来会 LoadLibrary 失败" }
}
if (-not (Test-Path "models\yolov8n_320.onnx")) { Write-Host "[!] models\yolov8n_320.onnx 不存在：ais 会打印'全部候选都读不到'并退出 3" }

function Build($name, $src, $out, [string[]]$extra, [string[]]$defs = @()) {
    if ($Only -and $Only -ne $name) { return }
    Write-Host "[build] $out"
    $a = @("c++", "-O2", "-std=c++20", "-w") + $sal + $defs + @($src, "-o", $out, $inc) + $libs + $extra
    $p = Start-Process -FilePath $zig -ArgumentList $a -NoNewWindow -Wait -PassThru `
         -RedirectStandardError "build_$name.err" -RedirectStandardOutput "build_$name.out"
    if ($p.ExitCode -ne 0) {
        Write-Host "[fail] $out exit=$($p.ExitCode)"
        Select-String -Path "build_$name.err" -Pattern "error" | Select-Object -First 20 | ForEach-Object { $_.Line }
        exit 1
    }
    Write-Host "[ok]   $out  $((Get-Item $out).Length) bytes"
}

Build "ais"    "src\ais.cpp"             "ais.exe"     @()
Build "aisgui" "src\gui.cpp"             "aisgui.exe"  @("-lcomdlg32", "-lshell32", "-mwindows")
Build "tdec"   "src\tests\decode_test.cpp" "tests_decode.exe" @()
Build "taim"   "src\tests\aim_test.cpp"    "tests_aim.exe"    @()
Write-Host "done"
