# Video Archive

A self-hosted web app for finding things in a video library. You run it on a server or any always-on computer, and your team uses it from a browser.

* **Import:** upload videos or a whole SD card folder from your browser, or index a folder that's already on the server (a network drive, for example).
* **Automatic processing:** every video is read once. The app finds its **recording date** (from the file, the camera's XML file, or the file's modified time as a last resort), makes a thumbnail, and **transcribes everything said** with Whisper.
* **Search:** search code names, descriptions, custom fields and spoken words. Filter by recording date. Click a hit to jump straight to the moment it's said.
* **Describe:** give each code name a description and fields such as project, location or people, either on the video's page or for many at once with a spreadsheet.
* **Find the file:** each video shows exactly where it's stored on the server, and you can play or download it.

Everything runs on your own machine: footage, transcripts and the speech model never leave it.

---

## Run it

You need the server's terminal for setup only. After that, everything happens in the browser.

### Option A: Docker (simplest on a server)

```bash
git clone https://github.com/temidayoislearning/video-archive.git
cd video-archive
cp .env.example .env        # then set VA_PASSWORD in .env
docker compose up -d
```

Open **http://localhost:8000** on that machine, or `http://<server-address>:8000` from another computer. Log in with `VA_USER` and `VA_PASSWORD` from `.env`.

The folders next to `compose.yaml` hold everything:
* `library/` holds videos uploaded through the browser.
* `data/` holds the database, thumbnails and the downloaded speech model. Back this up.
* `footage/` is offered on the Import page as a server folder to index in place. To use footage that's somewhere else (a NAS, for example), change `./footage` in `compose.yaml` to that path, e.g. `/mnt/nas/footage:/footage:ro`.

To use a port other than 8000, change the **first** `8000` under `ports:` in `compose.yaml`. In Docker, `VA_PORT`, `VA_HOST` and the folder settings in `.env` are ignored. After changing `.env` or `compose.yaml`, run `docker compose up -d` again.

### Option B: Python (Windows, Mac or Linux)

1. Install **Python 3.10+** and **FFmpeg**:
   * Windows: `winget install Python.Python.3.12 Gyan.FFmpeg`
   * Mac: `brew install python ffmpeg`
   * Ubuntu/Debian: `sudo apt install python3-venv ffmpeg`
2. In a terminal:
   ```bash
   git clone https://github.com/temidayoislearning/video-archive.git
   cd video-archive
   python -m venv .venv
   .venv\Scripts\activate            # Windows
   source .venv/bin/activate         # Mac / Linux
   pip install -r requirements.txt
   copy .env.example .env            # Windows  (cp on Mac / Linux), then edit it
   python -m videoarchive serve
   ```
3. Open **http://localhost:8000**.

By default only the computer running the app can open it. To let other computers on the network in, set `VA_HOST=0.0.0.0` **and a password** in `.env`.

To keep it running after you close the terminal, use Docker (Option A), a Linux service (example below), or Task Scheduler on Windows.

---

## Using it

**Import page**
* *Upload from this computer:* drag in videos or a folder, or click **Choose a folder** and pick the SD card. Its folder structure is kept under the folder name you type. Uploads are sent in pieces: if the connection drops, the upload retries, and picking the same file again resumes it. Camera XML files are brought along automatically so the right recording dates are found.
* *Index a folder on the server:* browse to a folder and click **Index this folder**. Files stay where they are. Running it again only processes new or changed files, and flags videos that have disappeared.
* *Progress:* each video moves from waiting to reading to transcribing to done. It's searchable by name as soon as it's read, and by its words when the transcript is ready. You can close the page; the work carries on, and it resumes after a restart.

**How long does transcription take?** With the default `small` model on an ordinary computer, roughly as long as the footage. `base` is several times faster but less accurate. The model (about 0.5 GB for `small`) downloads automatically the first time a video is transcribed, so the server needs internet access then. An NVIDIA graphics card speeds it up a lot, but only with the Python install (Option B) on a machine that has NVIDIA's CUDA 12 and cuDNN 9 libraries. Without them the app quietly uses the processor instead.

**Search tips**
* Words match by their start: `harb` finds "harbor". All words must match.
* `"quotes"` match an exact phrase: `"new bridge"`.
* **Show → without description** lists the videos that still need describing.

**Code names page:** download the spreadsheet, fill in descriptions and any extra columns, save it as CSV and upload it. An empty cell clears that field.

---

## What happens to each file

