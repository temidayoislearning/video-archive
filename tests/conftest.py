import os
import shutil
import subprocess

import pytest

from videoarchive import config, db

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


class FakeTranscriber:
    """Stands in for Whisper: 'transcribes' each file from a lookup table."""
    def __init__(self, texts=None):
        self.texts = texts or {}
        self.calls = []

    def transcribe(self, path, on_segment=None, should_stop=None):
        self.calls.append(os.path.basename(path))
        text = self.texts.get(os.path.basename(path), "")
        words = text.split()
        half = len(words) // 2
        segs = [(0.0, 1.0, " ".join(words[:half])), (1.0, 2.0, " ".join(words[half:]))] if words else []
        if on_segment:
            on_segment(2.0)
        return [s for s in segs if s[2]], "en"


def make_video(path, seconds=2, audio=True, creation_time=None, size="320x180"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size={size}:rate=10:duration={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:a", "aac", "-shortest"]
    if creation_time:
        cmd += ["-metadata", f"creation_time={creation_time}"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", path]
    subprocess.run(cmd, check=True)
    return path


@pytest.fixture
def cfg(tmp_path):
    c = config.Config(data_dir=str(tmp_path / "data"), library_dir=str(tmp_path / "library"),
                      scan_dirs=[str(tmp_path / "footage")], password="")
    c.ensure_dirs()
    os.makedirs(c.scan_dirs[0], exist_ok=True)
    return c


@pytest.fixture
def conn(cfg):
    c = db.connect(cfg.db_path)
    yield c
    c.close()
