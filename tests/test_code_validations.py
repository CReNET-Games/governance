"""Unit and integration tests for scripts/code_validations.py and configs/eslint.code-standards.mjs."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import atomic_commit  # noqa: E402
import code_validations  # noqa: E402


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "proj"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@crenet.games"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=repo, check=True)
    (repo / ".crenet-governance.json").write_text('{"coverage": false, "asset_provenance": false}\n', encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return repo


@pytest.mark.parametrize(
    ("rel_path", "source", "expected_count"),
    [
        pytest.param("src/a.ts", "export type Role = 'a' | 'b';", 1, id="single_line_export"),
        pytest.param("src/a.ts", "type Role = 'a' | 'b' | 'c'", 1, id="no_semicolon_asi"),
        pytest.param("src/a.ts", "export type Role =\n  | 'quiz'\n  | 'caelum'\n  | 'tnt';", 1, id="multiline_leading_pipe"),
        pytest.param("src/a.ts", "export type Role = 'a' | 'b' | null | undefined;", 1, id="nullable_string_union"),
        pytest.param("src/a.ts", "export type Role = ('a' | 'b') | null;", 1, id="grouped_parens_union"),
        pytest.param("src/a.ts", "type Role = (('a' | 'b'));", 1, id="double_grouped_parens"),
        pytest.param("src/a.ts", "type Box<T> = 'x' | 'y';", 1, id="generic_alias_bare_union"),
        pytest.param("src/a.ts", "export type Box<T = () => void> = 'a' | 'b';", 1, id="generic_arrow_default"),
        pytest.param("src/a.ts", "const R = /['\"]/; const C = /\\/\\*/;\nexport type Role = 'a' | 'b';", 1, id="regex_before_union"),
        pytest.param("src/a.ts", "const s = `${'{'}`;\nexport type Role = 'a' | 'b';", 1, id="template_brace_in_string"),
        pytest.param("src/a.ts", "// crenet-ignore: other-rule for all endpoints\nexport type Role = 'a' | 'b';", 1, id="prose_all_does_not_suppress"),
        pytest.param("src/a.ts", "const x = 1; // crenet-ignore: no-string-literal-union\nexport type Role = 'a' | 'b';", 1, id="trailing_inline_comment_does_not_suppress_next"),
        pytest.param("src/a.ts", "export type Role = 'a' | 'b'; // crenet-ignore: no-string-literal-union", 0, id="inline_suppression"),
        pytest.param("src/a.ts", "// crenet-ignore: all\nexport type Role = 'a' | 'b';", 0, id="prev_line_suppression"),
        pytest.param("src/types.d.ts", "export type Role = 'a' | 'b';", 0, id="skip_declaration_file"),
        pytest.param("src/a.ts", "export declare type Role = 'a' | 'b';", 0, id="skip_declare_type"),
        pytest.param("src/a.ts", "declare global { type Role = 'a' | 'b'; }", 0, id="skip_declare_global"),
        pytest.param(
            "src/a.ts",
            "export const Role = { A: 'a', B: 'b' } as const;\nexport type Role = typeof Role[keyof typeof Role];",
            0,
            id="pojo_as_const_enum",
        ),
        pytest.param("src/a.ts", "export enum Role { A = 'a', B = 'b' }", 0, id="ts_enum"),
        pytest.param("src/a.ts", "export interface Fighter { type: 'Fighter'; }", 0, id="discriminated_interface"),
        pytest.param("src/a.ts", "export type ApiPath = `/api/${string}` | `/v2/${string}`;", 0, id="template_literal_pattern"),
        pytest.param("src/a.ts", "// type Role = 'a' | 'b';\nconst s = \"type X = 'a' | 'b'\";", 0, id="comment_and_string_ignored"),
        pytest.param("src/a.ts", "export type Single = 'only';", 0, id="single_literal"),
        pytest.param("src/a.ts", "export type NumOrStr = string | number;", 0, id="non_literal_union"),
    ],
)
def test_no_string_literal_union_cases(rel_path: str, source: str, expected_count: int):
    violations = code_validations.validate_file_content(rel_path, source)
    assert len(violations) == expected_count, violations
    for v in violations:
        assert "or runtime `enum`" not in v.message


def test_compute_changed_new_lines_ignores_u3_context_and_deletions():
    diff_u3 = """@@ -1,5 +1,5 @@
 ctx1
-old_line
+new_line
 ctx2
