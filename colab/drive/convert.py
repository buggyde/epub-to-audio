# %run -i /content/convert.py  -- speak chapters 1-100 into Drive (resumes from finished chapters)
CHAPTERS = globals().get("CHAPTERS", "1-100")
t = time.time()
run("convert", EPUB, "--chapters", CHAPTERS, "--script", "--dialogue-engine", "chatterbox",
    "--kokoro-device", "cuda", "--workers", "1", "--kokoro-model", KM, "--kokoro-voices", KV,
    "--out-dir", BOOK_DIR, "--chunk-dir", "/content/chunks", "--per-file", "100", "--voice", "bm_george",
    *LLM_ARGS)
print(f"Chapters {CHAPTERS} took {(time.time() - t) / 60:.0f} minutes")
print(sorted((p.name, p.stat().st_size) for p in BOOK_DIR.glob("*.m4b")))
