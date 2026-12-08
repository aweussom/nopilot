#!/bin/bash
# overlay-enter.sh PROJECT LAYER SESSION COMMAND...: run COMMAND seeing PROJECT through an overlay whose changes land in LAYER/upper.
# Why: with overlay = on in nopilot.ini, nothing the model writes touches the real project until the session ends. The upper layer holds exactly the files it changed, which makes "what did it do" an ls, a snapshot per step a copy of a few files, and throwing a session away an rm.
# Called by nopilot.py inside "unshare -Urm", so the mounts exist only for this command and need no root. Inside, the user shows as root; outside, every file is still the owner's.
# The session's own state (.nopilot) is bound through unchanged, so the model and the harness read and write the same context.txt.
# SESSION/before shows the project as it really is on disk, which is how it was when the session started, read-only: the model's own copy of the original, so it need not make one.
set -e
P=$1; R=$2; S=$3; shift 3
mount --bind "$P/.nopilot" "$R/state"
mount --bind "$P" "$R/lower"
mount -t overlay overlay -o "lowerdir=$P,upperdir=$R/upper,workdir=$R/work,userxattr" "$P"
mount --bind "$R/state" "$P/.nopilot"
mount --bind "$R/lower" "$S/before"
mount -o remount,bind,ro "$S/before"
cd "$P"
exec "$@"
