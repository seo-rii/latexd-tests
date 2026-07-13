#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path

from manifest import read_manifest


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = ROOT / "corpus" / "famous-arxiv-non-cc0.json"


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate the external paper corpus manifest.")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    args = parser.parse_args()
    payload = read_manifest(args.manifest)
    print(f"validated {len(payload['cases'])} cases in {args.manifest}")


if __name__ == "__main__":
    main()
