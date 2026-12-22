"""Where everything lives on disk. Every function returns a folder that exists."""

import os
import sys
from pathlib import Path


def _made(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _from_env(name: str) -> Path | None:
    value = os.environ.get(name, "").strip()
    return Path(value).expanduser().absolute() if value else None


def home() -> Path:
    """The folder the person sees and drops files into."""
    return _made(_from_env("MRPOSTMAN_HOME") or Path.home() / "Mr Postman")


def data() -> Path:
    """The program's own folder: database and things it can make again."""
    default = "Library/Application Support/MrPostman" if sys.platform == "darwin" else ".local/share/MrPostman"
    return _made(_from_env("MRPOSTMAN_DATA") or Path.home() / default)


def clips_dir() -> Path:
    return _made(home() / "Clips")


def songs_dir() -> Path:
    return _made(home() / "Songs")


def videos_dir() -> Path:
    return _made(home() / "Videos")


def cache_dir() -> Path:
    return _made(data() / "cache")


def thumbs_dir() -> Path:
    return _made(data() / "thumbs")


def db_path() -> Path:
    return data() / "postman.db"
