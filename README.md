# durable-agent-jobs - long agent tasks that survive the turn and a restart, one wake per job end

![demo](docs/demo.svg)

## What it does
An AI agent that starts a long task (a build, a scrape, a test run) loses track of it when its turn
ends or its process restarts, and then either never hears the result or hears it twice.
`djobs start -- CMD` runs the command as a transient `systemd --user` unit and records it on disk;
`djobs check` (from a timer) finds jobs that ended, failed or vanished and calls a notifier once per
job end, retrying a failed notification on a fixed schedule without sending duplicates.

## Architecture
```mermaid
flowchart LR
  A[agent turn] -->|djobs start| J[cli]
  J --> U[systemd-run --user unit]
  U --> W[wrapper: out.log, result.json]
  C[djobs check, timer] --> ST[state files, atomic write + flock]
  W --> ST
  C --> N[notifier: command / webhook / file]
  N -->|fail| Q[pending wake: 15 min steps, then hourly, give up at 48 h]
  Q --> N
```
`cli` starts the unit through `units` (the only module that calls `systemd-run` and `systemctl`).
Inside the unit a small wrapper runs the command, writes its output to `out.log` and how it ended to
`result.json`. `check` takes a per-job `flock`, decides done / failed / stopped / lost, and hands one
event to the notifier; `retry` computes the next attempt from the first failure and the current time.
No LLM is called anywhere; the notifier is whatever wakes your agent (a command, a webhook, a file).

## Key decisions
| Decision | Options considered | Why this one | Trade-off |
|---|---|---|---|
| How a job ended comes from the wrapper's `result.json`, systemd only answers "still alive?" | read `Result` and `ExecMainStatus` from `systemctl show`; keep units loaded (no `--collect`) | with `--collect` an ended unit is unloaded at once and `systemctl show` reports `Result=success` for a job that succeeded, failed or was killed alike (captured live, tests/fixtures/captured/) | a job whose wrapper is SIGKILLed has no exit status: it is reported as `lost` |
| A notification the receiver accepted but answered too slowly is recorded as sent and never repeated | retry until a clean answer (at least once) | a repeated wake starts a second agent turn on the same result; that duplicate is the bug this repo was written against | a receiver that accepts and then drops the event is not retried |
| The attempt is written to `notify.json` before the notifier is called | write after the call | a `check` killed during the call would otherwise send again on its very next pass | after such a kill the retry waits one schedule step and may be a repeat; every event carries an `event_id` so a receiver can drop it |
| One `flock` per job, taken non-blocking by `check` | one global lock; no lock | two `check` runs never notify the same end, and a slow notifier for one job does not hold up the others | a job that is busy in another `check` waits for the next pass |
| Retry schedule as a pure function of the first failure and now (src/durable_jobs/retry.py) | counters in the state file; exponential backoff | testable with a fake clock, and the same answer after a restart of `check` | fixed steps that do not adapt to how long a receiver is down |
| `djobs start` refuses `FOO=1 djobs start ...` and asks for `--env FOO` | pass the caller's whole environment to the unit; no guard | the unit does not inherit the caller's environment, so a prefix assignment silently goes missing; passing everything would leak the shell's secrets into every job | a variable the parent already had when it started is not detected and still does not reach the unit (tested) |
| A user manager that cannot be reached means "unknown", never "lost" | treat an error as "unit gone" | a wrong bus address would otherwise mark every running job lost and wake every agent | nothing is detected while the manager is unreachable; `check` exits non-zero and says so |

## How quality is checked
- Tests: unit, contract (fake `systemd-run` and `systemctl` executables on `PATH` that answer with the shapes captured from one real run of each call), hypothesis property tests and integration tests on a real systemd user manager (marked `systemd`); run with `pytest`; 159 tests passed [R10], of them 9 integration tests passed [R11] on the real user manager. Where no user manager answers (GitHub runners usually have none) the integration tests skip with a reason
- Bad samples (tests/bad_samples/README.md): first, a notifier that accepts the wake and then runs past the timeout must be called once, not again on every `check` (tests/unit/test_check.py); second, a unit killed with SIGKILL must become `lost` with one wake (unit, contract and real-systemd tests); third, two `check` processes at once must send one notification (unit, contract and real-systemd tests); also a state file cut off mid-write and `FOO=1 djobs start ...`
- Property (hypothesis): under any order of `check`, notifier outcome (accepted, failed, accepted then timed out), a `check` that finds the job locked and clock steps, no job end is delivered twice, no call follows a delivery, each call for one end falls on its own schedule slot and none comes before its slot, and at most one call (the slot that was due) comes after the give-up time
- Reliability matrix on the real user manager (scripts/matrix.py): job ends done / failed / killed / stopped x notifier ok / fails twice / slow: 12/12 [R12] scenarios passed
- Eval: no eval: there is no model output to grade
- Cost and latency: no live run, no LLM call
- CI: GitHub Actions, lint + tests, offline, no secrets; the integration tests skip there (see above)

