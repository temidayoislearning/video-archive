# Video Index

This app indexes a library of video files and lets you search them in a web dashboard.

* **Code-name database:** each file gets a code name, which is the filename by default (`C0001.MP4` → `C0001`). You can give each code name a description and any extra fields you like, such as project, location or people. You enter these in the dashboard or import them from a CSV.
* **Creation dates:** the app reads the recording date embedded in the file (QuickTime/MP4 `creation_time`, the Apple `creationdate` tag, stream tags). If the file has none, it checks Sony/Canon XML sidecars (`C0001M01.XML`). If that fails too, it uses the file's modified time, and the dashboard says so.
* **Transcripts:** speech is transcribed with [faster-whisper](https://github.com/SYSTRAN/faster-whisper) and saved with timestamps. Search covers every spoken word, and clicking a transcript line jumps the video player to that moment.
* **Dashboard:** search covers code names, descriptions, metadata and transcripts. You can filter by date range, see thumbnails, play videos in the browser, copy a file's location on the server, edit descriptions and export everything to CSV.

## Workflow

1. Copy the footage off the SD card onto the server, for example into `/srv/videos/2025-06-14_harbor/`. Don't run the app from the card itself.
2. Run the scanner once over the folder. It reads each file a single time. Later runs skip files that haven't changed, so you can run it again after every new card.
3. Open the dashboard and search.

## Install (Linux server)

```bash
sudo apt install ffmpeg python3-venv        # ffmpeg/ffprobe are required
cd /opt/video-index                         # wherever you put this folder
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
```

## Scan

```bash
python -m videoindex.scan /srv/videos
```

Useful options:

| Option | Meaning |
|---|---|
| `--model small` | Whisper model size: `tiny`/`base` are fast, `small` (the default) is a good balance, `medium`/`large-v3` are the most accurate and slowest |
| `--device cuda` | Use an NVIDIA GPU (much faster). The default `auto` picks one if available |
| `--language en` | Skip language detection |
| `--no-transcribe` | Read metadata and dates only (fast). Running again later without this flag adds the transcripts |
| `--codename-regex '([A-Z]\d{4})'` | Take the code name from part of the filename instead of the whole name |
| `--force` | Re-process every file |
| `--db path/to/videos.db` | Database location (default `./data/videos.db`; the `VIDEO_INDEX_DB` env var also works) |

The first run downloads the Whisper model (about 0.5 GB for `small`). On a CPU, `small` transcribes at roughly real time or faster, so a big backlog can take hours. A good approach is to run `--no-transcribe` first so the dashboard is usable straight away, then start a full scan overnight.

To keep the index current automatically, add a cron job:

```
0 2 * * *  cd /opt/video-index && .venv/bin/python -m videoindex.scan /srv/videos >> scan.log 2>&1
```

## Code names CSV

Import from the **Code names** page in the dashboard. The CSV needs a `code_name` column. A `description` column is optional, and every other column is saved as a searchable field:

```csv
code_name,description,project,location
C0001,Harbor at sunrise (drone),Coastline doc,Port Gull
C0002,Mayor interview,Coastline doc,City Hall
```

The description belongs to the code name, not to one file. If two files share a code name, for example a clip and its proxy, they share the description.

## Run the dashboard

```bash
VIDEO_INDEX_USER=team VIDEO_INDEX_PASSWORD='choose-one' \
  python -m videoindex.app --port 8000
```

Then open `http://<server>:8000`. Login is turned off unless both variables are set, and it should always be on if the server is reachable beyond your own network. Put it behind HTTPS (nginx/Caddy) if it's exposed to the internet.

Example systemd unit (`/etc/systemd/system/video-index.service`):

```ini
[Unit]
Description=Video Index dashboard
After=network.target

[Service]
WorkingDirectory=/opt/video-index
Environment=VIDEO_INDEX_USER=team
Environment=VIDEO_INDEX_PASSWORD=choose-one
ExecStart=/opt/video-index/.venv/bin/python -m videoindex.app --port 8000
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

## Publishing through Cloudflare

Cloudflare Workers and Pages can't run this app, because it needs Python, ffmpeg, Whisper and access to the video files. The app runs on your server, and the small Worker in this repo (`worker.mjs`, configured by `wrangler.jsonc`) forwards every request to it. The Worker gives you a public `*.workers.dev` address, and video seeking, login and saving descriptions all work through it.

1. Run the dashboard on the server as described above, with `VIDEO_INDEX_USER` and `VIDEO_INDEX_PASSWORD` set. Every request reaches it through the Worker, so it relies on that login.
2. Give the server an HTTPS address that Cloudflare can reach. The easiest way is a Cloudflare Tunnel: run `cloudflared` on the server and point a hostname such as `videos-origin.example.com` at `http://127.0.0.1:8000`.
3. In the Cloudflare dashboard, go to Workers & Pages → video-archive → Settings → Variables. Add `ARCHIVE_BACKEND` set to that HTTPS address, with no path, e.g. `https://videos-origin.example.com`.
4. The deploy command stays `npx wrangler deploy`. Until `ARCHIVE_BACKEND` is set, the Worker shows "Video Archive is waiting for its server connection."

If you already use a Cloudflare Tunnel hostname, you can skip the Worker and send people straight to that hostname.

## Search tips

* Words are matched as prefixes and combined with AND: `harbor dro` finds "harbor … drone".
* Use `"quotes"` for an exact phrase: `"new bridge"`.
* Results are sorted by best match. A snippet shows where the hit is, and opening the video highlights the matching transcript lines.
* **Show → without description** lists the files that still need a description.
* **Show → missing from disk** lists files that were indexed but have since been moved or deleted.

## Files

```
videoindex/db.py      SQLite schema, full-text index (FTS5), CSV import
videoindex/scan.py    scanner: ffprobe metadata, creation date, thumbnail, transcript
videoindex/app.py     Flask dashboard
data/videos.db        the database (created on first run)
data/thumbs/          thumbnails
```
