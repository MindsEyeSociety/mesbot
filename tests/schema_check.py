"""Tiny validator for the JSON-Schema subset used by tests/contracts/portal_schema.json.

Supports ``type`` (object, string), ``required``, ``properties``, ``minLength``, ``pattern`` and
``format: date`` (``YYYY-MM-DD``, a real calendar date). Kept dependency-free so the contract
tests need nothing beyond the locked requirements.
"""
import json
import re
from datetime import datetime
from pathlib import Path

SCHEMA_PATH = Path(__file__).resolve().parent / "contracts" / "portal_schema.json"


def load_schema():
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def validate(value, schema, path="$"):
    """Return a list of human-readable violations (empty when ``value`` conforms)."""
    errors = []
    kind = schema.get("type")
    if kind == "object":
        if not isinstance(value, dict):
            return [f"{path}: expected object, got {type(value).__name__}"]
        for name in schema.get("required", []):
            if name not in value:
                errors.append(f"{path}.{name}: required field missing")
        for name, sub in schema.get("properties", {}).items():
            if name in value:
                errors.extend(validate(value[name], sub, f"{path}.{name}"))
    elif kind == "string":
        if not isinstance(value, str):
            return [f"{path}: expected string, got {type(value).__name__}"]
        if len(value) < schema.get("minLength", 0):
            errors.append(f"{path}: shorter than minLength")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append(f"{path}: does not match pattern")
        if schema.get("format") == "date":
            try:
                datetime.strptime(value, "%Y-%m-%d")
            except ValueError:
                errors.append(f"{path}: not a real YYYY-MM-DD date")
    return errors


def conforms(value, schema):
    return not validate(value, schema)
