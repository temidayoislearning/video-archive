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

Open **http://localhost:8000**, or `http://<server-address>:8000` from another computer. Uploaded videos are stored in `./library`, and the database and thumbnails in `./data`.

To index footage that's already on the machine, uncomment the `/footage` lines in `compose.yaml`.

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

**How long does transcription take?** With the default `small` model on an ordinary computer, roughly as long as the footage. It's several times faster with `base`, or with an NVIDIA graphics card (`VA_WHISPER_DEVICE=cuda`). The model (about 0.5 GB for `small`) downloads automatically the first time.

**Search tips**
* Words match by their start: `harb` finds "harbor". All words must match.
* `"quotes"` match an exact phrase: `"new bridge"`.
* **Show → without description** lists the videos that still need describing.

**Code names page:** download the spreadsheet, fill in descriptions and any extra columns, save it as CSV and upload it. An empty cell clears that field.

---

## Settings

All settings live in `.env`; `.env.example` explains each one. The main ones:

| Setting | What it does |
|---|---|
| `VA_USER`, `VA_PASSWORD` | Require a login (strongly recommended on a network) |
| `VA_HOST`, `VA_PORT` | Who can connect, and on which port |
| `VA_LIBRARY_DIR` | Where uploaded videos are saved (default `./library`) |
| `VA_DATA_DIR` | Database, thumbnails and speech model (default `./data`) |
| `VA_SCAN_DIRS` | Folders already on the server that can be indexed in place, separated by `;` |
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
