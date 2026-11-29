"""Scan a folder of videos once: probe metadata, find the creation date,
make a thumbnail, transcribe speech, and store everything in the database.

Re-running is cheap: files whose size and modification time are unchanged
are skipped (unless --force), so you can point it at the same folder after
copying new footage off an SD card.
"""
import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

from . import db

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mts", ".m2ts", ".avi", ".mkv", ".mxf",
              ".wmv", ".mpg", ".mpeg", ".webm", ".3gp", ".insv", ".lrv"}


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ------------------------------------------------------------------ probing

def ffprobe(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json",
         "-show_format", "-show_streams", path],
        capture_output=True, text=True,
    )
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or "ffprobe failed")
    return json.loads(out.stdout)


def _parse_date(value):
    if not value:
        return None
    value = value.strip()
    # Common camera formats: 2024-05-01T13:22:10.000000Z, 2024:05:01 13:22:10, +0200 offsets
    value = re.sub(r"^(\d{4}):(\d{2}):(\d{2})", r"\1-\2-\3", value)
    value = value.replace("Z", "+00:00")
    value = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", value)
    try:
        d = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    if d.year < 1980:          # cameras with unset clocks write 1904/1970
        return None
    return d.isoformat(timespec="seconds")


def sidecar_date(path):
    """Sony/Canon-style XML sidecars (e.g. C0001M01.XML) carry the real
    recording time even when the container tag is missing."""
    stem, _ = os.path.splitext(path)
    for cand in (stem + "M01.XML", stem + "M01.xml", stem + ".XML", stem + ".xml"):
        if os.path.exists(cand):
            try:
                root = ET.parse(cand).getroot()
            except ET.ParseError:
                continue
            for el in root.iter():
                if el.tag.split("}")[-1] == "CreationDate":
                    d = _parse_date(el.get("value") or el.text)
                    if d:
                        return d, "sidecar xml"
    return None


def creation_date(probe, path):
    """Return (iso_date, source). Prefers embedded tags; falls back to file mtime."""
    fmt_tags = {k.lower(): v for k, v in (probe.get("format", {}).get("tags") or {}).items()}
    for key in ("com.apple.quicktime.creationdate", "creation_time", "date", "date_recorded"):
        d = _parse_date(fmt_tags.get(key))
        if d:
            return d, "embedded: " + key
    for s in probe.get("streams", []):
        tags = {k.lower(): v for k, v in (s.get("tags") or {}).items()}
        d = _parse_date(tags.get("creation_time"))
        if d:
            return d, "embedded: stream creation_time"
    sc = sidecar_date(path)
    if sc:
        return sc
    mtime = dt.datetime.fromtimestamp(os.path.getmtime(path)).astimezone()
    return mtime.isoformat(timespec="seconds"), "file modified time (no embedded date)"


def make_thumbnail(path, out_path, duration):
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    at = max(0.0, min((duration or 0) * 0.1, 10.0))
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-ss", "%.2f" % at, "-i", path,
         "-frames:v", "1", "-vf", "scale=320:-2", out_path],
        capture_output=True,
    )
    return os.path.exists(out_path)


# ------------------------------------------------------------ transcription

class Transcriber:
    def __init__(self, model_size="small", device="auto", language=None):
        from faster_whisper import WhisperModel  # imported lazily: heavy

        compute = "int8" if device in ("auto", "cpu") else "float16"
        log(f"Loading Whisper model '{model_size}' ({device}) …")
        self.model = WhisperModel(model_size, device=device, compute_type=compute)
        self.language = language

    def __call__(self, path):
        segments, info = self.model.transcribe(
            path, language=self.language, vad_filter=True, beam_size=5)
        segs = [(s.start, s.end, s.text.strip()) for s in segments if s.text.strip()]
        return segs, info.language


# ------------------------------------------------------------------- driver

def find_videos(roots):
    for root in roots:
        if os.path.isfile(root):
            yield os.path.abspath(root)
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for f in sorted(filenames):
                if not f.startswith(".") and os.path.splitext(f)[1].lower() in VIDEO_EXTS:
                    yield os.path.abspath(os.path.join(dirpath, f))


def code_name_for(path, pattern):
    stem = os.path.splitext(os.path.basename(path))[0]
    if pattern:
        m = re.search(pattern, os.path.basename(path))
        if m:
            return m.group(1) if m.groups() else m.group(0)
    return stem


