# Work log

Newest status first, then history. Times are UTC on 2026-12-09.

## Current status and next steps

**Code**: `check`, `sample` and `convert` all work and are tested on 8 books (see
`docs/TESTING.md`). Everything is on `staging`; nothing merged to `main` yet.

**Demo (voice samples) is not done yet.** Blockers and what was done on the owner's laptop
(`BugBoxU26`, user `buggyde`, Intel Iris Xe graphics, no NVIDIA GPU, no admin access for the agent):

- The system Ollama (`/usr/local/bin/ollama`, 0.32.13) is too old for the `phonon` speech model
  (registry answers 412). Updating it needs sudo, so a newer Ollama (v0.40.21) was unpacked to
  `~/opt/ollama-latest` and started as a second server on **port 11435**
  (`OLLAMA_HOST=127.0.0.1:11435 ~/opt/ollama-latest/bin/ollama serve`, log
  `/tmp/ollama-latest-serve.log`). The original Ollama on 11434 is untouched.
- `ollama pull phonon` on 11435 then failed: *this model requires MLX support, but the MLX runtime
  is not available*. The MLX add-on (`ollama-linux-amd64-mlx.tar.zst`) was being downloaded and
  extracted over `~/opt/ollama-latest` (log `/tmp/ollama-mlx.log`, prints `MLX_DONE`) when the
  connection to the laptop dropped. **Unverified** whether phonon's MLX runtime runs on this
  CPU-only Intel laptop.
- Repo cloned to `~/Projects/Personal/epub-to-audio` (branch `staging`) with `.venv`
  (Python 3.14, requirements + static-ffmpeg installed).
- No EPUBs are on the laptop; they are on Google Drive (buggyde). Plan was to send short text
  excerpts of three books and build small EPUBs locally for `sample`.

Next steps:
1. On the laptop: check `/tmp/ollama-mlx.log` for `MLX_DONE`, restart the 11435 server, retry
   `OLLAMA_HOST=127.0.0.1:11435 ~/opt/ollama-latest/bin/ollama pull phonon`.
2. If MLX can't run on this machine: run phonon on a machine that can (the owner mentioned
   "bugboxu24" having a speech model) and point `--host` at it, or add a different TTS backend
   that speaks the same OpenAI `/v1/audio/speech` API (e.g. Kokoro via a local server).
3. Get EPUBs onto the laptop (download from Drive), run `sample`, send the owner the four
   voice files and the speed line ("Ns of audio in Ms") to estimate whole-book time.
4. Tune: owner's voice choice, names that sound wrong (fixes file), pause lengths.
5. Ideas not built: per-series fixes file shared across volumes (Martial Peak has 30+
   volumes on Drive); splitting a long first section at plain-paragraph headings
   (Silmarillion's Foreword/Ainulindalë/Valaquenta); automated tests from the corpus.

Known limitations: an unquoted, capitalised question followed by a lowercase non-pronoun word
("Why? because…") can be mistaken for a broken character; broken-character guesses are
sometimes wrong (Húrin → "Hérin") and are marked `(guessed)` for review.

## History

### 19:00 First version
Owner asked to turn EPUBs into audiobooks with a local Ollama TTS model. Found Ollama's speech
API (`/v1/audio/speech`, model `phonon`, 4 voices, 4,096-char input limit). Built a single script:
EPUB to chapters, chunks, OpenAI SDK speech calls, ffmpeg M4B with chapter marks. Tested with a
fake speech server.

### Martial World (first real EPUB)
2,280 chapters, 28M characters. Found: title repeated 2-3 times per chapter, contents page in
the spine, "…" scene breaks, translator credits/notes, pinyin names. Restructured into
`check` (report + cleaned text + fixes file) and `convert` (parts of 100 chapters, resumable,
per-chapter AAC so disk use stays small). Pinyin respelling (Xiao → Shyow). Caught a duplicate
chapter (752) and a missing one (415); split chapters (314.2, 924(A)) understood.

### Repo
GitHub `buggyde/epub-to-audio` created by the owner; code on `staging`.

### Coiling Dragon
21 Books with numbering restarting per Book: Book sections from nested TOC, "Book ten" spoken
once. Pinyin glosses `Dylla [Dai'ya] Leon` removed, Chinese characters removed, Chronology
skipped. Added wordfreq so English words ("Chinese") and Western names (Monica) aren't respelled.

### Desolate Era
"Book 1, Chapter 6 - …" titles with flat TOC: Book split out of the title. Brackets classified:
footnotes `[1. …]` and glosses after names (`Golden Crow [Sun]`) removed, technique names
(`Ning's [Starseizing Hand]`, 355 uses) kept. Fixed a bug where a footnote containing a link
dropped the whole story paragraph. Blank chapter page flagged.

### Natural audio
Pauses (1.5 s titles/scene breaks, 0.45 s between chunks), 1,200-char chunks at paragraph ends,
per-chunk edge-silence trim (peak detection: ffmpeg 6.1's rms mode removed everything),
loudnorm -18 LUFS, `sample` command comparing voices.

### Profiles
Owner has non-Asian books too: rules split into `general` / `translated` / `chinese` with
auto-detection recorded as `@profile` in the fixes file. Front/back matter, Roman numeral
chapters, footnote markers `[1]` made general.

### Dune (PDF conversion)
Whole book in 9 size-split files: chapters rebuilt at the repeated `= = = = = =` separator,
"Book Two / MUAD'DIB" lines become Books, front matter dropped, "Appendix III" labels as titles,
glossary skipped, `--` to dashes, broken lines rejoined.

### Warlock of the Magus World
In-story bracketed AI messages (`[Beep! … Please take note!]`) were being deleted as translator
notes: notes must now start with a marker (TL, Note, Translator's note) or be short explanations.
Placeholder EPUB title ignored. Broken mid-word titles repaired ("Marvel Blue Cit" + "y").

### I Shall Seal the Heavens
Combined chapters ("Chapter 582 and 583"), shouted/stretched sound effects
("RUUUUUUMMMMBLLLLE!" → "Ruumble!"), web leftovers ("(click here for the soundtrack)",
`[collapse]`), footnotes without a dot (`[1 If you want…]`, but not `[108 Swords…]`).

### The Silmarillion
Heading-only page + text page per chapter (title carried over, no false "empty"); chapter name
from the line after a bare "Chapter 1"; index skipped; broken characters (`F?anor`) detected,
accented spelling guessed into the fixes file. Chapter marks now use cleaned titles.

### 20:30 Demo attempt on the laptop, broken-character fixes
See current status above. Also fixed the broken-character rule mistaking real questions for lost
letters (before a closing quote; unquoted thoughts like "Where is Paul? she asked herself.").
Added `static-ffmpeg` fallback so no admin rights are needed for ffmpeg.
