"""Remove refused ('?') sprites from the sprite catalog so their wordings are drawn again.

One-off maintenance script. Run it on the server, then restart the service: the running
server keeps the catalog in memory and rewrites sprite_catalog.json on every new sprite.

Usage (from the python/ directory):
    uv run python scripts/clear_rejected_sprites.py                 # dry run: list only
    uv run python scripts/clear_rejected_sprites.py --apply         # remove 'rejected' rows
    uv run python scripts/clear_rejected_sprites.py --apply --include-fallback

Removes, for each matching row: the catalog entry, aliases pointing at it, and its
<key>.png / <key>_highres.png files. A timestamped backup of the catalog is written first.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _default_cache_dir() -> Path:
    from core.headless.paths import SPRITE_CACHE_DIR

    return SPRITE_CACHE_DIR


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="Actually remove (default is a dry run).")
    ap.add_argument("--include-fallback", action="store_true", help="Also remove 'fallback' rows (transient failures).")
    ap.add_argument("--cache-dir", type=Path, default=None, help="Sprite cache dir (default: SPRITE_CACHE_DIR).")
    args = ap.parse_args()

    cache_dir = (args.cache_dir or _default_cache_dir()).resolve()
    catalog_path = cache_dir / "sprite_catalog.json"
    if not catalog_path.is_file():
        print(f"No catalog at {catalog_path}")
        return 1

    raw = json.loads(catalog_path.read_text(encoding="utf-8"))
    entries: dict = raw.get("entries") or {}
    aliases: dict = raw.get("aliases") or {}
    statuses = {"rejected"} | ({"fallback"} if args.include_fallback else set())

    doomed = {k: v for k, v in entries.items() if isinstance(v, dict) and v.get("status") in statuses}
    doomed_aliases = {s: d for s, d in aliases.items() if d in doomed}

    print(f"Catalog: {catalog_path}")
    print(f"Entries: {len(entries)} total, {len(doomed)} to remove ({', '.join(sorted(statuses))})")
    for key, row in sorted(doomed.items()):
        files = [p.name for p in (cache_dir / f"{key}.png", cache_dir / f"{key}_highres.png") if p.exists()]
        print(f"  [{row.get('status')}] {key}: {row.get('description', '')!r}  files={files}")
    if doomed_aliases:
        print(f"Aliases to remove: {len(doomed_aliases)}")

    if not args.apply:
        print("\nDry run. Nothing changed. Re-run with --apply to remove, then restart the service.")
        return 0
    if not doomed:
        print("Nothing to remove.")
        return 0

    backup = catalog_path.with_name(f"sprite_catalog.backup-{time.strftime('%Y%m%d-%H%M%S')}.json")
    shutil.copy2(catalog_path, backup)
    print(f"Backup: {backup}")

    for key in doomed:
        entries.pop(key, None)
    for src in doomed_aliases:
        aliases.pop(src, None)
    raw["entries"], raw["aliases"] = entries, aliases
    tmp = catalog_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    os.replace(tmp, catalog_path)

    removed_files = 0
    for key in doomed:
        for p in (cache_dir / f"{key}.png", cache_dir / f"{key}_highres.png"):
            try:
                p.unlink()
                removed_files += 1
            except FileNotFoundError:
                pass
    print(f"Removed {len(doomed)} entries, {len(doomed_aliases)} aliases, {removed_files} files.")
    print("Now restart the service so the server reloads the catalog.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
