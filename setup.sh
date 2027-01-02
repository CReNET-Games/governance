#!/usr/bin/env bash
# Crenet Games Governance Setup Script
# - Per-repo mode (default): links rules, skills, hooks, and ignore symlinks
#   non-destructively into the parent workspace root.
# - Global mode (--global): installs a single shared crenet-governance MCP server
#   into $HOME and registers it cleanly in Antigravity, Cursor, and Claude Code.

set -euo pipefail

export PATH="$PATH:$HOME/.local/bin:$HOME/.cargo/bin"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PARENT_DIR="$(dirname "$SCRIPT_DIR")"
GLOBAL_DIR="${CRENET_GOVERNANCE_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/crenet-governance}"

AI_IGNORE_SYMLINKS=(
  ".geminiignore"
  ".aiexclude"
  ".cursorignore"
  ".claudeignore"
  ".clineignore"
  ".rooignore"
  ".aiderignore"
  ".codeiumignore"
  ".rgignore"
)

MODE="install"
GLOBAL_MODE=0
DISABLE_ASSET_PROVENANCE=0

for arg in "$@"; do
  case "$arg" in
    --global)
      GLOBAL_MODE=1
      ;;
    --clean|--uninstall)
      MODE="uninstall"
      ;;
    --no-asset-provenance)
      DISABLE_ASSET_PROVENANCE=1
      ;;
    *)
      echo "Unknown option: $arg" >&2
      echo "Usage: $0 [--global] [--clean|--uninstall] [--no-asset-provenance]" >&2
      exit 2
      ;;
  esac
done

if [ "$GLOBAL_MODE" -eq 1 ] && [ "$DISABLE_ASSET_PROVENANCE" -eq 1 ]; then
  echo "Error: --no-asset-provenance applies to per-repository setup, not --global." >&2
  exit 2
fi

update_global_mcp_configs() {
  python3 "$SCRIPT_DIR/scripts/setup_sync.py" mcp-configs "$1" "$2" "$HOME"
}

if [ "$GLOBAL_MODE" -eq 1 ]; then
  if [ "$MODE" = "uninstall" ]; then
    update_global_mcp_configs "uninstall" "$GLOBAL_DIR/scripts/run-mcp.sh"
    if [ -L "$HOME/.local/bin/crenet-commit" ] && [[ "$(readlink "$HOME/.local/bin/crenet-commit")" == */crenet-governance/* ]]; then
      rm -f "$HOME/.local/bin/crenet-commit"
    fi
    if [ -n "$GLOBAL_DIR" ] && [[ "$GLOBAL_DIR" == */crenet-governance ]]; then
      rm -rf "$GLOBAL_DIR"
    fi
    echo "✔ Global crenet-governance MCP server uninstalled."
    exit 0
  fi

  rm -rf "$GLOBAL_DIR/mcp-server" "$GLOBAL_DIR/scripts" "$GLOBAL_DIR/configs"
  mkdir -p "$GLOBAL_DIR/mcp-server" "$GLOBAL_DIR/scripts" "$GLOBAL_DIR/schemas"
  cp "$SCRIPT_DIR/mcp-server/server.py" "$GLOBAL_DIR/mcp-server/server.py"
  cp "$SCRIPT_DIR/scripts/"*.py "$GLOBAL_DIR/scripts/"
  if [ -d "$SCRIPT_DIR/scripts/validators" ]; then
    mkdir -p "$GLOBAL_DIR/scripts/validators"
    cp "$SCRIPT_DIR/scripts/validators/"*.py "$GLOBAL_DIR/scripts/validators/"
  fi
  cp "$SCRIPT_DIR/scripts/run-mcp.sh" "$GLOBAL_DIR/scripts/run-mcp.sh"
  cp "$SCRIPT_DIR/schemas/asset_ledger_schema.json" "$GLOBAL_DIR/schemas/asset_ledger_schema.json"
  cp "$SCRIPT_DIR/fastmcp.json" "$GLOBAL_DIR/fastmcp.json"
  cp "$SCRIPT_DIR/pyproject.toml" "$GLOBAL_DIR/pyproject.toml"
  if [ -d "$SCRIPT_DIR/configs" ]; then
    mkdir -p "$GLOBAL_DIR/configs"
    cp "$SCRIPT_DIR/configs/"* "$GLOBAL_DIR/configs/"
  fi
  if [ -f "$SCRIPT_DIR/uv.lock" ]; then
    cp "$SCRIPT_DIR/uv.lock" "$GLOBAL_DIR/uv.lock"
  fi
  chmod +x "$GLOBAL_DIR/scripts/run-mcp.sh" "$GLOBAL_DIR/scripts/"*.py

  if [ "${CRENET_SKIP_UV_SYNC:-0}" != "1" ]; then
    if command -v uv >/dev/null 2>&1; then
      uv sync --frozen --no-dev --offline --project "$GLOBAL_DIR" >/dev/null 2>&1 \
        || uv sync --frozen --no-dev --project "$GLOBAL_DIR" >/dev/null 2>&1 \
        || true
    fi
    if [ ! -e "$GLOBAL_DIR/.venv" ] && [ -d "$SCRIPT_DIR/.venv" ]; then
      ln -s "$SCRIPT_DIR/.venv" "$GLOBAL_DIR/.venv"
    fi
  fi

  mkdir -p "$HOME/.local/bin"
  if [ ! -e "$HOME/.local/bin/crenet-commit" ] || [ -L "$HOME/.local/bin/crenet-commit" ]; then
    ln -sfn "$GLOBAL_DIR/scripts/atomic_commit.py" "$HOME/.local/bin/crenet-commit"
  fi

  update_global_mcp_configs "install" "$GLOBAL_DIR/scripts/run-mcp.sh"
  echo "✔ Installed global crenet-governance MCP server -> $GLOBAL_DIR"
  exit 0
