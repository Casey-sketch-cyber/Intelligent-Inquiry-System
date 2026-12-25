"""T39 工作机登录页热更新。用 python -B -m tools.worker_login_patch --build 构建。"""
import hashlib
import sys
import uuid
import zipfile
from pathlib import Path


WORKER = Path(r"D:\TianxinWorker")
OFFICE = Path(r"D:\TianxinOffice")
ARCHIVE = "天芯双机版-工作机登录提示-T39.zip"
PAGE = "lanhost/worker.html"
# T33 至 T38 安装包中的工作机页面相同。
ORIGINAL = "e78059cd5be853913e1f3c13405bdfecfd3d6899f0f6cbfa63a51eb0f6cc0812"
EXPECTED = ""  # 构建时填入新版页面的摘要

GUIDE = """天芯双机版 T39 工作机登录提示

1. 只在 QQ 工作机操作。完整解压到 D 盘独立文件夹，勿解压进安装目录。
2. 双击「1_更新工作机登录提示.cmd」。显示 T39 已安装后，回到 QQ 工作机页面按 Ctrl+F5 刷新。
3. 需要登录时，先点「暂停自动操作」，等显示「已暂停」后再点「打开 IC交易网登录」。

本补丁只更新 T33 至 T38 的工作机状态页，不需要重启、重装或重新配对。
更新不会停止或恢复任务，不修改网站登录、配置、权限和历史数据。
"""

ENTRY = r"""@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
set "root=D:\TianxinWorker"
if /i not "%~d0"=="D:" goto fail
if not exist "%~dp0update\repair.py" goto fail
if not exist "%root%\data\worker.json" goto fail
if not exist "%root%\.venv\Scripts\python.exe" goto fail
cd /d "%root%" || goto fail
set "TEMP=%root%\.cache\tmp"
set "TMP=%TEMP%"
set "TMPDIR=%TEMP%"
".venv\Scripts\python.exe" -I -B -X utf8 "%~dp0update\repair.py" --apply
set "result=%errorlevel%"
pause
exit /b %result%
:fail
echo 请在已安装的 QQ 工作机上将补丁完整解压到 D 盘独立目录后运行。
pause
exit /b 1
"""


def build(output_dir=None):
    root = Path(__file__).resolve().parents[1]
    target = ((output_dir or root / "dist") / ARCHIVE).resolve()
    if root.drive.upper() != "D:" or target.drive.upper() != "D:":
        raise RuntimeError("请在 D 盘构建补丁。")
    data = (root / PAGE).read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if not data or digest == ORIGINAL:
        raise RuntimeError("缺少新版工作机页面。")
    source = Path(__file__).read_text(encoding="utf-8").replace('EXPECTED = ""', f'EXPECTED = "{digest}"', 1)
    compile(source, "repair.py", "exec")
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as out:
        out.writestr("0_请先阅读.txt", GUIDE.replace("\n", "\r\n").encode("utf-8-sig"))
        out.writestr("1_更新工作机登录提示.cmd", ENTRY.replace("\n", "\r\n"))
        out.writestr("update/repair.py", source)
        out.writestr("update/worker.html", data)
    return target


def install(folder):
    if (WORKER.drive.upper() != "D:" or folder.drive.upper() != "D:" or folder.is_relative_to(WORKER)
            or folder.resolve() != folder or WORKER.resolve() != WORKER
            or not (WORKER / "data/worker.json").is_file() or (OFFICE / "data/lan/controller.json").exists()
            or (WORKER / "data/lan/controller.json").exists() or (WORKER / "data/vm_guest.json").exists()):
        raise RuntimeError("请仅在原 QQ 工作机安装，在 D 盘安装目录外完整解压。")
    target = WORKER / PAGE
    source = folder / "worker.html"
    backup = WORKER / "data/T39-backups" / uuid.uuid4().hex / "worker.html"
    if any(path.resolve() != path for path in (target, source, backup, WORKER / "data/worker.json")):
        raise RuntimeError("目录存在重定向，未更新。")
    data = source.read_bytes()
    if hashlib.sha256(data).hexdigest() != EXPECTED:
        raise RuntimeError("补丁不完整或已损坏，请重新获取补丁。")
    old = target.read_bytes()
    if old == data:
        return None
    if hashlib.sha256(old).hexdigest() != ORIGINAL:
        raise RuntimeError("现有页面版本不符，未覆盖。请联系售后。")

    # 只替换单个静态文件。在原目录校验临时文件后原子替换，不停止工作机服务。
    backup.parent.mkdir(parents=True)
    backup.write_bytes(old)
    tmp = target.with_suffix(f".{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(data)
        if backup.read_bytes() != old or tmp.read_bytes() != data or target.read_bytes() != old:
            raise RuntimeError("原件或补丁校验失败，未替换。")
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    return backup


if __name__ == "__main__":
    if sys.argv[1:] == ["--build"]:
        print(build())
    elif sys.argv[1:] == ["--apply"] and Path.cwd() == WORKER and Path(sys.prefix).resolve() == WORKER / ".venv":
        try:
            saved = install(Path(__file__).resolve().parent)
        except RuntimeError as exc:
            sys.exit(f"更新未完成。{exc}")
        except OSError:
            sys.exit("更新未完成。请检查补丁是否完整及原文件是否被占用，勿重装。")
        print("工作机 T39 已安装。", f"已备份至 {saved}" if saved else "无需重复更新。")
        print("请在 QQ 工作机页面按 Ctrl+F5 刷新，无需重启。")
    else:
        sys.exit("请使用配套的工作机更新入口。")
