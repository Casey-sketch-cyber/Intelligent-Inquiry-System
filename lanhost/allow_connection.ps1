$ErrorActionPreference = 'Stop'

function Set-TianxinWorkerConnectionRule([string]$Root, [int]$Port) {
    if ($Port -lt 8778 -or $Port -ge 8798) { throw '工作机端口无效，未更改连接规则。' }
    $listeners = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
    if ($listeners.Count -ne 1 -or $listeners[0].LocalAddress -ne '0.0.0.0' -or
        [int]$listeners[0].OwningProcess -le 0) {
        throw '无法确认工作机端口的唯一监听进程。请先打开工作机状态页，再重试。'
    }

    # 虚拟环境的启动器可能转交给便携 Python，连接规则要匹配实际监听进程。
    $ownerId = [int]$listeners[0].OwningProcess
    $worker = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId=$ownerId"
    $allowed = @("$Root\.venv\Scripts\python.exe", "$Root\python-portable\3.12.10\python.exe")
    $program = [string]$worker.ExecutablePath
    if ($allowed -inotcontains $program -or
        $worker.CommandLine -notmatch '^\s*(?:"[^"]+"|\S+)\s+(?:-B\s+)?-m\s+lanhost\.worker(?:\s+--no-browser)?\s*$') {
        throw '监听进程与已安装的 QQ 工作机不符，未更改连接规则。'
    }

    $name = "TianxinQQWorker-$Port"
    $title = 'Tianxin QQ worker - private LAN only'
    $scope = @{
        Name = $name; Direction = 'Inbound'; Action = 'Allow'; Enabled = 'True'
        Protocol = 'TCP'; LocalPort = $Port; Program = $program
        Profile = 'Private'; RemoteAddress = 'LocalSubnet'
    }
    $existing = @(Get-NetFirewallRule -Name $name -ErrorAction SilentlyContinue)
    if ($existing.Count -eq 0) {
        New-NetFirewallRule -DisplayName $title @scope | Out-Null
    } else {
        if ($existing.Count -ne 1 -or $existing[0].DisplayName -ne $title) {
            throw '存在同名的其他防火墙规则，未改动。'
        }
        $app = Get-NetFirewallApplicationFilter -AssociatedNetFirewallRule $existing[0]
        if ($allowed -inotcontains $app.Program) { throw '同名规则指向其他程序，未改动。' }
        Set-NetFirewallRule @scope | Out-Null
    }
}

if ($MyInvocation.InvocationName -eq '.') { return }
$root = 'D:\TianxinWorker'
$env:TEMP = "$root\.cache\tmp"
$env:TMP = $env:TEMP
$env:PYTHONPYCACHEPREFIX = "$root\.cache\pycache"
$env:PSModuleAnalysisCachePath = "$root\.cache\powershell\ModuleAnalysisCache"
Set-Location -LiteralPath $root
& "$root\.venv\Scripts\python.exe" -B -m lanhost.setup verify-worker
if ($LASTEXITCODE -ne 0) { throw 'Worker device verification failed' }
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    $arguments = @('-NoProfile','-ExecutionPolicy','Bypass','-File',('"' + $PSCommandPath + '"'))
    $process = Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $arguments -WindowStyle Hidden -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw 'The connection rule was not confirmed or could not be created.' }
    Write-Output 'Private LAN connection permission configured.'
    exit 0
}
$state = Get-Content -LiteralPath "$root\data\lan\worker-ui.json" -Raw -Encoding UTF8 | ConvertFrom-Json
$port = [int]$state.port
Set-TianxinWorkerConnectionRule $root $port
Write-Output "Allowed TCP $port for this QQ worker on private local subnets. Windows Firewall remains enabled."
