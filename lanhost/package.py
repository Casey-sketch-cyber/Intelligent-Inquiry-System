"""双机离线部署包；默认不打包客户配置，迁移包仅属于生成它的企业。"""
import argparse
import email.parser
import hashlib
import json
import shutil
import threading
import tomllib
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

from inquiry.runtime import ROOT, DATA_DIR, require_d_path
from lanhost import config

BUILD_LOCK = threading.Lock()
PYTHON_INSTALLER = "python.3.12.10.nupkg"
PYTHON_SHA256 = "0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8"
QQ_INSTALLER = "QQ_9.9.36_260924_x64_01.exe"

OFFICE_GUIDE = r"""天芯智能询价系统  /  双机版
首次安装请从办公电脑开始

准备两台 64 位 Windows 电脑，均有可写的 D 盘和 Microsoft Edge。
两台电脑接入同一可信局域网，使用专用网络。安装材料随包提供。
登录 QQ、搜索 IC交易网和使用 DeepSeek 需要联网及自己的账号。

第一步  在办公电脑安装
  1. 把整个压缩包解压到 D 盘的独立文件夹，不要在压缩包内直接运行。
  2. 双击「1_安装办公电脑.cmd」。等到工作台打开，安装程序会自动生成工作机包。
  3. 双击「2_打开工作机安装包目录.cmd」，把里面的「QQ工作机安装包-….zip」
     复制到另一台电脑的 D 盘。只复制这个 ZIP，保留办公电脑上的原文件。
     如果文件丢失，可在未配对的工作台展开「生成工作机安装包」，不勾选迁移，
     点击「生成 D 盘部署包」。安装包只供本企业的配对电脑使用。

第二步  在另一台电脑安装 QQ 工作机
  1. 解压新生成的工作机 ZIP，双击「1_安装QQ工作机.cmd」。
     如需自动解析报价和生成回复建议，按提示输入自己的 DeepSeek API 密钥。
     输入内容不显示，直接回车可跳过。请勿把密钥或连接文件发给他人。
  2. 工作机状态页打开后，运行「2_允许办公电脑连接.cmd」，确认 Windows 管理员提示。
  3. 登录桌面 QQ。未安装时可运行 D:\TianxinWorker\data\QQ-install.exe。
     将 QQ 程序和消息文件存储位置设在 D 盘。工作机页面点「打开 IC交易网登录」，
     在打开的专用浏览器里完成登录和验证。保持工作机桌面登录、解锁、唤醒。
  4. 点「打开连接文件夹」，把「办公电脑连接.json」安全复制回办公电脑的 D 盘。

第三步  连接并试运行
  1. 在办公端选择刚复制的 JSON，点「验证并连接」。确认显示工作机在线。
  2. 保持常规发送锁定，点「恢复自动执行」。先用一个型号、一个供应商试运行，
     确认能搜到结果。试运行只搜索，不发消息。
  3. 准备正式询价时，先暂停全部操作，等工作机空闲，点「开放常规实发」并确认，
     再点「恢复自动执行」。正式提交会真实联系供应商，请先核对型号、数量和话术。
  4. 需要读取报价时点「收集回复」。核对建议后手动确认跟进，也可在任务详情导出报表。

日常使用
  办公电脑双击 D:\TianxinOffice\Start.cmd，工作机双击 D:\TianxinWorker\Start.cmd。
  关闭网页不会停止服务。需要中止时请点顶部的全局停止按钮，等到显示已暂停。
  先核对 QQ 中待核实的消息，恢复自动执行后按需继续批次或回复。
  网络地址变化时，在工作机点「更新连接文件」，回办公端重新导入。端口变化时
  重新运行「2_允许办公电脑连接.cmd」。若工作机无法连接，先检查两台电脑是否
  同一专用网络、工作机状态页是否能打开，勿关闭防火墙或向公网开放端口。

后补模型密钥
  在工作机用记事本打开 D:\TianxinWorker\.env，在 DEEPSEEK_API_KEY= 后填入密钥。
  保存后等任务停止再重启工作机并登录 Windows。仅重新打开状态页不会重新加载配置。

安装中断可重新运行同一安装包，保留原目录。遇到已有不同版本的提示，请联系交付方。
如需排查，请提供错误画面并遮住私密内容。安装日志在对应安装目录的 data\logs 下。
"""

