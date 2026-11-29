"""Export the video database as a static website (no server needed).

    python -m videoindex.export            # writes ./site
    python -m videoindex.export --preview  # ...then serves it on http://localhost:8000
    python -m videoindex.export --publish  # ...then commits ./site and pushes (Cloudflare redeploys)

The site has a search page (backed by Pagefind, which splits its index into
small chunks so it stays fast with thousands of videos), one page per video
with its transcript and file location, and thumbnails. Settings you pass
(title, media root, video URL) are remembered in data/export.json.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse

from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import db

HERE = os.path.dirname(os.path.abspath(__file__))
SITE_TEMPLATES = os.path.join(HERE, "site_templates")


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def slug_for(code_name, path):
    """Stable URL slug: readable code name + short hash of the path, so two
    files with the same code name don't collide and URLs survive re-scans."""
    base = re.sub(r"[^A-Za-z0-9_-]+", "-", code_name).strip("-")[:60] or "video"
    return f"{base}-{hashlib.sha1(path.encode('utf-8')).hexdigest()[:6]}"


def fmt_duration(sec):
    if sec is None:
        return "—"
    sec = int(round(sec))
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_size(n):
    if not n:
        return "—"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def fmt_date(iso):
    return (iso or "—").replace("T", " ")[:16]


def display_location(path, media_root):
    """Path shown to visitors: relative to the media root when it is inside it."""
    if media_root:
        root = os.path.abspath(media_root)
        try:
            rel = os.path.relpath(path, root)
            if not rel.startswith(".."):
                return rel.replace(os.sep, "/")
        except ValueError:          # different drive on Windows
            pass
    return path


def load_settings(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def export(conn, out_dir, thumbs_dir, title, media_root=None, video_base_url=None,
           location_label=None):
    env = Environment(loader=FileSystemLoader(SITE_TEMPLATES),
                      autoescape=select_autoescape(["html"]))
    env.filters.update(duration=fmt_duration, size=fmt_size, date=fmt_date)

    tmp = out_dir.rstrip(os.sep) + ".tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(os.path.join(tmp, "v"))
    os.makedirs(os.path.join(tmp, "thumbs"))

    rows = conn.execute(
        """SELECT v.*, COALESCE(c.description, '') AS description,
                  COALESCE(c.metadata, '{}') AS metadata
           FROM videos v LEFT JOIN codenames c ON c.code_name = v.code_name
           ORDER BY v.creation_date DESC, v.code_name""").fetchall()

    by_code = {}
    videos = []
    for r in rows:
        v = dict(r)
        v["slug"] = slug_for(v["code_name"], v["path"])
        v["meta"] = json.loads(v["metadata"] or "{}")
        v["location"] = display_location(v["path"], media_root)
        v["video_url"] = None
        if video_base_url and v["location"] != v["path"]:
            v["video_url"] = video_base_url.rstrip("/") + "/" + urllib.parse.quote(v["location"])
        src_thumb = os.path.join(thumbs_dir, f"{v['id']}.jpg")
        v["thumb"] = os.path.exists(src_thumb)
        if v["thumb"]:
            shutil.copyfile(src_thumb, os.path.join(tmp, "thumbs", v["slug"] + ".jpg"))
        videos.append(v)
        by_code.setdefault(v["code_name"].lower(), []).append(v)

    page = env.get_template("video.html")
    for v in videos:
        segs = conn.execute("SELECT start, text FROM segments WHERE video_id = ? ORDER BY start",
                            (v["id"],)).fetchall()
        siblings = [s for s in by_code[v["code_name"].lower()] if s is not v]
        status = []
        if v["transcribed_at"]:
            status.append("transcribed")
        if not v["description"]:
            status.append("undescribed")
        if v["missing"]:
            status.append("missing")
        with open(os.path.join(tmp, "v", v["slug"] + ".html"), "w", encoding="utf-8") as f:
            f.write(page.render(v=v, segs=segs, siblings=siblings, title=title, status=status,
                                location_label=location_label))

    catalog = [{
        "s": v["slug"], "c": v["code_name"], "d": v["description"], "t": v["creation_date"],
        "du": v["duration_sec"], "w": v["width"], "h": v["height"], "sz": v["size_bytes"],
        "p": v["location"], "tx": 1 if v["transcribed_at"] else 0, "m": v["missing"],
        "th": 1 if v["thumb"] else 0,
    } for v in videos]
    dates = [v["creation_date"] for v in videos if v["creation_date"]]
    info = {
        "title": title,
        "generated": dt.datetime.now().astimezone().isoformat(timespec="minutes"),
        "count": len(videos),
        "transcribed": sum(1 for v in videos if v["transcribed_at"]),
        "duration": sum(v["duration_sec"] or 0 for v in videos),
        "size": sum(v["size_bytes"] or 0 for v in videos),
        "first": min(dates) if dates else None,
        "last": max(dates) if dates else None,
        "location_label": location_label,
    }
    with open(os.path.join(tmp, "catalog.json"), "w", encoding="utf-8") as f:
        json.dump({"info": info, "videos": catalog}, f, separators=(",", ":"))

    with open(os.path.join(tmp, "index.html"), "w", encoding="utf-8") as f:
        f.write(env.get_template("index.html").render(title=title))
    with open(os.path.join(tmp, "404.html"), "w", encoding="utf-8") as f:
        f.write(env.get_template("404.html").render(title=title))
    for name in ("style.css", "app.js", "video.js"):
        shutil.copyfile(os.path.join(SITE_TEMPLATES, name), os.path.join(tmp, name))
    # Keep search engines out; this is a private catalogue even if the link leaks.
    with open(os.path.join(tmp, "robots.txt"), "w") as f:
        f.write("User-agent: *\nDisallow: /\n")

    if videos:
        log(f"Building search index for {len(videos)} videos …")
        res = subprocess.run([sys.executable, "-m", "pagefind", "--site", tmp, "--silent"],
                             capture_output=True, text=True)
        if res.returncode != 0:
            shutil.rmtree(tmp, ignore_errors=True)
            raise RuntimeError("Pagefind failed:\n" + (res.stderr or res.stdout))

    shutil.rmtree(out_dir, ignore_errors=True)
    os.replace(tmp, out_dir)
    n_files = sum(len(fs) for _, _, fs in os.walk(out_dir))
    log(f"Wrote {len(videos)} videos to {out_dir} ({n_files} files)")
    if n_files > 18000:
        log("Warning: Cloudflare's free plan allows 20,000 files per site. See README → Scaling.")
    return len(videos)


def publish(repo_dir, out_dir):
    rel = os.path.relpath(out_dir, repo_dir)
    run = lambda *c: subprocess.run(c, cwd=repo_dir, check=True)
    run("git", "add", "-A", "--", rel)
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=repo_dir).returncode == 0:
        log("Nothing changed since the last publish.")
        return
    run("git", "commit", "-m", "Update video index " + dt.date.today().isoformat(), "--", rel)
    run("git", "push")
    log("Pushed. Cloudflare will redeploy the site in a minute or two.")


