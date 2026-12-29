"""Conservative tracked-file check. Review the diff and history separately."""

import re
import subprocess
from pathlib import Path

files = subprocess.check_output(["git", "ls-files", "-z"]).decode().split("\0")
for name in filter(None, files):
    p = Path(name)
    if p.suffix not in {
        ".py",
        ".toml",
        ".md",
        ".json",
        ".yml",
        ".rs",
        ".js",
        ".css",
    } and name not in {
        ".gitignore",
        "ui/Cargo.lock",
    }:
        raise SystemExit(f"Review unrecognized file {name}")
    if p.stat().st_size > 250000:
        raise SystemExit(f"Review large file {name}")
    content = p.read_text(encoding="utf8")
    if re.search(
        r"(?i)(?:(?<![a-z])[a-z]:[\\/](?!/)|/(?:Users|home)/|BEGIN [A-Z ]*PRIVATE KEY|ghp_[a-z0-9]{30,}|sk-[a-z0-9]{30,})",
        content,
    ):
        raise SystemExit(f"Review path or secret in {name}")
print("Tracked text scan passed")
