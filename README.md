# EPUB to audiobook (Ollama speech)

Turns EPUBs into `.m4b` audiobooks with chapter marks and cover art, using a local speech
model: Kokoro by default (runs on the CPU, about 2.4x real-time on BugBoxU26), or an Ollama
speech model such as `phonon` (`--engine ollama`; needs an NVIDIA GPU on Linux).
Works for any book; translated Asian web novels get extra
clean-up rules.

## Setup (once)

```bash
python3 -m venv ~/audiobook && source ~/audiobook/bin/activate
pip install -r requirements.txt
```

Kokoro's model files are found through `KOKORO_MODEL` and `KOKORO_VOICES` (on BugBoxU26 they are
set machine-wide; see `~/.local/share/kokoro/README.md`), or pass `--kokoro-model` and
`--kokoro-voices`. ffmpeg comes from the `static-ffmpeg` package if it isn't installed.

## Use

```bash
# 1. Check: writes a report, the cleaned text, and an editable fixes file next to the EPUB
python3 epub2audiobook.py check "Martial World.epub"

# 2. Pick a voice: the same passage in bm_george, bm_lewis, bf_emma and bf_isabella
python3 epub2audiobook.py sample "Martial World.epub"

# 3. Listen to a short test and adjust names in "Martial World.fixes.txt"
python3 epub2audiobook.py convert "Martial World.epub" --chapters 1-3 --voice bf_emma --author "Er Gen"

# 4. Convert the whole book (100 chapters per file; re-run to resume)
python3 epub2audiobook.py convert "Martial World.epub" --author "Er Gen"
```

## Rule profiles

Every book gets the **general** rules. Rules that only make sense for translated web novels
would damage an ordinary novel (removing a bracketed aside after a name, for example), so they
only run under their profile:

| Profile | Rules | Picked when |
|---|---|---|
| `general` | General rules below | no signs of a translated novel |
| `translated` | general + translated-novel rules | translator notes, Chinese/Japanese/Korean characters or name glosses found |
| `chinese` | translated + Chinese name respelling | 5+ Chinese (pinyin) names used often |

`check` detects the profile and writes it to the fixes file as `@profile chinese`, with the
evidence. Change that line (or pass `--profile`) if it guessed wrong.

### General rules (every book)

| Problem | Seen in | Rule |
|---|---|---|
| Title page, contents page in the reading order | Martial World | skipped |
| Front/back matter: copyright, dedication, about the author, also by, acknowledgements | published books | skipped |
| Reference pages: chronology, glossary, credits, "Terminology of…" | Coiling Dragon, Dune | skipped |
| Chapter title repeated 2-3 times at the top | Martial World, Coiling Dragon | title spoken once |
| Scene breaks (`…`, `…..`, `***`) | all three | 1.5 s pause |
| Footnote markers `[1]` and footnotes `[1. …]`, `[1 If you want…]`, some with web links | Desolate Era, I Shall Seal the Heavens | removed, sentence kept |
| Other brackets: `Ning's [Starseizing Hand]` | Desolate Era | words kept, brackets dropped |
| Links, adverts and web leftovers (Patreon, "(click here for the soundtrack)", `[collapse]`) | I Shall Seal the Heavens | removed |
| Word-for-word repeated chapter | Martial World (ch 752) | skipped |
| Each chapter split into a heading-only page plus a text page | The Silmarillion | title carried to the text page (not flagged empty) |
| Chapter name on the line after a bare "Chapter 1" | The Silmarillion, Warlock of the Magus World | merged: "Chapter 1: Of the Beginning of Days" |
| Back-of-book index ("Hollin See Eregion. 354") | The Silmarillion | skipped |
| Broken characters: `F?anor` where the EPUB lost "Fëanor" | The Silmarillion | accented spelling guessed into the fixes file for you to check; otherwise the `?` is dropped |
| Blank chapter page | Desolate Era (after Book 25 ch 29) | flagged in the report |
| Missing or repeated chapter numbers | Martial World (415) | flagged in the report |
| Book sections, numbering restarting per Book | Coiling Dragon | "Book 10, Chapter 1"; "Book ten" announced once |
| "Book 1, Chapter 6 - …" titles with a flat contents list | Desolate Era | same as above |
| Split chapters `314.2`, `924(A)`, `2014A`; Roman numerals `Chapter IV` | Martial World | "part two", "A", "Chapter four" |
| No usable chapters: whole book in a few big files (PDF conversions) | Dune | chapters rebuilt at the repeated separator line; "Book Two / MUAD'DIB" lines become Books; front matter dropped |
| "Appendix III" label glued to the text or a title wrapped over lines | Dune | label becomes the title |
| Paragraphs broken mid-sentence, titles broken mid-word ("Marvel Blue Cit" + "y") | Dune, Martial World | rejoined; the fuller title is used |
| Typewriter dashes `--` | Dune | proper dash, so the voice pauses |
| Placeholder title in the EPUB ("book_15: 0-1199") | Warlock of the Magus World | file name used instead |
| Combined chapters "Chapter 582 and 583" | I Shall Seal the Heavens | spoken as "Chapters … and …", counted as both |
| Sound effects: "Whoooosh", "RUUUUUUMMMMBLLLLE!", "BOOM!" | I Shall Seal the Heavens | shortened, shouted lines put in normal case |
| Numbers | all | spelled out |