def preview(out_dir, port):
    import functools
    import http.server
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=out_dir)
    log(f"Preview at http://localhost:{port}  (Ctrl+C to stop)")
    http.server.ThreadingHTTPServer(("127.0.0.1", port), handler).serve_forever()


def main(argv=None):
    p = argparse.ArgumentParser(description="Export the video index as a static website.")
    p.add_argument("--db", default=db.default_db_path(), help="Database (default: data/videos.db)")
    p.add_argument("--out", default=os.path.join(os.getcwd(), "site"), help="Output folder (default: ./site)")
    p.add_argument("--title", help="Site title (default: Video Index)")
    p.add_argument("--media-root",
                   help="Folder the footage lives under; locations are shown relative to it")
    p.add_argument("--location-label",
                   help='Where that folder is, shown to visitors, e.g. "Office NAS › Footage"')
    p.add_argument("--video-base-url",
                   help="Public URL the footage folder is uploaded to (e.g. Cloudflare R2), "
                        "to enable playback on the site")
    p.add_argument("--preview", action="store_true", help="Serve the result on localhost after exporting")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--publish", action="store_true", help="git commit and push the site folder")
    a = p.parse_args(argv)

    data_dir = os.path.dirname(os.path.abspath(a.db))
    settings_path = os.path.join(data_dir, "export.json")
    saved = load_settings(settings_path)
    for key in ("title", "media_root", "location_label", "video_base_url"):
        if getattr(a, key) is None:
            setattr(a, key, saved.get(key))
        else:
            saved[key] = getattr(a, key) or None
    os.makedirs(data_dir, exist_ok=True)
    with open(settings_path, "w") as f:
        json.dump(saved, f, indent=2)

    conn = db.connect(a.db)
    out = os.path.abspath(a.out)
    export(conn, out, os.path.join(data_dir, "thumbs"), a.title or "Video Index",
           a.media_root, a.video_base_url, a.location_label)
    if a.publish:
        publish(os.path.dirname(out), out)
    if a.preview:
        preview(out, a.port)


if __name__ == "__main__":
    main()
