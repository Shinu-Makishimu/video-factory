"""Run the test files in parallel pytest processes. Heaviest files start first."""

import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def run(path):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        done = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
            + ["--basetemp", str(Path(tmp) / "t"), str(path)],
            capture_output=True,
            text=True,
            encoding="utf8",
            errors="replace",
        )
    return path, done


if __name__ == "__main__":
    files = sorted(Path("tests").glob("test_*.py"), key=lambda p: -p.stat().st_size)
    failed = False
    with ThreadPoolExecutor(6) as pool:
        for path, done in pool.map(run, files):
            print(path.name, (done.stdout.strip().splitlines() or ["no output"])[-1])
            if done.returncode:
                failed = True
                print(done.stdout[-6000:], done.stderr[-2000:])
    sys.exit(failed)
