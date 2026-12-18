"""Fájlírás úgy, hogy megszakadt futás se hagyjon csonka fájlt a régi, jó helyett."""

import os
from pathlib import Path


def write_atomic(path: Path, body: bytes) -> None:
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(body)
    os.replace(tmp, path)
