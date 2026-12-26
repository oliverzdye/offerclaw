import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional


PROJECT_ROOT = Path(__file__).resolve().parent.parent
RUNTIME_DIR = PROJECT_ROOT / "data" / "runtime"
PID_FILE = RUNTIME_DIR / "boss_resident.pid"
STATE_FILE = RUNTIME_DIR / "boss_resident_state.json"
LOG_FILE = RUNTIME_DIR / "boss_resident.log"
DAEMON_SCRIPT = PROJECT_ROOT / "scripts" / "boss_resident_daemon.py"
LOGIN_SCRIPT = PROJECT_ROOT / "scripts" / "boss_prepare_login.py"
CURRENT_CHROME_SCRIPT = PROJECT_ROOT / "scripts" / "boss_prepare_current_chrome.py"
DEFAULT_SOURCE_CHROME_USER_DATA_DIR = str(Path.home() / "Library" / "Application Support" / "Google" / "Chrome")
DEFAULT_DEBUG_CHROME_USER_DATA_DIR = str(PROJECT_ROOT / "data" / "chrome_live_profile")


def ensure_runtime_dir() -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)


def read_pid() -> Optional[int]:
    try:
        return int(PID_FILE.read_text(encoding="utf-8").strip())
    except Exception:
        return None


def is_process_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def cleanup_pidfile_if_stale() -> None:
    pid = read_pid()
    if pid and not is_process_alive(pid):
        try:
            PID_FILE.unlink()
        except FileNotFoundError:
            pass


def read_state() -> dict:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def launch_login_window() -> None:
    subprocess.run([sys.executable, str(LOGIN_SCRIPT)], check=True, cwd=str(PROJECT_ROOT))


def prepare_current_chrome(args: argparse.Namespace) -> None:
    subprocess.run(
        [
            sys.executable,
            str(CURRENT_CHROME_SCRIPT),
            "--profile-directory",
            args.chrome_profile_directory,
            "--remote-debugging-port",
            str(args.remote_debugging_port),
            "--source-user-data-dir",
            args.source_chrome_user_data_dir,
            "--target-user-data-dir",
            args.chrome_user_data_dir,
        ],
        check=True,
        cwd=str(PROJECT_ROOT),
    )


def start_agent(args: argparse.Namespace) -> int:
    ensure_runtime_dir()
    cleanup_pidfile_if_stale()
    pid = read_pid()
    if pid and is_process_alive(pid):
        print(f"常驻代理已在运行，PID={pid}")
        return 0

    # Only start needs the automation dependencies. Stop/status must still work
    # when packages or the local config are unavailable.
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from scripts.boss_resident_daemon import load_config, unsupported_mode

    mode = unsupported_mode(load_config(args))
    if mode:
        print(mode)
        return 2

    if args.prepare_login:
        launch_login_window()
    if args.prepare_current_chrome:
        prepare_current_chrome(args)

    cmd = [
        sys.executable,
        str(DAEMON_SCRIPT),
        "--sleep-seconds",
        str(args.sleep_seconds),
        "--max-contacts-per-round",
        str(args.max_contacts_per_round),
        "--max-search-scrolls",
        str(args.max_search_scrolls),
        "--max-recommend-scrolls",
        str(args.max_recommend_scrolls),
        "--login-retry-seconds",
        str(args.login_retry_seconds),
        "--remote-debugging-port",
        str(args.remote_debugging_port),
    ]
    if args.use_user_chrome_profile or args.prepare_current_chrome:
        cmd.extend(
            [
                "--use-user-chrome-profile",
                "--chrome-user-data-dir",
                args.chrome_user_data_dir,
                "--chrome-profile-directory",
                args.chrome_profile_directory,
            ]
        )
    with open(LOG_FILE, "a", encoding="utf-8") as log_handle:
        process = subprocess.Popen(
            cmd,
            cwd=str(PROJECT_ROOT),
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    PID_FILE.write_text(str(process.pid), encoding="utf-8")
    print(f"常驻代理已启动，PID={process.pid}")
    print(f"日志文件: {LOG_FILE}")
    print(f"状态文件: {STATE_FILE}")
    return 0


def stop_agent(_args: argparse.Namespace) -> int:
    cleanup_pidfile_if_stale()
    pid = read_pid()
    if not pid:
        print("常驻代理未运行")
        return 0
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    deadline = time.time() + 10
    while time.time() < deadline:
        if not is_process_alive(pid):
            break
        time.sleep(0.5)
    if is_process_alive(pid):
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        deadline = time.time() + 3
        while time.time() < deadline:
            if not is_process_alive(pid):
                break
            time.sleep(0.2)
    try:
        PID_FILE.unlink()
    except FileNotFoundError:
        pass
    if is_process_alive(pid):
        print(f"已发送停止信号，但进程仍存在，PID={pid}")
        return 1
    print(f"已停止常驻代理，PID={pid}")
    return 0


def status_agent(_args: argparse.Namespace) -> int:
    cleanup_pidfile_if_stale()
    pid = read_pid()
    state = read_state()
    if pid and is_process_alive(pid):
        print(f"status=running pid={pid}")
    else:
        print("status=stopped")
    if state:
        print(json.dumps(state, ensure_ascii=False, indent=2))
    else:
        print("暂无状态文件")
    return 0


def tail_log(args: argparse.Namespace) -> int:
    if not LOG_FILE.exists():
        print("暂无日志文件")
        return 0
    lines = LOG_FILE.read_text(encoding="utf-8", errors="ignore").splitlines()
    for line in lines[-args.lines :]:
        print(line)
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="BOSS 常驻投递代理控制器")
    subparsers = parser.add_subparsers(dest="command", required=True)

    start = subparsers.add_parser("start", help="后台启动常驻代理")
    start.add_argument("--prepare-login", action="store_true", help="先拉起专用登录窗口")
    start.add_argument("--prepare-current-chrome", action="store_true", help="先将当前 Chrome 以调试模式重启，再直接复用它")
    start.add_argument("--use-user-chrome-profile", action="store_true", help="复用一个可调试的 Chrome 资料目录")
    start.add_argument("--source-chrome-user-data-dir", default=DEFAULT_SOURCE_CHROME_USER_DATA_DIR)
    start.add_argument("--chrome-user-data-dir", default=DEFAULT_DEBUG_CHROME_USER_DATA_DIR)
    start.add_argument("--chrome-profile-directory", default="Default")
    start.add_argument("--remote-debugging-port", type=int, default=9333)
    start.add_argument("--sleep-seconds", type=int, default=60)
    start.add_argument("--max-contacts-per-round", type=int, default=200)
    start.add_argument("--max-search-scrolls", type=int, default=24)
    start.add_argument("--max-recommend-scrolls", type=int, default=18)
    start.add_argument("--login-retry-seconds", type=int, default=30)
    start.set_defaults(func=start_agent)

    stop = subparsers.add_parser("stop", help="停止常驻代理")
    stop.set_defaults(func=stop_agent)

    status = subparsers.add_parser("status", help="查看常驻代理状态")
    status.set_defaults(func=status_agent)

    logs = subparsers.add_parser("logs", help="查看最近日志")
    logs.add_argument("--lines", type=int, default=80)
    logs.set_defaults(func=tail_log)

    return parser.parse_args()


def main() -> int:
    args = parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
