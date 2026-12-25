"""PART=1/2 runs every second test and PART=2/2 the others, so that two computers can share them."""
import os


def pytest_collection_modifyitems(config, items):
    if part := os.environ.get("PART"):
        number, parts = map(int, part.split("/"))
        mine = items[number - 1::parts]
        config.hook.pytest_deselected(items=[item for item in items if item not in mine])
        items[:] = mine
