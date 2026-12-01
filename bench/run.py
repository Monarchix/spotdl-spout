"""
Time one spotdl run the way Spout starts it.

    python bench/run.py <venv-dir> <label> <link> [extra spotdl args...]

Writes bench/out/<label>.log (every output line with its arrival time) and
downloads into bench/out/<label>/ (delete it afterwards).
"""

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
# Optional: BENCH_PROXY=http://host:port, BENCH_FFMPEG=path to ffmpeg
PROXY = os.environ.get("BENCH_PROXY", "")
FFMPEG = os.environ.get("BENCH_FFMPEG", "ffmpeg")


def main() -> None:
    venv, label, link, *extra = sys.argv[1:]
    out = HERE / "bench" / "out" / label
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    env = dict(os.environ)
    if PROXY:
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = PROXY
    env.update(
        PYTHONIOENCODING="utf-8",
        PYTHONUTF8="1",
        PYTHONUNBUFFERED="1",
        COLUMNS="1000",
        NO_COLOR="1",
    )
    links = link.split(",")
    cmd = [
        str(HERE / venv / "Scripts" / "spotdl.exe"),
        "download",
        *links,
        "--format",
        "mp3",
        "--threads",
        "16",
        "--simple-tui",
        "--print-errors",
        "--ffmpeg",
        FFMPEG,
        *(["--proxy", PROXY] if PROXY else []),
        *extra,
    ]
    start = time.perf_counter()
    marks = {}
    with (
        subprocess.Popen(
            cmd,
            cwd=out,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
        ) as proc,
        open(out.parent / f"{label}.log", "w", encoding="utf-8") as log,
    ):
        assert proc.stdout
        for line in proc.stdout:
            line = line.strip()
            now = time.perf_counter() - start
            log.write(f"{now:7.2f}  {line}\n")
            for key in ("Processing query", "Found ", ": Downloading", ": Done"):
                if key in line and key not in marks:
                    marks[key] = now
        code = proc.wait()
    total = time.perf_counter() - start
    files = [p.name for p in out.iterdir()]
    print(
        f"{label}: total {total:.1f}s exit {code} files {len(files)} | "
        + " | ".join(f"first '{k.strip(': ')}' {v:.1f}s" for k, v in marks.items())
    )


if __name__ == "__main__":
    main()
