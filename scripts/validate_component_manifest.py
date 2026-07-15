#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path

from component_manifest import ROOT, read_component_manifest


DEFAULT_MANIFEST = ROOT / "fixtures" / "components" / "manifest.json"


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate the owned component fixture manifest.")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    args = parser.parse_args()
    payload = read_component_manifest(args.manifest)
    print(f"validated {len(payload['cases'])} component cases in {args.manifest}")


if __name__ == "__main__":
    main()
