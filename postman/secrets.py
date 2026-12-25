"""Where keys and logins live.

On a Mac: the Keychain, all in one entry under "Mr Postman". After an update macOS may ask for the Mac's password once
for every entry, and one question is enough. Anywhere else, or when the Keychain says no: a file in data() that only
this user can read. Values are never logged and never put in an error message.

Setting MRPOSTMAN_DATA (tests, a second copy) also means "leave the real Keychain alone".

Names used by the app: pixabay, zernio, youtube_client, youtube_token, facebook.
"""

import json
import os
import sys
import threading

SERVICE, ENTRY = "Mr Postman", "keys"
FILE = "secrets.json"
REFUSED = "Your Mac did not let me read your keys. Press Check again in the Calendar, then choose Always Allow."

_lock = threading.RLock()
_held: dict | None = None  # what the Keychain said, so macOS is asked once per start and not for every post


def get(name: str) -> str | None:
    with _lock:
        # The file is only used when the Keychain refused, so what is in it is newer. Empty there means removed.
        return {**(_ask_keychain() or {}), **_read()}.get(name) or None


def refused() -> bool:
    """Did the Mac say no the last time? Then a key that seems to be missing may be there after all. Does not wait: the
    Mac's question can be on the screen right now."""
    return (_held or {}).get("refused") is True


def ask_again() -> None:
    """After a no: the next look at a key asks the Mac once more."""
    global _held
    with _lock:
        if refused():
            _held = None


def look_again() -> None:
    """The next look at a key asks the Keychain itself: another program of ours may have saved something since the last one."""
    global _held
    with _lock:
        _held = None


def set(name: str, value: str) -> None:
    put({name: (value or "").strip()})


def delete(name: str) -> None:
    put({name: ""})


def put(new: dict[str, str]) -> None:
    """Several at once: all of them are saved, or none. An empty one is removed."""
    global _held
    with _lock:
        changes = {**_read(), **new}
        known = _ask_keychain(again=True)
        if known is None:  # never write over an entry that could not be read: the other keys are in there
            return _write(changes if _on_mac() else {k: v for k, v in changes.items() if v})
        everything = {k: v for k, v in {**known, **changes}.items() if v}
        if everything != known and not _tell_keychain(everything):
            return _write({**dict.fromkeys(known, ""), **everything, **new})
        _held = everything
        _write({})


def get_json(name: str) -> dict:
    """A saved bundle (a login is several values). {} when there is none."""
    try:
        value = json.loads(get(name) or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def set_json(name: str, value: dict) -> None:
    set(name, json.dumps(value))


def _on_mac() -> bool:
    return sys.platform == "darwin" and not os.environ.get("MRPOSTMAN_DATA")


def _ask_keychain(again: bool = False) -> dict | None:
    """What is saved there, {} when nothing is, None when it cannot be read. A no counts until something is saved."""
    global _held
    if not _on_mac():
        return None
    if _held is None or (again and refused()):
        try:
            import keyring

            _held = json.loads(keyring.get_password(SERVICE, ENTRY) or "{}")
        except Exception:  # locked or denied
            _held = {"refused": True}
    return None if refused() else _held


def _tell_keychain(everything: dict) -> bool:
    try:
        import keyring

        if everything:
            keyring.set_password(SERVICE, ENTRY, json.dumps(everything))
        else:
            keyring.delete_password(SERVICE, ENTRY)
        return True
    except Exception:  # the file takes over
        return False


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
