#!/bin/bash
# Start nopilot in the current directory inside tmux (or byobu, which uses tmux), one window per view.
# Why: the harness keeps all its state as files, so "showing progress" needs no interface code: each window is
# tail or watch on one of those files. Switch windows as usual (byobu: F3/F4; tmux: prefix n/p).
# Usage: cd <project> && NOPILOT_MODEL=... nopilot-tmux.sh [-c]     (-c continues the latest session)
# The views follow .nopilot/latest, which the harness points at the session it has just started.
# Windows: chat (the harness), context (what the model is shown next), meter, log (commands and output).
HERE=$(dirname "$(readlink -f "$0")")
D=$PWD/.nopilot/latest
S=nopilot-$(basename "$PWD")
if tmux has-session -t "$S" 2>/dev/null; then
  exec tmux attach -t "$S"
fi
tmux new-session -d -s "$S" -n chat "python3 $HERE/nopilot.py $*; echo 'nopilot has stopped. Enter closes.'; read"
sleep 1
tmux new-window -t "$S" -n context "watch -n 1 -t 'readlink $D; cat $D/context.txt'"
tmux new-window -t "$S" -n meter "tail -n 50 -F $D/meter.log"
tmux new-window -t "$S" -n log "tail -n 200 -F $D/transcript.log"
tmux select-window -t "$S:chat"
exec tmux attach -t "$S"
