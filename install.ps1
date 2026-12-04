#Requires -Version 5.1
<#
.SYNOPSIS
    GhostHand 一键安装器（Windows）。把 NAS/共享盘上的 GhostHand 装成本地可用。
.DESCRIPTION
    做什么（四步，全程可重跑）：
      1. 把 GhostHand 包复制到本地（默认 %USERPROFILE%\GhostHand）——NAS 导入实测 60s，本地 <1s
      2. 建独立 venv 并装依赖（playwright；CDP 模式不需要下载浏览器）
      3. 在 %USERPROFILE%\.local\bin 放一个 ghosthand.cmd 垫片（该目录已在 PATH）
      4. 跑 ghosthand doctor 自检，把结果打给你看
    不做什么：不下载浏览器（用你自己已登录的 Chrome/Edge，CDP 9222 接管）、不改系统 PATH
    （.local\bin 已在 PATH 里；万一不在，脚本会提示而不是偷偷改）。
.EXAMPLE
    irm https://raw.githubusercontent.com/<you>/GhostHand/main/install.ps1 | iex
    powershell -ExecutionPolicy Bypass -File install.ps1
    powershell -File install.ps1 -InstallDir D:\GhostHand -Source Z:\GhostHand
#>
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:USERPROFILE "GhostHand"),
    [string]$Source = ".",
    [string]$BinDir = (Join-Path $env:USERPROFILE ".local\bin"),
    [switch]$NoVenv
)

$ErrorActionPreference = 'Stop'
function Info([string]$m) { Write-Host "==> $m" }
function Ok([string]$m) { Write-Host "[ok] $m" -ForegroundColor Green }
function Warn([string]$m) { Write-Host "[!] $m" -ForegroundColor Yellow }
function Err_([string]$m) { Write-Host "[x] $m" -ForegroundColor Red; exit 1 }

# 0) Source 兜底：-File 调用时 $PSScriptRoot 可能为空，用 MyInvocation 退回去
if ($Source -eq "." -or -not $Source) {
  $Source = $PSScriptRoot
  if (-not $Source) { $Source = Split-Path -Parent $MyInvocation.MyCommand.Path }
  if (-not $Source) { $Source = (Get-Location).Path }
}

# 0) 源目录 sanity：必须看到 ghosthand 包
$srcPkg = Join-Path $Source "ghosthand"
if (-not (Test-Path $srcPkg)) { Err_ "源目录里没有 ghosthand 包：$srcPkg（用 -Source 指定 GhostHand 仓库根目录）" }
Info "源：$Source"

# 1) 复制到本地（排除测试/缓存/git）
Info "复制到本地：$InstallDir（NAS 导入实测 60s+，本地化后 <1s）"
New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
$exclude = '__pycache__', '.pytest_cache', '.git', 'tests', '.ruff_cache'
Get-ChildItem -Path $Source -Recurse -File | Where-Object {
    $rel = $_.FullName.Substring($Source.Length).TrimStart('\', '/')
    $skip = $false
    foreach ($e in $exclude) { if ($rel -match "(^|\\)$e(\\|$)") { $skip = $true; break } }
    -not $skip
} | ForEach-Object {
    $dest = Join-Path $InstallDir $_.FullName.Substring($Source.Length).TrimStart('\', '/')
    $destDir = Split-Path $dest -Parent
    if (-not (Test-Path $destDir)) { New-Item -ItemType Directory -Path $destDir -Force | Out-Null }
    Copy-Item $_.FullName $dest -Force
}
Ok "已复制（含 cli.py v2、server.py、driver.py、human.py、slider.py、install.ps1）"

# 2) venv + 依赖
$pyExe = Join-Path $InstallDir ".venv\Scripts\python.exe"
if ($NoVenv) {
    Info "-NoVenv：跳过 venv，用系统 python（要求已装 playwright）"
    $pyExe = (Get-Command python).Source
} else {
    Info "建 venv 并装 playwright（CDP 模式，不下载浏览器）……"
    $basePy = $null
        foreach ($cand in @(
            (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
            (Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"),
            "py")) {
            try {
                if ($cand -eq "py") { & py -3 --version *>$null; if ($LASTEXITCODE -eq 0) { $basePy = "py -3"; break } }
                elseif (Test-Path $cand) { $basePy = $cand; break }
            } catch {}
        }
        if (-not $basePy) { $basePy = (Get-Command python).Source }
        Info "用这个 python 建 venv：$basePy"
    if ($basePy -eq "py -3") { & py -3 -m venv (Join-Path $InstallDir ".venv") } else { & $basePy -m venv (Join-Path $InstallDir ".venv") }
    if (-not (Test-Path $pyExe)) { Err_ "venv 创建失败" }
    & $pyExe -m pip install --quiet --upgrade pip
    & $pyExe -m pip install --quiet playwright websockets
    if ($LASTEXITCODE -ne 0) { Err_ "pip install playwright 失败（网络？）：手动跑 $pyExe -m pip install playwright" }
    & $pyExe -m pip install --quiet -e $InstallDir
    if ($LASTEXITCODE -ne 0) { Warn "ghosthand 包装进 venv 失败；doctor 会报 No module named ghosthand" }
    Ok "依赖就绪（playwright + ghosthand 本体）"
}

# 3) 垫片
Info "放垫片：$BinDir\ghosthand.cmd"
New-Item -ItemType Directory -Path $BinDir -Force | Out-Null
$shim = "@`"$pyExe`" -m ghosthand %*"
Set-Content -Path (Join-Path $BinDir "ghosthand.cmd") -Value $shim -Encoding ascii
if (($env:PATH -split ';') -notcontains $BinDir) {
    Warn "$BinDir 不在当前 PATH——新开终端即可；或手动把 PATH 加上它"
} else {
    Ok "$BinDir 已在 PATH，任意位置敲 ghosthand 即可用"
}

# 4) doctor
Info "自检（ghosthand doctor）……"
& (Join-Path $BinDir "ghosthand.cmd") doctor
$rc = $LASTEXITCODE
if ($rc -eq 0) {
    Ok "装好了。下一步：`ngosthand open https://example.com" -replace 'ng','g'
    Write-Host ""
    Write-Host "用法速查（v2 Agent 命令面）："
    Write-Host "  ghosthand open <url>            attach 已开浏览器(9222) + 导航 + @eN 快照"
    Write-Host "  ghosthand snapshot              重新出 @eN 快照"
    Write-Host "  ghosthand click @e3 / fill @e1 --value hi / drag @e2 --dx 134"
    Write-Host "  ghosthand eval `"window.x()`" / read / shot / close / doctor"
    Write-Host "  注意：PowerShell 里 @eN 要加引号（'@e1'），否则被当 splat"
} else {
    Warn "doctor 未全过——看上面哪项红。常见：CDP 9222 没浏览器（用 --remote-debugging-port=9222 起一个 Edge/Chrome）"
}
Write-Host "Done."