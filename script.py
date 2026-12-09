"""Audiobook scripts: an LLM splits a chapter into narration and dialogue lines with speakers.

A script is a list of lines {"p", "speaker", "gender", "text", "delivery", "pause_after_ms"},
one or more per paragraph ("p" is the paragraph's index in the cleaned chapter). Each
paragraph's lines are checked against the source text; if the model changed the story,
that paragraph falls back to plain narration. Scripts are cached as editable JSON, and
speakers are given voices in an editable cast file (<book>.cast.txt).

The LLM is any OpenAI-compatible chat endpoint (default: OmniRoute on this machine).
The API key comes from the LLM_API_KEY environment variable or a key file, never code.
"""
import difflib
import json
import os
import re
from collections import Counter
from pathlib import Path

import audio
import textprep

NARRATOR = "NARRATOR"
SCRIPT_VERSION = "1"            # bump when the prompt or line format changes, so scripts are re-made
PIECE_CHARS = 3500              # characters of story sent per request
MIN_MATCH = 0.97                # how closely a paragraph's lines must match its source text
PAUSE_RANGE = (150, 1500)       # allowed pause after a line, in ms
DEFAULT_PAUSE_MS = 350
LLM_TIMEOUT_S = 150             # per request; a stalled request moves on to the next model

DEFAULT_LLM_URL = "http://127.0.0.1:20128/v1"     # OmniRoute
DEFAULT_LLM_MODEL = "ddgw/tinfoil/gpt-oss-120b"   # free; fast with good speaker attribution (see WORKLOG)
FALLBACK_LLM_MODEL = "auto/best-free"

PROMPT = """You are preparing a novel for a multi-voice audiobook.
Below are numbered paragraphs. Split each paragraph into lines, in order:
narration lines (speaker "NARRATOR") and dialogue lines (speaker = the character's name).

Return ONLY a JSON array. Each item:
{"p": paragraph number, "speaker": "NARRATOR" or the character's name,
 "gender": "male", "female" or "unknown",
 "text": the exact words to speak,
 "delivery": two or three words on how it is said (e.g. "calm", "angry shout", "whisper"),
 "pause_after_ms": silence after the line, 150 to 1500}

Rules:
- Copy the text word for word. Do not rewrite, summarise, add or skip anything.
- Dialogue lines leave out the quotation marks; narration keeps everything else as written.
- Keep each paragraph's lines together and in order; every paragraph gets at least one line.
- Name the speaker the way the book does. Use "Unknown male" or "Unknown female" when unnamed.
- Thoughts in quotes or italics belong to the thinking character.
- Pauses: short (200-400) inside a paragraph, longer (500-900) at its end, 1000+ for dramatic beats.
{known}
Paragraphs:
{paragraphs}"""


# ---------- LLM ----------

def llm_client(base_url, key_file=None):
    """OpenAI-compatible chat client; the key comes from LLM_API_KEY or `key_file`."""
    from openai import OpenAI
    key = os.environ.get("LLM_API_KEY", "")
    if key_file:
        key = Path(key_file).expanduser().read_text(encoding="utf-8").strip()
    # no client retries: script_chapter tries the next model instead
    return OpenAI(base_url=base_url, api_key=key or "none", timeout=LLM_TIMEOUT_S, max_retries=0)


def parse_lines(reply):
    """The JSON array in a model reply (code fences and chatter around it are ignored)."""
    start, end = reply.find("["), reply.rfind("]")
    if start < 0 or end < start:
        raise ValueError("no JSON array in reply")
    lines = json.loads(reply[start:end + 1])
    if not isinstance(lines, list) or not all(isinstance(line, dict) for line in lines):
        raise ValueError("reply is not a list of lines")
    return lines


