"""T33 至 T35 双机工作机累积补丁。用 python -m tools.qq_launch_patch --build 打包。"""
import hashlib
import os
import sys
import time
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

WORKER = Path(r"D:\TianxinWorker")
# 最后一项为当前版本。按依赖顺序替换，拒绝覆盖其他版本或客户修改。
FILES = {
    "icnet.py": ("4ca8253f7e80fa91099175af6a61a8303a00b7f1187bb378e4ad987f3c1d0b81",
                 "155a0fa6ea04dc06fbf4363297482acb0da37f3dd5df4a41b3b8f0b97000ea4f"),
    "clipboard.py": ("09f26603c0a83c6ba50095b67ab9992d863e364792b688d7dc18b738f2726c74",
                     "a06f046091106289eec9a6c86bfee34139bf353ee45a72a8ae9673875b83f9c8",
                     "24e0992ae533a8a5cc17b19a4915e215252d48c093dcccf72deac325dfa6cb6c"),
    "qq.py": ("c5091006b197004fa3846c195fa66f033fa0b2b7cae22a7e7477f2637cd23e43",
              "4c9769f146980048da60bb56a7f5ea484d4e625610d7eb0c9e8e1dd9292fecec",
              "226749297e8e4c78d6677b0a57f663ef22a5b5db10544dcab5fa3d2656db61dd"),
    "runner.py": ("e8d2f5cee2b3cc188de8032259c1a5204ab346d4a530ddf5ef9d1a2fbbbfe1b9",
                  "685a4d8b72cae99e2dc9f3320416eb97c1340bf59062e44415aaf7ee452f274a",
                  "d26e15807b2861a909f584486b69e69c491a479b02fbd34d9feb63c87b0dc2fa"),
}
GUIDE = r"""天芯智能询价系统  /  QQ 工作机剪贴板兼容修复 T36
适用于 2026-12-14 双机版、12 月 20 日会话修复版及 T35 输入修复版。
只在登录 QQ 的电脑安装，已包含前两次修复。不要再运行旧补丁或重新安装。

1. 在办公端点「停止全部操作」，等待显示已暂停、工作机空闲。保持两端程序运行。
2. 在 QQ 工作机把整个压缩包解压到 D 盘单独的文件夹，不要解压进安装目录。
3. 双击「1_修复QQ输入.cmd」。等提示修复成功或已修复，再按任意键关闭。
   若提示工作机未启动，双击 D:\TianxinWorker\Start.cmd，确认已暂停后再运行修复。
   若版本不符或修复失败，请保持暂停，把提示拍照交给售后。不要重跑旧安装包。
4. 保持暂停。展开 QQ 主窗口，打开一个输入框为空的会话。若已有草稿，请保留原文，另选空会话。
   双击「2_检查输入框_不发送.cmd」，在 10 秒内切回 QQ 并单击空输入框，等待 15 秒再看检查窗口。
   这一步只检查焦点、输入框和剪贴板格式，不读取剪贴板正文、不输入、不发送。
   检查通过仅代表当时的输入框状态正常。未通过时请只提供检查窗口的提示，不用发聊天记录。
5. 检查通过后先核对实际已发送记录和待核实项。需要正式继续时，再从办公端点「恢复自动执行」，
   只对确认未发送的目标批次点一次「继续未完成部分」。请勿同时新建相同询价或批量恢复其他任务。
   若仍有报错，请保持暂停，提供最新一次的具体提示。

如果工作机剪贴板有特殊格式，普通单行询价可在核对收件人和空输入框后直接输入。
如果要发图片名片或多行文字，建议在继续之前先保存剪贴板里的重要内容，再在 QQ 工作机上
打开记事本，输入数字 1，只选中这个数字按 Ctrl+C。不要复制文件、截图或表格。
如提示「文字询价已发，名片未发送」，请核对该会话，不要重复发送询价文字。
「对方不支持 QQ 临时会话」需对方允许临时会话，和剪贴板无关。

修复只替换需要更新的程序文件，原件备份在 D:\TianxinWorker\data\qq-launch-backups。
补丁不会自动恢复、发送消息或重试历史任务。下一次启动询价时生效，无需重新配对或配置密钥。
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
    if hashlib.sha256(data).hexdigest() != FILES[name][-1]:
        raise RuntimeError("补丁文件校验失败，请重新获取完整补丁。")
    compile(data, name, "exec")
    return data


def build():
    from inquiry.runtime import ROOT, require_d_path
    content = {name: payload(ROOT / "inquiry", name) for name in FILES}
    target = require_d_path(ROOT / "dist" / "天芯双机版-QQ剪贴板兼容修复-T36.zip")
    target.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("0_请先阅读.txt", GUIDE.replace("\n", "\r\n").encode("utf-8-sig"))
        entry = ENTRY.replace("\n", "\r\n")
        z.writestr("1_修复QQ输入.cmd", entry)
        z.writestr("2_检查输入框_不发送.cmd", entry.replace("--apply", "--check"))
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


def paused_worker(call):
    state = call("api/status")
    if (state.get("manual_ready") is not True or state.get("manual") is not True
            or not state.get("service_pid") or any(state.get(k) is not False for k in
                                                   ("stopping", "committing", "trial_running", "running"))):
        raise RuntimeError("请先点「停止全部操作」，等工作机已暂停并空闲后再运行。")
    return state


def install(root, folder, call):
    from lanhost.reset_history import safe_path
    from ui.service import acquire_lock

    state = paused_worker(call)
    lock = acquire_lock(safe_path(root / "data/runner.lock", root))
    if lock is None:
        raise RuntimeError("工作机仍有任务在执行，请等工作机空闲后再运行。")
    with lock:
        # 持锁时工作机会把本工具识别为运行中，只复核暂停状态与服务身份。
        current = call("api/status")
        if (current.get("manual") is not True or current.get("service_pid") != state["service_pid"]
                or any(current.get(k) is not False for k in ("stopping", "committing", "trial_running"))):
            raise RuntimeError("工作机状态发生变化，请重新确认已暂停后再运行。")
        changes = {}
        for name, versions in FILES.items():
            target = safe_path(root / "inquiry" / name, root)
            data = payload(folder, name)
            original = target.read_bytes()
            digest = hashlib.sha256(original).hexdigest()
            if digest in versions[:-1]:
                changes[target] = (original, data)
            elif digest != versions[-1]:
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


def check_editor(root, call):
    """诊断只展示固定提示，不记录窗口名、正文、号码，不调用粘贴或发送。"""
    state = paused_worker(call)
    if any(hashlib.sha256((root / "inquiry" / name).read_bytes()).hexdigest() != versions[-1]
           for name, versions in FILES.items()):
        raise RuntimeError("请先运行「1_修复QQ输入.cmd」并确认修复成功。")
    from inquiry import clipboard, qq
    print("请在 10 秒内切回 QQ 主窗口，单击空的聊天输入框。请不要打字，等 15 秒再返回本窗口。", flush=True)
    time.sleep(10)
    if paused_worker(call)["service_pid"] != state["service_pid"]:
        raise RuntimeError("工作机服务已变化，请重新检查。")
    try:
        win = qq.passive_main_window()
        if win is None:
            return "未通过。请展开已登录的 QQ 主窗口，勿最小化。"
        name = qq.current_chat_name(win)
        if not name:
            return "未通过。请在 QQ 主窗口打开一个聊天会话。"
        qq._require_paste_target(win, name)
    except qq.DraftChanged as exc:
        return "未通过。" + str(exc)
    except Exception:
        return "未通过。暂时无法读取 QQ 控件，请检查 QQ 主窗口和弹窗。"
    try:
        if not clipboard.formats_supported():
            print("工作机剪贴板含特殊格式。普通单行文字可尝试直接输入。若需图片或多行文字，"
                  + clipboard.UnsupportedFormat.hint)
    except clipboard.ClipboardConflict as exc:
        return "未通过。" + str(exc)
    return None


def repair(check=False):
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
        if check:
            error = check_editor(ROOT, call)
            if error:
                raise RuntimeError(error)
            print("检查通过。QQ 位于前台，输入框为空且已获得焦点。本次没有粘贴或发送。")
            return
        backup = install(ROOT, folder, call)
    except (OSError, ValueError, KeyError) as exc:
        raise RuntimeError(r"请确认已完整解压、工作机程序正在运行且已暂停。可用 D:\TianxinWorker\Start.cmd 打开状态页。") from exc
    print(f"修复成功。原程序已备份至 {backup}" if backup else "当前版本已修复，无需重复更新。")
    print("请保持暂停，运行「2_检查输入框_不发送.cmd」。")


if __name__ == "__main__":
    if sys.argv[1:] == ["--build"]:
        print(build())
    elif sys.argv[1:] in (["--apply"], ["--check"]):
        try:
            repair(check=sys.argv[1] == "--check")
        except (RuntimeError, ImportError) as error:
            print("输入框检查" if sys.argv[1] == "--check" else "修复未完成。", error)
            sys.exit(1)
    else:
        sys.exit("请使用配套的修复入口。")
