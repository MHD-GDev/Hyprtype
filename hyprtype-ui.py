#!/usr/bin/env python3
"""Hyprtype recording orb for Hyprland/Wayland."""
import os
import html
import signal
import shutil
import stat
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def secure_runtime_directory():
    """Create a private runtime directory, refusing unsafe pre-existing paths."""
    uid = os.getuid()
    xdg_runtime = os.environ.get("XDG_RUNTIME_DIR")
    if xdg_runtime:
        base = Path(xdg_runtime)
        try:
            base_info = base.lstat()
        except OSError as exc:
            raise RuntimeError(f"Invalid XDG_RUNTIME_DIR: {exc}") from exc
        if (not stat.S_ISDIR(base_info.st_mode) or base_info.st_uid != uid
                or base_info.st_mode & 0o077):
            raise RuntimeError("XDG_RUNTIME_DIR must be a private directory owned by the current user.")
        runtime = base / "hyprtype-dictation"
    else:
        # A per-user name avoids sharing a predictable directory in /tmp.
        runtime = Path("/tmp") / f"hyprtype-dictation-{uid}"

    try:
        runtime.mkdir(mode=0o700)
    except FileExistsError:
        pass
    info = runtime.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid:
        raise RuntimeError(f"Refusing to use an unsafe runtime directory: {runtime}")
    if info.st_mode & 0o077:
        os.chmod(runtime, 0o700)
    return runtime


RUNTIME = secure_runtime_directory()
PIDFILE = RUNTIME / 'hyprtype.pid'
WAV = RUNTIME / 'dictation.wav'
SETTINGS = ROOT / 'config' / 'settings.env'
CONFIG_HOME = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config'))
UI_FILE = CONFIG_HOME / 'hyprtype' / 'ui.json'


def selected_ui():
    try:
        import json
        value = json.loads(UI_FILE.read_text()).get('ui', 'normal')
        return value if value in ('normal', 'qt') else 'normal'
    except (OSError, ValueError, AttributeError):
        return 'normal'


def launch_selected_ui():
    mode = '--qt' if selected_ui() == 'qt' else '--daemon'
    command = [sys.executable, str(Path(__file__).resolve()), mode]
    with open(os.devnull, 'wb') as sink:
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=sink, stderr=sink, start_new_session=True, close_fds=True)


def load_settings():
    values = {'WHISPER_THREADS': '2', 'WHISPER_LANGUAGE': 'en', 'RECORD_RATE': '16000', 'RECORD_CHANNELS': '1', 'LIVE_PREVIEW': '1'}
    if SETTINGS.exists():
        for line in SETTINGS.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                key, value = line.split('=', 1)
                if key in values:
                    values[key] = value.strip().strip('"\'')
    return values


CFG = load_settings()
from integration.dependencies import MODEL, WHISPER, VULKAN_WHISPER, ensure_dependencies, library_environment
from integration.microphone import normalize_recording
from integration.live_transcription import LiveTranscriber
from integration.ui_state import can_cancel, enter_action


def active_pid():
    try:
        pid = int(PIDFILE.read_text().strip())
        os.kill(pid, 0)
        # A stale PID can be reused by an unrelated process. Only signal a
        # process whose command line identifies this exact Hyprtype script.
        command_line = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        expected_script = str(Path(__file__).resolve()).encode()
        if expected_script not in command_line:
            PIDFILE.unlink(missing_ok=True)
            return None
        return pid
    except (OSError, ValueError):
        PIDFILE.unlink(missing_ok=True)
        return None


def toggle():
    from integration.shortcut import toggle as toggle_shortcut
    return toggle_shortcut()


