"""Audiobook scripts: which character speaks each quote, so each speaker gets a voice.

The code splits every paragraph into narration and quoted speech itself, so the book's
words are never changed. An LLM is only asked who speaks each quote, their gender and
how it is said. A script is a list of lines {"p", "speaker", "gender", "text", "delivery",
"pause_after_ms"} ("p" is the paragraph's index in the cleaned chapter), cached as
editable JSON; speakers get voices in an editable cast file (<book>.cast.txt).

The LLM is any OpenAI-compatible chat endpoint (default: OmniRoute on this machine).
The API key comes from the LLM_API_KEY environment variable or a key file, never code.
"""
import json
import os
import re
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import audio
import pinyin
import textprep

NARRATOR = "NARRATOR"
SCRIPT_VERSION = "2"            # bump when the prompt or line format changes, so scripts are re-made
PIECE_CHARS = 3500              # characters of story sent per request
LLM_TIMEOUT_S = 150             # per request; a stalled request moves on to the next model
RETRY_WAITS_S = (60, 180, 600)  # when no model answers (outage, rate limit): wait, then try them all again
MAX_UNPLACED_SHARE = 0.2        # a script with more quotes than this left unplaced isn't cached, so it is retried
INSIDE_PAUSE_MS = 250           # between narration and speech within a paragraph
PARAGRAPH_END_MS = 600          # after a paragraph
TRAILING_EXTRA_MS = 250         # more after a line trailing off ('…', '—')
DEFAULT_PAUSE_MS = 350

DEFAULT_LLM_URL = "http://127.0.0.1:20128/v1"     # OmniRoute
DEFAULT_LLM_MODEL = "ddgw/tinfoil/gpt-oss-120b"   # free; fast with good speaker attribution (see WORKLOG)
# Fallbacks from other providers: on the Martial World run (2026-12-10) the ddgw gateway rate-limited
# every ddgw model at once for hours, so a ddgw fallback didn't help. Both answered in ~2 s, correctly.
FALLBACK_LLM_MODELS = "claude-codex-free,auto/best-free"

PROMPT = """Below are numbered paragraphs from a novel. Each piece of quoted speech is marked
with an id like <q7> just before it. For every marked quote, say who speaks it.

Return ONLY a JSON object mapping each quote id to
{"speaker": the character's name as the book uses it,
 "gender": "male", "female" or "unknown",
 "delivery": two or three words on how it is said (e.g. "calm", "angry shout", "whisper")}

Rules:
- Use the name the book uses for the character (e.g. "Ji Ning", "Lord Cui"), the same name every time.
- An unnamed speaker is "Unknown male" or "Unknown female".
- A quote that is not speech or thought (a title, a sign, a word in quotes inside narration) is "NARRATOR".
- Work out who speaks from the dialogue tags and the turn-taking of the conversation.
{known}
Paragraphs:
{paragraphs}"""

QUOTE = re.compile(r'“[^”]*(?:”|$)|"[^"]*(?:"|$)')
QUOTE_MARKS = re.compile(r'[“”"]')


# ---------- Splitting ----------

def split_quotes(paragraph):
    """Split a paragraph into [(start, end, is_quote)] spans covering all of it.

    Quotes run from an opening mark to the closing one, or to the end of the paragraph
    when speech carries on into the next. Narration that is only punctuation (', ' between
    two quotes) joins the span before it.
    """
    spans, pos = [], 0
    for m in QUOTE.finditer(paragraph):
        if m.start() > pos:
            spans.append([pos, m.start(), False])
        spans.append([m.start(), m.end(), True])
        pos = m.end()
    if pos < len(paragraph):
        spans.append([pos, len(paragraph), False])
    kept, carry = [], None   # carry: start of leading punctuation, given to the first real span
    for start, end, is_quote in spans:
        if not is_quote and not re.search(r"\w", paragraph[start:end]):
            if kept:
                kept[-1][1] = end
            elif carry is None:
                carry = start
            continue
        kept.append([start if carry is None else carry, end, is_quote])
        carry = None
    if not kept:   # nothing but punctuation
        kept = [[0, len(paragraph), False]]
    return [tuple(span) for span in kept]


