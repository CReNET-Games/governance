"""Validator rule: `no-magic-string-literal`.

Flags high-signal magic string literals inside function/method bodies across Python
and TypeScript/JavaScript source files:
  - Check A: Same slug literal compared in `==`/`!=`/`===`/`!==`/`case` >= 2 times.
  - Check B: Same variable/attribute compared against >= 2 distinct slug literals.
  - Check C1: Inline string collection (>= 3 slug literals) in membership/iteration/Set.
  - Check C2: Same dict/map string key accessed via `.get()`/`[...]` across >= 2
              functions or >= 3 total times.
"""

from __future__ import annotations

import ast
import io
from pathlib import Path
import re
import tokenize

from . import CodeValidator, CodeViolation, register_validator
from .ts_lexer import (
    SUPPRESS_DIRECTIVE_RE,
    Token,
    TokenKind,
    is_file_suppressed,
    is_suppressed,
    skip_balanced,
    tokenize_ts,
)

NO_MAGIC_STRING_LITERAL_RULE_ID = "no-magic-string-literal"
MAGIC_LITERAL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{2,63}$")

PY_EXTENSIONS = frozenset({".py"})
TS_JS_EXTENSIONS = frozenset({".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"})

JS_TYPEOF_LITERALS = frozenset(
    {"string", "number", "boolean", "object", "function", "undefined", "symbol", "bigint"}
)
JS_EQUALITY_OPS = frozenset({"===", "!==", "==", "!="})
JS_CONTROL_KEYWORDS = frozenset({"if", "for", "while", "switch", "catch", "with"})
JS_ARRAY_LOOKUP_METHODS = frozenset({"includes", "indexOf"})
DICT_LOOKUP_METHODS = frozenset({"get", "pop", "setdefault"})
PY_SET_CONSTRUCTORS = frozenset({"set", "frozenset"})

TYPEOF_KEYWORD = "typeof"
SWITCH_KEYWORD = "switch"
CASE_KEYWORD = "case"
OF_KEYWORD = "of"
NEW_KEYWORD = "new"
SET_IDENTIFIER = "Set"
GET_METHOD = "get"
TYPE_KEYWORD = "type"
INTERFACE_KEYWORD = "interface"

MIN_REPEATED_COMPARISONS = 2
MIN_DISTINCT_BRANCH_LITERALS = 2
MIN_INLINE_COLLECTION_ITEMS = 3
MIN_DICT_KEY_FUNCTIONS = 2
MIN_DICT_KEY_TOTAL = 3


def is_magic_candidate(val: str) -> bool:
    """Return True if `val` looks like a categorical/key slug literal."""
    return bool(MAGIC_LITERAL_RE.match(val))


def _make_violation(rel_path: str, lines: list[str], line: int, message: str) -> CodeViolation:
    snippet = lines[line - 1].strip() if 1 <= line <= len(lines) else ""
    return CodeViolation(
        rule_id=NO_MAGIC_STRING_LITERAL_RULE_ID,
        path=rel_path,
        line=line,
        end_line=line,
        message=message,
        snippet=snippet,
    )


def _extract_py_suppressions(content: str) -> tuple[dict[int, set[str]], set[int]]:
    """Collect `# crenet-ignore:` directives and code line numbers via stdlib `tokenize`."""
    suppressions: dict[int, set[str]] = {}
    code_lines: set[int] = set()
    non_code_types = {
        tokenize.COMMENT,
        tokenize.NL,
        tokenize.NEWLINE,
        tokenize.INDENT,
        tokenize.DEDENT,
        tokenize.ENDMARKER,
        tokenize.ENCODING,
    }
    try:
        for tok in tokenize.generate_tokens(io.StringIO(content).readline):
            if tok.type == tokenize.COMMENT:
                for m in SUPPRESS_DIRECTIVE_RE.finditer(tok.string):
                    rules = {r.strip() for r in m.group(1).split(",") if r.strip()}
                    if rules:
                        suppressions.setdefault(tok.start[0], set()).update(rules)
            elif tok.type not in non_code_types:
                code_lines.add(tok.start[0])
    except tokenize.TokenError:
        pass
    return suppressions, code_lines


