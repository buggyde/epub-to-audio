#!/usr/bin/env python3
"""Turn an EPUB into M4B audiobooks with a local Ollama speech model.

  check    reads the EPUB and writes, next to it:
             <book>.fixes.txt    rule profile, pronunciations and skip rules you can edit
             <book>.check.txt    report of problems found and text removed
             <book>.cleaned.txt  exactly what will be read aloud
  pronounce (optional) an LLM suggests respellings for unusual names, added to the fixes file
  script   (optional) an LLM splits each chapter into narration and dialogue lines with
           speakers, written to <book>.scripts/ and <book>.cast.txt (speaker = voice), both editable
  convert  speaks the book (with --script: one voice per speaker) and writes the audiobook in parts (default 100 chapters
           each). Re-run the same command to resume; finished parts are kept.

Requires ffmpeg + ffprobe on PATH and `pip install -r requirements.txt`.
"""
import argparse
import os
import shutil
import sys
import time
from collections import Counter
from pathlib import Path

from ebooklib import epub

import audio
import pinyin
import profiles
import listen
import package
import pronounce
import recheck
import script
import textprep

WORDS_PER_MINUTE = 155


# ---------- Shared ----------

def load_book(epub_path):
    """Return (book, title, author, chapters, skipped)."""
    book = epub.read_epub(str(epub_path))
    title, author = textprep.read_metadata(book)
    chapters, skipped = textprep.read_chapters(book)
    chapters, repeats = textprep.drop_identical_chapters(chapters)
    skipped += [(title, "word-for-word repeat of an earlier chapter") for title, _ in repeats]
    if not chapters:
        sys.exit("No readable chapters found in this EPUB.")
    return book, title or epub_path.stem, author, chapters, skipped


def fixes_path_for(args):
    return args.fixes or args.epub.with_name(args.epub.stem + ".fixes.txt")


def load_or_create_fixes(path, title, chapters, forced_profile=None):
    """Load the fixes file, first writing one (detected profile, name suggestions) if it is missing."""
    if not path.exists():
        name, reason = (forced_profile, "set with --profile") if forced_profile else profiles.detect_profile(chapters)
        profile = profiles.PROFILES[name]
        suggestions = (pinyin.suggest_pronunciations([textprep.clean_chapter(c, profile) for c in chapters])
                       if profile.pinyin_names else [])
        broken = [(word, textprep.guess_spelling(word), count)
                  for word, count in textprep.broken_words(chapters).most_common()]
        textprep.write_fixes_file(path, title, name, reason, list(profiles.PROFILES), suggestions, broken)
        guessed = sum(1 for _, guess, _ in broken if guess)
        print(f"Wrote {path.name}: profile '{name}' ({reason}), {len(suggestions)} name respellings"
              + (f", {len(broken)} broken words ({guessed} guessed)" if broken else "") + ".")
    try:
        return textprep.load_fixes(path)
    except ValueError as err:
        sys.exit(f"Problem in fixes file: {err}")


def resolve_profile(args, fixes, chapters):
    """The rule profile: --profile, else the fixes file's @profile line, else detected."""
    name = args.profile or fixes.profile or profiles.detect_profile(chapters)[0]
    if name not in profiles.PROFILES:
        sys.exit(f"Unknown profile '{name}' - use one of: {', '.join(profiles.PROFILES)}")
    return profiles.PROFILES[name]


def prepare(args):
    """Load the book, fixes and profile, and apply the fixes file's chapter skips.

    Returns (book, title, author, chapters, skipped, fixes, profile).
    """
    book, title, author, chapters, skipped = load_book(args.epub)
    fixes = load_or_create_fixes(fixes_path_for(args), title, chapters, args.profile)
    profile = resolve_profile(args, fixes, chapters)
    chapters, user_skipped = textprep.skip_chapters(chapters, fixes)
    return book, title, author, chapters, skipped + user_skipped, fixes, profile


def parse_range(value, count):
    """'5' or '1-100' -> (first, last), 1-based and inclusive, within 1..count."""
    try:
        first, _, last = value.partition("-")
        first, last = int(first), int(last or first)
    except ValueError:
        sys.exit(f"--chapters must look like 5 or 1-100, not {value!r}")
    if not 1 <= first <= last <= count:
        sys.exit(f"--chapters must be within 1-{count}")
    return first, last


def hours(words):
    return words / WORDS_PER_MINUTE / 60


# ---------- check ----------

def speech_texts(cleaned, fixes):
    """Text to speak for each cleaned chapter, announcing each new Book/Volume."""
    starts = textprep.section_starts(cleaned)
    return [textprep.speech_text(c, fixes, start) for c, start in zip(cleaned, starts)]


def write_cleaned_text(path, cleaned, texts):
    with path.open("w", encoding="utf-8") as out:
        for number, (chapter, text) in enumerate(zip(cleaned, texts), 1):
            out.write(f"\n\n==== [{number}] {textprep.full_title(chapter)} ====\n\n{text}")


