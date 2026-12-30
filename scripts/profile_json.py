"""Bound local JSON input and reject ambiguous or non-finite JSON values."""

import json
from math import isfinite


MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024
MAX_JSON_DEPTH = 64


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object field.")
        result[key] = value
    return result


def finite_number(value):
    number = float(value)
    if not isfinite(number):
        raise ValueError("Non-finite JSON number.")
    return number


def strict_json_loads(data):
    # GitHub and the snapshot writer use UTF-8. Bound nesting before the C
    # JSON decoder processes arbitrarily deep arrays or objects.
    if isinstance(data, bytes):
        data = data.decode("utf-8-sig")
    depth, quoted, escaped = 0, False, False
    for character in data:
        if quoted:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                quoted = False
        elif character == '"':
            quoted = True
        elif character in "[{":
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise ValueError("JSON nesting exceeds the profile limit.")
        elif character in "]}":
            depth -= 1
    try:
        return json.loads(data, object_pairs_hook=unique_object, parse_float=finite_number,
                          parse_constant=finite_number)
    except RecursionError as error:
        raise ValueError("JSON nesting exceeds the parser limit.") from error


def read_json_file(path):
    with path.open("rb") as file:
        data = file.read(MAX_SNAPSHOT_BYTES + 1)
    if len(data) > MAX_SNAPSHOT_BYTES:
        raise ValueError("Profile JSON exceeds the input size limit.")
    return strict_json_loads(data)