-deleted_only
 ctx3
"""
    assert code_validations.compute_changed_new_lines_from_diff(diff_u3) == {2}


def test_config_disable_and_opt_out(git_repo: Path, capsys: pytest.CaptureFixture[str]):
    source = "export type Role = 'a' | 'b';\n"
    (git_repo / ".crenet-governance.json").write_text('{"code_validations": false}\n', encoding="utf-8")
    assert code_validations.validate_file_content("src/a.ts", source, repo_root=git_repo) == []

    (git_repo / ".crenet-governance.json").write_text(
        json.dumps({"code_validations": {"disabled_rules": ["no-string-literal-union"]}}),
        encoding="utf-8",
    )
    assert code_validations.validate_file_content("src/a.ts", source, repo_root=git_repo) == []

    (git_repo / ".crenet-governance.json").write_text("{invalid", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid JSON"):
        code_validations.load_validation_config(git_repo, strict=True)
    assert code_validations.load_validation_config(git_repo, strict=False) == (True, set())
    assert "Invalid JSON" in capsys.readouterr().err


def test_cli_fails_closed_on_explicit_missing_or_out_of_repo_files(
    git_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    assert code_validations.main(["--repo", str(git_repo), "--files", "src/missing.ts"]) == 2
    assert "does not exist" in capsys.readouterr().err

    outside = tmp_path / "outside.ts"
    outside.write_text("export const ok = 1;\n", encoding="utf-8")
    assert code_validations.main(["--repo", str(git_repo), "--files", str(outside), "--json"]) == 2
    err_json = json.loads(capsys.readouterr().out)
    assert err_json["passed"] is False
    assert "outside repository root" in err_json["error"]


def test_invalid_utf8_source_warns_in_hook_and_fails_in_strict_mode(
    git_repo: Path, capsys: pytest.CaptureFixture[str]
):
    bad_utf8 = git_repo / "src" / "bad.ts"
    bad_utf8.parent.mkdir(parents=True)
    bad_utf8.write_bytes(b"\xff\xfe\x00invalid")

    rel, violations = code_validations.validate_hook_target(
        {"toolCall": {"name": "write_file", "args": {"Path": str(bad_utf8)}}},
        git_repo,
    )
    assert rel == "src/bad.ts"
    assert violations == []
    assert "Failed to read" in capsys.readouterr().err

    with pytest.raises(ValueError, match="Failed to read"):
        code_validations.read_source_for_validation(bad_utf8, "src/bad.ts", strict=True)


def test_custom_validator_registry_extensibility():
    saved = list(code_validations.VALIDATORS)
    try:
        code_validations.register_validator(
            code_validations.CodeValidator(
                rule_id="no-todo-comment",
                description="Example custom rule.",
                extensions=(".ts",),
                check_fn=lambda path, src: [
                    code_validations.CodeViolation("no-todo-comment", path, 1, 1, "Remove TODO")
                ]
                if "TODO" in src
                else [],
            )
        )
        violations = code_validations.validate_file_content("src/a.ts", "// TODO: clean up\n")
        assert any(v.rule_id == "no-todo-comment" for v in violations)
    finally:
        code_validations.VALIDATORS[:] = saved


def test_validate_hook_target_and_cli_runner(git_repo: Path, capsys: pytest.CaptureFixture[str]):
    bad_file = git_repo / "src/target.ts"
    bad_file.parent.mkdir(parents=True)
    bad_file.write_text("export type GameTarget = 'quiz' | 'caelum';\n", encoding="utf-8")

    assert (
        code_validations.validate_hook_target(
            {"toolCall": {"name": "write_file", "args": {"Path": str(git_repo / "README.md")}}},
            git_repo,
        )
        == (None, [])
    )
    assert (
        code_validations.validate_hook_target(
            {"error": "tool failed", "toolCall": {"name": "write_file", "args": {"Path": str(bad_file)}}},
            git_repo,
        )
        == (None, [])
    )

    rel, violations = code_validations.validate_hook_target(
        {"toolCall": {"name": "write_file", "args": {"Path": str(bad_file)}}},
        git_repo,
    )
    assert rel == "src/target.ts"
    assert len(violations) == 1 and violations[0].rule_id == "no-string-literal-union"

    rc_fail = code_validations.main(["--repo", str(git_repo), "--json"])
    assert rc_fail == 1
    out = json.loads(capsys.readouterr().out)
    assert out["passed"] is False
    assert out["violations"][0]["rule_id"] == "no-string-literal-union"

    bad_file.write_text("export const GameTarget = { QUIZ: 'quiz', CAELUM: 'caelum' } as const;\n", encoding="utf-8")
    assert code_validations.main(["--repo", str(git_repo)]) == 0
    assert "OK:" in capsys.readouterr().out


def test_commit_gate_blocks_new_union_and_diff_scopes_existing_and_renamed_files(git_repo: Path):
    legacy = git_repo / "src/legacy.ts"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("export type OldUnion = 'a' | 'b';\nexport const x = 1;\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=git_repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "legacy"], cwd=git_repo, check=True, capture_output=True)

    # Touching an unrelated line in legacy.ts passes (diff-scoped)
    legacy.write_text("export type OldUnion = 'a' | 'b';\nexport const x = 2;\n", encoding="utf-8")
    subprocess.run(["git", "add", "src/legacy.ts"], cwd=git_repo, check=True, capture_output=True)
    assert atomic_commit.verify_staged_slice(git_repo, skip_worktree=True)["passed"] is True

    # Renaming legacy.ts via `git mv` with an unrelated 1-line edit also passes
    subprocess.run(["git", "mv", "src/legacy.ts", "src/renamed.ts"], cwd=git_repo, check=True, capture_output=True)
    (git_repo / "src/renamed.ts").write_text("export type OldUnion = 'a' | 'b';\nexport const x = 3;\n", encoding="utf-8")
    subprocess.run(["git", "add", "src/renamed.ts"], cwd=git_repo, check=True, capture_output=True)
    assert atomic_commit.verify_staged_slice(git_repo, skip_worktree=True)["passed"] is True

    # Adding a brand-new bare string-literal union fails the commit gate
    new_file = git_repo / "src/new.ts"
    new_file.write_text("export type Bad = 'x' | 'y';\n", encoding="utf-8")
    subprocess.run(["git", "add", "src/new.ts"], cwd=git_repo, check=True, capture_output=True)
    res_fail = atomic_commit.verify_staged_slice(git_repo, skip_worktree=True)
    assert res_fail["passed"] is False
    assert any("no-string-literal-union" in e for e in res_fail["errors"])


def test_eslint_rule_module_reports_real_tsestree_nodes():
    eslint_mod = REPO_ROOT / "configs" / "eslint.code-standards.mjs"
    script = f"""
