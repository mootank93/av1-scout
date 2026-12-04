import argparse
import os
import shutil
import sys
import time

from .scanner import human_size, pretty_codec, scan


def main() -> int:
    ap = argparse.ArgumentParser(prog="av1-scout", description="Scan folders for video codecs.")
    ap.add_argument("root", help="folder or drive to scan")
    ap.add_argument("--depth", type=int, default=1,
                    help="folder levels below ROOT to list (default 1 = immediate subfolders)")
    ap.add_argument("--workers", type=int, default=16, help="parallel ffprobe jobs (default 16)")
    ap.add_argument("--no-cache", action="store_true", help="ignore and skip the probe cache")
    ap.add_argument("--files", action="store_true", help="also list every video file with its codec")
    args = ap.parse_args()

    if not shutil.which("ffprobe"):
        print("ffprobe not found. Install ffmpeg first.", file=sys.stderr)
        return 1
    if not os.path.isdir(args.root):
        print(f"Not a folder: {args.root}", file=sys.stderr)
        return 1

    def progress(done: int, total: int) -> None:
        if total and (done % 25 == 0 or done == total):
            print(f"\rProbing new/changed files: {done}/{total}", end="", file=sys.stderr, flush=True)
            if done == total:
                print(file=sys.stderr)

    res = scan(args.root, args.workers, not args.no_cache, progress)
    root_depth = res.root.count(os.sep)
    rows = [f for p, f in res.folders.items()
            if p != res.root and p.count(os.sep) - root_depth <= args.depth]
    rows.sort(key=lambda f: f.size, reverse=True)

    def line(size, files, media, mod, name, codecs):
        return f"{size:>10}  {files:>7}  {media:>6}  {mod:>16}  {name}  [{codecs or '-'}]"

    fmt_time = lambda t: time.strftime("%Y-%m-%d %H:%M", time.localtime(t))
    print(f"{'SIZE':>10}  {'FILES':>7}  {'VIDEOS':>6}  {'MODIFIED':>16}  FOLDER  [CODECS]")
    tot = res.folders[res.root]
    print(line(human_size(tot.size), tot.files, tot.media, fmt_time(tot.modified),
               ". (total)", tot.codec_summary()))
    for f in rows:
        print(line(human_size(f.size), f.files, f.media, fmt_time(f.modified),
                   os.path.relpath(f.path, res.root), f.codec_summary()))

    if args.files:
        print()
        for m in sorted(res.media, key=lambda m: m.size, reverse=True):
            print(f"{human_size(m.size):>10}  {pretty_codec(m.codec):<10} {m.width}x{m.height}  "
                  f"{os.path.relpath(m.path, res.root)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
