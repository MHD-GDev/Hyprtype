import tempfile
import unittest
import wave
from array import array
from pathlib import Path
from unittest.mock import Mock, patch

from integration.microphone import calibrate, recorded_signal_level


def make_recording(path: Path, amplitude: int = 5000) -> None:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(array("h", [amplitude, -amplitude] * 24000).tobytes())


class MicrophoneSignalTests(unittest.TestCase):
    def test_detects_recorded_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.wav"
            make_recording(path)
            self.assertGreater(recorded_signal_level(path), 0.003)

    def test_detects_silent_recording(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.wav"
            make_recording(path, 0)
            self.assertLess(recorded_signal_level(path), 0.003)


class MicrophoneCheckTests(unittest.TestCase):
    def setUp(self):
        self.which = patch(
            "integration.microphone.shutil.which",
            side_effect=lambda name: "/usr/bin/" + name if name in {"pw-record", "wpctl"} else None,
        )
        self.which.start()
        self.addCleanup(self.which.stop)

    @patch("builtins.print")
    @patch("integration.microphone.subprocess.run")
    def test_reports_missing_default_source_as_off(self, run, output):
        run.side_effect = OSError("no source")
        self.assertEqual(calibrate(), 1)
        self.assertTrue(any("OFF / UNAVAILABLE" in str(call) for call in output.call_args_list))

    @patch("builtins.print")
    @patch("integration.microphone.source_is_muted", return_value=True)
    @patch("integration.microphone.default_source_identity", return_value="test-mic")
    @patch("integration.microphone.subprocess.run")
    def test_reports_muted_microphone_as_off(self, run, identity, muted, output):
        run.return_value = Mock(stdout='node.name = "test-mic"')
        self.assertEqual(calibrate(), 1)
        self.assertTrue(any("OFF" in str(call) and "muted" in str(call) for call in output.call_args_list))

    @patch("builtins.print")
    @patch("integration.microphone.capture", side_effect=RuntimeError("device unavailable"))
    @patch("integration.microphone.source_is_muted", return_value=False)
    @patch("integration.microphone.default_source_identity", return_value="test-mic")
    @patch("integration.microphone.subprocess.run")
    def test_reports_capture_failure_as_possible_hardware_problem(
        self, run, identity, muted, capture_call, output
    ):
        run.return_value = Mock(stdout='node.name = "test-mic"')
        self.assertEqual(calibrate(), 1)
        self.assertTrue(any("POSSIBLE HARDWARE / DRIVER PROBLEM" in str(call) for call in output.call_args_list))

    @patch("builtins.print")
    @patch("integration.microphone.capture")
    @patch("integration.microphone.source_is_muted", return_value=False)
    @patch("integration.microphone.default_source_identity", return_value="test-mic")
    @patch("integration.microphone.subprocess.run")
    def test_reports_working_when_audio_is_detected(
        self, run, identity, muted, capture_call, output
    ):
        run.return_value = Mock(stdout='node.name = "test-mic"')

        def record(path, seconds, rate, channels):
            make_recording(path)

        capture_call.side_effect = record
        self.assertEqual(calibrate(), 0)
        self.assertTrue(any("WORKING" in str(call) for call in output.call_args_list))

    @patch("builtins.print")
    @patch("integration.microphone.capture")
    @patch("integration.microphone.source_is_muted", return_value=False)
    @patch("integration.microphone.default_source_identity", return_value="test-mic")
    @patch("integration.microphone.subprocess.run")
    def test_reports_no_audio_when_capture_is_silent(
        self, run, identity, muted, capture_call, output
    ):
        run.return_value = Mock(stdout='node.name = "test-mic"')

        def record(path, seconds, rate, channels):
            make_recording(path, 0)

        capture_call.side_effect = record
        self.assertEqual(calibrate(), 1)
        self.assertTrue(any("NO AUDIO DETECTED" in str(call) for call in output.call_args_list))


if __name__ == "__main__":
    unittest.main()
