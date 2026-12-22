"""双机累积更新。执行 python -m tools.auto_reply_patch --build 后，两台设备各运行一次。"""
import hashlib
import sys
import uuid
import zipfile
from datetime import datetime
from pathlib import Path


OFFICE = Path(r"D:\TianxinOffice")
WORKER = Path(r"D:\TianxinWorker")
ARCHIVE = "天芯双机版-自动回复建议-T38.zip"
# T33 客户包 application.zip 的原始文件摘要。T34 至 T37 的版本链在构建时一并写入。
BASE_HASHES = {
    "inquiry/analysis.py": "e9a759d66a1e77496c56b40f7bb13ec02bae7e54be0c9026b36b06f43fd09fef",
    "inquiry/llm.py": "ff6fb4a4e4c53c8c0c5438f0cf5af2016aafe415067853123059a52885e5a779",
    "inquiry/workbench.py": "5a94f49cf2b2b655a9a855b2c9fa12a23ec5cb871eb9db7dded52048b15e354b",
    "ui/static/app.js": "0c7dc27fe73219182af053769cf697c87beb10369d79a713b9907ff2aa8953eb",
    "ui/static/index.html": "144781580d1dbd2e028f52b3762785858c745c7eb72ab3f047972ae7f29b5f3f",
    "ui/static/workbench.js": "aef3a5f7333d3a9f610d9ac8c1424f536260cc5fcb36350dc3a22a09c17aa930",
}
VERSIONS = {}  # 构建时写入

GUIDE = r"""天芯双机版 T38  |  自动生成回复建议
适用于 T33 至 T37 双机版，含此前 QQ 修复。两台电脑各运行一次同一个补丁。
补丁不会修改原配置、配对、发送权限或历史数据，也不会发送 QQ 消息。

1. 先保存正在编辑的草稿。在办公电脑点「停止全部操作」，等工作机暂停并空闲。
   请保持工作机服务运行，更新期间勿恢复自动执行或生成新的安装包。
2. 把同一份 ZIP 在两台电脑上分别完整解压到 D 盘独立文件夹，不能解压进安装目录。
3. 先在 QQ 工作机，再在办公电脑，分别双击「1_更新自动回复建议.cmd」。
   两边都应显示对应设备和 T38 已安装。若失败，请保持暂停，提供提示给售后。
   请勿重装或重跑旧补丁。备份在各自安装目录的 data\T38-backups 下。
4. 保存工作机上其他工作，重启 QQ 工作机的 Windows，用原账户登录。仅重开网页不能加载新后台。
   若未自动启动，双击 D:\TianxinWorker\Start.cmd。重新登录 QQ 和 IC交易网。
5. 等办公端重新连接后按 Ctrl+F5 刷新工作台，或关闭旧页面并双击 D:\TianxinOffice\Start.cmd。
   在「查看会话 / 回复」查看自动建议。已收集的回复不需要重新询价或重复收集。
   需要获取新回复时，先核对未完成任务和发送记录，再恢复自动执行并点「收集回复」。

建议只供选择和编辑。核对收件人和回复内容后，由你手动点「发送到 QQ」才会提交。
"""

ENTRY = r"""@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
if /i not "%~d0"=="D:" goto badpath
set "target="
if exist "D:\TianxinWorker\data\worker.json" set "target=D:\TianxinWorker"
if exist "D:\TianxinOffice\data\lan\controller.json" (
  if defined target goto badrole
  set "target=D:\TianxinOffice"
)
if not defined target goto badrole
if not exist "%target%\.venv\Scripts\python.exe" goto badrole
if not exist "%~dp0update\repair.py" goto badpath
cd /d "%target%" || goto badrole
set "TEMP=%target%\.cache\tmp"
set "TMP=%TEMP%"
set "TMPDIR=%TEMP%"
set "PSModuleAnalysisCachePath=%target%\.cache\powershell\ModuleAnalysisCache"
".venv\Scripts\python.exe" -I -B -X utf8 "%~dp0update\repair.py" --apply
set "result=%errorlevel%"
pause
exit /b %result%
:badrole
echo 未能唯一识别已安装的双机版角色，请联系售后。
pause
exit /b 1
:badpath
echo 请完整解压到 D 盘独立文件夹后再运行。
pause
exit /b 1
"""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def check_source(name, data):
    if name.endswith(".py"):
        compile(data, name, "exec")
    else:
        data.decode("utf-8")


