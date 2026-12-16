import json, sys
def md(s): return {"cell_type":"markdown","metadata":{},"source":s.strip("\n").splitlines(True)}
def code(s): return {"cell_type":"code","metadata":{},"execution_count":None,"outputs":[],"source":s.strip("\n").splitlines(True)}
cells=[
md("""# Martial World pilot: chapters 1-50
Kokoro narrates and gives every character a voice; emotional dialogue (shouting, laughing, sobbing...) is spoken by
**Chatterbox** in a copy of that character's Kokoro voice. Colab's built-in Gemini works out who says each line (no API key).

Runtime: **T4 GPU**. Run the cells in order. After cell 1, use **Runtime > Restart session**, then carry on from cell 2.
Keep this tab open while it runs (chapter 1 took 4 minutes on a T4, so 50 chapters take about 2-3 hours)."""),
md("## 1. Install (about 5 minutes), then Runtime > Restart session"),
code("""!pip install -q chatterbox-tts kokoro-onnx ebooklib beautifulsoup4 lxml num2words openai wordfreq soundfile
# Colab's torchvision clashes with the torch version Chatterbox pins; kokoro-onnx pulls the CPU onnxruntime
!pip uninstall -y -q torchvision onnxruntime onnxruntime-gpu
!pip install -q onnxruntime-gpu
!wget -q -nc https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx
!wget -q -nc https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin
!ls -la *.onnx *.bin"""),
md("## 2. Upload the code, the fixes file and the book (in two pieces)"),
code("""import os
from google.colab import files
os.chdir("/content")
NEED = {"code.zip", "Martial World.fixes.txt", "epub.part-00", "epub.part-01"}
while NEED - set(os.listdir()):
    print("Still needed:", sorted(NEED - set(os.listdir())))
    files.upload()
print("All uploaded")"""),
md("## 3. Unpack and check"),
code("""import hashlib, os, subprocess
os.makedirs("/content/app", exist_ok=True); os.makedirs("/content/book", exist_ok=True)
subprocess.run(["unzip", "-o", "-q", "/content/code.zip", "-d", "/content/app"], check=True)
EPUB = "/content/book/Martial World.epub"
with open(EPUB, "wb") as out:
    for part in ("epub.part-00", "epub.part-01"):
        out.write(open(f"/content/{part}", "rb").read())
os.replace("/content/Martial World.fixes.txt", "/content/book/Martial World.fixes.txt")
print("book sha256:", hashlib.sha256(open(EPUB, "rb").read()).hexdigest())
print("expected:    SHA_PLACEHOLDER")"""),
md("## 4. Check the GPU voices and pick Colab's script model"),
code("""import sys, time, os
sys.path.insert(0, "/content/app"); os.chdir("/content/app")
import audio, epub2audiobook as e2a
from pathlib import Path
KM, KV = "/content/kokoro-v1.0.onnx", "/content/voices-v1.0.bin"
eng = audio.kokoro_engine(KM, KV, 0, "cuda")
print("Kokoro runs on:", getattr(eng, "sess", None) and eng.sess.get_providers())
t = time.time(); audio.synthesize_kokoro(eng, "bm_george", audio.REFERENCE_TEXT, Path("/content/k_test.wav"), 0.95)
print(f"Kokoro test sentence took {time.time() - t:.1f}s")
del eng
from google.colab import ai
names = [str(m) for m in ai.list_models()]
print("Colab models:", names)
LLM = next((n for n in names if "flash" in n and "lite" not in n), names[0])
FALLBACK = ",".join(n for n in names if n != LLM and "flash" in n)
print("Scripts by:", LLM, "| fallbacks:", FALLBACK)
print(ai.generate_text("Reply with the single word: ready", model_name=LLM))"""),
md("## 5. Respell unusual names (adds lines to the fixes file)"),
code("""def run(*argv):
    sys.argv = ["epub2audiobook.py", *argv]
    try:
        e2a.main()
    except SystemExit as stop:
        if stop.code not in (None, 0):
            raise
LLM_ARGS = ["--llm-url", "colab", "--llm-model", LLM, "--llm-fallback", FALLBACK]
run("pronounce", EPUB, *LLM_ARGS)"""),
md("## 6. Convert: chapter 1 first as a check, then chapters 1-50"),
code("""import logging; logging.getLogger("phonemizer").setLevel(logging.ERROR)   # one harmless warning per sentence
SPEECH = ["--script", "--dialogue-engine", "chatterbox", "--kokoro-device", "cuda", "--workers", "1",
          "--kokoro-model", KM, "--kokoro-voices", KV, "--out-dir", "/content/out", "--per-file", "50", "--keep-work",
          *LLM_ARGS]
t = time.time(); run("convert", EPUB, "--chapters", "1", *SPEECH)
print(f"Chapter 1 took {(time.time() - t) / 60:.1f} minutes")"""),
code("""!ffprobe -v error -show_entries format=duration -of csv=p=0 "/content/out/Martial World - Part 01 - chapter 1.m4b"
t = time.time(); run("convert", EPUB, "--chapters", "1-50", *SPEECH)
print(f"Chapters 1-50 took {(time.time() - t) / 60:.0f} minutes")
!ls -la /content/out"""),
md("## 7. Keep the audiobook\nDownload it, or copy it to your Google Drive (Colab asks you to allow Drive access)."),
code("""import glob
for f in sorted(glob.glob("/content/out/*.m4b")):
    print(f)
    files.download(f)"""),
code("""from google.colab import drive
import shutil
drive.mount("/content/drive")
os.makedirs("/content/drive/MyDrive/Audiobooks", exist_ok=True)
for f in sorted(glob.glob("/content/out/*.m4b")) + ["/content/book/Martial World.cast.txt", "/content/book/Martial World.fixes.txt"]:
    shutil.copy(f, "/content/drive/MyDrive/Audiobooks/")
    print("copied", os.path.basename(f))"""),
]
nb={"cells":cells,"metadata":{"accelerator":"GPU","colab":{"gpuType":"T4","provenance":[]},"kernelspec":{"name":"python3","display_name":"Python 3"},"language_info":{"name":"python"}},"nbformat":4,"nbformat_minor":0}
s=json.dumps(nb,indent=1).replace("SHA_PLACEHOLDER", sys.argv[2])
open(sys.argv[1],"w").write(s)
