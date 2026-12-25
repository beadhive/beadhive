# disposable environment; source inside the netns
export L=/tmp/claude-8335/s/495528929809/scratchpad/juno/lab
export HOME=$L/home BH_HOME=$L/home/.beadhive GIT_WORKSPACE=$L/ws BH_WORKTREES=$L/wt
export XDG_CONFIG_HOME=$HOME/.config XDG_CACHE_HOME=$HOME/.cache XDG_DATA_HOME=$HOME/.local/share XDG_STATE_HOME=$HOME/.local/state
export GIT_CONFIG_GLOBAL=$HOME/.gitconfig
export PATH=/home/bees/.local/bin:/usr/bin:/bin
export BH=/data/bees/beadhive/releases/0.54.13/bin/bh
export HIVE=$GIT_WORKSPACE/github/demo/lab
export BH_SKIP_SETUP_CHECK=1
export BH_WORKTREES_ALLOW_TMPFS=1
