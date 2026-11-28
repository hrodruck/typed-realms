"""
Simple headless demo.

Can run with mocks or the real simulator (LLM_PROVIDER, Celeris Magnus by default).
"""

import asyncio
from core.levels import LevelRepository
from core.engine import GameSession, TurnOrchestrator
from core.llm import HEADLESS_DEFAULT_PROVIDER, create_llm_client


async def run_demo(use_real_llm: bool = False):
    print("=" * 60)
    print(f"PROMPT WARRIOR HEADLESS DEMO ({'Real simulator' if use_real_llm else 'Mocked LLM'})")
    print("=" * 60)

    repo = LevelRepository("levels")
    session = GameSession(repo)

    llm_client = None
    if use_real_llm:
        llm_client = create_llm_client(default_provider=HEADLESS_DEFAULT_PROVIDER)

    orchestrator = TurnOrchestrator(session, llm_client=llm_client, session_id="demo-headless")

    print("\n>>> Starting new run")
    result = await orchestrator.start_run(use_mock=not use_real_llm)
    print(f"Level: {result['level_name']}")
    print(f"View: {result['player_view']}")

    commands = [
        "move north",
        "go through the exit",
    ]

    for cmd in commands:
        print(f"\n>>> Player: {cmd}")
        result = await orchestrator.process_command(cmd, use_mock=not use_real_llm)

        print(f"View: {result['player_view']}")
        print(f"Current level: {session.current_level_name}")

        if result.get("new_level"):
            print(f"*** TRANSITIONED to {result['new_level']} ***")

        if result.get("has_ended"):
            print("GAME OVER")
            break

    print("\n" + "=" * 60)
    print("Demo finished.")
    print(f"  Final level: {session.current_level_name}")
    print("=" * 60)

    if llm_client:
        await llm_client.close()


if __name__ == "__main__":
    asyncio.run(run_demo(use_real_llm=False))  # Change to True when credentials are set
