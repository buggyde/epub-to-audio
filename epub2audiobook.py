#!/usr/bin/env python3
"""Turn an EPUB into M4B audiobooks with a local Ollama speech model.

  check    reads the EPUB and writes, next to it:
             <book>.fixes.txt    pronunciations and skip rules you can edit
             <book>.check.txt    report of problems found and text removed
             <book>.cleaned.txt  exactly what will be read aloud
  convert  speaks the book and writes the audiobook in parts (default 100 chapters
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


def load_or_create_fixes(path, title, chapters):
    """Load the fixes file, first writing one with pronunciation suggestions if it is missing."""
    if not path.exists():
        suggestions = textprep.suggest_pronunciations([textprep.clean_chapter(c) for c in chapters])
        textprep.write_fixes_file(path, title, suggestions)
        print(f"Wrote {len(suggestions)} pronunciation suggestions to {path.name} - review them before converting.")
    try:
        return textprep.load_fixes(path)
    except ValueError as err:
        sys.exit(f"Problem in fixes file: {err}")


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


def report_lines(title, author, chapters, cleaned, texts, skipped, fixes, fixes_path):
    """Build the check report as a list of lines."""
    words = sum(len(p.split()) for c in cleaned for p in c.paragraphs)
    requests = sum(len(textprep.chunk_text(t)) for t in texts)
    lines = [f"Check report: {title}",
             f"Author: {author or 'not set in the EPUB - pass --author when converting'}",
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
    lines += ["PROBLEMS TO LOOK AT",
              f"  Empty chapters (text missing from the EPUB): {'; '.join(empty) or 'none'}",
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
    book, title, author, chapters, skipped = load_book(args.epub)
    fixes_path = fixes_path_for(args)
    fixes = load_or_create_fixes(fixes_path, title, chapters)
    chapters, user_skipped = textprep.skip_chapters(chapters, fixes)
    cleaned = [textprep.clean_chapter(c, fixes.drops) for c in chapters]
    texts = speech_texts(cleaned, fixes)

    cleaned_path = args.epub.with_name(args.epub.stem + ".cleaned.txt")
    report_path = args.epub.with_name(args.epub.stem + ".check.txt")
    write_cleaned_text(cleaned_path, cleaned, texts)
    lines = report_lines(title, author, chapters, cleaned, texts, skipped + user_skipped, fixes, fixes_path)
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


def speak_chapter(client, args, number, text, work_dir):
    """Return the chapter's .m4a, generating it unless an up-to-date one exists."""
    out = work_dir / f"ch{number:05d}-{audio.text_digest(args.model, args.voice, args.bitrate, text)}.m4a"
    if out.exists():
        return out
    for stale in work_dir.glob(f"ch{number:05d}-*.m4a"):
        stale.unlink()  # text, voice or model changed since this was made
    wavs = []
    for chunk in textprep.chunk_text(text):
        wav = work_dir / f"chunk-{audio.text_digest(args.model, args.voice, chunk)}.wav"
        audio.synthesize(client, args.model, args.voice, chunk, wav)
        wavs.append(wav)
    audio.encode_chapter(wavs, out, args.bitrate)
    for wav in wavs:
        wav.unlink(missing_ok=True)
    return out


def format_duration(seconds):
    h, m = divmod(int(seconds // 60), 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def cmd_convert(args):
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            sys.exit(f"{tool} not found - install it with: sudo apt install ffmpeg")
    if args.per_file < 1:
        sys.exit("--per-file must be at least 1")

    book, title, author, chapters, _ = load_book(args.epub)
    title, author = args.title or title, args.author or author or "Unknown"
    fixes = load_or_create_fixes(fixes_path_for(args), title, chapters)
    chapters, _ = textprep.skip_chapters(chapters, fixes)
    first, last = parse_range(args.chapters, len(chapters)) if args.chapters else (1, len(chapters))

    out_dir = args.out_dir or args.epub.parent
    work_dir = out_dir / f"{args.epub.stem}.work"
    work_dir.mkdir(parents=True, exist_ok=True)
    cover = None
    if image := textprep.cover_image(book):
        cover = work_dir / f"cover{image[0]}"
        cover.write_bytes(image[1])

    starts = textprep.section_starts(chapters)
    texts = {n: textprep.speech_text(textprep.clean_chapter(chapters[n - 1], fixes.drops), fixes, starts[n - 1])
             for n in range(first, last + 1)}
    part_count = -(-len(chapters) // args.per_file)
    client = audio.ollama_client(args.host)
    print(f"{title} by {author}: chapters {first}-{last} of {len(chapters)}, "
          f"{args.per_file} per file, voice {args.voice}")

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
            chapter_title = textprep.full_title(chapters[number - 1])
            print(f"  [{number}/{len(chapters)}] {chapter_title[:60]}", flush=True)
            t0 = time.monotonic()
            files.append(speak_chapter(client, args, number, texts[number], work_dir))
            marks.append((chapter_title, audio.duration_ms(files[-1])))
            chars_left -= len(texts[number])
            if time.monotonic() - t0 > 1:  # only count chapters actually spoken this run
                chars_done += len(texts[number])
                rate = chars_done / (time.monotonic() - started)
                print(f"      about {format_duration(chars_left / rate)} left", flush=True)

        metadata = work_dir / f"part{part}.ffmeta"
        label = f"{title}, Part {part}" if part_count > 1 else title
        audio.write_chapter_metadata(label, title, author, marks, metadata)
        audio.build_m4b(files, metadata, cover, out)
        metadata.unlink()
        print(f"Wrote {out}")
        if not args.keep_work:
            for f in files:
                f.unlink()

    if not args.keep_work and not any(p.suffix in (".m4a", ".wav") for p in work_dir.iterdir()):
        shutil.rmtree(work_dir)


# ---------- CLI ----------

def parse_args():
    parser = argparse.ArgumentParser(description="Turn an EPUB into M4B audiobooks with Ollama speech.")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(p):
        p.add_argument("epub", type=Path)
        p.add_argument("--fixes", type=Path, help="fixes file (default: <book>.fixes.txt next to the EPUB)")

    check = sub.add_parser("check", help="report problems and write the fixes and cleaned-text files")
    add_common(check)

    convert = sub.add_parser("convert", help="speak the book into .m4b files")
    add_common(convert)
    convert.add_argument("--chapters", help="only these chapters, e.g. 1-3 for a test (numbers as in the check report)")
    convert.add_argument("--per-file", type=int, default=100, help="chapters per .m4b file (default 100)")
    convert.add_argument("--model", default="phonon")
    convert.add_argument("--voice", default="Freya", help="phonon voices: Freya, Harper, Sterling, Toby")
    convert.add_argument("--host", default=os.environ.get("OLLAMA_HOST", "http://localhost:11434"))
    convert.add_argument("--bitrate", default="64k")
    convert.add_argument("--title", help="book title (default: from the EPUB)")
    convert.add_argument("--author", help="author (default: from the EPUB)")
    convert.add_argument("--out-dir", type=Path, help="where to write the .m4b files (default: next to the EPUB)")
    convert.add_argument("--keep-work", action="store_true", help="keep per-chapter audio after each part is built")

    args = parser.parse_args()
    if args.epub.suffix.lower() != ".epub" or not args.epub.is_file():
        sys.exit(f"Not an EPUB file: {args.epub}")
    return args


def main():
    args = parse_args()
    cmd_check(args) if args.command == "check" else cmd_convert(args)


if __name__ == "__main__":
    main()
