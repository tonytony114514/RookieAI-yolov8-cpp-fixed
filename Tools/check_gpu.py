"""
检查本机能不能把 YOLO 推理放到显卡上跑。

结论直接决定帧率上限：
    CPU（onnxruntime）   ~90~180 ms/帧  → 6~11 FPS
    GPU（onnxruntime-gpu）~2~5  ms/帧   → 200+ FPS（实际受抓屏/后处理限制）
    TensorRT .engine      ~1~3  ms/帧

用法： python Tools/check_gpu.py
"""
import os
import shutil
import subprocess
import sys


def title(s):
    print("\n" + "=" * 60)
    print(s)
    print("=" * 60)


def check_nvidia():
    title("1. 显卡与驱动")
    smi = shutil.which("nvidia-smi")
    if not smi:
        print("❌ 没找到 nvidia-smi（无 NVIDIA 显卡或驱动未装）")
        return False
    try:
        out = subprocess.run([smi, "--query-gpu=name,driver_version,memory.total",
                              "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=10)
        print("✅ " + (out.stdout.strip() or "未知"))
        return True
    except Exception as e:
        print("❌ 调用 nvidia-smi 失败:", e)
        return False


def check_ort():
    title("2. ONNX Runtime 后端")
    try:
        import onnxruntime as ort
        providers = ort.get_available_providers()
        print("版本:", ort.__version__)
        print("可用后端:", providers)
        if "CUDAExecutionProvider" in providers:
            print("✅ 可以走 CUDA（GPU）")
            return True
        print("❌ 只有 CPU 后端 —— 当前帧率上限就是 6~11 FPS")
        print("   要上 GPU：pip uninstall onnxruntime && pip install onnxruntime-gpu")
        print("   还需要系统里有 CUDA 12.x/13.x 和 cuDNN 9（见文末说明）")
        return False
    except Exception as e:
        print("❌ 导入 onnxruntime 失败:", e)
        return False


def check_torch():
    title("3. PyTorch 的 CUDA 支持")
    try:
        import torch
        print("torch:", torch.__version__)
        print("编译时 CUDA:", torch.version.cuda or "无（CPU 版）")
        print("cuda.is_available():", torch.cuda.is_available())
        if not torch.version.cuda:
            print("   ↳ PyPI 的 Windows torch 是 CPU 版；要用显卡需装 cu126 版：")
            print("     pip install torch==2.7.1 torchvision==0.22.1 "
                  "--index-url https://download.pytorch.org/whl/cu126")
            return False
        return torch.cuda.is_available()
    except Exception as e:
        print("❌ 导入 torch 失败:", e)
        return False


def check_dlls():
    title("4. CUDA / cuDNN 运行库")
    found = {}
    for name in ("cudart64_12.dll", "cudart64_13.dll", "cublas64_12.dll",
                 "cudnn64_9.dll", "cudnn64_8.dll", "nvrtc64_120_0.dll"):
        p = shutil.which(name)
        if not p:
            # 再查一下 CUDA 默认安装目录
            for base in (r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA",
                         r"C:\Windows\System32"):
                cand = os.path.join(base, name)
                if os.path.isfile(cand):
                    p = cand
                    break
        found[name] = p
        print(f"  {name:<22} {'✅ ' + p if p else '❌ 未找到'}")
    has_cudart = any(found.get(k) for k in ("cudart64_12.dll", "cudart64_13.dll"))
    has_cudnn = any(found.get(k) for k in ("cudnn64_9.dll", "cudnn64_8.dll"))
    if has_cudart and has_cudnn:
        print("✅ CUDA + cuDNN 基本齐了")
    else:
        print("⚠️ 缺 CUDA/cuDNN：onnxruntime-gpu 会退回 CPU（不会有明显加速）")


def main():
    print("RookieAI 显卡推理能力检查")
    gpu = check_nvidia()
    ort_gpu = check_ort()
    torch_gpu = check_torch()
    if gpu:
        check_dlls()

    title("结论")
    if ort_gpu and gpu:
        print("✅ 你的环境可以跑 GPU 推理。")
        print("   程序检测到 CUDAExecutionProvider 会自动使用（yolo_device 设为 auto/0）。")
        print("   若仍走 CPU，检查 cuDNN 版本是否与 onnxruntime-gpu 要求一致。")
    else:
        print("当前只能 CPU 推理，帧率天花板约 6~11 FPS。")
        print()
        print("要突破，按优先级选：")
        print("  A. 装 onnxruntime-gpu（需要 CUDA 12/13 + cuDNN 9）")
        print("     pip uninstall -y onnxruntime")
        print("     pip install onnxruntime-gpu")
        print("     ⚠ onnxruntime-gpu 1.23+ 需要 CUDA 13；1.20~1.22 对应 CUDA 12")
        print()
        print("  B. 转成 TensorRT .engine（最快，但要装 TensorRT）")
        print("     python Tools/PT_to_TRT.py   # 项目自带")
        print()
        print("  C. 换更小的模型 / 更小的输入尺寸（治标，画质与精度都会降）")


if __name__ == "__main__":
    sys.exit(main())
