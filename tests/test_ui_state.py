import unittest

from integration.ui_state import can_cancel, enter_action


class DictationUiStateTests(unittest.TestCase):
    def test_enter_sends_when_final_text_is_ready(self):
        self.assertEqual(enter_action(final_text="hello", retry_action=None), "send")

    def test_enter_retries_transcription_when_no_text_exists(self):
        self.assertEqual(enter_action(final_text=None, retry_action="transcribe"), "retry-transcription")

    def test_enter_retries_typing_when_text_is_preserved(self):
        self.assertEqual(enter_action(final_text="hello", retry_action="send"), "retry-send")

    def test_enter_does_nothing_during_recording(self):
        self.assertIsNone(enter_action(final_text=None, retry_action=None))

    def test_preview_retry_and_typing_are_cancelable(self):
        self.assertTrue(can_cancel(final_text="hello", retry_action=None, typing_active=False))
        self.assertTrue(can_cancel(final_text=None, retry_action="transcribe", typing_active=False))
        self.assertTrue(can_cancel(final_text="hello", retry_action="send", typing_active=True))


if __name__ == "__main__":
    unittest.main()
