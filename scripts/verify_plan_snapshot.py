"""Verify the portable plan snapshots without access to the source vault."""

from __future__ import annotations

import hashlib
import tomllib
from pathlib import Path


def main() -> None:
    folder = Path(__file__).resolve().parents[1] / "docs" / "plan"
    manifest = tomllib.loads((folder / "manifest.toml").read_text(encoding="utf-8"))
    for document in manifest["documents"]:
        path = (folder / document["file"]).resolve()
        if not path.is_relative_to(folder.resolve()) or path.suffix != ".md":
            raise ValueError("snapshot filename is outside the document directory")
        normalized = path.read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(normalized).hexdigest() != document["repository_lf_sha256"]:
            raise ValueError(f"snapshot changed: {path.name}; review and update its manifest")


if __name__ == "__main__":
    main()
