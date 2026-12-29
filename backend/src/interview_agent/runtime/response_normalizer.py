"""Deterministic repair of a model's tool-argument JSON (standard library only).

Different OpenAI-compatible models wrap or slightly corrupt the arguments string
in the same few ways. The repair is deliberately narrow and ordered - code fence,
trailing comma, one balanced top-level object - and it never invents a field:
anything it cannot parse raises ``invalid_tool_arguments_json``.
"""
from __future__ import annotations

import json

CODE_FENCE = '```'


def _strip_fence(text: str) -> tuple[str, bool]:
    stripped = text.strip()
    if not stripped.startswith(CODE_FENCE):
        return text, False
    body = stripped[len(CODE_FENCE):]
    # Drop an optional language tag on the fence line (```json).
    first_newline = body.find('\n')
    if first_newline == -1:
        return text, False
    body = body[first_newline + 1:]
    closing = body.rfind(CODE_FENCE)
    if closing == -1:
        return text, False
    return body[:closing].strip(), True


def _strip_trailing_commas(text: str) -> tuple[str, bool]:
    """Remove a comma that directly precedes } or ] - never inside a string literal."""
    out = []
    changed = False
    in_string = escaped = False
    index = 0
    while index < len(text):
        char = text[index]
        if in_string:
            out.append(char)
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            out.append(char)
            index += 1
            continue
        if char == ',':
            look = index + 1
            while look < len(text) and text[look] in ' \t\r\n':
                look += 1
            if look < len(text) and text[look] in '}]':
                changed = True
                index += 1
                continue
        out.append(char)
        index += 1
    return ''.join(out), changed


def _extract_object(text: str) -> tuple[str | None, bool]:
    """The first balanced top-level {...}, ignoring braces inside strings."""
    start = None
    depth = 0
    in_string = escaped = False
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == '{':
            if depth == 0 and start is None:
                start = index
            depth += 1
        elif char == '}' and start is not None:
            depth -= 1
            if depth == 0:
                return text[start:index + 1], True
    return None, False


def normalize_json_object(raw) -> tuple[dict, list[str]]:
    """Return (object, repair markers). Every marker names one applied, safe repair."""
    if isinstance(raw, dict):
        return raw, []
    if not isinstance(raw, str):
        raise ValueError('invalid_tool_arguments_json')
    text = raw.strip()
    if not text:
        raise ValueError('invalid_tool_arguments_json')
    try:
        value = json.loads(text)
    except ValueError:
        pass
    else:
        if isinstance(value, dict):
            return value, []
        # A top-level array or scalar is not a tool-argument object.
        raise ValueError('invalid_tool_arguments_json')
    repairs = []
    fixed = text
    fixed_after, fenced = _strip_fence(fixed)
    if fenced:
        fixed = fixed_after
        repairs.append('code_fence')
    fixed_after, commas = _strip_trailing_commas(fixed)
    if commas:
        fixed = fixed_after
        repairs.append('trailing_comma')
    extracted, found = _extract_object(fixed)
    if found and extracted != fixed.strip():
        fixed = extracted
        repairs.append('extracted_object')
    try:
        value = json.loads(fixed)
    except ValueError:
        raise ValueError('invalid_tool_arguments_json') from None
    if not isinstance(value, dict):
        raise ValueError('invalid_tool_arguments_json')
    return value, repairs
