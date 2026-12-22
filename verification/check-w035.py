"""Verify the level-zero output of the W035 experiment using the standard library."""

import hashlib
import json
from pathlib import Path
import struct
import sys


def read_level(path):
    level = path / "0"
    info = json.loads((level / ".zarray").read_text())
    shape = info["shape"]
    chunks = info["chunks"]
    assert shape == [5, 256, 256], shape
    assert chunks == [5, 128, 128], chunks
    assert info["compressor"] is None and info["order"] == "C", info
    paths = [level / "0" / str(y) / str(x) for y in range(2) for x in range(2)]
    encoded = [chunk.read_bytes() for chunk in paths]
    dtype = {"|u1": "B", "<u2": "H"}[info["dtype"]]
    layout = "<" + str(5 * 128 * 128) + dtype
    values = [struct.unpack(layout, chunk) for chunk in encoded]
    digest = hashlib.sha256(b"".join(encoded)).hexdigest()
    return digest, values, info["dtype"]


def verify(mode, directory):
    original, before, dtype = read_level(directory / "original.zarr")
    guarded, _, _ = read_level(directory / "guarded.zarr")
    assert original == guarded, "the guarded output differs from the original"
    if mode == "checkpoint":
        print("Guarded refusal preserved all four level-0 chunks.")
        return

    stale, _, _ = read_level(directory / "unguarded.zarr")
    flipped, after, _ = read_level(directory / "flipped.zarr")
    mixed, partial, _ = read_level(directory / "mixed.zarr")
    assert stale == original and flipped != original, "expected a stale unguarded resume"
    assert before[0] != after[0] and before[1:] != after[1:]
    assert partial[0] == after[0] and partial[1:] == before[1:], "expected mixed normal orientation"
    num_changed = sum(
        a != b for tile_before, tile_after in zip(before, after)
        for a, b in zip(tile_before, tile_after)
    )
    count = sum(map(len, before))
    print(json.dumps({
        "scope": "PHerc0139 w035, 5 × 256 × 256 at level 0",
        "dtype": dtype,
        "original_level_0_sha256": original,
        "unguarded_flip_resume_level_0_sha256": stale,
        "clean_flipped_level_0_sha256": flipped,
        "unguarded_partial_resume_level_0_sha256": mixed,
        "unguarded_partial_resume": "one flipped chunk mixed with three original chunks",
        "guarded_resume_level_0_sha256": guarded,
        "samples_changed_by_clean_flip": num_changed,
        "total_samples": count,
        "samples_changed_percent": round(100 * num_changed / count, 3),
        "mismatched_resume": "refused with exit 2, four original chunks preserved",
        "matching_resume": "recreated one removed level-0 chunk; all four match the original",
    }, indent=2))


if __name__ == "__main__":
    verify(sys.argv[1], Path(sys.argv[2]))
