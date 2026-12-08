param([string]$img = "tools\sample_person.bmp", [int]$x = 800, [int]$y = 380, [int]$size = 320)
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
Add-Type @"
using System.Runtime.InteropServices;
public class DpiFix { [DllImport("user32.dll")] public static extern bool SetProcessDPIAware(); }
"@
[DpiFix]::SetProcessDPIAware() | Out-Null
$full = (Resolve-Path $img).Path
$f = New-Object System.Windows.Forms.Form
$f.FormBorderStyle = 'None'
$f.StartPosition = 'Manual'
$f.Location = New-Object System.Drawing.Point($x, $y)
$f.ClientSize = New-Object System.Drawing.Size($size, $size)
$f.TopMost = $true
$f.ShowInTaskbar = $false
$f.BackColor = [System.Drawing.Color]::Black
$pb = New-Object System.Windows.Forms.PictureBox
$pb.Dock = 'Fill'
$pb.SizeMode = 'StretchImage'
$pb.Image = [System.Drawing.Image]::FromFile($full)
$f.Controls.Add($pb)
[System.Windows.Forms.Application]::Run($f)
