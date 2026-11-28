import time
import json
from pathlib import Path

run = Path("agent_runs/paper_goals_indep01")
decisions_dir = run / "decisions"
statusf = run / "current_turn_status.json"
logf = run / "logs/runner.log"
consumed = decisions_dir / "00001.consumed.json"

print("Waiting for decision 00001 to be processed (max ~2min)...")
for i in range(60):
    if consumed.exists():
        print(f"Decision consumed at poll {i}")
        break
    if statusf.exists():
        try:
            st = json.loads(statusf.read_text(encoding="utf-8", errors="replace"))
            ph = st.get("phase")
            if ph and ph != "awaiting_brain":
                print(f"  poll {i}: phase={ph} turn={st.get('turn')} goal={st.get('goal_index')}")
        except Exception as e:
            print("  status err", e)
    time.sleep(2)
else:
    print("Timeout - may still be running")

print("\n--- last ~40 lines of runner.log ---")
if logf.exists():
    lines = logf.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
    for line in lines:
        print(line[:250])

print("\n--- current_turn_status ---")
if statusf.exists():
    print(statusf.read_text(encoding="utf-8", errors="replace"))

print("\n--- latest_context last_player_view (first 800 chars) ---")
ctxf = run / "latest_context.json"
if ctxf.exists():
    try:
        ctx = json.loads(ctxf.read_text(encoding="utf-8", errors="replace"))
        pv = ctx.get("last_player_view", "")
        print(pv[:800])
        print("... (goal now:", ctx.get("current_goal"), ")")
    except Exception as e:
        print("ctx err", e)
