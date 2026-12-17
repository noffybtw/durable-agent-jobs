# Results
Every number in README.md comes from a row below. Raw output of each run is in results/<run-id>/.

| ID | Metric | Value | Unit | Command | Date (UTC) | Environment | Commit | Raw |
|----|--------|-------|------|---------|------------|-------------|--------|-----|
| R1 | tests passed | 126 | tests | `pytest -p no:cacheprovider` | 2026-12-17 | E1 | 11d1067 | results/20261217-tests/pytest.txt |
| R2 | real systemd integration tests passed | 9 | tests | `pytest -p no:cacheprovider -m systemd` | 2026-12-17 | E1 | 11d1067 | results/20261217-tests/pytest-systemd.txt |
| R3 | reliability matrix scenarios passed | 12/12 | scenarios | `python scripts/matrix.py --out results/20261217-matrix` | 2026-12-17 | E1 | 11d1067 | results/20261217-matrix/matrix.jsonl |
| R4 | tests passed | 128 | tests | `pytest -p no:cacheprovider` | 2026-12-17 | E1 | f832e2a | results/20261217-tests-2/pytest.txt |
| R5 | real systemd integration tests passed | 9 | tests | `pytest -p no:cacheprovider -m systemd` | 2026-12-17 | E1 | f832e2a | results/20261217-tests-2/pytest-systemd.txt |
| R6 | reliability matrix scenarios passed | 12/12 | scenarios | `python scripts/matrix.py --out results/20261217-matrix-2` | 2026-12-17 | E1 | f832e2a | results/20261217-matrix-2/matrix.jsonl |
| R7 | tests passed | 158 | tests | `pytest -p no:cacheprovider` | 2026-12-17 | E1 | 2d23ba0 | results/20261217-tests-3/pytest.txt |
| R8 | real systemd integration tests passed | 9 | tests | `pytest -p no:cacheprovider -m systemd` | 2026-12-17 | E1 | 2d23ba0 | results/20261217-tests-3/pytest-systemd.txt |
| R9 | reliability matrix scenarios passed | 12/12 | scenarios | `python scripts/matrix.py --out results/20261217-matrix-3` | 2026-12-17 | E1 | 2d23ba0 | results/20261217-matrix-3/matrix.jsonl |
| R10 | tests passed | 159 | tests | `pytest -p no:cacheprovider` | 2026-12-17 | E1 | 6be915d | results/20261217-tests-4/pytest.txt |
| R11 | real systemd integration tests passed | 9 | tests | `pytest -p no:cacheprovider -m systemd` | 2026-12-17 | E1 | 6be915d | results/20261217-tests-4/pytest-systemd.txt |
| R12 | reliability matrix scenarios passed | 12/12 | scenarios | `python scripts/matrix.py --out results/20261217-matrix-4` | 2026-12-17 | E1 | 6be915d | results/20261217-matrix-4/matrix.jsonl |

## Environments
E1: Linux x86_64, 6 vCPU, 11 GB RAM, Ubuntu 24.04, systemd 255 (255.4-1ubuntu8.18) user manager, Python 3.12.3, deps from requirements.lock; tests run as an unprivileged user with its own lingering user manager; no LLM call, no network

## Live-call budget
Cap for this repo: 0 calls. Used: 0 (run ids: none). Provider: none - this repo makes no LLM call.
Calls that failed or were retried count toward the cap.