WORKER_GUIDE = r"""天芯智能询价系统  /  QQ 工作机
只在第二台 Windows 电脑安装。此包由配套办公电脑生成，请勿跨客户转发。

1. 解压到 D 盘，双击「1_安装QQ工作机.cmd」。如需报价解析和回复建议，
   按提示输入自己的 DeepSeek API 密钥。输入时不显示，直接回车可跳过。
2. 状态页打开后双击「2_允许办公电脑连接.cmd」，确认 Windows 管理员提示。
   两台电脑需处在同一可信的专用网络。不要关闭防火墙。
3. 登录桌面 QQ。需要安装时运行 D:\TianxinWorker\data\QQ-install.exe，
   将 QQ 及消息存储位置设在 D 盘。点击「打开 IC交易网登录」并完成登录。
4. 点「打开连接文件夹」，将「办公电脑连接.json」安全复制到配套办公电脑，
   在工作台点「验证并连接」。该文件含连接凭据，请勿外传。
5. 新安装默认暂停、实发锁定。先在办公端恢复自动执行并选择试运行。
   正式发送前，先暂停并等工作机空闲，再从办公端开放常规实发和恢复自动执行。

工作机需要保持桌面登录、解锁、唤醒。关闭页面不会停止服务。
重新打开状态页请双击 D:\TianxinWorker\Start.cmd。
补填模型密钥请编辑 D:\TianxinWorker\.env 的 DEEPSEEK_API_KEY，保存后重启工作机。
"""


def source_archive(path):
    files = [ROOT / name for name in ("main.py", "requirements.lock.txt", "settings.example.toml", ".env.example")]
    for folder in ("inquiry", "ui", "vmhost", "lanhost"):
        files.extend(p for p in (ROOT / folder).rglob("*") if p.is_file()
                     and p.suffix.lower() in (".py", ".js", ".css", ".html", ".ps1", ".cmd", ".vbs")
                     and "__pycache__" not in p.parts)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for file in files:
            archive.write(file, file.relative_to(ROOT).as_posix())


def copy_seed(dest):
    dest.mkdir()
    for name in (".env", "settings.toml"):
        if (ROOT / name).is_file():
            shutil.copy2(ROOT / name, dest / name)
    source = DATA_DIR / "inquiry.db"
    if source.is_file():
        from inquiry.db import snapshot
        snapshot(source, dest / "inquiry.db")
    settings = ROOT / "settings.toml"
    if settings.is_file():
        name = tomllib.loads(settings.read_text(encoding="utf-8")).get("inquiry", {}).get("card_image", "")
        if name:
            relative = Path(name)
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("名片需使用项目内的相对路径，迁移前请先调整设置")
            source = require_d_path(ROOT / relative)
            if source.is_file():
                (dest / relative).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, dest / relative)


def copy_materials(target):
    candidates = (ROOT / "offline", DATA_DIR / "lan/installers", DATA_DIR / "vm/setup")
    for name in (PYTHON_INSTALLER, QQ_INSTALLER):
        source = next((folder / name for folder in candidates if (folder / name).is_file()), None)
        if source is None:
            raise RuntimeError("缺少已核验的离线安装材料：" + name)
        if name == PYTHON_INSTALLER and hashlib.sha256(source.read_bytes()).hexdigest() != PYTHON_SHA256:
            raise ValueError("便携 Python 材料校验失败，未打包")
        shutil.copy2(source, target / name)
    wheel_dirs = [p / "wheels" for p in candidates if (p / "wheels").is_dir()]
    available = {}
    for folder in wheel_dirs:
        for wheel in folder.glob("*.whl"):
            with zipfile.ZipFile(wheel) as archive:
                meta = next(n for n in archive.namelist() if n.endswith(".dist-info/METADATA"))
                fields = email.parser.Parser().parsestr(archive.read(meta).decode("utf-8"))
                available[(fields["Name"].lower().replace("_", "-"), fields["Version"])] = wheel
    dest = target / "wheels"
    dest.mkdir()
    for line in (ROOT / "requirements.lock.txt").read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        name, version = line.split("==")
        source = available.get((name.lower().replace("_", "-"), version))
        if source is None:
            raise RuntimeError("缺少锁定版本的离线依赖：" + line)
        shutil.copy2(source, dest / source.name)


