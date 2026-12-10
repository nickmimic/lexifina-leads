"""JSON extraction and schema prompt for vendors without native structured output."""
from __future__ import annotations

from lexifina.claude import extract_json, json_instruction
from lexifina.models import TriageL1


def test_extract_json_plain():
    assert extract_json('{"applies": true, "reason": "ok"}') == \
        '{"applies": true, "reason": "ok"}'


def test_extract_json_strips_code_fence():
    text = 'Here you go:\n```json\n{"applies": false, "reason": "no"}\n```\nThanks'
    assert extract_json(text).startswith('{"applies"')


def test_extract_json_handles_prose_around_object():
    text = 'Sure. {"applies": true, "reason": "the cite is applied"} Hope that helps.'
    assert extract_json(text) == '{"applies": true, "reason": "the cite is applied"}'


def test_extract_json_ignores_braces_inside_strings():
    text = '{"reason": "uses {curly} braces", "applies": true}'
    assert extract_json(text) == text


def test_extract_json_survives_truncated_reply():
    text = '{"applies": true, "reason": "unterminated'
    assert extract_json(text).endswith("unterminated")


def test_json_instruction_names_every_field():
    prompt = json_instruction(TriageL1)
    assert '"applies"' in prompt and '"reason"' in prompt
    assert "nothing else" in prompt
