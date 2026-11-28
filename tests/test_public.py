"""Public smoke tests for JSON Schema reference handling."""

from __future__ import annotations

import pytest

from jsref import batch_resolve, collect_refs, resolve, validate_shape


def test_boolean_false_schema_rejects_everything() -> None:
    assert validate_shape(1, False) == ["$: false-schema"]
    assert validate_shape({"a": 1}, True) == []


def test_batch_items_do_not_share_a_resolution() -> None:
    items = [
        {"schema": {"title": "one"}, "pointer": "#"},
        {"schema": {"title": "two"}, "pointer": "#"},
    ]
    assert batch_resolve(items) == [{"title": "one"}, {"title": "two"}]


def test_hash_alone_is_the_document_root() -> None:
    schema = {"type": "object", "properties": {"id": {"type": "integer"}}}
    assert resolve(schema, "#") is schema


def test_array_index_out_of_range_is_an_error() -> None:
    schema = {"definitions": {"ids": [1, 2]}}
    with pytest.raises(ValueError, match="index-out-of-range"):
        resolve(schema, "#/definitions/ids/5")


def test_error_messages_do_not_expose_internal_references() -> None:
    schema = {
        "$ref": "#/definitions/secret",
        "definitions": {
            "secret": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
            }
        },
    }
    assert collect_refs(schema) == ["#/definitions/secret"]
    assert validate_shape({"name": 5}, schema) == ["$.name: type"]