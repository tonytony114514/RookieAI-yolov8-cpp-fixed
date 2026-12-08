Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type @"
using System;using System.Runtime.InteropServices;
public class DPIA2 { [DllImport("user32.dll")] public static extern bool SetProcessDPIAware(); }
"@
[DPIA2]::SetProcessDPIAware() | Out-Null

$cpp = "C:\Users\22073\Downloads\RookieAI-yolov8-main\cpp"
$out = Join-Path $cpp "trace2.out"
Remove-Item $out -ErrorAction SilentlyContinue

$img = [System.Drawing.Image]::FromFile((Join-Path $cpp "tools\sample_person.bmp"))

# 320x320 window parked exactly on the capture ROI, image slides inside it
$f = New-Object System.Windows.Forms.Form
$f.FormBorderStyle = 'None'; $f.TopMost = $true; $f.StartPosition = 'Manual'
$f.Width = 320; $f.Height = 320; $f.ShowInTaskbar = $false
$f.BackColor = [System.Drawing.Color]::Black
$offset = 0.0
$f.add_Paint({
    param($s, $e)
    $e.Graphics.Clear([System.Drawing.Color]::Black)
    $e.Graphics.DrawImage($img, [int]$offset, 0, 320, 320)
})
$f.Left = 800; $f.Top = 380
$f.Show()

# give the window a moment to appear, then start the detector
$sw0 = [Diagnostics.Stopwatch]::StartNew()
while ($sw0.Elapsed.TotalMilliseconds -lt 400) { [System.Windows.Forms.Application]::DoEvents(); Start-Sleep -Milliseconds 20 }

$p = Start-Process -FilePath (Join-Path $cpp "ais.exe") -ArgumentList "--no-aim","--no-overlay","--trace" `
     -WorkingDirectory $cpp -RedirectStandardOutput $out -RedirectStandardError (Join-Path $cpp "trace2.err") -PassThru -WindowStyle Hidden

$dir = 1
$sw = [Diagnostics.Stopwatch]::StartNew()
$shotDone = $false
while ($sw.Elapsed.TotalSeconds -lt 16) {
    $offset += 6 * $dir
    if ($offset -gt 90) { $dir = -1 }
    if ($offset -lt 0) { $dir = 1 }
    $f.Invalidate()
    [System.Windows.Forms.Application]::DoEvents()
    if (-not $shotDone -and $sw.Elapsed.TotalSeconds -gt 6) {
        $bmp = New-Object System.Drawing.Bitmap 1920, 1080
        $g = [System.Drawing.Graphics]::FromImage($bmp)
        $g.CopyFromScreen(0, 0, 0, 0, $bmp.Size)
        $bmp.Save((Join-Path $cpp "shots\probe_moving.png"))
        $g.Dispose(); $bmp.Dispose(); $shotDone = $true
    }
    Start-Sleep -Milliseconds 40
}
$f.Close(); $img.Dispose()
Start-Sleep -Milliseconds 400
try { Stop-Process -Id $p.Id -Force } catch {}

$t = [System.IO.File]::ReadAllLines($out, [System.Text.Encoding]::UTF8)
$hits = $t | Where-Object { $_ -match '首框中心' }
"trace lines: $($t.Count)  hit lines: $($hits.Count)"
$xs = @()
foreach ($h in $hits) { if ($h -match '首框中心=\(([\-\d\.]+),([\-\d\.]+)\)') { $xs += [double]$matches[1] } }
if ($xs.Count -gt 0) {
    $mn = ($xs | Measure-Object -Minimum).Minimum; $mx = ($xs | Measure-Object -Maximum).Maximum
    "box center X  min={0:N1}  max={1:N1}  spread={2:N1}  samples={3}" -f $mn, $mx, ($mx - $mn), $xs.Count
    "first 6: " + (($xs | Select-Object -First 6) -join ", ")
    "last  6: " + (($xs | Select-Object -Last 6) -join ", ")
} else {
    "no boxes detected"
}
