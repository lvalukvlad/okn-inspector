from __future__ import annotations

import pytest

from okn_core.json_utils import JSONParseError, parse_json_object


def test_parse_plain_json() -> None:
    assert parse_json_object('{"a": 1}') == {"a": 1}


def test_parse_code_fence() -> None:
    text = '```json\n{"a": 1, "b": "текст"}\n```'
    assert parse_json_object(text) == {"a": 1, "b": "текст"}


def test_parse_json_with_surrounding_text() -> None:
    text = 'Вот результат:\n{"objects": []}\nГотово.'
    assert parse_json_object(text) == {"objects": []}


def test_parse_invalid_json() -> None:
    with pytest.raises(JSONParseError):
        parse_json_object("это не JSON")


def test_parse_array_is_rejected() -> None:
    with pytest.raises(JSONParseError):
        parse_json_object("[1, 2, 3]")
