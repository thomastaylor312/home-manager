#!/bin/sh
# Prints the one-screen rules (SKILL.md without frontmatter) into the session context.
echo 'ONE-SCREEN MODE is on for this session. The rules below apply to every reply.'
awk 'n >= 2; /^---$/ { n++ }' "$HOME/.claude/skills/one-screen/SKILL.md"
exit 0
