"""T33 已安装工作机的小补丁。用 python -m tools.qq_launch_patch --build 打包。"""
import hashlib
import os
import sys
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

WORKER = Path(r"D:\TianxinWorker")
# 仅接受已交付的 T33 文件与本次修复版本，拒绝覆盖其他版本或客户修改。
FILES = {
    "icnet.py": ("4ca8253f7e80fa91099175af6a61a8303a00b7f1187bb378e4ad987f3c1d0b81",
                 "155a0fa6ea04dc06fbf4363297482acb0da37f3dd5df4a41b3b8f0b97000ea4f"),
    "runner.py": ("e8d2f5cee2b3cc188de8032259c1a5204ab346d4a530ddf5ef9d1a2fbbbfe1b9",
                  "685a4d8b72cae99e2dc9f3320416eb97c1340bf59062e44415aaf7ee452f274a"),
}
GUIDE = r"""天芯智能询价系统  /  QQ 工作机会话修复
适用于 2026-12-14 双机客户版。只在登录 QQ 的工作机操作，不需要重新安装或配对。

1. 在办公端点「停止全部操作」，等待显示已暂停、工作机空闲。保持两端程序运行。
2. 在 QQ 工作机把整个压缩包解压到 D 盘单独的文件夹，不要解压进安装目录。
3. 双击「1_修复QQ会话.cmd」。等提示修复成功或已修复，再按任意键关闭。
   若提示工作机未启动，双击 D:\TianxinWorker\Start.cmd，确认已暂停后再运行修复。
   若版本不符或修复失败，请保持暂停，把提示拍照交给售后。不要重跑旧安装包。
4. 确认工作机桌面已解锁，QQ 已登录、主窗口展开，IC交易网已登录。
   等约 10 秒，在办公端「运行问题」查看最新自检。「自检通过，会话窗格未检查」可正常开始。
   若仍提示缺少 QQ 主窗口，先不要恢复。请拍下工作机 QQ 窗口和自检提示，遮住私人内容。

修复只替换两个程序文件，原件备份在 D:\TianxinWorker\data\qq-launch-backups。
不会自动恢复、发送消息或重试历史任务。无需重启，下一次启动询价时生效。
先核对 QQ 记录和「待核实」项，再决定是否恢复自动执行。已结束且确认未发的任务需要新建询价。
试运行只搜索。正式询价会真实发送，请核对内容和数量，避免重复联系。
"""
ENTRY = r"""@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
if /i not "%~d0"=="D:" (
  echo 请把整个补丁解压到 D 盘独立文件夹后运行。
  pause
  exit /b 1
)
if not exist "D:\TianxinWorker\.venv\Scripts\python.exe" (
  echo 请在已安装天芯双机版的 QQ 工作机上运行本补丁。
  pause
  exit /b 1
)
cd /d "D:\TianxinWorker" || exit /b 1
set "TEMP=D:\TianxinWorker\.cache\tmp"
set "TMP=%TEMP%"
set "TMPDIR=%TEMP%"
".venv\Scripts\python.exe" -I -B -X utf8 "%~dp0update\repair.py" --apply
set "result=%errorlevel%"
pause
exit /b %result%
"""


