"""Unit tests for scripts/validators/__init__.py and scripts/validators/no_string_literal_union.py."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import validators  # noqa: E402
from validators import no_magic_string_literal, no_string_literal_union  # noqa: E402


def test_registry_autoregisters_builtin_validator():
    rule_ids = [v.rule_id for v in validators.VALIDATORS]
    assert "no-string-literal-union" in rule_ids
    assert "no-magic-string-literal" in rule_ids
    exts = validators.supported_extensions()
    assert {".ts", ".tsx", ".mts", ".cts", ".py"}.issubset(exts)


@pytest.mark.parametrize(
    ("rel_path", "expected"),
    [
        ("src/types.d.ts", True),
        ("src/TYPES.D.TS", True),
        ("src/types.d.mts", True),
        ("src/types.d.cts", True),
        ("src/types.ts", False),
        ("src/App.tsx", False),
    ],
)
def test_is_declaration_file(rel_path: str, expected: bool):
    assert validators.is_declaration_file(rel_path) is expected


def test_code_violation_formatting_and_to_dict():
    v = validators.CodeViolation(
        rule_id="demo-rule",
        path="src/a.ts",
        line=10,
        end_line=12,
        message="Fix this",
        snippet="type X = 'a' | 'b';",
    )
    assert v.format_diagnostic() == "src/a.ts:10: [demo-rule] Fix this"
    assert v.to_dict() == {
        "rule_id": "demo-rule",
        "path": "src/a.ts",
        "line": 10,
        "end_line": 12,
        "message": "Fix this",
        "snippet": "type X = 'a' | 'b';",
    }


def test_register_validator_adds_custom_rule():
    saved = list(validators.VALIDATORS)
    try:
        custom = validators.CodeValidator(
            rule_id="custom-test-rule",
            description="Test rule",
            extensions=(".py",),
            check_fn=lambda path, src: [],
        )
        returned = validators.register_validator(custom)
        assert returned is custom
        assert custom in validators.VALIDATORS
        assert ".py" in validators.supported_extensions()
    finally:
        validators.VALIDATORS[:] = saved


@pytest.mark.parametrize(
    ("source", "expected_count"),
    [
        pytest.param("export type Role = 'a' | 'b';", 1, id="single_line_export"),
        pytest.param("type Role = 'a' | 'b'", 1, id="asi_no_semicolon"),
        pytest.param("export type Role =\n  | 'quiz'\n  | 'caelum'\n  | 'tnt';", 1, id="multiline_leading_pipe"),
        pytest.param("export type Role = 'a' | 'b' | null | undefined;", 1, id="nullable_union"),
        pytest.param("export type Role = ('a' | 'b') | null;", 1, id="grouped_parens_nullable"),
        pytest.param("type Role = (('a' | 'b'));", 1, id="double_grouped_parens"),
        pytest.param("type Box<T = () => void> = 'a' | 'b';", 1, id="generic_arrow_default"),
        pytest.param("const r = /['\"]/;\nconst s = `${'{'}`;\nexport type Role = 'a' | 'b';", 1, id="regex_and_template_before"),
        pytest.param("export declare type Role = 'a' | 'b';", 0, id="declare_type"),
        pytest.param("declare global { type Role = 'a' | 'b'; }", 0, id="declare_global"),
        pytest.param("declare namespace Foo { type Role = 'a' | 'b'; }", 0, id="declare_namespace"),
        pytest.param(
            "export const Role = { A: 'a', B: 'b' } as const;\nexport type Role = typeof Role[keyof typeof Role];",
            0,
            id="pojo_as_const",
        ),
        pytest.param("export enum Role { A = 'a', B = 'b' }", 0, id="ts_enum"),
        pytest.param("export interface Fighter { type: 'Fighter'; }", 0, id="discriminated_interface"),
        pytest.param("export type ApiPath = `/api/${string}` | `/v2/${string}`;", 0, id="template_literal_pattern"),
        pytest.param("export type Single = 'only';", 0, id="single_literal"),
        pytest.param("export type Mixed = 'a' | number;", 0, id="mixed_union"),
        pytest.param("import type { Foo } from './bar';", 0, id="import_type"),
        pytest.param("obj.type = 'a';", 0, id="property_access_type"),
        pytest.param("export type Role = 'a' | 'b'; // crenet-ignore: no-string-literal-union", 0, id="inline_ignore"),
        pytest.param("// crenet-ignore: all\nexport type Role = 'a' | 'b';", 0, id="prev_line_ignore"),
        pytest.param("type A = 'a' | 'b'\n  & Foo;", 0, id="non_terminated_intersection"),
    ],
)
def test_check_no_string_literal_unions(source: str, expected_count: int):
    found = no_string_literal_union.check_no_string_literal_unions("src/a.ts", source)
    assert len(found) == expected_count, found
    for v in found:
        assert v.rule_id == "no-string-literal-union"
        assert "or runtime `enum`" not in v.message


@pytest.mark.parametrize(
    ("rel_path", "source", "expected_min"),
    [
        pytest.param(
            "src/a.py",
            "def f(h):\n  if h == 'claude': return 1\ndef g(h):\n  if h == 'claude': return 2\n",
            1,
            id="py_repeated_eq",
        ),
        pytest.param(
            "src/a.py",
            "def f(h):\n  if h == 'claude': return 1\n  if h == 'cursor': return 2\n",
            1,
            id="py_multibranch_if",
        ),
        pytest.param(
            "src/a.py",
            "def f(h):\n  match h:\n    case 'alpha': return 1\n    case 'beta': return 2\n",
            1,
            id="py_match_case",
        ),
        pytest.param(
            "src/a.py",
            "def f(args):\n  for k in ('prompt', 'Prompt', 'brief'):\n    pass\n",
            1,
            id="py_inline_for_tuple",
        ),
        pytest.param(
            "src/a.py",
            "def f(k):\n  return k in {'alpha', 'beta', 'gamma'}\n",
            1,
            id="py_inline_in_set",
        ),
        pytest.param(
            "src/a.py",
            "def f(d):\n  return d.get('CommandLine')\ndef g(d):\n  return d['CommandLine']\n",
            1,
            id="py_dict_key_cross_fn",
        ),
        pytest.param(
            "src/a.py",
            "def f(h):\n  return h == 'only_once'\n",
            0,
            id="py_single_eq_allowed",
        ),
        pytest.param(
            "src/a.py",
            "KEYS = ('prompt', 'Prompt', 'brief')\ndef f(args):\n  for k in KEYS:\n    pass\n",
            0,
            id="py_module_const_tuple_allowed",
        ),
        pytest.param(
            "src/a.py",
            "# crenet-ignore-file: no-magic-string-literal\ndef f(h):\n  return h == 'claude' or h == 'claude'\n",
            0,
            id="py_file_ignore",
        ),
        pytest.param(
            "src/a.py",
            "def f(h):\n  # crenet-ignore: no-magic-string-literal\n  if h == 'claude': return 1\n  return h == 'claude'\n",
            0,
            id="py_line_ignore",
        ),
        pytest.param(
            "src/a.ts",
            "function f(h: string) { if (h === 'claude') return 1; if (h === 'claude') return 2; }",
            1,
            id="ts_repeated_eq",
        ),
        pytest.param(
            "src/a.ts",
            "function f(h: string) { switch (h) { case 'quiz': return 1; case 'caelum': return 2; } }",
            1,
            id="ts_switch_case",
        ),
        pytest.param(
            "src/a.ts",
            "function f(k: string) { return ['alpha', 'beta', 'gamma'].includes(k); }",
            1,
            id="ts_inline_includes",
        ),
        pytest.param(
            "src/a.ts",
            "function f() { for (const k of ['alpha', 'beta', 'gamma']) {} }",
            1,
            id="ts_inline_for_of",
        ),
        pytest.param(
            "src/a.ts",
            "function f() { return new Set(['alpha', 'beta', 'gamma']); }",
            1,
            id="ts_inline_new_set",
        ),
        pytest.param(
            "src/a.ts",
            "function f(m: any) { return m.get('CommandLine'); }\nfunction g(m: any) { return m['CommandLine']; }",
            1,
            id="ts_dict_key_cross_fn",
        ),
        pytest.param(
            "src/a.ts",
            "function f(x: unknown) { return typeof x === 'string' && typeof x === 'number'; }",
            0,
            id="ts_typeof_allowed",
        ),
        pytest.param(
            "src/a.ts",
            "type T = Foo['bar'];\ntype U = Baz['bar'];\ntype V = Qux['bar'];",
            0,
            id="ts_type_indexed_access_allowed",
        ),
    ],
)
def test_check_no_magic_string_literals(rel_path: str, source: str, expected_min: int):
    found = no_magic_string_literal.check_no_magic_string_literals(rel_path, source)
    if expected_min == 0:
        assert found == [], found
    else:
        assert len(found) >= expected_min, found
        assert all(v.rule_id == "no-magic-string-literal" for v in found)
