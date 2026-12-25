import unittest

from integration.live_transcription import merge_transcript


class LiveTranscriptMergeTests(unittest.TestCase):
    def test_removes_repeated_overlap(self):
        previous = ["hello", "there", "how"]
        self.assertEqual(
            merge_transcript(previous, "there how are you"),
            ["hello", "there", "how", "are", "you"],
        )

    def test_appends_when_windows_do_not_overlap(self):
        self.assertEqual(
            merge_transcript(["hello", "there"], "good morning"),
            ["hello", "there", "good", "morning"],
        )

    def test_empty_hypothesis_does_not_change_transcript(self):
        previous = ["keep", "this"]
        self.assertEqual(merge_transcript(previous, "   "), previous)

    def test_overlap_ignores_case_and_punctuation(self):
        self.assertEqual(
            merge_transcript(["Hello,", "WORLD!"], "world are you"),
            ["Hello,", "WORLD!", "are", "you"],
        )


if __name__ == "__main__":
    unittest.main()
