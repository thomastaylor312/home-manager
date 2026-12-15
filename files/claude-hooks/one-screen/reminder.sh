#!/bin/sh
# Prints the short one-screen reminder on every prompt.
# A session opts out by creating ${XDG_STATE_HOME:-~/.local/state}/one-screen/off/<session id>
# (the command-and-control skill does, because its replies go to Discord in their own format).
input=$(cat)
session_id=$(printf '%s' "$input" | sed -n 's/.*"session_id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
if [ -n "$session_id" ] && [ -e "${XDG_STATE_HOME:-$HOME/.local/state}/one-screen/off/$session_id" ]; then
  exit 0
fi
cat "$(dirname "$0")/reminder.txt"
exit 0
