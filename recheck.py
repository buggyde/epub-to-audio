"""Check each chapter by ear before it joins the audiobook, and fix lines that came out wrong.

A speech recogniser (Whisper, see listen.py) hears the whole chapter; sentences with too few of
their words heard are checked again on their own, then re-spoken:
- a Chatterbox (emotional) line gets fresh takes, and if those still come out cut short,
  Kokoro says it in the same character's voice (calmer, but every word is there);
- a Kokoro line gets one take at a slightly different speed.
Lines still wrong after that are kept and listed in the part's check report, for a person to hear.

Every chapter's sentences are saved (lossless FLAC, with the plan that orders them) so a line can be
fixed later without speaking the chapter again; after the part is joined, the chapters and their
sentences go into one archive next to the .m4b (owner's rule, December 2026: keep them, compressed).
"""
import io
import json
import zipfile
from dataclasses import asdict, dataclass

import audio
import listen
import script

CHATTERBOX_RETAKES = 2    # fresh Chatterbox takes before Kokoro says the line instead
KOKORO_RETAKE_SPEED = 0.97   # Kokoro is repeatable: the same speed gives the same audio


@dataclass
class Fix:
    """One flagged line and what was done about it."""
    chapter: int
    text: str
    voice: str
    heard_before: float
    action: str           # 'fine on its own', 'new Chatterbox take', 'Kokoro instead', 'Kokoro retake', 'still wrong'
    heard_after: float
    final_voice: str

    @property
    def fixed(self):
        return self.action != "still wrong"


def heard_alone(hear, wav, text, voice, ignore):
    """A sentence aligned against what the recogniser hears in its own WAV."""
    return listen.align([listen.Sentence(text=text, voice=voice)], hear(wav), 0.0, None, ignore)[0]


def flagged_sentences(heard, plan, ignore):
    """[(index among the plan's sentences, aligned Sentence)] for sentences the chapter check flags,
    given the words heard in the whole chapter."""
    sentences = listen.align(listen.plan_sentences(plan), heard, 0.0, None, ignore)
    return [(i, s) for i, s in enumerate(sentences) if listen.flagged(s, ignore)]


def retakes(job, engine_id, chunk_dir):
    """The jobs to try, in order, for a line that came out wrong: [(action, job)]."""
    voice, speed, text, wav = job
    expressive = script.parse_expressive_voice(voice)
    if expressive:
        kokoro_voice = expressive[0]
        return ([("new Chatterbox take", job)] * CHATTERBOX_RETAKES
                + [("Kokoro instead", (kokoro_voice, 1.0, text,
                                       audio.chunk_path(chunk_dir, engine_id, kokoro_voice, 1.0, text)))])
    slower = speed * KOKORO_RETAKE_SPEED
    return [("Kokoro retake", (voice, slower, text, audio.chunk_path(chunk_dir, engine_id, voice, slower, text)))]


def fix_sentence(hear, speak_all, job, engine_id, chunk_dir, ignore):
    """Try the retakes for one flagged line; returns (the job to keep, action, share heard)."""
    voice, _, text, wav = job
    first = heard_alone(hear, wav, text, voice, ignore)
    if not listen.flagged(first, ignore):
        return job, "fine on its own", first.heard   # the whole-chapter pass misheard it
    best = (job, "still wrong", first.heard)
    for action, attempt in retakes(job, engine_id, chunk_dir):
        attempt[3].unlink(missing_ok=True)   # engines keep an existing WAV: make them speak again
        speak_all([attempt])
        result = heard_alone(hear, attempt[3], attempt[2], attempt[0], ignore)
        if not listen.flagged(result, ignore):
            return attempt, action, result.heard
        if script.parse_expressive_voice(best[0][0]) and not script.parse_expressive_voice(attempt[0]):
            best = (attempt, "still wrong", result.heard)   # a whole calm line beats a clipped emotional one
    return best


def sentence_indexes(pieces):
    """Positions in `pieces` of the sentences (not the pauses), in order."""
    return [i for i, piece in enumerate(pieces) if not isinstance(piece, int)]


def check_and_fix(hear, speak_all, engine_id, number, plan, pieces, jobs, draft, chunk_dir, ignore, bitrate):
    """Check the encoded chapter `draft`; re-speak flagged lines and re-encode it if any changed.

    Returns (pieces, jobs, fixes, heard): the kept takes in place, and the words heard in the final
    chapter with their times (kept so the read-along and subtitles needn't hear it again)."""
    pieces, jobs, fixes = list(pieces), list(jobs), []
    where = sentence_indexes(pieces)
    heard = hear(draft)
    for index, sentence in flagged_sentences(heard, plan, ignore):
        kept, action, heard = fix_sentence(hear, speak_all, jobs[index], engine_id, chunk_dir, ignore)
        fixes.append(Fix(number, sentence.text, sentence.voice, sentence.heard, action, heard, kept[0]))
        jobs[index], pieces[where[index]] = kept, kept[3]
    if any(fix.action != "fine on its own" for fix in fixes):   # a take was re-spoken
        audio.encode_chapter(pieces, draft, bitrate)
        heard = hear(draft)   # the times moved
    return pieces, jobs, fixes, heard


