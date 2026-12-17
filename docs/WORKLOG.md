# Work log

Newest status first, then history. Times are UTC on 2026-12-09.

## Current status and next steps

**2026-12-16: emotional dialogue pilot on Colab (Martial World chapters 1-50).** The owner
found Kokoro "lifeless" and, after the engine comparison (Kokoro / Chatterbox / Gemini) and a
cost estimate (Martial World is 2,276 chapters, about 530 h of audio, 19% dialogue), chose a
pilot: Kokoro narrates, Chatterbox speaks emotional quotes, on the owner's Colab Pro GPU.
- New: `convert --dialogue-engine chatterbox` (`script.delivery_exaggeration`, expressive
  voices `cb:<kokoro voice>:<exaggeration>` in the plan, `audio.ChatterboxSpeaker`,
  `epub2audiobook.with_expressive_dialogue`). Each character's reference clip is their own
  Kokoro voice reading `audio.REFERENCE_TEXT`, so voices persist from the cast file.
  `--kokoro-device cuda` (onnxruntime-gpu, `preload_dlls`), `--llm-url colab`
  (`script.ColabChat` over `google.colab.ai`; works only in the notebook's own process, not
  `!python`). 37 offline tests pass. Notebook: `colab/Martial World pilot.ipynb` (built by
  `colab/make_pilot_notebook.py`).
- Colab findings: Chatterbox pins torch 2.6, so Colab's torchvision must be uninstalled and the
  session restarted; kokoro-onnx pulls CPU onnxruntime, so it is swapped for onnxruntime-gpu
  (Kokoro then reports `CUDAExecutionProvider`). Chatterbox on a T4: about 1x real time.
  Colab models seen: gemini-3.1-pro-preview, 3.5-flash-lite, 3.6-flash, 3.8-flash.
  The in-cell `files.upload()` widget sits in an iframe the browser agent can't reach; the
  Files panel upload works. The EPUB (12.3 MB) was split in two for the 10 MB upload limit.
- Chapter 1 (scripted in 30 s by gemini-3.6-flash, 18 of 54 lines dialogue) took 4.1 min
  including the Chatterbox download and came out at 11 min 15 s (the Kokoro-only version was
  11 min 16 s). Chapters 1-50 started at 06:17 UTC.
- **Pilot done 08:30 UTC**: chapters 1-50 in 134 min on a T4 -> `Martial World - Part 01.m4b`
  (11 h 41 min, 50 chapter marks, 364 MB at 64k). Scripts: 3,255 lines, 888 dialogue, 218 of them
  emotional and spoken by Chatterbox (about a quarter of the dialogue); every quote placed by
  gemini-3.6-flash. Cast warning: Senior Liu got am_onyx but is female (cast file is append-only,
  so fix by hand). Output sits on Colab's temporary disk until the owner downloads it or allows a
  Drive copy. Next idea from the owner: prescan the book for its cast and document each character
  (gender, lines, first/last chapter, aliases, description) to choose voices before speaking.

**Code**: `check`, `sample` and `convert` all work and are tested on 8 books (see
`docs/TESTING.md`). Everything is on `staging`; `main` was fast-forwarded to `staging` at 23:20 on the owner's request (commit 1043a8d).

**Demo done (21:30) with Kokoro** on the owner's laptop, in
`~/Projects/Personal/epub-to-audio/samples/` (gitignored): `Desolate Era - demo.m4b` (Book 1
Chapter 1, 17 min 8 s of audio made in 7 min 14 s, about 2.4x real-time on CPU) and 1.5-minute
voice samples for `bm_george`, `bm_lewis`, `bf_emma`, `bf_isabella`. Built from `demo.json`
(chapter text) with `samples/make_demo_epub.py` because the full EPUBs aren't on the laptop.
Whole-book estimate at this speed: Desolate Era (~322 h audio) about 5.5 days of compute.

**Machine setup (BugBoxU26)**: Kokoro is shared by all projects: model and voices in
`~/.local/share/kokoro/`, `KOKORO_MODEL`/`KOKORO_VOICES` set in `~/.profile`, `~/.bashrc` and
`~/.config/environment.d/kokoro.conf`, a `kokoro-say` command in `~/.local/bin` (own venv in
`~/.local/share/kokoro/venv`), guide in `~/.local/share/kokoro/README.md`, and a note in
`~/.claude/CLAUDE.md`. `~/Projects/Side/sendsalot-audio` uses it through symlinks. The converter's
default engine is Kokoro and it reads those env vars.

Waiting on the owner: favourite voice, and names/sounds that came out wrong.

