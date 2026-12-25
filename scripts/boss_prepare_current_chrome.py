import argparse
import os
import shutil
import subprocess
import time
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
CHROME_APP = "/Applications/Google Chrome.app"
BOSS_HOME = "https://www.zhipin.com/"
DEFAULT_SOURCE_USER_DATA_DIR = str(
    Path.home() / "Library" / "Application Support" / "Google" / "Chrome"
)
DEFAULT_TARGET_USER_DATA_DIR = str(PROJECT_ROOT / "data" / "chrome_live_profile")
RSYNC_EXCLUDES = [
    "*/Cache/*",
    "*/Code Cache/*",
    "*/GPUCache/*",
    "*/GrShaderCache/*",
    "*/DawnGraphiteCache/*",
    "*/Crashpad/*",
    "*/Service Worker/CacheStorage/*",
    "*/blob_storage/*",
]


def run_osascript(script: str) -> None:
    subprocess.run(["osascript", "-e", script], check=False)


def wait_for_chrome_exit(timeout_seconds: int = 20) -> None:
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        result = subprocess.run(
            ["pgrep", "-x", "Google Chrome"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            return
        time.sleep(0.5)


def sync_profile(source_dir: str, target_dir: str) -> None:
    target_path = Path(target_dir)
    target_path.mkdir(parents=True, exist_ok=True)
    cmd = ["rsync", "-a", "--delete"]
    for pattern in RSYNC_EXCLUDES:
        cmd.extend(["--exclude", pattern])
    cmd.extend([f"{source_dir.rstrip('/')}/", f"{target_dir.rstrip('/')}/"])
    subprocess.run(cmd, check=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="克隆当前 Chrome profile，并以调试模式拉起供 BOSS 常驻代理复用")
    parser.add_argument("--profile-directory", default="Default", help="Chrome profile 名称，如 Default / Profile 1")
    parser.add_argument("--remote-debugging-port", type=int, default=9333, help="Chrome 调试端口")
    parser.add_argument("--source-user-data-dir", default=DEFAULT_SOURCE_USER_DATA_DIR, help="当前 Chrome 主资料目录")
    parser.add_argument("--target-user-data-dir", default=DEFAULT_TARGET_USER_DATA_DIR, help="调试专用资料目录")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    source_dir = os.path.abspath(os.path.expanduser(args.source_user_data_dir))
    target_dir = os.path.abspath(os.path.expanduser(args.target_user_data_dir))

    print("正在关闭当前 Chrome，并同步主 profile 到调试专用目录...")
    run_osascript('tell application "Google Chrome" to quit')
    wait_for_chrome_exit()
    sync_profile(source_dir, target_dir)

    cmd = [
        "open",
        "-na",
        CHROME_APP,
        "--args",
        f"--user-data-dir={target_dir}",
        f"--profile-directory={args.profile_directory}",
        f"--remote-debugging-port={args.remote_debugging_port}",
        "--disable-session-crashed-bubble",
        "--disable-features=Translate,PrivacySandboxSettings4",
        "--lang=zh-CN",
        BOSS_HOME,
    ]
    subprocess.run(cmd, check=True)
    time.sleep(3)

    print(
        "已基于当前 Chrome profile 创建调试副本并重启浏览器。"
        "常驻代理会复用这个副本运行，尽量继承你刚才的登录态。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
