# %run -i /content/setup.py  -- book, fixes, cast, scripts and audio all live in Google Drive
import hashlib, logging, os, subprocess, sys, time
from pathlib import Path
from google.colab import drive
drive.mount("/content/drive")
BOOK_DIR = Path("/content/drive/MyDrive/Audiobooks/Martial World")
BOOK_DIR.mkdir(parents=True, exist_ok=True)
EPUB = BOOK_DIR / "Martial World.epub"
EXPECTED = "05e0c384c2934f20624d554cf0828562436bd53b80db5af0bdf536ceda13d27d"
if not EPUB.exists():
    data = b"".join(Path(f"/content/{p}").read_bytes() for p in ("epub.part-00", "epub.part-01"))
    assert hashlib.sha256(data).hexdigest() == EXPECTED, "EPUB pieces don't match"
    EPUB.write_bytes(data)
assert hashlib.sha256(EPUB.read_bytes()).hexdigest() == EXPECTED, "EPUB in Drive doesn't match"
FIXES = BOOK_DIR / "Martial World.fixes.txt"
if not FIXES.exists():
    FIXES.write_bytes(Path("/content/Martial World.fixes.txt").read_bytes())
CAST = BOOK_DIR / "Martial World.cast.txt"
SCRIPTS = BOOK_DIR / "Martial World.scripts"
subprocess.run(["unzip", "-o", "-q", "/content/code.zip", "-d", "/content/app"], check=True)
sys.path.insert(0, "/content/app"); os.chdir("/content/app")
import audio, script, epub2audiobook as e2a
logging.getLogger("phonemizer").setLevel(logging.ERROR)
KM, KV = "/content/kokoro-v1.0.onnx", "/content/voices-v1.0.bin"
from google.colab import ai
names = [str(m) for m in ai.list_models()]
LLM = "google/gemini-3.6-flash" if "google/gemini-3.6-flash" in names else next(n for n in names if "flash" in n)
FALLBACK = ",".join(n for n in names if n != LLM and "flash" in n)
LLM_ARGS = ["--llm-url", "colab", "--llm-model", LLM, "--llm-fallback", FALLBACK]


def run(*argv):
    try:
        e2a.main([str(a) for a in argv])
    except SystemExit as stop:
        if stop.code not in (None, 0):
            raise


def run_in_background(*argv):
    """Run a command in a thread, e.g. script the next part with Gemini while this one records on the GPU."""
    import threading

    def work():
        try:
            run(*argv)
        except BaseException as err:   # shown, not raised: the recording in front must go on
            print(f"Background {argv[0]} stopped: {err!r}", flush=True)
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread


print("Book folder in Drive:", BOOK_DIR)
print("Files there:", sorted(p.name for p in BOOK_DIR.iterdir()))
print("Scripts by", LLM, "| fallbacks", FALLBACK)