**Multi-voice script route (22:20)**: owner found the single-voice demo badly paced and asked
for the script route. `script.py` + `script` command + `convert --script` are built and
tested (`tests/test_script.py`, 10 offline tests). On the demo chapter: 178 lines, 73 of them
dialogue, every quote attributed, 28 s of LLM time with `ddgw/tinfoil/gpt-oss-120b` via
OmniRoute; attribution checked by eye and correct (soldiers, Minotaur God, Lord Cui, Ji Ning).
Multi-voice demo was being spoken on the laptop into
`samples/multivoice/Desolate Era - demo.m4b` (log `/tmp/convert-mv.log`); per-line synthesis is
slower than one voice (about 180 short requests), roughly 15 min for the 17-min chapter.
Cast for the demo: `samples/Desolate Era - demo.cast.txt` (Lord of Cui Palace aliased to Lord Cui).
OmniRoute key: `/home/buggyde/Projects/Side/sendsalot-audio/.omniroute-key`, passed with
`LLM_API_KEY_FILE=...` (never print it).

**Ollama phonon (abandoned on this laptop)**: what was tried
(`BugBoxU26`, user `buggyde`, Intel Iris Xe graphics, no NVIDIA GPU, no admin access for the agent):

- The system Ollama (`/usr/local/bin/ollama`, 0.32.13) is too old for the `phonon` speech model
  (registry answers 412). Updating it needs sudo, so a newer Ollama (v0.40.21) was unpacked to
  `~/opt/ollama-latest` and started as a second server on **port 11435**
  (`OLLAMA_HOST=127.0.0.1:11435 ~/opt/ollama-latest/bin/ollama serve`, log
  `/tmp/ollama-latest-serve.log`). The original Ollama on 11434 is untouched.
- `ollama pull phonon` on 11435 then failed: *this model requires MLX support, but the MLX runtime
  is not available*. The MLX add-on was installed over `~/opt/ollama-latest`, but Ollama's Linux
  MLX build is CUDA-only (`mlx_cuda_v13`) and fails to load without an NVIDIA GPU. **phonon cannot
  run on this laptop.** `~/opt/ollama-latest` (about 3.7 GB) can be deleted; the server on 11435
  is not needed.
- Repo cloned to `~/Projects/Personal/epub-to-audio` (branch `staging`) with `.venv`
  (Python 3.14, requirements + static-ffmpeg installed).
- No EPUBs are on the laptop; they are on Google Drive (buggyde). Plan was to send short text
  excerpts of three books and build small EPUBs locally for `sample`.

**Speed, pacing, voices, names (23:25)**, all on `staging`, 23 offline tests pass:
- Parallel Kokoro (`audio.KokoroPool`, 3 processes x 3 threads; benchmark
  `samples/bench_kokoro.py`, noisy because the laptop was busy: 1x12 threads 1.4x real-time,
  2x4 2.1x, 3x3 2.4x, 4x2 1.1x, 6x2 1.3x).
- Sentence-by-sentence pacing for both paths, Kokoro speed 0.95 by default.
- Cast file append-only, LLM alias check for new names, `series.cast.txt` / `--cast`.
- `pronounce` command: on the demo it added `Ji = Jee`, `Devas = Dee-vas` (Sanskrit is closer
  to "Day-vas": owner to check by ear).
- Demo results (Book 1 Ch 1): single voice v1 17:08 audio; multi-voice v1
  (`samples/multivoice/`) 19:19 audio in about 16 min; multi-voice v2 with all of the above
  (`samples/multivoice2/`) 21:51 audio in 9:04, 2.4x real-time. Audio is longer because of the
  sentence pauses and 0.95 speed. The v2 run reused the cached script and cast: no LLM calls,
  every character kept the voice from v1.

**Voice gender (23:30)**: owner asked that male characters always get male voices and female
characters female ones. Before, gender came from a speaker's first line only and "unknown"
fell to the male pool. Now: name ("Unknown female") > majority of the speaker's lines > the
LLM (asked in the same call as the alias check, `identify_new_speakers`). The gender is written
as a comment in the cast file; `gender_mismatches` warns (never edits) when a cast voice's
gender (`bm_`/`am_` male, `bf_`/`af_` female) disagrees. 27 offline tests. The demo cast is
all male and correct; not re-run on the laptop.

**Regression re-run (23:35)**: all 7 real books re-checked after today's changes (script route,
sentence pacing, pronounce, casting); every count matches `docs/TESTING.md`. Added LLM outage
handling before the first full-book run: when no model answers a piece, wait 60/180/600 s and
retry; a chapter left with >20% of quotes unplaced is narrated but its script isn't cached.

