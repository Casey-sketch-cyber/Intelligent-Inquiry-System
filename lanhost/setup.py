"""安装脚本调用的设备配对步骤；不会执行 QQ、格式化磁盘或写入登录态。"""
import argparse
import getpass
import os
import sys
from pathlib import Path
from lanhost import config


def check_runtime(role):
    """提前加载与启动阶段相同的模块，不启动工作台或触碰正式业务库。"""
    from inquiry import browser
    if not any(path.is_file() for path in browser.EDGE_CANDIDATES):
        raise RuntimeError("请先在系统默认位置安装 Microsoft Edge，再继续安装")
    if role == "office":
        from lanhost import controller  # noqa: F401
        return
    from lanhost import executor, worker  # noqa: F401
    from ui import server  # noqa: F401
    from inquiry import db
    if not db._has_wal_fix(db.sqlite3.sqlite_version_info):
        raise RuntimeError("工作机 SQLite 依赖不符合要求，请使用完整安装包重新安装")
    print("工作机依赖已核验，SQLite", db.sqlite3.sqlite_version)


def offer_model_key(root):
    """只在新工作机的交互式安装中询问，密钥不经过命令行、日志或配对文件。"""
    from dotenv import set_key
    target = root / ".env"
    if (not sys.stdin.isatty() or os.environ.get("DEEPSEEK_API_KEY")
            or target.read_bytes() != (root / ".env.example").read_bytes()):
        return
    print("自动解析报价和生成回复建议需要你自己的 DeepSeek API 密钥。")
    key = getpass.getpass("输入密钥后按回车（输入时不显示），暂不配置请直接按回车 > ").strip()
    if key:
        if not key.isascii() or not key.isprintable() or " " in key:
            print("密钥格式异常，未保存。可稍后在工作机配置。")
            return
        set_key(target, "DEEPSEEK_API_KEY", key)
        print("密钥已保存到本台工作机。")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=("office", "worker", "verify-worker"))
    parser.add_argument("--bootstrap", type=Path)
    parser.add_argument("--first-install", action="store_true")
    args = parser.parse_args()
    if args.first_install:
        check_runtime(args.role)
    if args.role == "office":
        config.controller()
        if args.first_install:
            from lanhost.package import build
            print("正在为这台办公电脑生成配套工作机安装包，请稍候。", flush=True)
            package = build("worker", with_data=False)
            print("将此 ZIP 复制到第二台电脑的 D 盘", package["path"])
    elif args.role == "verify-worker":
        config.worker_config()
    else:
        if not args.bootstrap:
            raise ValueError("缺少办公电脑部署资料")
        bootstrap = config.read_json(args.bootstrap)
        if args.first_install:
            offer_model_key(config.ROOT)
        config.prepare_worker(bootstrap)
    print("设备角色核验完成；保持禁止真实发送。")


if __name__ == "__main__":
    main()
