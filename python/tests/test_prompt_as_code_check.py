"""Checker findings: errors, warnings, and the static-guard near-miss."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.prompt_as_code.check import check_level, check_paths, finding_records, main, object_writers

LEVELS = Path(__file__).resolve().parents[1] / "levels"


def _level(**overrides) -> dict:
    level = {
        "Behaviors": {
            "Capture": "Take the piece.",
            "Removal": "See Capture and leave a Remnant.",
        },
        "Objects": {"PlayerBody": {"state": "here"}},
        "Glossary": {
            "Capture": {"definition": "a capture", "role": "notes", "invariants": []},
            "Remnant": {"definition": "what remains", "role": "notes", "invariants": []},
            "Unused": {"definition": "nobody uses this", "role": "notes", "invariants": []},
        },
        "RuleContracts": {
            "Capture": {"When": "always", "Prescribes": ["Capture"]},
            "Removal": {"When": "when something is taken", "Prescribes": ["Remnant"]},
            "Ghost": {"When": "always", "Prescribes": []},
        },
    }
    level.update(overrides)
    return level


def _where(level: dict, severity: str) -> set[str]:
    return {item.where for item in check_level(level) if item.severity == severity}


def test_errors_cover_unknown_prescribes_duplicate_owner_and_missing_rule():
    level = _level()
    level["RuleContracts"]["Capture"]["Prescribes"] = ["Capture", "Nope"]
    level["RuleContracts"]["Removal"]["Prescribes"] = ["Capture"]
    findings = check_level(level)
    errors = [item for item in findings if item.severity == "error"]
    messages = " ".join(item.message for item in errors)
    assert "Nope" in messages
    assert "more than one rule" in messages
    assert any(item.where == "Ghost" for item in errors)


def test_shared_marker_is_rejected_and_does_not_excuse_two_owners():
    level = _level()
    level["Glossary"]["Capture"]["shared"] = True
    level["RuleContracts"]["Removal"]["Prescribes"] = ["Capture"]
    errors = [item for item in check_level(level) if item.severity == "error"]
    messages = " ".join(item.message for item in errors)
    assert "more than one rule" in messages
    assert "not allowed" in messages
    assert "shared" in messages


def test_two_rules_writing_one_object_is_an_ownership_error():
    level = _level()
    level["Objects"]["MatchStatus"] = {"state": "in progress"}
    level["Behaviors"]["Capture"] = "Set MatchStatus.state to 'checkmate'."
    level["Behaviors"]["Removal"] = "Set MatchStatus.state to 'stalemate'."
    errors = [item for item in check_level(level) if item.severity == "error" and item.where == "MatchStatus"]
    assert len(errors) == 1
    assert "Capture" in errors[0].message and "Removal" in errors[0].message


def test_reading_an_object_or_naming_an_update_is_not_a_write():
    level = _level()
    level["Objects"]["MatchStatus"] = {"state": "in progress"}
    level["Objects"]["ChessClock"] = {"state": "Active side: White"}
    level["Behaviors"]["Capture"] = "Read MatchStatus.state. While MatchStatus says the game is in progress, wait."
    level["Behaviors"]["Removal"] = "A ChessClock update sends its state. Do not set MatchStatus."
    messages = " ".join(item.message for item in check_level(level) if item.severity == "error")
    assert "MatchStatus" not in messages
    assert "ChessClock" not in messages


def test_prescribing_an_object_is_ownership_and_an_unknown_name_is_still_an_error():
    level = _level()
    level["Objects"]["ChessClock"] = {"state": "Active side: White"}
    level["RuleContracts"]["Capture"]["Prescribes"] = ["ChessClock"]
    level["RuleContracts"]["Removal"]["Prescribes"] = ["ChessClock", "Nope"]
    errors = [item for item in check_level(level) if item.severity == "error"]
    messages = " ".join(item.message for item in errors)
    assert any(item.where == "ChessClock" and "more than one rule" in item.message for item in errors)
    assert "Nope" in messages


def test_missing_contract_is_a_warning_and_prose_when_is_not_an_error():
    level = _level()
    level["Behaviors"]["Loose"] = "Just do it."
    findings = check_level(level)
    assert any(item.severity == "warning" and item.where == "Loose" for item in findings)
    assert not any("unparseable" in item.message.lower() for item in findings)
    assert not any(
        item.severity == "error" and "when something is taken" in item.message for item in findings
    )


def test_entailment_keeps_a_gap_and_drops_a_sentence_that_is_not_in_the_rule():
    from core.prompt_as_code.llm_check import _filter_entailment, plan_entailment_units

    material = {
        "concept": "Capture",
        "invariant": "A king is never captured.",
        "owned": True,
        "rules": [{"rule": "Capture", "when": "always", "text": "Take the piece."}],
    }
    invented = _filter_entailment("Capture", material, json.dumps({
        "guaranteed": True,
        "rule": "Capture",
        "invariant": "A king is never captured.",
        "sentence": "not in the rule",
    }))
    assert len(invented) == 1
    assert "does not guarantee" in invented[0].explanation
    assert invented[0].sentence == ""
    quoted = _filter_entailment("Capture", material, json.dumps({
        "guaranteed": True,
        "rule": "Capture",
        "invariant": "A king is never captured.",
        "sentence": "Take the piece.",
    }))
    assert quoted == []
    mixed = _filter_entailment("Capture", material, json.dumps({
        "guaranteed": True,
        "rule": "Capture",
        "invariant": "A king is never captured.",
        "sentence": "Take the piece.",
        "sentences": ["not in the rule"],
    }))
    assert len(mixed) == 1
    assert mixed[0].sentence == ""
    several = _filter_entailment("Capture", {
        **material,
        "owned": False,
        "rules": [{"rule": "Capture", "when": "always", "text": "Take the piece. Leave the king."}],
    }, json.dumps({
        "guaranteed": True,
        "rule": "Capture",
        "invariant": "A king is never captured.",
        "sentence": "Take the piece.",
        "sentences": ["Leave the king."],
    }))
    assert len(several) == 1
    assert several[0].sentence == "Take the piece.\nLeave the king."

    level = {
        "Behaviors": {"Capture": "Take the piece.", "Other": "Nobody owns this."},
        "Glossary": {
            "Capture": {
                "definition": "a capture",
                "invariants": ["A king is never captured.", "Another invariant."],
            },
            "Loose": {"definition": "loose", "invariants": ["Nobody owns this."]},
        },
        "RuleContracts": {"Capture": {"When": "always", "Prescribes": ["Capture"]}},
    }
    first = {key for _unit, key in plan_entailment_units(level, "fake-model")}
    level["Glossary"]["Capture"]["invariants"] = ["A king is never captured.", "Changed invariant."]
    second = {key for _unit, key in plan_entailment_units(level, "fake-model")}
    assert len(first) == 3
    assert len(first & second) == 2


def test_old_quando_contract_warns_about_the_unknown_key():
    level = _level()
    level["RuleContracts"]["Removal"] = {"Quando": "never", "Prescribes": ["Remnant"]}
    level["Glossary"]["Remnant"]["Prescrbes"] = "typo"
    findings = [
        item for item in check_level(level)
        if item.severity == "warning" and item.message.startswith("Unknown ")
    ]
    assert any(item.where == "Removal" and "Quando" in item.message for item in findings)
    assert any(item.where == "Remnant" and "Prescrbes" in item.message for item in findings)
    assert not any(item.severity == "error" and "Quando" in item.message for item in check_level(level))


def test_portuguese_contract_keys_are_ignored():
    level = _level()
    level["RuleContracts"]["Removal"] = {"Quando": "never", "Prescreve": ["Capture"]}
    messages = " ".join(item.message for item in check_level(level))
    assert "never" not in messages
    assert "more than one rule" not in messages


def test_when_near_miss_and_terms_in_when_text():
    level = _level()
    level["RuleContracts"]["Removal"] = {
        "When": "when the mode is tik",
        "Prescribes": ["Remnant"],
    }
    level["Behaviors"]["Removal"] = "Leave it."
    findings = check_level(level)
    assert not any("close to the static guard" in item.message for item in findings)
    level["RuleContracts"]["Removal"]["When"] = "alwasy"
    findings = check_level(level)
    assert any("alwasy" in item.message and "always" in item.message for item in findings)
    level["RuleContracts"]["Removal"]["When"] = "nevr"
    findings = check_level(level)
    assert any("nevr" in item.message and "never" in item.message for item in findings)

    level["RuleContracts"]["Removal"]["When"] = "when the moved piece is a Widget"
    findings = check_level(level)
    assert any("Widget" in item.message and item.where == "Removal" for item in findings)
    assert not any("close to the static guard" in item.message for item in findings)


def test_a_mentioned_concept_does_not_need_an_owner():
    level = _level()
    level["Glossary"]["Witness"] = {
        "definition": "a witness",
        "role": "notes",
        "invariants": ["A witness stays."],
    }
    level["Behaviors"]["Removal"] = "See Capture and leave a Remnant. A Witness watches."
    findings = check_level(level)
    assert not any(item.where == "Witness" and item.severity == "error" for item in findings)
    assert not any(item.where == "Witness" and "Dead concept" in item.message for item in findings)
    level["RuleContracts"]["Capture"]["Prescribes"] = ["Capture", "Witness"]
    level["Behaviors"]["Removal"] = "See Capture and leave a Remnant."
    findings = check_level(level)
    assert not any(item.where == "Witness" and "Dead concept" in item.message for item in findings)
    level["RuleContracts"]["Capture"]["Prescribes"] = ["Capture"]
    findings = check_level(level)
    assert any(item.where == "Witness" and item.severity == "warning" and "Dead concept" in item.message for item in findings)


def test_alias_dead_concept_closed_list_and_rule_name():
    level = _level()
    level["Glossary"]["ActiveSide"] = {
        "definition": "whose turn",
        "role": "notes",
        "invariants": [],
    }
    level["Glossary"]["SideToMoveLine"] = {
        "definition": "the trailer line",
        "role": "notes",
        "invariants": [],
    }
    level["Behaviors"]["Removal"] = "See Capture. Use the side to move line, not ActiveSede."
    level["RuleContracts"]["Removal"]["Prescribes"] = ["Remnant"]
    level["Glossary"]["Palette"] = {
        "definition": "values: red, blue, green",
        "role": "notes",
        "invariants": [],
    }
    findings = check_level(level)
    messages = [item.message for item in findings]
    assert any("side to move line" in message and "SideToMoveLine" in message for message in messages)
    assert any("ActiveSede" in message for message in messages)
    assert any(item.where == "Unused" and "Dead concept" in item.message for item in findings)
    assert any(item.where == "Palette" and "closed list" in item.message for item in findings)
    assert any("mentions rule Capture" in item.message for item in findings)


@pytest.mark.asyncio
async def test_register_reports_checker_findings_and_still_saves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from httpx import ASGITransport, AsyncClient

    import core.main as main_module
    from core.api.behaviors_moderation import ModerationResult

    monkeypatch.setattr(main_module, "GAME_CLIENT_TOKEN", None)
    monkeypatch.setenv("PROMPT_AS_CODE_ANALYSIS_CACHE_DIR", str(tmp_path))

    async def approve(behaviors, on_usage=None):
        return ModerationResult(approved=True, reason="")

    monkeypatch.setattr(main_module, "moderate_behaviors", approve)
    body = {
        "level_name": "checker_room",
        "Behaviors": {
            "Checkmate": "Set MatchStatus.state to 'checkmate'.",
            "Stalemate": "Set MatchStatus.state to 'stalemate'.",
        },
        "Objects": {
            "PlayerBody": {"z_index": 500, "in_grid": True, "state": "ok", "sprite_description": "knight"},
            "Floor": {"z_index": 10, "in_grid": True, "state": "stone", "sprite_description": "floor"},
            "MatchStatus": {"z_index": 0, "in_grid": False, "state": "in progress", "sprite_description": ""},
        },
        "Grid": [["Floor;PlayerBody", "Floor"]],
        "InitialMessage": "Room.",
        "PlayerInstructions": "",
        "Entrypoint": False,
        "Glossary": {},
        "RuleContracts": {
            "Checkmate": {"When": "always", "Prescribes": []},
            "Stalemate": {"When": "always", "Prescribes": []},
        },
    }
    transport = ASGITransport(app=main_module.app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        response = await client.post(f"/sessions/{sid}/levels/register", json=body)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True
    assert "checker" not in payload
    from core.prompt_as_code.log import findings_path
    saved = findings_path("checker_room")
    assert saved.is_file()
    assert any(
        item.get("where") == "MatchStatus" and item.get("severity") == "error"
        for item in json.loads(saved.read_text(encoding="utf-8"))["findings"]
    )


def test_cli_exits_nonzero_only_for_errors(tmp_path: Path):
    good = tmp_path / "good.json"
    good.write_text(json.dumps(_level(RuleContracts={
        "Capture": {"When": "always", "Prescribes": ["Capture"]},
        "Removal": {"When": "always", "Prescribes": ["Remnant"]},
    }, Glossary={
        "Capture": {"definition": "a capture", "role": "n", "invariants": []},
        "Remnant": {"definition": "what remains", "role": "n", "invariants": []},
    }, Behaviors={
        "Capture": "Take it.",
        "Removal": "Leave it.",
    })), encoding="utf-8")
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"Behaviors": {"A": "x"}, "RuleContracts": {"Missing": {}}}), encoding="utf-8")
    assert main([str(good)]) == 0
    assert main([str(bad)]) == 1
    chess = next(iter(check_paths([LEVELS / "03_chess.json"]).values()))
    assert chess == []
    writers = object_writers(json.loads((LEVELS / "03_chess.json").read_text(encoding="utf-8")))
    assert writers["MatchStatus"] == ["MatchResult"]
    assert "Checkmate" not in writers["MatchStatus"]
    assert "Stalemate" not in writers["MatchStatus"]
    assert writers["ChessClock"] == ["ChessTurnSystem"]
    assert writers["CheckStatus"] == ["Check"]
