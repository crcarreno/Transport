import json
import os
from pathlib import Path

VERSION_FILE = Path(__file__).resolve().parent.parent / "version.json"


def get_version_info():
    info = {"version": "0.0.0", "build": 0, "date": None}
    try:
        info.update(json.loads(VERSION_FILE.read_text(encoding="utf-8")))
    except Exception:
        pass
    if os.getenv("APP_VERSION"):
        info["version"] = os.getenv("APP_VERSION")
    if os.getenv("APP_BUILD"):
        info["build"] = os.getenv("APP_BUILD")
    return info