def chapter_segments(paragraphs):
    """Every span of the chapter as {"p", "start", "end", "q": quote id or None}, plus scene breaks."""
    segments, count = [], 0
    for p, paragraph in enumerate(paragraphs):
        if paragraph == textprep.SCENE_BREAK:
            segments.append({"p": p, "scene_break": True})
            continue
        for start, end, is_quote in split_quotes(paragraph):
            qid = None
            if is_quote:
                count += 1
                qid = f"q{count}"
            segments.append({"p": p, "start": start, "end": end, "q": qid})
    return segments


def marked_paragraph(paragraph, segments):
    """The paragraph with '<q7> ' before each quote, as the model sees it."""
    out = []
    for seg in segments:
        text = paragraph[seg["start"]:seg["end"]]
        out.append(f"<{seg['q']}> {text}" if seg["q"] else text)
    return "".join(out)


# ---------- LLM ----------

COLAB_LLM = "colab"   # --llm-url colab: Colab's built-in Gemini, no key (free with Colab Pro)


class ColabChat:
    """Colab's built-in models (google.colab.ai) behind the client.chat.completions.create(...)
    call the OpenAI client has, so scripts can be written in a Colab notebook with no API key."""

    def __init__(self, ai=None):
        if ai is None:
            from google.colab import ai   # only exists inside Colab
        self.ai = ai
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, model, messages, **_):
        text = self.ai.generate_text("\n\n".join(m["content"] for m in messages), model_name=model)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


def llm_client(base_url, key_file=None):
    """OpenAI-compatible chat client; the key comes from LLM_API_KEY or `key_file`.
    `colab` instead uses Colab's built-in models (ColabChat)."""
    if base_url == COLAB_LLM:
        return ColabChat()
    from openai import OpenAI
    key = os.environ.get("LLM_API_KEY", "")
    if key_file:
        key = Path(key_file).expanduser().read_text(encoding="utf-8").strip()
    # no client retries: script_chapter tries the next model instead
    return OpenAI(base_url=base_url, api_key=key or "none", timeout=LLM_TIMEOUT_S, max_retries=0)


def json_object(reply):
    """The JSON object in a model reply (code fences and chatter around it are ignored)."""
    start, end = reply.find("{"), reply.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in reply")
    found = json.loads(reply[start:end + 1])
    if not isinstance(found, dict):
        raise ValueError("reply is not an object")
    return found


def parse_speakers(reply):
    """{quote id: {speaker, gender, delivery}} from a model reply."""
    return {str(k).strip("<> "): v for k, v in json_object(reply).items() if isinstance(v, dict)}


def ask_for_speakers(client, model, numbered_paragraphs, known_speakers):
    """Ask the model who speaks each marked quote."""
    known = (f"- Characters already in this book (reuse these names): {', '.join(sorted(known_speakers))}\n"
             if known_speakers else "")
    reply = client.chat.completions.create(
        model=model, temperature=0.1,
        messages=[{"role": "user",
                   "content": PROMPT.replace("{known}", known).replace("{paragraphs}", numbered_paragraphs)}],
    )
    return parse_speakers(reply.choices[0].message.content or "")


def tidy_speaker(found):
    """(speaker, gender, delivery) from one model answer, with safe defaults."""
    speaker = " ".join(str(found.get("speaker") or "").split())[:60] or NARRATOR
    if speaker.upper() == NARRATOR:
        speaker = NARRATOR
    gender = str(found.get("gender", "")).lower()
    return speaker, gender if gender in ("male", "female") else "unknown", str(found.get("delivery", ""))[:40]


# ---------- Chapters ----------

def pieces(paragraphs, limit=PIECE_CHARS):
    """Group paragraph indexes into requests of about `limit` characters, never across a scene break."""
    groups, current, size = [], [], 0
    for i, paragraph in enumerate(paragraphs):
        if paragraph == textprep.SCENE_BREAK:
            if current:
                groups.append(current)
            current, size = [], 0
            continue
        if current and size + len(paragraph) > limit:
            groups.append(current)
            current, size = [], 0
        current.append(i)
        size += len(paragraph)
    if current:
        groups.append(current)
    return groups


