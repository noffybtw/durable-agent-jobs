# Results
Every number in README.md comes from a row below. Raw output of each run is in results/<run-id>/.

| ID | Metric | Value | Unit | Command | Date (UTC) | Environment | Commit | Raw |
|----|--------|-------|------|---------|------------|-------------|--------|-----|

## Environments
E1: Linux x86_64, 6 vCPU, 11 GB RAM, Ubuntu 24.04, systemd 255 (255.4-1ubuntu8.18) user manager, Python 3.12.3, deps from requirements.lock; tests run as an unprivileged user with its own lingering user manager; no LLM call, no network
E2: same host as E1, the user bus address pointed at a path where no manager listens (what a runner without a user session gives)

## Live-call budget
Cap for this repo: 0 calls. Used: 0 (run ids: none). Provider: none - this repo makes no LLM call.
Calls that failed or were retried count toward the cap.
