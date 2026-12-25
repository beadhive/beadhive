J=/tmp/claude-8335/s/495528929809/scratchpad/juno
cd /home/bees/.beadhive/worktrees/github/beadhive/beadhive/bh-fs1xmp
BH=/home/bees/.local/bin/bh
R="python3 -I $J/run.py"
PY=/data/bees/beadhive/releases/0.54.13/bin/python
$R live_guard_probe -- $PY $J/guardprobe.py
$R live_claim_preview -- $BH work claim bh-fs1xmp --as dev/juno --preview
$R live_brief -- $BH work brief bh-fs1xmp
$R live_help -- $BH work claim --help
