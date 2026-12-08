# upload_repo.ps1 — 用 GitHub REST API 把本地仓库内容推上去（无需 git）
# 用法: pwsh -File tools\upload_repo.ps1 -Token <pat> -Repo <name> [-Private]
param(
  [Parameter(Mandatory=$true)][string]$Token,
  [Parameter(Mandatory=$true)][string]$Repo,
  [string]$Root = (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent),
  [switch]$Private
)

$ErrorActionPreference = "Stop"
$H = @{ Authorization = "Bearer $Token"; Accept = "application/vnd.github+json"; "X-GitHub-Api-Version" = "2022-11-28" }
$api = "https://api.github.com"

function J($method, $url, $body) {
  for ($try = 1; $try -le 4; $try++) {
    try {
      $p = @{ Method = $method; Uri = $url; Headers = $H; TimeoutSec = 120 }
      if ($body) { $p.Body = ($body | ConvertTo-Json -Depth 12 -Compress); $p.ContentType = "application/json" }
      return Invoke-RestMethod @p
    } catch {
      $code = 0; try { $code = [int]$_.Exception.Response.StatusCode } catch {}
      $detail = ""; try { $detail = $_.ErrorDetails.Message } catch {}
      Write-Host "[gh] $method $url -> $code  $detail"
      if ($try -eq 4) { throw }
      Start-Sleep -Seconds (2 * $try)
    }
  }
}

# ---------- 0. 身份 ----------
$me = J GET "$api/user" $null
Write-Host "[gh] 登录身份: $($me.login)"

# ---------- 1. 建仓库（已存在则复用）----------
$owner = $me.login
$exists = $true
try { $null = J GET "$api/repos/$owner/$Repo" $null } catch { $exists = $false }
if (-not $exists) {
  $null = J POST "$api/user/repos" @{
    name = $Repo
    description = "RookieAI-yolov8 C++ port (DirectML) — 修复 IoBinding 冻结导致的 0 框/框不跟随；含交接文档 HANDOFF_NEXT_AI.md"
    private = [bool]$Private
    has_issues = $true
    auto_init = $false
  }
  Write-Host "[gh] 已创建仓库 $owner/$Repo"
} else {
  Write-Host "[gh] 仓库已存在，直接推送: $owner/$Repo"
}

# ---------- 1.5 空仓库需要一个初始提交，否则 git/blobs 返回 409 ----------
$isEmpty = $false
try { $null = J GET "$api/repos/$owner/$Repo/contents/README.md" $null } catch { $isEmpty = $true }
if ($isEmpty) {
  $boot = "# $Repo`n`nInitializing... 交接文档见 ``cpp/HANDOFF_NEXT_AI.md``。`n"
  $null = J PUT "$api/repos/$owner/$Repo/contents/README.md" @{
    message = "chore: init repository"
    content = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($boot))
  }
  Write-Host "[gh] 已用 README 初始化空仓库"
}

# ---------- 2. 收集文件（按 .gitignore 精神过滤）----------
$skipDir = @('.deps', '.git', '__pycache__', 'node_modules', '.venv', 'venv')
$skipExt = @('.exe', '.pdb', '.lib', '.obj', '.ilk', '.log', '.out', '.err', '.pyc', '.bmp', '.dll', '.tlog', '.ipch')
$skipFile = @('onnxruntime.dll')

$files = @()
$rootFull = (Resolve-Path $Root).Path
Get-ChildItem -Path $Root -Recurse -File -Force | ForEach-Object {
  $rel = $_.FullName.Substring($rootFull.Length + 1).Replace('\', '/')
  $parts = $rel.Split('/')
  if ($parts | Where-Object { $skipDir -contains $_ }) { return }
  if ($skipExt -contains $_.Extension.ToLower()) { return }
  if ($skipFile -contains $_.Name) { return }
  if ($_.Name.StartsWith('_')) { return }
  if ($_.Length -gt 45MB) { Write-Host "[skip] 太大 $rel"; return }
  $files += $_
}
Write-Host "[gh] 待上传 $($files.Count) 个文件, 合计 $([math]::Round(($files | Measure-Object Length -Sum).Sum/1MB,1)) MB"

# ---------- 3. 逐个建 blob ----------
$cachePath = Join-Path $env:TEMP "gh_blobs_$Repo.json"
$blobs = @{}
if (Test-Path $cachePath) {
  $cache = Get-Content $cachePath -Raw | ConvertFrom-Json
  foreach ($pp in $cache.PSObject.Properties) { $blobs[$pp.Name] = $pp.Value }
  Write-Host "[gh] 复用 blob 缓存 $($blobs.Count) 条"
}
$i = 0
foreach ($f in $files) {
  $rel = $f.FullName.Substring($rootFull.Length + 1).Replace('\', '/')
  $i++
  if ($blobs.ContainsKey($rel)) { continue }
  $b64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($f.FullName))
  $r = J POST "$api/repos/$owner/$Repo/git/blobs" @{ content = $b64; encoding = "base64" }
  $blobs[$rel] = $r.sha
  if ($i % 25 -eq 0) { Write-Host "[gh] blob $i/$($files.Count)"; ($blobs | ConvertTo-Json -Compress) | Set-Content $cachePath -Encoding UTF8 }
}
($blobs | ConvertTo-Json -Compress) | Set-Content $cachePath -Encoding UTF8
Write-Host "[gh] blob 全齐 $($blobs.Count)"

# ---------- 4. tree / commit / ref ----------
$tree = @()
foreach ($k in $blobs.Keys) {
  $tree += @{ path = $k; mode = "100644"; type = "blob"; sha = $blobs[$k] }
}
$t = J POST "$api/repos/$owner/$Repo/git/trees" @{ tree = $tree }
$msg = "fix(cpp): IoBinding 每帧重绑 + SynchronizeOutputs；模型解析/回退、DXGI 重建与 GDI 兜底、COCO 类别收窄；新增 HANDOFF_NEXT_AI.md"
$c = J POST "$api/repos/$owner/$Repo/git/commits" @{ message = $msg; tree = $t.sha }
# 兼容空仓库：先建 ref，失败则更新
try {
  $null = J POST "$api/repos/$owner/$Repo/git/refs" @{ ref = "refs/heads/main"; sha = $c.sha }
} catch {
  $null = J PATCH "$api/repos/$owner/$Repo/git/refs/heads/main" @{ sha = $c.sha; force = $true }
}

Write-Host "[ok] https://github.com/$owner/$Repo"
Write-Host "[ok] commit $($c.sha)"
