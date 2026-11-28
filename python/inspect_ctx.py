import json
from pathlib import Path

run = Path("agent_runs/paper_goals_indep01")
ctx_path = run / "latest_context.json"
ctx = json.loads(ctx_path.read_text(encoding="utf-8", errors="replace"))

print("=== last_player_view ===")
pv = ctx.get("last_player_view", "")
print(pv)
print("\n=== current_goal ===")
print(repr(ctx.get("current_goal")))
print("\n=== goals ===")
for i, g in enumerate(ctx.get("goals", [])):
    print(f"  {i}: {g}")
print("\n=== current_goal_index ===")
print(ctx.get("current_goal_index"))
print("\n=== recent_transcript (last entry) ===")
trans = ctx.get("recent_transcript", [])
if trans:
    last = trans[-1]
    for k in ["type", "turn", "command", "player_view", "goal_index"]:
        if k in last:
            v = last[k]
            if isinstance(v, str):
                v = v[:200]
            print(f"  {k}: {v}")
print("\n=== bugs ===")
print(ctx.get("bugs"))
print("\n=== current_state summary ===")
state = ctx.get("current_state") or {}
if isinstance(state, dict):
    print("  keys:", list(state.keys())[:15])
    if "grid" in state: 
        g = state["grid"]
        print("  grid size:", len(g) if isinstance(g, list) else "?")
    objs = state.get("objects", [])
    print("  num objects:", len(objs) if isinstance(objs, list) else "?")
    print("  objects names sample:", [o.get("name") for o in (objs[:5] if isinstance(objs,list) else []) ])
print("\n=== brain_policy ===")
print(ctx.get("brain_policy"))
print("\n=== timestamp ===")
print(ctx.get("timestamp"))
print("\n=== prompt/response lens ===")
print("  prompt:", len(ctx.get("last_simulator_prompt") or ""))
print("  response:", len(ctx.get("last_simulator_response") or ""))
# Also ensure debug files
open("_debug_prompt.txt", "w", encoding="utf-8").write(ctx.get("last_simulator_prompt") or "")
open("_debug_response.txt", "w", encoding="utf-8").write(ctx.get("last_simulator_response") or "")
print("Wrote fresh _debug_*.txt in cwd (python/)")
