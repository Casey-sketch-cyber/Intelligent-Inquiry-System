"""用 Windows PowerShell 5.1 和内存替身检查工作机连接规则，不访问真实网络或防火墙。"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from inquiry.runtime import ROOT, TEMP_DIR


SCRIPT = ROOT / "lanhost/allow_connection.ps1"
MOCKS = r"""
$ErrorActionPreference = 'Stop'
$PSModuleAutoLoadingPreference = 'None'
function Start-Process { throw 'No elevation in tests' }
function Set-Location { throw 'No installed worker in tests' }
$root = 'D:\TianxinWorker'
$launcher = "$root\.venv\Scripts\python.exe"
$portable = "$root\python-portable\3.12.10\python.exe"
$listeners = @(@{ LocalAddress = '0.0.0.0'; OwningProcess = 1234 })
$process = @{ ExecutablePath = $portable; CommandLine = ('"{0}" -B -m lanhost.worker --no-browser' -f $launcher) }
$rule = $null
$created = $updated = 0
function Get-NetTCPConnection($LocalPort, $State, $ErrorAction) {
    if ($LocalPort -ne 8783 -or $State -ne 'Listen') { throw 'Unexpected port query' }
    $script:listeners
}
function Get-CimInstance($ClassName, $Filter) {
    if ($ClassName -ne 'Win32_Process' -or $Filter -ne 'ProcessId=1234') { throw 'Unexpected process query' }
    $script:process
}
function Get-NetFirewallRule($Name, $ErrorAction) {
    if ($Name -ne 'TianxinQQWorker-8783') { throw 'Unexpected name' }
    if ($script:rule) { $script:rule }
}
function Get-NetFirewallApplicationFilter($AssociatedNetFirewallRule) {
    @{ Program = $AssociatedNetFirewallRule.Program }
}
function New-NetFirewallRule($Name,$DisplayName,$Direction,$Action,$Enabled,$Protocol,$LocalPort,$Program,$Profile,$RemoteAddress) {
    if ($script:rule) { throw 'Duplicate rule' }
    $script:rule = @{} + $PSBoundParameters
    $script:created++
}
function Set-NetFirewallRule($Name,$Direction,$Action,$Enabled,$Protocol,$LocalPort,$Program,$Profile,$RemoteAddress) {
    if (-not $script:rule) { throw 'Missing rule' }
    foreach ($key in $PSBoundParameters.Keys) { $script:rule[$key] = $PSBoundParameters[$key] }
    $script:updated++
}
function Assert-WorkerScope($expected) {
    if ($rule.Name -ne 'TianxinQQWorker-8783' -or $rule.Program -ne $expected -or
        $rule.Profile -ne 'Private' -or $rule.RemoteAddress -ne 'LocalSubnet' -or
        $rule.LocalPort -ne 8783 -or $rule.Protocol -ne 'TCP' -or $rule.Direction -ne 'Inbound' -or
        $rule.Action -ne 'Allow' -or $rule.Enabled -ne 'True') { throw 'Wrong program or scope' }
}
function Assert-WorkerRefusal($reason, $port = 8783) {
    $before = $created + $updated
    try { Set-TianxinWorkerConnectionRule $root $port }
    catch {
        if ($_.Exception.Message -notlike "*$reason*" -or $created + $updated -ne $before) { throw }
        return
    }
    throw 'Expected rejection'
}
. $args[0]
"""


class WorkerConnectionRuleTests(unittest.TestCase):
    def run_mock(self, body):
        with tempfile.TemporaryDirectory(dir=TEMP_DIR, prefix="rule-") as directory:
            script = Path(directory) / "test.ps1"
            script.write_text(MOCKS + body + "\n'PASS'\n", encoding="utf-8-sig")
            shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            result = subprocess.run(
                [str(shell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                 str(script), str(SCRIPT)], cwd=directory, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=30,
                env=dict(os.environ, PSModuleAnalysisCachePath=str(Path(directory) / "ModuleAnalysisCache")),
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("PASS", result.stdout)

    def test_actual_listener_image_and_repeat(self):
        self.run_mock(r"""
Set-TianxinWorkerConnectionRule $root 8783
Assert-WorkerScope $portable
Set-TianxinWorkerConnectionRule $root 8783
Assert-WorkerScope $portable
if ($created -ne 1) { throw 'Expected a single rule' }
""")

    def test_corrects_legacy_launcher_rule_with_same_scope(self):
        self.run_mock(r"""
$process.ExecutablePath = $launcher
$process.CommandLine = "$launcher -B -m lanhost.worker"
Set-TianxinWorkerConnectionRule $root 8783
Assert-WorkerScope $launcher
$process.ExecutablePath = $portable
Set-TianxinWorkerConnectionRule $root 8783
Assert-WorkerScope $portable
if ($created -ne 1 -or $updated -ne 1) { throw 'Expected update in place' }
""")

    def test_missing_ambiguous_or_wrong_listener_is_rejected(self):
        self.run_mock(r"""
Assert-WorkerRefusal '端口无效' 8777
Assert-WorkerRefusal '端口无效' 8798
$listeners = @()
Assert-WorkerRefusal '唯一监听进程'
$listeners = @(@{ LocalAddress = '127.0.0.1'; OwningProcess = 1234 })
Assert-WorkerRefusal '唯一监听进程'
$listeners += @{ LocalAddress = '0.0.0.0'; OwningProcess = 5678 }
Assert-WorkerRefusal '唯一监听进程'
""")

    def test_foreign_program_and_wrong_entry_are_rejected(self):
        self.run_mock(r"""
$process.ExecutablePath = 'D:\other\python.exe'
Assert-WorkerRefusal '监听进程与'
$process.ExecutablePath = $portable
foreach ($argument in @('-m lanhost.worker_old', '-m lanhost.controller', 'other.py -m lanhost.worker')) {
    $process.CommandLine = "$launcher -B $argument"
    Assert-WorkerRefusal '监听进程与'
}
""")

    def test_unrelated_rule_is_preserved(self):
        self.run_mock(r"""
Set-TianxinWorkerConnectionRule $root 8783
$rule.Program = 'D:\other\python.exe'
Assert-WorkerRefusal '其他程序'
$rule.DisplayName = 'Other'
Assert-WorkerRefusal '同名的其他'
""")