def build(role="worker", with_data=False):
    if role not in ("office", "worker") or with_data and role != "worker":
        raise ValueError("仅工作机包可包含本企业迁移数据")
    if not BUILD_LOCK.acquire(blocking=False):
        raise ValueError("已有部署包正在生成，请稍候")
    try:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        parent = require_d_path(DATA_DIR / "lan/packages")
        bundle = parent / (role + "-" + stamp)
        # 办公端把安装材料收进子目录，避免客户误点随包提供的 QQ 安装器。
        folder = bundle / "setup" if role == "office" else bundle
        folder.mkdir(parents=True)
        source_archive(folder / "application.zip")
        copy_materials(folder)
        shutil.copy2(ROOT / "lanhost/install.ps1", folder / "install.ps1")
        shutil.copy2(ROOT / "lanhost/install_helpers.ps1", folder / "install_helpers.ps1")
        shutil.copy2(ROOT / "lanhost/allow_connection.ps1", folder / "allow_connection.ps1")
        (folder / "role.json").write_text(json.dumps({"role": role, "private_migration": with_data}), encoding="utf-8")
        if role == "worker":
            office = config.controller()
            config.save_json(folder / "bootstrap.json", {"controller_id": office["controller_id"],
                                                         "office_device": office["office_device"]})
        if with_data:
            copy_seed(folder / "seed")
        title = "QQ工作机" if role == "worker" else "办公电脑"
        entry = '@echo off\r\ncd /d "%~dp0"\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"\r\nif errorlevel 1 pause\r\n'
        if role == "office":
            entry = entry.replace(r"%~dp0install.ps1", r"%~dp0setup\install.ps1")
            open_packages = ('@echo off\r\nif not exist "D:\\TianxinOffice\\data\\lan\\packages\\" '
                             '(echo Please finish office setup first. & pause & exit /b 1)\r\n'
                             'explorer.exe "D:\\TianxinOffice\\data\\lan\\packages"\r\n')
            (bundle / "2_打开工作机安装包目录.cmd").write_bytes(open_packages.encode("ascii"))
        (bundle / ("1_安装" + title + ".cmd")).write_bytes(entry.encode("ascii"))
        if role == "worker":
            rule = '@echo off\r\ncd /d "%~dp0"\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0allow_connection.ps1"\r\npause\r\n'
            (folder / "2_允许办公电脑连接.cmd").write_bytes(rule.encode("ascii"))
        guide = OFFICE_GUIDE if role == "office" else WORKER_GUIDE
        if with_data:
            guide = "此包可能含本企业历史及模型密钥，严禁外传。\n\n" + guide
        (bundle / "0_部署说明.txt").write_text(guide, encoding="utf-8-sig")
        manifest = {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in folder.rglob("*") if p.is_file()}
        config.save_json(folder / "manifest.json", manifest)
        name = title + "安装包" + ("-仅本企业迁移" if with_data else "") + "-" + stamp + ".zip"
        archive = parent / name
        temporary = archive.with_suffix(".partial")
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            for path in bundle.rglob("*"):
                if path.is_file():
                    z.write(path, path.relative_to(bundle).as_posix())
        temporary.rename(archive)
        return {"path": str(archive), "folder": str(bundle), "private_migration": with_data,
                "bytes": archive.stat().st_size}
    finally:
        BUILD_LOCK.release()


def build_repair(target):
    """小补丁只更新同一离线包的安装脚本，原应用/迁移资料和运行目录不改写。"""
    target = require_d_path(Path(target))
    manifest = config.read_json(target / "manifest.json")
    archive = target / "application.zip"
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != manifest.get("application.zip"):
        raise ValueError("原安装包应用校验不通过，未生成修复工具")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    parent = require_d_path(DATA_DIR / "lan/repairs")
    folder = parent / ("repair-" + stamp)
    tool = folder / "安装修复工具"
    tool.mkdir(parents=True)
    for name in ("install.ps1", "install_helpers.ps1", "apply-repair.ps1"):
        shutil.copy2(ROOT / "lanhost" / name, tool / name)
    materials = (ROOT / "offline", DATA_DIR / "lan/installers")
    python = next((p / PYTHON_INSTALLER for p in materials if (p / PYTHON_INSTALLER).is_file()), None)
    if python is None:
        raise ValueError("缺少便携 Python 运行包，请先准备官方离线材料")
    if hashlib.sha256(python.read_bytes()).hexdigest() != PYTHON_SHA256:
        raise ValueError("便携 Python 材料校验失败，未生成修复工具")
    shutil.copy2(python, tool / PYTHON_INSTALLER)
    config.save_json(tool / "repair.json", {"version": 1, "application_sha256": digest,
        "files": {name: hashlib.sha256((tool / name).read_bytes()).hexdigest()
                  for name in ("install.ps1", "install_helpers.ps1", PYTHON_INSTALLER)}})
    entry = '@echo off\r\ncd /d "%~dp0"\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0apply-repair.ps1"\r\npause\r\n'
    (tool / "修复并继续安装.cmd").write_bytes(entry.encode("ascii"))
    (tool / "使用说明.txt").write_text(
        "将本文件夹「安装修复工具」放进第二台电脑原来解压的工作机安装包目录，\n"
        "使「安装修复工具」与 application.zip、manifest.json 在同一层。\n"
        "进入「安装修复工具」，双击「修复并继续安装.cmd」。不要删除 D:\\TianxinWorker。\n"
        "工具先核对原安装包，备份旧安装脚本，再继续未完成安装；保留已有数据库、设置和配对。\n"
        "本次包含独立 Python，解压在 D 盘，不再运行系统 Python 安装器。无需卸载已有 Python。\n"
        "如仍失败，保留新错误画面和 D:\\TianxinWorker\\data\\logs 的安装日志。\n"
        "此工具不操作 QQ，也不解除真实发送限制。\n", encoding="utf-8-sig")
    path = parent / ("QQ工作机安装修复-" + stamp + ".zip")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for file in tool.iterdir():
            z.write(file, file.relative_to(folder).as_posix())
    return {"path": str(path), "folder": str(folder), "bytes": path.stat().st_size}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", choices=("office", "worker"), default="worker")
    parser.add_argument("--with-data", action="store_true")
    parser.add_argument("--repair-package", type=Path, help="为原解压安装包生成小修复工具")
    args = parser.parse_args()
    print(json.dumps(build_repair(args.repair_package) if args.repair_package else build(args.role, args.with_data), ensure_ascii=False))


if __name__ == "__main__":
    main()
