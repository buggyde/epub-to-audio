"""Listening check and the text that goes with an audiobook.

A speech-recognition model (Whisper, via faster-whisper) transcribes each finished chapter. Its
words are lined up with the sentences the chapter was meant to say (the convert plan), which gives:
- a report of sentences that came out garbled, cut short or missing (Chatterbox can do that),
- the time each sentence starts and ends, for a subtitle file (.vtt) and a read-along EPUB 3 whose
  text is highlighted sentence by sentence as the audiobook plays (EPUB "media overlays").
"""
import difflib
import re
import subprocess
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

import numpy as np
from wordfreq import zipf_frequency

import script

PARAGRAPH_GAP_MS = 600        # a pause this long in the plan ends a paragraph (script.PARAGRAPH_END_MS)
MIN_HEARD = 0.5               # a sentence of 3+ words with less than half its words heard is flagged
MIN_HEARD_EXPRESSIVE = 0.7    # Chatterbox lines are held to a higher bar: they are the ones that go wrong
SAMPLE_RATE = 16000           # what Whisper listens at
RARE_ZIPF = 2.5               # rarer than this in English (Devilfire, Heartcrush): the recogniser spells it its own way


@dataclass
class Sentence:
    text: str                 # as spoken (respellings, numbers in words)
    voice: str
    paragraph_end: bool = False
    start: float = None       # seconds from the start of the part, once aligned
    end: float = None
    heard: float = 0.0        # share of its words the recogniser heard
    heard_text: str = ""
    display: str = ""         # as shown to a reader (names spelled as in the book)


@dataclass
class Chapter:
    title: str
    start: float
    end: float
    sentences: list = field(default_factory=list)


def tokens(text):
    """Lower-case words for comparing what was meant with what was heard ('Lin’s' -> 'lins');
    numbers the recogniser wrote as digits become words, as the plan has them ('800' -> 'eight hundred')."""
    from num2words import num2words
    words = []
    for word in re.findall(r"[a-z0-9]+(?:,\d{3})*", text.lower().replace("’", "").replace("'", "")):
        if word[0].isdigit() and word.replace(",", "").isdigit():
            words += re.findall(r"[a-z]+", num2words(int(word.replace(",", ""))))
        else:
            words.append(word)
    return words


def respelling_tokens(fixes):
    """Words of the fixes file's respellings ('Shing-shwen' -> shing, shwen): made-up spellings the
    recogniser can't write back, so they don't count against a sentence."""
    return {word for said in fixes.say_as.values() for word in tokens(said or "")}


def name_tokens(names):
    """Words of character names ('Yan Mo' -> yan, mo): the recogniser writes them its own way, so a
    short 'Yan Mo said,' looked two-thirds missing in Part 02's check."""
    return {word for name in names for word in tokens(name)}


def counted(word, ignore):
    """Whether a word counts towards a sentence's share heard: not a name or respelling the recogniser
    can't write back, and not a made-up word ('Thunderbolt Devilfire Bead')."""
    return word not in ignore and zipf_frequency(word, "en") >= RARE_ZIPF


def plan_sentences(plan):
    """The sentences of a convert plan [(voice, speed, text) | ms of silence], with paragraph ends."""
    sentences = []
    for item in plan:
        if isinstance(item, int):
            if sentences and item >= PARAGRAPH_GAP_MS:
                sentences[-1].paragraph_end = True
        else:
            sentences.append(Sentence(text=item[2], voice=item[0]))
    if sentences:
        sentences[-1].paragraph_end = True
    return sentences


