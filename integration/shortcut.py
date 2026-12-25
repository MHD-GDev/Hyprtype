#!/usr/bin/env python3
"""Lightweight push-to-talk key handling; deliberately avoids importing the UI."""
from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = Path(os.environ.get("XDG_RUNTIME_DIR", f"/tmp/hyprtype-dictation-{os.getuid()}"))
RUNTIME = BASE / "hyprtype-dictation" if "XDG_RUNTIME_DIR" in os.environ else BASE
PIDFILE = RUNTIME / "hyprtype.pid"
PRESSFILE = RUNTIME / "shortcut-press.token"
THRESHOLD = 0.20


def encode_press_token(started_ns: int, pid: int, mode: str) -> str:
    if mode not in {"record", "cancel"}:
        raise ValueError(f"Unsupported shortcut action: {mode}")
    return f"{started_ns}:{pid}:{mode}"


def decode_press_token(token: str) -> tuple[int, int, str]:
    started_ns, pid, mode = token.strip().split(":", 2)
    if mode not in {"record", "cancel"}:
        raise ValueError(f"Unsupported shortcut action: {mode}")
    return int(started_ns), int(pid), mode


def hold_is_valid(started_ns: int, now_ns: int | None = None) -> bool:
    now_ns = time.monotonic_ns() if now_ns is None else now_ns
    return now_ns >= started_ns and (now_ns - started_ns) >= int(THRESHOLD * 1_000_000_000)


def ensure_runtime() -> None:
    if "XDG_RUNTIME_DIR" in os.environ:
        base = Path(os.environ["XDG_RUNTIME_DIR"])
        base_info = base.lstat()
        if (not stat.S_ISDIR(base_info.st_mode) or base_info.st_uid != os.getuid()
                or base_info.st_mode & 0o077):
            raise RuntimeError("XDG_RUNTIME_DIR must be a private directory owned by the current user.")
    RUNTIME.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = RUNTIME.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise RuntimeError(f"Refusing to use an unsafe runtime directory: {RUNTIME}")
    if info.st_mode & 0o077:
        os.chmod(RUNTIME, 0o700)


def active_pid() -> int | None:
    try:
        pid = int(PIDFILE.read_text().strip())
        os.kill(pid, 0)
        command_line = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        expected_script = str((ROOT / "hyprtype-ui.py").resolve()).encode()
        if expected_script not in command_line:
            PIDFILE.unlink(missing_ok=True)
            return None
        return pid
    except (OSError, ValueError):
        PIDFILE.unlink(missing_ok=True)
        return None


def start_ui() -> None:
    ui_file = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "hyprtype" / "ui.json"
    mode = "--daemon"
    try:
        if json.loads(ui_file.read_text()).get("ui") == "qt":
            mode = "--qt"
    except (OSError, ValueError, AttributeError):
        pass
    with open(os.devnull, "wb") as sink:
        subprocess.Popen([sys.executable, str(ROOT / "hyprtype-ui.py"), mode],
                         stdin=subprocess.DEVNULL, stdout=sink, stderr=sink,
                         start_new_session=True, close_fds=True)


def toggle() -> int:
    """Start dictation on the first press and finish it on the next."""
    ensure_runtime()
    pid = active_pid()
    if pid is None:
        start_ui()
    else:
        os.kill(pid, signal.SIGUSR1)
    return 0


def press() -> int:
    ensure_runtime()
    mode = "cancel" if active_pid() is not None else "record"
    token = encode_press_token(time.monotonic_ns(), os.getpid(), mode)
    PRESSFILE.write_text(token)
    sink = open(os.devnull, "wb")
    try:
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--delayed", token],
                         stdin=subprocess.DEVNULL, stdout=sink,
                         stderr=sink, start_new_session=True, close_fds=True)
    finally:
        sink.close()
    return 0


def delayed(token: str) -> int:
    time.sleep(THRESHOLD)
    try:
        current = PRESSFILE.read_text().strip()
        _started, _pid, mode = decode_press_token(current)
        if current != token or mode != "record":
            return 0
    except (OSError, ValueError):
        return 0
    if active_pid() is None:
        start_ui()
    return 0


def release() -> int:
    try:
        ensure_runtime()
        token = PRESSFILE.read_text().strip()
        started_ns, _press_pid, mode = decode_press_token(token)
    except (OSError, ValueError):
        return 0
    if not hold_is_valid(started_ns):
        if PRESSFILE.exists() and PRESSFILE.read_text().strip() == token:
            PRESSFILE.unlink(missing_ok=True)
        return 0

    deadline = time.monotonic() + 6.0
    while time.monotonic() < deadline:
        pid = active_pid()
        if pid is not None:
            try:
                os.kill(pid, signal.SIGTERM if mode == "cancel" else signal.SIGUSR1)
            except ProcessLookupError:
                continue
            break
        if mode == "cancel":
            break
        time.sleep(0.025)

    if PRESSFILE.exists() and PRESSFILE.read_text().strip() == token:
        PRESSFILE.unlink(missing_ok=True)
    return 0


def main() -> int:
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action == "--toggle":
        return toggle()
    if action == "--press":
        return press()
    if action == "--release":
        return release()
    if action == "--delayed" and len(sys.argv) > 2:
        return delayed(sys.argv[2])
    print("Usage: shortcut.py --toggle|--press|--release", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
