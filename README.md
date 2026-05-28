# iCloud Photo Downloader

A Python toolkit to download your full iCloud photo/video library locally with resume support, verification, and optional deletion from iCloud.

![Live dashboard preview](docs/images/dashboard-preview.png)

## What is included

- `icloud_downloader.py`: Main downloader with resume-safe SQLite state.
- `report.py`: Generates a static HTML report from the SQLite DB.
- `dashboard.py`: Runs a local web app that regenerates report data live and auto-refreshes every 60 seconds.
- `reset_failed.py`: Utility to reset failed/stuck items back to pending.
- `requirements.txt`: Python dependencies.

## Release artifacts

The GitHub release workflow builds and publishes:

- `icloud-downloader.exe`
- `icloud-dashboard.exe`

## Features

- Downloads photos/videos in original quality
- Preserves embedded metadata (EXIF/IPTC/XMP kept as-is in original files)
- Organizes output by shooting date: `YYYY/YYYY-MM/YYYY-MM-DD/filename`
- Resume support via SQLite (`icloud_download_state.db`)
- SHA-256 checksum generation and verification flow
- Optional deletion from iCloud after local verification
- Handles 2FA / 2SA login flows
- HEIC/HEIF support (when `pillow-heif` is installed)
- Live terminal progress display per worker

## Requirements

- Windows/macOS/Linux
- Python 3.10+ (3.12 recommended)
- Apple ID with iCloud Photos enabled

Install dependencies:

```bash
pip install -r requirements.txt
```

## Quick start

### 1) Download everything

```bash
python icloud_downloader.py --apple-id you@example.com --output C:\DownloadFromICloud
```

### 2) Delete from iCloud after successful local verify (opt-in)

```bash
python icloud_downloader.py --apple-id you@example.com --output C:\DownloadFromICloud --delete-from-icloud
```

### 3) Dry run

```bash
python icloud_downloader.py --apple-id you@example.com --output C:\DownloadFromICloud --dry-run
```

## Important downloader options

- `--workers`: Parallel download threads (default `2`; recommended max around `4`)
- `--batch-size`: iCloud enumeration batch size (default `50`)
- `--max-retries`: Per-file download retries (default `3`)
- `--cookie-dir`: Session cookie directory (default `<output>/.icloud_session`)
- `--password`: Optional; if omitted, prompt is shown securely
- `--delete-from-icloud`: Delete from iCloud after verify (default is to keep files in iCloud)

Example:

```bash
python icloud_downloader.py \
  --apple-id you@example.com \
  --output C:\DownloadFromICloud \
  --workers 4 \
  --batch-size 50 \
  --max-retries 3
```

## Generate static report

```bash
python report.py --db C:\DownloadFromICloud\icloud_download_state.db
```

Optional output path:

```bash
python report.py --db C:\DownloadFromICloud\icloud_download_state.db --output C:\DownloadFromICloud\report.html
```

## Run live dashboard (auto-refresh every 60s)

```bash
python dashboard.py --db C:\DownloadFromICloud\icloud_download_state.db
```

Custom port:

```bash
python dashboard.py --db C:\DownloadFromICloud\icloud_download_state.db --port 9090
```

The dashboard serves locally and refreshes data automatically every 60 seconds.

## SQLite statuses

The downloader tracks each asset in `photos.status`:

- `pending`: queued/not processed yet
- `downloading`: currently being downloaded
- `downloaded`: download completed, pending verify
- `verified`: checksum/verify completed locally
- `deleted`: deleted from iCloud after verify
- `failed`: failed in current state

### Why files are "skipped"

A file is counted as skipped when it is already done from a previous run (`verified` or `deleted`) or when max retries were already exhausted for a failed item. This is expected behavior for resume-safe operation.

## Reset failed/stuck records

Use this when you want to retry failed items:

```bash
python reset_failed.py
```

## Output structure

Local files are stored under:

```text
<output>/YYYY/YYYY-MM/YYYY-MM-DD/<filename>
```

Logs are written to:

```text
<output>/logs/icloud_download_YYYYMMDD_HHMMSS.log
```

State DB is:

```text
<output>/icloud_download_state.db
```

## Troubleshooting

### HTTP 410 Gone

Signed iCloud URLs can expire. Keep `--batch-size` small (default `50`) so downloads happen soon after enumeration.

### No progress or many immediate failures

- Re-run with fewer workers (`--workers 2` or `4`)
- Check latest log file under `<output>/logs`
- Confirm session cookies in `<output>/.icloud_session`

### HEIC verification issues

Make sure `pillow-heif` is installed (already in `requirements.txt`).

## Security notes

- Avoid hardcoding passwords in shell history; prefer prompt mode.
- Session cookies are stored locally in the cookie directory.

## Disclaimer

Use at your own risk. Deleting from iCloud is irreversible from this script's perspective. By default the script keeps files in iCloud; only enable deletion with `--delete-from-icloud` after validating your local copies.
