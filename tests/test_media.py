from videoarchive import db, media


def test_parse_date_formats():
    assert media.parse_date("2025-06-14T05:42:10.000000Z") == "2025-06-14T05:42:10+00:00"
    assert media.parse_date("2024:05:01 13:22:10") == "2024-05-01T13:22:10"
    assert media.parse_date("2025-06-15T14:03:00+0200") == "2025-06-15T14:03:00+02:00"
    assert media.parse_date("1970-01-01T00:00:00Z") is None      # unset camera clock
    assert media.parse_date("garbage") is None
    assert media.parse_date(None) is None


def test_code_name():
    assert media.code_name_for("/x/C0001.MP4") == "C0001"
    assert media.code_name_for("/x/Shoot_A_C0042_v2.mov", r"(C\d{4})") == "C0042"
    assert media.code_name_for("/x/other.mov", r"(C\d{4})") == "other"


def test_parse_query_is_safe():
    fts, terms = db.parse_query('harb "new bridge" a(b OR* NEAR')
    assert fts == '"harb"* "new bridge" "ab"* "OR"* "NEAR"*'
    assert terms == ["harb", "new bridge", "ab", "OR", "NEAR"]
    assert db.parse_query("   ")[0] == ""


def test_gpu_failure_falls_back_to_cpu(monkeypatch, tmp_path):
    """A machine with an NVIDIA card but no CUDA libraries must still transcribe."""
    import numpy as np
    import faster_whisper
    from videoarchive import transcribe

    class Seg:
        start, end, text = 0.0, 1.0, " hello "

    class Info:
        language = "en"

    class FakeModel:
        def __init__(self, name, device, compute_type):
            self.device = device

        def transcribe(self, audio, **kw):
            if self.device != "cpu":
                raise RuntimeError("Library libcublas.so.12 is not found or cannot be loaded")
            return iter([Seg()]), Info()

    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeModel)
    monkeypatch.setattr(transcribe, "load_audio", lambda path: np.ones(16000, dtype=np.float32))
    t = transcribe.Transcriber("base", "auto")
    assert t.transcribe("x.mp4") == ([(0.0, 1.0, "hello")], "en")
    assert t.device == "cpu"
