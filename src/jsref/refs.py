"""JSON Schema reference resolution and shape validation.

References are resolved inside one document only.  Local pointers follow the
JSON Pointer rules (including ``~1`` and ``~0`` escapes), named anchors are
looked up through ``$anchor``, and absolute identifiers are matched against
``$id`` values already present in the document.  Anything that would require
fetching another document is refused.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Iterator, List
from urllib.parse import urljoin

_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")


def _unescape(token: str) -> str:
    # RFC 6901 order matters: ``~1`` first, then ``~0``.
    return token.replace("~1", "/").replace("~0", "~")


def resolve(schema: Any, pointer: str) -> Any:
    """Resolve a local JSON Pointer against one schema document."""
    if not isinstance(pointer, str) or not pointer.startswith("#"):
        raise ValueError("not-a-fragment:" + str(pointer))
    if pointer == "#":
        return schema
    if not pointer.startswith("#/"):
        raise ValueError("pointer-not-found (invalid-fragment): " + pointer)
    node = schema
    for raw in pointer[2:].split("/"):
        token = _unescape(raw)
        if isinstance(node, Mapping):
            if token not in node:
                raise ValueError("pointer-not-found: " + pointer)
            node = node[token]
        elif isinstance(node, list):
            if not (token.isascii() and token.isdigit()):
                raise ValueError("pointer-not-found (invalid-index): " + pointer)
            index = int(token)
            if index >= len(node):
                raise ValueError("index-out-of-range: " + pointer)
            node = node[index]
        else:
            raise ValueError("pointer-not-found: " + pointer)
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


def _id_entries(schema: Any) -> List[Any]:
    """Collect ``(resolved_id, raw_id, node)`` for every ``$id`` in the document.

    A nested ``$id`` may be relative, so it is joined against the base URI of
    the enclosing schema instead of being treated as an opaque string.
    """
    entries: List[Any] = []

    def visit(node: Any, base: str) -> None:
        if isinstance(node, Mapping):
            raw = node.get("$id")
            current = base
            if isinstance(raw, str):
                resolved = urljoin(base, raw)
                entries.append((resolved, raw, node))
                current = resolved
            for value in node.values():
                visit(value, current)
        elif isinstance(node, list):
            for value in node:
                visit(value, base)

    visit(schema, "")
    return entries


def _find_by_id(schema: Any, identifier: str) -> Any:
    entries = _id_entries(schema)
    candidates = {identifier}
    root_base = ""
    for resolved, _raw, node in entries:
        if node is schema:
            root_base = resolved
            break
    if root_base:
        candidates.add(urljoin(root_base, identifier))
    for resolved, raw, node in entries:
        if resolved in candidates or raw in candidates:
            return node
    return None


def _find_anchor(schema: Any, name: str) -> Any:
    for node in _walk(schema):
        if isinstance(node, Mapping) and node.get("$anchor") == name:
            return node
    return None


def _resolve_fragment(target: Any, fragment: str) -> Any:
    if fragment == "":
        return target
    if fragment.startswith("/"):
        return resolve(target, "#" + fragment)
    anchor = _find_anchor(target, fragment)
    if anchor is None:
        raise ValueError("unknown-anchor: #" + fragment)
    return anchor


def _is_external(base: str) -> bool:
    if base.startswith("//"):
        return True
    match = _SCHEME_RE.match(base)
    return match is not None


def _resolve_ref_value(schema: Any, ref: Any) -> Any:
    if not isinstance(ref, str) or not ref:
        raise ValueError("invalid-ref:" + str(ref))
    if ref.startswith("#"):
        if ref == "#":
            return schema
        if ref.startswith("#/"):
            return resolve(schema, ref)
        anchor = _find_anchor(schema, ref[1:])
        if anchor is None:
            raise ValueError("unknown-anchor: " + ref)
        return anchor
    base, has_fragment, fragment = ref.partition("#")
    target = schema if not base else _find_by_id(schema, base)
    if target is None:
        # Nothing in the document carries this identifier.  If the reference
        # names a scheme (http, https, file, ...) or is protocol-relative it
        # would require fetching another document, which is always refused.
        if _is_external(base):
            raise ValueError("external-ref-refused: " + ref)
        raise ValueError("unknown-id: " + base)
    if has_fragment:
        return _resolve_fragment(target, fragment)
    return target


def deref(schema: Any, node: Any) -> Any:
    """Follow a chain of ``$ref`` nodes until a concrete schema is reached."""
    current = node
    seen = set()
    while isinstance(current, Mapping) and "$ref" in current:
        ref = current["$ref"]
        marker = ref if isinstance(ref, str) else repr(ref)
        if marker in seen:
            raise ValueError(
                "reference-cycle: circular-reference loop at " + marker
            )
        seen.add(marker)
        current = _resolve_ref_value(schema, ref)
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


def _json_equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        if left.keys() != right.keys():
            return False
        return all(_json_equal(left[key], right[key]) for key in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _json_equal(a, b) for a, b in zip(left, right)
        )
    return type(left) is type(right) and left == right


def _problem(path: str, code: str) -> str:
    return path + ": " + code


def _validate_shape(
    value: Any,
    node: Any,
    root: Any,
    path: str,
    errors: List[str],
) -> None:
    # Boolean schemas are meaningful: ``True`` accepts anything, ``False``
    # rejects anything.  This applies at any nesting depth.
    if node is True:
        return
    if node is False:
        errors.append(_problem(path, "false-schema"))
        return
    if not isinstance(node, Mapping):
        return
    if "$ref" in node:
        resolved = deref(root, node)
        _validate_shape(value, resolved, root, path, errors)
        return

    matched = True
    type_name = node.get("type")
    if type_name is not None:
        names = type_name if isinstance(type_name, list) else [type_name]
        matched = any(_type_matches(str(name), value) for name in names)
        if not matched:
            errors.append(_problem(path, "type"))

    # Each ``allOf`` branch applies independently, references included.
    all_of = node.get("allOf")
    if isinstance(all_of, list):
        for branch in all_of:
            _validate_shape(value, branch, root, path, errors)

    if "const" in node and not _json_equal(value, node["const"]):
        errors.append(_problem(path, "const"))
    enum_values = node.get("enum")
    if isinstance(enum_values, list) and not any(
        _json_equal(value, candidate) for candidate in enum_values
    ):
        errors.append(_problem(path, "enum"))

    if not matched:
        return

    if isinstance(value, Mapping):
        required = node.get("required")
        if isinstance(required, list):
            for name in required:
                if name not in value:
                    errors.append(_problem(path + "." + str(name), "required"))
        properties = node.get("properties")
        if isinstance(properties, Mapping):
            for name, child in properties.items():
                if name in value:
                    _validate_shape(
                        value[name],
                        child,
                        root,
                        path + "." + str(name),
                        errors,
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
                )


def validate_shape(instance: Any, schema: Any) -> List[str]:
    """Validate an instance and return sorted errors without internal paths."""
    errors: List[str] = []
    _validate_shape(instance, schema, schema, "$", errors)
    return sorted(errors)


def batch_resolve(items: Sequence[Mapping[str, Any]]) -> List[Any]:
    """Resolve one pointer per item, each against that item's own schema."""
    results: List[Any] = []
    for item in items:
        schema = item.get("schema")
        pointer = item.get("pointer", "#")
        # Resolve strictly against this item's own document; no cache or
        # result may cross item boundaries.
        results.append(resolve(schema, pointer))
    return results