def _iter_fn_body_nodes(fn_node: ast.AST):
    """Yield AST nodes belonging directly to `fn_node`, skipping nested function defs."""
    stack: list[ast.AST] = []
    if isinstance(fn_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        stack.extend(fn_node.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def _match_pattern_strings(pattern: ast.pattern) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    if isinstance(pattern, ast.MatchValue) and isinstance(pattern.value, ast.Constant):
        if isinstance(pattern.value.value, str) and is_magic_candidate(pattern.value.value):
            out.append((pattern.value.value, pattern.value.lineno))
    elif isinstance(pattern, ast.MatchOr):
        for sub in pattern.patterns:
            out.extend(_match_pattern_strings(sub))
    return out


def _check_python(rel_path: str, content: str) -> list[CodeViolation]:
    if is_file_suppressed(content, NO_MAGIC_STRING_LITERAL_RULE_ID):
        return []
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return []

    suppressions, code_lines = _extract_py_suppressions(content)
    lines = content.splitlines()

    comp_lits: dict[str, list[int]] = {}
    comp_subjs: dict[tuple[str, str], dict[str, list[int]]] = {}
    inline_colls: list[tuple[int, list[str]]] = []
    dict_keys: dict[str, list[tuple[str, int]]] = {}

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        fn_scope = f"{node.name}@{node.lineno}"
        flagged_coll_ids: set[int] = set()

        for sub in _iter_fn_body_nodes(node):
            # Check A & B: equality comparisons
            if isinstance(sub, ast.Compare) and len(sub.ops) == 1 and isinstance(sub.ops[0], (ast.Eq, ast.NotEq)):
                left, right = sub.left, sub.comparators[0]
                for subj, val in ((left, right), (right, left)):
                    if isinstance(val, ast.Constant) and isinstance(val.value, str) and is_magic_candidate(val.value):
                        comp_lits.setdefault(val.value, []).append(sub.lineno)
                        if isinstance(subj, (ast.Name, ast.Attribute)):
                            key = (fn_scope, ast.unparse(subj))
                            comp_subjs.setdefault(key, {}).setdefault(val.value, []).append(sub.lineno)

            # Check A & B: match/case statements
            if isinstance(sub, ast.Match):
                subj_key = ast.unparse(sub.subject) if isinstance(sub.subject, (ast.Name, ast.Attribute)) else None
                for case in sub.cases:
                    for lit, ln in _match_pattern_strings(case.pattern):
                        comp_lits.setdefault(lit, []).append(ln)
                        if subj_key is not None:
                            comp_subjs.setdefault((fn_scope, subj_key), {}).setdefault(lit, []).append(ln)

            # Check C1: inline string collections (>= 3 candidate literals)
            if isinstance(sub, ast.Compare) and any(isinstance(op, (ast.In, ast.NotIn)) for op in sub.ops):
                for comp in sub.comparators:
                    if _record_py_inline_coll(comp, inline_colls, flagged_coll_ids):
                        continue
            if isinstance(sub, (ast.For, ast.AsyncFor, ast.comprehension)):
                _record_py_inline_coll(sub.iter, inline_colls, flagged_coll_ids)
            if isinstance(sub, ast.Set):
                _record_py_inline_coll(sub, inline_colls, flagged_coll_ids)
            if (
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Name)
                and sub.func.id in PY_SET_CONSTRUCTORS
                and len(sub.args) == 1
            ):
                _record_py_inline_coll(sub.args[0], inline_colls, flagged_coll_ids)

            # Check C2: dict string-key lookups
            if (
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Attribute)
                and sub.func.attr in DICT_LOOKUP_METHODS
                and sub.args
            ):
                arg0 = sub.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str) and is_magic_candidate(arg0.value):
                    dict_keys.setdefault(arg0.value, []).append((fn_scope, sub.lineno))
            if (
                isinstance(sub, ast.Subscript)
                and isinstance(sub.slice, ast.Constant)
                and isinstance(sub.slice.value, str)
                and is_magic_candidate(sub.slice.value)
            ):
                dict_keys.setdefault(sub.slice.value, []).append((fn_scope, sub.lineno))

    return _emit_violations(rel_path, lines, suppressions, code_lines, comp_lits, comp_subjs, inline_colls, dict_keys)


