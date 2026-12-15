#!/bin/sh
# Prints the one-screen rules (SKILL.md without frontmatter) into the session context.
# A session opts out by creating ${XDG_STATE_HOME:-~/.local/state}/one-screen/off/<session id>
# (the command-and-control skill does, because its replies go to Discord in their own format).
input=$(cat)
session_id=$(printf '%s' "$input" | sed -n 's/.*"session_id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
if [ -n "$session_id" ] && [ -e "${XDG_STATE_HOME:-$HOME/.local/state}/one-screen/off/$session_id" ]; then
  exit 0
fi
echo 'ONE-SCREEN MODE is on for this session. The rules below apply to every reply.'
awk 'n >= 2; /^---$/ { n++ }' "$HOME/.claude/skills/one-screen/SKILL.md"
exit 0
