# Colab run that saves everything to Google Drive

The owner's rule: always save to Google Drive. Colab's own disk disappears when a session ends
(the first pilot's finished audiobook was lost that way), so these scripts keep the EPUB, fixes
file, cast file, scripts, finished chapters and the .m4b in `MyDrive/Audiobooks/<book>/`.
Sentence-sized speech pieces are made on Colab's disk (`--chunk-dir /content/chunks`); once a chapter
is checked, its kept takes go to Drive as `chNNNNN-sentences.zip` (FLAC), and after the join every
chapter and its sentences go into `<part> - chapters.zip` next to the .m4b.

1. Runtime: T4 GPU. Mount Drive once in the notebook (the Google pop-up must be answered on the
   device the notebook is open on).
2. Upload `code.zip` (the repo's *.py and requirements.txt), the fixes file, the EPUB (split into
   `epub.part-00`/`-01` if over 10 MB for the browser agent) and these scripts to `/content`.
3. `!bash /content/install.sh`, then Runtime > Restart session.
4. `%run -i /content/setup.py` (run the converter in the notebook's own process: Colab's built-in
   models don't answer `!python`).
5. `%run -i /content/prescan.py`: respellings, then scripts and cast for chapters 1-100, no audio.
6. `%run -i /content/review.py`: every speaker with voice, gender and line count; fix with
   `set_voice("Name", "bf_emma")` or an alias `set_voice("Name", "Other Name")`.
From Part 03 on: `%run -i /content/part.py` then `make_part(4)` records part 4 while part 5 is
scripted in a background thread, then makes its read-along and Library copy (check part 5's cast
before `make_part(5)`).

7. `%run -i /content/convert.py`: speaks each chapter, Whisper hears it, flagged lines are re-spoken
   (Chatterbox retakes, then Kokoro), and only then are chapters joined; writes `<part> - check.txt`
   and `<part> - chapters.zip`. Re-running resumes.
8. `%run -i /content/finish.py`: listening check (flagged lines in `*.listening.txt`), subtitles
   (`.vtt`), plain text, read-along EPUB, then the part with full details in `Audiobooks/Library`.

`setup.py` holds the book's name and the EPUB's SHA-256; change both for another book.
