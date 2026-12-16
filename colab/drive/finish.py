# %run -i /content/finish.py  -- after convert: listening check, subtitles, text and read-along EPUB,
# then a copy of each part with full details in MyDrive/Audiobooks/Library/<Author>/<Series>/<Part>/
DETAILS = globals().get("DETAILS", ["--title", "Martial World", "--author", "Cocooned Cow",
                                    "--translator", "hyorinmaru"])
t = time.time()
run("listen", EPUB, "--script", "--dialogue-engine", "chatterbox", "--voice", "bm_george",
    "--out-dir", BOOK_DIR, *DETAILS, *LLM_ARGS)
print(f"Listening check took {(time.time() - t) / 60:.0f} minutes")
run("package", EPUB, "--out-dir", BOOK_DIR, "--library", BOOK_DIR.parent / "Library", *DETAILS)
