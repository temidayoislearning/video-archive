import os

from videoarchive import jobs

from conftest import FakeTranscriber, make_video, needs_ffmpeg

SIDECAR = """<?xml version="1.0"?><NonRealTimeMeta xmlns="urn:schemas-professionalDisc:nonRealTimeMeta:ver.2.00">
<CreationDate value="2025-06-15T14:03:00+02:00"/></NonRealTimeMeta>"""


@needs_ffmpeg
def test_scan_folder_end_to_end(cfg, conn):
    root = cfg.scan_dirs[0]
    make_video(os.path.join(root, "card1", "C0001.MP4"), creation_time="2025-06-14T05:42:10Z")
    make_video(os.path.join(root, "card1", "C0002.MP4"))
    with open(os.path.join(root, "card1", "C0002M01.XML"), "w") as f:
        f.write(SIDECAR)
    make_video(os.path.join(root, "broll.mov"), audio=False)

    tx = FakeTranscriber({"C0001.MP4": "the harbor shoot starts at dawn",
                          "C0002.MP4": "interview with the mayor about the bridge"})
    w = jobs.Worker(cfg, tx)
    jobs.enqueue(conn, "scan", root)
    w.run_until_idle()

    rows = {r["code_name"]: r for r in conn.execute("SELECT * FROM videos")}
    assert set(rows) == {"C0001", "C0002", "broll"}
    assert rows["C0001"]["creation_date"] == "2025-06-14T05:42:10+00:00"
    assert rows["C0001"]["creation_source"] == "embedded in file"
    assert rows["C0002"]["creation_date"] == "2025-06-15T14:03:00+02:00"
    assert rows["C0002"]["creation_source"] == "camera XML file"
    assert rows["broll"]["creation_source"].startswith("file modified time")
    assert rows["broll"]["has_audio"] == 0 and rows["broll"]["transcribed_at"] is None
    assert "mayor" in rows["C0002"]["transcript"]
    assert sorted(tx.calls) == ["C0001.MP4", "C0002.MP4"]          # silent file not sent to Whisper
    for r in rows.values():
        assert os.path.exists(os.path.join(cfg.thumbs_dir, f"{r['id']}.jpg"))
    hits = conn.execute("SELECT rowid FROM videos_fts WHERE videos_fts MATCH '\"mayo\"*'").fetchall()
    assert [h[0] for h in hits] == [rows["C0002"]["id"]]
    statuses = [r["status"] for r in conn.execute("SELECT status FROM jobs")]
    assert statuses.count("done") == 4 and "failed" not in statuses

    # Rescanning does nothing new; a deleted file is flagged, not dropped.
    os.remove(os.path.join(root, "broll.mov"))
    tx.calls.clear()
    jobs.clear_finished(conn)
    jobs.enqueue(conn, "scan", root)
    w.run_until_idle()
    assert tx.calls == []
    assert conn.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'file'").fetchone()[0] == 0
    assert conn.execute("SELECT missing FROM videos WHERE code_name = 'broll'").fetchone()[0] == 1


@needs_ffmpeg
def test_transcription_added_later(cfg, conn):
    """Indexing with transcription off, then on, transcribes without re-reading."""
    make_video(os.path.join(cfg.scan_dirs[0], "A.mp4"))
    jobs.enqueue(conn, "scan", cfg.scan_dirs[0])
    jobs.Worker(cfg, None).run_until_idle()
    assert conn.execute("SELECT transcribed_at FROM videos").fetchone()[0] is None

    tx = FakeTranscriber({"A.mp4": "hello world"})
    jobs.enqueue(conn, "scan", cfg.scan_dirs[0])
    jobs.Worker(cfg, tx).run_until_idle()
    assert tx.calls == ["A.mp4"]
    assert conn.execute("SELECT transcript FROM videos").fetchone()[0] == "hello world"


@needs_ffmpeg
def test_bad_file_fails_without_stopping_queue(cfg, conn):
    root = cfg.scan_dirs[0]
    with open(os.path.join(root, "broken.mp4"), "wb") as f:
        f.write(b"not a video")
    make_video(os.path.join(root, "good.mp4"))
    jobs.enqueue(conn, "scan", root)
    jobs.Worker(cfg, None).run_until_idle()
    st = {os.path.basename(r["path"]): (r["status"], r["message"]) for r in conn.execute("SELECT * FROM jobs WHERE kind='file'")}
    assert st["good.mp4"][0] == "done"
    assert st["broken.mp4"][0] == "failed" and "readable" in st["broken.mp4"][1]


def test_scan_outside_roots_is_refused(cfg, conn, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    jobs.enqueue(conn, "scan", str(outside))
    jobs.Worker(cfg, None).run_until_idle()
    row = conn.execute("SELECT status, message FROM jobs").fetchone()
    assert row["status"] == "failed" and "outside" in row["message"]
