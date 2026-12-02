#!/usr/bin/env bash
# Wire claude-phone into Claude Code: the MCP server, the four hooks, and the CLAUDE.md instructions.
# Safe to re-run. Run from anywhere, as the user who runs Claude Code.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
PHONE="$REPO/.venv/bin/phone"
[ -x "$PHONE" ] || { echo "Create the venv first: python3 -m venv .venv && .venv/bin/pip install -e ." >&2; exit 1; }
command -v claude >/dev/null || { echo "Install Claude Code first (https://claude.com/claude-code)." >&2; exit 1; }

claude mcp remove --scope user claude-phone >/dev/null 2>&1 || true
claude mcp add --scope user claude-phone -- "$PHONE" mcp

mkdir -p "$HOME/.claude"
"$REPO/.venv/bin/python" - "$PHONE" "$HOME/.claude/settings.json" <<'EOF'
import json, re, sys
from pathlib import Path
phone, path = sys.argv[1], Path(sys.argv[2])
data = json.loads(path.read_text()) if path.exists() and path.read_text().strip() else {}
hooks = data.setdefault("hooks", {})
for event, arg in (("SessionStart", "session-start"), ("SessionEnd", "session-end"),
                   ("UserPromptSubmit", "prompt"), ("Stop", "stop")):
    cmd = f"{phone} hook {arg}"
    groups = hooks.setdefault(event, [])
    # Drop earlier claude-phone hooks (another checkout path, say), keep everything else.
    for g in groups:
        g["hooks"] = [h for h in g.get("hooks", [])
                      if not re.search(r"/phone hook (session-start|session-end|prompt|stop)$", h.get("command", ""))]
    groups[:] = [g for g in groups if g.get("hooks")]
    groups.append({"hooks": [{"type": "command", "command": cmd}]})
path.write_text(json.dumps(data, indent=2) + "\n")
print(f"hooks written to {path}")
EOF

# CLAUDE.md instructions, with the owner's name from config.toml.
read -r SLUG NAME < <("$REPO/.venv/bin/python" -c 'from claude_phone import config; s=config.load(); print(s.owner_slug, s.owner_name)')
if [ "$SLUG" = user ]; then
  echo "Set owner_name in ~/.claude-phone/config.toml first (your first name), then re-run." >&2
  exit 1
fi
MD="$HOME/.claude/CLAUDE.md"
touch "$MD"
if ! grep -q "claude-phone:begin" "$MD"; then
  {
    echo
    echo "<!-- claude-phone:begin -->"
    sed -n '/^```markdown$/,/^```$/p' "$REPO/docs/claude-md-snippet.md" | sed '1d;$d' \
      | sed "s/call_sam/call_${SLUG}/g; s/notify_sam/notify_${SLUG}/g; s/Sam/${NAME}/g"
    echo "<!-- claude-phone:end -->"
  } >> "$MD"
  echo "instructions appended to $MD"
else
  echo "$MD already has the claude-phone instructions"
fi
echo "Done. Start Claude Code inside tmux (tmux new -s claude, then claude) so the phone can type into it."