import {{ noStringLiteralUnionRule }} from {json.dumps(eslint_mod.as_uri())};
const reports = [];
const visitor = noStringLiteralUnionRule.create({{
  filename: 'src/peers.ts',
  report: (r) => reports.push(r),
}});

// Real TSESTree wraps literal union members in TSLiteralType
visitor.TSTypeAliasDeclaration({{
  id: {{ name: 'GameTarget' }},
  typeAnnotation: {{
    type: 'TSUnionType',
    types: [
      {{ type: 'TSLiteralType', literal: {{ type: 'Literal', value: 'quiz' }} }},
      {{ type: 'TSParenthesizedType', typeAnnotation: {{ type: 'TSLiteralType', literal: {{ type: 'TemplateLiteral', quasis: [], expressions: [] }} }} }},
      {{ type: 'TSNullKeyword' }},
    ],
  }},
}});

// Declare type alias must be ignored
visitor.TSTypeAliasDeclaration({{
  declare: true,
  id: {{ name: 'AmbientRole' }},
  typeAnnotation: {{
    type: 'TSUnionType',
    types: [
      {{ type: 'TSLiteralType', literal: {{ type: 'Literal', value: 'a' }} }},
      {{ type: 'TSLiteralType', literal: {{ type: 'Literal', value: 'b' }} }},
    ],
  }},
}});

// Declaration file (.d.ts) must return empty visitor
const dtsVisitor = noStringLiteralUnionRule.create({{ filename: 'src/types.d.ts', report: () => {{}} }});
if (Object.keys(dtsVisitor).length !== 0) {{
  console.error('Expected empty visitor for .d.ts');
  process.exit(1);
}}

// Mixed union must be ignored
visitor.TSTypeAliasDeclaration({{
  id: {{ name: 'Mixed' }},
  typeAnnotation: {{
    type: 'TSUnionType',
    types: [
      {{ type: 'TSLiteralType', literal: {{ type: 'Literal', value: 'quiz' }} }},
      {{ type: 'TSNumberKeyword' }},
    ],
  }},
}});