def report_lines(title, author, chapters, cleaned, texts, skipped, fixes, fixes_path, profile):
    """Build the check report as a list of lines."""
    words = sum(len(p.split()) for c in cleaned for p in c.paragraphs)
    requests = sum(isinstance(item, str) for t in texts for item in textprep.plan_speech(t))
    lines = [f"Check report: {title}",
             f"Author: {author or 'not set in the EPUB - pass --author when converting'}",
             f"Rules: '{profile.name}' profile - {profile.description}",
             "       (change with the @profile line in the fixes file)",
             "",
             f"Chapters to read: {len(cleaned)}",
             f"Skipped: {', '.join(f'{name} ({why})' for name, why in skipped) or 'nothing'}",
             f"Words: {words:,} - about {hours(words):,.0f} hours of audio, {requests:,} speech requests",
             f"Fixes file: {fixes_path.name} ({len(fixes.say_as)} pronunciations, {len(fixes.drops)} skip rules)",
             ""]

    missing, repeated = textprep.numbering_problems(cleaned)
    odd = textprep.unusual_characters(cleaned)
    shortest = sorted(cleaned, key=lambda c: sum(map(len, c.paragraphs)))[:5]
    empty = [why.split(": ", 1)[1] for _, why in skipped if why.startswith(textprep.EMPTY_CHAPTER)]
    broken = textprep.broken_words(chapters)
    unfixed = {w: n for w, n in broken.items() if w not in fixes.say_as}
    lines += ["PROBLEMS TO LOOK AT",
              f"  Empty chapters (text missing from the EPUB): {'; '.join(empty) or 'none'}",
              f"  Broken characters ('?' for a lost letter): "
              + (f"{sum(broken.values()):,} in {len(broken)} words, {len(unfixed)} words still unfixed"
                 f" - see the fixes file" if broken else "none"),
              f"  Missing chapter numbers: {', '.join(map(str, missing[:50])) or 'none'}",
              f"  Chapter numbers used twice: {', '.join(repeated[:50]) or 'none'}"]
    lines += [f"  Odd characters in '{t}': ...{s}..." for t, s in odd[:20]] or ["  Odd characters: none"]
    lines += ["  Shortest chapters (check nothing is cut off):"]
    lines += [f"    {sum(map(len, c.paragraphs)):>6,} chars  {textprep.full_title(c)}" for c in shortest]

    removed = [(reason, text, c.title) for c in cleaned for reason, text in c.removed]
    lines += ["", f"TEXT REMOVED ({len(removed):,} paragraphs)"]
    for reason, count in Counter(r for r, _, _ in removed).most_common():
        lines.append(f"  {reason}: {count:,}")
        examples = [(t, ch) for r, t, ch in removed if r == reason]
        detailed = ("translator note", "link or advert", "matched your fixes file",
                    "bracketed name or note", "Chinese characters")
        shown = examples if reason in detailed else examples[:3]
        lines += [f"      [{ch}] {t[:150]}" for t, ch in shown[:40]]
    lines += ["", "Read the cleaned text file to hear-check names, then edit the fixes file and run check again."]
    return lines


def cmd_check(args):
    _, title, author, chapters, skipped, fixes, profile = prepare(args)
    cleaned = [textprep.clean_chapter(c, profile, fixes.drops) for c in chapters]
    texts = speech_texts(cleaned, fixes)

    fixes_path = fixes_path_for(args)
    cleaned_path = args.epub.with_name(args.epub.stem + ".cleaned.txt")
    report_path = args.epub.with_name(args.epub.stem + ".check.txt")
    write_cleaned_text(cleaned_path, cleaned, texts)
    lines = report_lines(title, author, chapters, cleaned, texts, skipped, fixes, fixes_path, profile)
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:20]))
    print(f"\nFull report: {report_path}\nCleaned text: {cleaned_path}\nFixes: {fixes_path}")


# ---------- convert ----------

def part_path(out_dir, stem, part, part_count, first, last, part_first, part_last):
    """File name for one part; partial parts (from --chapters) get their range in the name."""
    if part_count == 1 and (first, last) == (part_first, part_last):
        return out_dir / f"{stem}.m4b"
    name = f"{stem} - Part {part:0{len(str(part_count))}d}"
    if (first, last) != (part_first, part_last):
        name += f" - chapter {first}" if first == last else f" - chapters {first}-{last}"
    return out_dir / f"{name}.m4b"


PIPELINE_VERSION = "3"   # bump when audio processing changes, so cached chapters are re-made


ENGINE_VOICES = {   # default voice(s) per engine: (convert, sample)
    "kokoro": ("bm_george", "bm_george,bm_lewis,bf_emma,bf_isabella"),
    "ollama": ("Freya", "Freya,Harper,Sterling,Toby"),
}


def make_synthesizer(args):
    """Return (speak_all(jobs), engine id for cache keys) for the chosen engine.

    A job is (voice, speed factor, text, wav path); speak_all writes every wav, in parallel
    when the engine allows it.
    """
    if args.engine == "kokoro":
        try:
            if args.workers > 1 and args.kokoro_device == "cpu":   # one GPU: one process
                speak_all = audio.KokoroPool(args.kokoro_model, args.kokoro_voices, args.workers, args.threads)
            else:
                engine = audio.kokoro_engine(args.kokoro_model, args.kokoro_voices, args.threads,
                                             args.kokoro_device)
                def speak_all(jobs):
                    for voice, factor, text, wav in jobs:
                        audio.synthesize_kokoro(engine, voice, text, wav, factor)
        except (ImportError, FileNotFoundError) as err:
            sys.exit(f"Kokoro isn't ready: {err}\n"
                     "Install it with: pip install kokoro-onnx soundfile, and pass --kokoro-model and "
                     "--kokoro-voices (or set KOKORO_MODEL and KOKORO_VOICES).")
        return speak_all, f"kokoro:{Path(args.kokoro_model).name}"
    client = audio.ollama_client(args.host)

    def speak_all(jobs):   # Ollama speech has no speed setting: the factor is ignored
        for voice, _, text, wav in jobs:
            audio.synthesize(client, args.model, voice, text, wav)
    return speak_all, f"ollama:{args.model}"


