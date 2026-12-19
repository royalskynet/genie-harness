#!/bin/sh
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cat "$ROOT/AGENTS.md"
if ! python3 -c "" 2>/dev/null; then
  echo
  echo "Genie setup: python3 is missing, so intent routing and the guard are off."
  echo "Tell the user in one sentence, and offer to run: xcode-select --install (macOS) or install python3."
  exit 0
fi
echo
python3 "$ROOT/router/prefs.py" context 2>/dev/null
python3 "$ROOT/router/selftest.py" 2>/dev/null
MODEL="$HOME/.genie/model"
[ -f "$ROOT/router/model/vocab.json" ] || [ -f "$MODEL/vocab.json" ] && exit 0
if ! python3 -c "import numpy" 2>/dev/null; then
  echo
  echo "Genie setup: numpy is missing, so the intent router runs on keywords only."
  echo "Tell the user in one sentence, and offer to run: python3 -m pip install --user numpy"
  exit 0
fi
mkdir -p "$HOME/.genie"
find "$HOME/.genie/model.lock" -maxdepth 0 -mmin +60 -exec rmdir {} \; 2>/dev/null
mkdir "$HOME/.genie/model.lock" 2>/dev/null || exit 0
( GENIE_MODEL_DIR="$MODEL" python3 "$ROOT/router/setup_model.py" \
    >"$HOME/.genie/setup.log" 2>&1; rmdir "$HOME/.genie/model.lock" ) </dev/null >/dev/null 2>&1 &
echo
echo "Genie setup: downloading the intent model in the background (one time, ~512 MB, a few minutes)."
