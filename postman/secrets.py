"""Where keys and logins live.

On a Mac: the Keychain, under "Mr Postman". Anywhere else, or when the Keychain says no: a file in
data() that only this user can read. Values are never logged and never put in an error message.

Setting MRPOSTMAN_DATA (tests, a second copy) also means "leave the real Keychain alone".

Names used by the app: pixabay, zernio, youtube_client, youtube_token, facebook.
"""

import json
import os
import sys
import threading

SERVICE = "Mr Postman"
FILE = "secrets.json"

_lock = threading.RLock()


def get(name: str) -> str | None:
    with _lock:
        # The file is only used when the Keychain refused, so anything in it is the newer value.
        value = _read().get(name)
        if value is None:
            value = _keychain("get", name)
        return value or None


def set(name: str, value: str) -> None:
    value = (value or "").strip()
    if not value:
        return delete(name)
    with _lock:
        saved = _keychain("set", name, value) is True
        stored = _read()
        if saved and name not in stored:
            return
        if saved:
            stored.pop(name)
        else:
            stored[name] = value
        _write(stored)


def delete(name: str) -> None:
    with _lock:
        _keychain("delete", name)
        stored = _read()
        if stored.pop(name, None) is not None:
            _write(stored)


def get_json(name: str) -> dict:
    """A saved bundle (a login is several values). {} when there is none."""
    try:
        value = json.loads(get(name) or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def set_json(name: str, value: dict) -> None:
    set(name, json.dumps(value))


def _keychain(action: str, name: str, value: str = ""):
    if sys.platform != "darwin" or os.environ.get("MRPOSTMAN_DATA"):
        return None
    try:
        import keyring

        if action == "get":
            return keyring.get_password(SERVICE, name)
        if action == "set":
            keyring.set_password(SERVICE, name, value)
            return True
        keyring.delete_password(SERVICE, name)
        return True
    except Exception:  # locked, denied, or nothing saved: the file takes over
        return None


def _path():
    from . import paths

    return paths.data() / FILE


def _read() -> dict:
    try:
        stored = json.loads(_path().read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return stored if isinstance(stored, dict) else {}


def _write(stored: dict) -> None:
    path = _path()
    if not stored:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    # Written beside the old one and swapped in, so a crash never leaves half a file.
    temp = path.with_name(f".{FILE}.{os.getpid()}")
    temp.unlink(missing_ok=True)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(stored, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)