if (reports.length !== 1 || reports[0].data.name !== 'GameTarget') {{
  console.error('Unexpected reports:', reports);
  process.exit(1);
}}
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_skip_tests_unscoped_exclude_and_cli_staged(git_repo: Path, capsys: pytest.CaptureFixture[str]):
    py_magic = "def f(h):\n  if h == 'claude': return 1\n  if h == 'claude': return 2\n"
    # Test files are skipped by `no-magic-string-literal` (`skip_tests=True`)
    assert code_validations.validate_file_content("tests/test_demo.py", py_magic, repo_root=git_repo) == []
    assert len(code_validations.validate_file_content("src/demo.py", py_magic, repo_root=git_repo)) >= 1

    # `unscoped_exclude` skips full-repo scans (`changed_lines=None`) but still flags changed lines
    (git_repo / ".crenet-governance.json").write_text(
        json.dumps(
            {
                "code_validations": {
                    "unscoped_exclude": {"no-magic-string-literal": ["scripts/legacy.py"]}
                }
            }
        ),
        encoding="utf-8",
    )
    assert code_validations.validate_file_content("scripts/legacy.py", py_magic, repo_root=git_repo) == []
    assert (
        len(
            code_validations.validate_file_content(
                "scripts/legacy.py", py_magic, repo_root=git_repo, changed_lines={2}
            )
        )
        >= 1
    )

    # CLI `--staged` catches staged violations and passes when clean
    staged_bad = git_repo / "src" / "staged_bad.py"
    staged_bad.parent.mkdir(parents=True, exist_ok=True)
    staged_bad.write_text(py_magic, encoding="utf-8")
    subprocess.run(["git", "add", "src/staged_bad.py"], cwd=git_repo, check=True, capture_output=True)
    assert code_validations.main(["--repo", str(git_repo), "--staged"]) == 1
    assert "no-magic-string-literal" in capsys.readouterr().out

    staged_bad.write_text("def f(h):\n  return h\n", encoding="utf-8")
    subprocess.run(["git", "add", "src/staged_bad.py"], cwd=git_repo, check=True, capture_output=True)
    assert code_validations.main(["--repo", str(git_repo), "--staged"]) == 0


def test_eslint_no_magic_string_literal_rule():
    eslint_mod = REPO_ROOT / "configs" / "eslint.code-standards.mjs"
    script = f"""
import {{ noMagicStringLiteralRule }} from {json.dumps(eslint_mod.as_uri())};
const reports = [];
const visitor = noMagicStringLiteralRule.create({{
  filename: 'src/app.ts',
  report: (r) => reports.push(r),
}});

const fnNode = {{ loc: {{ start: {{ line: 1 }} }} }};
visitor.FunctionDeclaration(fnNode);
visitor.BinaryExpression({{
  operator: '===',
  left: {{ type: 'Identifier', name: 'mode' }},
  right: {{ type: 'Literal', value: 'claude' }},
}});
visitor.BinaryExpression({{
  operator: '===',
  left: {{ type: 'Identifier', name: 'mode' }},
  right: {{ type: 'Literal', value: 'claude' }},
}});
visitor.BinaryExpression({{
  operator: '===',
  left: {{ type: 'UnaryExpression', operator: 'typeof' }},
  right: {{ type: 'Literal', value: 'string' }},
}});
visitor.CallExpression({{
  callee: {{
    type: 'MemberExpression',
    object: {{
      type: 'ArrayExpression',
      elements: [
        {{ type: 'Literal', value: 'alpha' }},
        {{ type: 'Literal', value: 'beta' }},
        {{ type: 'Literal', value: 'gamma' }},
      ],
    }},
    property: {{ type: 'Identifier', name: 'includes' }},
  }},
  arguments: [],
}});
visitor['FunctionDeclaration:exit']();
visitor['Program:exit']();

const testVisitor = noMagicStringLiteralRule.create({{
  filename: 'src/app.test.ts',
  report: () => {{}},
}});
if (Object.keys(testVisitor).length !== 0) {{
  console.error('Expected empty visitor for test file');
  process.exit(1);
}}
const ids = reports.map((r) => r.messageId);
if (!ids.includes('repeatedComparison') || !ids.includes('inlineCollection')) {{
  console.error('Unexpected reports:', reports);
  process.exit(1);
}}
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
