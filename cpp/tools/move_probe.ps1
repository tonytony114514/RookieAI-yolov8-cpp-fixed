Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type @"
using System;using System.Runtime.InteropServices;
public class DPIA { [DllImport("user32.dll")] public static extern bool SetProcessDPIAware(); }
"@
[DPIA]::SetProcessDPIAware() | Out-Null

$cpp = "C:\Users\22073\Downloads\RookieAI-yolov8-main\cpp"
$out = Join-Path $cpp "trace.out"
$err = Join-Path $cpp "trace.err"
Remove-Item $out, $err -ErrorAction SilentlyContinue

$p = Start-Process -FilePath (Join-Path $cpp "ais.exe") -ArgumentList "--no-aim","--no-overlay","--trace" `
     -WorkingDirectory $cpp -RedirectStandardOutput $out -RedirectStandardError $err -PassThru -WindowStyle Hidden
Start-Sleep -Seconds 6

$img = [System.Drawing.Image]::FromFile((Join-Path $cpp "tools\sample_person.bmp"))
$f = New-Object System.Windows.Forms.Form
$f.FormBorderStyle = 'None'; $f.TopMost = $true; $f.StartPosition = 'Manual'
$f.Width = 160; $f.Height = 160; $f.ShowInTaskbar = $false
$pb = New-Object System.Windows.Forms.PictureBox
$pb.Dock = 'Fill'; $pb.SizeMode = 'StretchImage'; $pb.Image = $img
$f.Controls.Add($pb)
$f.Left = 640; $f.Top = 460
$f.Show()

$sw = [Diagnostics.Stopwatch]::StartNew()
$dir = 1; $x = 640.0
while ($sw.Elapsed.TotalSeconds -lt 12) {
    $x += 12 * $dir
    if ($x -gt 1240) { $dir = -1 }
    if ($x -lt 620) { $dir = 1 }
    $f.Left = [int]$x
    [System.Windows.Forms.Application]::DoEvents()
    Start-Sleep -Milliseconds 40
}
$f.Close(); $img.Dispose()
Start-Sleep -Milliseconds 500
try { Stop-Process -Id $p.Id -Force } catch {}
"--- trace tail ---"
Get-Content $out -Tail 40
