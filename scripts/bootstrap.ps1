#requires -Version 5.1
<#
一键准备 Windows 开发环境：创建 .venv、安装项目（可编辑）与依赖。

用法（在仓库根目录）：
    powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1
    powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1 -Dev   # 另装 PyInstaller
#>
param(
    [string]$Python = "python",
    [switch]$Dev
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Venv = Join-Path $Root ".venv"
$VenvPython = Join-Path $Venv "Scripts\python.exe"

if (-not (Test-Path -LiteralPath $VenvPython)) {
    Write-Host "创建虚拟环境：$Venv"
    & $Python -m venv $Venv
    if ($LASTEXITCODE -ne 0) { throw "创建虚拟环境失败（请确认已安装 Python 3.14+ 且在 PATH 中）" }
}

Push-Location $Root
try {
    & $VenvPython -m pip install --upgrade pip setuptools wheel
    & $VenvPython -m pip install -e .
    if ($Dev) {
        & $VenvPython -m pip install -e ".[dev]"
    }
    Write-Host ""
    Write-Host "完成。运行：$VenvPython -m nte_auction.agent.app"
    Write-Host "测试：$VenvPython -m unittest discover -s tests -v"
}
finally {
    Pop-Location
}
