"""Keys: in the Keychain on a Mac, else in a file only this user can read, and never in a log."""

import json
import logging
import stat
import sys
import types

import pytest

from postman import paths, secrets

KEY = "sk_" + "Zx81" * 16


@pytest.fixture(autouse=True)
def folder(monkeypatch, tmp_path):
    monkeypatch.setenv("MRPOSTMAN_DATA", str(tmp_path / "data"))
    return paths.data() / secrets.FILE


class Keychain(types.ModuleType):
    def __init__(self):
        super().__init__("keyring")
        self.saved, self.locked = {}, False

    def _open(self):
        if self.locked:
            raise RuntimeError(f"locked {KEY}")

    def get_password(self, service, name):
        self._open()
        assert service == "Mr Postman"
        return self.saved.get(name)

    def set_password(self, service, name, value):
        self._open()
        self.saved[name] = value

    def delete_password(self, service, name):
        self._open()
        del self.saved[name]


@pytest.fixture
def mac(monkeypatch, tmp_path):
    """Looks like the real app on a Mac: no MRPOSTMAN_DATA, and a Keychain that is only a dict."""
    keychain, data = Keychain(), tmp_path / "library"
    data.mkdir()
    monkeypatch.delenv("MRPOSTMAN_DATA")
    monkeypatch.setattr(paths, "data", lambda: data)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setitem(sys.modules, "keyring", keychain)
    keychain.file = data / secrets.FILE
    return keychain


def test_file(folder):
    assert secrets.get("zernio") is None
    secrets.set("zernio", f"  {KEY}\n")
    secrets.set_json("facebook", {"page_id": "1", "name": "Növa"})
    assert secrets.get("zernio") == KEY and secrets.get_json("facebook")["name"] == "Növa"
    assert stat.S_IMODE(folder.stat().st_mode) == 0o600
    assert [p.name for p in folder.parent.iterdir()] == [secrets.FILE], "nothing half-written stays behind"
    secrets.set("zernio", "")
    secrets.delete("facebook")
    secrets.delete("facebook")
    assert secrets.get("zernio") is None and secrets.get_json("facebook") == {} and not folder.exists()


def test_broken_file(folder):
    folder.write_text("{half")
    assert secrets.get("zernio") is None
    secrets.set("zernio", "[1]")
    assert secrets.get_json("zernio") == {}


def test_keychain(mac):
    secrets.set("zernio", KEY)
    assert mac.saved == {"zernio": KEY} and not mac.file.exists()
    assert secrets.get("zernio") == KEY
    secrets.delete("zernio")
    assert not mac.saved and secrets.get("zernio") is None


def test_locked_keychain(mac, caplog):
    caplog.set_level(logging.DEBUG)
    secrets.set("zernio", "old")
    mac.locked = True
    secrets.set("zernio", KEY)
    assert json.loads(mac.file.read_text()) == {"zernio": KEY}
    mac.locked = False
    assert secrets.get("zernio") == KEY, "the newer one counts, not what the Keychain still has"
    secrets.set("zernio", KEY + "2")
    assert mac.saved["zernio"] == KEY + "2" and not mac.file.exists()
    assert KEY not in caplog.text


def test_a_second_copy_leaves_the_real_keychain_alone(mac, monkeypatch, tmp_path):
    monkeypatch.setenv("MRPOSTMAN_DATA", str(tmp_path / "other"))
    secrets.set("zernio", KEY)
    assert not mac.saved and secrets.get("zernio") == KEY
