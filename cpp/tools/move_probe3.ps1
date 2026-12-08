Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type @"
using System;using System.Runtime.InteropServices;
public class DPIA3 { [DllImport("user32.dll")] public static extern bool SetProcessDPIAware(); }
"@
[DPIA3]::SetProcessDPIAware() | Out-Null

$cpp = "C:\Users\22073\Downloads\RookieAI-yolov8-main\cpp"
$out = Join-Path $cpp "trace3.out"
Remove-Item $out -ErrorAction SilentlyContinue

# static 320x320 window with a person; we MOVE THE WINDOW across the ROI.
# no Paint handler -> no variable-scope surprises, the desktop really changes.
$img = [System.Drawing.Image]::FromFile((Join-Path $cpp "tools\sample_person.bmp"))
$f = New-Object System.Windows.Forms.Form
$f.FormBorderStyle = 'None'; $f.TopMost = $true; $f.StartPosition = 'Manual'
$f.Width = 320; $f.Height = 320; $f.ShowInTaskbar = $false
$pb = New-Object System.Windows.Forms.PictureBox
$pb.Dock = 'Fill'; $pb.SizeMode = 'StretchImage'; $pb.Image = $img
$f.Controls.Add($pb)
$f.Left = 560; $f.Top = 380
$f.Show()
$sw0 = [Diagnostics.Stopwatch]::StartNew()
while ($sw0.Elapsed.TotalMilliseconds -lt 500) { [System.Windows.Forms.Application]::DoEvents(); Start-Sleep -Milliseconds 20 }

$p = Start-Process -FilePath (Join-Path $cpp "ais.exe") -ArgumentList "--no-aim","--no-overlay","--trace" `
     -WorkingDirectory $cpp -RedirectStandardOutput $out -RedirectStandardError (Join-Path $cpp "trace3.err") -PassThru -WindowStyle Hidden

$x = 560.0; $dir = 1
$sw = [Diagnostics.Stopwatch]::StartNew()
while ($sw.Elapsed.TotalSeconds -lt 15) {
    $x += 10 * $dir
    if ($x -gt 1140) { $dir = -1 }
    if ($x -lt 560)  { $dir = 1 }
    $f.Left = [int]$x
    [System.Windows.Forms.Application]::DoEvents()
    Start-Sleep -Milliseconds 40
}
$f.Close(); $img.Dispose()
Start-Sleep -Milliseconds 800
try { Stop-Process -Id $p.Id -Force } catch {}
Start-Sleep -Milliseconds 300

$t = [System.IO.File]::ReadAllLines($out, [System.Text.Encoding]::UTF8)
$hits = @()
foreach ($h in $t) { if ($h -match '首框中心=\(([\-\d\.]+),([\-\d\.]+)\)') { $hits += ,@([double]$matches[1], [double]$matches[2], $h) } }
"lines=$($t.Count) hits=$($hits.Count)"
if ($hits.Count -gt 0) {
    $xs = $hits | ForEach-Object { $_[0] }
    $mn = ($xs | Measure-Object -Minimum).Minimum; $mx = ($xs | Measure-Object -Maximum).Maximum
    "box-center-X  min={0:N1}  max={1:N1}  spread={2:N1}" -f $mn, $mx, ($mx - $mn)
    "-- first 5 --"; $hits | Select-Object -First 5 | ForEach-Object { $_[2] }
    "-- last 5 --";  $hits | Select-Object -Last 5  | ForEach-Object { $_[2] }
} else { "no boxes" }
