#!/bin/bash
# run a command in the disposable env, inside the persistent loopback-only network namespace
J=/tmp/claude-8335/s/495528929809/scratchpad/juno
exec env -i TERM=dumb LANG=C.UTF-8 USER=bees nsenter -t "$(cat $J/netns.pid)" -U -n --preserve-credentials bash --norc --noprofile -c '. '$J'/env.sh; cd "$HIVE" 2>/dev/null || cd '$J'; "$@"' bash "$@"
