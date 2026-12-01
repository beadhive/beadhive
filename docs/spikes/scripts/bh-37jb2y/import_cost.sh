#!/usr/bin/env bash
# bh-37jb2y: where does Python import cost go for a trivial bh invocation?
# Uses the installed bh's own interpreter; prints top cumulative imports (us) per command.
set -euo pipefail
PY=$(head -1 "$(command -v bh)" | sed 's/^#!//')
top() { # top <label> -- <argv...>
  local label=$1; shift 2
  echo "== $label"
  "$PY" -X importtime -c "import sys; sys.argv=['bh'$(printf ",'%s'" "$@")]
from beadhive.bootstrap.cli import main
try: main()
except SystemExit: pass" 2>&1 >/dev/null | grep -E '^import time' | \
    awk -F'|' 'NR>1{gsub(/ /,"",$2); n=$3; sub(/^ +/,"",n); print $2, n}' | sort -rn | head -${TOPN:-12}
  echo "total import lines: $( "$PY" -X importtime -c "import sys; sys.argv=['bh'$(printf ",'%s'" "$@")]
from beadhive.bootstrap.cli import main
try: main()
except SystemExit: pass" 2>&1 >/dev/null | grep -c '^import time')  modules"
}
top "bh --version" -- --version
top "bh work issue <id>" -- work issue "${1:-bh-37jb2y}"