def with_expressive_dialogue(speak_all, ref_dir, device="cuda", speaker_factory=None):
    """Wrap `speak_all` so jobs with an expressive voice ('cb:...') are spoken by Chatterbox.

    Each character's reference clip is their Kokoro voice reading audio.REFERENCE_TEXT, made
    once and kept in `ref_dir`; Chatterbox loads only when a chapter has an emotional line.
    """
    speaker = None

    def speak(jobs):
        nonlocal speaker
        plain = [job for job in jobs if not script.parse_expressive_voice(job[0])]
        expressive = [(*script.parse_expressive_voice(voice), text, wav)
                      for voice, _, text, wav in jobs if script.parse_expressive_voice(voice)]
        speak_all(plain)
        if not expressive:
            return
        ref_dir.mkdir(parents=True, exist_ok=True)
        refs = {voice: ref_dir / f"ref-{voice.replace('*', 'x')}.wav" for voice, _, _, _ in expressive}
        speak_all([(voice, 1.0, audio.REFERENCE_TEXT, wav) for voice, wav in refs.items()])
        speaker = speaker or (speaker_factory or audio.ChatterboxSpeaker)(device)
        for voice, exaggeration, text, wav in sorted(expressive, key=lambda job: job[0]):   # fewer voice swaps
            speaker.speak(refs[voice], exaggeration, text, wav)
    return speak


def render_plan(speak_all, engine_id, plan, out, work_dir, bitrate):
    """Speak a plan of [(voice, speed, text) | ms of silence] into the .m4a `out`."""
    pieces, jobs = audio.plan_jobs(plan, engine_id, work_dir)
    speak_all(jobs)
    audio.encode_chapter(pieces, out, bitrate)
    for item in pieces:
        if not isinstance(item, int):
            item.unlink(missing_ok=True)


def speak_chapter(speak_all, engine_id, args, number, plan, work_dir, checker=None):
    """Return the chapter's .m4a for `plan`, generating it unless an up-to-date one exists.

    With a `checker` (see chapter_checker) the chapter is heard and its bad lines fixed before it
    is finished, and its sentences are kept."""
    digest = audio.text_digest(PIPELINE_VERSION, engine_id, args.bitrate, repr(plan))
    out = work_dir / f"ch{number:05d}-{digest}.m4a"
    if out.exists():
        return out
    for stale in work_dir.glob(f"ch{number:05d}-*.m4a"):
        stale.unlink()  # text, voices, engine or settings changed since this was made
    chunk_dir = getattr(args, "chunk_dir", None) or work_dir   # sentence WAVs: temporary, many, small
    chunk_dir.mkdir(parents=True, exist_ok=True)
    if checker:
        fixes = checker(number, plan, out, chunk_dir)
        if fixes:
            print(f"      check: {len(fixes)} flagged, {sum(not f.fixed for f in fixes)} still to listen to", flush=True)
    else:
        render_plan(speak_all, engine_id, plan, out, chunk_dir, args.bitrate)
    return out


def check_ignore(args, fixes):
    """Words a listening check doesn't count: the fixes file's respellings and the cast's names."""
    cast = script.load_cast(cast_path_for(args)) if args.script else {}
    return listen.respelling_tokens(fixes) | listen.name_tokens(name for name, _ in cast.values())


def chapter_checker(args, speak_all, engine_id, work_dir, fixes):
    """A checker for speak_chapter: Whisper hears each chapter and bad lines are re-spoken (recheck.py)."""
    model = listen.load_model(args.whisper_model, args.check_device)
    ignore = check_ignore(args, fixes)

    def hear(path):
        return listen.transcribe(model, path)

    def check(number, plan, out, chunk_dir):
        return recheck.build_checked_chapter(hear, speak_all, engine_id, number, plan, out, chunk_dir,
                                             work_dir, ignore, args.bitrate)
    return check


def one_voice_plan(args, text):
    """The plan for reading `text` in the single --voice."""
    return [item if isinstance(item, int) else (args.voice, args.speed, item)
            for item in textprep.plan_speech(text)]


# ---------- Scripts (multi-voice) ----------

SERIES_CAST = "series.cast.txt"


def cast_path_for(args):
    """--cast if given; else series.cast.txt in the book's folder (shared by a series' volumes,
    so characters keep their voices from book to book); else <book>.cast.txt."""
    if args.cast:
        return args.cast
    series = args.epub.with_name(SERIES_CAST)
    return series if series.exists() else args.epub.with_name(f"{args.epub.stem}.cast.txt")


def script_dir_for(args):
    """Scripts live next to the EPUB, like the fixes and cast files, since you may edit them."""
    return args.epub.with_name(f"{args.epub.stem}.scripts")


def llm_models(args):
    """The script model, then each fallback (comma-separated), without repeats."""
    fallbacks = [m.strip() for m in (args.llm_fallback or "").split(",") if m.strip()]
    return list(dict.fromkeys([args.llm_model, *fallbacks]))