def build(output_dir=None):
    from inquiry.runtime import ROOT, require_d_path
    from tools import qq_launch_patch

    supported = {name: (value,) for name, value in BASE_HASHES.items()}
    for name, hashes in qq_launch_patch.FILES.items():
        path = qq_launch_patch.module_path(ROOT, name).relative_to(ROOT).as_posix()
        supported[path] = hashes
    payload, versions = {}, {}
    for name, hashes in supported.items():
        data = (ROOT / name).read_bytes()
        check_source(name, data)
        payload[name] = data
        versions[name] = (*hashes, digest(data))
    # 客户端无需仓库或旧补丁。版本清单内嵌在执行脚本里，安装时不从载荷推断可信摘要。
    source = Path(__file__).read_text(encoding="utf-8")
    source = source.replace("\nVERSIONS = {}", "\nVERSIONS = " + repr(versions), 1)
    compile(source, "repair.py", "exec")
    target = require_d_path((output_dir or ROOT / "dist") / ARCHIVE)
    target.parent.mkdir(exist_ok=True, parents=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("0_请先阅读.txt", GUIDE.replace("\n", "\r\n").encode("utf-8-sig"))
        z.writestr("1_更新自动回复建议.cmd", ENTRY.replace("\n", "\r\n"))
        z.writestr("update/repair.py", source)
        for name, data in payload.items():
            z.writestr("update/files/" + name, data)
    return target


def device_root():
    roots = [root for root, marker in ((OFFICE, "data/lan/controller.json"), (WORKER, "data/worker.json"))
             if (root / marker).is_file()]
    if len(roots) != 1:
        raise RuntimeError("无法唯一识别设备角色，未更新。")
    root = roots[0]
    if root.resolve() != root or root.drive.upper() != "D:" or (root / "data/vm_guest.json").exists():
        raise RuntimeError("安装目录或设备角色不符，未更新。")
    return root


def replace_file(target, data):
    tmp = target.with_name(target.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        tmp.write_bytes(data)
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)


def apply_files(root, folder):
    from lanhost.reset_history import safe_path

    changes = {}
    for name, versions in VERSIONS.items():
        source = safe_path(folder / "files" / name, folder)
        target = safe_path(root / name, root)
        data = source.read_bytes()
        if digest(data) != versions[-1]:
            raise RuntimeError(f"补丁文件 {name} 损坏，请重新获取完整 ZIP。")
        check_source(name, data)
        original = target.read_bytes()
        if digest(original) not in versions:
            raise RuntimeError(f"本机 {name} 版本不符，未覆盖。请联系售后。")
        if original != data:
            changes[name] = (target, original, data)
    if not changes:
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    backup = safe_path(root / "data/T38-backups" / stamp, root)
    backup.mkdir(parents=True)
    for name, (_, original, _) in changes.items():
        copy = backup / name
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(original)
        if copy.read_bytes() != original:
            raise RuntimeError("原件备份校验失败，未更新。")
    applied = []
    try:
        for target, original, data in changes.values():
            if target.read_bytes() != original:
                raise RuntimeError("原文件已变化。")
            replace_file(target, data)
            applied.append((target, original))
            if target.read_bytes() != data:
                raise RuntimeError("写入校验失败。")
    except BaseException as exc:
        restored = True
        for target, original in reversed(applied):
            try:
                replace_file(target, original)
                if target.read_bytes() != original:
                    restored = False
            except OSError:
                restored = False
        if not restored:
            raise RuntimeError(f"未能完整还原，请保持暂停并联系售后。原件位于 {backup}") from exc
        raise RuntimeError("更新失败，原文件已保留。请保持暂停并联系售后。") from exc
    return backup


def install(root, folder, call=None):
    from lanhost.reset_history import safe_path
    from ui.service import acquire_lock

    if not VERSIONS:
        raise RuntimeError("缺少版本清单，请使用完整更新包。")
    if root == WORKER:
        if call is None:
            raise RuntimeError("未连接工作机，未更新。")
        state = call("api/status")
        if (state.get("manual_ready") is not True or state.get("manual") is not True or not state.get("service_pid")
                or any(state.get(k) is not False for k in ("stopping", "committing", "trial_running", "running"))):
            raise RuntimeError("请先点「停止全部操作」，等工作机已暂停并空闲后再运行。")
    elif root != OFFICE:
        raise RuntimeError("安装目录不符。")
    lock = acquire_lock(safe_path(root / "data/runner.lock", root))
    if lock is None:
        raise RuntimeError("任务或其他更新正在执行，请稍后再试。")
    with lock:
        if root == WORKER:
            # 运行锁由本补丁持有，状态页会把本工具识别为占用。
            current = call("api/status")
            if (current.get("manual") is not True or current.get("service_pid") != state["service_pid"]
                    or any(current.get(k) is not False for k in ("stopping", "committing", "trial_running"))):
                raise RuntimeError("工作机状态已变化，请重新确认已暂停。")
        return apply_files(root, folder)


def repair():
    root = device_root()
    folder = Path(__file__).resolve().parent
    if (folder.drive.upper() != "D:" or folder.is_relative_to(root)
            or Path.cwd() != root or Path(sys.prefix).resolve() != root / ".venv"):
        raise RuntimeError("请解压到 D 盘安装目录外，并从配套的 CMD 入口运行。")
    sys.path.insert(0, str(root))
    from inquiry.runtime import ROOT
    from lanhost import config
    from lanhost.reset_history import worker_ui
    if ROOT != root:
        raise RuntimeError("安装路径不符。")
    if root == WORKER:
        _, _, call = worker_ui(root, config.worker_config(), allow_sending=True)
        role = "QQ 工作机"
    else:
        if not config.CONTROLLER.is_file():
            raise RuntimeError("未发现原办公端配对信息。")
        config.controller()
        call = None
        role = "办公电脑"
    backup = install(root, folder, call)
    print(f"{role} T38 已安装。", f"原件已备份到 {backup}" if backup else "已是最新版本，无需重复更新。")
    print("请确认两台电脑都已更新，重启工作机 Windows 并登录，办公电脑按 Ctrl+F5 刷新。")


if __name__ == "__main__":
    if sys.argv[1:] == ["--build"]:
        print(build())
    elif sys.argv[1:] == ["--apply"]:
        try:
            repair()
        except RuntimeError as error:
            sys.exit(f"更新未完成。{error}")
        except (OSError, ValueError, ImportError, SyntaxError, KeyError):
            sys.exit("更新未完成。请确认补丁完整、工作机已启动且已暂停。请勿重装，联系售后核对。")
    else:
        sys.exit("请使用配套的更新入口。")
