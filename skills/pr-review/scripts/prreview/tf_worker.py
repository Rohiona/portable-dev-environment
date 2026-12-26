"""Read only the filtered snapshot. A timeout or parse error must never block the diff."""

import json
import os
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from prreview.snapshot import MAX_FILE, allowed
from prreview.terraform import analyze


def sources(root):
    data = {}
    if not root.is_dir() or root.is_symlink():
        raise ValueError("snapshot required")
    for directory, subdirs, files in os.walk(root):
        parent = Path(directory)
        subdirs[:] = [
            d
            for d in subdirs
            if allowed((parent / d / "stub.tf").relative_to(root).as_posix())
            and not (parent / d).is_symlink()
        ]
        for filename in files:
            if not filename.endswith(".tf"):
                continue
            f = parent / filename
            rel = f.relative_to(root).as_posix()
            if allowed(rel) and not f.is_symlink() and f.is_file() and f.stat().st_size <= MAX_FILE:
                data[rel] = f.read_text(encoding="utf8")
    return data


if __name__ == "__main__":
    root = Path(sys.argv[1])
    print(json.dumps(analyze(sources(root / "before"), sources(root / "repo")), ensure_ascii=False))