## Failure modes and limits
- Linux with a systemd user manager only. Jobs that should outlive the user's login session need lingering (`loginctl enable-linger`); lingering for a logged-out user was not tested, every test ran under a user that already lingers.
- Exactly once is not promised. An accepted-then-slow notification is never repeated (at most once); a `check` killed in the middle of a notifier call retries one schedule step later, which may repeat the event (same `event_id`).
- `lost` covers every end the wrapper could not record: SIGKILL, an OOM kill, a host reboot. It carries no exit status. A host reboot itself was not tested; only SIGKILL of the unit was.
- "Survives a restart" means the process that started the job (an agent turn, a gateway) may exit or restart: tested by `djobs start` exiting while the unit keeps running. It does not mean the job survives a reboot.
- The env guard reads the parent's start environment from `/proc`; when it cannot (the parent is the init process, the user manager, or another user's process) it lets the start go ahead. A variable exported before the parent started is not detected. One exported after it started (`export TOKEN=...` in the same shell) is refused until it is passed with `--env`, or let through without passing it with `--ignore-env TOKEN`. Ignored by the guard: `LS_COLORS`, `LESSOPEN`, `LESSCLOSE` (the stock Ubuntu `~/.bashrc` exports them), `MAKEFLAGS`, `MAKELEVEL`, `MFLAGS` (`djobs start` from a Makefile), `VIRTUAL_ENV`, `VIRTUAL_ENV_PROMPT` (the passed `PATH` already carries them) and `PS1` (venv activation exports the prompt), shell bookkeeping such as `SHLVL` and `PWD`, the user bus variables and `DURABLE_JOBS_*`.
- A command notifier is judged by its exit status within `--timeout`; a child it starts in the background keeps running and is not waited for. One that is still running at the timeout is killed with its process group; a child that left the group with `setsid` survives that kill.
- `djobs stop` records `stopped` first and then stops the unit; if `systemctl stop` fails the job reads `stopped` while the unit may still run (the command exits non-zero and says so).
- The two-check tests in the contract and real-systemd suites start both `check` processes without a start barrier: without the `flock` a double wake there is likely, not certain; the unit tests that hold the lock are the deterministic ones, and one of them now holds it from another process.
- The integration tests and the matrix ran on one host (environment E1 in docs/RESULTS.md: Ubuntu 24.04, systemd version 255), each scenario once. In the matrix the jobs, the notifier processes and their timeouts are real; the retry schedule ran on a fake clock, not in real time.
- The webhook notifier was tested only against a local HTTP server on the loopback address; https and proxies were not tested; a redirect is not followed and counts as failed (only a status in the two hundreds is accepted). A receiver should deduplicate on the `Idempotency-Key` header.
- The timer unit in examples/systemd/ was not installed or run; the CI workflow has not run on a GitHub runner from this repo yet.
- State is never cleaned up: one small directory per job stays under the state dir until you remove it. `flock` is local: one state dir per host, not on a network file system.

## Run it
From a fresh clone, on a host with a systemd user manager:
```
pip install -e . && djobs start --name demo --max-runtime 60 -- sh -c 'exit 3'
sleep 2 && djobs check --notifier "file:$PWD/events.jsonl" && djobs status && cat events.jsonl
```
For an agent, run `djobs check` from the timer in examples/systemd/ and point `--notifier` at the
command that wakes it (examples/notify-append.sh shows the protocol). `pytest` runs the tests
offline; the integration tests run only where a user manager answers.

## Stack
- Python standard library only at runtime (subprocess, fcntl, json, http.client)
- systemd user manager - `systemd-run --user` and `systemctl --user`
- pytest, pytest-socket, hypothesis, ruff - dev only (tests offline by force, property tests, lint and format)

## How this was built
Designed and reviewed by Yaroslav Kostyk; code written with Claude Code agents under review (see commit trailers).

## License
MIT
