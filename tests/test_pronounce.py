"""Offline tests for pronounce.py: python3 -m unittest discover tests"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import profiles                      # noqa: E402
import pronounce                     # noqa: E402
import textprep                      # noqa: E402
from test_script import FakeClient   # noqa: E402


class PronounceTests(unittest.TestCase):
    def test_candidates_skip_fixed_and_common_words(self):
        text = ("Fëanor spoke. Fëanor’s son left. Fëanor wept. Xiao came, Xiao went, Xiao slept. The The The. "
                "Elysium, Elysium, Elysium. Highdragon, Highdragon, Highdragon. Feng, Feng, Feng. "
                "Divinities, Divinities, Divinities. Daos, Daos, Daos.")
        chapters = [textprep.Chapter("One", [text])]
        fixes = textprep.Fixes(say_as={"Xiao": "Shyow"})
        self.assertEqual(pronounce.candidates(chapters, fixes, profiles.PROFILES["chinese"]), [("Fëanor", 3)])
        self.assertEqual(pronounce.candidates(chapters, fixes, profiles.PROFILES["general"]), [("Fëanor", 3)])

    def test_bad_respellings_dropped(self):
        self.assertTrue(pronounce.valid_respelling("Fëanor", "Fay-ah-nor"))
        self.assertFalse(pronounce.valid_respelling("Fëanor", "FAY-ah-nor"))      # capitals get spelled out
        self.assertFalse(pronounce.valid_respelling("Nuwa", "Nu-wa"))             # no change
        self.assertFalse(pronounce.valid_respelling("Nuwa", "/nuːwɑː/"))          # IPA isn't read by the voice

    def test_ask_keeps_only_valid_answers_for_asked_names(self):
        reply = json.dumps({"Fëanor": "Fay-ah-nor", "Nuwa": "NOO-wah", "Extra": "Ex-trah"})
        found = pronounce.ask_respellings(FakeClient(RuntimeError("busy"), reply), ["a", "b"], "T", "A",
                                          ["Fëanor", "Nuwa"])
        self.assertEqual(found, {"Fëanor": "Fay-ah-nor"})

    def test_suggestions_are_loadable_fixes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.fixes.txt"
            path.write_text("@profile general\nCui = Tsway")
            pronounce.append_suggestions(path, [("Fëanor", "Fay-ah-nor", 12)], "m")
            fixes = textprep.load_fixes(path)
            self.assertEqual(fixes.say_as, {"Cui": "Tsway", "Fëanor": "Fay-ah-nor"})


if __name__ == "__main__":
    unittest.main()
