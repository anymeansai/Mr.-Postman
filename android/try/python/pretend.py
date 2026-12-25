"""Only in the app that the workflow tries on an emulator: the real program, told that Google, Zernio, Facebook, Pixabay and GitHub
live at other addresses. The try writes them down in a file, as tests/test_whole.py does it for the program on a computer. And there
is no Mac to point a camera at, so what the scanner reads comes from a file too."""
import importlib
import json
from pathlib import Path

from postman import androidapp

ADDRESSES, CODE = Path("/data/local/tmp/addresses.json"), Path("/data/local/tmp/code.txt")


class Phone:
    """The real one, but for the scanner."""

    def __init__(self, real):
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)

    def scan(self):
        androidapp.scanned(CODE.read_text())


def start(phone, *parts):
    if ADDRESSES.exists():
        for name, address in json.loads(ADDRESSES.read_text()).items():
            module, constant = name.split(":")
            setattr(importlib.import_module("postman." + module), constant, address)
    return androidapp.start(Phone(phone), *parts)
