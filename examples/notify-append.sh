#!/bin/sh
# Command notifier example: append the event (one JSON line on stdin) to FILE, then say "accepted".
#   djobs check --notifier "command:sh examples/notify-append.sh /path/to/wakes.jsonl"
# Replace the append with the call that wakes your agent; print "accepted" as soon as the receiver
# has the event, so a slow answer after that is never sent twice. Exit 0 counts as accepted too,
# and a child started in the background (`wake-agent &`) keeps running after the exit.
set -eu
log=${1:?usage: notify-append.sh FILE}
cat >>"$log"
echo accepted
