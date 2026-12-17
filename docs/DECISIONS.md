# Decisions

## Dependencies
- Runtime: none (standard library only). The host needs a systemd user manager (`systemd-run --user`, `systemctl --user`).
- Dev: `hypothesis` - the card asks for a property test of the notification state machine.

## State layout
One directory per job under the state root (`--state-dir`, `$DURABLE_JOBS_DIR`, or
`$XDG_STATE_HOME/durable-jobs`, default `~/.local/state/durable-jobs`):

| File | Written by | When |
|---|---|---|
| `job.json` | `djobs start` | before `systemd-run`, again once the unit is launched |
| `out.log` | the wrapper | stdout and stderr of the command, appended |
| `result.json` | the wrapper, `djobs stop`, or `djobs check` (lost) | once; whoever writes first wins, under the job lock |
| `notify.json` | `djobs check` | before and after every notifier call |
| `lock` | everyone | `flock` target; `check` takes it non-blocking and skips a busy job |

Every JSON file is written to a temp file in the same directory, fsynced, and renamed over the
target, so a reader sees the old or the new content, never half of it. Directories are 0700 and
files 0600 regardless of the umask. Variable values passed with `--env` go to `systemd-run` only;
`job.json` keeps their names. Times are UTC ISO strings in whole seconds.

`start` holds the job lock from writing `job.json` until the unit is recorded as launched, so a
`check` running in between skips the job instead of calling it lost.

A state file that is not UTF-8 JSON, or lacks a key `check` reads (`job.json`: `id`, `name`,
`unit`; `result.json`: `state`; `notify.json`: `event_id`, `status`, `attempts`, `next_at`,
`first_failure_at`), or has another type there, is unreadable state: `check` reports that job,
counts it as a problem (exit 1) and goes on with the others; `status` lists it as `unreadable`
and exits 1; `stop` of it is one error line. Bad input never ends in a traceback.

## Why the unit result is not read from systemd
Captured on systemd 255 with `--collect` (tests/fixtures/captured/systemd-255-calls.json): after a
unit ends it is unloaded, and `systemctl --user show` answers `LoadState=not-found`,
`ActiveState=inactive`, `SubState=dead` whether the command exited zero, non-zero, or the unit was
SIGKILLed or stopped (the first capture also asked for `Result`, `ExecMainCode` and
`ExecMainStatus`: `success` and zeros in every case). Without `--collect` failed units stay loaded
until someone resets them. So the wrapper records the end itself and systemd only tells whether
the unit is still alive (`ActiveState` active, activating, deactivating, reloading or refreshing).
A job without a result whose unit is no longer alive is `lost`.

The wrapper forwards SIGTERM and SIGINT to the command and records `failed` with the signal, so a
runtime limit (`--max-runtime` = `RuntimeMaxSec`) or a `systemctl stop` that the wrapper sees is a
failure with a reason, not a loss. `djobs stop` writes `stopped` before it stops the unit; the
wrapper then finds a result and keeps it.

## Notification state machine
`notify.json` holds `status` (`pending`, `sending`, `sent`, `gave-up`), `attempts`,
`first_failure_at`, `next_at`, `last_attempt_at`, `outcome`, `last_error`. One `check` pass, under
the job lock:

1. `sent` or `gave-up`: nothing to do.
2. `sending` found: an earlier `check` died during the call; counted in `interrupted`, the retry
   follows the schedule from that attempt.
3. The slot that is due (`next_at`) lies more than two days after the first failure: `gave-up`,
   no call. It is the due slot that decides, not the time of the check: a check that runs late
   (the example timer drifts by seconds) still makes the last slot's attempt, once.
4. Before `next_at`: nothing to do.
5. Otherwise: `attempts` + 1, `status = sending`, `next_at` = the next slot (past the window
   when this is the last attempt, so an interrupted last call is not made again), written; then
   the notifier is called. `accepted` or `timeout-after-accept` -> `sent`. `failed` -> `pending` with
   the next slot, or `gave-up` when the schedule has ended.