fi

if [ ! -e "$PARENT_DIR/.git" ]; then
  echo "Error: $PARENT_DIR is not a Git repository. Run ./governance/setup.sh from a parent repo, or ./setup.sh --global for global MCP setup." >&2
  exit 1
fi

update_fenced_gitignore() {
  python3 "$SCRIPT_DIR/scripts/setup_sync.py" gitignore "$@"
}

update_fenced_agents_md() {
  python3 "$SCRIPT_DIR/scripts/setup_sync.py" agents-md "$1" "$2" "$3"
}

# Uninstall / Clean mode
if [ "$MODE" = "uninstall" ]; then
  echo "Cleaning governance symlinks and fenced entries in: $PARENT_DIR"

  [ -L "$PARENT_DIR/.agents/rules/governance" ] && rm -f "$PARENT_DIR/.agents/rules/governance"
  if [ -d "$SCRIPT_DIR/.agents/skills" ]; then
    for skill_dir in "$SCRIPT_DIR/.agents/skills/"*; do
      if [ -d "$skill_dir" ]; then
        skill_name="$(basename "$skill_dir")"
        [ -L "$PARENT_DIR/.agents/skills/$skill_name" ] && rm -f "$PARENT_DIR/.agents/skills/$skill_name"
      fi
    done
  fi
  [ -L "$PARENT_DIR/.antigravity" ] && rm -f "$PARENT_DIR/.antigravity"
  [ -L "$PARENT_DIR/.agents/hooks.json" ] && rm -f "$PARENT_DIR/.agents/hooks.json"
  [ -L "$PARENT_DIR/.agents/hook.py" ] && rm -f "$PARENT_DIR/.agents/hook.py"
  [ -L "$PARENT_DIR/.agents/plugins/crenet-governance" ] && rm -f "$PARENT_DIR/.agents/plugins/crenet-governance"
  rmdir "$PARENT_DIR/.agents/plugins" 2>/dev/null || true
  [ -L "$PARENT_DIR/.mcp.json" ] && rm -f "$PARENT_DIR/.mcp.json"

  if [ -L "$PARENT_DIR/.claude" ]; then
    rm -f "$PARENT_DIR/.claude"
  elif [ -d "$PARENT_DIR/.claude" ]; then
    [ -L "$PARENT_DIR/.claude/hooks/check_assets.sh" ] && rm -f "$PARENT_DIR/.claude/hooks/check_assets.sh"
    [ -L "$PARENT_DIR/.claude/hooks/hook.py" ] && rm -f "$PARENT_DIR/.claude/hooks/hook.py"
    [ -L "$PARENT_DIR/.claude/settings.json" ] && rm -f "$PARENT_DIR/.claude/settings.json"
    if [ -d "$SCRIPT_DIR/.claude/skills" ]; then
      for skill_dir in "$SCRIPT_DIR/.claude/skills/"*; do
        if [ -e "$skill_dir" ]; then
          skill_name="$(basename "$skill_dir")"
          [ -L "$PARENT_DIR/.claude/skills/$skill_name" ] && rm -f "$PARENT_DIR/.claude/skills/$skill_name"
        fi
      done
    fi
  fi

  for ignore_link in "${AI_IGNORE_SYMLINKS[@]}"; do
    [ -L "$PARENT_DIR/$ignore_link" ] && rm -f "$PARENT_DIR/$ignore_link"
  done

  if [ -f "$PARENT_DIR/.aiignore" ] && [ -f "$SCRIPT_DIR/.aiignore" ]; then
    python3 "$SCRIPT_DIR/scripts/setup_sync.py" aiignore "$PARENT_DIR/.aiignore" "$SCRIPT_DIR/.aiignore" uninstall >/dev/null
  fi
  if [ -f "$PARENT_DIR/.gitignore" ]; then
    update_fenced_gitignore "$PARENT_DIR/.gitignore" "uninstall"
  fi
  if [ -f "$PARENT_DIR/AGENTS.md" ]; then
    update_fenced_agents_md "$PARENT_DIR/AGENTS.md" "uninstall" "$SCRIPT_DIR/.agents/rules" >/dev/null
  fi
  if git -C "$PARENT_DIR" rev-parse --git-dir >/dev/null 2>&1; then
    existing_next_alias="$(git -C "$PARENT_DIR" config --local --get alias.next 2>/dev/null || true)"
    if [[ "$existing_next_alias" == *"scripts/atomic_commit.py"* ]]; then
      git -C "$PARENT_DIR" config --local --unset alias.next || true
    fi
  fi
  rmdir "$PARENT_DIR/.agents/rules" "$PARENT_DIR/.agents/skills" "$PARENT_DIR/.agents" 2>/dev/null || true
  rmdir "$PARENT_DIR/.claude/hooks" "$PARENT_DIR/.claude/skills" "$PARENT_DIR/.claude" 2>/dev/null || true

  echo "✔ Governance symlinks cleaned."
  exit 0