def ask_for_lines(client, model, paragraphs, first_index, known_speakers):
    """Ask the model to script `paragraphs` (numbered from first_index); returns its raw lines."""
    numbered = "\n\n".join(f"[{first_index + i}] {p}" for i, p in enumerate(paragraphs))
    known = (f"- Characters already in this book (reuse these names): {', '.join(known_speakers)}\n"
             if known_speakers else "")
    reply = client.chat.completions.create(
        model=model, temperature=0.2,
        messages=[{"role": "user", "content": PROMPT.replace("{known}", known).replace("{paragraphs}", numbered)}],
    )
    return parse_lines(reply.choices[0].message.content or "")


# ---------- Checking ----------

def comparable(text):
    """Text reduced to lower-case letters and digits, for comparing a script with its source."""
    return re.sub(r"[\W_]+", "", text.lower())


def matches_source(lines, paragraph):
    """True when the lines' text, joined, is (nearly) the paragraph's text."""
    said, source = comparable("".join(line["text"] for line in lines)), comparable(paragraph)
    if said == source:
        return True
    return difflib.SequenceMatcher(None, said, source, autojunk=False).ratio() >= MIN_MATCH


def tidy_line(raw, p):
    """One validated line, or None if the model's item is unusable."""
    text = str(raw.get("text", "")).strip()
    if not text:
        return None
    speaker = " ".join(str(raw.get("speaker") or NARRATOR).split()) or NARRATOR
    if speaker.upper() == NARRATOR:
        speaker = NARRATOR
    gender = str(raw.get("gender", "unknown")).lower()
    try:
        pause = int(raw.get("pause_after_ms", DEFAULT_PAUSE_MS))
    except (TypeError, ValueError):
        pause = DEFAULT_PAUSE_MS
    return {"p": p, "speaker": speaker, "gender": gender if gender in ("male", "female") else "unknown",
            "text": text, "delivery": str(raw.get("delivery", ""))[:40],
            "pause_after_ms": min(max(pause, PAUSE_RANGE[0]), PAUSE_RANGE[1])}


def narration(p, paragraph):
    """Fallback: the whole paragraph read by the narrator."""
    return {"p": p, "speaker": NARRATOR, "gender": "unknown", "text": paragraph,
            "delivery": "", "pause_after_ms": 700}


def checked_lines(raw_lines, paragraphs, first_index):
    """Lines for each paragraph, keeping the model's split only where it matches the source.

    Returns (lines, number of paragraphs that fell back to narration).
    """
    by_paragraph = {}
    for raw in raw_lines:
        try:
            p = int(raw.get("p"))
        except (TypeError, ValueError):
            continue
        if (line := tidy_line(raw, p)) is not None:
            by_paragraph.setdefault(p, []).append(line)
    lines, fallbacks = [], 0
    for i, paragraph in enumerate(paragraphs):
        p = first_index + i
        found = by_paragraph.get(p, [])
        if found and matches_source(found, paragraph):
            lines += found
        else:
            lines.append(narration(p, paragraph))
            fallbacks += 1
    return lines, fallbacks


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


def script_chapter(client, models, paragraphs, known_speakers):
    """Script one cleaned chapter. Returns (lines, paragraphs that fell back to narration).

    Each piece is tried with each model in turn; a piece no model can script is narrated.
    Scene breaks become {"p", "scene_break": true} entries.
    """
    lines, fallbacks = [], 0
    scripted = set()
    groups = pieces(paragraphs)
    for n, group in enumerate(groups, 1):
        texts = [paragraphs[i] for i in group]
        best = None
        for model in models:
            print(f"      piece {n}/{len(groups)} ({sum(map(len, texts)):,} chars): {model}", flush=True)
            try:
                got, missed = checked_lines(ask_for_lines(client, model, texts, group[0], known_speakers),
                                            texts, group[0])
            except Exception as err:   # network, rate limit or bad JSON: try the next model
                print(f"      {model}: {type(err).__name__}: {str(err)[:120]}", flush=True)
                continue
            if best is None or missed < best[1]:
                best = (got, missed)
            if missed <= len(group) // 10:   # good enough
                break
        if best is None:
            best = ([narration(group[0] + j, t) for j, t in enumerate(texts)], len(group))
        lines += best[0]
        fallbacks += best[1]
        scripted.update(group)
        known_speakers.update(line["speaker"] for line in best[0] if line["speaker"] != NARRATOR)
    for i, paragraph in enumerate(paragraphs):   # put scene breaks back in paragraph order
        if paragraph == textprep.SCENE_BREAK:
            lines.append({"p": i, "scene_break": True})
    lines.sort(key=lambda line: line["p"])       # stable: lines within a paragraph keep their order
    return lines, fallbacks


