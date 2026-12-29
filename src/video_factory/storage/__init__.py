"""UTF-8 configuration and atomic local checkpoints."""

import hashlib
import json
import os
import uuid
from contextlib import contextmanager
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit


def read(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception as exc:
        raise ValueError(f"Cannot read {path}") from exc


def write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(uuid.uuid4().hex + ".tmp")
    tmp.write_text(
        json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf8"
    )
    tmp.replace(path)


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def vision_endpoint(value):
    try:
        url = urlsplit(value)
        host = url.hostname
        if (
            url.scheme == "http"
            and url.username is None
            and url.path in ("", "/")
            and not url.query
            and not url.fragment
            and url.port != 0
            and "%" not in url.netloc
            and (host == "localhost" or ip_address(host).is_loopback)
        ):
            address = f"[{host}]" if ":" in host else host
            port = f":{url.port}" if url.port else ""
            if url.netloc.lower() == address + port:
                return f"http://{address}{port}"
    except (ValueError, AttributeError, TypeError):
        pass
    raise ValueError("Expected HTTP loopback vision_endpoint")


def environment():
    path = Path(os.getenv("VIDEO_FACTORY_CONFIG", "factory.local.json")).resolve()
    config = (
        read(path) if path.is_file() or "VIDEO_FACTORY_CONFIG" in os.environ else {}
    )
    if not isinstance(config, dict):
        raise ValueError("Expected a JSON environment object")
    if not isinstance(config.get("installed", []), list) or not all(
        isinstance(v, str) for v in config.get("installed", [])
    ):
        raise ValueError("installed must be an array of model names")
    if "endpoint" in config:
        from urllib.parse import urlparse

        url = urlparse(config["endpoint"])
        if url.scheme not in ("http", "https") or not url.hostname:
            raise ValueError("Expected HTTP(S) MCP endpoint")
    if "vision_endpoint" in config:
        config["vision_endpoint"] = vision_endpoint(config["vision_endpoint"])
    if not isinstance(config.get("check_identity", False), bool):
        raise ValueError("Expected a boolean check_identity")
    if "vision_model" in config and (
        not isinstance(config["vision_model"], str)
        or not config["vision_model"].strip()
    ):
        raise ValueError("Expected a nonempty vision_model string")
    for key, minimum in (("speech_reserve_mib", 0), ("speech_batch_size", 1)):
        if key in config and (type(config[key]) is not int or config[key] < minimum):
            raise ValueError(f"Expected integer {key} >= {minimum}")
    paths = {
        "outputs",
        "runs",
        "lock",
        "wan",
        "python",
        "weights",
        "speech_model",
        "segment_model",
        "speech_packages",
        "voice_home",
        "voice_python",
        "font",
        "ripple_calibration",
    }
    unknown = (
        set(config)
        - paths
        - {
            "endpoint",
            "installed",
            "revision",
            "overrides",
            "writer_model",
            "vision_model",
            "speech_reserve_mib",
            "speech_batch_size",
            "vision_endpoint",
            "check_identity",
        }
    )
    if unknown:
        raise ValueError(f"Unknown environment settings {unknown}")
    config.setdefault("runs", "runs")
    for key in paths & config.keys():
        if not isinstance(config[key], str) or not config[key].strip():
            raise ValueError(f"Expected a path for {key}")
        config[key] = (path.parent / config[key]).resolve()
    return config


PACKAGE = Path(__file__).resolve().parents[1]
DATA = PACKAGE if (PACKAGE / "schemas").exists() else PACKAGE.parents[1]


@contextmanager
def exclusive(path):
    """Hold a lock file, so that two processes never do the same work."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as f:
        f.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
