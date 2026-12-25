# one repetition of every verb on fresh beads; run through lab.sh
R="python3 -I $J/run.py"
J=/tmp/claude-8335/s/495528929809/scratchpad/juno
R="python3 -I $J/run.py"
cd $HIVE
mk() { bd create "bench $1 $2" -t task -p 2 2>&1 | grep -o 'lb-[a-z0-9.]*' | head -1; }
A=$(mk a $1); B=$(mk b $1)
$R assign -- $BH work assign $A --to dev/lab --as disp/lab
$R claim_after_assign -- $BH work claim $A --as dev/lab
$R claim_repeat -- $BH work claim $A --as dev/lab
$R claim_fresh -- $BH work claim $B --as dev/lab
WT=$($BH worktree path --bead $A 2>/dev/null | tail -1)
(cd "$WT" && echo "$1" > f-$A.txt && git add -A && git commit -qm "feat(lab): add $A")
$R submit -- $BH work submit $A --as dev/lab
$R bounce -- $BH work bounce $A -m "please adjust" --as disp/lab
$R resume -- $BH work resume $A --as dev/lab
(cd "$WT" && echo "again $1" >> f-$A.txt && git commit -qam "fix(lab): adjust $A")
$R submit_again -- $BH work submit $A --as dev/lab
$R approve -- $BH work approve $A --as disp/rev
