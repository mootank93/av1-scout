"""HandBrakeCLI helpers: find it, list presets, build commands, parse progress. No Qt in here."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

CONTAINERS = {"MKV": ("av_mkv", ".mkv"), "MP4": ("av_mp4", ".mp4")}
PROGRESS = re.compile(r"Encoding: task \d+ of \d+, (\d+(?:\.\d+)?) %"
                      r"(?: \([\d.]+ fps, avg ([\d.]+) fps, ETA (\d+)h(\d+)m(\d+)s\))?")


@dataclass(frozen=True)
class Preset:
    name: str
    group: str
    source: Optional[str] = None      # presets.json to import first (custom presets only)

    @property
    def label(self) -> str:
        return f"{self.group} / {self.name}"


def find_cli() -> Optional[str]:
    return shutil.which("HandBrakeCLI")


def gui_presets_files() -> list[str]:
    """Where the HandBrake GUI keeps your own presets (Flatpak first, then native)."""
    home = Path.home()
    paths = [home / ".var/app/fr.handbrake.ghb/config/ghb/presets.json",
             home / ".config/ghb/presets.json"]
    return [str(p) for p in paths if p.is_file()]


def custom_presets(path: str) -> list[Preset]:
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return []
    out: list[Preset] = []

    def walk(entries: list) -> None:
        for e in entries:
            if e.get("Folder"):
                walk(e.get("ChildrenArray", []))
            elif e.get("Type", 1) == 1 and e.get("PresetName"):     # Type 0 = built in
                out.append(Preset(e["PresetName"], "My presets", path))

    walk(data.get("PresetList", []))
    return out


def builtin_presets(cli: str) -> list[Preset]:
    try:
        r = subprocess.run([cli, "--preset-list"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return []
    out: list[Preset] = []
    group = ""
    for line in (r.stdout + "\n" + r.stderr).splitlines():
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0 and line.rstrip().endswith("/"):
            group = line.strip().rstrip("/")
        elif indent == 4 and group:
            out.append(Preset(line.strip(), group))
    return out


def all_presets(cli: str, extra_files: list[str] | None = None) -> list[Preset]:
    """Your own presets first, then HandBrake's built-in ones."""
    out: list[Preset] = []
    seen: set[str] = set()
    for f in list(extra_files or []) + gui_presets_files():
        for p in custom_presets(f):
            if p.name not in seen:
                seen.add(p.name)
                out.append(p)
    return out + builtin_presets(cli)


def build_command(cli: str, src: str, dst: str, preset: str, container: str,
                  presets_file: Optional[str] = None) -> list[str]:
    cmd = [cli]
    if presets_file:
        cmd += ["--preset-import-file", presets_file]
    return cmd + ["-i", src, "-o", dst, "-Z", preset, "-f", CONTAINERS[container][0]]


def parse_progress(text: str) -> Optional[tuple[float, Optional[float], Optional[int]]]:
    """Latest (percent, average fps, eta seconds) found in a chunk of HandBrakeCLI output."""
    hits = PROGRESS.findall(text)
    if not hits:
        return None
    pct, fps, h, m, s = hits[-1]
    return float(pct), (float(fps) if fps else None), (int(h) * 3600 + int(m) * 60 + int(s) if h else None)


def output_path(src: str, scan_root: str, dest_root: str, container: str, keep_structure: bool = True) -> str:
    stem = os.path.splitext(os.path.basename(src))[0]
    rel_dir = os.path.relpath(os.path.dirname(src), scan_root) if keep_structure else "."
    return os.path.normpath(os.path.join(dest_root, rel_dir, stem + CONTAINERS[container][1]))


def unique_output(path: str, taken: set[str]) -> str:
    """Never hand out the same output twice (or a path that is another job's source)."""
    base, ext = os.path.splitext(path)
    n, cand = 2, path
    while cand in taken:
        cand = f"{base} ({n}){ext}"
        n += 1
    taken.add(cand)
    return cand


# ---- stall detection ---------------------------------------------------------
STALL_TIMEOUT = 300        # seconds of total silence before a HandBrake job is declared frozen
POLL_SECONDS = 5
MIN_CPU_TICKS = 10         # CPU use per poll (1/100 s ticks) that still counts as "working"
KEEP_LOGS = 60


def parse_cpu_ticks(stat_text: str) -> Optional[int]:
    """utime + stime (in clock ticks, all threads) from the text of /proc/<pid>/stat."""
    try:
        rest = stat_text.rsplit(")", 1)[1].split()    # the command name can contain spaces
        return int(rest[11]) + int(rest[12])
    except (IndexError, ValueError):
        return None


def read_cpu_ticks(pid: int) -> Optional[int]:
    try:
        return parse_cpu_ticks(Path(f"/proc/{pid}/stat").read_text())
    except OSError:
        return None


class StallDetector:
    """A job is stalled when, for `timeout` seconds, it printed nothing, used (almost) no CPU
    and its output file did not grow. A healthy encode does at least one of those constantly."""

    def __init__(self, now: float, timeout: float = STALL_TIMEOUT):
        self.timeout = timeout
        self.last_active = now
        self.ticks: Optional[int] = None
        self.size: Optional[int] = None

    def poll(self, now: float, output: bool = False, ticks: Optional[int] = None,
             size: Optional[int] = None) -> bool:
        active = output
        if ticks is not None:
            if self.ticks is not None and ticks - self.ticks >= MIN_CPU_TICKS:
                active = True
            self.ticks = ticks
        if size is not None:
            if self.size is not None and size != self.size:
                active = True
            self.size = size
        if active:
            self.last_active = now
        return now - self.last_active >= self.timeout


# ---- per-job log files ---------------------------------------------------------
def log_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    return Path(base) / "av1-scout" / "logs"


def new_log_path(src: str) -> Path:
    d = log_dir()
    d.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^\w.-]+", "_", os.path.splitext(os.path.basename(src))[0])[:80]
    return d / f"{time.strftime('%Y%m%d-%H%M%S')}-{stem}.log"


def prune_logs(keep: int = KEEP_LOGS) -> None:
    try:
        logs = sorted(log_dir().glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in logs[keep:]:
            old.unlink(missing_ok=True)
    except OSError:
        pass
