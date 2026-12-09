# EPUB to audiobook (Ollama speech)

Turns translated web-novel EPUBs into `.m4b` audiobooks with chapter marks and cover art,
using a local Ollama speech model (default `phonon`).

## Setup (once)

```bash
sudo apt install ffmpeg
python3 -m venv ~/audiobook && source ~/audiobook/bin/activate
pip install -r requirements.txt
ollama pull phonon        # skip if already installed
```

## Use

```bash
# 1. Check: writes a report, the cleaned text, and an editable fixes file next to the EPUB
python3 epub2audiobook.py check "Martial World.epub"

# 2. Pick a voice: the same passage in Freya, Harper, Sterling and Toby, next to the EPUB
python3 epub2audiobook.py sample "Martial World.epub"

# 3. Listen to a short test and adjust names in "Martial World.fixes.txt"
python3 epub2audiobook.py convert "Martial World.epub" --chapters 1-3 --voice Harper --author "Er Gen"

# 4. Convert the whole book (100 chapters per file; re-run to resume)
python3 epub2audiobook.py convert "Martial World.epub" --author "Er Gen"
```

## What `check` fixes automatically

Each rule below came from a real EPUB that needed it.

| Problem | Seen in | Rule |
|---|---|---|
| Title page, contents page in reading order | Martial World | skipped |
| Chapter title repeated 2-3 times at the top | Martial World, Coiling Dragon | repeats removed, title spoken once |
| Scene breaks (`…`, `…..`, `***`) | Martial World, Coiling Dragon | removed |
| Translator credits, `TL/N:` notes, `[One mace = 3 grams]` | Martial World | removed |
| Word-for-word repeated chapter | Martial World (ch 752) | skipped |
| Split chapters `314.2`, `924(A)`, `2014A` | Martial World | spoken as "part two" / "A" |
| Book sections with numbering restarting per Book | Coiling Dragon | chapters titled "Book 10, Chapter 1"; "Book ten" announced |
| Pinyin glosses after names: `Dylla [Dai'ya] Leon` | Coiling Dragon | gloss removed |
| Chinese characters in the text | Coiling Dragon | removed |
| Chronology, glossary, credits pages | Coiling Dragon | skipped |
| "Book 1, Chapter 6 - …" titles with a flat contents list | Desolate Era | Book split out, "Book one" announced once |
| English glosses: `Golden Crow [Sun]`, `Redleaf [Hongye]` | Desolate Era | gloss removed |
| Technique names in brackets: `Ning's [Starseizing Hand]` | Desolate Era | kept, brackets dropped |
| Numbered footnotes `[1. …]`, some with web links | Desolate Era | footnote removed, sentence kept |
| Blank chapter page | Desolate Era (after Book 25 ch 29) | flagged in the report |
| Chinese names an English voice mangles | all | respelling suggested (Xiao becomes Shyow) |

Western-style names that look like pinyin (Monica, Cena) and common English words are left
alone. Everything removed is listed in the check report, and missing or repeated chapter
numbers are flagged there for you to look at.

## The fixes file

```
Xiao = Shyow           # say Xiao as Shyow (whole word, case-sensitive)
Dao = Dow              # add your own
Podao =                # leave a word out
! ^Sponsored chapter   # skip any paragraph matching this pattern
!! Side Story          # skip whole chapters whose title matches
```

Delete the file and run `check` again to regenerate suggestions. Changing it after a partial
convert only re-speaks chapters whose text changed.

## How the audio is made to sound natural

- **Pauses**: 1.5 s after chapter and Book titles and at scene breaks, 0.45 s between chunks
- **Short requests**: about 1,200 characters each, always ending at a paragraph, so the
  delivery stays steady (change with `--chunk-chars`)
- **Clean joins**: silence the model leaves at the start and end of each chunk is trimmed
- **Even volume**: each chapter is normalised to -18 LUFS, a comfortable audiobook level
- **Sound effects**: stretched words are shortened ("Whoooosh" becomes "Whoosh")

`sample` prints how many seconds of audio each voice made and how long it took, which tells
you how long a whole book will take on your machine.

## Options

`convert`: `--voice Freya|Harper|Sterling|Toby`, `--per-file N`, `--chapters 1-50`, `--title`,
`--author`, `--keep-work`.
`sample`: `--voices Freya,Toby`, `--chapter N`, `--chars 1500`.
Both: `--model`, `--host` (defaults to `$OLLAMA_HOST`), `--bitrate 64k`, `--chunk-chars 1200`,
`--out-dir`.
