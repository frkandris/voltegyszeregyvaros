"""Determinisztikus, sózott 0..1 értékek (Google k24 #12: a scale._unit a scene.unit_hash másolata
volt, mert a scale a scene-t körkörös import nélkül nem hívhatta)."""

import hashlib


def unit_hash(salt: str, key) -> float:
    """Determinisztikus 0..1 érték (sóval): jól keverő hash, hogy a különböző sók értékei ne
    függjenek össze (review k9: a 4 betűs sójú crc32-ek affin kapcsolatban voltak)."""
    digest = hashlib.blake2b(f"{salt}:{key}".encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big") / 2**64