## Retry schedule
`retry.next_attempt(first_failure, now)`: the first slot strictly after `now` on the grid of
quarter-hour steps for the first two hours after the first failure, then hourly steps, with no slot
later than two days after it. That is eight fast slots and forty-six hourly ones; with the first
attempt a job end gets at most fifty-five notifier calls (tests/unit/test_check.py pins this).

## Notifier protocol
- `file:PATH`: appends one JSON line per event under `flock`.
- `command:CMD`: CMD gets the event as one JSON line on stdin. The outcome comes from CMD's exit
  status, read with a wait bounded by `--timeout`, not from the end of its stdout: exit status zero
  within the timeout = accepted, and a child CMD left in the background (`wake-agent &`, the woken
  turn) keeps running and is never killed. stdin, stdout and stderr are temp files, so a child that
  holds them open delays nothing; only the first stdout line is read. If that line is `accepted`,
  the event counts as delivered even if CMD then fails or runs past `--timeout`. A CMD still
  running at the timeout is killed with its process group (the wait for it is bounded too) and is
  timeout-after-accept if it said `accepted` or exited zero just past the timeout, otherwise
  failed. Anything else = failed. (Before the review fix, the end of stdout decided: a notifier
  that exited zero with a background child was read as timed out, the child was killed, and the
  wake was sent again on every retry.)
- `webhook:URL`: POST of the event JSON with `Idempotency-Key: <event_id>`. A 2xx status = accepted;
  no connection, a send error or another status = failed; no answer before the timeout after the
  request was sent = timeout-after-accept.

Event keys: `event_id` (`<job id>:<state>`), `job_id`, `name`, `state`, `exit_code`, `signal`,
`detail`, `created_at`, `ended_at`, `attempt`, `log_tail` (the last twenty lines of `out.log`).

## Env guard
A variable counts as "set for this call" when the `djobs` process has it but its parent did not (or
had another value) when the parent started (`/proc/<ppid>/environ`; wrappers such as `timeout` and
`nice` are skipped). Shell bookkeeping (`_`, `SHLVL`, `PWD`, ...), venv activation (`VIRTUAL_ENV`,
`VIRTUAL_ENV_PROMPT`, and `PS1`, which activate exports with the prompt: found when the README lines refused to run from an activated venv), the stock
Ubuntu `~/.bashrc` exports (`LS_COLORS`, `LESSOPEN`, `LESSCLOSE`) and make's bookkeeping for its
children (`MAKEFLAGS`, `MAKELEVEL`, `MFLAGS`), both found in review, the user bus variables and
`DURABLE_JOBS_*` are ignored. `PATH`, `HOME` and `LANG` are always passed to the unit. Any other
name can be let through with `djobs start --ignore-env NAME` (repeatable); the job does not get it.
There is deliberately no environment variable that holds a list of ignored names: the guard's
input is the environment, and a list there would itself be set or not set per call.

## Example check service
examples/systemd/durable-jobs-check.service is `Type=oneshot` with `TimeoutStartSec=10min`. A
oneshot pass that hangs would hold the timer, and with it every later notification; ten minutes is
room for about twenty notifier calls at the default thirty-second `--timeout` plus the bounded kill
wait. A pass stopped there leaves its current call marked `sending`, and the next pass retries it on
the schedule (step 2 above), so the cost of the limit is at most one repeat, never a lost job end.

## Where the tests ran
Integration tests and the matrix ran as an unprivileged user with its own lingering user manager on
the host in docs/RESULTS.md environment E1. On a runner without a user manager they skip with the
reason in the skip message.

## Command name
The console script is `djobs`, not `jobs`: `jobs` is a bash builtin, so a script of that name
can never be called from a shell (found by running the README lines verbatim). A test checks every
console script name against the shell's builtins and keywords.

## Deviations from the portfolio template
- No `python -m durable_jobs demo`: the point of the repo is a real systemd unit, which an offline
  demo cannot show. The offline path is `pytest` (fakes built from captured shapes); "Run it" in the
  README uses the real user manager.
- No provider modules: the repo makes no LLM call (live-call budget 0).
