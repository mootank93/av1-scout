# AV1 Scout

Scan your media library, see exactly which videos aren't AV1 yet, and send them to HandBrake in
size-limited batches, all from one window. Built for Linux (developed on Nobara/KDE).

![Main window](docs/main.png)

## Features

- **Fast codec scan.** Walks a folder or drive and reads each video's codec with `ffprobe`
  (headers only, nothing is decoded). Results are cached in SQLite, so rescans only touch new or changed files.
- **Folder stats at a glance.** Size, file count, video count, last modified, AV1 percentage and a codec
  breakdown for every folder, sortable by any column, with drill-down to individual files.
- **"To convert" column.** Shows how many bytes of non-AV1 video are left in each folder.
- **Batch planning.** Tick folders or files, pick a batch size (100 GB to 10 TB, or custom) and watch the meter.
  It turns red with a warning when you go over.
- **HandBrake queue.** Pick a preset (your own GUI presets are detected automatically), a container and a
  destination, then let the queue encode one file at a time with live progress and ETA.
- **Easy destinations.** One click creates a `done` folder on any writable drive (NAS mounts included) or in
  your Video folder.
- **Search and filters.** Find folders by name at any depth, show only folders that still need converting,
  hide dot-folders such as `.Trash-1000`.

| Add to queue | Queue window |
|---|---|
| ![Add dialog](docs/add-dialog.png) | ![Queue](docs/queue.png) |

*Screenshots use a generated demo library with placeholder files.*

## Requirements

- Python 3.10+
- `ffmpeg` (for `ffprobe`)
- `HandBrakeCLI`
- PySide6 (Qt for Python) for the GUI

## Install

### Fedora / Nobara (RPM, recommended)

Download the `.rpm` from the [Releases](https://github.com/mootank93/av1-scout/releases) page and install it:

```bash
sudo dnf install ./av1-scout-*.noarch.rpm
```

dnf pulls in PySide6, ffprobe and HandBrakeCLI if they're missing, and **AV1 Scout** appears in your
application menu under *AudioVideo*. Remove it with `sudo dnf remove av1-scout`.

To build the RPM yourself from a checkout (needs `sudo dnf install rpm-build`):

```bash
./packaging/build-rpm.sh      # result: ~/rpmbuild/RPMS/noarch/av1-scout-*.noarch.rpm
```

### Any distro (no root)

```bash
git clone https://github.com/mootank93/av1-scout.git
cd av1-scout
./install.sh            # or: ./install.sh --venv   if PySide6 isn't installed system-wide
```

This copies the app to `~/.local/share/av1-scout`, adds `av1-scout-gui` and `av1-scout` launchers to
`~/.local/bin`, and creates a menu entry with an icon. Remove it with `./uninstall.sh`
(add `--purge` to also delete your settings and the scan cache).

You still need `ffmpeg` and `HandBrakeCLI` from your package manager
(on stock Fedora they come from RPM Fusion; Nobara includes them).

### Run from source

```bash
python3 -m av1_scout.gui          # needs PySide6
python3 -m av1_scout /path        # command-line scan, no Qt needed
```

## Using it

1. Choose a folder or drive and press **Scan**. The first scan of a big library takes a while,
   and later scans are quick thanks to the cache. `probes` sets how many files are read in parallel.
2. Sort by **To convert** to find the biggest savings. Expand folders to see individual files.
3. Pick a **Batch size**, then tick the folders or files you want. Ticking a folder covers everything inside it
   and nothing is double counted. Only non-AV1 video counts toward the batch.
4. Press **Add checked to HandBrake queue…**, choose preset, container and destination, and confirm.
5. In the queue window press **Start queue**. You can stop after the current file, cancel the current file,
   retry failures, or remove items.
   If HandBrake freezes (no output, no CPU use and no file growth for 5 minutes) Scout kills that job, marks it
   failed and moves on. Every file's full HandBrake log is saved in `~/.local/share/av1-scout/logs/`.

Command-line scan (no Qt needed):

```bash
python3 -m av1_scout /path/to/library --depth 2
python3 -m av1_scout /path/to/library --files
```

## Safety

- Your original files are never modified, moved or deleted, and nothing is ever overwritten.
- Each file encodes to `name.ext.part` and is renamed only after HandBrake exits cleanly.
- If the output already exists the job is skipped, and an output can never land on a source file.
- Encodes run one at a time. Closing the app mid-encode asks first and cleans up the partial file.

## How the numbers work

- **Size / Files / Videos** include everything in subfolders. **Modified** is the newest change anywhere inside.
- **To convert** is the combined size of videos that aren't AV1. Unreadable files and files with no video stream
  are left out, and the cache never stores unreadable results, so they are retried on the next scan.
- Cache location: `~/.cache/av1-scout/cache.db` (delete it any time to force a full rescan).

## Limitations

- The queue isn't saved if you quit the app.
- Output containers are MKV or MP4 (this overrides the container in your preset).
- No "replace the original" option yet.
- Only tested on Linux.

## Development

```bash
pip install pytest
pytest
```

## License

MIT, see [LICENSE](LICENSE).
