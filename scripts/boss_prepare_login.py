import os
import subprocess
import time
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROFILE_DIR = PROJECT_ROOT / "data" / "boss_chrome_profile"
CHROME_APP = "/Applications/Google Chrome.app"
BOSS_HOME = "https://www.zhipin.com/"
DEBUG_PORT = "9333"


def main() -> int:
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)

    cmd = [
        "open",
        "-na",
        CHROME_APP,
        "--args",
        f"--user-data-dir={PROFILE_DIR}",
        "--profile-directory=Default",
        "--new-window",
        f"--remote-debugging-port={DEBUG_PORT}",
        "--disable-session-crashed-bubble",
        "--disable-features=Translate,PrivacySandboxSettings4",
        "--lang=zh-CN",
        BOSS_HOME,
    ]
    subprocess.run(cmd, check=True)

    # Give Chrome a moment to create the window before exiting.
    time.sleep(2)
    print(
        "已打开专用 BOSS 登录窗口（调试端口 9333）。"
        "请只在这个窗口里完成扫码登录，登录完成后再继续执行投递脚本。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
