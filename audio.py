"""Generate speech with an Ollama speech model and assemble it into M4B audiobooks with ffmpeg."""
import hashlib
import re
import subprocess
import time
from pathlib import Path

from openai import APIConnectionError, APIStatusError, BadRequestError, OpenAI


def ollama_client(host):
    """OpenAI-compatible client for Ollama. Accepts OLLAMA_HOST-style values like 0.0.0.0:11434."""
    host = host.strip().rstrip("/")
    if not host.startswith(("http://", "https://")):
        host = "http://" + host
    base_url = host.replace("://0.0.0.0", "://localhost") + "/v1"
    return OpenAI(base_url=base_url, api_key="ollama")  # Ollama ignores the key


def text_digest(*parts):
    """Short stable hash, so audio is regenerated only when its text, model or voice changes."""
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:12]


def chunk_path(chunk_dir, engine_id, voice, speed, text):
    """Where one sentence's WAV goes: named by everything that changes how it sounds."""
    return chunk_dir / f"chunk-{text_digest(engine_id, voice, f'{speed:.3f}', text)}.wav"


def plan_jobs(plan, engine_id, chunk_dir):
    """For a plan [(voice, speed, text) | ms of silence]: (pieces [WAV path | ms], jobs [(voice, speed, text, WAV)])."""
    pieces, jobs = [], []
    for item in plan:
        if not isinstance(item, int):
            voice, speed, text = item
            wav = chunk_path(chunk_dir, engine_id, voice, speed, text)
            jobs.append((voice, speed, text, wav))
            item = wav
        pieces.append(item)
    return pieces, jobs


def synthesize(client, model, voice, text, out_path, retries=3):
    """Generate one WAV for `text`; keep an existing one (resume)."""
    if out_path.exists() and out_path.stat().st_size > 0:
        return
    tmp = out_path.with_suffix(".part")
    for attempt in range(1, retries + 1):
        try:
            with client.audio.speech.with_streaming_response.create(
                model=model, voice=voice, input=text, response_format="wav",
            ) as response:
                response.stream_to_file(tmp)
            tmp.replace(out_path)
            return
        except BadRequestError:
            raise  # wrong model, voice or input: retrying won't help
        except (APIConnectionError, APIStatusError):
            if attempt == retries:
                raise
            time.sleep(2 ** attempt)


def onnx_providers(device):
    """onnxruntime providers for 'cpu' or 'cuda' (an NVIDIA GPU, e.g. on Colab; needs onnxruntime-gpu)."""
    return ["CUDAExecutionProvider", "CPUExecutionProvider"] if device == "cuda" else ["CPUExecutionProvider"]


def kokoro_engine(model_path, voices_path, threads=0, device="cpu"):
    """Load Kokoro (kokoro-onnx) from its model and voices files; no server needed.

    `threads` limits the CPU threads it uses (0: onnxruntime's default, all of them);
    `device` 'cuda' runs it on an NVIDIA GPU.
    """
    import onnxruntime as rt
    from kokoro_onnx import Kokoro   # optional dependency: only needed for --engine kokoro
    for path in (model_path, voices_path):
        if not Path(path).is_file():
            raise FileNotFoundError(f"Kokoro file not found: {path}")
    if device == "cuda" and hasattr(rt, "preload_dlls"):
        rt.preload_dlls()   # use the CUDA/cuDNN libraries pip installed (e.g. with torch)
    options = rt.SessionOptions()
    options.intra_op_num_threads = threads
    session = rt.InferenceSession(str(model_path), sess_options=options, providers=onnx_providers(device))
    return Kokoro.from_session(session, str(voices_path))


def kokoro_lang(voice):
    """Kokoro voices starting 'b' are British English ('bm_george'); others American ('af_heart').
    A blend speaks with the accent of its first voice."""
    return "en-gb" if voice.lstrip().startswith("b") else "en-us"


