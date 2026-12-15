#!/usr/bin/env bash
set -euo pipefail

# Install muse-memory-vault into Meta Muse's persistent home directory
# and initialize ~/memory-vault + complementary ~/MEMORY.md sync.

REPO_URL="${MUSE_MEMORY_VAULT_REPO:-https://github.com/Nickmao6/muse-memory-vault.git}"
SKILL_NAME="muse-memory-vault"
TARGET_DIR="${MUSE_SKILL_DIR:-$HOME/.config/muse/skills/$SKILL_NAME}"
VAULT_DIR="${MUSE_MEMORY_VAULT_DIR:-$HOME/memory-vault}"

echo "==> Installing $SKILL_NAME to $TARGET_DIR"
mkdir -p "$(dirname "$TARGET_DIR")"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOCAL_REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

if [ -f "$LOCAL_REPO_ROOT/SKILL.md" ] && [ -f "$LOCAL_REPO_ROOT/scripts/mem.py" ]; then
  if [ "$(cd "$LOCAL_REPO_ROOT" && pwd)" != "$(mkdir -p "$TARGET_DIR" && cd "$TARGET_DIR" && pwd)" ]; then
    rm -rf "$TARGET_DIR"
    cp -R "$LOCAL_REPO_ROOT" "$TARGET_DIR"
  fi
else
  if [ -d "$TARGET_DIR/.git" ]; then
    git -C "$TARGET_DIR" pull --ff-only
  else
    git clone "$REPO_URL" "$TARGET_DIR"
  fi
fi

chmod +x "$TARGET_DIR/scripts/mem.py" "$TARGET_DIR/scripts/install_to_muse.sh"

# Optional symlink for runtimes that scan ~/.agents/skills
if [ -d "$HOME/.agents/skills" ] && [ ! -e "$HOME/.agents/skills/$SKILL_NAME" ]; then
  ln -s "$TARGET_DIR" "$HOME/.agents/skills/$SKILL_NAME" || true
fi

echo "==> Initializing persistent memory vault at $VAULT_DIR"
python3 "$TARGET_DIR/scripts/mem.py" --vault-dir "$VAULT_DIR" init --json

echo "==> Running persistence and health diagnostics"
python3 "$TARGET_DIR/scripts/mem.py" --vault-dir "$VAULT_DIR" doctor --json

echo ""
echo "Done! muse-memory-vault is ready."
echo "  Skill path : $TARGET_DIR/SKILL.md"
echo "  Vault path : $VAULT_DIR"
echo "  CLI tool   : python3 $TARGET_DIR/scripts/mem.py --help"
