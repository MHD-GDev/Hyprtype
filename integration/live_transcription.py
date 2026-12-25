#!/usr/bin/env python3
"""Low-overhead rolling-window speech preview for Hyprtype's overlay."""
from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Callable


def merge_transcript(previous: list[str], incoming: str) -> list[str]:
    """Append a rolling-window hypothesis while removing its repeated prefix."""
    words = incoming.split()
    if not words:
        return previous

    def key(word: str) -> str:
        return "".join(char for char in word.casefold() if char.isalnum())

    max_overlap = min(len(previous), len(words), 24)
    overlap = 0
    for size in range(max_overlap, 0, -1):
        left = [key(word) for word in previous[-size:]]
        right = [key(word) for word in words[:size]]
        if left == right and all(left):
            overlap = size
            break
    return previous + words[overlap:]


class LiveTranscriber:
    """Capture a lightweight parallel PCM stream and transcribe rolling windows.

    The normal recording remains untouched and is still transcribed in full on
    release. This worker only supplies provisional overlay text.
    """

    def __init__(
        self,
        on_text: Callable[[str], None],
        whisper: Path,
        model: Path,
        sample_rate: int = 16000,
        channels: int = 1,
        threads: int = 2,
        language: str = "en",
        runtime_dir: Path | None = None,
    ) -> None:
        self.on_text = on_text
        self.whisper = Path(whisper)
        self.model = Path(model)
        self.sample_rate = sample_rate
        self.channels = channels
        self.threads = str(threads)
        self.language = language
        self.runtime_dir = runtime_dir
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._capture: subprocess.Popen | None = None
        self._inference: subprocess.Popen | None = None
        self._written = 0
        self._threads: list[threading.Thread] = []
        self._temporary: tempfile.TemporaryDirectory | None = None
        self._raw_path: Path | None = None
        self._words: list[str] = []
        self._started = False

    def start(self) -> bool:
        if self._started or self.channels != 1 or not self.whisper.is_file() or not self.model.is_file():
            return False
        self._temporary = tempfile.TemporaryDirectory(
            prefix="hyprtype-live-",
            dir=str(self.runtime_dir) if self.runtime_dir else None,
        )
        self._raw_path = Path(self._temporary.name) / "preview.pcm"
        command = [
            "pw-record", "--rate", str(self.sample_rate), "--channels", "1",
            "--format", "s16", "--raw", "-",
        ]
        try:
            self._capture = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, bufsize=0,
            )
        except OSError:
            self._cleanup()
            return False

        self._started = True
        capture_thread = threading.Thread(target=self._capture_audio, name="hyprtype-live-capture", daemon=True)
        inference_thread = threading.Thread(target=self._recognize, name="hyprtype-live-asr", daemon=True)
        self._threads = [capture_thread, inference_thread]
        capture_thread.start()
        inference_thread.start()
        return True

    def _capture_audio(self) -> None:
        assert self._capture is not None and self._capture.stdout is not None
        assert self._raw_path is not None
        try:
            with self._raw_path.open("wb") as output:
                while not self._stop.is_set():
                    data = self._capture.stdout.read(8192)
                    if not data:
                        break
                    output.write(data)
                    output.flush()
                    with self._lock:
                        self._written = output.tell()
        except (OSError, ValueError):
            pass

    def _recognize(self) -> None:
        assert self._raw_path is not None and self._temporary is not None
        bytes_per_second = self.sample_rate * 2
        step_bytes = int(bytes_per_second * 1.8)
        window_bytes = int(bytes_per_second * 4.2)
        next_threshold = step_bytes
        wav_path = Path(self._temporary.name) / "window.wav"
        while not self._stop.is_set():
            with self._lock:
                available = self._written
            if available < next_threshold:
                self._stop.wait(0.15)
                continue

            start = max(0, available - window_bytes)
            try:
                with self._raw_path.open("rb") as source:
                    source.seek(start)
                    audio = source.read(available - start)
                if len(audio) < bytes_per_second:
                    next_threshold = available + step_bytes
                    continue
                with wave.open(str(wav_path), "wb") as output:
                    output.setnchannels(1)
                    output.setsampwidth(2)
                    output.setframerate(self.sample_rate)
                    output.writeframes(audio)
            except (OSError, wave.Error):
                next_threshold = available + step_bytes
                continue

            command = [
                "nice", "-n", "5", str(self.whisper), "-m", str(self.model),
                "-f", str(wav_path), "-l", self.language, "-t", self.threads,
                "-bo", "1", "-nt", "-np",
            ]
            try:
                process = subprocess.Popen(
                    command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, env=self._library_environment(),
                )
                with self._lock:
                    self._inference = process
                try:
                    stdout, _ = process.communicate(timeout=12)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()
                    stdout = ""
                with self._lock:
                    if self._inference is process:
                        self._inference = None
                if process.returncode == 0 and stdout and not self._stop.is_set():
                    hypothesis = " ".join(stdout.split()).strip()
                    merged = merge_transcript(self._words, hypothesis)
                    if len(merged) > len(self._words):
                        self._words = merged[-180:]
                        self.on_text(" ".join(self._words))
            except (OSError, subprocess.SubprocessError):
                pass

            with self._lock:
                latest = self._written
            next_threshold = max(available, latest) + step_bytes

    def _library_environment(self) -> dict[str, str]:
        env = os.environ.copy()
        library_dir = str(self.whisper.parent)
        env["LD_LIBRARY_PATH"] = library_dir + (
            ":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else ""
        )
        return env

    def stop(self) -> None:
        if not self._started:
            return
        self._stop.set()
        with self._lock:
            inference = self._inference
            capture = self._capture
        if inference and inference.poll() is None:
            inference.terminate()
        if capture and capture.poll() is None:
            capture.terminate()
        for thread in self._threads:
            thread.join(timeout=1.5)
        if capture and capture.poll() is None:
            capture.kill()
        if inference and inference.poll() is None:
            inference.kill()
        self._cleanup()
        self._started = False

    def _cleanup(self) -> None:
        if self._temporary is not None:
            self._temporary.cleanup()
            self._temporary = None
        self._raw_path = None

    def __del__(self) -> None:
        try:
            self.stop()
        except Exception:
            pass
