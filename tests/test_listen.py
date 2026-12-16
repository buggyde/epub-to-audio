"""Offline tests for listen.py (no speech model needed): python3 -m unittest discover tests"""
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.dom import minidom

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import listen     # noqa: E402
import script     # noqa: E402
import textprep   # noqa: E402

ANGRY = script.expressive_voice("bm_lewis", 0.9)
PLAN = [("bm_george", 0.95, "Chapter one."), 1500,
        ("bm_george", 0.95, "Lin Shyow-doong sighed."), 250,
        (ANGRY, 1.0, "Brother Lin, take this Blood Ginseng now!"), 600,
        ("bm_lewis", 0.95, "I cannot accept it."), 600]


def heard_words(*spans):
    """[(word, start, end)] spoken one word per 0.4 s from each (text, start) span."""
    out = []
    for text, start in spans:
        for i, word in enumerate(text.split()):
            out.append((" " + word, start + i * 0.4, start + i * 0.4 + 0.3))
    return out


class ListenTests(unittest.TestCase):
    def test_plan_sentences_mark_paragraph_ends(self):
        sentences = listen.plan_sentences(PLAN)
        self.assertEqual([s.text for s in sentences][1], "Lin Shyow-doong sighed.")
        self.assertEqual([s.paragraph_end for s in sentences], [True, False, True, True])

    def test_alignment_times_and_flags(self):
        sentences = listen.plan_sentences(PLAN)
        heard = heard_words(("Chapter one.", 0.0), ("Lin Shyow-doong sighed.", 2.0),
                            ("Brother Lin, take", 4.0),                      # the angry line was cut short
                            ("I cannot accept it.", 8.0))
        listen.align(sentences, heard, 0.0, 10.0)
        self.assertAlmostEqual(sentences[1].start, 2.0)
        self.assertEqual(sentences[3].heard, 1.0)
        self.assertTrue(listen.flagged(sentences[2]))                       # Chatterbox line, half heard
        self.assertFalse(listen.flagged(sentences[3]))
        starts = [s.start for s in sentences]
        self.assertEqual(starts, sorted(starts))

    def test_missing_sentence_gets_a_time_between_neighbours(self):
        sentences = listen.plan_sentences(PLAN)
        heard = heard_words(("Chapter one.", 0.0), ("Lin Shyow-doong sighed.", 2.0), ("I cannot accept it.", 8.0))
        listen.align(sentences, heard, 0.0, 10.0)
        self.assertEqual(sentences[2].heard, 0.0)
        self.assertGreaterEqual(sentences[2].start, sentences[1].end)
        self.assertLessEqual(sentences[2].end, sentences[3].start)
        self.assertTrue(listen.flagged(sentences[2]))

    def test_display_text_restores_the_books_spelling(self):
        fixes = textprep.Fixes(say_as={"Xiaodong": "Shyow-doong", "F?anor": "Fëanor", "Podao": ""})
        self.assertEqual(listen.display_text("Lin Shyow-doong sighed.", fixes), "Lin Xiaodong sighed.")

    def test_vtt_and_text(self):
        sentences = listen.plan_sentences(PLAN)
        listen.align(sentences, heard_words(("Chapter one. Lin Shyow-doong sighed.", 61.0)), 61.0, 70.0)
        chapter = listen.Chapter("Chapter 1", 61.0, 70.0, sentences)
        vtt = listen.vtt_text([chapter])
        self.assertTrue(vtt.startswith("WEBVTT"))
        self.assertIn("00:01:01.000 --> ", vtt)
        self.assertIn("Chapter one.\n\nLin Shyow-doong sighed.", listen.plain_text([chapter]))

    def test_readalong_epub_is_well_formed(self):
        sentences = listen.plan_sentences(PLAN)
        listen.align(sentences, heard_words(("Chapter one. Lin Shyow-doong sighed. Brother Lin, take this "
                                             "Blood Ginseng now! I cannot accept it.", 0.0)), 0.0, 10.0)
        with tempfile.TemporaryDirectory() as tmp:
            audio_path = Path(tmp) / "book.m4b"
            audio_path.write_bytes(b"\0" * 64)
            epub_path = Path(tmp) / "read.epub"
            listen.write_readalong_epub(epub_path, "Martial World & Co", "Cocooned Cow",
                                        [listen.Chapter("Chapter <1>", 0.0, 10.0, sentences)], audio_path,
                                        (".jpg", b"jpeg"))
            with zipfile.ZipFile(epub_path) as z:
                self.assertEqual(z.namelist()[0], "mimetype")
                self.assertEqual(z.getinfo("mimetype").compress_type, zipfile.ZIP_STORED)
                for name in z.namelist():
                    if name.endswith((".opf", ".xhtml", ".smil", ".xml")):
                        minidom.parseString(z.read(name))                    # raises if not well formed
                smil = z.read("OEBPS/c1.smil").decode()
                self.assertIn('text src="c1.xhtml#c1s3"', smil)
                self.assertIn('audio src="audio.m4a"', smil)
                self.assertIn('media-overlay="smil1"', z.read("OEBPS/content.opf").decode())
                self.assertIn('id="c1s2">Lin Shyow-doong sighed.</span>', z.read("OEBPS/c1.xhtml").decode())


    def test_digits_and_respelled_names_are_not_mistakes(self):
        self.assertEqual(listen.tokens("It's 1,000 gold"), ["its", "one", "thousand", "gold"])
        fixes = textprep.Fixes(say_as={"Xingxuan": "Shing-shwen", "Muyi": "Moo-ee"})
        ignore = listen.respelling_tokens(fixes)
        self.assertEqual(ignore, {"shing", "shwen", "moo", "ee"})
        sentences = [listen.Sentence("Qin Shing-shwen politely nodded.", "bm_george", True),
                     listen.Sentence("A mere eight hundred gold liangs?", script.expressive_voice("bm_lewis", 0.75), True)]
        heard = [(" Kin", 0.0, 0.2), (" Xing", 0.2, 0.4), (" politely", 0.5, 0.9), (" nodded.", 1.0, 1.3),
                 (" A", 2.0, 2.1), (" mere", 2.1, 2.3), (" 800", 2.3, 2.8), (" gold", 2.8, 3.0), (" liangs.", 3.0, 3.4)]
        listen.align(sentences, heard, 0.0, 4.0, ignore)
        self.assertFalse(listen.flagged(sentences[0], ignore))
        self.assertEqual(sentences[1].heard, 1.0)


if __name__ == "__main__":
    unittest.main()