def _record_py_inline_coll(
    expr: ast.AST,
    out: list[tuple[int, list[str]]],
    seen_ids: set[int],
) -> bool:
    if id(expr) in seen_ids:
        return False
    if isinstance(expr, (ast.Tuple, ast.List, ast.Set)) and len(expr.elts) >= MIN_INLINE_COLLECTION_ITEMS:
        strs = [
            e.value
            for e in expr.elts
            if isinstance(e, ast.Constant) and isinstance(e.value, str) and is_magic_candidate(e.value)
        ]
        if len(strs) == len(expr.elts):
            seen_ids.add(id(expr))
            out.append((expr.lineno, strs))
            return True
    return False


def _emit_violations(
    rel_path: str,
    lines: list[str],
    suppressions: dict[int, set[str]],
    code_lines: set[int],
    comp_lits: dict[str, list[int]],
    comp_subjs: dict[tuple[str, str], dict[str, list[int]]],
    inline_colls: list[tuple[int, list[str]]],
    dict_keys: dict[str, list[tuple[str, int]]],
) -> list[CodeViolation]:
    emitted: dict[int, CodeViolation] = {}

    def _add(ln: int, msg: str) -> None:
        if ln in emitted:
            return
        if is_suppressed(suppressions, NO_MAGIC_STRING_LITERAL_RULE_ID, ln, ln, code_lines=code_lines):
            return
        emitted[ln] = _make_violation(rel_path, lines, ln, msg)

    for lit, lns in comp_lits.items():
        if len(lns) >= MIN_REPEATED_COMPARISONS:
            uniq = sorted(set(lns))
            _add(
                uniq[0],
                f"Magic string literal '{lit}' is compared {len(lns)} times. "
                "Define a `StrEnum` (Python) or `as const` object (TS/JS) and reference it.",
            )

    for (_scope, subj), lit_map in comp_subjs.items():
        if len(lit_map) >= MIN_DISTINCT_BRANCH_LITERALS:
            first_ln = min(ln for lns in lit_map.values() for ln in lns)
            sample = ", ".join(f"'{k}'" for k in sorted(lit_map)[:4])
            _add(
                first_ln,
                f"Variable '{subj}' is compared against {len(lit_map)} magic string literals ({sample}). "
                "Define a `StrEnum` (Python) or `as const` object (TS/JS).",
            )

    for ln, items in inline_colls:
        sample = ", ".join(f"'{k}'" for k in items[:4])
        _add(
            ln,
            f"Inline collection of {len(items)} magic string literals ({sample}) inside a function. "
            "Hoist to a module-level constant tuple/frozenset/Set or enum.",
        )

    for key, occurrences in dict_keys.items():
        distinct_fns = {fn for fn, _ln in occurrences}
        if len(distinct_fns) >= MIN_DICT_KEY_FUNCTIONS or len(occurrences) >= MIN_DICT_KEY_TOTAL:
            first_ln = min(ln for _fn, ln in occurrences)
            _add(
                first_ln,
                f"String dict key '{key}' is accessed {len(occurrences)} times across "
                f"{len(distinct_fns)} function(s). Hoist to a module-level constant.",
            )

    return [emitted[ln] for ln in sorted(emitted)]


def _is_typeof_expr(tokens: list[Token], idx: int) -> bool:
    """Return True if token at `idx` (a string) is part of a `typeof x === 'string'` check."""
    window_start = max(0, idx - 5)
    for k in range(window_start, idx):
        if tokens[k].kind == TokenKind.IDENT and tokens[k].value == TYPEOF_KEYWORD:
            return True
    return False


def _read_ts_string_array(tokens: list[Token], open_idx: int) -> tuple[list[str], int] | None:
    """If `tokens[open_idx]` starts an array of >= 3 candidate strings, return `(values, close_idx)`."""
    n = len(tokens)
    j = open_idx + 1
    values: list[str] = []
    expect_item = True
    while j < n:
        tok = tokens[j]
        if tok.kind == TokenKind.PUNCT and tok.value == "]":
            return (values, j) if len(values) >= MIN_INLINE_COLLECTION_ITEMS else None
        if expect_item:
            if tok.kind == TokenKind.STRING and is_magic_candidate(tok.value):
                values.append(tok.value)
                expect_item = False
            else:
                return None
        else:
            if tok.kind == TokenKind.PUNCT and tok.value == ",":
                expect_item = True
            else:
                return None
        j += 1
    return None


