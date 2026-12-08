Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type @"
using System;using System.Runtime.InteropServices;
public class DPIA4 { [DllImport("user32.dll")] public static extern bool SetProcessDPIAware(); }
"@
[DPIA4]::SetProcessDPIAware() | Out-Null

$cpp = "C:\Users\22073\Downloads\RookieAI-yolov8-main\cpp"
$out = Join-Path $cpp "trace4.out"
Remove-Item $out -ErrorAction SilentlyContinue

$script:img = [System.Drawing.Image]::FromFile((Join-Path $cpp "tools\sample_person.bmp"))
$script:off = 0
$script:dir = 1

$f = New-Object System.Windows.Forms.Form
$f.FormBorderStyle = 'None'; $f.TopMost = $true; $f.StartPosition = 'Manual'
$f.Width = 320; $f.Height = 320; $f.ShowInTaskbar = $false
$f.add_Paint({
    param($s, $e)
    $e.Graphics.Clear([System.Drawing.Color]::Black)
    $e.Graphics.DrawImage($script:img, [int]$script:off, 0, 320, 320)
})
$script:form = $f
$f.Left = 800; $f.Top = 380
$f.Show()

$tm = New-Object System.Windows.Forms.Timer
$tm.Interval = 40
$tm.add_Tick({
    $script:off += 6 * $script:dir
    if ($script:off -ge 80) { $script:dir = -1 }
    if ($script:off -le 0)  { $script:dir = 1 }
    $script:form.Invalidate()
})
$tm.Start()

$sw0 = [Diagnostics.Stopwatch]::StartNew()
while ($sw0.Elapsed.TotalMilliseconds -lt 600) { [System.Windows.Forms.Application]::DoEvents(); Start-Sleep -Milliseconds 15 }

function Grab($path) {
    $bmp = New-Object System.Drawing.Bitmap 1920, 1080
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.CopyFromScreen(0, 0, 0, 0, $bmp.Size)
    $bmp.Save($path); $g.Dispose(); $bmp.Dispose()
}
Grab (Join-Path $cpp "shots\probe_a.png")

$p = Start-Process -FilePath (Join-Path $cpp "ais.exe") -ArgumentList "--no-aim","--no-overlay","--trace" `
     -WorkingDirectory $cpp -RedirectStandardOutput $out -RedirectStandardError (Join-Path $cpp "trace4.err") -PassThru -WindowStyle Hidden

$sw = [Diagnostics.Stopwatch]::StartNew()
$shot2 = $false
while ($sw.Elapsed.TotalSeconds -lt 14) {
    [System.Windows.Forms.Application]::DoEvents()
    if (-not $shot2 -and $sw.Elapsed.TotalSeconds -gt 5) { Grab (Join-Path $cpp "shots\probe_b.png"); $shot2 = $true }
    Start-Sleep -Milliseconds 10
}
$tm.Stop(); $f.Close(); $script:img.Dispose()
Start-Sleep -Milliseconds 800
try { Stop-Process -Id $p.Id -Force } catch {}
Start-Sleep -Milliseconds 400

$t = [System.IO.File]::ReadAllLines($out, [System.Text.Encoding]::UTF8)
$xs = @()
foreach ($h in $t) { if ($h -match '首框中心=\(([\-\d\.]+),') { $xs += [double]$matches[1] } }
"lines=$($t.Count) hits=$($xs.Count)"
if ($xs.Count -gt 0) {
    "box-center-X min={0:N1} max={1:N1} spread={2:N1}" -f ($xs | Measure-Object -Minimum).Minimum, ($xs | Measure-Object -Maximum).Maximum, (($xs | Measure-Object -Maximum).Maximum - ($xs | Measure-Object -Minimum).Minimum)
    "first 8: " + (($xs | Select-Object -First 8) -join ", ")
    "last  8: " + (($xs | Select-Object -Last 8) -join ", ")
} else { "no boxes" }
