"""Offline tests for sentence pacing in textprep: python3 -m unittest discover tests"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import textprep as tp  # noqa: E402


class PacingTests(unittest.TestCase):
    def test_sentences_keep_quotes_and_abbreviations(self):
        text = "“Walk faster!” he said. Mr. Ji waited… Then 3 men came? “Yes.” No."
        self.assertEqual(tp.split_sentences(text),
                         ["“Walk faster!” he said.", "Mr. Ji waited…", "Then 3 men came?", "“Yes.”", "No."])

    def test_pauses_follow_punctuation(self):
        plan = tp.sentence_plan("He sat. Why? It was over… Done.")
        self.assertEqual(plan, ["He sat.", tp.SENTENCE_PAUSE_MS, "Why?", tp.QUESTION_PAUSE_MS,
                                "It was over…", tp.TRAILING_PAUSE_MS, "Done."])

    def test_long_sentence_split_at_commas(self):
        sentence = ", ".join(["the mountains were tall"] * 40) + "."
        pieces = tp.split_long(sentence, tp.MAX_CHARS)
        self.assertTrue(all(len(p) <= tp.MAX_CHARS for p in pieces))
        self.assertEqual(" ".join(pieces), sentence)

    def test_chapter_marks_repair_but_dont_respell(self):
        fixes = tp.Fixes(say_as={"F?anor": "Fëanor", "Xingxuan": "Shing-shwen"})
        self.assertEqual(fixes.repair("Of F?anor and Qin Xingxuan"), "Of Fëanor and Qin Xingxuan")
        self.assertEqual(fixes.say("Of F?anor and Qin Xingxuan"), "Of Fëanor and Qin Shing-shwen")

    def test_plan_speech_paragraphs_and_scenes(self):
        text = f"Title\n\n{tp.SCENE_BREAK}\n\nOne. Two.\n\nThree."
        self.assertEqual(tp.plan_speech(text), ["Title", tp.SCENE_PAUSE_MS, "One.", tp.SENTENCE_PAUSE_MS, "Two.",
                                                tp.PARAGRAPH_PAUSE_MS, "Three."])


if __name__ == "__main__":
    unittest.main()