def script_path(script_dir, number, paragraphs, model):
    """Cache file for a chapter's script; changes when its text, the model or the prompt changes."""
    digest = audio.text_digest(SCRIPT_VERSION, model, *paragraphs)
    return script_dir / f"ch{number:05d}-{digest}.json"


def load_or_make_script(client, models, script_dir, number, paragraphs, known_speakers):
    """Return (lines, fallbacks, made now?) for a chapter, using the cached script when up to date."""
    path = script_path(script_dir, number, paragraphs, models[0])
    if path.exists():
        lines = json.loads(path.read_text(encoding="utf-8"))
        known_speakers.update(line["speaker"] for line in lines if line.get("speaker", NARRATOR) != NARRATOR)
        return lines, None, False
    for stale in script_dir.glob(f"ch{number:05d}-*.json"):
        stale.unlink()
    lines, fallbacks = script_chapter(client, models, paragraphs, known_speakers)
    script_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(lines, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    return lines, fallbacks, True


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


def cast_speakers(cast, lines, narrator_voice):
    """Give every new speaker in `lines` a voice, rotating through the male or female voices.

    Returns the names added. The narrator's voice is never given to a character.
    """
    cast.setdefault(speaker_key(NARRATOR), (NARRATOR, narrator_voice))
    used = Counter(voice for _, voice in cast.values())
    added = []
    for line in lines:
        name = line.get("speaker")
        if not name or speaker_key(name) in cast:
            continue
        female = line.get("gender") == "female" or "female" in name.lower()
        pool = [v for v in (FEMALE_VOICES if female else MALE_VOICES) if v != narrator_voice]
        voice = min(pool, key=lambda v: (used[v], pool.index(v)))   # least used, in pool order
        cast[speaker_key(name)] = (name, voice)
        used[voice] += 1
        added.append(name)
    return added


def write_cast(path, cast):
    """Write the cast file, narrator first, then speakers in the order they were cast."""
    rows = sorted(cast.values(), key=lambda row: row[0] != NARRATOR)
    width = max(len(name) for name, _ in rows)
    text = ["# Voice for each speaker. Edit freely; re-run convert to apply (scripts are kept).",
            "# Kokoro voices: bm_ bf_ (British), am_ af_ (American); m = male, f = female."]
    text += [f"{name:<{width}} = {voice}" for name, voice in rows]
    path.write_text("\n".join(text) + "\n", encoding="utf-8")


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


def plan_script(lines, cast, titles, fixes):
    """Turn a script into [(voice, speed factor, text to speak) | ms of silence], titles first."""
    narrator = cast[speaker_key(NARRATOR)][1]
    plan = []
    for title in titles:
        plan += [(narrator, 1.0, title), textprep.SCENE_PAUSE_MS]
    for line in lines:
        if line.get("scene_break"):
            if plan and isinstance(plan[-1], int):
                plan[-1] = max(plan[-1], textprep.SCENE_PAUSE_MS)
            continue
        voice = cast.get(speaker_key(line["speaker"]), (None, narrator))[1]
        text = textprep.speakable(textprep.calm_shouting(line["text"]), fixes)
        if not re.search(r"\w", text):
            continue
        for i, chunk in enumerate(textprep.chunk_text(text, textprep.MAX_CHARS)):
            if i:
                plan.append(textprep.PARAGRAPH_PAUSE_MS)
            plan.append((voice, delivery_speed(line.get("delivery")), chunk))
        plan.append(int(line.get("pause_after_ms", DEFAULT_PAUSE_MS)))
    while plan and isinstance(plan[-1], int):
        plan.pop()
    return plan

