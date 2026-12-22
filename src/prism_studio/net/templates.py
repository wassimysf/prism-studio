"""Fill ``{{placeholders}}`` in URLs, headers and JSON bodies, and read values by path."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import quote

from prism_studio.core.errors import Invalid

PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]{0,60})\s*\}\}")


def placeholders(value: Any) -> set[str]:
    if isinstance(value, str):
        return set(PLACEHOLDER.findall(value))
    if isinstance(value, Mapping):
        return set().union(*(placeholders(k) | placeholders(v) for k, v in value.items()), set())
    if isinstance(value, list):
        return set().union(*(placeholders(v) for v in value), set())
    return set()


def fill_text(template: str, values: Mapping[str, Any], *, escape: Callable[[str], str] = str) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in values:
            raise Invalid(f"No value was given for {{{{{name}}}}}.")
        return escape(str(values[name]))

    return PLACEHOLDER.sub(replace, template)


def fill_url(template: str, values: Mapping[str, Any]) -> str:
    """Values are percent-encoded, so they can never change the host or add a path segment."""
    return fill_text(template, values, escape=lambda text: quote(text, safe=""))


def fill(template: Any, values: Mapping[str, Any]) -> Any:
    """Fill a JSON structure. A string that is only a placeholder keeps the value's own type."""
    if isinstance(template, str):
        whole = PLACEHOLDER.fullmatch(template.strip())
        if whole and whole.group(1) in values:
            return values[whole.group(1)]
        return fill_text(template, values)
    if isinstance(template, Mapping):
        return {str(k): fill(v, values) for k, v in template.items()}
    if isinstance(template, list):
        return [fill(v, values) for v in template]
    return template


_MISSING = object()


def read_path(document: Any, path: str, default: Any = _MISSING) -> Any:
    """Read ``choices.0.message.content`` style paths. An empty path is the whole document."""
    current = document
    for part in [p for p in path.replace("[", ".").replace("]", "").split(".") if p]:
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        elif isinstance(current, list) and re.fullmatch(r"-?\d+", part) and -len(current) <= int(part) < len(current):
            current = current[int(part)]
        elif default is not _MISSING:
            return default
        else:
            raise Invalid(f"The reply has nothing at “{path}” (stopped at “{part}”).")
    return current