def align(sentences, heard, chapter_start=0.0, chapter_end=None, ignore=frozenset()):
    """Fill in each sentence's start, end and share of words heard, from `heard` [(word, start, end)].

    Uses difflib to match the expected words to the recognised ones; sentences with no word matched
    get times between their neighbours, so every sentence has a time and times never go backwards.
    Words in `ignore` (respelled names) are not counted when working out the share heard.
    """
    expected, owner = [], []
    for i, sentence in enumerate(sentences):
        for word in tokens(sentence.text):
            expected.append(word)
            owner.append(i)
    got, got_index = [], []
    for j, (word, _, _) in enumerate(heard):
        for token in tokens(word):
            got.append(token)
            got_index.append(j)
    matched = {}
    for block in difflib.SequenceMatcher(None, expected, got, autojunk=False).get_matching_blocks():
        for k in range(block.size):
            matched[block.a + k] = got_index[block.b + k]
    for i, sentence in enumerate(sentences):
        mine = [k for k in range(len(expected)) if owner[k] == i]
        hits = [matched[k] for k in mine if k in matched]
        kept = [k for k in mine if counted(expected[k], ignore)]
        total = len(kept)
        sentence.heard = sum(k in matched for k in kept) / total if total else 1.0
        if hits:
            sentence.start, sentence.end = heard[min(hits)][1], heard[max(hits)][2]
            sentence.heard_text = " ".join(w for w, s, e in heard if s >= sentence.start - 0.01
                                           and e <= sentence.end + 0.01).strip()
    fill_gaps(sentences, chapter_start, chapter_end if chapter_end is not None else
              (heard[-1][2] if heard else chapter_start))
    return sentences


def fill_gaps(sentences, chapter_start, chapter_end):
    """Give unmatched sentences times between their neighbours and keep times in order."""
    previous_end = chapter_start
    for i, sentence in enumerate(sentences):
        if sentence.start is None:
            following = next((s.start for s in sentences[i + 1:] if s.start is not None), chapter_end)
            sentence.start, sentence.end = previous_end, max(previous_end, following)
        sentence.start = max(sentence.start, previous_end)
        sentence.end = max(sentence.end, sentence.start)
        previous_end = sentence.end


def sound_effect(text):
    """'Tsee Tsee Tsee!', 'Cha cha cha!': a word said over and over, which the recogniser doesn't write
    down (it was half of the 25 lines flagged in Martial World chapters 1-100)."""
    words = tokens(text)
    return len(words) >= 2 and len(set(words)) * 2 <= len(words)


def flagged(sentence, ignore=frozenset()):
    """Whether a sentence should be listened to: too few of its words were heard."""
    if len([w for w in tokens(sentence.text) if counted(w, ignore)]) < 3 or sound_effect(sentence.text):
        return False
    limit = MIN_HEARD_EXPRESSIVE if script.parse_expressive_voice(sentence.voice) else MIN_HEARD
    return sentence.heard < limit


def display_text(spoken, fixes):
    """Spoken text with respellings turned back into the book's spelling ('Shyow' -> 'Xiao')."""
    back = {said: name for name, said in fixes.say_as.items() if said and "?" not in name}
    if not back:
        return spoken
    pattern = re.compile(r"(?<!\w)(" + "|".join(map(re.escape, sorted(back, key=len, reverse=True))) + r")(?!\w)")
    return pattern.sub(lambda m: back[m[0]], spoken)


def clock(seconds, sep="."):
    """'01:02:03.456' for subtitles and EPUB durations."""
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def vtt_text(chapters):
    """WebVTT subtitles: one cue per sentence, in the book's spelling."""
    cues = ["WEBVTT", ""]
    for chapter in chapters:
        for sentence in chapter.sentences:
            if sentence.end > sentence.start:
                cues += [f"{clock(sentence.start)} --> {clock(sentence.end)}", sentence.display or sentence.text, ""]
    return "\n".join(cues)


def report_text(name, chapters, ignore=frozenset()):
    """What to listen to again: flagged sentences with their time in the part, voice, and what was heard."""
    lines = [f"Listening check: {name}", ""]
    flags = [(c, s) for c in chapters for s in c.sentences if flagged(s, ignore)]
    total = sum(len(c.sentences) for c in chapters)
    lines.append(f"{len(flags)} of {total} sentences to listen to ({len(chapters)} chapters).")
    for chapter, sentence in flags:
        engine = "Chatterbox" if script.parse_expressive_voice(sentence.voice) else "Kokoro"
        lines += ["", f"[{clock(sentence.start, ',')[:8]}] {chapter.title} - {engine}, {sentence.heard:.0%} heard",
                  f"  meant: {sentence.text}", f"  heard: {sentence.heard_text or '(nothing)'}"]
    return "\n".join(lines) + "\n"


