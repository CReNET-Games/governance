"""Unit tests for scripts/validators/ts_lexer.py."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from validators import ts_lexer  # noqa: E402


def test_tokenize_ts_basic_tokens_and_multichar_punct():
    src = "const fn = (a?: number) => a?.b ?? 1_000.5 + 0xff;"
    tokens, suppressions = ts_lexer.tokenize_ts(src)
    assert suppressions == {}
    pairs = [(t.kind, t.value) for t in tokens]
    assert ("IDENT", "const") in pairs
    assert ("PUNCT", "?.") in pairs
    assert ("PUNCT", "=>") in pairs
    assert ("NUMBER", "1_000.5") in pairs
    assert ("NUMBER", "0xff") in pairs


def test_tokenize_ts_strings_and_escaped_newlines():
    src = "'a\\'b\\\\'\n\"line1\\\nline2\"\n'unterminated"
    tokens, _ = ts_lexer.tokenize_ts(src)
    assert [(t.kind, t.line, t.end_line) for t in tokens] == [
        ("STRING", 1, 1),
        ("STRING", 2, 3),
        ("STRING", 4, 4),
    ]


def test_tokenize_ts_templates_plain_and_nested_expressions():
    plain = "`hello\nworld`"
    tokens, _ = ts_lexer.tokenize_ts(plain)
    assert len(tokens) == 1
    assert isinstance(tokens[0].kind, ts_lexer.TokenKind)
    assert tokens[0].kind == ts_lexer.TokenKind.STRING
    assert tokens[0].line == 1 and tokens[0].end_line == 2

    nested = "`a ${`inner ${ { k: '}' } } // cmt\n`} /* blk\n*/ b`"
    tokens, _ = ts_lexer.tokenize_ts(nested)
    assert len(tokens) == 1
    assert tokens[0].kind == ts_lexer.TokenKind.TEMPLATE_EXPR
    assert tokens[0].line == 1 and tokens[0].end_line == 3


@pytest.mark.parametrize(
    ("src", "expected_kinds"),
    [
        ("const r = /abc/gi;", ["IDENT", "IDENT", "PUNCT", "REGEX", "PUNCT"]),
        ("return /[/]\\/x/i;", ["IDENT", "REGEX", "PUNCT"]),
        ("fn(/a/)", ["IDENT", "PUNCT", "REGEX", "PUNCT"]),
        ("[/a/]", ["PUNCT", "REGEX", "PUNCT"]),
        ("const x = a / b;", ["IDENT", "IDENT", "PUNCT", "IDENT", "PUNCT", "IDENT", "PUNCT"]),
        ("const y = (a + b) / 2;", ["IDENT", "IDENT", "PUNCT", "PUNCT", "IDENT", "PUNCT", "IDENT", "PUNCT", "PUNCT", "NUMBER", "PUNCT"]),
        ("const z = arr[0] / 2;", ["IDENT", "IDENT", "PUNCT", "IDENT", "PUNCT", "NUMBER", "PUNCT", "PUNCT", "NUMBER", "PUNCT"]),
    ],
)
def test_tokenize_ts_regex_vs_division(src: str, expected_kinds: list[str]):
    tokens, _ = ts_lexer.tokenize_ts(src)
    assert [t.kind for t in tokens] == expected_kinds


def test_tokenize_ts_comments_and_suppressions():
    src = (
        "// crenet-ignore: rule-a, rule-b\n"
        "const a = 1; // crenet-ignore: all\n"
        "/* crenet-ignore: rule-c\n"
        "   continued */\n"
        "/* unclosed comment"
    )
    tokens, suppressions = ts_lexer.tokenize_ts(src)
    assert [t.value for t in tokens] == ["const", "a", "=", "1", ";"]
    assert suppressions[1] == {"rule-a", "rule-b"}
    assert suppressions[2] == {"all"}
    assert suppressions[3] == {"rule-c"}
    assert suppressions[4] == {"rule-c"}


def test_skip_balanced_nested_and_unclosed():
    tokens, _ = ts_lexer.tokenize_ts("<T, Map<string, number>> = 1")
    after = ts_lexer.skip_balanced(tokens, 0, "<", ">")
    assert tokens[after].value == "="

    unclosed, _ = ts_lexer.tokenize_ts("<T, Map<string, number>")
    assert ts_lexer.skip_balanced(unclosed, 0, "<", ">") == len(unclosed)


def test_is_suppressed_rules():
    suppressions = {
        1: {"rule-a"},
        3: {"all"},
        5: {"rule-a"},
    }
    # Standalone comment on previous line suppresses line 2
    assert ts_lexer.is_suppressed(suppressions, "rule-a", 2, 2, code_lines={2}) is True
    # Trailing comment on a code line does NOT suppress the next line
    assert ts_lexer.is_suppressed(suppressions, "rule-a", 2, 2, code_lines={1, 2}) is False
    # `all` on start_line suppresses any rule
    assert ts_lexer.is_suppressed(suppressions, "other-rule", 3, 4, code_lines={3, 4}) is True
    # Suppression on end_line matches multi-line node
    assert ts_lexer.is_suppressed(suppressions, "rule-a", 4, 5, code_lines={3, 4, 5}) is True
    assert ts_lexer.is_suppressed(suppressions, "rule-b", 4, 5, code_lines={3, 4, 5}) is False


def test_tokenize_ts_equality_ops_and_file_suppression():
    tokens, _ = ts_lexer.tokenize_ts("a === b; c !== d; e == f; g != h;")
    puncts = [t.value for t in tokens if t.kind == ts_lexer.TokenKind.PUNCT and "=" in t.value]
    assert puncts == ["===", "!==", "==", "!="]

    header = "# crenet-ignore-file: no-magic-string-literal\nx = 1\n"
    assert ts_lexer.is_file_suppressed(header, "no-magic-string-literal") is True
    assert ts_lexer.is_file_suppressed(header, "other-rule") is False
    assert ts_lexer.is_file_suppressed("// crenet-ignore-file: all\n", "other-rule") is True
