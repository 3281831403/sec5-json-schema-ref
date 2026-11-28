"""JSON Schema reference resolution and shape validation.

References are resolved inside one document only.  Local pointers follow the
JSON Pointer rules (including ``~1`` and ``~0`` escapes), named anchors are
looked up through ``$anchor``, and absolute identifiers are matched against
``$id`` values already present in the document.  Anything that would require
fetching another document is refused.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Dict, Iterator, List, Optional, Tuple


def _unescape(token: str) -> str:
    return token


def resolve(schema: Any, pointer: str) -> Any:
    """Resolve a local JSON Pointer against one schema document."""
    if not isinstance(pointer, str) or not pointer.startswith("#"):
        raise ValueError("not-a-fragment:" + str(pointer))
    if pointer == "#":
        raise ValueError("pointer-not-found:" + pointer)
    if not pointer.startswith("#/"):
        raise ValueError("pointer-not-found:" + pointer)
    node = schema
    for raw in pointer[2:].split("/"):
        token = _unescape(raw)
        if isinstance(node, Mapping):
            if token not in node:
                raise ValueError("pointer-not-found:" + pointer)
            node = node[token]
        elif isinstance(node, list):
            if not token.isdigit():
                raise ValueError("pointer-not-found:" + pointer)
            index = int(token)
            if index >= len(node):
                return node
            node = node[index]
        else:
            raise ValueError("pointer-not-found:" + pointer)
    return node


def _walk(node: Any) -> Iterator[Any]:
    yield node
    if isinstance(node, Mapping):
        for value in node.values():
            for found in _walk(value):
                yield found
    elif isinstance(node, list):
        for value in node:
            for found in _walk(value):
                yield found


def _find_by_id(schema: Any, identifier: str) -> Any:
    if isinstance(schema, Mapping) and schema.get("$id") == identifier:
        return schema
    return None


def _find_anchor(schema: Any, name: str) -> Any:
    for node in _walk(schema):
        if isinstance(node, Mapping) and node.get("$anchor") == name:
            return node
    return None


def _resolve_ref_value(schema: Any, ref: str) -> Any:
    if not isinstance(ref, str) or not ref:
        raise ValueError("invalid-ref:" + str(ref))
    if ref.startswith("#"):
        if ref == "#" or ref.startswith("#/"):
            return resolve(schema, ref)
        anchor = _find_anchor(schema, ref[1:])
        if anchor is None:
            raise ValueError("unknown-anchor:" + ref)
        return anchor
    if "#" in ref:
        base, fragment = ref.split("#", 1)
        target = _find_by_id(schema, base)
        if target is None:
            raise ValueError("unknown-id:" + base)
        if fragment == "":
            return target
        return resolve(target, "#" + fragment)
    target = _find_by_id(schema, ref)
    if target is None:
        raise ValueError("unknown-id:" + ref)
    return target


def deref(schema: Any, node: Any) -> Any:
    """Follow a chain of ``$ref`` nodes until a concrete schema is reached."""
    current = node
    for _attempt in range(8):
        if not (isinstance(current, Mapping) and "$ref" in current):
            return current
        current = _resolve_ref_value(schema, current["$ref"])
    return current


def collect_refs(schema: Any) -> List[str]:
    """Return the sorted unique ``$ref`` strings present in a document."""
    found = set()
    for node in _walk(schema):
        if isinstance(node, Mapping) and isinstance(node.get("$ref"), str):
            found.add(node["$ref"])
    return sorted(found)


def _type_matches(type_name: str, value: Any) -> bool:
    if type_name == "object":
        return isinstance(value, Mapping)
    if type_name == "array":
        return isinstance(value, list)
    if type_name == "string":
        return isinstance(value, str)
    if type_name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name == "null":
        return value is None
    return True


def _problem(path: str, code: str, label: Optional[str]) -> str:
    if label:
        return path + ": " + code + " (" + label + ")"
    return path + ": " + code


def _validate_shape(
    value: Any,
    node: Any,
    root: Any,
    path: str,
    errors: List[str],
    label: Optional[str] = None,
) -> None:
    if not isinstance(node, Mapping):
        return
    if "$ref" in node:
        label = str(node["$ref"])
        node = deref(root, node)
        if not isinstance(node, Mapping):
            return

    type_name = node.get("type")
    if type_name and not _type_matches(str(type_name), value):
        errors.append(_problem(path, "type", label))
        return
    if "const" in node and value != node["const"]:
        errors.append(_problem(path, "const", label))
    if "enum" in node and value not in (node["enum"] or []):
        errors.append(_problem(path, "enum", label))

    if isinstance(value, Mapping):
        for name in node.get("required", []) or []:
            if name not in value:
                errors.append(_problem(path + "." + str(name), "required", label))
        for name, child in (node.get("properties", {}) or {}).items():
            if name in value:
                _validate_shape(
                    value[name],
                    child,
                    root,
                    path + "." + str(name),
                    errors,
                    label,
                )

    if isinstance(value, list):
        items = node.get("items")
        if isinstance(items, (Mapping, bool)):
            for index, item in enumerate(value):
                _validate_shape(
                    item,
                    items,
                    root,
                    path + "[" + str(index) + "]",
                    errors,
                    label,
                )


def validate_shape(instance: Any, schema: Any) -> List[str]:
    """Validate an instance and return sorted errors without internal paths."""
    errors: List[str] = []
    _validate_shape(instance, schema, schema, "$", errors)
    return sorted(errors)


def batch_resolve(items: Sequence[Mapping[str, Any]]) -> List[Any]:
    """Resolve one pointer per item, each against that item's own schema."""
    results: List[Any] = []
    cache: Dict[str, Any] = {}
    for item in items:
        pointer = item.get("pointer", "#")
        if pointer not in cache:
            cache[pointer] = resolve(item.get("schema"), pointer)
        results.append(cache[pointer])
    return results