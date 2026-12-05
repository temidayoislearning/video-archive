"""Speech-to-text with faster-whisper. The model loads once, on first use."""
import subprocess
import threading

SAMPLE_RATE = 16000


def load_audio(path):
    """Decode the soundtrack to 16 kHz mono float32 with FFmpeg.

    faster-whisper can decode by itself through PyAV, but that breaks when
    PyAV changes (PyAV 19 removed an option it uses) and handles fewer camera
    formats than the FFmpeg the app needs anyway."""
    import numpy as np
    out = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-vn", "-ac", "1",
                          "-ar", str(SAMPLE_RATE), "-f", "f32le", "-"], capture_output=True)
    if out.returncode != 0:
        raise RuntimeError("Couldn't read the audio: " + out.stderr.decode(errors="replace").strip()[-300:])
    return np.frombuffer(out.stdout, dtype=np.float32)


class Transcriber:
    def __init__(self, model="small", device="auto", language=""):
        self.model_name, self.device, self.language = model, device, language or None
        self._model = None
        self._lock = threading.Lock()

    def _load(self):
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel   # heavy import, done lazily
                compute = "int8" if self.device in ("auto", "cpu") else "float16"
                self._model = WhisperModel(self.model_name, device=self.device, compute_type=compute)
        return self._model

    def transcribe(self, path, on_segment=None, should_stop=None):
        """Returns ([(start, end, text)], language).
        on_segment(end_seconds) is called as segments arrive (for progress);
        should_stop() is polled so a cancelled job stops early."""
        audio = load_audio(path)
        if audio.size == 0:
            return [], None
        try:
            return self._run(audio, on_segment, should_stop)
        except RuntimeError as e:
            # With device "auto", a machine with an NVIDIA card but without the
            # CUDA/cuDNN libraries fails here; carry on with the CPU instead.
            if self.device == "auto" and any(k in str(e).lower() for k in ("cuda", "cudnn", "cublas")):
                with self._lock:
                    from faster_whisper import WhisperModel
                    self.device = "cpu"
                    self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
                return self._run(audio, on_segment, should_stop)
            raise

    def _run(self, audio, on_segment, should_stop):
        model = self._load()
        segments, info = model.transcribe(audio, language=self.language, vad_filter=True, beam_size=5)
        out = []
        for s in segments:
            if should_stop and should_stop():
                raise InterruptedError("cancelled")
            text = s.text.strip()
            if text:
                out.append((s.start, s.end, text))
            if on_segment:
                on_segment(s.end)
        return out, info.language