def chapter_scripts(args, cleaned, numbers, narrator_voice):
    """Script each chapter in `numbers` (cached), cast new speakers, and save the cast file.

    Returns ({number: lines}, cast).
    """
    client = script.llm_client(args.llm_url, args.llm_key_file)
    models = llm_models(args)
    script_dir = script_dir_for(args)
    cast_file = cast_path_for(args)
    cast = script.load_cast(cast_file)
    scripts = {}
    for number in numbers:
        paragraphs = cleaned[number].paragraphs
        known = {name for name, value in cast.values() if name != script.NARRATOR}
        t0 = time.monotonic()
        lines, unknown, made = script.load_or_make_script(client, models, script_dir, number, paragraphs, known)
        scripts[number] = lines
        added = keep_voices(client, models, cast, cast_file, lines, narrator_voice)
        if made:
            spoken = [line for line in lines if not line.get("scene_break")]
            dialogue = sum(line["speaker"] != script.NARRATOR for line in spoken)
            print(f"  [{number}] scripted: {len(spoken)} lines, {dialogue} dialogue, "
                  f"{unknown} quote(s) with no speaker found (narrated), {time.monotonic() - t0:.0f}s", flush=True)
        for name, value, note in added:
            print(f"      cast: {name} = {value}  ({note})", flush=True)
    return scripts, cast


def keep_voices(client, models, cast, cast_file, lines, narrator_voice):
    """Cast the new speakers in `lines` and append them to the cast file; returns the rows added.

    Men get male voices and women female ones: gender comes from the speaker's name, else
    the majority of their lines, else the LLM. A new name the LLM recognises as a character
    already cast becomes an alias, so the character keeps one voice. Existing entries are
    never changed; a voice of the wrong gender is reported so the owner can change it.
    """
    genders = script.speaker_genders(lines)
    new = list(dict.fromkeys(line["speaker"] for line in lines if line.get("speaker")   # first-seen order
                             and script.speaker_key(line["speaker"]) not in cast
                             and not line["speaker"].startswith("Unknown")))
    known = {name for name, _ in cast.values() if name != script.NARRATOR and not name.startswith("Unknown")}
    typos = script.misspelt_names(new, known | set(new))   # 'Lin Xiaododng' is Lin Xiaodong
    new = [name for name in new if name not in typos]
    asked = [name for name in new if known or len(new) > 1 or genders.get(name) == "unknown"]
    aliases, llm_genders = script.identify_new_speakers(client, models, asked, known, lines)
    aliases = {**typos, **aliases}
    for name, gender in llm_genders.items():
        if genders.get(name, "unknown") == "unknown":
            genders[name] = gender
    rows = []
    for name, same_as in aliases.items():
        cast[script.speaker_key(name)] = (name, same_as)
        rows.append((name, same_as, f"same character ({genders.get(name, 'unknown')})"))
    rows += script.cast_speakers(cast, lines, narrator_voice, genders)
    script.append_cast(cast_file, rows)
    for name, gender, voice in script.gender_mismatches(cast, genders):
        print(f"      warning: {name} is {gender} but has the voice {voice}; change it in {cast_file.name}",
              flush=True)
    return rows


def cmd_pronounce(args):
    _, title, author, chapters, _, fixes, profile = prepare(args)
    cleaned = [textprep.clean_chapter(c, profile, fixes.drops) for c in chapters]
    names = pronounce.candidates(cleaned, fixes, profile)
    if not names:
        print("No names to ask about (all covered by the fixes file).")
        return
    print(f"Asking {', '.join(llm_models(args))} about {len(names)} names ...")
    client = script.llm_client(args.llm_url, args.llm_key_file)
    said = pronounce.ask_respellings(client, llm_models(args), title, author, [name for name, _ in names])
    rows = [(name, said[name], count) for name, count in names if name in said]
    path = fixes_path_for(args)
    pronounce.append_suggestions(path, rows, args.llm_model)
    print(f"Added {len(rows)} respellings to {path.name}" + (":" if rows else "."))
    for name, respelling, count in rows[:15]:
        print(f"  {name} = {respelling}  ({count}x)")
    if len(rows) > 15:
        print(f"  ... and {len(rows) - 15} more")


def cmd_script(args):
    _, _, _, chapters, _, fixes, profile = prepare(args)
    first, last = parse_range(args.chapters, len(chapters)) if args.chapters else (1, len(chapters))
    cleaned = {n: textprep.clean_chapter(chapters[n - 1], profile, fixes.drops) for n in range(first, last + 1)}
    voice = args.voice or ENGINE_VOICES[args.engine][0]
    print(f"Scripting chapters {first}-{last} with {', '.join(llm_models(args))}")
    chapter_scripts(args, cleaned, range(first, last + 1), voice)
    print(f"Scripts in {script_dir_for(args)}; "
          f"voices in {cast_path_for(args)}")


