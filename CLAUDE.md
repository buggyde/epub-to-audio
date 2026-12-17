# Agent guide: epub-to-audio

Turns EPUBs into `.m4b` audiobooks with a local Ollama speech model. Owner: Richard
(GitHub `buggyde`). Read this first, then `docs/WORKLOG.md` for history and current status,
`docs/TESTING.md` before changing any rule, and `README.md` for the user-facing view.

## Working rules (the owner's standing preferences)

- **Commit to `staging`**, never straight to `main`. Push after each finished piece of work.
- **No duplication**: search for existing code before adding new; reuse and say why if not.
- **Single responsibility**: one function, one job, named for it, testable alone.
- **Framework first**: use a library before building custom (ebooklib, num2words, wordfreq,
  static-ffmpeg are deliberate choices).
- **End to end**: finish and test one feature before starting the next.
- **Security**: no secrets in code; validate input; no custom crypto.
- Never commit EPUBs, audio, or excerpts of copyrighted books (`.gitignore` covers the
  generated files; keep test books outside the repo).

## Layout

| File | Job |
|---|---|
| `epub2audiobook.py` | CLI: `check`, `sample`, `convert`, `script`, `pronounce`; report writing; orchestration |
| `textprep.py` | Reading the EPUB, cleaning rules, speakable text, chunk plan, fixes file, report checks |
| `profiles.py` | Rule profiles (`general`, `translated`, `chinese`) and auto-detection |
| `pinyin.py` | Chinese name detection and English respelling |
| `pronounce.py` | `pronounce` command: LLM respellings for unusual names, appended to the fixes file |
| `script.py` | Multi-voice scripts: quote splitting, LLM speaker attribution, cast file, per-line plan |
| `tests/` | Offline unit tests (`python -m unittest discover tests`), fake LLM, no books needed |
| `colab/` | Colab notebook (and its generator) for GPU runs: Kokoro on CUDA, Chatterbox dialogue, Colab's built-in LLM |
| `recheck.py` | `convert --check`: hear each chapter before joining, re-speak flagged lines, keep sentences; part archive |
| `audio.py` | Ollama speech requests, per-chapter AAC with pauses/trim/loudness, M4B assembly |

### Pipeline

1. `read_chapters` (textprep): spine order, TOC titles and Book sections, skips contents /
   front-back matter / index pages, flags empty chapters, rebuilds chapters when files are not
   chapters (`rebuild_chapters`).
2. `drop_identical_chapters`, then the fixes file's `!!` chapter skips.
3. `clean_chapter(chapter, profile, drops)`: rejoins broken lines, strips inline notes/brackets
   per profile, drops junk paragraphs, removes repeated titles, keeps scene breaks as
   `SCENE_BREAK`, refines the title (fuller title, chapter name from the next line).
4. `speech_text`: spoken titles, fixes-file respellings, dashes, broken characters, sound
   effects, numbers to words.
5. `plan_speech` / `sentence_plan`: one request per sentence, pauses from how each sentence
   ends, paragraphs and scene breaks (shared by single-voice and `--script` paths).
5b. With `--script` (`script.py`): `split_quotes` cuts paragraphs into narration/quote spans
   (text never changes), the LLM names each quote's speaker (OmniRoute, free models, key from
   env/key file), lines are cached in `<book>.scripts/`, voices in `<book>.cast.txt`, and
   `plan_script` builds a per-line plan with a voice and speed per line. The cast file is
   append-only (`append_cast`); new names go through `identify_new_speakers` (alias of an earlier
   character? gender?) in one LLM call; `speaker_genders` (name, then majority of lines) picks
   the male/female voice pool; `gender_mismatches` warns about wrong-gender voices without
   changing them; `series.cast.txt` in the book's folder is shared by a series.
5c. Speaking: `render_plan` collects every missing sentence and `audio.KokoroPool` speaks them
   in parallel (3 processes x 3 threads by default).
5d. With `--dialogue-engine chatterbox`: quotes whose delivery shows emotion get the voice
   `cb:<kokoro voice>:<exaggeration>`; `with_expressive_dialogue` sends them to
   `audio.ChatterboxSpeaker` (GPU) with the character's Kokoro voice as the reference clip.
5e. With `--check` (`recheck.py`): each chapter is encoded as a draft, Whisper hears it, flagged lines
   are checked alone, then re-spoken (2 Chatterbox takes, then Kokoro; Kokoro lines once at 0.97 speed);
   kept takes are saved as FLAC with `plan.json` and `heard.json` (word times of the finished chapter,
   reused by `listen`) in `chNNNNN-sentences.zip`. After the join,
   `finish_part` writes `<part> - check.txt` and zips chapters + sentences into `<part> - chapters.zip`
   (`--no-archive` deletes them instead).
6. `audio.encode_chapter`: one ffmpeg filter graph per chapter (trim edges, pauses,
   loudnorm -18 LUFS) to `.m4a`; `build_m4b` joins chapters per part with chapter marks and cover.

### Rule levels

1. **General** (every book): in `textprep.py`, always on.
2. **Profile** (kind of book): `profiles.py` flags switch rule groups on. Add a profile for a
   new kind of book; do not put kind-specific rules in the general path.
3. **Per book**: the `<book>.fixes.txt` file next to each EPUB (`@profile`, `Name = Say-as`,
   `! paragraph pattern`, `!! chapter title pattern`). Generated by `check`, edited by the user.

## How rules get added (the process that has worked)

1. Run `check` on the new EPUB; read `<book>.check.txt` and `<book>.cleaned.txt`.
2. Unpack the EPUB and look at the raw HTML/TOC for anything odd.
3. Write the rule in the right level (general / profile / fixes file), with a comment naming
   the book that needed it.
4. **Re-run `check` on every test book** and compare the removal counts with the table in
   `docs/TESTING.md`. Every change in a count must be explained before committing; several
   rules have been caught deleting real story text this way.
5. Add a row to the README rules table and an entry to `docs/WORKLOG.md`; commit to `staging`.

## Running it

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python epub2audiobook.py check  BOOK.epub
.venv/bin/python epub2audiobook.py sample BOOK.epub --host 127.0.0.1:11435
.venv/bin/python epub2audiobook.py convert BOOK.epub --chapters 1-3 --host 127.0.0.1:11435
```

ffmpeg: system ffmpeg if present, else the `static-ffmpeg` package (no admin rights needed).
On the owner's laptop see "Machine setup" in `docs/WORKLOG.md` for the Ollama port.