def scan(roots, conn, thumbs_dir, transcriber=None, codename_regex=None, force=False):
    now = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    seen = set()
    stats = dict(new=0, updated=0, skipped=0, transcribed=0, failed=0)
    for path in find_videos(roots):
        seen.add(path)
        st = os.stat(path)
        row = conn.execute("SELECT * FROM videos WHERE path = ?", (path,)).fetchone()
        unchanged = row and row["size_bytes"] == st.st_size and abs((row["mtime"] or 0) - st.st_mtime) < 1
        needs_transcript = transcriber and row and row["has_audio"] and not row["transcribed_at"]
        if unchanged and not force and not needs_transcript:
            if row["missing"]:
                conn.execute("UPDATE videos SET missing = 0 WHERE id = ?", (row["id"],))
            stats["skipped"] += 1
            continue

        log(f"→ {path}")
        try:
            if unchanged and not force:
                vid, has_audio = row["id"], row["has_audio"]
            else:
                probe = ffprobe(path)
                fmt = probe.get("format", {})
                vstream = next((s for s in probe.get("streams", []) if s.get("codec_type") == "video"), {})
                has_audio = int(any(s.get("codec_type") == "audio" for s in probe.get("streams", [])))
                date, source = creation_date(probe, path)
                duration = float(fmt["duration"]) if fmt.get("duration") else None
                values = dict(
                    path=path, filename=os.path.basename(path),
                    code_name=code_name_for(path, codename_regex),
                    size_bytes=st.st_size, mtime=st.st_mtime,
                    creation_date=date, creation_source=source, duration_sec=duration,
                    width=vstream.get("width"), height=vstream.get("height"),
                    video_codec=vstream.get("codec_name"), has_audio=has_audio,
                    probe_json=json.dumps(probe), scanned_at=now, missing=0,
                )
                if row:
                    vid = row["id"]
                    sets = ", ".join(f"{k} = :{k}" for k in values)
                    conn.execute(f"UPDATE videos SET {sets}, transcript = NULL, transcribed_at = NULL "
                                 f"WHERE id = :id", dict(values, id=vid))
                    conn.execute("DELETE FROM segments WHERE video_id = ?", (vid,))
                    stats["updated"] += 1
                else:
                    cols = ", ".join(values)
                    vid = conn.execute(f"INSERT INTO videos ({cols}) VALUES ({', '.join(':' + k for k in values)})",
                                       values).lastrowid
                    stats["new"] += 1
                # make sure the code name exists in the catalog so it can be described later
                conn.execute("INSERT OR IGNORE INTO codenames(code_name) VALUES (?)", (values["code_name"],))
                if vstream:
                    make_thumbnail(path, os.path.join(thumbs_dir, f"{vid}.jpg"), duration)
                log(f"   date {date}  ({source})")

            if transcriber and has_audio:
                log("   transcribing …")
                segs, lang = transcriber(path)
                conn.execute("DELETE FROM segments WHERE video_id = ?", (vid,))
                conn.executemany("INSERT INTO segments(video_id, start, end, text) VALUES (?,?,?,?)",
                                 [(vid, a, b, t) for a, b, t in segs])
                conn.execute("UPDATE videos SET transcript = ?, transcript_lang = ?, transcribed_at = ? "
                             "WHERE id = ?", (" ".join(t for _, _, t in segs), lang, now, vid))
                stats["transcribed"] += 1
                log(f"   {len(segs)} transcript segments ({lang})")
            db.reindex(conn, vid)
            conn.commit()
        except Exception as e:  # keep going; one bad file shouldn't stop the scan
            conn.rollback()
            stats["failed"] += 1
            log(f"   FAILED: {e}")

    # Flag files under the scanned roots that have disappeared.
    for r in conn.execute("SELECT id, path FROM videos WHERE missing = 0").fetchall():
        under_root = any(r["path"].startswith(os.path.abspath(x).rstrip(os.sep) + os.sep) or
                         r["path"] == os.path.abspath(x) for x in roots)
        if under_root and r["path"] not in seen:
            conn.execute("UPDATE videos SET missing = 1 WHERE id = ?", (r["id"],))
    conn.commit()
    return stats


def main(argv=None):
    p = argparse.ArgumentParser(description="Index video files: metadata, creation dates, transcripts.")
    p.add_argument("folders", nargs="+", help="Folders (or files) to scan, recursively")
    p.add_argument("--db", default=db.default_db_path(), help="SQLite database path (default: data/videos.db)")
    p.add_argument("--no-transcribe", action="store_true", help="Skip speech-to-text")
    p.add_argument("--model", default="small",
                   help="Whisper model: tiny, base, small, medium, large-v3 (default: small)")
    p.add_argument("--device", default="auto", help="auto, cpu or cuda")
    p.add_argument("--language", default=None, help="Force a language code, e.g. en (default: auto-detect)")
    p.add_argument("--codename-regex", default=None,
                   help="Regex applied to the filename to get the code name (first group if any). "
                        "Default: the filename without extension")
    p.add_argument("--force", action="store_true", help="Re-process files even if unchanged")
    a = p.parse_args(argv)

    conn = db.connect(a.db)
    thumbs = os.path.join(os.path.dirname(os.path.abspath(a.db)), "thumbs")
    transcriber = None if a.no_transcribe else Transcriber(a.model, a.device, a.language)
    stats = scan(a.folders, conn, thumbs, transcriber, a.codename_regex, a.force)
    log("Done: " + ", ".join(f"{k} {v}" for k, v in stats.items()))


if __name__ == "__main__":
    main()
