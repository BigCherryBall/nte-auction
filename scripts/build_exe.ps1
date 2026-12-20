#requires -Version 5.1
<#
.SYNOPSIS
    构建「妮夏宝贝」Windows 独立 exe（PyInstaller onefile / windowed / UAC admin）。

.DESCRIPTION
    在项目根目录调用 PyInstaller 读取 packaging\nte_auction.spec：
      * 交付产物：dist\妮夏宝贝.exe（单文件、无控制台、manifest requireAdministrator）
      * 内置：nte_auction 资源与 vendor 模板（227 张）、rapidocr 模型/配置、
        PySide6 / onnxruntime / cv2 / numpy / Pillow 等运行库
    构建前自检打包输入；构建后默认做 PE x64 / GUI 子系统 / UAC manifest / 版本信息 /
    onefile 归档清单校验。加 -SelfTest 时再把 exe 复制到全新临时目录、从另一个空 cwd
    运行 --self-test，核对冻结态资源/OCR/离屏窗口、运行目录与 data/ 落点。
    正式 exe 带 UAC manifest，自测时会按系统 UAC 策略提权（可能弹确认框）。
    本机未装 PyInstaller 时会尝试 pip install "pyinstaller>=6.0"（只动构建环境，
    不改 pyproject.toml 的运行依赖）；推荐直接用项目 .venv。

    注意：PyInstaller 只能在 Windows 上构建（不能从 Linux 交叉编译），且产物是
    Windows x64。构建日志写到 build\pyinstaller-build.log。

.PARAMETER Python
    构建用 python.exe；默认 .venv\Scripts\python.exe，不存在时用 PATH 里的 python。

.PARAMETER SkipInstall
    缺少 PyInstaller 时不自动安装，直接报错。

.PARAMETER SkipVerify
    跳过构建后的静态校验（不推荐）。

.PARAMETER SelfTest
    构建后运行冻结态 --self-test（复制 exe 到临时目录 + 干净 cwd，核对 JSON 与 data/）。
    无交互环境（无法确认 UAC）请改用 -Probe -SelfTest。

.PARAMETER Probe
    构建非提权探针到 build\probe-dist\妮夏宝贝-probe.exe（同源码、同 spec，仅不带
    UAC manifest），供自动化验证；不是交付物。

.PARAMETER NoClean
    不向 PyInstaller 传 --clean（默认清缓存；遇到残留缓存导致的问题请去掉本开关重跑）。

.EXAMPLE
    pwsh -File scripts\build_exe.ps1
    pwsh -File scripts\build_exe.ps1 -SelfTest
    pwsh -File scripts\build_exe.ps1 -Probe -SelfTest