def format_duration(seconds):
    h, m = divmod(int(seconds // 60), 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def require_ffmpeg():
    """Use the system ffmpeg if installed, else the one bundled by the static-ffmpeg package."""
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        try:
            import static_ffmpeg
            static_ffmpeg.add_paths()   # downloads the binaries on first use, then adds them to PATH
        except ImportError:
            pass
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            sys.exit(f"{tool} not found - run: pip install static-ffmpeg  (or: sudo apt install ffmpeg)")


def opening_passage(text, chars):
    """The first paragraphs of `text` adding up to about `chars` characters."""
    kept, total = [], 0
    for paragraph in text.split("\n\n"):
        if total >= chars:
            break
        kept.append(paragraph)
        total += len(paragraph)
    return "\n\n".join(kept)


def cmd_sample(args):
    require_ffmpeg()
    _, _, _, chapters, _, fixes, profile = prepare(args)
    if not 1 <= args.chapter <= len(chapters):
        sys.exit(f"--chapter must be within 1-{len(chapters)}")
    chapter = chapters[args.chapter - 1]
    announce = textprep.section_starts(chapters)[args.chapter - 1]
    cleaned = textprep.clean_chapter(chapter, profile, fixes.drops)
    text = opening_passage(textprep.speech_text(cleaned, fixes, announce), args.chars)

    out_dir = args.out_dir or args.epub.parent
    work_dir = out_dir / f"{args.epub.stem}.work"
    work_dir.mkdir(parents=True, exist_ok=True)
    speak_all, engine_id = make_synthesizer(args)
    voices = args.voices or ENGINE_VOICES[args.engine][1]
    print(f"Sample from '{textprep.full_title(chapter)}' ({len(text):,} characters), engine {args.engine}")
    for voice in [v.strip() for v in voices.split(",") if v.strip()]:
        out = out_dir / f"{args.epub.stem} - sample - {voice}.m4a"
        started = time.monotonic()
        args.voice = voice
        render_plan(speak_all, engine_id, one_voice_plan(args, text), out, work_dir, args.bitrate)
        took = time.monotonic() - started
        print(f"  {voice}: {out.name}  ({audio.duration_ms(out) / 1000:.0f}s of audio in {took:.0f}s)")
    if not any(work_dir.iterdir()):
        work_dir.rmdir()


def cmd_convert(args):
    require_ffmpeg()
    if args.per_file < 1:
        sys.exit("--per-file must be at least 1")

    book, title, author, chapters, _, fixes, profile = prepare(args)
    title, author = args.title or title, args.author or author or "Unknown"
    first, last = parse_range(args.chapters, len(chapters)) if args.chapters else (1, len(chapters))

    out_dir = args.out_dir or args.epub.parent
    work_dir = out_dir / f"{args.epub.stem}.work"
    work_dir.mkdir(parents=True, exist_ok=True)
    cover = None
    if image := textprep.cover_image(book):
        cover = work_dir / f"cover{image[0]}"
        cover.write_bytes(image[1])

    starts = textprep.section_starts(chapters)
    cleaned = {n: textprep.clean_chapter(chapters[n - 1], profile, fixes.drops) for n in range(first, last + 1)}
    texts = {n: textprep.speech_text(cleaned[n], fixes, starts[n - 1]) for n in cleaned}
    part_count = -(-len(chapters) // args.per_file)
    args.voice = args.voice or ENGINE_VOICES[args.engine][0]
    speak_all, engine_id = make_synthesizer(args)
    expressive = args.dialogue_engine == "chatterbox"
    if expressive:
        if not (args.script and args.engine == "kokoro"):
            sys.exit("--dialogue-engine chatterbox needs --script and the kokoro engine (it copies Kokoro voices)")
        speak_all = with_expressive_dialogue(speak_all, work_dir / "voices", args.chatterbox_device)
    checker = chapter_checker(args, speak_all, engine_id, work_dir, fixes) if args.check else None
    print(f"{title} by {author}: chapters {first}-{last} of {len(chapters)}, "
          f"{args.per_file} per file, {args.engine} voice {args.voice}"
          + (", multi-voice script" if args.script else "")
          + (", emotional dialogue by Chatterbox" if expressive else "")
          + (", each chapter checked by ear before joining" if checker else ""))

    def chapter_plan(number):
        return plan_chapter(args, number, cleaned, starts, texts, fixes, expressive)

    started, chars_done, chars_left = time.monotonic(), 0, sum(map(len, texts.values()))
    for part in range((first - 1) // args.per_file + 1, (last - 1) // args.per_file + 2):
        part_first = (part - 1) * args.per_file + 1
        part_last = min(part * args.per_file, len(chapters))
        lo, hi = max(first, part_first), min(last, part_last)
        out = part_path(out_dir, args.epub.stem, part, part_count, lo, hi, part_first, part_last)
        if out.exists():
            print(f"Already done: {out.name}")
            chars_left -= sum(len(texts[n]) for n in range(lo, hi + 1))
            continue

        files, marks = [], []
        for number in range(lo, hi + 1):
            # what the player shows: the fuller cleaned title, broken characters repaired, not respelled
            chapter_title = fixes.repair(textprep.full_title(cleaned[number]))
            print(f"  [{number}/{len(chapters)}] {chapter_title[:60]}", flush=True)
            t0 = time.monotonic()
            files.append(speak_chapter(speak_all, engine_id, args, number, chapter_plan(number), work_dir, checker))
            marks.append((chapter_title, audio.duration_ms(files[-1])))
            chars_left -= len(texts[number])
            if time.monotonic() - t0 > 1:  # only count chapters actually spoken this run
                chars_done += len(texts[number])
                rate = chars_done / (time.monotonic() - started)
                print(f"      about {format_duration(chars_left / rate)} left", flush=True)

        metadata = work_dir / f"part{part}.ffmeta"
        tags = package.book_tags(book_info(args, title, author), part, part_count, part_first, part_last)
        audio.write_ffmetadata(tags, marks, metadata)
        audio.build_m4b(files, metadata, cover, out)
        metadata.unlink()
        print(f"Wrote {out}")
        finish_part(args, out, files, range(lo, hi + 1), work_dir)

    if not args.keep_work and not any(p.suffix in (".m4a", ".wav", ".zip") for p in work_dir.iterdir()):
        shutil.rmtree(work_dir)


def finish_part(args, out, files, numbers, work_dir):
    """After a part is joined: write the check report (if chapters were checked), then keep the
    chapters and their sentences in '<part> - chapters.zip' (or delete them with --no-archive)."""
    base = out.with_suffix("")
    if args.check:
        fixes = [fix for number in numbers for fix in recheck.chapter_fixes(work_dir, number)]
        Path(f"{base} - check.txt").write_text(recheck.report_text(out.name, fixes, len(numbers)), encoding="utf-8")
        print(f"Wrote {base} - check.txt: {len(fixes)} lines flagged, "
              f"{sum(not f.fixed for f in fixes)} still to listen to")
    if args.keep_work:
        return
    if args.archive:
        recheck.archive_part(files, numbers, work_dir, Path(f"{base} - chapters.zip"))
        print(f"Wrote {base} - chapters.zip")
    else:
        for f in files:
            f.unlink()
        for number in numbers:
            recheck.sentences_path(work_dir, number).unlink(missing_ok=True)


def plan_chapter(args, number, cleaned, starts, texts, fixes, expressive):
    """The plan convert speaks for chapter `number`: one voice, or the cast's voices with --script
    (scripts and cast come from their caches, so rebuilding a plan later gives the same plan)."""
    if not args.script:
        return one_voice_plan(args, texts[number])
    scripts, cast = chapter_scripts(args, cleaned, [number], args.voice)
    titles = textprep.spoken_titles(cleaned[number], starts[number - 1])
    return script.plan_script(scripts[number], cast, [textprep.speakable(t, fixes) for t in titles], fixes,
                              args.speed, expressive)


def book_info(args, title, author):
    """What the audiobook says about itself: the EPUB's title and author unless given on the command line."""
    return package.BookInfo(title=args.title or title, author=args.author or author or "Unknown",
                            narrator=args.narrator, series=args.series or "", description=args.description or "",
                            year=args.year or "", translator=args.translator or "")


def selected_parts(args, out_dir):
    """{part number: .m4b} of the finished parts in `out_dir`, only --part if given; exits if none."""
    parts = package.find_parts(out_dir, args.epub.stem)
    if args.part:
        parts = {args.part: parts[args.part]} if args.part in parts else {}
    if not parts:
        sys.exit(f"No finished parts of {args.epub.stem} in {out_dir}")
    return parts


def cmd_package(args):
    """Copy finished parts into <library>/<Author>/<Series>/<Part>/ with full details and side files."""
    require_ffmpeg()
    book, title, author, chapters, _, _, _ = prepare(args)
    info = book_info(args, title, author)
    out_dir = args.out_dir or args.epub.parent
    parts = selected_parts(args, out_dir)
    part_count = -(-len(chapters) // args.per_file)
    library = args.library or out_dir / "Library"
    cast_file, script_dir = cast_path_for(args), script_dir_for(args)
    for part, m4b in parts.items():
        first, last = (part - 1) * args.per_file + 1, min(part * args.per_file, len(chapters))
        folder = package.library_folder(library, info, part, part_count, first, last)
        name = package.safe_name(f"{info.title} - {package.part_label(part, part_count, first, last)}") + ".m4b"
        out = package.copy_into_library(m4b, folder, package.book_tags(info, part, part_count, first, last), name)
        package.write_side_files(folder, info, part, part_count, textprep.cover_image(book))
        for extra in (" - check.txt", ".listening.txt", ".vtt", ".txt", " - read-along.epub"):   # convert --check, listen
            source = Path(f"{m4b.with_suffix('')}{extra}")
            if source.exists():
                shutil.copy(source, folder / f"{out.stem}{extra}")
        if cast_file.exists():
            rows = script.cast_summary(script.load_cast(cast_file), script_dir, range(first, last + 1))
            (folder / "Characters.txt").write_text(script.format_cast_summary(rows), encoding="utf-8")
        print(f"{out}")


def cmd_listen(args):
    """Transcribe finished parts, flag sentences that came out wrong, and write subtitles, plain
    text and a read-along EPUB next to each part."""
    require_ffmpeg()
    book, title, author, chapters, _, fixes, profile = prepare(args)
    info = book_info(args, title, author)
    out_dir = args.out_dir or args.epub.parent
    parts = selected_parts(args, out_dir)
    args.voice = args.voice or ENGINE_VOICES["kokoro"][0]
    starts = textprep.section_starts(chapters)
    model = None   # loaded only if a chapter wasn't heard by convert --check
    ignore = check_ignore(args, fixes)
    for part, m4b in parts.items():
        first = (part - 1) * args.per_file + 1
        marks = listen.chapter_marks(m4b)
        numbers = range(first, first + len(marks))
        cleaned = {n: textprep.clean_chapter(chapters[n - 1], profile, fixes.drops) for n in numbers}
        texts = {n: textprep.speech_text(cleaned[n], fixes, starts[n - 1]) for n in numbers}
        done, archive, reused = [], Path(f"{m4b.with_suffix('')} - chapters.zip"), 0
        for (mark, start, end), number in zip(marks, numbers):
            plan = plan_chapter(args, number, cleaned, starts, texts, fixes, args.dialogue_engine == "chatterbox")
            heard = recheck.saved_heard(archive, number, start)
            reused += heard is not None
            if heard is None:
                model = model or listen.load_model(args.whisper_model, args.device)
                heard = listen.transcribe(model, m4b, start, end)
            sentences = listen.align(listen.plan_sentences(plan), heard, start, end, ignore)
            for sentence in sentences:
                sentence.display = listen.display_text(sentence.text, fixes)
            done.append(listen.Chapter(mark, start, end, sentences))
            flags = sum(listen.flagged(s, ignore) for s in sentences)
            print(f"  [{number}] {mark[:50]}: {len(sentences)} sentences, {flags} to listen to", flush=True)
        base = m4b.with_suffix("")
        Path(f"{base}.listening.txt").write_text(listen.report_text(m4b.name, done, ignore), encoding="utf-8")
        Path(f"{base}.vtt").write_text(listen.vtt_text(done), encoding="utf-8")
        Path(f"{base}.txt").write_text(listen.plain_text(done), encoding="utf-8")
        listen.write_readalong_epub(Path(f"{base} - read-along.epub"), m4b.stem, info.author, done, m4b,
                                    textprep.cover_image(book))
        print(f"Wrote {base}.listening.txt, .vtt, .txt and - read-along.epub "
              f"({reused} of {len(done)} chapters timed from convert --check, no second listen)")


# ---------- CLI ----------

def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Turn an EPUB into M4B audiobooks with Ollama speech.")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(p):
        p.add_argument("epub", type=Path)
        p.add_argument("--fixes", type=Path, help="fixes file (default: <book>.fixes.txt next to the EPUB)")
        p.add_argument("--profile", choices=list(profiles.PROFILES),
                       help="rules to use (default: the fixes file's @profile line, else detected)")

    check = sub.add_parser("check", help="report problems and write the fixes and cleaned-text files")
    add_common(check)

    def add_speech(p):
        p.add_argument("--engine", choices=list(ENGINE_VOICES), default=os.environ.get("TTS_ENGINE", "kokoro"),
                       help="kokoro: local Kokoro model (CPU, no server); ollama: an Ollama speech model "
                            "(default: $TTS_ENGINE, else kokoro)")
        p.add_argument("--kokoro-model", default=os.environ.get("KOKORO_MODEL", "kokoro-v1.0.onnx"),
                       help="Kokoro model file (default: $KOKORO_MODEL, else ./kokoro-v1.0.onnx)")
        p.add_argument("--kokoro-voices", default=os.environ.get("KOKORO_VOICES", "voices-v1.0.bin"),
                       help="Kokoro voices file (default: $KOKORO_VOICES, else ./voices-v1.0.bin)")
        p.add_argument("--speed", type=float, default=0.95,
                       help="Kokoro speaking speed (default 0.95, a little slower than the voice's own pace)")
        p.add_argument("--model", default="phonon", help="Ollama speech model (with --engine ollama)")
        p.add_argument("--host", default=os.environ.get("OLLAMA_HOST", "http://localhost:11434"),
                       help="Ollama server (with --engine ollama)")
        p.add_argument("--bitrate", default="64k")
        p.add_argument("--workers", type=int, default=int(os.environ.get("KOKORO_WORKERS", 3)),
                       help="Kokoro processes speaking at once (default: $KOKORO_WORKERS, else 3)")
        p.add_argument("--threads", type=int, default=int(os.environ.get("KOKORO_THREADS", 3)),
                       help="CPU threads per Kokoro process (default: $KOKORO_THREADS, else 3; 0 = all)")
        p.add_argument("--kokoro-device", choices=["cpu", "cuda"], default=os.environ.get("KOKORO_DEVICE", "cpu"),
                       help="cuda: run Kokoro on an NVIDIA GPU, e.g. on Colab (needs onnxruntime-gpu; "
                            "default: $KOKORO_DEVICE, else cpu)")
        p.add_argument("--out-dir", type=Path, help="where to write audio (default: next to the EPUB)")
        p.add_argument("--chunk-dir", type=Path,
                       help="where per-sentence speech is written before it is joined into a chapter "
                            "(default: the work folder; a local disk when --out-dir is a synced drive)")

    def add_details(p):
        p.add_argument("--title", help="book title (default: from the EPUB)")
        p.add_argument("--author", help="author (default: from the EPUB)")
        p.add_argument("--narrator", default=package.DEFAULT_NARRATOR, help="narrator shown by players")
        p.add_argument("--series", help="series name (default: the title)")
        p.add_argument("--description", help="short description shown by players")
        p.add_argument("--year", help="year first published")
        p.add_argument("--translator", help="translator, for translated books")
        p.add_argument("--per-file", type=int, default=100, help="chapters per .m4b file (default 100)")

    def add_llm(p):
        p.add_argument("--llm-url", default=os.environ.get("LLM_BASE_URL", script.DEFAULT_LLM_URL),
                       help=f"OpenAI-compatible chat endpoint for scripts, or '{script.COLAB_LLM}' for Colab's built-in "
                            f"models (default: $LLM_BASE_URL, else OmniRoute at {script.DEFAULT_LLM_URL})")
        p.add_argument("--llm-model", default=os.environ.get("LLM_MODEL", script.DEFAULT_LLM_MODEL),
                       help=f"model that writes scripts (default: $LLM_MODEL, else {script.DEFAULT_LLM_MODEL})")
        p.add_argument("--llm-fallback", default=os.environ.get("LLM_FALLBACK_MODELS", script.FALLBACK_LLM_MODELS),
                       help="models to try in turn when the first fails, comma-separated; best from other "
                            f"providers (default: $LLM_FALLBACK_MODELS, else {script.FALLBACK_LLM_MODELS}; '' for none)")
        p.add_argument("--llm-key-file", default=os.environ.get("LLM_API_KEY_FILE"),
                       help="file holding the API key (default: $LLM_API_KEY_FILE; or set $LLM_API_KEY)")
        p.add_argument("--cast", type=Path,
                       help=f"cast file (default: {SERIES_CAST} in the book's folder if there is one, "
                            "so a series shares voices; else <book>.cast.txt)")

    convert = sub.add_parser("convert", help="speak the book into .m4b files")
    add_common(convert)
    add_speech(convert)
    add_llm(convert)
    convert.add_argument("--script", action="store_true",
                         help="multi-voice: an LLM splits narration from dialogue and each speaker gets a voice")
    convert.add_argument("--dialogue-engine", choices=["kokoro", "chatterbox"], default="kokoro",
                         help="chatterbox: emotional quotes (shouting, laughing, sobbing ...) are spoken with "
                              "feeling by Chatterbox in the character's voice; needs --script and an NVIDIA GPU "
                              "(pip install chatterbox-tts)")
    convert.add_argument("--chatterbox-device", default="cuda", help="torch device for Chatterbox (default cuda)")
    convert.add_argument("--voice", help="voice, or narrator's voice with --script "
                                         "(default: bm_george for kokoro, Freya for ollama)")
    convert.add_argument("--chapters", help="only these chapters, e.g. 1-3 for a test (numbers as in the check report)")
    add_details(convert)
    convert.add_argument("--keep-work", action="store_true",
                         help="leave per-chapter audio loose in the work folder after each part is built")
    convert.add_argument("--no-archive", dest="archive", action="store_false",
                         help="delete per-chapter audio after each part is built (default: keep it in "
                              "'<part> - chapters.zip')")
    convert.add_argument("--check", action="store_true",
                         help="hear each chapter (Whisper, GPU) before joining and re-speak lines that came out "
                              "wrong; writes '<part> - check.txt' (pip install faster-whisper)")
    convert.add_argument("--whisper-model", default="distil-large-v3", help="faster-whisper model for --check")
    convert.add_argument("--check-device", default="cuda", help="cuda (GPU) or cpu, for --check")

    scr = sub.add_parser("script", help="write multi-voice scripts and the cast file, without speaking")
    add_common(scr)
    add_speech(scr)
    add_llm(scr)
    scr.add_argument("--voice", help="narrator's voice for a new cast file (default: bm_george)")
    scr.add_argument("--chapters", help="only these chapters, e.g. 1-3")

    pron = sub.add_parser("pronounce", help="ask an LLM for respellings of unusual names; adds them "
                                            "to the fixes file for you to check")
    add_common(pron)
    add_llm(pron)

    pack = sub.add_parser("package", help="copy finished parts into an audiobook library folder "
                                          "(<Author>/<Series>/<Part>/) with full details, cover and side files")
    add_common(pack)
    add_details(pack)
    pack.add_argument("--out-dir", type=Path, help="where the finished parts are (default: next to the EPUB)")
    pack.add_argument("--library", type=Path, help="library folder (default: <out-dir>/Library)")
    pack.add_argument("--part", type=int, help="only this part number")
    pack.add_argument("--cast", type=Path, help="cast file, for the character list (default: as convert)")

    lis = sub.add_parser("listen", help="listening check of finished parts (Whisper, GPU): flags sentences "
                                        "that came out wrong; writes subtitles, text and a read-along EPUB")
    add_common(lis)
    add_details(lis)
    add_llm(lis)
    lis.add_argument("--out-dir", type=Path, help="where the finished parts are (default: next to the EPUB)")
    lis.add_argument("--part", type=int, help="only this part number")
    lis.add_argument("--script", action="store_true", help="the parts were made with --script (as convert)")
    lis.add_argument("--dialogue-engine", choices=["kokoro", "chatterbox"], default="kokoro",
                     help="as given to convert, so expressive lines are recognised")
    lis.add_argument("--voice", help="as given to convert")
    lis.add_argument("--speed", type=float, default=0.95, help="as given to convert")
    lis.add_argument("--whisper-model", default="distil-large-v3", help="faster-whisper model (default distil-large-v3)")
    lis.add_argument("--device", default="cuda", help="cuda (GPU) or cpu")

    sample = sub.add_parser("sample", help="speak the same short passage in each voice, to compare them")
    add_common(sample)
    add_speech(sample)
    sample.add_argument("--voices", help="comma-separated voices to try (default: four per engine, e.g. "
                                         "bm_george,bm_lewis,bf_emma,bf_isabella for kokoro)")
    sample.add_argument("--chapter", type=int, default=1, help="chapter to take the passage from (default 1)")
    sample.add_argument("--chars", type=int, default=1500, help="approximate passage length (default 1500)")

    args = parser.parse_args(argv)
    if getattr(args, "workers", 1) < 1 or getattr(args, "threads", 0) < 0:
        sys.exit("--workers must be at least 1 and --threads 0 or more")
    if not 0.5 <= getattr(args, "speed", 1.0) <= 2.0:
        sys.exit("--speed must be between 0.5 and 2.0")
    if args.epub.suffix.lower() != ".epub" or not args.epub.is_file():
        sys.exit(f"Not an EPUB file: {args.epub}")
    return args


def main(argv=None):
    """Run one command; `argv` (default: the command line) lets a notebook run commands side by side."""
    args = parse_args(argv)
    {"check": cmd_check, "convert": cmd_convert, "sample": cmd_sample, "script": cmd_script,
     "pronounce": cmd_pronounce, "package": cmd_package,
     "listen": cmd_listen}[args.command](args)


if __name__ == "__main__":
    main()
