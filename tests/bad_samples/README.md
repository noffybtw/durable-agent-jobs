# Bad samples

Deliberately broken inputs and behaviours; each one must make a named test fail if the code accepts it.

| Sample | Must be caught by |
|---|---|
| (1) notify_accepts_then_hangs.sh: a notifier that accepts the wake, then runs past the timeout | tests/unit/test_check.py::test_bad_sample_1_accepted_but_slow_command_notifier_is_woken_once, tests/unit/test_check.py::test_bad_sample_1_accepted_but_slow_notify_is_never_repeated |
| (2) a unit killed with SIGKILL, so the wrapper never writes a result | tests/unit/test_check.py::test_bad_sample_2_vanished_unit_becomes_lost_with_one_wake, tests/contract/test_fake_systemd.py::test_bad_sample_2_sigkill_of_the_unit_is_lost_and_woken_once, tests/integration/test_real_systemd.py::test_bad_sample_2_real_sigkill_becomes_lost_with_one_wake |
| (3) two `djobs check` at once | tests/unit/test_check.py::test_bad_sample_3_check_finds_the_job_locked_and_sends_nothing, tests/contract/test_fake_systemd.py::test_bad_sample_3_two_check_processes_at_once_notify_once, tests/integration/test_real_systemd.py::test_bad_sample_3_real_two_checks_at_once_notify_once |
| a command notifier that exits 0 at once and leaves a child in the background holding its stdout (`sh -c '... sleep 3 & exit 0'`) | tests/unit/test_check.py::test_command_notifier_that_exits_0_with_a_background_child_wakes_once, tests/unit/test_notify.py::test_command_that_exits_0_is_accepted_at_once_and_its_background_child_lives |
| a job.json / result.json / notify.json with missing or wrong-typed keys or bytes that are not UTF-8 | tests/unit/test_check.py::test_wrong_shape_state_of_one_job_does_not_stop_the_others |
| result_truncated.json: a state file cut off mid-write | tests/unit/test_check.py::test_corrupt_state_of_one_job_does_not_stop_the_others |
| `FOO=1 djobs start ...` (a variable the unit would not get) | tests/contract/test_fake_systemd.py::test_env_guard_refuses_a_variable_set_for_this_call |
| readme_unmarked_metric.md | tests/unit/test_check_results.py::test_bad_sample_unmarked_metric_fails |
| readme_wrong_value.md | tests/unit/test_check_results.py::test_bad_sample_wrong_value_fails |
| readme_missing_row.md | tests/unit/test_check_results.py::test_bad_sample_number_missing_from_results_fails |
| readme_unbacked_numbers.md | tests/unit/test_check_results.py::test_bad_sample_unbacked_numbers_fail |
