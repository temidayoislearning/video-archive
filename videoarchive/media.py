"""Reading video files: ffprobe metadata, the recording date, thumbnails."""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mts", ".m2ts", ".avi", ".mkv", ".mxf", ".wmv",
              ".mpg", ".mpeg", ".webm", ".3gp", ".insv", ".lrv", ".dv", ".flv"}
SIDECAR_EXTS = {".xml"}   # Sony/Canon clip metadata, uploaded alongside the videos


def check_tools():
    missing = [t for t in ("ffmpeg", "ffprobe") if not shutil.which(t)]
    if missing:
        raise SystemExit("FFmpeg is not installed (missing: %s). See README → Install." % ", ".join(missing))


def is_video(name):
    return not os.path.basename(name).startswith(".") and os.path.splitext(name)[1].lower() in VIDEO_EXTS


def find_videos(root):
    if os.path.isfile(root):
        if is_video(root):
            yield os.path.abspath(root)
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for f in sorted(filenames):
            if is_video(f):
                yield os.path.abspath(os.path.join(dirpath, f))


def code_name_for(path, pattern=""):
    """The code name is the filename without extension, unless a regex is
    configured, in which case its first group (or whole match) is used."""
    name = os.path.basename(path)
    if pattern:
        m = re.search(pattern, name)
        if m:
            return m.group(1) if m.groups() else m.group(0)
    return os.path.splitext(name)[0]


def ffprobe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json",
                          "-show_format", "-show_streams", path],
                         capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError("Not a readable video file: " + (out.stderr.strip().splitlines() or ["ffprobe failed"])[-1])
    return json.loads(out.stdout)


def parse_date(value):
    """Parse the date formats cameras write; None for missing or bogus dates."""
    if not value:
        return None
    value = str(value).strip()
    value = re.sub(r"^(\d{4}):(\d{2}):(\d{2})", r"\1-\2-\3", value)   # 2024:05:01 13:22:10
    value = value.replace("Z", "+00:00")
    value = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", value)            # +0200 → +02:00
    try:
        d = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    if d.year < 1980:      # cameras with an unset clock write 1904 or 1970
        return None
    return d.isoformat(timespec="seconds")


def sidecar_date(path):
    stem = os.path.splitext(path)[0]
    for cand in (stem + "M01.XML", stem + "M01.xml", stem + ".XML", stem + ".xml"):
        if not os.path.exists(cand):
            continue
        try:
            root = ET.parse(cand).getroot()
        except ET.ParseError:
            continue
        for el in root.iter():
            if el.tag.split("}")[-1] == "CreationDate":
                d = parse_date(el.get("value") or el.text)
                if d:
                    return d
    return None


def creation_date(probe, path):
    """Return (iso_date, source). Embedded tags first, then a camera XML
    sidecar, and the file's modified time as a last resort."""
    tags = {k.lower(): v for k, v in ((probe.get("format") or {}).get("tags") or {}).items()}
    for key in ("com.apple.quicktime.creationdate", "creation_time", "date", "date_recorded"):
        d = parse_date(tags.get(key))
        if d:
            return d, "embedded in file"
    for s in probe.get("streams", []):
        d = parse_date({k.lower(): v for k, v in (s.get("tags") or {}).items()}.get("creation_time"))
        if d:
            return d, "embedded in file"
    d = sidecar_date(path)
    if d:
        return d, "camera XML file"
    mtime = dt.datetime.fromtimestamp(os.path.getmtime(path)).astimezone()
    return mtime.isoformat(timespec="seconds"), "file modified time (no date in the file)"


def summarize(probe, path):
    fmt = probe.get("format") or {}
    streams = probe.get("streams") or []
    vstream = next((s for s in streams if s.get("codec_type") == "video"
                    and not (s.get("disposition") or {}).get("attached_pic")), None)
    date, source = creation_date(probe, path)
    return dict(
        duration_sec=float(fmt["duration"]) if fmt.get("duration") not in (None, "N/A") else None,
        width=(vstream or {}).get("width"), height=(vstream or {}).get("height"),
        video_codec=(vstream or {}).get("codec_name"),
        has_audio=int(any(s.get("codec_type") == "audio" for s in streams)),
        has_video=vstream is not None,
        creation_date=date, creation_source=source,
    )


def make_thumbnail(path, out_path, duration):
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    tmp = out_path + ".tmp.jpg"
    at = max(0.0, min((duration or 0) * 0.1, 10.0))
    for seek in (at, 0.0):   # some files can't seek; fall back to the first frame
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "%.2f" % seek, "-i", path,
                        "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", tmp],
                       capture_output=True)
        if os.path.exists(tmp) and os.path.getsize(tmp) > 0:
            os.replace(tmp, out_path)
            return True
    return False