| File | Result |
|---|---|
| MP4 / MOV / MKV / WebM (H.264, VP9, AV1) | Indexed, transcribed, plays in the browser |
| ProRes, MXF, AVCHD (.MTS), HEVC on some browsers | Indexed and transcribed. If the browser can't play it, the page says so and offers **Download original** (open it in VLC) |
| Video without sound | Indexed (date, thumbnail, details), no transcript |
| Audio-only file in a video container | Indexed, transcribed, plays as audio |
| Damaged or non-video file | Marked **failed** on the Import page with the reason; the rest of the queue carries on |
| The same file uploaded twice | Recognised and not stored again |
| Same name, different file | Saved as `name (1).mp4`; nothing is ever overwritten |

## Troubleshooting

| Problem | Fix |
|---|---|
| `FFmpeg is not installed` when starting | Install FFmpeg (see step 1) and open a new terminal so it's on the PATH. |
| Other computers can't open the page | Set `VA_HOST=0.0.0.0` in `.env` and restart, use the server's address (printed at startup), and allow the port through the server's firewall. Docker already listens on the network. |
| The browser keeps asking for a password | Use exactly `VA_USER` / `VA_PASSWORD` from `.env`. Restart after changing them. |
| Transcription jobs fail with a download or connection error | The server needs internet the first time, to download the speech model. After that it works offline. |
| Transcripts are poor | Use a bigger model (`VA_WHISPER_MODEL=medium`), and set `VA_LANGUAGE` if all footage is in one language. |
| Transcription is too slow | Use `VA_WHISPER_MODEL=base`, or `VA_TRANSCRIBE=0` to index dates and details only (turn it back on later and click **Index this folder** again to add transcripts). |
| A server folder isn't offered on the Import page | Add it to `VA_SCAN_DIRS` in `.env` (Python) or mount it at `/footage` (Docker), then restart. |
| A video says **missing from disk** | The file was moved or deleted since it was indexed. Index its new folder; remove the old entry under **More actions**. |
| An upload stopped part-way | Choose the same file again; it continues from where it stopped. |

## Settings

All settings live in `.env`; `.env.example` explains each one. The main ones:

| Setting | What it does |
|---|---|
| `VA_USER`, `VA_PASSWORD` | Require a login (strongly recommended on a network) |
| `VA_HOST`, `VA_PORT` | Who can connect, and on which port |
| `VA_LIBRARY_DIR` | Where uploaded videos are saved (default `./library`) |
| `VA_DATA_DIR` | Database, thumbnails and speech model (default `./data`) |
| `VA_SCAN_DIRS` | Folders already on the server that can be indexed in place, separated by `;` (Python install only) |
| `VA_WHISPER_MODEL` | `tiny`, `base`, `small` (default), `medium`, `large-v3` |
| `VA_TRANSCRIBE` | `0` turns transcription off |
| `VA_CODENAME_REGEX` | Take the code name from part of the filename |

Restart the app after changing `.env`.

## Command line (optional)

```bash
python -m videoarchive serve                  # start the app
python -m videoarchive scan /path/to/footage  # index a folder without the web app
python -m videoarchive codes export codes.csv # code names → spreadsheet
python -m videoarchive codes import codes.csv # spreadsheet → code names
python -m videoarchive reindex                # rebuild the search index
```

## Backups

Back up the **`data`** folder: it holds the database (transcripts, descriptions) and thumbnails. Also back up the **`library`** folder if you upload videos through the app. The database is a single SQLite file, `data/archive.db`.

## Running as a Linux service

`/etc/systemd/system/video-archive.service`:

```ini
[Unit]
Description=Video Archive
After=network.target

[Service]
WorkingDirectory=/opt/video-archive
ExecStart=/opt/video-archive/.venv/bin/python -m videoarchive serve
Restart=on-failure
User=videoarchive

[Install]
WantedBy=multi-user.target
```

Then run `sudo systemctl enable --now video-archive`.

## Security notes

* With `VA_PASSWORD` set, every page and file needs the login. Use HTTPS (a reverse proxy such as Caddy or nginx) if it's reachable from the internet, because the login is otherwise sent unencrypted.
* The app only reads, streams and deletes files inside the library folder and the folders listed in `VA_SCAN_DIRS`. Deleting a file from disk is offered only for files in the library folder.

## Development

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests generate small videos with FFmpeg and use a stand-in for Whisper, so they run in a few seconds.

```
videoarchive/
  __main__.py   command line (serve, scan, codes, reindex)
  config.py     settings from .env
  db.py         SQLite schema, full-text search, code-name CSV
  media.py      ffprobe, recording dates, thumbnails
  transcribe.py Whisper (faster-whisper), audio decoded with FFmpeg
  jobs.py       work queue and background worker
  web.py        web app (Flask)
  templates/, static/
tests/
```