### Translated-novel rules (`translated` and `chinese`)

| Problem | Seen in | Rule |
|---|---|---|
| Translator credits, `TL/N:` notes, `[Note – …]`, `[One mace = 3 grams]` | Martial World, Desolate Era | removed |
| In-story bracketed messages: `[Beep! … Please take note!]`, stat screens | Warlock of the Magus World | kept as story |
| Pinyin glosses after names: `Dylla [Dai'ya] Leon` | Coiling Dragon | removed |
| English glosses: `Golden Crow [Sun]`, `Redleaf [Hongye]` | Desolate Era | removed |
| Chinese characters in the text | Coiling Dragon, Desolate Era, Warlock | removed |

### Chinese-name rule (`chinese`)

Chinese names an English voice mangles get respellings in the fixes file (Xiao becomes Shyow,
Xingxuan becomes Shing-shwen). Western-style names that happen to look like pinyin (Monica,
Cena) and common English words are left alone.

Everything removed is listed in the check report. Chapter marks in the audiobook use the cleaned-up
titles with broken characters repaired from the fixes file (`F?anor` shows as Fëanor); name
respellings are only spoken, never shown (the player shows "Qin Xingxuan", not "Qin Shing-shwen").

## The fixes file

```
@profile chinese       # which rules to use: general, translated, chinese
Xiao = Shyow           # say Xiao as Shyow (whole word, case-sensitive)
Dao = Dow              # add your own
Podao =                # leave a word out
! ^Thanks to patrons    # skip any paragraph matching this pattern
!! Side Story          # skip whole chapters whose title matches
```

Delete the file and run `check` again to re-detect the profile and regenerate suggestions.
Changing it after a partial convert only re-speaks chapters whose text changed.

## Multi-voice mode (scripts)

`--script` gives each character their own voice. The book's words are never changed: the
code splits every paragraph into narration and quoted speech itself, and an LLM is only asked
**who says each quote** and how (calm, angry shout, whisper…). Lines then get their own voice,
a small speed change for the delivery, and pauses at paragraph ends and after `…` or `—`.

```bash
# Optional: write the scripts and cast first, check them, then convert
python3 epub2audiobook.py script  "Desolate Era.epub" --chapters 1-3
python3 epub2audiobook.py convert "Desolate Era.epub" --chapters 1-3 --script
```

- **LLM**: any OpenAI-compatible endpoint; default OmniRoute at `http://127.0.0.1:20128/v1`
  with the free `ddgw/tinfoil/gpt-oss-120b` (about 30 s per chapter), falling back in turn to
  `claude-codex-free` and `auto/best-free` (other providers, so one gateway's rate limit can't
  stall a book). Key from `$LLM_API_KEY` or a file in `$LLM_API_KEY_FILE` /
  `--llm-key-file` (never put keys in code or commands). Change with `--llm-url`,
  `--llm-model`, `--llm-fallback` (comma-separated list).
