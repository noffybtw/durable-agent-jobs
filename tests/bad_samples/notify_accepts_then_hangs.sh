#!/bin/sh
# Bad sample 1: the receiver takes the wake, then does not answer within the timeout.
# Every call appends one line to $1, so a test can count how often it was woken.
echo call >>"$1"
cat >/dev/null
echo accepted
sleep 30
