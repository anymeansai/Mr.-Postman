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
        self.saved, self.locked, self.asked = {}, False, 0

    def _open(self):
        if self.locked:
            raise RuntimeError(f"locked {KEY}")

    def get_password(self, service, name):
        self.asked += 1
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
    monkeypatch.setattr(secrets, "_held", None)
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


def start_again(monkeypatch):
    monkeypatch.setattr(secrets, "_held", None)


def test_keychain_asks_once_however_many_keys(mac, monkeypatch):
    secrets.set("zernio", KEY)
    secrets.set_json("facebook", {"page_id": "1"})
    assert list(mac.saved) == ["keys"] and not mac.file.exists()
    start_again(monkeypatch)
    mac.asked = 0
    assert secrets.get("zernio") == KEY and secrets.get_json("facebook") == {"page_id": "1"} and secrets.get("pixabay") is None
    assert mac.asked == 1
    secrets.delete("zernio")
    assert secrets.get("zernio") is None and json.loads(mac.saved["keys"]).keys() == {"facebook"}
    secrets.delete("facebook")
    assert not mac.saved and not mac.file.exists()


def test_refused_keychain_keeps_every_key(mac, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    secrets.set("zernio", "old")
    secrets.set("pixabay", "pix")
    before = dict(mac.saved)
    start_again(monkeypatch)
    mac.locked, mac.asked = True, 0
    assert [secrets.get("zernio") for _ in range(5)] == [None] * 5 and mac.asked == 1, "a no is not asked about again and again"
    secrets.set("zernio", KEY)
    secrets.delete("pixabay")
    assert mac.saved == before, "an entry that could not be read is not written over"
    assert secrets.get("zernio") == KEY and secrets.get("pixabay") is None

    mac.locked = False
    start_again(monkeypatch)
    assert secrets.get("zernio") == KEY and secrets.get("pixabay") is None, "the newer ones count, not what the Keychain still has"
    secrets.set("youtube_client", "client")
    assert json.loads(mac.saved["keys"]) == {"zernio": KEY, "youtube_client": "client"} and not mac.file.exists()
    assert KEY not in caplog.text


def test_after_a_no_it_can_be_asked_again(mac, monkeypatch):
    """The person pressed Deny by accident, and then Check again."""
    secrets.set("zernio", KEY)
    start_again(monkeypatch)
    assert not secrets.refused()
    mac.locked, mac.asked = True, 0
    assert secrets.get("zernio") is None and secrets.refused()
    secrets.ask_again()
    mac.locked = False
    assert secrets.get("zernio") == KEY and not secrets.refused() and mac.asked == 2
    secrets.ask_again()  # there was no no, so there is nothing to ask
    assert secrets.get("zernio") == KEY and mac.asked == 2


def test_keychain_that_reads_but_does_not_write(mac, monkeypatch):
    secrets.set("zernio", KEY)
    secrets.set("pixabay", "pix")

    def lost(service, name, value):
        mac.saved.clear()  # a real one removes the old entry before it adds the new one
        raise RuntimeError("no")
    monkeypatch.setattr(mac, "set_password", lost)
    secrets.set("facebook", "f")
    secrets.delete("pixabay")
    start_again(monkeypatch)
    assert (secrets.get("zernio"), secrets.get("facebook"), secrets.get("pixabay")) == (KEY, "f", None)


def test_a_second_copy_leaves_the_real_keychain_alone(mac, monkeypatch, tmp_path):
    monkeypatch.setenv("MRPOSTMAN_DATA", str(tmp_path / "other"))
    secrets.set("zernio", KEY)
    assert not mac.saved and secrets.get("zernio") == KEY
