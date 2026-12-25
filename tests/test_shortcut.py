import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import signal

from integration.hyprland import manager
from integration.hyprland.manager import managed_block, managed_hyprtype_pair
from integration import shortcut
from integration.shortcut import decode_press_token, hold_is_valid


class ShortcutBindingTests(unittest.TestCase):
    def test_right_alt_is_emitted_as_a_keysym_not_an_uppercase_modifier_alias(self):
        block = managed_block("ALT_R", "/opt/hyprtype/hyprtype", "lua")
        self.assertIn('hl.bind("Alt_R"', block)
        self.assertNotIn('hl.bind("ALT_R"', block)

    def test_regular_key_combinations_are_unchanged(self):
        block = managed_block("SUPER + SPACE", "/opt/hyprtype/hyprtype", "lua")
        self.assertIn('hl.bind("SUPER + SPACE"', block)

    def test_shortcut_uses_one_toggle_binding_instead_of_press_and_release(self):
        block = managed_block("ALT_R", "/opt/hyprtype/hyprtype", "lua")
        self.assertIn("--toggle", block)
        self.assertEqual(block.count("hl.bind("), 1)
        self.assertNotIn("release = true", block)

    def test_single_toggle_binding_is_recognized_as_managed(self):
        block = managed_block("ALT_R", "/opt/hyprtype/hyprtype", "lua")
        self.assertTrue(managed_hyprtype_pair("ALT_R", "lua", block))

    def test_current_managed_toggle_binding_is_recognized(self):
        block = managed_block("ALT_R", "/opt/hyprtype/hyprtype", "lua")
        self.assertTrue(managed_hyprtype_pair("ALT_R", "lua", block))


    def test_native_managed_toggle_uses_canonical_keysym(self):
        block = managed_block("ALT_R", "/opt/hyprtype/hyprtype", "native")
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / "hyprland").mkdir()
            (home / "hyprland" / "bindings.conf").write_text(block)
            with patch.object(manager, "HYPRTYPE_HOME", home):
                self.assertTrue(managed_hyprtype_pair("ALT_R", "native", ""))


class ShortcutHoldTests(unittest.TestCase):
    def test_short_tap_is_ignored(self):
        self.assertFalse(hold_is_valid(0, now_ns=199_000_000))

    def test_exact_minimum_hold_is_accepted(self):
        self.assertTrue(hold_is_valid(0, now_ns=200_000_000))

    def test_press_token_preserves_record_or_cancel_mode(self):
        self.assertEqual(decode_press_token("123:456:cancel"), (123, 456, "cancel"))


    def test_record_release_finishes_recording(self):
        with tempfile.TemporaryDirectory() as directory:
            pressfile = Path(directory) / "press.token"
            pressfile.write_text(shortcut.encode_press_token(0, 123, "record"))
            with patch.object(shortcut, "PRESSFILE", pressfile), \
                 patch.object(shortcut, "hold_is_valid", return_value=True), \
                 patch.object(shortcut, "active_pid", return_value=456), \
                 patch.object(shortcut.os, "kill") as kill:
                shortcut.release()
            kill.assert_called_once_with(456, signal.SIGUSR1)

    def test_cancel_release_quits_active_session(self):
        with tempfile.TemporaryDirectory() as directory:
            pressfile = Path(directory) / "press.token"
            pressfile.write_text(shortcut.encode_press_token(0, 123, "cancel"))
            with patch.object(shortcut, "PRESSFILE", pressfile), \
                 patch.object(shortcut, "hold_is_valid", return_value=True), \
                 patch.object(shortcut, "active_pid", return_value=456), \
                 patch.object(shortcut.os, "kill") as kill:
                shortcut.release()
            kill.assert_called_once_with(456, signal.SIGTERM)

    def test_toggle_starts_ui_when_no_session_is_active(self):
        with patch.object(shortcut, "ensure_runtime"), \
             patch.object(shortcut, "active_pid", return_value=None), \
             patch.object(shortcut, "start_ui") as start:
            shortcut.toggle()
        start.assert_called_once_with()

    def test_toggle_stops_recording_when_a_session_is_active(self):
        with patch.object(shortcut, "ensure_runtime"), \
             patch.object(shortcut, "active_pid", return_value=456), \
             patch.object(shortcut.os, "kill") as kill, \
             patch.object(shortcut, "start_ui") as start:
            shortcut.toggle()
        kill.assert_called_once_with(456, signal.SIGUSR1)
        start.assert_not_called()

    def test_short_tap_does_not_signal_running_session(self):
        with tempfile.TemporaryDirectory() as directory:
            pressfile = Path(directory) / "press.token"
            pressfile.write_text(shortcut.encode_press_token(0, 123, "record"))
            with patch.object(shortcut, "PRESSFILE", pressfile), \
                 patch.object(shortcut, "hold_is_valid", return_value=False), \
                 patch.object(shortcut, "active_pid") as active, \
                 patch.object(shortcut.os, "kill") as kill:
                shortcut.release()
            active.assert_not_called()
            kill.assert_not_called()

    def test_delayed_cancel_does_not_start_another_ui(self):
        with tempfile.TemporaryDirectory() as directory:
            pressfile = Path(directory) / "press.token"
            token = shortcut.encode_press_token(0, 123, "cancel")
            pressfile.write_text(token)
            with patch.object(shortcut, "PRESSFILE", pressfile), \
                 patch.object(shortcut.time, "sleep"), \
                 patch.object(shortcut, "active_pid", return_value=None), \
                 patch.object(shortcut, "start_ui") as start:
                shortcut.delayed(token)
            start.assert_not_called()


    def test_pidfile_pointing_to_an_unrelated_process_is_rejected(self):
        import os
        with tempfile.TemporaryDirectory() as directory:
            pidfile = Path(directory) / "hyprtype.pid"
            pidfile.write_text(str(os.getpid()))
            with patch.object(shortcut, "PIDFILE", pidfile):
                self.assertIsNone(shortcut.active_pid())
            self.assertFalse(pidfile.exists())

    def test_valid_record_token_starts_ui_after_threshold(self):
        with tempfile.TemporaryDirectory() as directory:
            pressfile = Path(directory) / "press.token"
            token = shortcut.encode_press_token(0, 123, "record")
            pressfile.write_text(token)
            with patch.object(shortcut, "PRESSFILE", pressfile), \
                 patch.object(shortcut.time, "sleep"), \
                 patch.object(shortcut, "active_pid", return_value=None), \
                 patch.object(shortcut, "start_ui") as start:
                shortcut.delayed(token)
            start.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