def chapter_marks(m4b):
    """[(title, start s, end s)] from an audiobook's chapter marks."""
    out = subprocess.run(["ffprobe", "-v", "error", "-show_chapters", "-of", "json", str(m4b)],
                         check=True, capture_output=True, text=True).stdout
    import json
    return [(c.get("tags", {}).get("title", ""), float(c["start_time"]), float(c["end_time"]))
            for c in json.loads(out).get("chapters", [])]


CUDA_LIBS = ("nvidia/cublas/lib/libcublasLt.so.12", "nvidia/cublas/lib/libcublas.so.12",
             "nvidia/cudnn/lib/libcudnn*.so.9")


def preload_cuda_libs():
    """Load the CUDA 12 libraries pip installed (with torch) so faster-whisper finds them: on Colab
    (system CUDA 13, December 2026) it failed with 'libcublas.so.12 is not found'."""
    import ctypes
    import glob
    import site
    for pattern in CUDA_LIBS:
        for folder in site.getsitepackages():
            for path in sorted(glob.glob(str(Path(folder) / pattern))):
                ctypes.CDLL(path, mode=ctypes.RTLD_GLOBAL)


def load_model(name="distil-large-v3", device="cuda"):
    """faster-whisper model on the GPU (int8 on a CPU)."""
    if device == "cuda":
        preload_cuda_libs()
    from faster_whisper import BatchedInferencePipeline, WhisperModel   # optional: only for `listen`
    model = WhisperModel(name, device=device, compute_type="float16" if device == "cuda" else "int8")
    return BatchedInferencePipeline(model=model)


def decode(path, start=0.0, end=None):
    """Mono 16 kHz float32 samples of `path` from `start` to `end` seconds (the end of the file if None)."""
    until = ["-to", f"{end:.3f}"] if end is not None else []
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", *until, "-i", str(path),
                          "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "-"],
                         check=True, capture_output=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def transcribe(model, path, start=0.0, end=None):
    """[(word, start s, end s)] heard between `start` and `end` of `path` (default: all of it), in part time."""
    segments, _ = model.transcribe(decode(path, start, end), language="en", word_timestamps=True, batch_size=16)
    return [(w.word, start + w.start, start + w.end) for segment in segments for w in (segment.words or [])]


