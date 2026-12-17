# %run -i /content/part.py, then make_part(4): record part 4 (chapters 301-400) while part 5 is scripted
# in the background, then its read-along, subtitles and Library copy. Check the next part's cast before
# calling make_part for it (review.py, set_voice).
DETAILS = globals().get("DETAILS", ["--title", "Martial World", "--author", "Cocooned Cow",
                                    "--translator", "hyorinmaru"])
PER_PART = 100


def chapters_of(part):
    first = (part - 1) * PER_PART + 1
    return f"{first}-{first + PER_PART - 1}"


def make_part(part, script_next=True):
    global CHAPTERS
    started = time.time()
    nxt = run_in_background("script", EPUB, "--chapters", chapters_of(part + 1), "--voice", "bm_george",
                            *LLM_ARGS) if script_next else None
    CHAPTERS = chapters_of(part)
    get_ipython().run_line_magic("run", "-i /content/convert.py")
    run("listen", EPUB, "--script", "--dialogue-engine", "chatterbox", "--voice", "bm_george",
        "--out-dir", BOOK_DIR, "--part", part, *DETAILS, *LLM_ARGS)
    run("package", EPUB, "--out-dir", BOOK_DIR, "--library", BOOK_DIR.parent / "Library", "--part", part, *DETAILS)
    if nxt:
        nxt.join()
        print(f"Chapters {chapters_of(part + 1)} scripted", flush=True)
    print(f"PART {part:02d} FINISHED in {(time.time() - started) / 3600:.1f} hours", flush=True)