#>
[CmdletBinding()]
param(
    [string]$Python = "",
    [switch]$SkipInstall,
    [switch]$SkipVerify,
    [switch]$SelfTest,
    [switch]$Probe,
    [switch]$NoClean
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
# 让 Python 子进程的 stdout/stderr 也用 UTF-8，和上面的控制台编码一致。
$env:PYTHONIOENCODING = "utf-8"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $ProjectRoot

function Write-Step([string]$Text) {
    Write-Host ""
    Write-Host "==> $Text" -ForegroundColor Cyan
}

function Fail([string]$Text) {
    Write-Host ""
    Write-Host "错误：$Text" -ForegroundColor Red
    exit 1
}

function Invoke-PythonCaptured {
    # Windows PowerShell 5.1 在 $ErrorActionPreference='Stop' 时会把原生命令的 stderr
    # 经 *> / 2>&1 重定向视为 NativeCommandError；这里用 Start-Process 分别收
    # stdout/stderr 再合并成 UTF-8 日志，避免 PyInstaller 的 INFO 日志中断脚本。
    param(
        [Parameter(Mandatory = $true)][string]$PythonExe,
        [Parameter(Mandatory = $true)][string[]]$Arguments,
        [Parameter(Mandatory = $true)][string]$LogFile
    )
    $stdoutLog = "$LogFile.stdout.tmp"
    $stderrLog = "$LogFile.stderr.tmp"
    $quoted = @()
    foreach ($item in $Arguments) {
        if ($item -match '\s') {
            $quoted += ('"' + ($item -replace '"', '\"') + '"')
        }
        else {
            $quoted += $item
        }
    }
    $argLine = ($quoted -join ' ')
    $oldIoEncoding = $env:PYTHONIOENCODING
    $env:PYTHONIOENCODING = 'utf-8'
    try {
        $process = Start-Process -FilePath $PythonExe -ArgumentList $argLine -NoNewWindow -PassThru -Wait `
            -RedirectStandardOutput $stdoutLog -RedirectStandardError $stderrLog
        $exitCode = $process.ExitCode
    }
    finally {
        if ($null -eq $oldIoEncoding) {
            Remove-Item Env:\PYTHONIOENCODING -ErrorAction SilentlyContinue
        }
        else {
            $env:PYTHONIOENCODING = $oldIoEncoding
        }
    }
    $chunks = @()
    if (Test-Path -LiteralPath $stdoutLog) {
        $chunks += [System.IO.File]::ReadAllText($stdoutLog, [System.Text.Encoding]::UTF8)
    }
    if (Test-Path -LiteralPath $stderrLog) {
        $chunks += [System.IO.File]::ReadAllText($stderrLog, [System.Text.Encoding]::UTF8)
    }
    [System.IO.File]::WriteAllText($LogFile, ($chunks -join [Environment]::NewLine), [System.Text.UTF8Encoding]::new($false))
    Remove-Item -LiteralPath $stdoutLog, $stderrLog -ErrorAction SilentlyContinue
    return $exitCode
}

Write-Host "项目目录：$ProjectRoot"

if ([System.Environment]::OSVersion.Platform -ne [System.PlatformID]::Win32NT) {
    Fail "只能在 Windows 上构建（PyInstaller 不能交叉编译）。"
}

# ---- 1) 选择并检查构建用 Python ------------------------------------------------
if (-not $Python) {
    $venvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $venvPython) {
        $Python = $venvPython
    }
    else {
        $pythonCommand = Get-Command python -ErrorAction SilentlyContinue
        if ($null -eq $pythonCommand) {
            Fail "找不到 Python：请用 -Python 指定构建用的 python.exe（建议先在项目里创建 .venv）。"
        }
        $Python = $pythonCommand.Source
    }
}
if (-not (Test-Path -LiteralPath $Python)) {
    Fail "Python 解释器不存在：$Python"
}
$Python = (Resolve-Path -LiteralPath $Python).Path
Write-Host "构建用 Python：$Python"

& $Python -c "import sys; sys.exit(0 if sys.version_info >= (3, 14) else 3)"
if ($LASTEXITCODE -ne 0) {
    Fail "需要 Python >= 3.14（见 pyproject.toml 的 requires-python）。"
}
& $Python -c "import struct, sys; sys.exit(0 if sys.platform == 'win32' and struct.calcsize('P') == 8 else 4)"
if ($LASTEXITCODE -ne 0) {
    Fail "需要 Windows x64 的 Python。"
}

# ---- 2) PyInstaller（只缺才装；不修改项目依赖声明）----------------------------
function Test-PyInstaller {
    & $Python -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('PyInstaller') else 1)"
    return ($LASTEXITCODE -eq 0)
}
if (-not (Test-PyInstaller)) {
    if ($SkipInstall) {
        Fail "当前环境未安装 PyInstaller，且指定了 -SkipInstall。请先执行：`"$Python`" -m pip install `"pyinstaller>=6.0`""
    }
    Write-Step "安装 PyInstaller（>=6.0，pyproject 的 dev 可选依赖）"
    & $Python -m pip install "pyinstaller>=6.0"
    if ($LASTEXITCODE -ne 0) {
        Fail "安装 PyInstaller 失败：请检查网络/镜像，或先手动安装后重试。"
    }
    if (-not (Test-PyInstaller)) {
        Fail "PyInstaller 安装后仍无法导入。"
    }
}
$pyInstallerVersion = (& $Python -m PyInstaller --version | Select-Object -Last 1)
Write-Host "PyInstaller：$pyInstallerVersion"

# ---- 3) 打包输入 / 构建环境自检 -----------------------------------------------
Write-Step "打包输入自检（资源、227 模板、rapidocr 模型/配置、依赖）"
& $Python packaging\build_manifest.py
if ($LASTEXITCODE -ne 0) {
    Fail "打包输入自检失败（详见上方输出）。"
}

# ---- 4) PyInstaller 构建 ------------------------------------------------------
$variant = if ($Probe) { "probe" } else { "release" }
if ($Probe) {
    $distPath = Join-Path $ProjectRoot "build\probe-dist"
    $workPath = Join-Path $ProjectRoot "build\probe-work"
    $logPath = Join-Path $ProjectRoot "build\probe-build.log"
    $exeName = "妮夏宝贝-probe.exe"
}
else {
    $distPath = Join-Path $ProjectRoot "dist"
    $workPath = Join-Path $ProjectRoot "build\pyinstaller"
    $logPath = Join-Path $ProjectRoot "build\pyinstaller-build.log"
    $exeName = "妮夏宝贝.exe"
}
$exePath = Join-Path $distPath $exeName

$pyiArgs = @("-m", "PyInstaller", "--noconfirm")
if (-not $NoClean) { $pyiArgs += "--clean" }
$pyiArgs += @("--distpath", $distPath, "--workpath", $workPath, "packaging\nte_auction.spec")

Write-Step "PyInstaller 构建（variant=$variant，日志：$logPath）"
$buildTimer = [System.Diagnostics.Stopwatch]::StartNew()
$env:NTE_PACKAGE_VARIANT = $variant
$buildExit = Invoke-PythonCaptured -PythonExe $Python -Arguments $pyiArgs -LogFile $logPath
Remove-Item Env:\NTE_PACKAGE_VARIANT -ErrorAction SilentlyContinue
$buildTimer.Stop()
if ($buildExit -ne 0) {
    Write-Host "PyInstaller 构建失败（exit=$buildExit），日志末尾：" -ForegroundColor Red
    if (Test-Path -LiteralPath $logPath) {
        Get-Content -LiteralPath $logPath -Tail 60 -Encoding UTF8
    }
    Fail "构建失败，完整日志：$logPath"
}
Get-Content -LiteralPath $logPath -Tail 5 -Encoding UTF8
Write-Host ("构建完成：{0:N1}s" -f $buildTimer.Elapsed.TotalSeconds)

if (-not (Test-Path -LiteralPath $exePath)) {
    Fail "PyInstaller 返回成功，但找不到产物：$exePath"
}
$exeInfo = Get-Item -LiteralPath $exePath
$sizeMb = [math]::Round($exeInfo.Length / 1MB, 1)
Write-Host ""
Write-Host "产物：$exePath（$sizeMb MB，$($exeInfo.Length) bytes）" -ForegroundColor Green

# ---- 5) 静态校验 + 可选冻结态自检 ---------------------------------------------
if ((-not $SkipVerify) -or $SelfTest) {
    $verifyArgs = @("packaging\verify_exe.py", $exePath)
    if ($Probe) { $verifyArgs += "--expect-non-admin" } else { $verifyArgs += "--expect-admin" }
    if ($SelfTest) { $verifyArgs += "--run-self-test" }
    if ($Probe) {
        Write-Step "静态校验 + 冻结态 --self-test（非提权探针；复制 exe 到临时目录、从干净 cwd 启动）"
    }
    else {
        Write-Step "静态校验 + 冻结态 --self-test（正式 exe 会按 UAC manifest 提权，可能弹 UAC 确认框）"
    }
    & $Python @verifyArgs
    if ($LASTEXITCODE -ne 0) {
        Fail "产物校验未通过（见上方 [FAIL] 项；完整日志：$logPath）。"
    }
}

Write-Host ""
Write-Host "全部完成。" -ForegroundColor Green
if ($Probe) {
    Write-Host "非提权探针：$exePath（仅自动化验证用，不是交付物）"
}
else {
    Write-Host "交付产物：$exePath"
    Write-Host "运行期数据：$distPath\data\（历史库 auction.sqlite3、日志、动作账本、自检报告）"
}
exit 0