def _check_ts_js(rel_path: str, content: str) -> list[CodeViolation]:
    if is_file_suppressed(content, NO_MAGIC_STRING_LITERAL_RULE_ID):
        return []
    tokens, suppressions = tokenize_ts(content)
    code_lines = {t.line for t in tokens} | {t.end_line for t in tokens}
    lines = content.splitlines()
    n = len(tokens)

    comp_lits: dict[str, list[int]] = {}
    comp_subjs: dict[tuple[str, str], dict[str, list[int]]] = {}
    inline_colls: list[tuple[int, list[str]]] = []
    dict_keys: dict[str, list[tuple[str, int]]] = {}

    brace_depth = 0
    fn_depths: list[tuple[int, str]] = []
    switch_stack: list[tuple[int, str | None]] = []
    type_brace_depths: list[int] = []
    pending_type_brace = False
    pending_switch_subj: str | None = None
    in_type_alias = False

    def _cur_fn() -> str:
        return fn_depths[-1][1] if fn_depths else "<module>"

    i = 0
    while i < n:
        tok = tokens[i]

        if in_type_alias and tok.kind == TokenKind.PUNCT and tok.value == ";":
            in_type_alias = False
        if tok.kind == TokenKind.IDENT and tok.value == INTERFACE_KEYWORD:
            pending_type_brace = True
        elif tok.kind == TokenKind.IDENT and tok.value == TYPE_KEYWORD and (i == 0 or tokens[i - 1].value != "."):
            in_type_alias = True

        # Track `switch (<subj>) {`
        if tok.kind == TokenKind.IDENT and tok.value == SWITCH_KEYWORD and i + 1 < n and tokens[i + 1].value == "(":
            close_idx = skip_balanced(tokens, i + 1, "(", ")")
            subj_toks = tokens[i + 2 : close_idx - 1]
            pending_switch_subj = "".join(t.value for t in subj_toks) if subj_toks else None
            if close_idx < n and tokens[close_idx].value == "{":
                switch_stack.append((brace_depth + 1, pending_switch_subj))
                pending_switch_subj = None

        # Track brace scopes (functions, switches, interfaces)
        if tok.kind == TokenKind.PUNCT and tok.value == "{":
            brace_depth += 1
            if pending_type_brace:
                type_brace_depths.append(brace_depth)
                pending_type_brace = False
            elif i > 0 and tokens[i - 1].value == "=>":
                fn_depths.append((brace_depth, f"arrow@{tok.line}"))
            elif i > 0 and tokens[i - 1].value == ")":
                # Check if matching `(` wasn't preceded by control keyword
                depth_p = 0
                k = i - 1
                while k >= 0:
                    if tokens[k].value == ")":
                        depth_p += 1
                    elif tokens[k].value == "(":
                        depth_p -= 1
                        if depth_p == 0:
                            break
                    k -= 1
                prev_kw = tokens[k - 1].value if k > 0 else ""
                if prev_kw not in JS_CONTROL_KEYWORDS:
                    fn_depths.append((brace_depth, f"fn@{tok.line}"))
            i += 1
            continue

        if tok.kind == TokenKind.PUNCT and tok.value == "}":
            if type_brace_depths and brace_depth == type_brace_depths[-1]:
                type_brace_depths.pop()
            if switch_stack and brace_depth == switch_stack[-1][0]:
                switch_stack.pop()
            if fn_depths and brace_depth == fn_depths[-1][0]:
                fn_depths.pop()
            brace_depth = max(0, brace_depth - 1)
            i += 1
            continue

        in_type_ctx = in_type_alias or bool(type_brace_depths)

        # Check A & B: equality operators (`===`, `!==`, `==`, `!=`)
        if not in_type_ctx and tok.kind == TokenKind.PUNCT and tok.value in JS_EQUALITY_OPS:
            left = tokens[i - 1] if i > 0 else None
            right = tokens[i + 1] if i + 1 < n else None
            if left and right:
                for subj, val, val_idx in ((left, right, i + 1), (right, left, i - 1)):
                    if val.kind == TokenKind.STRING and is_magic_candidate(val.value):
                        if val.value in JS_TYPEOF_LITERALS and _is_typeof_expr(tokens, val_idx):
                            continue
                        comp_lits.setdefault(val.value, []).append(tok.line)
                        if subj.kind == TokenKind.IDENT:
                            subj_name = subj.value
                            if val_idx == i + 1 and i >= 3 and tokens[i - 2].value == ".":
                                subj_name = f"{tokens[i - 3].value}.{subj.value}"
                            comp_subjs.setdefault((_cur_fn(), subj_name), {}).setdefault(val.value, []).append(tok.line)

        # Check A & B: `case 'lit':` inside `switch`
        if not in_type_ctx and switch_stack and tok.kind == TokenKind.IDENT and tok.value == CASE_KEYWORD:
            if i + 1 < n and tokens[i + 1].kind == TokenKind.STRING and is_magic_candidate(tokens[i + 1].value):
                lit = tokens[i + 1].value
                comp_lits.setdefault(lit, []).append(tok.line)
                sw_subj = switch_stack[-1][1]
                if sw_subj:
                    comp_subjs.setdefault((_cur_fn(), sw_subj), {}).setdefault(lit, []).append(tok.line)

        # Check C1: inline string arrays in `.includes`/`.indexOf`, `for..of`, or in-function `new Set(...)`
        if not in_type_ctx and tok.kind == TokenKind.PUNCT and tok.value == "[":
            parsed_arr = _read_ts_string_array(tokens, i)
            if parsed_arr is not None:
                arr_vals, close_idx = parsed_arr
                followed_by_lookup = (
                    close_idx + 3 < n
                    and tokens[close_idx + 1].value == "."
                    and tokens[close_idx + 2].value in JS_ARRAY_LOOKUP_METHODS
                    and tokens[close_idx + 3].value == "("
                )
                preceded_by_of = i > 0 and tokens[i - 1].kind == TokenKind.IDENT and tokens[i - 1].value == OF_KEYWORD
                in_fn_new_set = (
                    bool(fn_depths)
                    and i >= 3
                    and tokens[i - 3].value == NEW_KEYWORD
                    and tokens[i - 2].value == SET_IDENTIFIER
                    and tokens[i - 1].value == "("
                )
                if followed_by_lookup or preceded_by_of or in_fn_new_set:
                    inline_colls.append((tok.line, arr_vals))
                    i = close_idx + 1
                    continue

        # Check C2: `.get('key')` or in-function subscript `obj['key']`
        if not in_type_ctx and tok.kind == TokenKind.PUNCT and tok.value == ".":
            if (
                i + 3 < n
                and tokens[i + 1].kind == TokenKind.IDENT
                and tokens[i + 1].value == GET_METHOD
                and tokens[i + 2].value == "("
                and tokens[i + 3].kind == TokenKind.STRING
                and is_magic_candidate(tokens[i + 3].value)
            ):
                dict_keys.setdefault(tokens[i + 3].value, []).append((_cur_fn(), tokens[i + 3].line))

        if (
            not in_type_ctx
            and fn_depths
            and tok.kind == TokenKind.PUNCT
            and tok.value == "["
            and i > 0
            and (tokens[i - 1].kind == TokenKind.IDENT or tokens[i - 1].value in (")", "]"))
            and i + 2 < n
            and tokens[i + 1].kind == TokenKind.STRING
            and is_magic_candidate(tokens[i + 1].value)
            and tokens[i + 2].value == "]"
        ):
            dict_keys.setdefault(tokens[i + 1].value, []).append((_cur_fn(), tokens[i + 1].line))

        i += 1

    return _emit_violations(rel_path, lines, suppressions, code_lines, comp_lits, comp_subjs, inline_colls, dict_keys)


def check_no_magic_string_literals(rel_path: str, content: str) -> list[CodeViolation]:
    """Dispatch magic-string literal checking by file extension."""
    ext = Path(rel_path).suffix.lower()
    if ext in PY_EXTENSIONS:
        return _check_python(rel_path, content)
    if ext in TS_JS_EXTENSIONS:
        return _check_ts_js(rel_path, content)
    return []


register_validator(
    CodeValidator(
        rule_id=NO_MAGIC_STRING_LITERAL_RULE_ID,
        description=(
            "Flag repeated magic string comparisons, multi-branch string dispatch, inline "
            "string-literal collections inside functions, and repeated dict string-key lookups."
        ),
        extensions=tuple(sorted(PY_EXTENSIONS | TS_JS_EXTENSIONS)),
        check_fn=check_no_magic_string_literals,
        skip_declarations=True,
        skip_tests=True,
    )
)
