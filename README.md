# Video Index

A searchable website for a video library. It runs entirely on Cloudflare as a static site, so no server has to stay running.

On the site you can:

* search code names, descriptions, notes and **every spoken word** (transcripts are made automatically)
* filter by recording date, sort by date, code name or length
* open a video's page to see a thumbnail, its full transcript with timestamps, its recording date, and **where the file is stored**

The slow work (reading dates, transcribing speech) happens once, on your computer. The result is a folder of web files (`site/`) that Cloudflare publishes.

```
footage folder ──scan──▶ data/videos.db ──export──▶ site/ ──git push──▶ Cloudflare website
```

## One-time setup (on the computer that has the footage)

1. Install **Python 3.10+** and **FFmpeg**. You need both `ffmpeg` and `ffprobe`:
   * Windows: `winget install Python.Python.3.12 Gyan.FFmpeg`
   * Mac: `brew install python ffmpeg`
   * Linux: `sudo apt install python3-venv ffmpeg`
2. Clone this repository, open a terminal in its folder and run:
   ```bash
   python -m venv .venv
   .venv\Scripts\activate          # Windows (PowerShell)
   source .venv/bin/activate       # Mac / Linux
   pip install -r requirements.txt
   ```
   Run the activate line again each time you open a new terminal.

## Adding videos

**1. Scan.** Point the scanner at the folder that holds the footage. Copy it off the SD cards first; don't scan the card itself.

```bash
python -m videoindex.scan "D:\Footage"
```

The first run downloads the speech model (about 0.5 GB). Transcribing takes roughly as long as the footage on an ordinary computer, much less with an NVIDIA graphics card. Files that are already indexed are skipped, so after a new card you only pay for the new files. To get the site up quickly, run with `--no-transcribe` first and run again without it later.

Other scan options: `--model base` (faster, less accurate) or `--model medium` (slower, more accurate); `--language en`; `--codename-regex '([A-Z]\d{4})'` to take the code name from part of the filename (by default the code name is the filename without its extension).

**2. Describe (optional).** Every code name can have a description and any extra fields:

```bash
python -m videoindex.codenames export codenames.csv
```

Open `codenames.csv` in Excel, Numbers or Google Sheets. Fill in `description`, and add columns such as `project`, `location` or `people`. Save it as CSV, then:

```bash
python -m videoindex.codenames import codenames.csv
```

If you'd rather type descriptions on a web page, `python -m videoindex.app` opens an editor at http://localhost:8000 on your computer.

**3. Export and preview.**

```bash
python -m videoindex.export --title "Coastline Footage" --media-root "D:\Footage" --location-label "Office NAS › Footage" --preview
```

* `--media-root` is the footage folder. Locations are shown relative to it, e.g. `card03/C0001.MP4`, instead of your computer's full path.
* `--location-label` tells visitors where that folder lives.
* `--preview` opens the finished site at http://localhost:8000 so you can check it.

These settings are remembered (in `data/export.json`), so next time `python -m videoindex.export` is enough.

**4. Publish.**

```bash
python -m videoindex.export --publish
```

This commits the `site/` folder and pushes it to GitHub. Cloudflare picks up the push and redeploys within a minute or two. You can also commit and push `site/` yourself.

## Privacy: read this before publishing real footage

* **The GitHub repository.** `site/` is committed to it, transcripts included. If the repository is public, anyone can read them there. Make it private on GitHub (Settings → General → Danger Zone → Change visibility). Cloudflare keeps deploying from a private repository.
* **The website.** By default, anyone with the link can open it. To require a login, turn on **Cloudflare Access** for the Worker (Workers & Pages → video-archive → Settings → Domains & Routes → enable Access on `workers.dev`) and allow your team's email addresses. Access is free for up to 50 users.
* The site tells search engines not to index it (`robots.txt` and `noindex` tags), but that doesn't stop a person who has the link.

## Playing videos on the site (optional)

By default the site shows each video's thumbnail and where the file is stored, without playback. Cloudflare can't serve files over 25 MB from the site itself, and most videos are larger. To add playback:

1. Create a **Cloudflare R2** bucket and turn on its public URL. R2 is free up to 10 GB, then about $0.015 per GB per month, with no download fees.
2. Upload the footage folder to it, keeping the same folder structure. Tools that can do this include `rclone`, the Cloudflare dashboard and Cyberduck.
3. Export with `--video-base-url https://pub-xxxx.r2.dev` (your bucket's public URL).

Video pages then show a player, and clicking a transcript line jumps to that moment. A public R2 URL can be opened by anyone who has it, so keep that in mind for private footage.

## Search tips

* Words are matched by their start: `harb` finds "harbor".
* Use `"quotes"` for an exact phrase: `"new bridge"`.
* Opening a video from a search highlights the matching transcript lines.
* **Show → without description** lists videos that still need describing.
* **Show → not found at last scan** lists files that were moved or deleted since they were indexed.

## Scaling

Tested with 2,000 videos: the export takes a few seconds, and a search downloads under 250 KB and answers in about 0.2 s. The search index is split into small pieces (by [Pagefind](https://pagefind.app)), so search speed barely changes as the library grows.

The site uses about 3 files per video, and Cloudflare's free plan allows 20,000 files per site. That's roughly **6,000 videos** on the free plan, or about 30,000 on Workers Paid ($5/month, 100,000 files). The export warns you when you get close.

## Files

```
videoindex/scan.py         scanner: metadata, creation dates, thumbnails, transcripts
videoindex/codenames.py    code-name descriptions ⇄ CSV
videoindex/export.py       builds the static site
videoindex/site_templates/ the website's pages, script and styles
videoindex/app.py          optional local editor (Flask)
videoindex/db.py           database (SQLite + full-text search)
site/                      the generated website (committed; Cloudflare serves this)
data/                      database, thumbnails, export settings (not committed; back it up)
wrangler.jsonc             tells Cloudflare to serve site/
```

Back up `data/`. It holds the transcripts and descriptions. If it's lost, the scan can rebuild everything except the descriptions, and those are easy to keep safe as a CSV export.
