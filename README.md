# YT to FB Publisher-Faruk — Linux v1

Personal use only. Paste a YouTube link, the app downloads the video,
cuts it into **9:16 vertical parts** (default 10 minutes each), and
uploads them to **the one Facebook Page you select**, one per hour,
fully automatically. No Microsoft Store, no subscription, no licence.

UI: Design 6 — Dark Glassmorphism Teal (owner's pick).

## What it does

1. Paste ONE YouTube link per day (a long video, 1–3 hours).
2. Downloads the full video in 1080p MP4 + the main thumbnail.
3. Cuts it into parts with the slider (default 10 min): 3 h = **18 parts**,
   1 h 12 m = **8 parts** — the last short part (2 min) is **never dropped**.
4. Every part is exported **9:16 vertical, 1080x1920**. Before cutting,
   preview frame selection lets you pick Left / Center / Right crop.
5. Per-part title = YouTube title (+ Gemini short version) + "Part N",
   plus Gemini hashtags. The main thumbnail is reused with "Part N"
   overlaid.
6. Uploads ALL parts to your selected Facebook Page, scheduled
   **1 hour apart**, in serial order (Part 1, Part 2, …).
7. **Fully automatic** after you paste the link — no edit/approval step.
   A report tab shows per-part status (cut / uploaded / published URL /
   errors). Every cut clip has a **Play button** to watch it in the app.
8. **Auto-cleanup**: a part file is deleted only after its upload is
   confirmed; the original download is deleted only after ALL parts are
   done. **The Facebook login session (cookies) is NEVER deleted** —
   cleanup touches video/temp files only.

## Install (Kali / Debian Linux)

```bash
./install.sh
```

This creates `.venv`, installs PySide6 + yt-dlp + requests, checks
ffmpeg, and adds a desktop launcher (`YT to FB Publisher-Faruk` in
your applications menu, command `yt-to-fb-publisher`).

Requirements: Python 3.10+, ffmpeg + ffprobe (`sudo apt-get install ffmpeg`),
about 2 GB free disk while a video is being processed (files are deleted
after upload).

## Run

```bash
./run.sh
# or: yt-to-fb-publisher
```

First run:

1. Click **Facebook Login** — log into Facebook ONCE in the built-in
   browser. The session is saved on your PC and stays logged in.
2. Click **List my Pages** and select ONE Page. The app remembers it;
   every part goes there. (5–10 Pages is a later version.)
3. **Settings** (optional): paste your Gemini API key for better
   titles/hashtags. Without a key the app falls back to the YouTube
   title + title-derived hashtags — it still works.
4. Paste a YouTube link, set the part length with the slider (the live
   part count updates), pick the 9:16 crop (Left/Center/Right), then
   press **START AUTO UPLOAD**.

If you paste the next day's link while parts are still uploading, it
queues behind the current job.

## Lightweight (built for a 3.6 GB laptop)

- CPU only while working, ~zero CPU when idle: between scheduled
  uploads the worker thread sleeps until the next slot — no polling.
- Downloads, cuts and uploads are strictly sequential, never parallel;
  the browser and the video cutter never run at the same time.
- ffmpeg is capped at 2 threads, fast preset.
- Storage stays low: roughly one video's worth of files at a time,
  then back to near zero after cleanup.

## Tests

```bash
.venv/bin/python -m pytest tests/ -q
```

Covers part-count math, Part-N titles, 1-hour schedule spacing,
cleanup rules (incl. the explicit test that the login/cookies path can
never be deleted), 9:16 ffmpeg command construction, Page-selection
memory, Gemini fallback, and a UI smoke test (offscreen launch).

## Honest limits

- **Only your own videos, or videos you have permission to repost.**
  Reposting someone else's YouTube video to Facebook risks strikes and
  can restrict or remove the Page. The app cannot check permission.
- **The Facebook upload flow is the fragile part.** It drives the
  desktop composer in the built-in browser; Facebook changes that page
  without notice. If a step fails, the part is marked failed, its file
  is kept for retry, and the app offers "Open composer in browser" so
  you can finish that part by hand. Only a real run on your laptop,
  logged into your own account, can prove the upload end-to-end.
- Facebook may occasionally ask for a re-login / checkpoint inside the
  built-in browser; the app shows it to you, it cannot bypass it.
- Gemini output is a draft used as-is (your decision: fully automatic).
- First real test should be ONE of your own videos to ONE Page.

## Windows EXE

The same code also builds as a Windows EXE for Windows 10 (Intel i3
6th gen) — the Linux app is unchanged. PyInstaller cannot
cross-compile from Linux, so the build runs on GitHub Actions:

- Workflow: `.github/workflows/build-windows-exe.yml` — run it manually
  from the Actions tab, or push a version tag (`v1.4.0`).
- It downloads ffmpeg from gyan.dev (release essentials), bundles
  `ffmpeg.exe` + `ffprobe.exe` inside the bundle's `_internal` folder,
  builds a one-folder bundle with `yt-to-fb-publisher.spec`, and
  uploads the zip as a build artifact
  (`YT-to-FB-Publisher-Faruk-v1.4.0-windows.zip`).
- On Windows: unzip, double-click `YT to FB Publisher-Faruk.exe`.
  State lives under `%APPDATA%\yt-to-fb-publisher` and work files under
  `%LOCALAPPDATA%\yt-to-fb-publisher`; the Facebook login session is
  kept there and never deleted by auto-cleanup, same as Linux.

## v1.4 — speed + LUT colour grading

- **Video speed slider (1x–5x):** steps 1, 1.5, 2, 2.5, 3, 4, 5.
  Applied at cut time (ffmpeg `setpts` + chained `atempo`). Part count
  and the 1-hour-apart schedule are unchanged.
- **Colour grading (LUT):** presets None / Vivid / Cinematic / Warm /
  Cool — real `.cube` files under `luts/` (regenerate with
  `python3 luts/generate_luts.py`) — plus "Choose .cube file…" for a
  custom LUT. Applied at cut time with ffmpeg `lut3d` (and to the part
  thumbnails too). Selecting a LUT grades the preview thumbnail live,
  so the owner sees the look before cutting.

## Files

| File | What it is |
|---|---|
| `main.py` | Entry point |
| `ui.py` | Main window (Design 6) + browser/report/settings dialogs |
| `worker.py` | Job engine: download → cut → schedule → upload → cleanup |
| `uploader.py` | Built-in Facebook browser (Qt WebEngine, persistent login) |
| `downloader.py` | yt-dlp download (1080p MP4 + thumbnail) |
| `gemini_client.py` | Gemini metadata (BYOK) + no-key fallback |
| `ffmpeg_cmd.py` | 9:16 cut + thumbnail command construction |
| `parts.py` | Part-count math + 1-hour scheduling |
| `titles.py` | Part-N titles, descriptions, hashtags |
| `cleanup.py` | Auto-cleanup rules (login NEVER deleted) |
| `state.py` | Persistent state (Page choice, queue, report) |
| `player.py` | In-app clip player (Play button per part) |
| `config.py` | Paths, defaults, limits |
| `tests/` | pytest suite |
| `install.sh` / `run.sh` | Install / run |
