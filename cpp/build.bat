@echo off
rem Build ais.exe / aisgui.exe / tests_* with zig (no MSVC needed).
rem Prereq: .deps\zig\zig.exe  (pip install ziglang==0.13.0, copy exe+lib here)
rem          .deps\ort\build\native\include\*.h  (onnxruntime NuGet headers)
rem          onnxruntime.dll next to ais.exe     (NuGet runtimes\win-x64\native)
setlocal
cd /d "%~dp0"
set "ZIG=%~dp0.deps\zig\zig.exe"
if not exist "%ZIG%" (
  echo zig.exe not found: %ZIG%
  exit /b 1
)
set "INC=-I.deps\ort\build\native\include"
set "LIBS=-ld3d11 -ldxgi -luser32 -lgdi32"
rem ORT headers use MSVC SAL macros; zig/clang does not know them -> define as empty
set "SAL=-D_Frees_ptr_opt_= -D_Check_return_= -D_Outptr_= -D_Outptr_opt_= -D_In_= -D_Out_= -D_Inout_= -D_In_z_= -D_Out_z_= -D_Ret_maybenull_= -D_Must_inspect_result_= -D_Printf_format_string_= -D_Success_="

if not exist "onnxruntime.dll" (
  for /r ".deps" %%F in (onnxruntime.dll) do if not defined GOTORT (copy /y "%%F" "onnxruntime.dll" >nul & set "GOTORT=1")
)
if not exist "models\yolov8n_320.onnx" echo [warn] models\yolov8n_320.onnx missing

echo [1/4] ais.exe  -^> command line
"%ZIG%" c++ -O2 -std=c++20 -w %SAL% src\ais.cpp -o ais.exe %INC% %LIBS%
if errorlevel 1 exit /b 1
echo [2/4] aisgui.exe  -^> tuning GUI
"%ZIG%" c++ -O1 -std=c++20 -w %SAL% src\gui.cpp -o aisgui.exe %INC% %LIBS% -lcomdlg32 -lshell32 -mwindows
if errorlevel 1 exit /b 1
echo [3/4] tests_decode.exe  -^> decode unit test
"%ZIG%" c++ -O2 -std=c++20 -w %SAL% src\tests\decode_test.cpp -o tests_decode.exe %INC% %LIBS%
if errorlevel 1 exit /b 1
echo [4/4] tests_aim.exe  -^> aim controller closed-loop sim
"%ZIG%" c++ -O2 -std=c++20 -w %SAL% src\tests\aim_test.cpp -o tests_aim.exe %INC% %LIBS%
if errorlevel 1 exit /b 1
echo.
echo OK: ais.exe / aisgui.exe / tests_decode.exe / tests_aim.exe