def write_readalong_epub(path, title, author, chapters, audio_path, cover=None, language="en"):
    """An EPUB 3 with the book's text and the audiobook, highlighted sentence by sentence as it plays."""
    audio_name = "audio" + Path(audio_path).suffix.replace(".m4b", ".m4a")
    smil_ids = [f"smil{i}" for i in range(1, len(chapters) + 1)]
    total = max((c.end for c in chapters), default=0)
    meta = [f'<dc:identifier id="uid">urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, title + author)}</dc:identifier>',
            f"<dc:title>{escape(title)}</dc:title>", f"<dc:creator>{escape(author)}</dc:creator>",
            f"<dc:language>{escape(language)}</dc:language>",
            '<meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>',
            f'<meta property="media:duration">{clock(total)}</meta>',
            '<meta property="media:active-class">-epub-media-overlay-active</meta>']
    meta += [f'<meta property="media:duration" refines="#{sid}">{clock(c.end - c.start)}</meta>'
             for sid, c in zip(smil_ids, chapters)]
    items = ['<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
             '<item id="css" href="style.css" media-type="text/css"/>',
             f'<item id="audio" href="{audio_name}" media-type="audio/mp4"/>']
    spine = []
    for i, sid in enumerate(smil_ids, 1):
        items += [f'<item id="c{i}" href="c{i}.xhtml" media-type="application/xhtml+xml" media-overlay="{sid}"/>',
                  f'<item id="{sid}" href="c{i}.smil" media-type="application/smil+xml"/>']
        spine.append(f'<itemref idref="c{i}"/>')
    if cover:
        items.append(f'<item id="cover" href="cover{cover[0]}" media-type="image/'
                     f'{"png" if cover[0] == ".png" else "jpeg"}" properties="cover-image"/>')
    opf = ('<?xml version="1.0" encoding="utf-8"?>\n<package xmlns="http://www.idpf.org/2007/opf" version="3.0" '
           'unique-identifier="uid" prefix="media: http://www.idpf.org/epub/vocab/overlays/#">\n'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n' + "\n".join(meta) + "\n</metadata>\n"
           "<manifest>\n" + "\n".join(items) + "\n</manifest>\n<spine>\n" + "\n".join(spine) + "\n</spine>\n</package>\n")
    nav = ("".join(f'<li><a href="c{i}.xhtml">{escape(c.title)}</a></li>' for i, c in enumerate(chapters, 1)))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml",
                   '<?xml version="1.0"?>\n<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:'
                   'container"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/'
                   'oebps-package+xml"/></rootfiles></container>\n', compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/style.css", ".-epub-media-overlay-active { background-color: #fff2a8; color: #000; }\n"
                   "body { line-height: 1.5; } h1 { font-size: 1.3em; }\n", compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/nav.xhtml", xhtml(title, f'<nav epub:type="toc"><h1>Contents</h1><ol>{nav}</ol></nav>'),
                   compress_type=zipfile.ZIP_DEFLATED)
        for i, chapter in enumerate(chapters, 1):
            z.writestr(f"OEBPS/c{i}.xhtml", xhtml(chapter.title, chapter_body(i, chapter)),
                       compress_type=zipfile.ZIP_DEFLATED)
            z.writestr(f"OEBPS/c{i}.smil", chapter_smil(i, chapter, audio_name), compress_type=zipfile.ZIP_DEFLATED)
        if cover:
            z.writestr(f"OEBPS/cover{cover[0]}", cover[1], compress_type=zipfile.ZIP_STORED)
        z.write(audio_path, f"OEBPS/{audio_name}", compress_type=zipfile.ZIP_STORED)   # already compressed


def xhtml(title, body):
    return ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n<html xmlns="http://www.w3.org/1999/xhtml" '
            'xmlns:epub="http://www.idpf.org/2007/ops"><head><meta charset="utf-8"/>'
            f'<title>{escape(title)}</title><link rel="stylesheet" href="style.css"/></head><body>{body}</body></html>\n')


def chapter_body(i, chapter):
    """The chapter's sentences as spans (ids c<i>s<n>), grouped into paragraphs."""
    html, paragraph = [f'<h1>{escape(chapter.title)}</h1>'], []
    for n, sentence in enumerate(chapter.sentences, 1):
        paragraph.append(f'<span id="c{i}s{n}">{escape(sentence.display or sentence.text)}</span>')
        if sentence.paragraph_end:
            html.append("<p>" + " ".join(paragraph) + "</p>")
            paragraph = []
    if paragraph:
        html.append("<p>" + " ".join(paragraph) + "</p>")
    return "\n".join(html)


def chapter_smil(i, chapter, audio_name):
    """Media overlay: each sentence span and its stretch of the audiobook."""
    pars = "\n".join(
        f'<par id="c{i}p{n}"><text src="c{i}.xhtml#c{i}s{n}"/><audio src={quoteattr(audio_name)} '
        f'clipBegin="{s.start:.3f}s" clipEnd="{s.end:.3f}s"/></par>'
        for n, s in enumerate(chapter.sentences, 1) if s.end > s.start)
    return ('<?xml version="1.0" encoding="utf-8"?>\n<smil xmlns="http://www.w3.org/ns/SMIL" '
            'xmlns:epub="http://www.idpf.org/2007/ops" version="3.0"><body>'
            f'<seq id="c{i}seq" epub:textref="c{i}.xhtml" epub:type="chapter">\n{pars}\n</seq></body></smil>\n')


def plain_text(chapters):
    """The audiobook's text, chapter by chapter, in the book's spelling."""
    out = []
    for chapter in chapters:
        out.append(chapter.title)
        paragraph = []
        for sentence in chapter.sentences:
            paragraph.append(sentence.display or sentence.text)
            if sentence.paragraph_end:
                out.append(" ".join(paragraph))
                paragraph = []
        out.append("")
    return "\n\n".join(out)