def parse_voice(spec):
    """[(Kokoro voice, weight)] for 'bm_lewis' or a blend 'bm_lewis*0.6+am_onyx*0.4'; weights sum to 1
    (missing weights count as equal shares)."""
    parts = []
    for piece in spec.split("+"):
        name, _, weight = piece.strip().partition("*")
        parts.append((name.strip(), float(weight) if weight.strip() else 1.0))
    total = sum(weight for _, weight in parts)
    if not parts or total <= 0 or any(weight < 0 or not name for name, weight in parts):
        raise ValueError(f"not a Kokoro voice or blend: {spec!r}")
    return [(name, weight / total) for name, weight in parts]


def kokoro_voice(engine, spec):
    """What Kokoro's create() takes for `spec`: the voice name, or for a blend the weighted sum of
    the voices' style vectors (kokoro-onnx's documented way to mix voices)."""
    parts = parse_voice(spec)
    if len(parts) == 1:
        return parts[0][0]
    return sum(engine.get_voice_style(name) * weight for name, weight in parts)


def synthesize_kokoro(engine, voice, text, out_path, speed=1.0):
    """Generate one WAV for `text` with Kokoro; keep an existing one (resume)."""
    if out_path.exists() and out_path.stat().st_size > 0:
        return
    import soundfile as sf
    samples, rate = engine.create(text, voice=kokoro_voice(engine, voice), speed=speed, lang=kokoro_lang(voice))
    tmp = out_path.with_name(out_path.stem + ".part.wav")
    sf.write(tmp, samples, rate, subtype="PCM_16")
    tmp.replace(out_path)


# Parallel Kokoro: on BugBoxU26 (i7-1265U, 12 threads) 3 processes x 3 threads made audio about
# 1.7x faster than one process using every thread; more processes were slower (see WORKLOG).
_worker_engine = None


def _start_kokoro_worker(model_path, voices_path, threads):
    global _worker_engine
    _worker_engine = kokoro_engine(model_path, voices_path, threads)


def _kokoro_job(job):
    voice, speed, text, out_path = job
    synthesize_kokoro(_worker_engine, voice, text, out_path, speed)


class KokoroPool:
    """Speaks many (voice, speed, text, wav path) jobs at once in separate Kokoro processes."""

    def __init__(self, model_path, voices_path, workers, threads):
        from concurrent.futures import ProcessPoolExecutor
        import importlib.util
        if importlib.util.find_spec("kokoro_onnx") is None:   # fail here, not in every worker
            raise ImportError("kokoro_onnx is not installed")
        for path in (model_path, voices_path):
            if not Path(path).is_file():
                raise FileNotFoundError(f"Kokoro file not found: {path}")
        self.pool = ProcessPoolExecutor(workers, initializer=_start_kokoro_worker,
                                        initargs=(str(model_path), str(voices_path), threads))

    def __call__(self, jobs):
        list(self.pool.map(_kokoro_job, jobs))   # list(): wait, and re-raise any worker error

    def close(self):
        self.pool.shutdown()


# Chatterbox (Resemble AI, MIT) speaks emotional dialogue. It copies a voice from a short
# reference clip, so each character's clip is their Kokoro voice reading this neutral passage.
REFERENCE_TEXT = ("The road wound slowly up the hillside, past quiet farms and old stone walls. "
                  "Nobody hurried here. The morning light was soft, and there was time enough for everything.")
CHATTERBOX_CFG = 0.3   # lower guidance: slower, more dramatic delivery (Chatterbox's advice for emotion)


class ChatterboxSpeaker:
    """Chatterbox on a GPU, loaded once; speaks text in a reference clip's voice."""

    def __init__(self, device="cuda"):
        from chatterbox.tts import ChatterboxTTS   # optional: only for --dialogue-engine chatterbox
        self.model = ChatterboxTTS.from_pretrained(device=device)
        self.reference = None

    def speak(self, reference_wav, exaggeration, text, out_path):
        """Write one WAV of `text` in `reference_wav`'s voice; keep an existing one (resume)."""
        if out_path.exists() and out_path.stat().st_size > 0:
            return
        import torchaudio
        if self.reference != reference_wav:   # the voice changes: re-read its clip
            self.model.prepare_conditionals(str(reference_wav), exaggeration=exaggeration)
            self.reference = reference_wav
        wav = self.model.generate(text, exaggeration=exaggeration, cfg_weight=CHATTERBOX_CFG)
        tmp = out_path.with_name(out_path.stem + ".part.wav")
        torchaudio.save(str(tmp), wav.cpu(), self.model.sr)
        tmp.replace(out_path)