**Martial World full conversion RUNNING (started 23:29)** on BugBoxU26 as a systemd user
service `audiobook-martial-world` (nice 10, restarts after a crash and resumes; linger is on).
- Book folder: `~/Audiobooks/Martial World/` (EPUB copied from `~/Downloads`, fixes file with
  pinyin respellings + 35 LLM respellings from `pronounce`, `Kismet` removed by hand, cast file
  `Martial World.cast.txt`, scripts `Martial World.scripts/`, work dir `Martial World.work/`).
- Command: `convert --script --author "Er Gen"` (defaults: bm_george narrator, 0.95 speed,
  3 workers x 3 threads, 100 chapters per .m4b = 23 parts). Log `~/Audiobooks/martial-world-convert.log`.
- Estimate from the demo's rate: about 525 h of audio, about 9-12 days of compute, about 15 GB.
  Each part (100 chapters, about 23 h of audio) lands after roughly 10-12 hours. Pauses while
  the laptop sleeps.
- Status: `systemctl --user status audiobook-martial-world`; progress: `tail -f
  ~/Audiobooks/martial-world-convert.log`; stop: `systemctl --user stop audiobook-martial-world`;
  restart with the same command (it resumes). From a non-login shell first export
  `XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus`.
- Code changes from this run: `pronounce` now skips English words, plurals and compounds, and
  pinyin names in Chinese books (first pass suggested Elysium = Ee-ly-zhum etc.).

