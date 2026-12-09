[CmdletBinding()]
param(
    [string]$Root,
    [switch]$Diagnose,
    [ValidateRange(0, 60)][int]$WaitSeconds = 12,
    [switch]$NoOpenReport
)

$ErrorActionPreference = 'Stop'

function Assert-PlainPath([string]$Path) {
    # 避免把写入重定向到用户选择的目录之外。
    $current = $Path
    while ($current) {
        $item = Get-Item -LiteralPath $current -Force -ErrorAction SilentlyContinue
        if ($item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "不支持链接或重定向的目录：$current"
        }
        $current = Split-Path -LiteralPath $current
    }
}

function Get-PlainChild([string]$Base, [string]$Name) {
    $path = [IO.Path]::GetFullPath((Join-Path $Base $Name))
    if (-not $path.StartsWith($Base.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
        throw "不安全的文件路径：$Name"
    }
    Assert-PlainPath $path
    return $path
}

function Get-Digest([string]$Path) {
    if (Test-Path -LiteralPath $Path -PathType Leaf) {
        $algorithm = [Security.Cryptography.SHA256]::Create()
        $inputFile = [IO.File]::OpenRead($Path)
        try {
            return [BitConverter]::ToString($algorithm.ComputeHash($inputFile)).Replace('-', '').ToLowerInvariant()
        } finally {
            $inputFile.Dispose()
            $algorithm.Dispose()
        }
    }
    if (Test-Path -LiteralPath $Path) { throw "预期为文件：$Path" }
    return $null
}

function Lock-AppFile([string]$Path, [switch]$AllowBusy) {
    $handle = [IO.File]::Open($Path, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite,
        [IO.FileShare]::ReadWrite)
    try {
        $handle.Lock(0, 1)
        return $handle
    } catch [IO.IOException] {
        $handle.Dispose()
        if ($AllowBusy) { return }
        throw '旧询价程序仍在运行。请先在工作台安全停止，关闭旧后台窗口，再双击修复。'
    }
}

function Write-DiagnosticStatus([string]$ReportPath, [string]$Readiness, [string]$Version, [bool]$WaitingForQQ = $false) {
    $status = [ordered]@{
        schema_version = 1
        readiness = $Readiness
        portable_version = $Version
        startup_wait_marker_present = $WaitingForQQ
    }
    $tempPath = $ReportPath + '.' + [Guid]::NewGuid().ToString('N') + '.tmp'
    try {
        [IO.File]::WriteAllText($tempPath, ($status | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
        if ([IO.File]::Exists($ReportPath)) {
            [IO.File]::Replace($tempPath, $ReportPath, [NullString]::Value)
        } else {
            [IO.File]::Move($tempPath, $ReportPath)
        }
    } finally {
        [IO.File]::Delete($tempPath)
    }
}

function Show-DiagnosticReport([string]$ReportPath, [switch]$Open) {
    Write-Host "请发送这个文件：$ReportPath"
    if ($Open) {
        try {
            Start-Process -FilePath (Join-Path $env:SystemRoot 'explorer.exe') -ArgumentList ('/select,"{0}"' -f $ReportPath) -ErrorAction Stop
        } catch {
            Write-Host '可将上方完整路径复制到文件资源管理器中。'
        }
    }
}

function Select-AppFolder([string]$Candidate) {
    if ($Candidate) { return $Candidate }
    $parent = Split-Path -LiteralPath $PSScriptRoot
    if (Test-Path -LiteralPath (Join-Path $parent 'portable.json') -PathType Leaf) {
        return $parent
    }
    Add-Type -AssemblyName System.Windows.Forms
    $dialog = New-Object System.Windows.Forms.FolderBrowserDialog
    try {
        $dialog.Description = '请选择原来含「启动询价系统.bat」的文件夹'
        $dialog.SelectedPath = $parent
        $dialog.ShowNewFolderButton = $false
        if ($dialog.ShowDialog() -eq [Windows.Forms.DialogResult]::OK) {
            return $dialog.SelectedPath
        }
    } finally {
        $dialog.Dispose()
    }
}

function Install-Repair($Target, $MarkerPath, $Marker, $Manifest, $Updates) {
    $stamp = (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '-' + [Guid]::NewGuid().ToString('N').Substring(0, 8)
    $backup = Get-PlainChild $Target "data/repair-backups/$stamp"
    $originals = Join-Path $backup 'original'
    $staging = Join-Path $backup 'staging'
    New-Item -ItemType Directory -Path $originals, $staging -Force | Out-Null
    $files = @($Updates) + @([pscustomobject]@{ Name='portable.json'; Destination=$MarkerPath; HadOriginal=$true })
    foreach ($file in $files) {
        $file | Add-Member -NotePropertyName Backup -NotePropertyValue (Get-PlainChild $originals $file.Name)
        $file | Add-Member -NotePropertyName Staged -NotePropertyValue (Get-PlainChild $staging $file.Name)
        if ($file.HadOriginal) {
            New-Item -ItemType Directory -Path (Split-Path -LiteralPath $file.Backup) -Force | Out-Null
            Copy-Item -LiteralPath $file.Destination -Destination $file.Backup
        }
        New-Item -ItemType Directory -Path (Split-Path -LiteralPath $file.Staged) -Force | Out-Null
        if ($file.Name -ne 'portable.json') {
            Copy-Item -LiteralPath $file.Source -Destination $file.Staged
            if ((Get-Digest $file.Staged) -cne $file.Digest) {
                throw "准备更新时校验失败：$($file.Name)"
            }
        }
    }
    $Marker | Add-Member -NotePropertyName repaired_from -NotePropertyValue $Marker.version -Force
    $Marker.version = $Manifest.version
    [IO.File]::WriteAllText($files[-1].Staged, ($Marker | ConvertTo-Json -Depth 8), [Text.UTF8Encoding]::new($false))

    $applied = [Collections.Generic.List[object]]::new()
    try {
        foreach ($file in $files) {
            if ($file.HadOriginal) {
                [IO.File]::Replace($file.Staged, $file.Destination, [NullString]::Value)
            } else {
                [IO.File]::Move($file.Staged, $file.Destination)
            }
            $applied.Add($file)
        }
        foreach ($file in $Updates) {
            if ((Get-Digest $file.Destination) -cne $file.Digest) {
                throw "更新后校验失败：$($file.Name)"
            }
        }
    } catch {
        $failure = $_
        $restoreErrors = [Collections.Generic.List[string]]::new()
        for ($i = $applied.Count - 1; $i -ge 0; $i--) {
            $file = $applied[$i]
            try {
                if ($file.HadOriginal) {
                    Copy-Item -LiteralPath $file.Backup -Destination $file.Destination -Force
                } else {
                    Remove-Item -LiteralPath $file.Destination -Force
                }
            } catch {
                $restoreErrors.Add($file.Name)
            }
        }
        if ($restoreErrors.Count) {
            throw "修复未完成，部分程序文件需从备份还原：$backup。请联系技术支持。"
        }
        throw $failure
    }
    Write-Host "修复完成，版本 $($Manifest.version)。"
    Write-Host "原程序文件备份：$backup"
    Write-Host '原设置、业务记录、登录资料和运行环境已保留。请用原来入口重新打开系统。'
}

$locks = [Collections.Generic.List[IDisposable]]::new()
try {
    $selected = Select-AppFolder $Root
    if (-not $selected) {
        Write-Host '已取消。'
        return
    }
    $target = [IO.Path]::GetFullPath($selected).TrimEnd('\')
    if ($target -notmatch '^[A-Za-z]:\\.' -or -not (Test-Path -LiteralPath $target -PathType Container)) {
        throw '请选择本机上已解压的询价系统文件夹。'
    }
    Assert-PlainPath $target
    if ($Diagnose -and (Split-Path -Path $target -Leaf) -eq 'data') {
        $parent = Split-Path -LiteralPath $target
        if (Test-Path -LiteralPath (Get-PlainChild $parent 'portable.json') -PathType Leaf) {
            $target = $parent
        }
    }
    $markerPath = Get-PlainChild $target 'portable.json'
    $python = Get-PlainChild $target 'runtime/python.exe'
    $launcher = Get-PlainChild $target '启动询价系统.bat'
    if (@($markerPath, $python, $launcher).Where({ -not (Test-Path -LiteralPath $_ -PathType Leaf) }).Count) {
        throw '请选择含「启动询价系统.bat」和 runtime 文件夹的单机版目录。'
    }
    if (@('data/worker.json', 'data/vm_guest.json').Where({ Test-Path -LiteralPath (Get-PlainChild $target $_) }).Count) {
        throw '这个目录是双机工作机或虚拟机环境。'
    }
    $marker = Get-Content -LiteralPath $markerPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $manifest = Get-Content -LiteralPath (Get-PlainChild $PSScriptRoot 'manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($marker.app -ne '天芯智能询价系统' -or $marker.edition -ne 'single') {
        throw '此目录不是受支持的天芯单机便携版。'
    }
    if ($manifest.schema -ne 1 -or $manifest.version -cnotmatch '^[0-9a-f]{7,40}$' -or
        -not $manifest.files -or -not $manifest.baselines) {
        throw '修复包清单无效，请重新解压完整的修复包。'
    }
    $alreadyInstalled = $marker.version -ceq $manifest.version
    $baseline = $manifest.baselines.PSObject.Properties[$marker.version]
    if (-not $alreadyInstalled -and -not $baseline) {
        throw "当前单机版 $($marker.version) 与此次操作不匹配。请确认程序版本。"
    }
    $data = Get-PlainChild $target 'data'
    New-Item -ItemType Directory -Path $data -Force | Out-Null
    if ($Diagnose) {
        $diagnosticLock = Lock-AppFile (Get-PlainChild $data 'qq-readiness-report.lock') -AllowBusy
        if (-not $diagnosticLock) {
            throw 'QQ 只读检查已在运行，请回到先前的检查窗口。'
        }
        $locks.Add($diagnosticLock)
        $reportPath = Get-PlainChild $data 'qq-readiness-report.json'
        if (-not $alreadyInstalled) {
            Write-DiagnosticStatus $reportPath 'repair_required' $marker.version
            Write-Host '当前目录仍是原版。请先运行「修复单机版」，再做 QQ 只读检查。'
            Show-DiagnosticReport $reportPath -Open:(-not $NoOpenReport)
            exit 2
        }
        $runnerLock = Lock-AppFile (Get-PlainChild $data 'runner.lock') -AllowBusy
        if (-not $runnerLock) {
            $waitingForQQ = Test-Path -LiteralPath (Get-PlainChild $data 'qq-startup-wait.txt') -PathType Leaf
            Write-DiagnosticStatus $reportPath 'runner_busy' $marker.version $waitingForQQ
            Write-Host '有任务正在运行，已保存当前状态。要检查 QQ 控件，请先在工作台点「安全停止」，任务结束后重新运行本检查。'
            Show-DiagnosticReport $reportPath
            exit 2
        }
        $locks.Add($runnerLock)
        Write-DiagnosticStatus $reportPath 'diagnostic_incomplete' $marker.version
        Write-Host "报告位置：$reportPath"
    } else {
        foreach ($lockName in @('ui_server.lock', 'runner.lock')) {
            $locks.Add((Lock-AppFile (Get-PlainChild $data $lockName)))
        }
    }
    $updates = foreach ($record in $manifest.files.PSObject.Properties) {
        $name = $record.Name
        if ($name -cnotmatch '^(?:main\.py|(?:inquiry|ui)/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.(?:py|js|css|html))$' -or
            $record.Value -cnotmatch '^[0-9a-f]{64}$') {
            throw '修复包列出了不允许更新的文件。'
        }
        $destination = Get-PlainChild $target $name
        $source = Get-PlainChild $PSScriptRoot "files/$name"
        if ((Get-Digest $source) -cne $record.Value) {
            throw "修复文件校验不通过：$name"
        }
        $oldHash = Get-Digest $destination
        if ($alreadyInstalled) {
            if ($oldHash -cne $record.Value) { throw "已标记更新，但程序文件不同：$name" }
            continue
        }
        $original = $baseline.Value.PSObject.Properties[$name]
        if (-not $original -or ($oldHash -cne $original.Value -and $oldHash -cne $record.Value)) {
            throw "原程序文件版本不匹配：$name。请保留原文件并联系技术支持。"
        }
        [pscustomobject]@{
            Name = $name
            Destination = $destination
            Source = $source
            Digest = $record.Value
            HadOriginal = $null -ne $oldHash
        }
    }
    if ($Diagnose) {
        if (-not $manifest.files.PSObject.Properties['inquiry/qq_diagnostics.py']) { throw '此次修复不包含诊断工具。' }
        Push-Location -LiteralPath $target
        try {
            $env:PYTHONHOME = $null
            $env:PYTHONPATH = $null
            $env:PYTHONNOUSERSITE = '1'
            $env:PYTHONIOENCODING = 'utf-8'
            & $python -B -m inquiry.qq_diagnostics --wait-seconds $WaitSeconds
            $result = $LASTEXITCODE
        } finally {
            Pop-Location
        }
        Show-DiagnosticReport $reportPath -Open:(-not $NoOpenReport)
        exit $result
    }
    if ($alreadyInstalled) {
        Write-Host "修复 $($manifest.version) 已安装，文件校验通过。"
    } else {
        if (-not @($updates).Count) { throw '修复包为空。' }
        Install-Repair $target $markerPath $marker $manifest $updates
    }
} catch {
    Write-Host "操作未完成：$($_.Exception.Message)" -ForegroundColor Red
    if ($reportPath -and (Test-Path -LiteralPath $reportPath -PathType Leaf)) {
        Show-DiagnosticReport $reportPath
    }
    exit 1
} finally {
    foreach ($handle in $locks) { $handle.Dispose() }
}
