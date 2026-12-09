"""使用原便携版本目录生成带文件校验的离线修复包。"""
import argparse
import hashlib
import json
import re
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = r"""@echo off
setlocal
set "TEMP=%~dp0.cache\tmp"
set "TMP=%TEMP%"
set "PSModuleAnalysisCachePath=%TEMP%\ModuleAnalysisCache"
if not exist "%TEMP%" mkdir "%TEMP%"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -STA -ExecutionPolicy Bypass -File "%~dp0repair_portable.ps1" %*
set "result=%errorlevel%"
pause
exit /b %result%
"""
README = r"""天芯智能询价系统 · 单机便携版修复包

1. 在询价工作台点「安全停止」，等当前任务结束，再关闭工作台旧的黑色后台窗口。
2. 完整解压本压缩包，双击「修复单机版.cmd」。选择原来含「启动询价系统.bat」的系统目录。
3. 看到修复完成后，可先双击「QQ只读检查.cmd」，选择相同目录，按提示切换到 QQ「消息」页。
4. 检查通过后，用原来的「启动询价系统.bat」重新打开。点「试运行」可以先验证搜索，再决定是否正式询价。

修复只更新本包列明的程序文件。原设置、业务库、登录资料和运行环境会保留。
旧程序文件备份在原程序目录的 data\repair-backups 里。
若只读检查未通过，将原程序目录里的 data\qq-readiness-report.json 发给技术支持。
若提示修复失败，复制提示中的错误文字给技术支持。
"""


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def app_path(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if not re.fullmatch(r"(?:main\.py|(?:inquiry|ui)/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+\.(?:py|js|css|html))", name):
        raise ValueError(f"修复包不能更新此路径：{name}")
    return path


def build(output: Path, version: str, files: list[str], baselines: list[Path]) -> Path:
    if not re.fullmatch(r"[0-9a-f]{7,40}", version):
        raise ValueError("请输入新版本的 Git 提交编号")
    paths = [app_path(name) for name in files]
    if len(set(paths)) != len(paths) or not paths or not baselines:
        raise ValueError("请提供一组不重复的修复文件和至少一个原版本")
    manifest = {"schema": 1, "version": version, "files": {}, "baselines": {}}
    for path in paths:
        manifest["files"][str(path)] = digest(ROOT / path)
    for baseline in baselines:
        marker = json.loads((baseline / "portable.json").read_text(encoding="utf-8-sig"))
        original = marker.get("version", "")
        if marker.get("edition") != "single" or not re.fullmatch(r"[0-9a-f]{7,40}", original):
            raise ValueError(f"无法确认原单机便携版本：{baseline}")
        if original in manifest["baselines"] or original == version:
            raise ValueError(f"原版本编号重复或与修复版本相同：{original}")
        manifest["baselines"][original] = {
            str(path): digest(baseline / path) if (baseline / path).exists() else None
            for path in paths
        }
    if output.drive.upper() != "D:" or output.suffix.lower() != ".zip":
        raise ValueError("修复包必须写入 D 盘的 ZIP 文件")
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "x", compression=ZIP_DEFLATED) as zip_file:
        zip_file.writestr("修复单机版.cmd", LAUNCHER.replace("\n", "\r\n").encode("ascii"))
        diagnosis = LAUNCHER.replace('repair_portable.ps1" %*', 'repair_portable.ps1" -Diagnose %*')
        zip_file.writestr("QQ只读检查.cmd", diagnosis.replace("\n", "\r\n").encode("ascii"))
        zip_file.writestr("使用说明.txt", README.encode("utf-8-sig"))
        # Windows PowerShell 5.1 需要 BOM 才能识别脚本中的中文。
        script = Path(__file__).with_name("repair_portable.ps1").read_text(encoding="utf-8-sig")
        zip_file.writestr("repair_portable.ps1", script.encode("utf-8-sig"))
        zip_file.writestr("manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))
        for path in paths:
            zip_file.write(ROOT / path, f"files/{path}")
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--file", action="append", required=True)
    parser.add_argument("--baseline", action="append", type=Path, required=True)
    args = parser.parse_args()
    print(build(args.output.resolve(), args.version, args.file, args.baseline))


if __name__ == "__main__":
    main()