def payload(folder, name):
    data = (folder / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != FILES[name][1]:
        raise RuntimeError("补丁文件校验失败，请重新获取完整补丁。")
    compile(data, name, "exec")
    return data


def build():
    from inquiry.runtime import ROOT, require_d_path
    content = {name: payload(ROOT / "inquiry", name) for name in FILES}
    target = require_d_path(ROOT / "dist" / "天芯双机版-QQ工作机会话修复-20261220.zip")
    target.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("0_请先阅读.txt", GUIDE.replace("\n", "\r\n").encode("utf-8-sig"))
        z.writestr("1_修复QQ会话.cmd", ENTRY.replace("\n", "\r\n"))
        z.write(__file__, "update/repair.py")
        for name, data in content.items():
            z.writestr("update/" + name, data)
    return target


def replace_file(path, data):
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_bytes(data)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def install(root, folder, call):
    from lanhost.reset_history import safe_path
    from ui.service import acquire_lock

    state = call("api/status")
    busy = ("stopping", "committing", "trial_running")
    if (state.get("manual_ready") is not True or state.get("manual") is not True
            or not state.get("service_pid") or any(state.get(k) is not False for k in (*busy, "running"))):
        raise RuntimeError("请先点「停止全部操作」，等工作机已暂停并空闲后再运行。")
    lock = acquire_lock(safe_path(root / "data/runner.lock", root))
    if lock is None:
        raise RuntimeError("工作机仍有任务在执行，请等工作机空闲后再运行。")
    with lock:
        # 持锁时工作机会把本工具识别为运行中，只复核暂停状态与服务身份。
        current = call("api/status")
        if (current.get("manual") is not True or current.get("service_pid") != state["service_pid"]
                or any(current.get(k) is not False for k in busy)):
            raise RuntimeError("工作机状态发生变化，请重新确认已暂停后再运行。")
        changes = {}
        for name, (old, new) in FILES.items():
            target = safe_path(root / "inquiry" / name, root)
            data = payload(folder, name)
            original = target.read_bytes()
            digest = hashlib.sha256(original).hexdigest()
            if digest == old:
                changes[target] = (original, data)
            elif digest != new:
                raise RuntimeError(f"{name} 版本不符，未覆盖。请联系售后确认版本。")
        if not changes:
            return None

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        backup = safe_path(root / "data/qq-launch-backups" / stamp, root)
        backup.mkdir(parents=True)
        for path, (original, _) in changes.items():
            copy = backup / path.name
            copy.write_bytes(original)
            if copy.read_bytes() != original:
                raise RuntimeError("原程序备份校验失败，未更新。")
        applied = []
        try:
            for path, (original, data) in changes.items():
                if path.read_bytes() != original:
                    raise RuntimeError("原程序发生变化")
                replace_file(path, data)
                applied.append(path)
                if path.read_bytes() != data:
                    raise RuntimeError("写入校验失败")
        except BaseException as exc:
            for path in reversed(applied):
                try:
                    replace_file(path, changes[path][0])
                    if path.read_bytes() != changes[path][0]:
                        raise OSError()
                except OSError:
                    raise RuntimeError(f"未能还原，请保持暂停并联系售后。原件位于 {backup}") from exc
            raise RuntimeError("更新失败，原程序已保留。请保持暂停并联系售后。") from exc
        return backup


def repair():
    folder = Path(__file__).resolve().parent
    if folder.drive.upper() != "D:" or WORKER.resolve() != WORKER:
        raise RuntimeError("请在 QQ 工作机的 D 盘运行完整补丁。")
    os.chdir(WORKER)
    sys.path.insert(0, str(WORKER))
    from inquiry.runtime import ROOT
    from lanhost import config
    from lanhost.reset_history import worker_ui
    if ROOT != WORKER:
        raise RuntimeError("工作机目录不符，未更新。")
    try:
        _, _, call = worker_ui(ROOT, config.worker_config(), allow_sending=True)
        backup = install(ROOT, folder, call)
    except (OSError, ValueError, KeyError) as exc:
        raise RuntimeError(r"请确认已完整解压、工作机程序正在运行且已暂停。可用 D:\TianxinWorker\Start.cmd 打开状态页。") from exc
    print(f"修复成功。原程序已备份至 {backup}" if backup else "当前版本已修复，无需重复更新。")
    print("无需重启。请先展开 QQ 主窗口，核对自检和已发送记录，再手动恢复。")


if __name__ == "__main__":
    if sys.argv[1:] == ["--build"]:
        print(build())
    elif sys.argv[1:] == ["--apply"]:
        try:
            repair()
        except RuntimeError as error:
            print("修复未完成。", error)
            sys.exit(1)
    else:
        sys.exit("请使用配套的修复入口。")
