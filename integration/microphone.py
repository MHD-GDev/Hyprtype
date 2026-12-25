#!/usr/bin/env python3
"""Simple microphone availability and recording health check."""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import wave
from array import array
from pathlib import Path

CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
PROFILE_FILE = CONFIG_HOME / "hyprtype" / "microphones.json"
TARGET_RMS = 0.12
MAX_GAIN = 4.0
MIN_GAIN = 0.5
SIGNAL_THRESHOLD = 0.003


def default_source_identity() -> str:
    """Return a stable PipeWire node name, not a machine-specific numeric ID."""
    try:
        result = subprocess.run(
            ["wpctl", "inspect", "@DEFAULT_AUDIO_SOURCE@"],
            capture_output=True, text=True, timeout=3, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return "default"
    for key in ("node.name", "device.name", "device.serial"):
        match = re.search(r'\b' + re.escape(key) + r'\s*=\s*"([^"]+)"', result.stdout)
        if match:
            return match.group(1)
    return "default"


def load_profiles() -> dict:
    """Read legacy normalization profiles created by older Hyprtype versions."""
    try:
        data = json.loads(PROFILE_FILE.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def source_is_muted() -> bool:
    """Check mute state without changing any microphone settings."""
    if shutil.which("wpctl"):
        command = ["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"]
    elif shutil.which("pactl"):
        command = ["pactl", "get-source-mute", "@DEFAULT_SOURCE@"]
    else:
        return False
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=3, check=True)
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(re.search(r"\bMUTED\b|\bMute:\s*yes\b", result.stdout, re.IGNORECASE))


def capture(path: Path, seconds: float, rate: int = 16000, channels: int = 1) -> None:
    """Capture a short sample from the current PipeWire default input."""
    command = [
        "pw-record", "--rate", str(rate), "--channels", str(channels),
        "--format", "s16", "--container", "wav", str(path),
    ]
    try:
        recorder = subprocess.Popen(
            command, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("PipeWire's pw-record utility is not installed.") from exc
    try:
        time.sleep(0.45)
        if recorder.poll() is not None:
            error = recorder.stderr.read().decode(errors="replace").strip() if recorder.stderr else ""
            raise RuntimeError(error or "The audio recorder could not start.")
        time.sleep(seconds)
    finally:
        if recorder.poll() is None:
            recorder.send_signal(signal.SIGINT)
        try:
            recorder.wait(timeout=3)
        except subprocess.TimeoutExpired:
            recorder.kill()
            recorder.wait()
    if not path.is_file() or path.stat().st_size < 1000:
        raise RuntimeError("The microphone did not produce a readable recording.")


def recorded_signal_level(path: Path) -> float:
    """Return whole-recording RMS as a normalized 0..1 signal level."""
    with wave.open(str(path), "rb") as wav:
        if wav.getsampwidth() != 2 or wav.getnchannels() != 1:
            raise RuntimeError("The microphone returned an unsupported audio format.")
        frames = wav.readframes(wav.getnframes())
    samples = array("h")
    samples.frombytes(frames)
    if sys.byteorder != "little":
        samples.byteswap()
    if not samples:
        raise RuntimeError("The microphone recording was empty.")
    return math.sqrt(sum(sample * sample for sample in samples) / len(samples)) / 32768.0


def calibrate(rate: int = 16000, channels: int = 1) -> int:
    """Check whether the default microphone is available and captures speech."""
    print("Microphone check")
    if channels != 1:
        print("Status: unavailable — this check requires mono recording.")
        return 1
    if not shutil.which("pw-record"):
        print("Status: unavailable — PipeWire's pw-record utility is missing.")
        return 1

    try:
        inspect = subprocess.run(
            ["wpctl", "inspect", "@DEFAULT_AUDIO_SOURCE@"],
            capture_output=True, text=True, timeout=3, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        print("Status: OFF / UNAVAILABLE — no default microphone is visible to PipeWire.")
        print("Check the microphone connection and your system audio settings.")
        return 1

    identity = default_source_identity()
    print(f"Microphone: {identity}")
    if source_is_muted():
        print("Status: OFF — the microphone is muted.")
        print("Unmute it in your system audio settings, then run this check again.")
        return 1

    with tempfile.TemporaryDirectory(prefix="hyprtype-mic-check-") as directory:
        sample = Path(directory) / "microphone-check.wav"
        print("Speak normally for 3 seconds...")
        try:
            capture(sample, 3.0, rate, channels)
            level = recorded_signal_level(sample)
        except (OSError, RuntimeError, wave.Error) as exc:
            print("Status: POSSIBLE HARDWARE / DRIVER PROBLEM")
            print(f"Recording failed: {exc}")
            print("Check the microphone connection, PipeWire, and system audio settings.")
            return 1

    if level < SIGNAL_THRESHOLD:
        print("Status: NO AUDIO DETECTED")
        print("The microphone is visible, but no usable sound was captured.")
        print("Check its mute switch, input selection, connection, and hardware.")
        return 1

    print("Status: WORKING — microphone audio was detected.")
    return 0


def normalize_recording(path: Path) -> None:
    """Apply bounded per-recording normalization using an existing legacy profile."""
    identity = default_source_identity()
    profiles = load_profiles()
    profile = profiles.get(identity) or profiles.get("default") or {}
    try:
        with wave.open(str(path), "rb") as wav:
            if wav.getsampwidth() != 2 or wav.getnchannels() != 1:
                return
            params = wav.getparams()
            frames = wav.readframes(wav.getnframes())
    except (OSError, wave.Error):
        return
    samples = array("h")
    samples.frombytes(frames)
    if sys.byteorder != "little":
        samples.byteswap()
    if not samples:
        return
    rms = math.sqrt(sum(sample * sample for sample in samples) / len(samples)) / 32768.0
    noise_floor = float(profile.get("noise_rms", 0.001))
    if rms <= max(noise_floor * 1.5, 0.0008):
        return
    max_gain = min(MAX_GAIN, max(MIN_GAIN, float(profile.get("max_gain", 2.0))))
    gain = min(max_gain, max(MIN_GAIN, TARGET_RMS / max(rms, 0.001)))
    peak = max(abs(sample) for sample in samples) / 32768.0
    if peak > 0:
        gain = min(gain, 0.89 / peak)
    if abs(gain - 1.0) < 0.03:
        return
    adjusted = array("h", (max(-32768, min(32767, round(sample * gain))) for sample in samples))
    if sys.byteorder != "little":
        adjusted.byteswap()
    temp = path.with_suffix(path.suffix + ".normalized")
    try:
        with wave.open(str(temp), "wb") as output:
            output.setparams(params)
            output.writeframes(adjusted.tobytes())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