def flac_bytes(wav):
    """A WAV as lossless FLAC (about half the size)."""
    import soundfile as sf
    data, rate = sf.read(str(wav))
    buffer = io.BytesIO()
    sf.write(buffer, data, rate, format="FLAC", subtype="PCM_16")
    return buffer.getvalue()


def save_sentences(pieces, jobs, fixes, heard, path):
    """Write a chapter's sentences as FLAC, with plan.json (pauses, files, voices, text), the check
    results and heard.json (words heard in the finished chapter, seconds from its start) into the zip `path`."""
    files = iter(f"{n:04d}.flac" for n in range(1, len(jobs) + 1))
    plan, job_of = [], iter(jobs)
    tmp = path.with_name(path.stem + ".tmp.zip")
    with zipfile.ZipFile(tmp, "w") as z:
        for piece in pieces:
            if isinstance(piece, int):
                plan.append({"pause_ms": piece})
                continue
            voice, speed, text, wav = next(job_of)
            name = next(files)
            z.writestr(name, flac_bytes(wav), compress_type=zipfile.ZIP_STORED)
            plan.append({"file": name, "voice": voice, "speed": speed, "text": text})
        z.writestr("plan.json", json.dumps(plan, ensure_ascii=False, indent=1), compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("check.json", json.dumps([asdict(f) for f in fixes], ensure_ascii=False, indent=1),
                   compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("heard.json", json.dumps([[w, round(s, 3), round(e, 3)] for w, s, e in heard], ensure_ascii=False),
                   compress_type=zipfile.ZIP_DEFLATED)
    tmp.replace(path)


def sentences_path(work_dir, number):
    return work_dir / f"ch{number:05d}-sentences.zip"


def chapter_fixes(work_dir, number):
    """The check results saved with chapter `number`'s sentences ([] if it wasn't checked)."""
    path = sentences_path(work_dir, number)
    if not path.exists():
        return []
    with zipfile.ZipFile(path) as z:
        return [Fix(**row) for row in json.loads(z.read("check.json"))]


def build_checked_chapter(hear, speak_all, engine_id, number, plan, out, chunk_dir, work_dir, ignore, bitrate):
    """Speak, check, fix and encode chapter `number` into `out`, saving its sentences in `work_dir`.

    `out` appears only when everything is done, so an interrupted chapter is made again."""
    pieces, jobs = audio.plan_jobs(plan, engine_id, chunk_dir)
    speak_all(jobs)
    draft = out.with_name(out.stem + ".draft.m4a")
    audio.encode_chapter(pieces, draft, bitrate)
    pieces, jobs, fixes, heard = check_and_fix(hear, speak_all, engine_id, number, plan, pieces, jobs, draft,
                                               chunk_dir, ignore, bitrate)
    save_sentences(pieces, jobs, fixes, heard, sentences_path(work_dir, number))
    draft.replace(out)
    for wav in chunk_dir.glob("chunk-*.wav"):   # the kept takes are in the sentences zip now
        wav.unlink()
    return fixes


def saved_heard(archive, number, offset):
    """The words the check heard in chapter `number` ([(word, start s, end s)] shifted by `offset`, its
    start in the part), from the part's chapters archive; None if it isn't there (an unchecked part)."""
    if not archive.exists():
        return None
    with zipfile.ZipFile(archive) as z:
        name = f"sentences/ch{number:05d}/heard.json"
        if name not in z.namelist():
            return None
        return [(w, s + offset, e + offset) for w, s, e in json.loads(z.read(name))]


def report_text(name, fixes, chapters):
    """What the check found and did for one part."""
    lines = [f"Check before joining: {name}", "",
             f"{chapters} chapters checked, {len(fixes)} lines flagged, "
             f"{sum(f.fixed for f in fixes)} fixed or fine, {sum(not f.fixed for f in fixes)} still to listen to."]
    for title, keep in (("Still to listen to", False), ("Fixed", True)):
        rows = [f for f in fixes if f.fixed == keep]
        if rows:
            lines += ["", f"{title}:"]
            lines += [f"  [ch {f.chapter}] {f.action}: {f.heard_before:.0%} -> {f.heard_after:.0%} heard  {f.text}"
                      for f in rows]
    return "\n".join(lines) + "\n"


def archive_part(chapter_files, numbers, work_dir, path):
    """Zip the part's chapter .m4a files and each chapter's sentences into `path`, then remove them
    from `work_dir`. Audio is stored as is (already compressed)."""
    tmp = path.with_name(path.stem + ".tmp.zip")
    with zipfile.ZipFile(tmp, "w", allowZip64=True) as z:
        for chapter in chapter_files:
            z.write(chapter, f"chapters/{chapter.name}", compress_type=zipfile.ZIP_STORED)
        for number in numbers:
            sentences = sentences_path(work_dir, number)
            if not sentences.exists():
                continue
            with zipfile.ZipFile(sentences) as inner:
                for item in inner.infolist():
                    z.writestr(f"sentences/ch{number:05d}/{item.filename}", inner.read(item),
                               compress_type=item.compress_type)
    tmp.replace(path)
    for chapter in chapter_files:
        chapter.unlink()
    for number in numbers:
        sentences_path(work_dir, number).unlink(missing_ok=True)
