#!/bin/sh
# Start one of this plugin's MCP servers with a Python 3.10+ that has the mcp package.
# Usage: run.sh <server dir>/server.py
#
# Apps started from the macOS Dock, such as the Claude desktop app, launch MCP servers with a
# minimal PATH (/usr/bin:/bin:...), where python3 is Apple's 3.9 without mcp, so a bare
# `python3` crashes on start. This also tries the usual install locations.
here=$(cd "$(dirname "$0")" && pwd)
server="$here/$1"
PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$HOME/.pyenv/shims:/Library/Frameworks/Python.framework/Versions/Current/bin"
for py in python3 python3.15 python3.14 python3.13 python3.12 python3.11 python3.10; do
  if command -v "$py" >/dev/null 2>&1 && "$py" -c 'import sys, mcp; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; then
    exec "$py" -u "$server"
  fi
done
echo "uniswap-cca: no Python 3.10+ with the mcp package found. Install Python 3.10+, then run: python3 -m pip install 'mcp>=1.2.0,<2.0.0'" >&2
exit 1
