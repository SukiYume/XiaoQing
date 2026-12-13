<#
.SYNOPSIS
    在 Windows 上启动、看护或停止 XiaoQing 与本机 NapCat。

    1. 每份部署只运行一个监控器，由按仓库路径命名的互斥量保证。
    2. 监控器定期查看 Bot 和 NapCat：不在运行就启动，Bot 反复退出时逐次拉长重启间隔。
       两者都经 run_process_with_rotating_logs.py 启动，输出写进 logs/ 下会轮转的日志。
    3. -Stop 停止这份部署的监控器、Bot 和 NapCat。

    进程按命令行里的绝对路径识别，只处理这份仓库的。NapCat 账号和 MKL 设置取自 config/config.json。
    监控器和 Bot 的进程号写在 logs/xiaoqing-*.pid.json。
#>

[CmdletBinding()]
param(
    # NapCat 启动程序，默认在仓库旁边的 NapCat.Shell 目录里
    [string]$NapCatPath = "",
    # 只看护 Bot，NapCat 由别处启动
    [switch]$DisableNapCat,
    # 停止监控器、Bot 和 NapCat
    [switch]$Stop,
    # 停服时脚本以管理员身份重新运行自己会带上它，避免反复提升
    [switch]$ElevationAttempted
)

$ErrorActionPreference = "Stop"

$CheckSeconds        = 10    # 每隔多久查看一次
$FirstRestartSeconds = 10    # Bot 退出后等多久再启动；连续退出时每次加倍
$MaxRestartSeconds   = 300
$StableSeconds       = 300   # 稳定运行这么久以后，重启间隔从头算
$MaxLogBytes         = 10MB
$LogBackupCount      = 5

$BotRoot    = Split-Path -Parent $PSScriptRoot
$Monitor    = Join-Path $PSScriptRoot "run-bot-monitor.ps1"
$Launcher   = Join-Path $PSScriptRoot "run_process_with_rotating_logs.py"
$MainScript = Join-Path $BotRoot "main.py"
$ConfigFile = Join-Path $BotRoot "config\config.json"
$Logs       = Join-Path $BotRoot "logs"
$BotPidFile     = Join-Path $Logs "xiaoqing-bot.pid.json"
$MonitorPidFile = Join-Path $Logs "xiaoqing-monitor.pid.json"
if (-not $NapCatPath) {
    $NapCatPath = Join-Path (Split-Path -Parent $BotRoot) "NapCat.Shell\NapCatWinBootMain.exe"
}
$NapCatName      = Split-Path -Leaf $NapCatPath
$PythonNames     = "python.exe", "pythonw.exe"
$PowerShellNames = "powershell.exe", "pwsh.exe"

# 命令行里同时含有这几个路径的进程；本进程不算
function Find-Process {
    param([string[]]$Names, [string[]]$Paths)

    foreach ($process in Get-CimInstance Win32_Process) {
        if ($process.ProcessId -eq $PID -or $Names -notcontains $process.Name) { continue }
        $missing = @($Paths | Where-Object {
            "$($process.CommandLine)".IndexOf($_, [StringComparison]::OrdinalIgnoreCase) -lt 0
        })
        if ($missing.Count -eq 0) { $process }
    }
}

function Write-PidFile {
    param([string]$Path, [int]$ProcessId)

    @{ process_id = $ProcessId } | ConvertTo-Json -Compress | Set-Content -LiteralPath $Path -Encoding ASCII
}

