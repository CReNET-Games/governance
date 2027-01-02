"""Extendable code-validation rule registry and shared contracts.

To add a new validation rule:
  1. Create a module under `scripts/validators/` that calls `register_validator(...)`.
  2. Import that module at the bottom of this file so it auto-registers.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Callable

DECLARATION_SUFFIXES = (".d.ts", ".d.mts", ".d.cts")


@dataclass(frozen=True)
class CodeViolation:
    """Single deterministic code-validation finding."""

    rule_id: str
    path: str
    line: int
    end_line: int
    message: str
    snippet: str = ""

    def format_diagnostic(self) -> str:
        return f"{self.path}:{self.line}: [{self.rule_id}] {self.message}"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CodeValidator:
    """Registered static validation rule."""

    rule_id: str
    description: str
    extensions: tuple[str, ...]
    check_fn: Callable[[str, str], list[CodeViolation]]
    skip_declarations: bool = True
    skip_tests: bool = False


VALIDATORS: list[CodeValidator] = []


def register_validator(validator: CodeValidator) -> CodeValidator:
    """Register a validation rule in the global extendable validator registry."""
    VALIDATORS.append(validator)
    return validator


def supported_extensions() -> frozenset[str]:
    """Return the lowercase file extensions covered by registered validators."""
    exts: set[str] = set()
    for v in VALIDATORS:
        for ext in v.extensions:
            exts.add(ext.lower())
    return frozenset(exts)


def is_declaration_file(rel_path: str) -> bool:
    """Return True for TypeScript ambient declaration files (`.d.ts`, `.d.mts`, `.d.cts`)."""
    lower = rel_path.lower()
    return any(lower.endswith(suffix) for suffix in DECLARATION_SUFFIXES)


# Auto-register built-in validators.
from . import no_magic_string_literal as _no_magic_string_literal  # noqa: F401, E402
from . import no_string_literal_union as _no_string_literal_union  # noqa: F401, E402