**Martial World run, morning check (07:00)**: only 30 chapters in 7.5 h. From about 01:45 the
ddgw gateway rate-limited every ddgw model (429 "Failed to acquire VQD token"), so the primary
and its ddgw fallback failed together; chapters 25-30 waited up to 57 min each and came out
narrated (their scripts weren't cached, as designed). Probe (`samples/model_probe.py`):
`claude-codex-free` 1.9 s and `auto/best-free` 2.4 s answered correctly; `unc/...Qwen` needs a key,
pollinations nemotron-lightning 67 s. `--llm-fallback` is now a comma-separated list, default
`claude-codex-free,auto/best-free`. Service restarted 07:10 with the new code; chapters 25-30
re-scripted and re-spoken automatically (their plans changed, so their audio is remade).
Also spotted: chapter marks showed respellings ("Qin Shing-shwen", "Moo-ee’s Doubts"). Now
`Fixes.repair` applies only broken-character fixes (keys with `?`) to chapter marks; restarted
again before part 1 (chapters 1-100) was assembled, so no finished file has the wrong titles.

**Expressive voices (07:30-08:00)**: owner: voices "plain and emotionless"; full run stopped at
chapter 29 (`systemctl --user stop audiobook-martial-world`; the 29 chapter .m4a are kept in
`Martial World.work/`); work limited to chapter 1 until an engine is chosen. Kokoro has no
emotion control. Options tested on the laptop (no NVIDIA GPU):
- Chatterbox (MIT, Resemble AI) in its own venv `~/.local/share/chatterbox/venv` (Python 3.11
  via uv, CPU torch, `setuptools<81` needed for its watermarker): 7.4 s of speech in 63 s
  (about 0.12x real time), so dialogue-only for a whole book would take weeks. `nano=True` turbo
  isn't in the released package.
- Gemini `gemini-3.1-flash-tts-preview` (google-genai, `api_version="v1beta"` needed): 6.8 s
  in 4.3 s, audio tags like `[angry, shouting]`. Free tier: 3 requests/minute per model.
  Key in `~/.config/gemini-key` (mode 600), passed as GEMINI_API_KEY, never printed.
- Comparison of chapter 1 in `~/Audiobooks/Martial World/compare/` (A Kokoro only, B Kokoro +
  Chatterbox dialogue, C Kokoro + Gemini dialogue, D Gemini only), made by
  `samples/compare_engines.py` (test only, not in the repo). Log `/tmp/compare.log`.
- Cast file problems seen: LLM typo names got their own voice ('Lin Xiaododng'); now
  `misspelt_names` aliases a one-letter typo of a Chinese name when the odd word isn't valid
  pinyin. Kokoro's 11 male voices start repeating by the 12th male character (still open).

Next steps:
0. Owner compares `samples/multivoice/Desolate Era - demo.m4b` with the single-voice demo;
   tune `INSIDE_PAUSE_MS`/`PARAGRAPH_END_MS`, the sentence pauses in textprep and `--speed`
   from feedback (now `samples/multivoice2/`).
1. Owner listens to the demo and samples; set the chosen voice as the default and fix names.
2. Get full EPUBs onto the laptop (they're on Google Drive, account buggyde) and convert a
   real book; consider running long conversions overnight (whole books take days on CPU).
3. Tune pause lengths and Kokoro `--speed` from the owner's feedback.
5. Ideas not built: per-series fixes file shared across volumes (Martial Peak has 30+
   volumes on Drive); splitting a long first section at plain-paragraph headings
   (Silmarillion's Foreword/Ainulindalë/Valaquenta); automated tests from the corpus.

Known limitations: an unquoted, capitalised question followed by a lowercase non-pronoun word
("Why? because…") can be mistaken for a broken character; broken-character guesses are
sometimes wrong (Húrin → "Hérin") and are marked `(guessed)` for review.

**2026-12-16 afternoon: chapters 1-100 in Drive, cast checked, new features.**
- Owner's rule: always save to Google Drive. The first pilot's audiobook was lost when its Colab
  session ended (a copy of the notebook took the only GPU session). Since then `colab/drive/`
  scripts keep EPUB, fixes, cast, scripts, chapter audio and parts in `MyDrive/Audiobooks/<book>/`;
  `--chunk-dir` keeps sentence WAVs on Colab's disk.
- Prescan (`script` 1-100, 50 min with gemini-3.6-flash) then cast review (`script.cast_summary`):
  Lin Ming shared bm_fable with Wang Yanfeng; fixed Hong Xi bm_daniel, Wang Yanfeng am_eric, Zhang
  Cang am_onyx, Xie Dong am_fenrir, Tenth Prince am_eric, Zhao Mingshan bm_daniel, Crystal Backed
  Spider am_onyx. Senior Liu ("Senior Lyoe") is an elderly man: the pilot's "female" warning came
  from lines of the Elder Senior Sister, so his male voice was right.
- Convert 1-100: 212 min on a T4 (about 2.1 min/chapter, Drive writes included), no errors ->
  `Martial World - Part 01.m4b`, 687 MB.
- New, approved by the owner: `package` (full tags, library folders `<Author>/<Series>/<Part>/`,
  metadata.opf, desc.txt, reader.txt, cover, Characters.txt), blended voices (`a*0.6+b*0.4` once
  plain voices are taken), `listen` (faster-whisper distil-large-v3 word timestamps aligned with the
  plan: flagged lines, .vtt, .txt, read-along EPUB 3 with media overlays). Martial World's EPUB has
  no author: Cocooned Cow, translated by hyorinmaru (Wuxiaworld page).
- `listen` on Colab first failed with "libcublas.so.12 is not found" (Colab's system CUDA is 13):
  fixed by preloading pip's CUDA 12 libraries. Then 100 chapters in about 17 min. First report:
  150 of 13,623 sentences flagged, about half false alarms (Whisper writes "800" for "eight
  hundred"; respelled names like "Shing-shwen" can't be written back). Fixed: digits become words,
  respelling words are not counted. Real problems seen: short Chatterbox exclamations cut short
  ("We are leaving!" -> "We are", "Tie him up!" -> "up").
- Re-run with the fix (16:04): 25 of 13,623 sentences flagged (12 Chatterbox, 13 Kokoro). Real
  ones: short Chatterbox exclamations losing a word at the start or end ("Very good indeed!" ->
  "good indeed", "Wang Yanfeng lost!" -> "lost"), a few Kokoro lines dropping a name at the
  start, and sound effects ("Tsee Tsee Tsee!", "Cha cha cha!") that Whisper doesn't write down.
- Not built yet: automatic re-speaking of flagged lines; livelier narration (parked by the owner).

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
(Superseded at 23:25 by sentence-by-sentence pacing.) Pauses (1.5 s titles/scene breaks, 0.45 s between chunks), 1,200-char chunks at paragraph ends,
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

### 21:00 Kokoro engine and the demo
phonon can't run on the laptop (MLX needs NVIDIA). The owner had used Kokoro before (found in
`~/Projects/Side/sendsalot-audio`), so added `--engine kokoro` (kokoro-onnx, in-process, CPU)
as the default; made Kokoro shared machine-wide (see Machine setup); made the demo audiobook and
voice samples. An attempt to run Kokoro-FastAPI in Docker was blocked by a safety check
(it would have left a third-party container running) and wasn't needed.

### 22:20 Multi-voice script route
Owner: single-voice audio "not well paced", asked what could turn books into audio scripts,
pointed at OmniRoute (local OpenAI-compatible gateway, free models), then "go the script route".
Model tests on a 15-paragraph excerpt: `auto/best-free` (served by nemotron) 162 s, good;
`ddgw/tinfoil/gpt-oss-120b` 6 s, good; `ddgw/gpt-5.4-mini` 4 s but put Ji Ning's line on the
narrator. First design let the model write the lines and checked them against the source:
gpt-oss dropped dialogue tags ("Lord Cui said softly") and added "(sighs)", so 8+ paragraphs a
piece failed and the slow fallback timed out. Redesigned: quotes are split by regex in code and
the model only names speakers, so the text can't change; replies are small and fast. Pauses come
from paragraph ends and trailing `…`/`—`; delivery words nudge Kokoro's speed (0.93-1.05).
Also refactored `textprep.speech_text` into `spoken_titles` + `speakable` (output checked
byte-identical on the demo against the old code). The full-book regression in TESTING.md was not
re-run (no full EPUBs on the laptop or in the cloud workspace); the cleaning code is unchanged.

### 2026-12-16: check before joining, keep the chapters

Owner: the checks must happen before the chapters are merged, and the chapters are kept (compressed
in an archive) instead of deleted. `recheck.py` + `convert --check`: each chapter is encoded as a
draft, Whisper (distil-large-v3) hears it, flagged sentences are heard again alone (the whole-chapter
pass sometimes mishears a sentence that is fine), then re-spoken: 2 Chatterbox takes, then Kokoro in
the character's voice; Kokoro lines once at 0.97x speed. The chapter is only finished (and joined)
after that. Repeated-word sound effects ("Tsee Tsee Tsee!", "Cha cha cha!") no longer count as
mistakes (`listen.sound_effect`): about half of Part 01's 25 flags.

Kept: each chapter's takes as FLAC with `plan.json`/`check.json` in `chNNNNN-sentences.zip` (Drive,
written as each chapter finishes), then after the join `<part> - chapters.zip` (chapter .m4a stored,
FLAC sentences) next to the .m4b, plus `<part> - check.txt`; `package` copies the check report.

Found while fixing: Part 01's chapter files were deleted after its join, and its sentence WAVs were
on Colab's own disk (`--chunk-dir /content/chunks`), so Part 01 can only be fixed by re-speaking
chapters (scripts and cast are in Drive). The owner chose to leave chapters 1-100 as they are for
now. Test note: ffmpeg 6.1's silenceremove never finishes on audio with no silence at either end
(a pure test tone); real speech always has some, so tests pad their tones.

### 2026-12-17: Part 02 (chapters 101-200) with the check before joining

Prescan stalled at chapter 177 when Colab's Gemini quota ran out (all three models); it came back
around 06:30 UTC. Chapters 153-176 were scripted by gemini-3.5-flash-lite: 27% unnamed speakers vs
20-25% for 3.6-flash, accepted. Recording 07:18-13:09 with one restart (the Colab tab closed at
10:40; resumed from chapter 170). Check report: 100 chapters, 57 flagged, 39 fixed or fine
(21 fine on their own, 9 new Chatterbox takes, 9 Kokoro instead), 18 left, mostly false alarms on
names and made-up terms ("Yan Mo said," x6, "Thunderbolt Devilfire Bead?"). Owner approved the fix:
the check no longer counts character names from the cast file (`listen.name_tokens`) or words rarer
than zipf 2.5 in English (`listen.counted`), for both `convert --check` and `listen`.
Colab restarts no longer need browser uploads: `colab-bundle.zip` in the book's Drive folder holds
code.zip and the colab/drive scripts; cell 2 mounts Drive and unpacks it.

### 2026-12-17: Part 03 and two speed-ups (owner approved; storage left as is)

Part 03 (201-300) recorded with the name/made-up-word rule: 17 flagged in the first 87 chapters,
1 left to listen to (Part 02: 57 flagged, 18 left). Two changes for Part 04 on:
- `convert --check` keeps the words heard in each finished chapter (`heard.json` in the sentences zip,
  re-heard only when a take changed); `listen` reads them from `<part> - chapters.zip`
  (`recheck.saved_heard`) and loads Whisper only for chapters without them. Saves ~30 min per part.
- `main(argv)`/`parse_args(argv)` so commands don't share `sys.argv`; Colab `run_in_background` and
  `colab/drive/part.py` `make_part(n)` script part n+1 with Gemini while part n records (~50 min
  saved per part, and Gemini use is spread out). The next part's cast is still checked before it records.
Storage (about 6.5 GB per part in Drive) left as it is: the owner moves archives off if needed.

