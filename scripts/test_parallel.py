"""Run the tests in parallel pytest processes. Slow files are split by test."""

import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SLOW = ("revisions", "episode", "continuity_gate", "semantic", "visual")


def targets():
    quick = []
    for path in sorted(Path("tests").glob("test_*.py")):
        text = path.read_text("utf8")
        # Tests inside classes cannot be listed this way, so such a file stays whole.
        if path.stem.removeprefix("test_") in SLOW and not re.search(
            "^class ", text, re.M
        ):
            for name in re.findall(r"^def (test_\w+)", text, re.M):
                yield f"{path}::{name}"
        else:
            quick.append(str(path))
    yield from quick


def run(path):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        done = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
            + ["--basetemp", str(Path(tmp) / "t"), path],
            capture_output=True,
            text=True,
            encoding="utf8",
            errors="replace",
        )
    return path, done


def collected():
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q"],
        capture_output=True,
        text=True,
    )
    return int(re.search(r"(\d+) tests? collected", done.stdout)[1])


if __name__ == "__main__":
    failed = False
    passed = 0
    with ThreadPoolExecutor(min(12, max(2, (os.cpu_count() or 4) // 2))) as pool:
        total = pool.submit(collected)
        for target, done in pool.map(run, targets()):
            summary = (done.stdout.strip().splitlines() or ["no output"])[-1]
            passed += int((re.search(r"(\d+) passed", summary) or [0, 0])[1])
            print(Path(target).name, summary)
            if done.returncode:
                failed = True
                print(done.stdout[-6000:], done.stderr[-2000:])
    print(f"{passed} of {total.result()} tests passed")
    sys.exit(failed or passed != total.result())