def run_qt_fallback():
    """PySide6 orb rendered as a native Wayland layer-shell surface."""
    try:
        from PySide6 import QtCore, QtQml
        from PySide6.QtCore import Qt, QTimer, QObject, Signal, Slot
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQml import QQmlApplicationEngine
    except Exception as exc:
        print(f"Hyprtype Qt UI dependencies unavailable: {exc}", file=sys.stderr)
        return 1

    if not WHISPER.is_file() or not MODEL.is_file():
        print("Hyprtype cannot find its Whisper.cpp executable or model.", file=sys.stderr)
        return 1
    if os.environ.get("XDG_SESSION_TYPE") == "x11":
        print("hyprtype-qt requires a Wayland session for layer-shell positioning.", file=sys.stderr)
        return 1

    # The KDE integration turns the QML Window into a wlr-layer-shell surface.
    os.environ["QT_WAYLAND_SHELL_INTEGRATION"] = "layer-shell"
    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    app.setApplicationName("Hyprtype")

    class Bridge(QObject):
        status = Signal(str)
        begin_close = Signal()
        closed = Signal()
        live_text = Signal(str)
        preview_ready = Signal(bool)
        send_requested = Signal()
        retry_requested = Signal()
        cancel_requested = Signal()
        stop_animation = Signal()

    bridge = Bridge()
    state = {"finish": False, "cancel": False, "quit": False, "finished": False,
             "closing": False, "final_text": "", "typing_process": None,
             "retry_action": None, "normalized": False, "no_audio": False}
    focused_window = None
    try:
        import json
        active = subprocess.run(
            ["hyprctl", "-j", "activewindow"], capture_output=True,
            text=True, timeout=1, check=True
        )
        focused_window = json.loads(active.stdout or "{}").get("address") or None
    except (FileNotFoundError, subprocess.SubprocessError, ValueError):
        pass

    try:
        WAV.unlink(missing_ok=True)
        recorder = subprocess.Popen([
            "pw-record", "--rate", CFG["RECORD_RATE"], "--channels", CFG["RECORD_CHANNELS"],
            "--format", "s16", "--container", "wav", str(WAV)
        ], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        print("pw-record was not found. Install PipeWire.", file=sys.stderr)
        return 1

    PIDFILE.write_text(str(os.getpid()))
    try:
        subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "0"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        pass

    qml = r"""
import QtQuick
import QtQuick.Controls
import QtQuick.Window as QQW
import org.kde.layershell 1.0 as LayerShell

QQW.Window {
    id: root
    visible: true
    width: Screen.width
    height: liveLabel.text.length > 0 ? Math.max(208, previewPanel.height + 118) : 208
    color: "transparent"
    flags: Qt.FramelessWindowHint | Qt.Tool
    title: "Hyprtype"
    property int slideOffset: -216
    property bool closing: false
    property bool sendReady: false
    property bool retryReady: false
    property bool recording: true
    onRecordingChanged: if (!recording) { orb.scale = 1.0; orb.opacity = 1.0 }

    LayerShell.Window.layer: LayerShell.Window.LayerOverlay
    LayerShell.Window.anchors: LayerShell.Window.AnchorBottom
                               | LayerShell.Window.AnchorLeft
                               | LayerShell.Window.AnchorRight
    LayerShell.Window.exclusionZone: -1
    LayerShell.Window.keyboardInteractivity: (root.sendReady || root.retryReady)
        ? LayerShell.Window.KeyboardInteractivityExclusive
        : LayerShell.Window.KeyboardInteractivityNone
    LayerShell.Window.margins: ({ left: 0, top: 0, right: 0, bottom: 34 + slideOffset })
    LayerShell.Window.scope: "hyprtype-qt"

    Rectangle {
        id: previewPanel
        width: Math.min(900, parent.width - 40)
        height: liveLabel.implicitHeight + 16
        radius: 13
        anchors.horizontalCenter: parent.horizontalCenter
        y: 2
        color: "#19191b"
        border.width: 1
        border.color: "#414145"
        visible: liveLabel.text.length > 0

        Text {
            id: liveLabel
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            height: implicitHeight
            anchors.margins: 8
            text: ""
            textFormat: Text.RichText
            color: "#bdbdc4"
            font.family: "Meslo LG M"
            font.pixelSize: 13
            wrapMode: Text.WordWrap
            verticalAlignment: Text.AlignTop
            horizontalAlignment: Text.AlignHCenter
        }
    }

    Rectangle {
        id: orb
        width: 88
        height: 88
        radius: 44
        focus: root.sendReady || root.retryReady
        Keys.onReturnPressed: {
            if (root.sendReady) bridge.send_requested()
            else if (root.retryReady) bridge.retry_requested()
        }
        Keys.onEnterPressed: {
            if (root.sendReady) bridge.send_requested()
            else if (root.retryReady) bridge.retry_requested()
        }
        Keys.onEscapePressed: if (root.sendReady || root.retryReady) bridge.cancel_requested()
        anchors.horizontalCenter: parent.horizontalCenter
        y: liveLabel.text.length > 0 ? previewPanel.height + 10 : 108
        color: root.sendReady ? "#f0d477" : root.retryReady ? "#a9c8e8" : "#19191b"
        opacity: 0.92
        scale: 1.0
        border.width: 1
        border.color: "#414145"
        Text {
            id: statusLabel
            anchors.fill: parent
            anchors.margins: 5
            text: root.sendReady ? "SEND" : root.retryReady ? "RETRY" : "LISTENING"
            color: (root.sendReady || root.retryReady) ? "#19191b" : "#a5a5aa"
            font.family: "Meslo LG M"
            font.pixelSize: 10
            font.weight: Font.Black
            font.letterSpacing: 1
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
        }
    }

    SequentialAnimation {
        id: recordingPulse
        running: root.recording
        loops: Animation.Infinite
        NumberAnimation { target: orb; property: "scale"; to: 1.055; duration: 720; easing.type: Easing.InOutSine }
        NumberAnimation { target: orb; property: "scale"; to: 1.0; duration: 720; easing.type: Easing.InOutSine }
    }
    SequentialAnimation {
        id: recordingOpacity
        running: root.recording
        loops: Animation.Infinite
        NumberAnimation { target: orb; property: "opacity"; to: 1.0; duration: 720; easing.type: Easing.InOutSine }
        NumberAnimation { target: orb; property: "opacity"; to: 0.86; duration: 720; easing.type: Easing.InOutSine }
    }
    NumberAnimation {
        id: entrance
        target: root
        property: "slideOffset"
        from: -216
        to: 0
        duration: 320
        easing.type: Easing.OutCubic
    }
    NumberAnimation {
        id: exit
        target: root
        property: "slideOffset"
        from: 0
        to: -216
        duration: 260
        easing.type: Easing.InCubic
        onFinished: bridge.closed()
    }
    Connections {
        target: bridge
        function onStatus(value) {
            root.sendReady = value === "READY"
            root.retryReady = value === "RETRY"
            root.recording = value === "LISTENING"
            if (root.sendReady || root.retryReady) {
                statusLabel.text = root.sendReady ? "SEND" : "RETRY"
                orb.forceActiveFocus()
            } else {
                statusLabel.text = value
            }
        }
        function onLive_text(value) { liveLabel.text = value }
        function onPreview_ready(value) { root.sendReady = value }
        function onBegin_close() { exit.start() }
    }
    Component.onCompleted: entrance.start()
}
"""
    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("bridge", bridge)
    engine.loadData(qml.encode("utf-8"))
    if not engine.rootObjects():
        stop = recorder
        stop.send_signal(signal.SIGINT)
        stop.wait(timeout=2)
        PIDFILE.unlink(missing_ok=True)
        print("Hyprtype could not initialize the Qt Wayland layer surface.", file=sys.stderr)
        return 1
    window = engine.rootObjects()[0]

    def publish_live_text(value):
        words = value.split()
        if not words:
            return
        before = html.escape(" ".join(words[:-1]))
        current = html.escape(words[-1])
        markup = (before + " " if before else "") + (
            f'<span style="color:#f0d477;font-weight:700;">{current}</span>'
        )
        bridge.live_text.emit(markup)

    live_transcriber = None
    if WHISPER == VULKAN_WHISPER and CFG.get("LIVE_PREVIEW", "1").strip().lower() not in ("0", "false", "no", "off"):
        live_transcriber = LiveTranscriber(
            publish_live_text, WHISPER, MODEL,
            sample_rate=int(CFG["RECORD_RATE"]),
            channels=int(CFG["RECORD_CHANNELS"]),
            threads=int(CFG["WHISPER_THREADS"]),
            language=CFG["WHISPER_LANGUAGE"],
            runtime_dir=RUNTIME,
        )
        if not live_transcriber.start():
            live_transcriber = None

    def stop_recorder():
        if live_transcriber is not None:
            live_transcriber.stop()
        if recorder.poll() is None:
            recorder.send_signal(signal.SIGINT)
            try:
                recorder.wait(timeout=3)
            except subprocess.TimeoutExpired:
                recorder.terminate()
                try:
                    recorder.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    recorder.kill()

    def close_app(remove_audio=True):
        if state["closing"]:
            return
        state["closing"] = True
        status_timer.stop()
        proc = state.get("typing_process")
        if proc is not None and proc.poll() is None:
            proc.terminate()
        state["typing_process"] = None
        stop_recorder()
        if remove_audio:
            WAV.unlink(missing_ok=True)
        bridge.begin_close.emit()

    @Slot()
    def finish_close():
        PIDFILE.unlink(missing_ok=True)
        app.quit()

    bridge.closed.connect(finish_close)

    status_timer = QTimer()
    status_timer.setInterval(300)
    status_animation = {"dots": 0}

    def animate_status():
        status_animation["dots"] = (status_animation["dots"] % 3) + 1
        bridge.status.emit("." * status_animation["dots"])

    def start_status_animation(label):
        status_animation["dots"] = 0
        bridge.status.emit(".")
        status_timer.start()

    @Slot()
    def stop_status_animation():
        status_timer.stop()

    status_timer.timeout.connect(animate_status)
    bridge.stop_animation.connect(stop_status_animation)

    def transcribe_worker():
        try:
            if not WAV.is_file() or WAV.stat().st_size < 1000:
                bridge.stop_animation.emit()
                state["no_audio"] = True
                bridge.status.emit("NO AUDIO")
                return
            if not state["normalized"]:
                normalize_recording(WAV)
                state["normalized"] = True
            env = library_environment()
            result = subprocess.run([
                "nice", "-n", "5", str(WHISPER), "-m", str(MODEL), "-f", str(WAV),
                "-l", CFG["WHISPER_LANGUAGE"], "-t", CFG["WHISPER_THREADS"],
                "-bo", "1", "-ng", "-nt", "-np"
            ], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False, env=env)
            if result.returncode != 0:
                (ROOT / "logs").mkdir(exist_ok=True)
                with (ROOT / "logs" / "hyprtype-errors.log").open("a") as log:
                    log.write("\n--- Whisper failed ---\n" + result.stderr + "\n")
                state["retry_action"] = "transcribe"
                bridge.stop_animation.emit()
                bridge.status.emit("RETRY")
                subprocess.run(["notify-send", "Hyprtype", "Transcription failed. Press Enter to retry or Escape to discard."],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
            text = " ".join(result.stdout.split()).strip()
            if text:
                state["final_text"] = text
                state["retry_action"] = None
                bridge.stop_animation.emit()
                words = text.split()
                before = html.escape(" ".join(words[:-1]))
                current = html.escape(words[-1])
                markup = (before + " " if before else "") + f'<span style="color:#f0d477;font-weight:700;">{current}</span>'
                bridge.live_text.emit(markup)
                bridge.preview_ready.emit(True)
                bridge.status.emit("READY")
            else:
                state["retry_action"] = "transcribe"
                bridge.stop_animation.emit()
                bridge.status.emit("RETRY")
                subprocess.run(["notify-send", "Hyprtype", "No speech recognized. Press Enter to retry or Escape to discard."],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as exc:
            state["retry_action"] = "transcribe"
            bridge.stop_animation.emit()
            bridge.status.emit("RETRY")
            print(f"Hyprtype Qt fallback error: {exc}", file=sys.stderr)

    def retry_transcription():
        if state["retry_action"] != "transcribe" or state["closing"]:
            return
        start_status_animation("TRANSCRIBING")
        threading.Thread(target=transcribe_worker, daemon=True).start()

    def send_text():
        if not state["final_text"] or state["closing"] or state["typing_process"] is not None:
            return
        state["retry_action"] = None
        bridge.preview_ready.emit(False)
        start_status_animation("TYPING")
        if focused_window:
            subprocess.run(["hyprctl", "dispatch", "focuswindow", f"address:{focused_window}"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2, check=False)
        import time
        time.sleep(0.12)
        try:
            state["typing_process"] = subprocess.Popen(["wtype", "--", state["final_text"]],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            QTimer.singleShot(40, check_typing)
        except OSError:
            state["retry_action"] = "send"
            stop_status_animation()
            bridge.status.emit("RETRY")
            subprocess.run(["notify-send", "Hyprtype", "Text input could not start. Press Enter to retry or Escape to discard."],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def check_typing():
        proc = state["typing_process"]
        if proc is None or state["closing"]:
            return
        result = proc.poll()
        if result is None:
            QTimer.singleShot(40, check_typing)
        else:
            state["typing_process"] = None
            stop_status_animation()
            if result == 0:
                state["retry_action"] = None
                bridge.status.emit("COMPLETE")
                QTimer.singleShot(850, lambda: close_app(True))
            else:
                state["retry_action"] = "send"
                bridge.status.emit("RETRY")
                subprocess.run(["notify-send", "Hyprtype", "Text input stopped; retry may duplicate text already inserted. Press Enter to retry or Escape to discard."],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def handle_retry():
        action = enter_action(state["final_text"] or None, state["retry_action"])
        if action == "retry-transcription":
            retry_transcription()
        elif action == "retry-send":
            send_text()

    def cancel_preview():
        stop_status_animation()
        typing = state["typing_process"]
        if can_cancel(state["final_text"] or None, state["retry_action"],
                      typing is not None and typing.poll() is None):
            if typing is not None and typing.poll() is None:
                typing.terminate()
            state["typing_process"] = None
            bridge.status.emit("CANCELLED")
            close_app(True)

    bridge.send_requested.connect(send_text)
    bridge.retry_requested.connect(handle_retry)
    bridge.cancel_requested.connect(cancel_preview)

    def check_signals():
        proc = state.get("typing_process")
        if state["no_audio"]:
            state["no_audio"] = False
            QTimer.singleShot(700, lambda: close_app(True))
            return
        if state["quit"] or (state["cancel"] and not state["finished"]):
            stop_status_animation()
            if proc is not None and proc.poll() is None:
                proc.terminate()
            state["typing_process"] = None
            bridge.status.emit("CANCELLED")
            close_app(True)
            return
        if state["finish"] and not state["finished"]:
            state["finished"] = True
            stop_recorder()
            start_status_animation("TRANSCRIBING")
            threading.Thread(target=transcribe_worker, daemon=True).start()
        if recorder.poll() is not None and not state["finished"]:
            state["finished"] = True
            bridge.status.emit("AUDIO STOPPED")
            QTimer.singleShot(700, lambda: close_app(True))

    def on_signal(signum, _frame):
        if signum == signal.SIGUSR1:
            state["finish"] = True
        elif signum == signal.SIGTERM:
            state["quit"] = True
        else:
            state["cancel"] = True
    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGUSR1, on_signal)

    poll = QTimer()
    poll.timeout.connect(check_signals)
    poll.start(60)
    app.aboutToQuit.connect(lambda: (stop_recorder(), PIDFILE.unlink(missing_ok=True)))
    return app.exec()



def ensure_first_launch_setup():
    """Register the default Hyprland shortcut once, without blocking app startup."""
    if not os.environ.get('HYPRLAND_INSTANCE_SIGNATURE'):
        return
    config_home = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config'))
    state_file = config_home / 'hyprtype' / 'hyprland' / 'setup.json'
    if state_file.exists():
        return
    setup_command = ROOT / 'hyprtype-setup'
    if not setup_command.is_file():
        return
    try:
        subprocess.run(
            [str(setup_command), '--auto'],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=12,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def prepare_dependencies():
    try:
        ensure_dependencies(interactive=sys.stdin.isatty())
        return True
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        message = f'Hyprtype setup required: {exc}'
        print(message, file=sys.stderr)
        if shutil.which('notify-send'):
            subprocess.run(['notify-send', '-a', 'Hyprtype', '-u', 'critical',
                            'Hyprtype setup required', str(exc)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return False


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else None
    if action in ('-h', '--help'):
        print('Usage: hyprtype [--qt|--daemon|--toggle|--press|--release|--start|--finish|--cancel]')
        print('Launch dictation or manage the active recording session.')
        return 0
    if action in (None, '--qt', '--daemon'):
        if not prepare_dependencies():
            return 1
    if action in (None, '--qt'):
        ensure_first_launch_setup()
    if len(sys.argv) > 1:
        action = sys.argv[1]
        if action == '--qt':
            return run_qt_fallback()
        if action == '--toggle':
            return toggle()
        if action == '--start':
            pid = active_pid()
            if pid:
                os.kill(pid, signal.SIGTERM)
            else:
                launch_selected_ui()
            return 0
        if action in ('--press', '--release'):
            from integration.shortcut import main as shortcut_main
            return shortcut_main()
        if action == '--finish':
            pid = active_pid()
            if pid:
                os.kill(pid, signal.SIGUSR1)
            return 0
        if action == '--cancel':
            pid = active_pid()
            if pid:
                os.kill(pid, signal.SIGINT)
            return 0
        if action not in ('--daemon',):
            print('Usage: hyprtype [--start|--press|--release|--finish|--toggle|--cancel]', file=sys.stderr)
            return 2
        daemon = action == '--daemon'
    else:
        daemon = False

    if not daemon and selected_ui() == 'qt':
        return run_qt_fallback()

    existing = active_pid()
    if existing:
        print(f'Hyprtype is already running (PID {existing}). Use `hyprtype --toggle` to finish it.', file=sys.stderr)
        return 1

    try:
        import gi
        gi.require_version('Gtk', '3.0')
        gi.require_version('GtkLayerShell', '0.1')
        from gi.repository import Gtk, Gdk, GLib, GtkLayerShell, Pango
    except Exception as exc:
        print(f'Hyprtype GTK UI dependencies unavailable: {exc}', file=sys.stderr)
        return 1

    if not WHISPER.is_file() or not MODEL.is_file():
        print('Hyprtype cannot find its Whisper.cpp executable or model.', file=sys.stderr)
        return 1

    # Remember the window that was focused when dictation began. The orb is
    # non-focusable, and we restore this target before typing so the overlay
    # can never become the destination for the transcription.
    focused_window = None
    try:
        active = subprocess.run(
            ['hyprctl', '-j', 'activewindow'], capture_output=True,
            text=True, timeout=1, check=True
        )
        import json
        active_data = json.loads(active.stdout or '{}')
        focused_window = active_data.get('address') or None
    except (FileNotFoundError, subprocess.SubprocessError, ValueError):
        pass

    cancel_requested = False
    finish_requested = False
    quit_requested = False
    recorder = None
    finished = False
    final_text = None
    typing_process = None
    retry_action = None
    normalized = False
    recording_active = True

    def on_signal(signum, _frame):
        nonlocal cancel_requested, finish_requested, quit_requested
        if signum == signal.SIGUSR1:
            finish_requested = True
        elif signum == signal.SIGTERM:
            quit_requested = True
        else:
            cancel_requested = True

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGUSR1, on_signal)

    try:
        WAV.unlink(missing_ok=True)
        recorder = subprocess.Popen([
            'pw-record', '--rate', CFG['RECORD_RATE'], '--channels', CFG['RECORD_CHANNELS'],
            '--format', 's16', '--container', 'wav', str(WAV)
        ], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        print('pw-record was not found. Install PipeWire.', file=sys.stderr)
        return 1

    PIDFILE.write_text(str(os.getpid()))
    try:
        subprocess.run(['wpctl', 'set-mute', '@DEFAULT_AUDIO_SOURCE@', '0'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        pass

    window = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
    window.set_title('Hyprtype')
    window.set_decorated(False)
    window.set_resizable(False)
    window.set_accept_focus(False)
    window.set_focus_on_map(False)
    window.set_app_paintable(True)
    screen = window.get_screen()
    visual = screen.get_rgba_visual()
    if visual:
        window.set_visual(visual)

    window.set_size_request(1, 208)
    GtkLayerShell.init_for_window(window)
    GtkLayerShell.set_layer(window, GtkLayerShell.Layer.OVERLAY)
    # Stretch horizontally, but anchor only to the bottom so the orb sits
    # centred along the lower edge rather than in the middle of the display.
    GtkLayerShell.set_anchor(window, GtkLayerShell.Edge.TOP, False)
    GtkLayerShell.set_anchor(window, GtkLayerShell.Edge.BOTTOM, True)
    GtkLayerShell.set_anchor(window, GtkLayerShell.Edge.LEFT, True)
    GtkLayerShell.set_anchor(window, GtkLayerShell.Edge.RIGHT, True)
    # Start just below the screen; the orb slides into its resting position.
    GtkLayerShell.set_margin(window, GtkLayerShell.Edge.BOTTOM, -226)
    GtkLayerShell.set_exclusive_zone(window, -1)
    GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.NONE)
    try:
        monitor = Gdk.Display.get_default().get_primary_monitor()
        if monitor:
            GtkLayerShell.set_monitor(window, monitor)
    except Exception:
        pass

    css = Gtk.CssProvider()
    css.load_from_data(b'''
        window { background: transparent; box-shadow: none; border: none; }
        button.hyprtype-orb {
            min-width: 88px; min-height: 88px;
            background: #19191b;
            border: 1px solid #414145;
            border-radius: 100px;
            box-shadow: none;
            padding: 0px;
        }
        button.hyprtype-orb.send { background: #f0d477; border-color: #f0d477; }
        button.hyprtype-orb.send:hover { background: #f6df91; }
        button.hyprtype-orb.retry { background: #a9c8e8; border-color: #a9c8e8; }
        .hyprtype-status { color: #a5a5aa; font-family: 'Meslo LG M'; font-size: 10px; font-weight: 900; letter-spacing: 1.2px; }
        .hyprtype-status.send, .hyprtype-status.retry { color: #19191b; }
        .hyprtype-live { color: #bdbdc4; background: #19191b; border: 1px solid #414145; border-radius: 12px; padding: 8px 14px; font-family: 'Meslo LG M'; font-size: 13px; }
    ''')
    Gtk.StyleContext.add_provider_for_screen(screen, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    orb = Gtk.Button()
    orb.set_halign(Gtk.Align.CENTER)
    orb.set_valign(Gtk.Align.CENTER)
    orb.set_can_focus(False)
    orb.get_style_context().add_class('hyprtype-orb')
    status = Gtk.Label(label='LISTENING')
    status.get_style_context().add_class('hyprtype-status')
    status.set_halign(Gtk.Align.CENTER)
    status.set_valign(Gtk.Align.CENTER)
    # Keep the orb's dimensions stable regardless of status text.
    orb.set_size_request(90, 90)
    orb.add(status)

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    content.set_halign(Gtk.Align.CENTER)
    content.set_valign(Gtk.Align.CENTER)
    live_label = Gtk.Label()
    live_label.set_use_markup(True)
    live_label.set_line_wrap(True)
    live_label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
    live_label.set_justify(Gtk.Justification.CENTER)
    live_label.set_max_width_chars(100)
    live_label.set_no_show_all(True)
    live_label.get_style_context().add_class('hyprtype-live')
    live_label.hide()
    content.pack_start(live_label, False, False, 0)
    content.pack_start(orb, False, False, 0)
    window.add(content)

    live_transcriber = None

    def stop_recorder():
        nonlocal recorder
        if live_transcriber is not None:
            live_transcriber.stop()
        if recorder and recorder.poll() is None:
            recorder.send_signal(signal.SIGINT)
            try:
                recorder.wait(timeout=3)
            except subprocess.TimeoutExpired:
                recorder.terminate()
                try:
                    recorder.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    recorder.kill()
        recorder = None

    closing = False

    def close_app(remove_audio=True):
        nonlocal closing, recording_active
        if closing:
            return
        closing = True
        recording_active = False
        stop_processing_animation()
        if typing_process is not None and typing_process.poll() is None:
            typing_process.terminate()
        stop_recorder()
        import time
        slide_started = time.monotonic()
        slide_duration = 0.26

        def slide_orb_down():
            progress = min((time.monotonic() - slide_started) / slide_duration, 1.0)
            eased = progress * progress * progress
            margin = round(34 - (260 * eased))
            GtkLayerShell.set_margin(window, GtkLayerShell.Edge.BOTTOM, margin)
            if progress < 1.0:
                return True
            if remove_audio:
                WAV.unlink(missing_ok=True)
            PIDFILE.unlink(missing_ok=True)
            Gtk.main_quit()
            return False

        GLib.timeout_add(16, slide_orb_down)

    def update_status(value):
        nonlocal recording_active
        ready = value == 'READY'
        retry = value == 'RETRY'
        recording_active = value == 'LISTENING'
        status.set_text('SEND' if ready else 'RETRY' if retry else value)
        context = orb.get_style_context()
        label_context = status.get_style_context()
        for name in ('send', 'retry'):
            context.remove_class(name)
            label_context.remove_class(name)
        if ready or retry:
            style = 'send' if ready else 'retry'
            context.add_class(style)
            label_context.add_class(style)
            window.set_accept_focus(True)
            GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.EXCLUSIVE)
            window.grab_focus()
        else:
            GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.NONE)
            window.set_accept_focus(False)

    animation_source = None
    animation_frame = 0

    def animate_processing():
        nonlocal animation_frame
        animation_frame = (animation_frame + 1) % 4
        status.set_text('.' * (animation_frame or 1))
        return True

    def start_processing_animation(label='TRANSCRIBING'):
        nonlocal animation_source, animation_frame, recording_active
        recording_active = False
        GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.NONE)
        window.set_accept_focus(False)
        orb.get_style_context().remove_class('send')
        orb.get_style_context().remove_class('retry')
        status.get_style_context().remove_class('send')
        status.get_style_context().remove_class('retry')
        animation_frame = 0
        status.set_text('.')
        if animation_source is not None:
            GLib.source_remove(animation_source)
        animation_source = GLib.timeout_add(300, animate_processing)

    def stop_processing_animation():
        nonlocal animation_source
        if animation_source is not None:
            GLib.source_remove(animation_source)
            animation_source = None

    def transcribe_worker():
        nonlocal retry_action, normalized
        try:
            if not WAV.is_file() or WAV.stat().st_size < 1000:
                GLib.idle_add(stop_processing_animation)
                GLib.idle_add(update_status, 'NO AUDIO')
                GLib.timeout_add(700, lambda: (close_app(True), False)[1])
                return
            if not normalized:
                normalize_recording(WAV)
                normalized = True
            whisper_env = library_environment()
            result = subprocess.run([
                'nice', '-n', '5', str(WHISPER), '-m', str(MODEL), '-f', str(WAV),
                '-l', CFG['WHISPER_LANGUAGE'], '-t', CFG['WHISPER_THREADS'],
                '-bo', '1', '-ng', '-nt', '-np'
            ], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False, env=whisper_env)
            if result.returncode != 0:
                (ROOT / 'logs').mkdir(exist_ok=True)
                with (ROOT / 'logs' / 'hyprtype-errors.log').open('a') as log:
                    log.write('\n--- Whisper failed ---\n' + result.stderr + '\n')
                retry_action = 'transcribe'
                GLib.idle_add(stop_processing_animation)
                GLib.idle_add(update_status, 'RETRY')
                subprocess.run(['notify-send', 'Hyprtype', 'Transcription failed. Press Enter to retry or Escape to discard.'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
            text = ' '.join(result.stdout.split()).strip()
            if text:
                GLib.idle_add(stop_processing_animation)
                GLib.idle_add(show_final_preview, text)
                return
            retry_action = 'transcribe'
            GLib.idle_add(stop_processing_animation)
            GLib.idle_add(update_status, 'RETRY')
            subprocess.run(['notify-send', 'Hyprtype', 'No speech recognized. Press Enter to retry or Escape to discard.'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as exc:
            retry_action = 'transcribe'
            GLib.idle_add(stop_processing_animation)
            GLib.idle_add(update_status, 'RETRY')
            print(f'Hyprtype transcription error: {exc}', file=sys.stderr)

    def retry_transcription():
        if retry_action != 'transcribe' or closing:
            return
        start_processing_animation('TRANSCRIBING')
        threading.Thread(target=transcribe_worker, daemon=True).start()

    def show_final_preview(text):
        nonlocal final_text, retry_action
        if closing:
            return False
        final_text = text
        retry_action = None
        words = text.split()
        before = html.escape(" ".join(words[:-1]))
        current = html.escape(words[-1])
        markup = (before + " " if before else "") + f'<span foreground="#f0d477" weight="bold">{current}</span>'
        live_label.set_markup(markup)
        live_label.show()
        def resize_preview():
            natural_height = live_label.get_preferred_height()[1]
            window.set_size_request(1, max(208, natural_height + 120))
            return False
        GLib.idle_add(resize_preview)
        update_status('READY')
        return False

    def send_text(_button=None):
        nonlocal typing_process, retry_action
        if not final_text or closing or typing_process is not None:
            return
        retry_action = None
        start_processing_animation('TYPING')
        if focused_window:
            subprocess.run(['hyprctl', 'dispatch', 'focuswindow', f'address:{focused_window}'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2, check=False)
        import time
        time.sleep(0.12)
        try:
            typing_process = subprocess.Popen(['wtype', '--', final_text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            GLib.timeout_add(40, check_typing)
        except OSError:
            retry_action = 'send'
            stop_processing_animation()
            update_status('RETRY')
            subprocess.run(['notify-send', 'Hyprtype', 'Text input could not start. Press Enter to retry or Escape to discard.'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def check_typing():
        nonlocal typing_process, retry_action
        if typing_process is None or closing:
            return False
        result = typing_process.poll()
        if result is None:
            return True
        typing_process = None
        stop_processing_animation()
        if result == 0:
            retry_action = None
            update_status('COMPLETE')
            GLib.timeout_add(850, lambda: (close_app(True), False)[1])
        else:
            retry_action = 'send'
            update_status('RETRY')
            subprocess.run(['notify-send', 'Hyprtype', 'Text input stopped; retry may duplicate text already inserted. Press Enter to retry or Escape to discard.'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return False

    def handle_key_press(_window, event):
        if closing:
            return False
        if event.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            action = enter_action(final_text, retry_action)
            if action in ('send', 'retry-send'):
                send_text()
                return True
            if action == 'retry-transcription':
                retry_transcription()
                return True
        if event.keyval == Gdk.KEY_Escape:
            if can_cancel(final_text, retry_action,
                          typing_process is not None and typing_process.poll() is None):
                if typing_process is not None and typing_process.poll() is None:
                    typing_process.terminate()
                update_status('CANCELLED')
                close_app(True)
                return True
        return False

    window.add_events(Gdk.EventMask.KEY_PRESS_MASK)
    window.connect('key-press-event', handle_key_press)

    def check_signals():
        nonlocal finished
        if quit_requested or (cancel_requested and not finished):
            finished = True
            if typing_process is not None and typing_process.poll() is None:
                typing_process.terminate()
            update_status('CANCELLED')
            subprocess.run(['notify-send', '-t', '1200', 'Hyprtype', 'Recording cancelled'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            GLib.timeout_add(250, lambda: (close_app(True), False)[1])
            return False
        if finish_requested and not finished:
            finished = True
            start_processing_animation('TRANSCRIBING')
            stop_recorder()
            threading.Thread(target=transcribe_worker, daemon=True).start()
            return True
        if recorder and recorder.poll() is not None and not finished:
            finished = True
            update_status('AUDIO STOPPED')
            GLib.timeout_add(700, lambda: (close_app(True), False)[1])
            return False
        return True

    window.connect('destroy', lambda *_: close_app(True) if not finished else None)
    window.show_all()
    GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.NONE)
    import math, time
    pulse_started = time.monotonic()

    def pulse_orb():
        if not recording_active or closing:
            orb.set_opacity(1.0)
            return False
        phase = (time.monotonic() - pulse_started) * (2 * math.pi / 1.55)
        orb.set_opacity(0.88 + 0.12 * (0.5 + 0.5 * math.sin(phase)))
        return True

    GLib.timeout_add(60, pulse_orb)

    def update_live_markup(markup):
        live_label.set_markup(markup)
        live_label.show()
        def resize_preview():
            natural_height = live_label.get_preferred_height()[1]
            window.set_size_request(1, max(208, natural_height + 120))
            return False
        GLib.idle_add(resize_preview)
        return False

    def publish_live_text(value):
        words = value.split()
        if not words:
            return
        before = html.escape(" ".join(words[:-1]))
        current = html.escape(words[-1])
        markup = (before + " " if before else "") + (
            f'<span foreground="#f0d477" weight="bold">{current}</span>'
        )
        GLib.idle_add(update_live_markup, markup)

    if WHISPER == VULKAN_WHISPER and CFG.get("LIVE_PREVIEW", "1").strip().lower() not in ("0", "false", "no", "off"):
        live_transcriber = LiveTranscriber(
            publish_live_text, WHISPER, MODEL,
            sample_rate=int(CFG["RECORD_RATE"]),
            channels=int(CFG["RECORD_CHANNELS"]),
            threads=int(CFG["WHISPER_THREADS"]),
            language=CFG["WHISPER_LANGUAGE"],
            runtime_dir=RUNTIME,
        )
        if not live_transcriber.start():
            live_transcriber = None

    # Ease the bottom margin from below the screen to the normal position.
    import time
    slide_started = time.monotonic()
    slide_duration = 0.32

    def slide_orb_up():
        progress = min((time.monotonic() - slide_started) / slide_duration, 1.0)
        eased = 1.0 - (1.0 - progress) ** 3
        margin = round(-226 + (260 * eased))
        GtkLayerShell.set_margin(window, GtkLayerShell.Edge.BOTTOM, margin)
        return progress < 1.0

    GLib.timeout_add(16, slide_orb_up)
    GLib.timeout_add(60, check_signals)
    Gtk.main()
    stop_recorder()
    PIDFILE.unlink(missing_ok=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
