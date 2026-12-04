"""Scan a folder tree, detect each video's codec with ffprobe, aggregate per-folder stats.

Probe results are cached in SQLite keyed by (path, size, mtime), so rescans only
touch new or changed files.
"""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

VIDEO_EXTS = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".wmv", ".ts", ".m2ts",
              ".webm", ".mpg", ".mpeg", ".flv", ".vob", ".ogv"}

# Codecs that never count as "still to convert".
NON_CONVERTIBLE = {"av1", "error", "no-video", "unknown"}

PRETTY = {"av1": "AV1", "hevc": "HEVC", "h264": "H.264", "vp9": "VP9",
          "mpeg4": "MPEG-4", "mpeg2video": "MPEG-2", "vc1": "VC-1",
          "no-video": "no video", "error": "unreadable", "unknown": "not probed"}


def pretty_codec(codec: str) -> str:
    return PRETTY.get(codec, codec.upper())


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def cache_path() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    d = base / "av1-scout"
    d.mkdir(parents=True, exist_ok=True)
    return d / "cache.db"


@dataclass
class MediaFile:
    path: str
    size: int
    mtime_ns: int
    codec: str = "unknown"
    width: int = 0
    height: int = 0
    duration: float = 0.0


@dataclass
class FolderStats:
    path: str
    modified: float = 0.0          # newest change in the folder or anything inside it
    size: int = 0                  # bytes, all files, including subfolders
    files: int = 0                 # all files, including subfolders
    media: int = 0                 # video files, including subfolders
    non_av1_size: int = 0          # bytes of video that is not AV1 yet
    codecs: Counter = field(default_factory=Counter)

    def merge(self, other: "FolderStats") -> None:
        self.size += other.size
        self.files += other.files
        self.media += other.media
        self.non_av1_size += other.non_av1_size
        self.modified = max(self.modified, other.modified)
        self.codecs.update(other.codecs)

    def codec_summary(self) -> str:
        return ", ".join(f"{n} {pretty_codec(c)}" for c, n in self.codecs.most_common())


@dataclass
class ScanResult:
    root: str
    folders: dict[str, FolderStats]
    media: list[MediaFile]


class Cache:
    def __init__(self, path: Optional[Path] = None):
        self.db = sqlite3.connect(path or cache_path())
        self.db.execute("CREATE TABLE IF NOT EXISTS media (path TEXT PRIMARY KEY, size INTEGER, "
                        "mtime_ns INTEGER, codec TEXT, width INTEGER, height INTEGER, duration REAL)")

    def fill(self, f: MediaFile) -> bool:
        row = self.db.execute("SELECT codec, width, height, duration FROM media "
                              "WHERE path=? AND size=? AND mtime_ns=?",
                              (f.path, f.size, f.mtime_ns)).fetchone()
        if row:
            f.codec, f.width, f.height, f.duration = row
        return row is not None

    def store(self, files: list[MediaFile]) -> None:
        self.db.executemany("INSERT OR REPLACE INTO media VALUES (?,?,?,?,?,?,?)",
                            [(f.path, f.size, f.mtime_ns, f.codec, f.width, f.height, f.duration)
                             for f in files if f.codec not in ("error", "unknown")])
        self.db.commit()

    def close(self) -> None:
        self.db.close()


def probe(path: str, timeout: int = 60) -> tuple[str, int, int, float]:
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0",
           "-show_entries", "stream=codec_name,width,height:format=duration",
           "-of", "json", path]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=timeout, check=True).stdout
        data = json.loads(out)
        s = (data.get("streams") or [{}])[0]
        return ((s.get("codec_name") or "no-video").lower(), int(s.get("width") or 0),
                int(s.get("height") or 0), float(data.get("format", {}).get("duration") or 0))
    except (subprocess.SubprocessError, ValueError, OSError):
        return "error", 0, 0, 0.0


def scan(root: str, workers: int = 16, use_cache: bool = True,
         progress: Optional[Callable[[int, int], None]] = None,
         cancel: Optional[Callable[[], bool]] = None) -> ScanResult:
    """progress(done, total) is called with (0, total) once probing starts.
    If cancel() returns True, probing stops and finished results are kept in the cache."""
    root = os.path.abspath(root)
    folders: dict[str, FolderStats] = {}
    media: list[MediaFile] = []

    for dirpath, _dirs, filenames in os.walk(root):
        st = folders.setdefault(dirpath, FolderStats(dirpath))
        try:
            st.modified = os.stat(dirpath).st_mtime
        except OSError:
            pass
        for fn in filenames:
            fp = os.path.join(dirpath, fn)
            try:
                s = os.lstat(fp)
            except OSError:
                continue
            if not stat.S_ISREG(s.st_mode):
                continue
            st.size += s.st_size
            st.files += 1
            st.modified = max(st.modified, s.st_mtime)
            if os.path.splitext(fn)[1].lower() in VIDEO_EXTS:
                media.append(MediaFile(fp, s.st_size, s.st_mtime_ns))

    cache = Cache() if use_cache else None
    todo = [f for f in media if not (cache and cache.fill(f))]
    if progress:
        progress(0, len(todo))
    if todo:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(probe, f.path): f for f in todo}
            for i, fut in enumerate(as_completed(futures), 1):
                f = futures[fut]
                f.codec, f.width, f.height, f.duration = fut.result()
                if progress:
                    progress(i, len(todo))
                if cancel and cancel():
                    for other in futures:
                        other.cancel()
                    break
        if cache:
            cache.store(todo)
    if cache:
        cache.close()

    for f in media:
        st = folders[os.path.dirname(f.path)]
        st.media += 1
        st.codecs[f.codec] += 1
        if f.codec not in NON_CONVERTIBLE:
            st.non_av1_size += f.size

    # Roll each folder's totals up into its parent, deepest folders first.
    for p in sorted(folders, key=lambda x: x.count(os.sep), reverse=True):
        if p != root and os.path.dirname(p) in folders:
            folders[os.path.dirname(p)].merge(folders[p])

    return ScanResult(root, folders, media)