- **`<book>.cast.txt`** (next to the EPUB): `Speaker = voice`, filled in as new speakers
  appear (men and women get different voice pools; the narrator's voice is never reused).
  Edit freely. Two names for one character: `Lord of Cui Palace = Lord Cui`.
- **Blended voices**: Kokoro has 11 male and 14 female English voices. Once each is taken, new
  characters get a blend of two voices of their gender (`bm_lewis*0.6+am_onyx*0.4`: 60% Lewis,
  40% Onyx), a voice of their own that sits between the two. You can write blends into the cast
  file yourself; keep both voices the same gender. Chatterbox copies blends like any voice.
- **Men get male voices, women female voices.** A character's gender comes from their name
  ("Unknown female"), else the majority of their lines, else the LLM is asked. It is written
  next to the voice in the cast file (`Yu Wei = bf_emma  # female`). Kokoro voices starting
  `bm_`/`am_` are male, `bf_`/`af_` female. If a voice in the cast file is the wrong gender for
  its character (say an older entry, or a hand edit), convert prints a warning naming the line
  to change; it doesn't change it for you. Unknown gender gets a male voice marked
  `# gender unknown - check`.
- **Characters keep their voices.** The cast file is only ever added to: a voice once given
  (or one you chose) is never changed by the program. Before a new name gets a voice, the
  LLM is asked whether it is another name for a character already cast (also earlier in the
  same chapter); if so it is added as an alias with the same voice.
- **A whole series**: put the volumes in one folder with a `series.cast.txt` (an empty file
  is fine to start); every volume then shares it, so characters sound the same in every book.
  Or pass `--cast FILE`.
- **`<book>.scripts/`**: one JSON file per chapter with every line's speaker, delivery and
  pause. Cached, so re-running costs nothing; edit a line's `speaker` to fix a mistake.
- Quotes the model can't place are read by the narrator. Only double quotes (“…” or "…")
  are treated as speech.

### Emotional dialogue (Chatterbox, needs an NVIDIA GPU)

Kokoro reads everything flatly. With `--dialogue-engine chatterbox`, a quote whose delivery
shows feeling is spoken by [Chatterbox](https://github.com/resemble-ai/chatterbox) instead:
shouting, rage → strong (exaggeration 0.9); laughing, mocking, panic, cold threat → lively
(0.75); sobbing, whispering, pleading, fear → tender (0.7). Calm quotes and all narration stay
with Kokoro. Chatterbox copies a voice from a short clip, so each character's clip is their own
Kokoro voice (from the cast file) reading a neutral passage: characters keep their voice and
gain the emotion. The clips are kept in `<book>.work/voices/`.

On a laptop CPU Chatterbox manages about 0.12x real time, so run it on a GPU, e.g. Colab
(a T4 managed about 1x real time). `--kokoro-device cuda` puts Kokoro on the GPU too
(needs `onnxruntime-gpu`), and `--llm-url colab` writes the scripts with Colab's built-in
Gemini (`google.colab.ai`, free with Colab Pro, no key). The notebook
`colab/Martial World pilot.ipynb` installs everything, takes the code, fixes file and EPUB as
uploads, and converts chapters 1-50. In Colab, run the converter inside the notebook (as the
notebook does), not with `!python`: Colab's built-in models only answer the notebook itself.

## Check each chapter before it is joined (GPU)

```bash
python3 epub2audiobook.py convert "Martial World.epub" --script --dialogue-engine chatterbox --check
```

With `--check`, Whisper hears each chapter as soon as it is spoken, before any joining. A
sentence with too few of its words heard (see the listening check below) is checked again on
its own, then re-spoken: an emotional Chatterbox line gets two fresh takes and, if it is still
cut short, Kokoro says it in the character's voice (calmer, every word there); a Kokoro line
gets one take at a slightly different speed. A word said over and over ("Tsee Tsee Tsee!") is
a sound effect, never a mistake. Character names (from the cast file) and made-up words rarer than everyday
English ("Devilfire") don't count either: the recogniser spells them its own way. Next to each part:
- `<part> - check.txt`: every flagged line, what was done, and the few still worth a listen;
- `<part> - chapters.zip`: each chapter's `.m4a`, plus every sentence as lossless FLAC with
  `plan.json` (pauses, voices, text), `check.json` and `heard.json` (the words heard and their times:
  `listen` reuses them for the subtitles and read-along instead of hearing the part again), so one line can be fixed later without
  speaking the chapter again. Without `--check` the chapters are kept there too;
  `--no-archive` deletes them instead (the old behaviour), `--keep-work` leaves them loose.

## Listening check, subtitles and read-along text (GPU)

```bash
python3 epub2audiobook.py listen  "Martial World.epub" --script --dialogue-engine chatterbox
python3 epub2audiobook.py package "Martial World.epub" --author "Cocooned Cow" --translator hyorinmaru
```

`listen` has Whisper (faster-whisper, `--whisper-model distil-large-v3`) transcribe each finished
part and lines its words up with what each sentence was meant to say. Next to each part it writes:
- `*.listening.txt`: sentences to listen to again: 3+ words and under half of them heard
  (Chatterbox lines: under 70%), with the time, the voice, what was meant and what was heard;
- `*.vtt`: subtitles, one per sentence, in the book's spelling (VLC and some players show them);
- `*.txt`: the text as read;
- `* - read-along.epub`: an EPUB 3 with the audiobook inside, whose text is highlighted sentence
  by sentence as it plays (media overlays: Thorium Reader, Apple Books and others).

`package` copies each finished part to `<library>/<Author>/<Series>/Part 01 - Chapters 1-100/`
with full details in the file (title, author, narrator, series and part number, description,
year), `metadata.opf`, `desc.txt`, `reader.txt`, the cover, `Characters.txt` (every speaker,
their voice, lines and chapters) and the `listen` files: the layout Audiobookshelf reads.
`convert` writes the same details into new parts (`--author`, `--narrator`, `--series`,
`--description`, `--year`, `--translator`).

## Names the voice gets wrong

```bash
python3 epub2audiobook.py pronounce "The Silmarillion.epub"
```

Collects the book's unusual names (always capitalised, not English words, used 3+ times, not
already in the fixes file) and asks the LLM for plain-English respellings (Fëanor →
Fay-ah-nor). They are added to the end of the fixes file marked `(LLM)`; listen to a test
chapter and correct or delete any that sound wrong. Chinese names already get respellings
from `check`, so those are never asked about.

## How the audio is made to sound natural

- **Sentence by sentence**: each sentence is its own request, followed by a pause sized by
  how it ends: 0.3 s after `.`, 0.38 s after `?` or `!`, 0.55 s after `…` or `—`, 0.65 s
  after a paragraph, 1.5 s after titles and at scene breaks. Very long sentences are split at
  commas. Kokoro reads at 0.95 speed by default (`--speed`).
- **In parallel**: 3 Kokoro processes with 3 CPU threads each (`--workers`, `--threads`); on
  BugBoxU26 that was about 1.7x faster than one process using every thread.
- **Clean joins**: silence the model leaves at the start and end of each chunk is trimmed
- **Even volume**: each chapter is normalised to -18 LUFS, a comfortable audiobook level

`sample` prints how many seconds of audio each voice made and how long it took, which tells
you how long a whole book will take on your machine.

## Options

`convert`: `--check`, `--no-archive`, `--whisper-model`, `--check-device`, `--voice` (Kokoro: `bm_george` default, `bm_lewis`, `bf_emma`, `bf_isabella`, `af_heart`…), `--per-file N`, `--chapters 1-50`, `--title`,
`--author`, `--keep-work`, `--script` (multi-voice), `--dialogue-engine chatterbox` (emotional
quotes by Chatterbox, GPU), `--chatterbox-device cuda`.
`script`, `pronounce` and `convert --script`: `--llm-url`, `--llm-model`, `--llm-fallback`,
`--llm-key-file`; `script` and `convert --script`: `--cast FILE`.
`sample`: `--voices bm_george,bf_emma`, `--chapter N`, `--chars 1500`.
All commands: `--profile general|translated|chinese`, `--fixes FILE`.
`convert` and `sample`: `--engine kokoro|ollama`, `--speed 0.95` (Kokoro), `--workers 3`,
`--threads 3`, `--kokoro-model`, `--kokoro-voices`, `--kokoro-device cpu|cuda`, `--model` and `--host` (Ollama),
`--bitrate 64k`, `--out-dir`.

## Adding rules for a new kind of book

Profiles live in `profiles.py`. A new kind of book (Korean or Japanese web novels, say) gets
its own profile there, with rules added in `textprep.py` and switched on by that profile.
