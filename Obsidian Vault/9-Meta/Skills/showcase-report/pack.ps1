# 重新编译 showcase.exe，放进 bin/，并打出给他人安装的 zip（只含 SKILL.md、references、bin）。
# 用法：powershell -File pack.ps1 [-Out <zip 路径>]
param([string]$Out)
$ErrorActionPreference = "Stop"
$skill = $PSScriptRoot
$env:CARGO_TARGET_DIR = Join-Path $env:LOCALAPPDATA "showcase-build"  # 编译产物不放进技能目录
Push-Location (Join-Path $skill "tool")
try {
    cargo test --release
    if ($LASTEXITCODE) { throw "单元测试失败" }
    cargo build --release
    if ($LASTEXITCODE) { throw "编译失败" }
} finally { Pop-Location }
New-Item -ItemType Directory -Force (Join-Path $skill "bin") | Out-Null
Copy-Item (Join-Path $env:CARGO_TARGET_DIR "release\showcase.exe") (Join-Path $skill "bin\showcase.exe") -Force
$version = (Select-String -Path (Join-Path $skill "SKILL.md") -Pattern '^version:\s*"?([^"]+)"?').Matches[0].Groups[1].Value
if (-not $Out) { $Out = Join-Path $skill "dist\showcase-report-$version.zip" }
$stage = Join-Path $env:TEMP "showcase-pack-$PID"
Remove-Item $stage -Recurse -Force -ErrorAction SilentlyContinue
$root = Join-Path $stage "showcase-report"
New-Item -ItemType Directory -Force $root | Out-Null
Copy-Item (Join-Path $skill "SKILL.md"), (Join-Path $skill "README.md") $root
Copy-Item (Join-Path $skill "references"), (Join-Path $skill "bin") $root -Recurse
New-Item -ItemType Directory -Force (Split-Path $Out) | Out-Null
Remove-Item $Out -Force -ErrorAction SilentlyContinue
Compress-Archive -Path $root -DestinationPath $Out
Remove-Item $stage -Recurse -Force
Write-Output $Out