def run_ffmpeg(*args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def write_concat_list(paths, list_path):
    """Write an ffmpeg concat-demuxer list file."""
    lines = ["file '{}'".format(str(Path(p).resolve()).replace("'", "'\\''")) for p in paths]
    list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


SAMPLE_RATE = 24000
LOUDNESS = "loudnorm=I=-18:TP=-1.5:LRA=11"   # steady, audiobook-level volume
# Trim silence the model leaves at each end of a chunk, keeping 80 ms so words aren't clipped
# (peak detection: ffmpeg 6.1's default rms mode removes everything at the start)
_TRIM_START = "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.08:detection=peak"
TRIM_ENDS = f"{_TRIM_START},areverse,{_TRIM_START},areverse"


def encode_chapter(plan, out_path, bitrate):
    """Encode a plan of [WAV path | silence in ms] into one AAC .m4a.

    Each speech chunk has its edge silence trimmed, exact pauses are inserted
    between them, and the whole chapter is loudness-normalised. Written
    atomically so an interrupted run can resume safely.
    """
    tmp = out_path.with_name(out_path.stem + ".tmp.m4a")
    inputs, filters, labels = [], [], []
    fmt = f"aformat=sample_fmts=fltp:sample_rates={SAMPLE_RATE}:channel_layouts=mono"
    for i, item in enumerate(plan):
        if isinstance(item, int):
            filters.append(f"anullsrc=r={SAMPLE_RATE}:cl=mono,atrim=duration={item / 1000},{fmt}[a{i}]")
        else:
            inputs += ["-i", str(item)]
            filters.append(f"[{len(inputs) // 2 - 1}:a]aresample={SAMPLE_RATE},{fmt},{TRIM_ENDS}[a{i}]")
        labels.append(f"[a{i}]")
    filters.append(f"{''.join(labels)}concat=n={len(labels)}:v=0:a=1,{LOUDNESS},aresample={SAMPLE_RATE}[out]")
    script = out_path.with_suffix(".filter.txt")
    script.write_text(";\n".join(filters), encoding="utf-8")   # long chapters overflow a command line
    run_ffmpeg(*inputs, "-filter_complex_script", str(script), "-map", "[out]",
               "-c:a", "aac", "-b:a", bitrate, str(tmp))
    tmp.replace(out_path)
    script.unlink()


def duration_ms(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    return int(float(out.strip()) * 1000)


def ffmeta_escape(value):
    return re.sub(r"([=;#\\\n])", r"\\\1", value)


def write_ffmetadata(tags, chapters, path):
    """Write an FFMETADATA file: global `tags` ({key: value}, see package.book_tags) and
    `chapters` [(chapter title, duration in ms)]."""
    lines = [";FFMETADATA1"] + [f"{key}={ffmeta_escape(str(value))}" for key, value in tags.items() if value]
    start = 0
    for chapter_title, length in chapters:
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={start}",
                  f"END={start + length}", f"title={ffmeta_escape(chapter_title)}"]
        start += length
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_m4b(chapter_files, metadata_path, cover, out_path):
    """Join chapter .m4a files (no re-encode) into one .m4b with chapter marks and cover art."""
    list_path = metadata_path.with_suffix(".list.txt")
    tmp = out_path.with_name(out_path.stem + ".tmp.m4b")
    write_concat_list(chapter_files, list_path)
    args = ["-f", "concat", "-safe", "0", "-i", str(list_path), "-i", str(metadata_path)]
    if cover:
        args += ["-i", str(cover)]
    args += ["-map", "0:a", "-map_metadata", "1", "-map_chapters", "1", "-c:a", "copy"]
    if cover:
        args += ["-map", "2:v", "-c:v", "copy", "-disposition:v:0", "attached_pic"]
    args += ["-movflags", "+faststart", str(tmp)]
    run_ffmpeg(*args)
    tmp.replace(out_path)
    list_path.unlink()