# 经日志启动器在后台运行一条命令，返回启动器进程
function Start-Logged {
    param([string[]]$Command, [string]$Directory, [string]$LogName)

    $arguments = @(
        $Launcher,
        "--stdout-log", (Join-Path $Logs "$LogName-monitor.log"),
        "--stderr-log", (Join-Path $Logs "$LogName-monitor-error.log"),
        "--max-bytes", $MaxLogBytes,
        "--backup-count", $LogBackupCount,
        "--cwd", $Directory,
        "--"
    ) + $Command
    $quoted = ($arguments | ForEach-Object { "`"$_`"" }) -join " "
    Start-Process python -ArgumentList $quoted -WorkingDirectory $Directory -WindowStyle Hidden -PassThru
}

# ---------- 停服 ----------

function Stop-Tree {
    param([int]$ProcessId)

    cmd.exe /c "taskkill /PID $ProcessId /T /F >nul 2>&1"
    if ($LASTEXITCODE -ne 0 -and (Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)) {
        throw "无法停止进程 $ProcessId"
    }
}

# 监控器或 Bot 由管理员启动时，普通权限读不到它的命令行，认不出来也停不掉
function Test-NeedsElevation {
    foreach ($file in $BotPidFile, $MonitorPidFile) {
        if (-not (Test-Path -LiteralPath $file)) { continue }
        $id      = (Get-Content -LiteralPath $file -Raw | ConvertFrom-Json).process_id
        $process = Get-CimInstance Win32_Process -Filter "ProcessId = $id"
        if ($process -and -not $process.CommandLine) { return $true }
    }
    return $false
}

function Stop-Service {
    param([Threading.Mutex]$Mutex, [bool]$Owned)

    # 先停监控器，免得它又把 Bot 拉起来；拿到互斥量以后，新的监控器也启动不了
    Find-Process $PowerShellNames @($Monitor) |
        Where-Object { $_.CommandLine -notmatch '\s-Stop(\s|$)' } |
        ForEach-Object { Stop-Tree $_.ProcessId }
    if (-not $Owned) {
        try {
            if (-not $Mutex.WaitOne(30000)) { throw "监控器没有在 30 秒内停止" }
        } catch [Threading.AbandonedMutexException] {
            # 持有者被结束，互斥量已经归本进程
        }
    }
    Find-Process $PythonNames @($MainScript) | ForEach-Object { Stop-Tree $_.ProcessId }
    Find-Process $PythonNames @($Launcher, $NapCatPath) | ForEach-Object { Stop-Tree $_.ProcessId }
    Find-Process @($NapCatName) @($NapCatPath) | ForEach-Object { Stop-Tree $_.ProcessId }
    Remove-Item -LiteralPath $BotPidFile, $MonitorPidFile -Force -ErrorAction SilentlyContinue
}

# ---------- 看护 ----------

# 同名进程读不到命令行时当作在运行：重复登录同一个账号比少启动一次更糟
function Test-NapCatRunning {
    $running = Get-CimInstance Win32_Process -Filter "Name = '$NapCatName'"
    return [bool]($running | Where-Object {
        -not $_.CommandLine -or
        $_.CommandLine.IndexOf($NapCatPath, [StringComparison]::OrdinalIgnoreCase) -ge 0
    })
}

function Watch-Service {
    param($Config)

    $adapters = @($Config.channels.PSObject.Properties.Value | Where-Object { $_.type -eq "onebot" })
    $accounts = @($adapters | Where-Object { $_.napcat_account } | ForEach-Object { $_.napcat_account })
    if ($accounts.Count -gt 1) { throw "只能有一个通道设置 napcat_account" }
    $watchNapCat = -not $DisableNapCat -and $adapters.Count -gt 0
    if ($watchNapCat -and -not (Test-Path -LiteralPath $NapCatPath)) {
        throw "找不到 NapCat：$NapCatPath（由别处启动时加 -DisableNapCat）"
    }
    if ($Config.mkl_threading_layer) { $env:MKL_THREADING_LAYER = $Config.mkl_threading_layer }

    $restartSeconds = $FirstRestartSeconds
    $startedAt      = $null
    while ($true) {
        if ($watchNapCat -and -not (Test-NapCatRunning)) {
            [void](Start-Logged (@($NapCatPath) + $accounts) (Split-Path -Parent $NapCatPath) "napcat")
        }
        if (Find-Process $PythonNames @($Launcher, $MainScript)) {
            if (-not $startedAt) { $startedAt = Get-Date }
            if (((Get-Date) - $startedAt).TotalSeconds -ge $StableSeconds) {
                $restartSeconds = $FirstRestartSeconds
            }
        } else {
            if ($startedAt) {
                Start-Sleep -Seconds $restartSeconds
                $restartSeconds = [Math]::Min(2 * $restartSeconds, $MaxRestartSeconds)
            }
            $bot = Start-Logged @("python", $MainScript) $BotRoot "bot"
            Write-PidFile $BotPidFile $bot.Id
            $startedAt = Get-Date
        }
        Start-Sleep -Seconds $CheckSeconds
    }
}

# ---------- 入口 ----------

if ($Stop -and -not $ElevationAttempted -and (Test-NeedsElevation)) {
    # 弹出一次 UAC；提升后的进程重新按命令行识别，再停止
    $arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Monitor`" -Stop -ElevationAttempted -NapCatPath `"$NapCatPath`""
    $elevated  = Start-Process powershell.exe -ArgumentList $arguments -Verb RunAs -WindowStyle Hidden -Wait -PassThru
    exit $elevated.ExitCode
}

$owned = $false
$name  = "Global\XiaoQing." + ($BotRoot.ToLowerInvariant() -replace '[\\:]', '_')
$mutex = New-Object Threading.Mutex($true, $name, [ref]$owned)
if ($Stop) {
    Stop-Service $mutex $owned
    Write-Output "XiaoQing monitor, Bot, and NapCat have stopped."
} elseif ($owned) {
    New-Item -ItemType Directory -Force -Path $Logs | Out-Null
    Write-PidFile $MonitorPidFile $PID
    # Windows PowerShell 默认按系统编码读文件，这里要写明 UTF-8
    Watch-Service (Get-Content -LiteralPath $ConfigFile -Raw -Encoding UTF8 | ConvertFrom-Json)
}
