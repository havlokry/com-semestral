#!/usr/bin/env python3
"""Generate the test datasets into ./data and a manifest (./work/datasets.json).

The manifest stores, per dataset, the file count, the total payload size and the
curl URL globs that download it, e.g. https://server/A/small_[000-499].bin

All files contain random bytes, so compression (gzip, brotli) cannot change results.
Each main dataset is about 5 MB in total so the datasets are comparable.

  A  many small files   500 x 10 KiB          = 5000 KiB
  B  few large files      5 x 1 MiB           = 5120 KiB
  C  mixed                2 x 1.5 MiB + 200 x 10 KiB = 5072 KiB
  T  one tiny file        1 x 1 KiB  (fixed cost of opening a connection)
"""
import json
import os
import sys
from pathlib import Path

KiB = 1024
DATASETS = {
    "A": [("small", 500, 10 * KiB)],
    "B": [("large", 5, 1024 * KiB)],
    "C": [("large", 2, 1536 * KiB), ("small", 200, 10 * KiB)],
    "T": [("tiny", 1, 1 * KiB)],
}
HOST = "server"


def main(root: Path) -> None:
    data, work = root / "data", root / "work"
    manifest = {}
    for name, groups in DATASETS.items():
        ddir = data / name
        ddir.mkdir(parents=True, exist_ok=True)
        files, globs = [], []
        for kind, count, size in groups:
            # curl expands [000-499] itself into 500 URLs; a single file needs no range
            rng = f"[000-{count - 1:03d}]" if count > 1 else "000"
            globs.append(f"https://{HOST}/{name}/{kind}_{rng}.bin")
            for i in range(count):
                fname = f"{kind}_{i:03d}.bin"
                path = ddir / fname
                if not path.exists() or path.stat().st_size != size:
                    path.write_bytes(os.urandom(size))
                files.append((f"/{name}/{fname}", size))
        # In the mixed set the large files' glob comes first, so they are requested
        # together with the small ones (like a web page loading images and scripts).
        manifest[name] = {"files": len(files), "payload_bytes": sum(s for _, s in files), "globs": globs}
        print(f"dataset {name}: {len(files):4d} files, {manifest[name]['payload_bytes'] / 1e6:.2f} MB")
    work.mkdir(parents=True, exist_ok=True)
    (work / "datasets.json").write_text(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent)