def attribute_quotes(client, models, paragraphs, segments, known_speakers, sleep=None):
    """{quote id: (speaker, gender, delivery)} for the chapter; returns (speakers, quotes left unknown).

    When no model answers a piece at all, waits (RETRY_WAITS_S) and asks again, so a short
    outage or rate limit on the free models doesn't leave a chapter narrated.
    """
    by_p = {}
    for seg in segments:
        if not seg.get("scene_break"):
            by_p.setdefault(seg["p"], []).append(seg)
    speakers, groups = {}, pieces(paragraphs)
    for n, group in enumerate(groups, 1):
        wanted = {seg["q"] for p in group for seg in by_p.get(p, []) if seg["q"]}
        if not wanted:
            continue
        numbered = "\n\n".join(f"[{p}] {marked_paragraph(paragraphs[p], by_p[p])}" for p in group)
        for wait in (0, *RETRY_WAITS_S):
            if wait:
                print(f"      no model answered; trying again in {wait}s", flush=True)
                (sleep or time.sleep)(wait)
            answered = False
            for model in models:
                print(f"      piece {n}/{len(groups)}: {len(wanted)} quotes, {model}", flush=True)
                try:
                    found = ask_for_speakers(client, model, numbered, known_speakers)
                except Exception as err:   # network, rate limit or bad JSON: try the next model
                    print(f"      {model}: {type(err).__name__}: {str(err)[:120]}", flush=True)
                    continue
                answered = True
                got = {q: tidy_speaker(found[q]) for q in wanted if q in found}
                for q, value in got.items():
                    speakers.setdefault(q, value)
                known_speakers.update(s for s, _, _ in got.values() if s != NARRATOR and not s.startswith("Unknown"))
                if len(got) >= 0.9 * len(wanted):
                    break
            if answered:
                break
    total = sum(1 for seg in segments if seg.get("q"))
    return speakers, total - len(speakers)


def pause_after(text, last_in_paragraph):
    pause = PARAGRAPH_END_MS if last_in_paragraph else INSIDE_PAUSE_MS
    return pause + (TRAILING_EXTRA_MS if re.search(r"(…|\.\.\.|—)\W*$", text) else 0)


def build_lines(paragraphs, segments, speakers):
    """Script lines from the spans and the speakers found, joining neighbours with the same speaker.

    Text is always the book's own words (quote marks removed); unattributed quotes are narrated.
    """
    lines = []
    for seg in segments:
        if seg.get("scene_break"):
            lines.append({"p": seg["p"], "scene_break": True})
            continue
        speaker, gender, delivery = speakers.get(seg["q"], (NARRATOR, "unknown", "")) if seg["q"] else \
            (NARRATOR, "unknown", "")
        prev = lines[-1] if lines else None
        if prev and not prev.get("scene_break") and prev["p"] == seg["p"] and prev["speaker"] == speaker:
            prev["end"] = seg["end"]          # same speaker continues: one line
            continue
        lines.append({"p": seg["p"], "start": seg["start"], "end": seg["end"], "speaker": speaker,
                      "gender": gender, "delivery": delivery})
    for i, line in enumerate(lines):
        if line.get("scene_break"):
            continue
        text = QUOTE_MARKS.sub("", paragraphs[line["p"]][line.pop("start"):line.pop("end")])
        line["text"] = " ".join(text.split())
        nxt = lines[i + 1] if i + 1 < len(lines) else None
        line["pause_after_ms"] = pause_after(line["text"], not nxt or nxt["p"] != line["p"])
    return [line for line in lines if line.get("scene_break") or re.search(r"\w", line["text"])]


def script_chapter(client, models, paragraphs, known_speakers, sleep=None):
    """Script one cleaned chapter. Returns (lines, quotes whose speaker wasn't found)."""
    segments = chapter_segments(paragraphs)
    speakers, unknown = attribute_quotes(client, models, paragraphs, segments, known_speakers, sleep)
    return build_lines(paragraphs, segments, speakers), unknown


def script_path(script_dir, number, paragraphs, model):
    """Cache file for a chapter's script; changes when its text, the model or the prompt changes."""
    digest = audio.text_digest(SCRIPT_VERSION, model, *paragraphs)
    return script_dir / f"ch{number:05d}-{digest}.json"


