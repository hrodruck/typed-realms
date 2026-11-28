"""
Tiny helper so Grok can easily tell the user to submit a request to the Companion.

Usage (what Grok will usually give the user):

    uv run python -m core.headless.grok_build_tester_request \
        --goals-file data/agent_goals.txt \
        --bridge-url http://localhost:8766 \
        --max-turns 60

For the fast paper sequential path (run-sequential-tests skill) also pass --run-id paper_goals_testNN
(the companion will launch a long-lived managed runner for that exact name).
"""

import argparse
import json
from datetime import datetime

from .paths import (
    GROK_TESTER_REQUESTS_DIR,
    DEFAULT_GOALS_FILE,
)


CONTROL_REQUESTS = GROK_TESTER_REQUESTS_DIR


def main():
    parser = argparse.ArgumentParser(description="Send a request to the Grok Build Tester Companion")
    parser.add_argument(
        "--goals-file",
        default=str(DEFAULT_GOALS_FILE),
    )
    parser.add_argument("--bridge-url", default="http://localhost:8766")
    parser.add_argument("--max-turns", type=int, default=60)
    parser.add_argument("--action", default="start_test")
    parser.add_argument("--run-id", default=None, help="Optional explicit run ID (e.g. paper_goals_test01). Enables named runs for sequential paper tests.")

    args = parser.parse_args()

    CONTROL_REQUESTS.mkdir(parents=True, exist_ok=True)

    request = {
        "action": args.action,
        "goals_file": args.goals_file,
        "bridge_url": args.bridge_url,
        "max_turns": args.max_turns,
        "requested_at": datetime.now().isoformat()
    }
    if args.run_id:
        request["run_id"] = args.run_id

    filename = f"start_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    request_path = CONTROL_REQUESTS / filename
    request_path.write_text(json.dumps(request, indent=2), encoding="utf-8")

    print(f"Request written to: {request_path}")
    print("The Grok Build Tester Companion should pick it up shortly.")
    print("You can now go back to chatting with Grok — it will see the run start.")


if __name__ == "__main__":
    main()