fi

echo "Initializing Crenet Games Governance in parent workspace: $PARENT_DIR"

if [ "$SCRIPT_DIR" != "$PARENT_DIR" ]; then
  GOV_REL="$(basename "$SCRIPT_DIR")"
  # 1. Remove legacy top-level symlinks safely (never rm -rf real dirs)
  if [ -L "$PARENT_DIR/.agents" ]; then
    rm -f "$PARENT_DIR/.agents"
    echo "✔ Removed legacy root .agents symlink."
  fi
  if [ -L "$PARENT_DIR/.antigravity" ]; then
    rm -f "$PARENT_DIR/.antigravity"
    echo "✔ Removed legacy root .antigravity symlink."
  fi
  if [ -L "$PARENT_DIR/.claude" ]; then
    rm -f "$PARENT_DIR/.claude"
    echo "✔ Replaced legacy .claude symlink with non-destructive .claude/ directory."
  fi

  # Create physical .agents and .claude directory layout in parent project root
  mkdir -p "$PARENT_DIR/.agents/rules" "$PARENT_DIR/.agents/skills"
  mkdir -p "$PARENT_DIR/.claude/hooks" "$PARENT_DIR/.claude/skills"

  # 2. Granularly link governance rules into .agents/rules/governance
  [ -L "$PARENT_DIR/.agents/rules/governance" ] && rm -f "$PARENT_DIR/.agents/rules/governance"
  ln -sfn "../../$GOV_REL/.agents/rules" "$PARENT_DIR/.agents/rules/governance"
  echo "✔ Linked governance rules -> $PARENT_DIR/.agents/rules/governance"

  # 3. Granularly link each governance skill into .agents/skills/ and .claude/skills/
  GITIGNORE_ENTRIES=(
    ".agents/rules/governance"
    ".agents/hooks.json"
    ".agents/hook.py"
    ".claude/hooks/hook.py"
    "# Unambiguous Native / CMake / ESP-IDF / OS Artifacts"
    "cmake-build-*/"
    "_deps/"
    "managed_components/"
    ".ccache/"
    "sdkconfig.old"
    "*.o"
    "*.obj"
    "*.a"
    "*.elf"
    "*.uf2"
    ".DS_Store"
  )

  for skill_dir in "$SCRIPT_DIR/.agents/skills/"*; do
    if [ -d "$skill_dir" ]; then
      skill_name="$(basename "$skill_dir")"
      if [ ! -e "$PARENT_DIR/.agents/skills/$skill_name" ] || [ -L "$PARENT_DIR/.agents/skills/$skill_name" ]; then
        rm -f "$PARENT_DIR/.agents/skills/$skill_name"
        ln -sfn "../../$GOV_REL/.agents/skills/$skill_name" "$PARENT_DIR/.agents/skills/$skill_name"
        GITIGNORE_ENTRIES+=(".agents/skills/$skill_name")
      else
        echo "⚠ Custom directory $PARENT_DIR/.agents/skills/$skill_name detected; left untouched."
      fi

      if [ ! -e "$PARENT_DIR/.claude/skills/$skill_name" ] || [ -L "$PARENT_DIR/.claude/skills/$skill_name" ]; then
        rm -f "$PARENT_DIR/.claude/skills/$skill_name"
        ln -sfn "../../$GOV_REL/.agents/skills/$skill_name" "$PARENT_DIR/.claude/skills/$skill_name"
        GITIGNORE_ENTRIES+=(".claude/skills/$skill_name")
      fi
      echo "✔ Linked governance skill '$skill_name'"
    fi
  done

  # 3b. Link Antigravity & Claude hooks non-destructively
  if [ -f "$SCRIPT_DIR/.agents/hooks.json" ]; then
    ln -sfn "../$GOV_REL/.agents/hooks.json" "$PARENT_DIR/.agents/hooks.json"
    echo "✔ Linked agent hooks -> $PARENT_DIR/.agents/hooks.json"
  fi

  if [ -f "$SCRIPT_DIR/scripts/hook.py" ]; then
    ln -sfn "../$GOV_REL/scripts/hook.py" "$PARENT_DIR/.agents/hook.py"
    ln -sfn "../../$GOV_REL/scripts/hook.py" "$PARENT_DIR/.claude/hooks/hook.py"
    echo "✔ Linked unified hook dispatcher -> .agents/hook.py & .claude/hooks/hook.py"
  fi

  # Remove legacy per-check wrapper symlink if present
  [ -L "$PARENT_DIR/.claude/hooks/check_assets.sh" ] && rm -f "$PARENT_DIR/.claude/hooks/check_assets.sh"

  if [ -f "$SCRIPT_DIR/.claude/settings.json" ]; then
    if [ ! -e "$PARENT_DIR/.claude/settings.json" ] || [ -L "$PARENT_DIR/.claude/settings.json" ]; then
      ln -sfn "../$GOV_REL/.claude/settings.json" "$PARENT_DIR/.claude/settings.json"
      GITIGNORE_ENTRIES+=(".claude/settings.json")
      echo "✔ Linked Claude settings -> $PARENT_DIR/.claude/settings.json"
    else
      echo "⚠ Custom $PARENT_DIR/.claude/settings.json detected; left untouched."
    fi
  fi

  # 3c. Remove legacy per-repo MCP / workspace plugin symlinks (migrated to --global)
  [ -L "$PARENT_DIR/.agents/plugins/crenet-governance" ] && rm -f "$PARENT_DIR/.agents/plugins/crenet-governance"
  rmdir "$PARENT_DIR/.agents/plugins" 2>/dev/null || true
  [ -L "$PARENT_DIR/.mcp.json" ] && rm -f "$PARENT_DIR/.mcp.json"

  # 3d. Canonical .aiignore + Agent Ignore Symlinks
  if [ -f "$SCRIPT_DIR/.aiignore" ]; then
    aiignore_status="$(python3 "$SCRIPT_DIR/scripts/setup_sync.py" aiignore "$PARENT_DIR/.aiignore" "$SCRIPT_DIR/.aiignore")"
    echo "✔ Synchronized fenced .aiignore ($aiignore_status) in $PARENT_DIR/.aiignore"
  fi
  if [ -f "$PARENT_DIR/.aiignore" ]; then
    for ignore_link in "${AI_IGNORE_SYMLINKS[@]}"; do
      ln -sfn ".aiignore" "$PARENT_DIR/$ignore_link"
      GITIGNORE_ENTRIES+=("$ignore_link")
    done
    echo "✔ Linked agent ignore symlinks -> .aiignore"
  fi

  # 4. Cleanup orphan governance symlinks
  for dir_path in "$PARENT_DIR/.agents/rules" "$PARENT_DIR/.agents/skills" "$PARENT_DIR/.claude/skills"; do
    if [ -d "$dir_path" ]; then
      find "$dir_path" -maxdepth 2 -type l | while read -r link; do
        if [ ! -e "$link" ]; then
          rm -f "$link"
          echo "✔ Cleaned orphan symlink: $link"
        fi
      done
    fi
  done

  # 5. Fenced .gitignore synchronization
  update_fenced_gitignore "$PARENT_DIR/.gitignore" "install" "${GITIGNORE_ENTRIES[@]}"
  echo "✔ Synchronized fenced crenet-governance entries in $PARENT_DIR/.gitignore"

  # 6. Fenced AGENTS.md rule index synchronization
  agents_status="$(update_fenced_agents_md "$PARENT_DIR/AGENTS.md" "install" "$SCRIPT_DIR/.agents/rules")"
  echo "✔ Synchronized governance rule index ($agents_status) in $PARENT_DIR/AGENTS.md"

  # 6b. Local git alias for deterministic commit-chain stepping (`git next`)
  if git -C "$PARENT_DIR" rev-parse --git-dir >/dev/null 2>&1; then
    existing_next_alias="$(git -C "$PARENT_DIR" config --local --get alias.next 2>/dev/null || true)"
    if [ -z "$existing_next_alias" ] || [[ "$existing_next_alias" == *"scripts/atomic_commit.py"* ]]; then
      git -C "$PARENT_DIR" config --local alias.next "!python3 $GOV_REL/scripts/atomic_commit.py next"
      echo "✔ Configured local git alias: git next -> $GOV_REL/scripts/atomic_commit.py next"
    else
      echo "⚠ Custom git alias.next ('$existing_next_alias') detected; left untouched."
    fi
  fi
fi

# 7. Optional project-level asset provenance opt-out (.crenet-governance.json)
if [ "$DISABLE_ASSET_PROVENANCE" -eq 1 ]; then
  python3 "$SCRIPT_DIR/scripts/setup_sync.py" opt-out "$PARENT_DIR/.crenet-governance.json"
  echo "✔ Set \"asset_provenance\": false in $PARENT_DIR/.crenet-governance.json"
fi

echo "Governance setup complete!"
