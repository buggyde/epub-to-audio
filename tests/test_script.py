"""Offline tests for script.py (no LLM needed): python3 -m unittest discover tests"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import script      # noqa: E402
import textprep    # noqa: E402

PARAGRAPHS = [
    "“Faster!” a soldier barked.",
    "“Your life was bitter,” Lord Cui said softly. “But bitterness didn’t twist you…”",
    textprep.SCENE_BREAK,
    "The sign read “Hall of Judgement” in old letters.",
    "“And this one runs on",
]


class FakeClient:
    """Stands in for the OpenAI client; returns the replies given, in turn, and keeps the prompts."""
    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, messages, **_):
        self.prompts.append(messages[0]["content"])
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))])


FIRST = "```json\n" + json.dumps({
    "q1": {"speaker": "Unknown male", "gender": "male", "delivery": "angry shout"},
    "q2": {"speaker": "LORD CUI", "gender": "male", "delivery": "soft"},
    "<q3>": {"speaker": "Lord Cui", "gender": "male"},
}) + "\n```"
SECOND = json.dumps({"q4": {"speaker": "narrator"}})   # q5 left out on purpose


class SplitTests(unittest.TestCase):
    def test_spans_cover_paragraph_and_keep_punctuation(self):
        p = "“Eighteen years. Dead.” Lord Cui sighed. “Rare,” he said, “very rare.”"
        spans = script.split_quotes(p)
        self.assertEqual("".join(p[a:b] for a, b, _ in spans), p)
        self.assertEqual([q for _, _, q in spans], [True, False, True, False, True])

    def test_unclosed_quote_runs_to_end(self):
        self.assertEqual(script.split_quotes("He said: “and then"), [(0, 9, False), (9, 18, True)])

    def test_pieces_split_at_scene_breaks(self):
        self.assertEqual(script.pieces(PARAGRAPHS), [[0, 1], [3, 4]])


class ScriptTests(unittest.TestCase):
    def script(self, *replies, models=("m",)):
        client = FakeClient(*replies)
        lines, unknown = script.script_chapter(client, list(models), PARAGRAPHS, set())
        return client, lines, unknown

    def test_text_is_always_the_books_words(self):
        _, lines, _ = self.script(FIRST, SECOND)
        spoken = " ".join(line["text"] for line in lines if not line.get("scene_break"))
        book = " ".join(p for p in PARAGRAPHS if p != textprep.SCENE_BREAK)
        self.assertEqual(script.QUOTE_MARKS.sub("", book).split(), spoken.split())

    def test_speakers_merging_and_fallback(self):
        client, lines, unknown = self.script(FIRST, SECOND)
        self.assertIn("<q1> “Faster!”", client.prompts[0])
        self.assertEqual(unknown, 1)                                  # q5 not answered: narrated
        by_text = {line.get("text"): line for line in lines}
        self.assertEqual(by_text["Faster!"]["speaker"], "Unknown male")
        self.assertEqual(by_text["Your life was bitter,"]["speaker"], "LORD CUI")
        self.assertEqual(by_text["But bitterness didn’t twist you…"]["pause_after_ms"],
                         script.PARAGRAPH_END_MS + script.TRAILING_EXTRA_MS)
        # a quote that isn't speech joins the narration around it as one line
        self.assertIn("The sign read Hall of Judgement in old letters.", by_text)
        self.assertTrue(any(line.get("scene_break") for line in lines))

    def test_outage_waits_and_retries(self):
        waits = []
        client = FakeClient(RuntimeError("down"), RuntimeError("down"), FIRST, SECOND)
        lines, unknown = script.script_chapter(client, ["m"], PARAGRAPHS, set(), sleep=waits.append)
        self.assertEqual(waits, list(script.RETRY_WAITS_S[:2]))
        self.assertIn("Unknown male", {line.get("speaker") for line in lines})

    def test_failed_script_not_cached(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = FakeClient(*[RuntimeError("down")] * 8)
            script.time.sleep, real = (lambda _: None), script.time.sleep
            try:
                lines, unknown, made = script.load_or_make_script(client, ["m"], Path(tmp), 1, PARAGRAPHS, set())
            finally:
                script.time.sleep = real
            self.assertEqual(unknown, 5)
            self.assertFalse(list(Path(tmp).glob("*.json")))

    def test_failing_model_falls_back_to_next(self):
        _, lines, unknown = self.script(RuntimeError("rate limited"), FIRST, SECOND, SECOND, models=("a", "b"))
        self.assertIn("Unknown male", {line.get("speaker") for line in lines})

    def test_casting_is_case_insensitive_and_skips_narrator_voice(self):
        cast = {}
        lines = [{"speaker": "JI NING", "gender": "male"}, {"speaker": "Ji Ning"},
                 {"speaker": "Yu Wei", "gender": "female"}, {"speaker": "Unknown male", "gender": "male"}]
        added = script.cast_speakers(cast, lines, "bm_lewis")
        self.assertEqual([row[0] for row in added], [script.NARRATOR, "JI NING", "Yu Wei", "Unknown male"])
        voices = [voice for _, voice in cast.values()]
        self.assertEqual(voices.count("bm_lewis"), 1)           # only the narrator has it
        self.assertEqual(len(set(voices)), len(voices))

    def test_cast_file_only_grows_and_keeps_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.cast.txt"
            cast = {}
            script.append_cast(path, script.cast_speakers(cast, [{"speaker": "Ji Ning", "gender": "male"}], "bm_george"))
            self.assertEqual(script.load_cast(path), cast)
            # the owner changes Ji Ning's voice and adds a note; a later chapter brings a new speaker
            path.write_text(path.read_text().replace("Ji Ning = bm_lewis", "Ji Ning = am_onyx  # my pick"))
            cast = script.load_cast(path)
            script.append_cast(path, script.cast_speakers(cast, [{"speaker": "Ji Ning"}, {"speaker": "Yu Wei"}],
                                                          "bm_george"))
            text = path.read_text()
            self.assertIn("Ji Ning = am_onyx  # my pick", text)
            self.assertEqual(script.voice_for(script.load_cast(path), "Ji Ning"), "am_onyx")
            self.assertEqual(text.count("Ji Ning"), 1)

    def test_aliases_only_point_earlier_and_genders_come_back(self):
        reply = json.dumps({"Lord of Cui Palace": {"same_as": "Lord Cui", "gender": "male"},
                            "Lord Cui": {"same_as": "Lord of Cui Palace", "gender": "Male"},
                            "Ning": {"same_as": "ji ning"}, "Yu Wei": {"same_as": None, "gender": "female"},
                            "Bao": {"same_as": "Nobody", "gender": "robot"}})
        lines = [{"speaker": "Lord Cui", "text": "Wake up."}, {"speaker": "Lord of Cui Palace", "text": "Hm."}]
        aliases, genders = script.identify_new_speakers(
            FakeClient(reply), ["m"], ["Lord Cui", "Lord of Cui Palace", "Ning", "Yu Wei", "Bao"], {"Ji Ning"}, lines)
        self.assertEqual(aliases, {"Lord of Cui Palace": "Lord Cui", "Ning": "Ji Ning"})
        self.assertEqual(genders, {"Lord of Cui Palace": "male", "Lord Cui": "male", "Yu Wei": "female"})

    def test_identify_failure_means_nothing_learned(self):
        self.assertEqual(script.identify_new_speakers(FakeClient(RuntimeError("down")), ["m"], ["A"], {"B"}, []),
                         ({}, {}))

    def test_misspelt_chinese_names_are_aliases(self):
        found = script.misspelt_names(["Lin Xiaododng", "Qin Xinghuan", "Lin Ming", "Tian Mingzii"],
                                      ["Lin Xiaodong", "Qin Xingxuan", "Lin Ming", "Tian Mingzi"])
        self.assertEqual(found, {"Lin Xiaododng": "Lin Xiaodong", "Tian Mingzii": "Tian Mingzi"})

    def test_gender_by_name_then_majority(self):
        lines = [{"speaker": "Yu Wei", "gender": "unknown"}, {"speaker": "Yu Wei", "gender": "female"},
                 {"speaker": "Yu Wei", "gender": "female"}, {"speaker": "Yu Wei", "gender": "male"},
                 {"speaker": "Unknown female", "gender": "male"}, {"speaker": "Bai", "gender": "unknown"}]
        self.assertEqual(script.speaker_genders(lines),
                         {"Yu Wei": "female", "Unknown female": "female", "Bai": "unknown"})

    def test_women_get_female_voices_even_if_first_line_unsure(self):
        cast = {}
        lines = [{"speaker": "Yu Wei", "gender": "unknown"}, {"speaker": "Yu Wei", "gender": "female"},
                 {"speaker": "Ji Ning", "gender": "male"}]
        script.cast_speakers(cast, lines, "bm_george")
        self.assertEqual(script.voice_gender(script.voice_for(cast, "Yu Wei")), "female")
        self.assertEqual(script.voice_gender(script.voice_for(cast, "Ji Ning")), "male")

    def test_wrong_gender_voice_is_reported_not_changed(self):
        cast = {script.speaker_key(n): (n, v) for n, v in
                [(script.NARRATOR, "bm_george"), ("Yu Wei", "bm_lewis"), ("Ji Ning", "am_adam")]}
        self.assertEqual(script.gender_mismatches(cast, {"Yu Wei": "female", "Ji Ning": "male"}),
                         [("Yu Wei", "female", "bm_lewis")])
        self.assertEqual(cast[script.speaker_key("Yu Wei")][1], "bm_lewis")

    def test_alias_shares_a_voice(self):
        cast = {}
        script.cast_speakers(cast, [{"speaker": "Lord Cui"}, {"speaker": "Lord of Cui Palace"}], "bm_george")
        cast[script.speaker_key("Lord of Cui Palace")] = ("Lord of Cui Palace", "lord cui")
        self.assertEqual(script.voice_for(cast, "Lord of Cui Palace"), script.voice_for(cast, "Lord Cui"))
        cast[script.speaker_key("Lord Cui")] = ("Lord Cui", "Lord of Cui Palace")   # a loop: narrator voice
        self.assertEqual(script.voice_for(cast, "Lord Cui"), "bm_george")

    def test_plan_uses_voices_pauses_and_speech_rules(self):
        _, lines, _ = self.script(FIRST, SECOND)
        cast = {}
        script.cast_speakers(cast, lines, "bm_george")
        plan = script.plan_script(lines, cast, ["Chapter one"], textprep.Fixes(say_as={"Cui": "Tsway"}))
        self.assertEqual(plan[0], ("bm_george", 1.0, "Chapter one"))
        self.assertEqual(plan[2][1], 1.05)                       # 'angry shout' is a little faster
        spoken = [item[2] for item in plan if not isinstance(item, int)]
        self.assertIn("Tsway", " ".join(spoken))                 # fixes file respellings still apply
        self.assertIn(textprep.SCENE_PAUSE_MS, plan)
        self.assertNotIsInstance(plan[-1], int)

    def test_delivery_picks_how_much_emotion(self):
        self.assertEqual(script.delivery_exaggeration("angry shout"), 0.9)
        self.assertEqual(script.delivery_exaggeration("laughing"), 0.75)
        self.assertEqual(script.delivery_exaggeration("trembling whisper"), 0.7)
        for calm in ("calm", "", None, "matter-of-fact"):
            self.assertIsNone(script.delivery_exaggeration(calm))

    def test_expressive_voice_round_trip(self):
        voice = script.expressive_voice("bm_lewis", 0.75)
        self.assertEqual(script.parse_expressive_voice(voice), ("bm_lewis", 0.75))
        self.assertIsNone(script.parse_expressive_voice("bm_lewis"))

    def test_only_emotional_quotes_go_to_chatterbox(self):
        _, lines, _ = self.script(FIRST, SECOND)
        cast = {}
        script.cast_speakers(cast, lines, "bm_george")
        fixes = textprep.Fixes()
        plain = script.plan_script(lines, cast, [], fixes)
        self.assertFalse(any(script.parse_expressive_voice(i[0]) for i in plain if not isinstance(i, int)))
        plan = script.plan_script(lines, cast, [], fixes, expressive=True)
        expressive = [i for i in plan if not isinstance(i, int) and script.parse_expressive_voice(i[0])]
        self.assertEqual([i[2] for i in expressive], ["Faster!"])              # the 'angry shout' only
        kokoro_voice, exaggeration = script.parse_expressive_voice(expressive[0][0])
        self.assertEqual((kokoro_voice, exaggeration, expressive[0][1]),
                         (script.voice_for(cast, "Unknown male"), 0.9, 1.0))  # the character's own voice
        self.assertEqual(len(plan), len(plain))                               # same pauses and pieces

    def test_colab_chat_looks_like_the_openai_client(self):
        asked = []

        class FakeAI:
            def generate_text(self, prompt, model_name=None):
                asked.append((prompt, model_name))
                return '{"q1": {"speaker": "Lin Ming"}}'
        client = script.ColabChat(ai=FakeAI())
        reply = client.chat.completions.create(model="google/gemini-x", temperature=0.1,
                                               messages=[{"role": "user", "content": "who speaks?"}])
        self.assertEqual(reply.choices[0].message.content, '{"q1": {"speaker": "Lin Ming"}}')
        self.assertEqual(asked, [("who speaks?", "google/gemini-x")])


class BlendTests(unittest.TestCase):
    def test_parse_voice_normalises_weights(self):
        self.assertEqual(script.audio.parse_voice("bm_lewis"), [("bm_lewis", 1.0)])
        self.assertEqual(script.audio.parse_voice("bm_lewis*3+am_onyx*1"), [("bm_lewis", 0.75), ("am_onyx", 0.25)])
        self.assertEqual(script.audio.parse_voice("bf_emma+af_sky"), [("bf_emma", 0.5), ("af_sky", 0.5)])
        with self.assertRaises(ValueError):
            script.audio.parse_voice("bm_lewis*-1")

    def test_blend_gender_and_accent(self):
        self.assertEqual(script.voice_gender("bm_lewis*0.6+am_onyx*0.4"), "male")
        self.assertIsNone(script.voice_gender("bm_lewis*0.5+bf_emma*0.5"))   # mixed: not a clear gender
        self.assertEqual(script.audio.kokoro_lang("bm_lewis*0.6+am_onyx*0.4"), "en-gb")

    def test_blend_is_weighted_sum_of_styles(self):
        import numpy as np

        class Engine:
            def get_voice_style(self, name):
                return np.full(3, {"bm_lewis": 1.0, "am_onyx": 0.0}[name], dtype=np.float32)
        self.assertEqual(script.audio.kokoro_voice(Engine(), "bm_lewis"), "bm_lewis")
        self.assertTrue(np.allclose(script.audio.kokoro_voice(Engine(), "bm_lewis*0.6+am_onyx*0.4"), 0.6))

    def test_new_characters_get_blends_once_plain_voices_are_taken(self):
        lines = [{"speaker": f"Man {i}", "gender": "male"} for i in range(13)]
        cast = {}
        script.cast_speakers(cast, lines, "bm_george")
        voices = [script.voice_for(cast, f"Man {i}") for i in range(13)]
        self.assertEqual(len(set(voices)), 13)                               # nobody shares
        self.assertEqual(voices[:11], script.MALE_VOICES)
        self.assertTrue(all("+" in v and script.voice_gender(v) == "male" for v in voices[11:]))
        self.assertNotIn("bm_george", " ".join(voices))                      # never the narrator


if __name__ == "__main__":
    unittest.main()
