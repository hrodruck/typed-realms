"""
Agent Bridge Server – Designed for natural chatting with Grok (or other agents).

The goal of this server is to let you talk to me (Grok) in natural language
without having to constantly paste huge JSON blocks.

Run with:
    uvicorn core.headless.bridge_server:app --port 8766 --reload

Recommended workflow for chatting with me:
1. Start the game with human-friendly output (see run.py --mode human or the demo).
2. When you want my help, paste the short status the game/bridge prints.
3. Tell me in plain English what you want to do ("go through the exit", "bless the fountain", "attack the blood slime").
4. I will tell you the exact command.
5. You can submit it easily (the bridge accepts simple commands too).
"""

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from typing import Any, Dict, List, Optional
import sys
import threading

app = FastAPI(title="Prompt Warrior Agent Bridge", version="0.1.0")


def _safe_print(*args, **kwargs) -> None:
    """
    Print that is guaranteed never to raise UnicodeEncodeError on Windows
    (cp1252 console) when LLM output or prompts contain fancy characters
    (≤, ≥, curly quotes, em-dashes, U+2011, etc.).
    Falls back to UTF-8 bytes written directly to stdout.buffer.
    """
    try:
        print(*args, **kwargs)
    except UnicodeEncodeError:
        try:
            text = " ".join(str(a) for a in args)
            end = kwargs.get("end", "\n")
            data = (text + end).encode("utf-8", errors="replace")
            sys.stdout.buffer.write(data)
            if kwargs.get("flush", True):
                sys.stdout.flush()
        except Exception:
            pass

# In-memory storage for the latest context and pending decision
_latest_context: Optional[Dict[str, Any]] = None
_pending_decision: Optional[Dict[str, Any]] = None
_decision_event = threading.Event()


class DecisionRequest(BaseModel):
    current_state: Dict[str, Any]
    last_simulator_prompt: str
    last_simulator_response: str
    goals: List[str]
    current_goal_index: int
    transcript: List[Dict[str, Any]]


class DecisionResponse(BaseModel):
    command: str
    reasoning: str
    issues: List[str] = []
    goal_progress: Optional[str] = None


@app.post("/decide", response_model=DecisionResponse)
async def decide(payload: DecisionRequest):
    global _latest_context, _pending_decision

    _latest_context = payload.model_dump()
    _pending_decision = None
    _decision_event.clear()

    # Print a human-friendly summary (much easier to paste to Grok)
    _safe_print("\n" + "=" * 65)
    _safe_print("NEW DECISION NEEDED")
    _safe_print("=" * 65)
    state = payload.current_state
    _safe_print(f"Level: {state.get('current_level', 'unknown')}")
    _safe_print(f"Player: {state.get('player_state', 'unknown')}")
    _safe_print(f"Objects: {', '.join(state.get('objects', []))}")
    _safe_print(f"Current goal: {payload.goals[payload.current_goal_index] if payload.goals else 'None'}")
    if payload.last_simulator_prompt:
        prompt = payload.last_simulator_prompt
        # Never print the full (potentially huge + unicode-heavy) prompt directly.
        # The complete untruncated version is available to the brain via the
        # file protocol (latest_context.json) or the /context endpoint.
        if len(prompt) > 800:
            safe_preview = prompt[:800] + "\n... [truncated - full prompt is in latest_context.json or /context]"
        else:
            safe_preview = prompt
        _safe_print(f"\nLast prompt to simulator (preview):\n{safe_preview}")
    print("\nTell Grok what you want to do in natural language.")
    print("Example: 'go through the exit' or 'bless the fountain'")
    _safe_print("=" * 65 + "\n")

    # Wait for decision
    if not _decision_event.wait(timeout=300):
        _safe_print("Timeout. Using fallback command.")
        return DecisionResponse(command="wait", reasoning="Timeout - no decision provided")

    if _pending_decision:
        return DecisionResponse(**_pending_decision)

    return DecisionResponse(command="wait", reasoning="No decision received")


@app.post("/submit_decision")
async def submit_decision(decision: DecisionResponse):
    """Submit a full structured decision (used by automated agents)."""
    global _pending_decision
    _pending_decision = decision.model_dump()
    _decision_event.set()
    _safe_print(f"\n[Bridge] Structured decision received: {decision.command}")
    return {"status": "decision accepted"}


@app.post("/command")
async def simple_command(payload: dict):
    """
    Super simple endpoint for when you're chatting with Grok.

    Just send: {"text": "go through the exit"}
    or even {"text": "bless the fountain"}

    This is the easiest way when you don't want to deal with full JSON.
    """
    global _pending_decision
    text = payload.get("text") or payload.get("command", "wait")

    _pending_decision = {
        "command": text.strip(),
        "reasoning": "Submitted via simple /command from chat with Grok",
        "issues": []
    }
    _decision_event.set()
    print(f"\n[Bridge] Simple command received via /command: {text}")
    return {"status": "command accepted", "command": text}


@app.get("/context")
async def get_context():
    """Raw last context (advanced use only)."""
    if not _latest_context:
        raise HTTPException(status_code=404, detail="No context yet")
    return _latest_context


@app.get("/status")
async def get_status():
    """
    Clean, human-readable status. 
    This is the best thing to paste to Grok when you want to chat naturally.
    """
    if not _latest_context:
        return {"message": "No game running yet"}

    state = _latest_context.get("current_state", {})
    goals = _latest_context.get("goals", [])
    idx = _latest_context.get("current_goal_index", 0)
    current_goal = goals[idx] if idx < len(goals) else "None"

    return {
        "level": state.get("current_level"),
        "player": state.get("player_state"),
        "objects": state.get("objects"),
        "current_goal": current_goal,
        "last_simulator_prompt": _latest_context.get("last_simulator_prompt", ""),
        "last_simulator_response": _latest_context.get("last_simulator_response", ""),
    }


@app.get("/last_turn")
async def get_last_turn():
    """Alias for /status — easiest endpoint to paste when chatting with Grok."""
    return await get_status()


@app.get("/health")
async def health():
    return {"status": "ok", "service": "prompt-warrior-agent-bridge"}


if __name__ == "__main__":
    import uvicorn
    _safe_print("Starting Prompt Warrior Agent Bridge on http://localhost:8766")
    _safe_print("Best endpoints when chatting with Grok:")
    _safe_print("  GET  /status      → Clean readable status (paste this to Grok)")
    _safe_print("  GET  /last_turn   → Same as /status")
    _safe_print("  POST /command     → Submit simple command: {\"text\": \"go through the exit\"}")
    uvicorn.run("core.headless.bridge_server:app", host="127.0.0.1", port=8766, reload=True)
