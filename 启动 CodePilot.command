#!/bin/zsh
cd "$(dirname "$0")" || exit 1
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if [[ -x .venv/bin/python ]]; then
  .venv/bin/python -B scripts/launch.py "$@"
elif command -v python3 >/dev/null; then
  python3 -B scripts/launch.py "$@"
elif command -v uv >/dev/null; then
  uv run --no-project --python 3.12 scripts/launch.py "$@"
else
  echo "需要 Python 3.12 和 uv，请查看 README。"
  exit 1
fi
