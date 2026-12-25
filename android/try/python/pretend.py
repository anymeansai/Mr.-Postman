"""Only in the app that the workflow tries on an emulator: the real program, told that Google, Zernio, Facebook and Pixabay live
at other addresses. The try writes them down in a file, as tests/test_whole.py does it for the program on a computer."""
import importlib
import json
from pathlib import Path

from postman import androidapp

ADDRESSES = Path("/data/local/tmp/addresses.json")


def start(*parts):
    if ADDRESSES.exists():
        for name, address in json.loads(ADDRESSES.read_text()).items():
            module, constant = name.split(":")
            setattr(importlib.import_module("postman." + module), constant, address)
    return androidapp.start(*parts)
