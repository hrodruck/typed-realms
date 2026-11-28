"""Unit tests for the pure / utility parts of repro_snapshot (Tier 4 headless foundation)."""

from pathlib import Path


from core.headless import repro_snapshot


def test_sanitize_command_slug():
    assert repro_snapshot.sanitize_command_slug("Look Around!") == "look-around"
    assert repro_snapshot.sanitize_command_slug("go through the exit") == "go-through-the-exit"
    assert repro_snapshot.sanitize_command_slug("") == "no-command"
    assert repro_snapshot.sanitize_command_slug("   ") == "command"
    long = "a" * 100
    slug = repro_snapshot.sanitize_command_slug(long, max_len=20)
    assert len(slug) <= 20


def test_make_repro_filename_format():
    ts = 1712345678.123
    name = repro_snapshot.make_repro_filename(7, "attack the slime", ts=ts)
    assert name.startswith("turn_007_")
    assert name.endswith("_attack-the-slime.json")
    assert "T" in name  # timestamp present


def test_get_repros_dir_creates(tmp_path: Path):
    target = tmp_path / "my_run"
    repros = repro_snapshot.get_repros_dir(target)
    assert repros.exists()
    assert repros.name == "repros"
    # Calling again is safe
    again = repro_snapshot.get_repros_dir(target)
    assert again == repros


# --- Tests exercising build_snapshot_dict (uses real engine fixtures) ---


def test_build_snapshot_dict_produces_expected_shape(orchestrator, session):
    """build_snapshot_dict should produce the canonical 4-key + I/O shape used by the tester."""
    import asyncio

    # Get the session into a known state
    asyncio.run(orchestrator.start_run(use_mock=True))
    asyncio.run(orchestrator.process_command("look around", use_mock=True))

    snap = repro_snapshot.build_snapshot_dict(
        turn=5,
        command="look around",
        session=session,
        orchestrator=orchestrator,
        extra={"captured_by": "test_harness", "reasoning_context": "integration test"},
    )

    # Core contract
    assert snap["version"] == 1
    assert snap["turn"] == 5
    assert snap["command"] == "look around"
    assert "state" in snap
    assert {"objects", "grid", "behaviors", "states"} <= set(snap["state"].keys())

    # No top-level player_view duplication (post-hygiene rule)
    assert "player_view" not in snap

    # I/O fields present
    assert "simulator_prompt" in snap
    assert "simulator_response" in snap

    # Metadata + extra
    assert snap["metadata"]["captured_by"] == "test_harness"
    assert "reasoning_context" in snap


def test_write_repro_snapshot_creates_file(orchestrator, session, tmp_path: Path):
    """write_repro_snapshot should create a properly named JSON file inside repros/."""
    import asyncio

    asyncio.run(orchestrator.start_run(use_mock=True))

    written = repro_snapshot.write_repro_snapshot(
        run_dir=tmp_path,
        turn=3,
        command="drink from fountain",
        session=session,
        orchestrator=orchestrator,
    )

    assert written.exists()
    assert written.parent.name == "repros"
    assert "turn_003_" in written.name
    assert written.suffix == ".json"

    # Should be valid JSON with the expected keys
    import json
    data = json.loads(written.read_text(encoding="utf-8"))
    assert data["command"] == "drink from fountain"
    assert "state" in data
