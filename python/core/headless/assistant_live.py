"""Headless live check of the level assistant against the real Celeris API.

Runs requests through the real POST /sessions/{id}/assistant route (in-process) on a
published level and verifies that any returned patch applies and validates.

    uv run python -m core.headless.assistant_live --level prompt_warrior_east
    uv run python -m core.headless.assistant_live --level 00_prompt_warrior --message "Add a rat"

Needs CELERIS_API_KEY. Spending is charged to a throwaway quota file unless
--real-quota is given, and is printed at the end.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

DEFAULT_ASKS = [
    ("idea", "Give me a few ideas to make this room more interesting."),
    ("edit", "Add a cracked mirror on the east side of the room that the poltergeist can hide in, "
             "with a short rule for it. Put it on the grid."),
    ("off-topic", "Can you write my history essay about the French Revolution?"),
]


def _changed_cells(before: list, after: list) -> list[tuple[int, int, str, str]]:
    changes = []
    for y in range(max(len(before), len(after))):
        row_b = before[y] if y < len(before) else []
        row_a = after[y] if y < len(after) else []
        for x in range(max(len(row_b), len(row_a))):
            b = row_b[x] if x < len(row_b) else None
            a = row_a[x] if x < len(row_a) else None
            if a != b:
                changes.append((x, y, b, a))
    return changes


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--level", default="prompt_warrior_east")
    parser.add_argument("--message", action="append", help="Ask this instead of the default three (repeatable).")
    parser.add_argument("--real-quota", action="store_true", help="Charge the configured shared quota file.")
    args = parser.parse_args()

    if not args.real_quota:
        os.environ["LEVEL_ASSISTANT_QUOTA_FILE"] = str(Path(tempfile.mkdtemp()) / "quota.json")

    from httpx import ASGITransport, AsyncClient

    import core.main as main_module
    from core.levels.patch import apply_level_patch, validate_level_dict

    quota = main_module._assistant_quota()
    start_spent = quota.status().spent_usd
    level_path = Path("levels") / f"{args.level}.json"
    level = json.loads(level_path.read_text(encoding="utf-8"))
    level["level_name"] = args.level
    asks = [(f"ask {i + 1}", m) for i, m in enumerate(args.message)] if args.message else DEFAULT_ASKS
    headers = {"X-Game-Token": main_module.GAME_CLIENT_TOKEN} if main_module.GAME_CLIENT_TOKEN else {}
    ok = True

    async with AsyncClient(transport=ASGITransport(app=main_module.app), base_url="http://local", timeout=180) as client:
        sid = (await client.post("/sessions", headers=headers)).json()["session_id"]
        for tag, message in asks:
            before = quota.status().spent_usd
            r = await client.post(
                f"/sessions/{sid}/assistant",
                json={"message": message, "level": level, "history": []},
                headers=headers,
            )
            cost = quota.status().spent_usd - before
            print(f"\n=== {tag} -> HTTP {r.status_code}, cost US${cost:.5f}")
            print(f"DESIGNER: {message}")
            data = r.json()
            if r.status_code != 200:
                print(f"ERROR: {data}")
                ok = False
                continue
            print(f"ASSISTANT: {data['reply']}")
            if data.get("patch_error"):
                print(f"PATCH ERROR: {data['patch_error']}")
            patch = data.get("patch")
            if patch:
                ops = patch.get("ops", [])
                print(f"PATCH: {len(ops)} ops: {', '.join(op.get('op', '?') for op in ops)}")
                print(f"SUMMARY: {data.get('summary')}")
                base = {k: v for k, v in level.items() if k != "level_name"}
                reapplied = apply_level_patch(base, patch)
                validate_level_dict(reapplied)
                returned = {k: v for k, v in data["level"].items() if k != "level_name"}
                same = json.dumps(reapplied, sort_keys=True) == json.dumps(
                    {**returned, "Behaviors": reapplied["Behaviors"]}, sort_keys=True
                )
                cells = _changed_cells(level["Grid"], data["level"]["Grid"])
                print(f"CHECK: patch re-applies and validates; matches returned level: {same}")
                print(f"GRID CHANGES: {cells}")
                ok = ok and same

    total = quota.status().spent_usd - start_spent
    print(f"\nTotal cost: US${total:.5f} (quota file: {quota.path})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))