# Testing

There is no automated test suite yet. Rules are checked by running `check` on a corpus of real
EPUBs and comparing what was removed. The books are the owner's and are **not in the repo**
(copyright); they are on his Google Drive (account buggyde) and were attached in chat.

## Regression procedure

After any change to `textprep.py`, `profiles.py` or `pinyin.py`:

1. Delete each book's `.fixes.txt` (so the profile and suggestions are regenerated), then run
   `python3 epub2audiobook.py check BOOK.epub` for every book below.
2. Compare each `.check.txt` with the table. Any change in a count must be explained: open
   the report's examples or grep `.cleaned.txt` and confirm the difference is intended.
3. Spot-check `.cleaned.txt` for anything newly lost: grep for content you know must stay
   (e.g. `Starseizing Hand` in Desolate Era, `Beep` in Warlock of the Magus World).

Past regressions caught this way: footnote rule deleting `[108 Swords of the Gods and Demons]`;
translator-note rule deleting in-story `[Beep! ...]` messages; a link inside a footnote dropping
the whole story paragraph; `?` before a closing quote treated as a broken letter.

## Expected results (as of commit after a2b5f97)

| Book | Profile | Chapters | Removed (from the report) | Missing numbers | Broken chars |
|---|---|---|---|---|---|
| Martial World | chinese | 2276 | scene break 7,626; repeated title 4,107; translator credit 3; translator note 2; bracketed 2 | 415 (real) | none |
| Coiling Dragon | translated | 808 | repeated title 808; bracketed 488; scene break 366; Chinese characters 2 | none | none |
| Desolate Era | chinese | 1450 | scene break 3,002; repeated title 1,449; bracketed 132; Chinese characters 5; link 1 | Book 18 ch 22, Book 25 ch 30 (blank page), Book 44 ch 21 | none |
| Warlock of the Magus World | translated | 1197 | repeated title 1,197; chapter name moved 1,186; scene break 826; bracketed 24; Chinese characters 7; translator note 1 | 789, 937, 1199 (blank pages) | none |
| I Shall Seal the Heavens | chinese | 1614 | repeated title 1,611; Chinese characters 93; scene break 56; link 15; bracketed 2; translator note 1 | Book 5 ch 690, Book 8 ch 1377 | none |
| Dune | general | 52 | scene break 10 | none | none |
| The Silmarillion | general | 25 | repeated title 25; chapter name moved 23; scene break 5 | none | 2,217 in 168 words |
| The Harbour Light (synthetic) | general | 3 | bracketed 6; repeated title 3; scene break 3 | none | none |

"The Harbour Light" is a synthetic Western novel built in a script (front/back matter, Roman
numerals, footnotes, brackets that must be kept); rebuild it if needed from the description
in `docs/WORKLOG.md`.

## Audio pipeline test (no Ollama needed)

Run a fake speech server that returns a 1 s tone padded with 0.4 s of silence each side
(any HTTP server answering `POST /v1/audio/speech` with a WAV), then
`convert BOOK.epub --chapters 1-2 --per-file 2 --host 127.0.0.1:PORT`. Check with ffprobe that
chapters and cover are present, and that silence at chunk edges is trimmed (each chunk about
1.16 s) with 1.5 s pauses after titles and 0.45 s between chunks.

Last full re-run: 2026-12-09 23:35, after the multi-voice/pacing/pronounce work: all counts unchanged.