def load_or_make_script(client, models, script_dir, number, paragraphs, known_speakers):
    """Return (lines, unattributed quotes, made now?) for a chapter, using the cached script when up to date."""
    path = script_path(script_dir, number, paragraphs, models[0])
    if path.exists():
        lines = json.loads(path.read_text(encoding="utf-8"))
        known_speakers.update(line["speaker"] for line in lines if line.get("speaker", NARRATOR) != NARRATOR)
        return lines, None, False
    for stale in script_dir.glob(f"ch{number:05d}-*.json"):
        stale.unlink()
    lines, unknown = script_chapter(client, models, paragraphs, known_speakers)
    quotes = sum(1 for seg in chapter_segments(paragraphs) if seg.get("q"))
    if unknown > max(2, MAX_UNPLACED_SHARE * quotes):   # the LLM mostly failed: use it, but ask again next run
        print(f"      warning: {unknown} of {quotes} quotes have no speaker; read by the narrator, "
              "and this chapter's script will be made again on the next run", flush=True)
        return lines, unknown, True
    script_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(lines, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    return lines, unknown, True


# ---------- Casting ----------

# Kokoro v1.0 voices, British first so characters sit naturally beside a British narrator
MALE_VOICES = ["bm_lewis", "bm_daniel", "am_michael", "bm_fable", "am_adam", "am_eric", "am_liam", "am_onyx",
               "am_echo", "am_puck", "am_fenrir"]
FEMALE_VOICES = ["bf_emma", "bf_isabella", "bf_alice", "bf_lily", "af_heart", "af_bella", "af_nicole",
                 "af_sarah", "af_nova", "af_sky", "af_river", "af_kore", "af_aoede", "af_jessica"]


def speaker_key(name):
    """Speakers compare case-insensitively ('JI NING' is 'Ji Ning')."""
    return " ".join(name.split()).casefold()


def load_cast(path):
    """Read a cast file: 'Speaker = voice' per line, '#' comments. Returns {speaker key: (name, voice)}."""
    cast = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if "=" in line:
                name, voice = (part.strip() for part in line.split("=", 1))
                if name and voice:
                    cast[speaker_key(name)] = (name, voice)
    return cast


def speaker_genders(lines):
    """{speaker: "male" | "female" | "unknown"}: a name saying so ("Unknown female") decides,
    else the majority of the gender the LLM gave each of their lines."""
    votes = {}
    for line in lines:
        if line.get("speaker") and line["speaker"] != NARRATOR:
            votes.setdefault(line["speaker"], Counter())[line.get("gender", "unknown")] += 1
    genders = {}
    for name, counts in votes.items():
        words = name.lower().split()
        if "female" in words or "woman" in words:
            genders[name] = "female"
        elif "male" in words or "man" in words:
            genders[name] = "male"
        elif counts["male"] != counts["female"]:
            genders[name] = "male" if counts["male"] > counts["female"] else "female"
        else:
            genders[name] = "unknown"
    return genders


def voice_gender(voice):
    """'male' or 'female' for a Kokoro voice name (bm_/am_ male, bf_/af_ female) or a blend of one
    gender's voices, else None."""
    try:
        names = [name for name, _ in audio.parse_voice(voice or "")]
    except ValueError:
        return None
    found = {m[1] if (m := re.match(r"^[a-z]([mf])_", name)) else None for name in names}
    return {"m": "male", "f": "female"}.get(found.pop()) if len(found) == 1 else None


BLEND_SHARE = 0.6   # a blend is 60% of one voice and 40% of another: distinct from both, still natural


def voice_pool(gender, narrator_voice):
    """Voices for a new character of `gender`, plain voices first, then two-voice blends of them, so
    every character can have a voice of their own (Kokoro has only 11 male English voices)."""
    plain = [v for v in (FEMALE_VOICES if gender == "female" else MALE_VOICES) if v != narrator_voice]
    blends = [f"{a}*{BLEND_SHARE}+{b}*{round(1 - BLEND_SHARE, 2)}"
              for i, a in enumerate(plain) for b in plain[i + 1:]]
    return plain + blends


def gender_mismatches(cast, genders):
    """[(speaker, gender, voice)] where a speaker's voice is the other gender's."""
    wrong = []
    for name, gender in genders.items():
        voice = voice_for(cast, name) if speaker_key(name) in cast else None
        if gender in ("male", "female") and voice_gender(voice) not in (None, gender):
            wrong.append((name, gender, voice))
    return wrong


def cast_speakers(cast, lines, narrator_voice, genders=None):
    """Give every new speaker in `lines` a voice from the male or female voices, by their gender.

    `genders` ({speaker: gender}) defaults to speaker_genders(lines). Returns [(name, voice, note)]
    added. Speakers already in the cast keep their voice, always; the narrator's voice is never
    given to a character. A speaker of unknown gender gets a male voice, noted for checking.
    """
    genders = genders or speaker_genders(lines)
    added = []
    if speaker_key(NARRATOR) not in cast:
        cast[speaker_key(NARRATOR)] = (NARRATOR, narrator_voice)
        added.append((NARRATOR, narrator_voice, "narrator"))
    narrator_voice = voice_for(cast, NARRATOR)
    used = Counter(voice for _, voice in cast.values())
    for line in lines:
        name = line.get("speaker")
        if not name or speaker_key(name) in cast:
            continue
        gender = genders.get(name, "unknown")
        pool = voice_pool(gender, narrator_voice)
        voice = min(pool, key=lambda v: (used[v], pool.index(v)))   # least used: a voice of their own first
        cast[speaker_key(name)] = (name, voice)
        used[voice] += 1
        added.append((name, voice, gender if gender != "unknown" else "gender unknown - check"))
    return added


def voice_for(cast, speaker):
    """The voice for `speaker`. A cast entry may name another speaker instead of a voice
    ('Lord of Cui Palace = Lord Cui'), to give two names for one character the same voice."""
    narrator = cast[speaker_key(NARRATOR)][1]
    key, seen = speaker_key(speaker), set()
    while key in cast and key not in seen:
        seen.add(key)
        value = cast[key][1]
        if speaker_key(value) not in cast:
            return value
        key = speaker_key(value)
    return narrator


CAST_HEADER = """# Voice for each speaker. Edit freely; re-run convert to apply (scripts are kept).
# New speakers are added at the end; lines already here are never changed by the program.
# Kokoro voices: bm_ bf_ (British), am_ af_ (American); m = male, f = female.
# Blends make new voices: bm_lewis*0.6+am_onyx*0.4 (keep both voices the same gender).
# Two names for one character: put the other name instead of a voice (Lord of Cui Palace = Lord Cui).
"""


def append_cast(path, rows):
    """Add (name, voice or other name[, note]) rows to the end of the cast file, creating it if needed.

    Only appends, so voices already given, and anything the user edited, stay as they are.
    """
    if not rows:
        return
    text = "" if path.exists() else CAST_HEADER
    if path.exists() and not path.read_text(encoding="utf-8").endswith("\n"):
        text = "\n"
    text += "".join(f"{row[0]} = {row[1]}" + (f"  # {row[2]}" if len(row) > 2 and row[2] else "") + "\n"
                    for row in rows)
    with path.open("a", encoding="utf-8") as f:
        f.write(text)


# ---------- Same character, another name ----------

def one_edit_apart(a, b):
    """True when b is a with one letter added, dropped or changed."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    return a[i + 1:] == b[i + 1:] or a[i:] == b[i + 1:] or a[i + 1:] == b[i:]


def misspelt_names(new_names, earlier_names):
    """{new name: earlier name} for new names that are a typo of an earlier Chinese name.

    Seen in Martial World: the LLM wrote 'Lin Xiaododng' for Lin Xiaodong. A name counts as a
    typo when one word is one letter off the earlier name's word and is not valid pinyin while
    the earlier word is. Real look-alike names ('Xinghuan', 'Xingxuan') are both valid pinyin,
    so they are left to the LLM.
    """
    found = {}
    for new in new_names:
        for old in earlier_names:
            a, b = old.split(), new.split()
            if len(a) != len(b) or new == old:
                continue
            differ = [(x, y) for x, y in zip(a, b) if x.lower() != y.lower()]
            if (len(differ) == 1 and one_edit_apart(differ[0][0].lower(), differ[0][1].lower())
                    and pinyin.segment_pinyin(differ[0][0].lower())
                    and not pinyin.segment_pinyin(differ[0][1].lower())):
                found[new] = old
                break
    return found


IDENTIFY_PROMPT = """These speaker names are in an audiobook of a novel, earliest first:
{known}

These names are new in the latest chapter, with some of their lines:
{new}

For each new name answer two things:
- "same_as": is it another name for a character listed EARLIER in the first list (a title, surname,
  nickname or longer form, e.g. "Lord of Cui Palace" is "Lord Cui", "Ning" is "Ji Ning")? Give that
  earlier name exactly as written in the first list, or null if it is a different character. Only
  say so when the lines make it clear.
- "gender": "male" or "female" (from the name, the lines and what the book says), or "unknown".

Return ONLY a JSON object: {"<new name>": {"same_as": ..., "gender": ...}, ...}"""


def identify_new_speakers(client, models, new_names, known_names, lines):
    """Ask the LLM about new speakers; returns ({new name: earlier name}, {new name: gender}).

    `new_names` is in first-seen order; a new name may also match a new name seen before it
    in the same chapter. A name only ever points at an earlier one, so there are no loops.
    """
    if not new_names:
        return {}, {}
    said = {}
    for line in lines:
        if line.get("speaker") in new_names and len(said.setdefault(line["speaker"], [])) < 3:
            said[line["speaker"]].append(line["text"][:150])
    new = "\n".join(f"- {name}: " + " / ".join(said.get(name, [])) for name in new_names)
    candidates = sorted(known_names) + list(new_names)
    prompt = IDENTIFY_PROMPT.replace("{known}", "\n".join(f"- {name}" for name in candidates))
    prompt = prompt.replace("{new}", new)
    order = {speaker_key(name): i for i, name in enumerate(candidates)}   # known names count as earliest
    for model in models:
        try:
            reply = client.chat.completions.create(model=model, temperature=0,
                                                   messages=[{"role": "user", "content": prompt}])
            found = json_object(reply.choices[0].message.content or "")
        except Exception as err:   # no answer: everyone new gets their own voice, gender from their lines
            print(f"      {model}: {type(err).__name__}: {str(err)[:120]}", flush=True)
            continue
        aliases, genders = {}, {}
        for new_name, answer in found.items():
            if new_name not in new_names or not isinstance(answer, dict):
                continue
            target = speaker_key(str(answer.get("same_as") or ""))
            if target in order and order[target] < order[speaker_key(new_name)]:
                aliases[new_name] = candidates[order[target]]
            if str(answer.get("gender", "")).lower() in ("male", "female"):
                genders[new_name] = str(answer["gender"]).lower()
        return aliases, genders
    return {}, {}


def cached_scripts(script_dir, numbers=None):
    """{chapter number: lines} from the script cache (the newest file per chapter), optionally only `numbers`."""
    newest = {}
    for path in Path(script_dir).glob("ch*.json"):
        match = re.match(r"ch(\d+)-", path.name)
        number = int(match[1]) if match else None
        if number is None or (numbers is not None and number not in numbers):
            continue
        if number not in newest or path.stat().st_mtime > newest[number].stat().st_mtime:
            newest[number] = path
    return {n: json.loads(p.read_text(encoding="utf-8")) for n, p in sorted(newest.items())}


def cast_summary(cast, script_dir, numbers=None):
    """Every speaker in the cached scripts, most lines first:
    [(name, voice, voice's gender, gender from their lines, lines, first chapter, last chapter)]."""
    counts, chapters, spoken = Counter(), {}, []
    for number, lines in cached_scripts(script_dir, numbers).items():
        for line in lines:
            if line.get("speaker") and line["speaker"] != NARRATOR and not line.get("scene_break"):
                spoken.append(line)
                counts[line["speaker"]] += 1
                chapters.setdefault(line["speaker"], []).append(number)
    genders = speaker_genders(spoken)
    rows = []
    for name, count in counts.most_common():
        voice = voice_for(cast, name) if speaker_key(name) in cast else "?"
        rows.append((name, voice, voice_gender(voice) or "?", genders.get(name, "unknown"), count,
                     min(chapters[name]), max(chapters[name])))
    return rows


def format_cast_summary(rows):
    """The cast as a readable table, with voices of the wrong gender and shared voices pointed out."""
    out = [f"{'Character':28} {'Voice':26} {'Lines':>5}  Chapters"]
    users = {}
    for name, voice, voice_sex, sex, count, first, last in rows:
        note = "  (voice is the wrong gender)" if sex in ("male", "female") and voice_sex not in ("?", sex) else ""
        out.append(f"{name[:28]:28} {voice[:26]:26} {count:5}  {first}-{last}{note}")
        users.setdefault(voice, []).append(name)
    shared = [f"  {voice}: {', '.join(names)}" for voice, names in users.items() if len(names) > 1]
    if shared:
        out += ["", "Voices shared by more than one character:"] + shared
    return "\n".join(out) + "\n"


# ---------- Speaking ----------

SLOWER = re.compile(r"(?i)whisper|quiet|soft|slow|sad|solemn|grave|weak|tired|hesitant|dazed|confused")
FASTER = re.compile(r"(?i)shout|yell|angry|urgent|excited|frantic|panic|quick|fast|furious|roar")


def delivery_speed(delivery):
    """A small speed change for how a line is said: slower when quiet or sad, faster when urgent."""
    if FASTER.search(delivery or ""):
        return 1.05
    if SLOWER.search(delivery or ""):
        return 0.93
    return 1.0


# ---------- Expressive dialogue (Chatterbox) ----------
# Kokoro reads every line flatly. With --dialogue-engine chatterbox, a quote whose delivery shows
# emotion is spoken by Chatterbox instead, in a copy of the speaker's Kokoro voice, so the character
# keeps their voice and gains the feeling. Calm quotes and narration stay with Kokoro (fast, free).
EXPRESSIVE_PREFIX = "cb:"
STRONG = re.compile(r"(?i)shout|yell|scream|roar|furious|rage|angry|anger|bellow|howl")
LIVELY = re.compile(r"(?i)excit|laugh|triumph|glee|mock|sneer|taunt|arrogan|sarcas|frantic|panic|urgent|"
                    r"astonish|shock|disbelie|cold|icy|threat|menac")
TENDER = re.compile(r"(?i)sad|cry|sob|whisper|tremb|fear|afraid|plead|beg|grief|tear|desperat|pain|anguish")


def delivery_exaggeration(delivery):
    """How much emotion Chatterbox puts into a line (0.5 is its neutral), from the line's delivery;
    None for a calm line, which Kokoro reads."""
    if STRONG.search(delivery or ""):
        return 0.9
    if LIVELY.search(delivery or ""):
        return 0.75
    if TENDER.search(delivery or ""):
        return 0.7
    return None


def expressive_voice(voice, exaggeration):
    """The plan's voice for a line Chatterbox speaks: 'cb:<Kokoro voice to copy>:<exaggeration>'."""
    return f"{EXPRESSIVE_PREFIX}{voice}:{exaggeration}"


def parse_expressive_voice(voice):
    """(Kokoro voice, exaggeration) for an expressive voice; None for a plain Kokoro voice."""
    if not voice.startswith(EXPRESSIVE_PREFIX):
        return None
    name, _, exaggeration = voice[len(EXPRESSIVE_PREFIX):].rpartition(":")
    return name, float(exaggeration)


def plan_script(lines, cast, titles, fixes, speed=1.0, expressive=False):
    """Turn a script into [(voice, speed, text to speak) | ms of silence], titles first.

    Each line is spoken sentence by sentence (textprep.sentence_plan); `speed` is the base
    speed, nudged per line by its delivery. With `expressive`, emotional quotes get an
    expressive voice (Chatterbox, which has no speed setting).
    """
    narrator = voice_for(cast, NARRATOR)
    plan = []
    for title in titles:
        plan += [(narrator, speed, title), textprep.SCENE_PAUSE_MS]
    for line in lines:
        if line.get("scene_break"):
            if plan and isinstance(plan[-1], int):
                plan[-1] = max(plan[-1], textprep.SCENE_PAUSE_MS)
            continue
        text = textprep.speakable(textprep.calm_shouting(line["text"]), fixes)
        if not re.search(r"\w", text):
            continue
        voice, line_speed = voice_for(cast, line["speaker"]), round(speed * delivery_speed(line.get("delivery")), 3)
        exaggeration = delivery_exaggeration(line.get("delivery")) if expressive and voice != narrator else None
        if exaggeration is not None:
            voice, line_speed = expressive_voice(voice, exaggeration), 1.0
        plan += [item if isinstance(item, int) else (voice, line_speed, item)
                 for item in textprep.sentence_plan(text)]
        plan.append(int(line.get("pause_after_ms", DEFAULT_PAUSE_MS)))
    while plan and isinstance(plan[-1], int):
        plan.pop()
    return plan
