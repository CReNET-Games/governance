"""Validator rule: `no-string-literal-union`."""

from __future__ import annotations

from . import CodeValidator, CodeViolation, register_validator
from .ts_lexer import TokenKind, is_suppressed, skip_balanced, tokenize_ts

NO_STRING_LITERAL_UNION_RULE_ID = "no-string-literal-union"
DECLARE_KEYWORD = "declare"
TYPE_KEYWORD = "type"
FROM_KEYWORD = "from"
NON_TYPE_ALIAS_PREFIX_KEYWORDS = frozenset({"const", "let", "var", "import", "get", "set", DECLARE_KEYWORD})
NON_TYPE_ALIAS_PREFIX_PUNCTS = frozenset({".", ":"})
NULLABLE_TYPE_KEYWORDS = frozenset({"null", "undefined"})
STATEMENT_TERMINATOR_PUNCTS = frozenset({";", "}"})
CONTINUATION_TOKENS = frozenset({"|", "&", "[", "?", ":", "extends", "keyof", "as", ".", "+"})
AMBIENT_BLOCK_KEYWORDS = frozenset({"global", "module", "namespace"})


def check_no_string_literal_unions(rel_path: str, content: str) -> list[CodeViolation]:
    """Flag bare string-literal union type aliases (`type Role = 'a' | 'b'`)."""
    tokens, suppressions = tokenize_ts(content)
    code_lines = {t.line for t in tokens} | {t.end_line for t in tokens}
    lines = content.splitlines()
    violations: list[CodeViolation] = []
    n = len(tokens)
    i = 0

    brace_depth = 0
    pending_ambient_brace = False
    ambient_brace_depths: list[int] = []

    while i < n:
        tok = tokens[i]

        # Track ambient `declare global / module / namespace { ... }` brace scopes
        if tok.kind == TokenKind.PUNCT and tok.value == "{":
            brace_depth += 1
            if pending_ambient_brace:
                ambient_brace_depths.append(brace_depth)
                pending_ambient_brace = False
            i += 1
            continue
        if tok.kind == TokenKind.PUNCT and tok.value == "}":
            if ambient_brace_depths and brace_depth == ambient_brace_depths[-1]:
                ambient_brace_depths.pop()
            brace_depth = max(0, brace_depth - 1)
            i += 1
            continue

        if tok.kind == TokenKind.IDENT and tok.value == DECLARE_KEYWORD:
            if i + 1 < n and tokens[i + 1].kind == TokenKind.IDENT and tokens[i + 1].value in AMBIENT_BLOCK_KEYWORDS:
                pending_ambient_brace = True
            i += 1
            continue

        if tok.kind != TokenKind.IDENT or tok.value != TYPE_KEYWORD:
            i += 1
            continue

        # Skip ambient `declare` blocks and `declare type` declarations
        if ambient_brace_depths:
            i += 1
            continue
        if i > 0:
            prev = tokens[i - 1]
            if (prev.kind == TokenKind.IDENT and prev.value in NON_TYPE_ALIAS_PREFIX_KEYWORDS) or (
                prev.kind == TokenKind.PUNCT and prev.value in NON_TYPE_ALIAS_PREFIX_PUNCTS
            ):
                i += 1
                continue

        if i + 2 >= n or tokens[i + 1].kind != TokenKind.IDENT or tokens[i + 1].value == FROM_KEYWORD:
            i += 1
            continue

        alias_name = tokens[i + 1].value
        type_line = tok.line
        j = i + 2

        # Optional generic parameters `<T, U>`
        if j < n and tokens[j].kind == TokenKind.PUNCT and tokens[j].value == "<":
            j = skip_balanced(tokens, j, "<", ">")

        if j >= n or tokens[j].kind != TokenKind.PUNCT or tokens[j].value != "=":
            i += 1
            continue
        j += 1

        # Optional leading `|`
        if j < n and tokens[j].kind == TokenKind.PUNCT and tokens[j].value == "|":
            j += 1

        string_count = 0
        valid_union = True
        paren_depth = 0
        expect_arm = True
        end_line = type_line

        while j < n:
            if expect_arm:
                while j < n and tokens[j].kind == TokenKind.PUNCT and tokens[j].value == "(":
                    paren_depth += 1
                    j += 1
                if j >= n:
                    valid_union = False
                    break
                arm = tokens[j]
                if arm.kind == TokenKind.STRING:
                    string_count += 1
                    end_line = max(end_line, arm.end_line)
                    j += 1
                    expect_arm = False
                elif arm.kind == TokenKind.IDENT and arm.value in NULLABLE_TYPE_KEYWORDS:
                    end_line = max(end_line, arm.end_line)
                    j += 1
                    expect_arm = False
                else:
                    valid_union = False
                    break
            else:
                while paren_depth > 0 and j < n and tokens[j].kind == TokenKind.PUNCT and tokens[j].value == ")":
                    end_line = max(end_line, tokens[j].end_line)
                    paren_depth -= 1
                    j += 1
                if j < n and tokens[j].kind == TokenKind.PUNCT and tokens[j].value == "|":
                    j += 1
                    expect_arm = True
                    continue
                break

        if valid_union and not expect_arm and paren_depth == 0 and string_count >= 2:
            terminated = False
            if j >= n:
                terminated = True
            else:
                next_tok = tokens[j]
                if next_tok.kind == TokenKind.PUNCT and next_tok.value in STATEMENT_TERMINATOR_PUNCTS:
                    terminated = True
                elif next_tok.line > end_line and next_tok.value not in CONTINUATION_TOKENS:
                    terminated = True

            if terminated and not is_suppressed(
                suppressions,
                NO_STRING_LITERAL_UNION_RULE_ID,
                type_line,
                end_line,
                code_lines=code_lines,
            ):
                snippet = lines[type_line - 1].strip() if 1 <= type_line <= len(lines) else ""
                violations.append(
                    CodeViolation(
                        rule_id=NO_STRING_LITERAL_UNION_RULE_ID,
                        path=rel_path,
                        line=type_line,
                        end_line=end_line,
                        message=(
                            f"Bare string-literal union type '{alias_name}' is prohibited (erased at runtime). "
                            f"Define a runtime POJO enum (`as const` object + `typeof {alias_name}[keyof typeof {alias_name}]`) "
                            f"and validate external inputs via `Object.values(...)`."
                        ),
                        snippet=snippet,
                    )
                )
        i = max(i + 1, j)

    return violations


register_validator(
    CodeValidator(
        rule_id=NO_STRING_LITERAL_UNION_RULE_ID,
        description="Reject bare TypeScript string-literal union type aliases without a backing runtime POJO enum.",
        extensions=(".ts", ".tsx", ".mts", ".cts"),
        check_fn=check_no_string_literal_unions,
        skip_declarations=True,
    )
)
