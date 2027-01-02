"""Reusable single-pass TypeScript tokenizer and `crenet-ignore` directive parser."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import re

SUPPRESS_ALL_RULE = "all"

SUPPRESS_DIRECTIVE_RE = re.compile(
    r"crenet-ignore\s*:\s*([A-Za-z0-9_.\-]+(?:\s*,\s*[A-Za-z0-9_.\-]+)*)"
)
FILE_SUPPRESS_DIRECTIVE_RE = re.compile(
    r"crenet-ignore-file\s*:\s*([A-Za-z0-9_.\-]+(?:\s*,\s*[A-Za-z0-9_.\-]+)*)"
)
FILE_SUPPRESS_SCAN_LINES = 15

REGEX_PREFIX_KEYWORDS = frozenset(
    {"return", "throw", "case", "typeof", "void", "delete", "in", "of", "instanceof", "yield", "await"}
)
NON_REGEX_PRECEDING_PUNCTS = frozenset({")", "]", "}"})
THREE_CHAR_PUNCTS = frozenset({"===", "!=="})
MULTI_CHAR_PUNCTS = frozenset({"=>", "?.", "==", "!="})


class TokenKind(StrEnum):
    """Lexical token kinds emitted by `tokenize_ts`."""

    IDENT = "IDENT"
    STRING = "STRING"
    TEMPLATE_EXPR = "TEMPLATE_EXPR"
    REGEX = "REGEX"
    NUMBER = "NUMBER"
    PUNCT = "PUNCT"


@dataclass(frozen=True)
class Token:
    """Lexical token emitted by `tokenize_ts`."""

    kind: TokenKind
    value: str
    line: int
    end_line: int


def _record_suppressions(comment_text: str, line: int, suppressions: dict[int, set[str]]) -> None:
    for m in SUPPRESS_DIRECTIVE_RE.finditer(comment_text):
        rules = {tok.strip() for tok in m.group(1).split(",") if tok.strip()}
        if rules:
            suppressions.setdefault(line, set()).update(rules)


def _can_start_regex(prev: Token | None) -> bool:
    if prev is None:
        return True
    if prev.kind == TokenKind.PUNCT:
        return prev.value not in NON_REGEX_PRECEDING_PUNCTS
    if prev.kind == TokenKind.IDENT:
        return prev.value in REGEX_PREFIX_KEYWORDS
    return False


def is_file_suppressed(content: str, rule_id: str) -> bool:
    """Return True if the file header carries `crenet-ignore-file:` matching `rule_id` or `all`."""
    for line in content.splitlines()[:FILE_SUPPRESS_SCAN_LINES]:
        for m in FILE_SUPPRESS_DIRECTIVE_RE.finditer(line):
            rules = {tok.strip() for tok in m.group(1).split(",") if tok.strip()}
            if SUPPRESS_ALL_RULE in rules or rule_id in rules:
                return True
    return False


def _skip_quoted(content: str, i: int, quote: str, line: int) -> tuple[int, int]:
    """Skip a single/double-quoted string starting at index `i` (the opening quote)."""
    n = len(content)
    i += 1
    while i < n:
        c = content[i]
        if c == "\\":
            if i + 1 < n and content[i + 1] == "\n":
                line += 1
            i += 2
            continue
        if c == quote:
            return i + 1, line
        if c == "\n":
            line += 1
        i += 1
    return n, line


def _skip_template(content: str, i: int, line: int) -> tuple[int, int, bool]:
    """Skip a template literal starting at index `i` (the opening backtick)."""
    n = len(content)
    i += 1
    has_expr = False
    while i < n:
        c = content[i]
        if c == "\\":
            if i + 1 < n and content[i + 1] == "\n":
                line += 1
            i += 2
            continue
        if c == "`":
            return i + 1, line, has_expr
        if c == "$" and i + 1 < n and content[i + 1] == "{":
            has_expr = True
            i, line = _skip_template_expr(content, i + 2, line)
            continue
        if c == "\n":
            line += 1
        i += 1
    return n, line, has_expr


def _skip_template_expr(content: str, i: int, line: int) -> tuple[int, int]:
    """Skip `${...}` expression body handling nested strings, comments, templates, and braces."""
    n = len(content)
    depth = 1
    while i < n and depth > 0:
        c = content[i]
        if c == "\n":
            line += 1
            i += 1
            continue
        if c in ("'", '"'):
            i, line = _skip_quoted(content, i, c, line)
            continue
        if c == "`":
            i, line, _ = _skip_template(content, i, line)
            continue
        if c == "/" and i + 1 < n and content[i + 1] == "/":
            end = content.find("\n", i + 2)
            i = n if end == -1 else end
            continue
        if c == "/" and i + 1 < n and content[i + 1] == "*":
            end = content.find("*/", i + 2)
            if end == -1:
                line += content[i + 2 :].count("\n")
                return n, line
            line += content[i + 2 : end].count("\n")
            i = end + 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        i += 1
    return i, line


def tokenize_ts(content: str) -> tuple[list[Token], dict[int, set[str]]]:
    """Tokenize TypeScript source while stripping comments and recording `crenet-ignore` lines."""
    tokens: list[Token] = []
    suppressions: dict[int, set[str]] = {}
    n = len(content)
    i = 0
    line = 1

    while i < n:
        ch = content[i]

        if ch == "\n":
            line += 1
            i += 1
            continue
        if ch.isspace():
            i += 1
            continue

        # Line comment
        if ch == "/" and i + 1 < n and content[i + 1] == "/":
            end = content.find("\n", i + 2)
            if end == -1:
                end = n
            _record_suppressions(content[i + 2 : end], line, suppressions)
            i = end
            continue

        # Block comment
        if ch == "/" and i + 1 < n and content[i + 1] == "*":
            start = i + 2
            end = content.find("*/", start)
            if end == -1:
                comment_body = content[start:]
                next_i = n
            else:
                comment_body = content[start:end]
                next_i = end + 2
            _record_suppressions(comment_body, line, suppressions)
            newlines = comment_body.count("\n")
            if newlines > 0:
                line += newlines
                _record_suppressions(comment_body, line, suppressions)
            i = next_i
            continue

        # Regex literal
        if ch == "/" and _can_start_regex(tokens[-1] if tokens else None):
            j = i + 1
            in_char_class = False
            closed = False
            while j < n:
                rc = content[j]
                if rc == "\n":
                    break
                if rc == "\\":
                    j += 2
                    continue
                if rc == "[":
                    in_char_class = True
                elif rc == "]":
                    in_char_class = False
                elif rc == "/" and not in_char_class:
                    closed = True
                    j += 1
                    break
                j += 1
            if closed:
                while j < n and content[j].isalpha():
                    j += 1
                tokens.append(Token(TokenKind.REGEX, content[i:j], line, line))
                i = j
                continue

        # Single / double quoted string literal
        if ch in ("'", '"'):
            start_line = line
            end_i, line = _skip_quoted(content, i, ch, line)
            tokens.append(Token(TokenKind.STRING, content[i + 1 : end_i - 1], start_line, line))
            i = end_i
            continue

        # Template literal
        if ch == "`":
            start_line = line
            end_i, line, has_expr = _skip_template(content, i, line)
            kind = TokenKind.TEMPLATE_EXPR if has_expr else TokenKind.STRING
            tokens.append(Token(kind, content[i + 1 : end_i - 1], start_line, line))
            i = end_i
            continue

        # Identifier
        if ch.isalpha() or ch in ("_", "$"):
            start = i
            i += 1
            while i < n and (content[i].isalnum() or content[i] in ("_", "$")):
                i += 1
            tokens.append(Token(TokenKind.IDENT, content[start:i], line, line))
            continue

        # Number
        if ch.isdigit():
            start = i
            i += 1
            while i < n and (content[i].isalnum() or content[i] in (".", "_")):
                i += 1
            tokens.append(Token(TokenKind.NUMBER, content[start:i], line, line))
            continue

        # Three-character and multi-character punctuation (`===`, `!==`, `=>`, `?.`, `==`, `!=`)
        if i + 2 < n and content[i : i + 3] in THREE_CHAR_PUNCTS:
            tokens.append(Token(TokenKind.PUNCT, content[i : i + 3], line, line))
            i += 3
            continue
        if i + 1 < n and content[i : i + 2] in MULTI_CHAR_PUNCTS:
            tokens.append(Token(TokenKind.PUNCT, content[i : i + 2], line, line))
            i += 2
            continue

        tokens.append(Token(TokenKind.PUNCT, ch, line, line))
        i += 1

    return tokens, suppressions


def skip_balanced(tokens: list[Token], idx: int, open_ch: str, close_ch: str) -> int:
    """Advance past a balanced delimiter pair starting at `tokens[idx]`, returning index after close."""
    depth = 0
    n = len(tokens)
    while idx < n:
        tok = tokens[idx]
        if tok.kind == TokenKind.PUNCT and tok.value == open_ch:
            depth += 1
        elif tok.kind == TokenKind.PUNCT and tok.value == close_ch:
            depth -= 1
            if depth == 0:
                return idx + 1
        idx += 1
    return n


def is_suppressed(
    suppressions: dict[int, set[str]],
    rule_id: str,
    start_line: int,
    end_line: int,
    *,
    code_lines: set[int] | None = None,
) -> bool:
    """Return True if `rule_id` (or `all`) is suppressed by a directive comment.

    A directive on `start_line - 1` only applies if that line contains no code tokens
    (preventing unrelated trailing inline comments from silencing the next statement).
    """
    prev_ln = start_line - 1
    if prev_ln >= 1 and (code_lines is None or prev_ln not in code_lines):
        rules = suppressions.get(prev_ln)
        if rules and (SUPPRESS_ALL_RULE in rules or rule_id in rules):
            return True
    for ln in range(start_line, end_line + 1):
        rules = suppressions.get(ln)
        if rules and (SUPPRESS_ALL_RULE in rules or rule_id in rules):
            return True
    return False


def is_file_suppressed(content: str, rule_id: str) -> bool:
    """Return True if the file header carries `crenet-ignore-file:` matching `rule_id` or `all`."""
    for line in content.splitlines()[:FILE_SUPPRESS_SCAN_LINES]:
        for m in FILE_SUPPRESS_DIRECTIVE_RE.finditer(line):
            rules = {tok.strip() for tok in m.group(1).split(",") if tok.strip()}
            if SUPPRESS_ALL_RULE in rules or rule_id in rules:
                return True
    return False
