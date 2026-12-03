from pathlib import Path

import pytest

from agentic.composition import backfill_cache_root
from agentic.shared.configuration import (
    ARM_SWITCHES,
    EXPERIMENT_KEYS,
    Configuration,
    MissingProductDir,
    arm_input,
    experiment_snapshot,
    state_file_for,
)

PRODUCT = {"product_dir": "/tmp/p"}


def test_state_file_for_names_the_tasks_own_store():
    assert state_file_for("GH-1") == Path(".agentic/state/GH-1.sqlite")


@pytest.mark.parametrize("bad_id", ["", "a/b", "a\\b", "..", "x/../y"])
def test_state_file_for_rejects_an_id_that_could_escape_state_dir(bad_id):
    with pytest.raises(ValueError):
        state_file_for(bad_id)


def test_max_concurrent_runs_defaults_to_one():
    # The human's own call (GH-137): one run at a time, because two in parallel hit
    # the account's own 429 and clashed merging.
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.max_concurrent_runs == 1
    raised = Configuration.from_sources(PRODUCT, {"AGENTIC_MAX_CONCURRENT_RUNS": "3"})
    assert raised.max_concurrent_runs == 3
    with pytest.raises(ValueError):
        Configuration(product_dir=Path("/tmp/p"), max_concurrent_runs=0)


def test_no_board_project_means_no_board():
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.board_project is None
    assert cfg.board_owner_and_number is None


def test_board_project_reads_owner_and_number_from_the_environment():
    cfg = Configuration.from_sources(PRODUCT, {"AGENTIC_BOARD_PROJECT": "GonzaloZevallos/3"})
    assert cfg.board_owner_and_number == ("GonzaloZevallos", 3)


@pytest.mark.parametrize("bad", ["3", "owner/", "/3", "owner/0", "owner/x", "a/b/3", "o wner/3"])
def test_board_project_rejects_anything_but_owner_slash_number(bad):
    with pytest.raises(ValueError, match="board_project"):
        Configuration.from_sources(PRODUCT, {"AGENTIC_BOARD_PROJECT": bad})


def test_owner_login_is_empty_by_default_and_reads_the_environment():
    # Empty means "no owner configured": nothing is written on anyone's word (GH-431).
    assert Configuration.from_sources(PRODUCT, {}).owner_login == ""
    cfg = Configuration.from_sources(PRODUCT, {"AGENTIC_OWNER_LOGIN": "GonzaloZevallos"})
    assert cfg.owner_login == "GonzaloZevallos"


def test_spend_pacing_is_off_by_default_and_the_pace_defaults_to_35():
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.spend_pacing is False
    assert cfg.spend_pace_usd_per_h == 35.0
    assert cfg.max_concurrent_runs == 1


def test_spend_pacing_and_pace_read_their_environment_overrides():
    cfg = Configuration.from_sources(
        PRODUCT,
        {"AGENTIC_SPEND_PACING": "true", "AGENTIC_SPEND_PACE_USD_PER_H": "42.5"},
    )
    assert cfg.spend_pacing is True
    assert cfg.spend_pace_usd_per_h == 42.5


@pytest.mark.parametrize("bad", ["0", "-5"])
def test_spend_pace_usd_per_h_must_be_positive(bad):
    with pytest.raises(ValueError):
        Configuration.from_sources(PRODUCT, {"AGENTIC_SPEND_PACE_USD_PER_H": bad})
    with pytest.raises(ValueError):
        Configuration(product_dir=Path("/tmp/p"), spend_pace_usd_per_h=float(bad))


def test_run_registry_dir_defaults_under_xdg_state_home(monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", "/tmp/state")
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.run_registry_dir == Path("/tmp/state/agentic/runs")


def test_run_registry_dir_falls_back_to_the_home_dot_local_state(monkeypatch):
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: Path("/home/t"))
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.run_registry_dir == Path("/home/t/.local/state/agentic/runs")


def test_scratch_dir_defaults_under_xdg_cache_home(monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", "/tmp/cache")
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.scratch_dir == Path("/tmp/cache/agentic/scratch")
    assert Configuration(product_dir=Path("/tmp/p")).scratch_dir == cfg.scratch_dir


def test_scratch_dir_falls_back_to_the_home_dot_cache(monkeypatch):
    monkeypatch.delenv("XDG_CACHE_HOME")
    monkeypatch.setattr(Path, "home", lambda: Path("/home/t"))
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.scratch_dir == Path("/home/t/.cache/agentic/scratch")


def test_github_cache_dir_defaults_under_xdg_cache_home(monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", "/tmp/cache")
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.github_cache_dir == Path("/tmp/cache/agentic/github")
    assert Configuration(product_dir=Path("/tmp/p")).github_cache_dir == cfg.github_cache_dir


@pytest.mark.parametrize("unset", [True, False])
def test_github_cache_dir_falls_back_to_the_home_dot_cache(monkeypatch, unset):
    if unset:
        monkeypatch.delenv("XDG_CACHE_HOME")
    else:
        monkeypatch.setenv("XDG_CACHE_HOME", "")
    monkeypatch.setattr(Path, "home", lambda: Path("/home/t"))
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.github_cache_dir == Path("/home/t/.cache/agentic/github")


def test_quarantine_dir_defaults_under_xdg_data_home_read_when_the_configuration_is_built(
    monkeypatch,
):
    monkeypatch.setenv("XDG_DATA_HOME", "/tmp/data")
    assert Configuration(product_dir=Path("/tmp/p")).quarantine_dir == Path(
        "/tmp/data/agentic/quarantine"
    )
    monkeypatch.setenv("XDG_DATA_HOME", "/tmp/other")
    assert Configuration.from_sources(PRODUCT, {}).quarantine_dir == Path(
        "/tmp/other/agentic/quarantine"
    )


@pytest.mark.parametrize("value", [None, ""])
def test_quarantine_dir_falls_back_to_the_home_local_share(monkeypatch, tmp_path, value):
    if value is None:
        monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    else:
        monkeypatch.setenv("XDG_DATA_HOME", value)
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg = Configuration(product_dir=Path("/tmp/p"))
    assert cfg.quarantine_dir == tmp_path / ".local" / "share" / "agentic" / "quarantine"


def test_github_dir_is_the_same_for_two_configurations_of_one_environment(monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", "/tmp/cache")
    first = Configuration.from_sources(PRODUCT, {})
    second = Configuration(product_dir=Path("/tmp/p"))
    assert first.github_dir == second.github_dir == Path("/tmp/cache/agentic/github")


def test_github_dir_shares_its_root_with_the_backfill_cache(monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", "/tmp/cache")
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.github_dir.parent.parent == backfill_cache_root().parent.parent


def test_an_empty_xdg_cache_home_puts_every_cache_under_home_dot_cache(monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", "")
    monkeypatch.setattr(Path, "home", lambda: Path("/home/t"))
    cfg = Configuration.from_sources(PRODUCT, {})
    root = Path("/home/t/.cache/agentic")
    assert cfg.scratch_dir == root / "scratch"
    assert cfg.github_dir == root / "github"
    assert backfill_cache_root() == root / "scores-reads"


def test_scratch_dir_is_overridable_by_the_environment():
    cfg = Configuration.from_sources(PRODUCT, {"AGENTIC_SCRATCH_DIR": "/var/scratch"})
    assert cfg.scratch_dir == Path("/var/scratch")


def test_run_registry_dir_is_overridable_so_tests_never_touch_the_real_one():
    # `tests/conftest.py` of a future subtask redirects every test through this same
    # env override (invariant: no test writes to the real run registry).
    cfg = Configuration.from_sources(PRODUCT, {"AGENTIC_RUN_REGISTRY_DIR": "/tmp/fake-runs"})
    assert cfg.run_registry_dir == Path("/tmp/fake-runs")


def test_defaults():
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.max_changes_requested_per_pair == 2
    assert cfg.role_retries == 1
    assert cfg.evaluation_window == 10
    assert cfg.agentic_dir == Path("/tmp/p/.agentic")


def test_stall_timeout_defaults_to_thirty_minutes_and_reads_its_environment():
    assert Configuration.from_sources(PRODUCT, {}).stall_timeout_s == 1800
    env = {"AGENTIC_STALL_TIMEOUT_S": "900"}
    assert Configuration.from_sources(PRODUCT, env).stall_timeout_s == 900


@pytest.mark.parametrize("bad", ["599", "0", "-1"])
def test_stall_timeout_below_the_floor_is_rejected_on_load(bad):
    with pytest.raises(ValueError, match="stall_timeout_s"):
        Configuration.from_sources(PRODUCT, {"AGENTIC_STALL_TIMEOUT_S": bad})


def test_stall_timeout_at_the_floor_is_accepted():
    cfg = Configuration.from_sources(PRODUCT, {"AGENTIC_STALL_TIMEOUT_S": "600"})
    assert cfg.stall_timeout_s == 600


def test_product_dir_is_required():
    # The system never writes inside its own repo (ADR-0002): no silent default.
    with pytest.raises(MissingProductDir, match="AGENTIC_PRODUCT_DIR"):
        Configuration.from_sources(None, {})


def test_product_dir_from_env():
    cfg = Configuration.from_sources(None, {"AGENTIC_PRODUCT_DIR": "/tmp/env"})
    assert cfg.product_dir == Path("/tmp/env")


def test_overrides_beat_default():
    cfg = Configuration.from_sources({"max_changes_requested_per_pair": 5, **PRODUCT}, {})
    assert cfg.max_changes_requested_per_pair == 5
    assert cfg.product_dir == Path("/tmp/p")


def test_env_beats_overrides():
    env = {
        "AGENTIC_MAX_CHANGES_REQUESTED_PER_PAIR": "3",
        "AGENTIC_MODEL_OVERRIDES": '{"pm": "claude-fable-5-1"}',
    }
    cfg = Configuration.from_sources({"max_changes_requested_per_pair": 5, **PRODUCT}, env)
    assert cfg.max_changes_requested_per_pair == 3
    assert cfg.model_overrides == {"pm": "claude-fable-5-1"}


def test_model_for_kind_and_override():
    cfg = Configuration(model_overrides={"pm": "custom"}, product_dir=Path("/tmp/p"))
    assert cfg.model_for("pjm", "actor") == cfg.actor_model
    assert cfg.model_for("product_analyst", "verifier") == cfg.verifier_model
    assert cfg.model_for("pm", "verifier") == "custom"


def test_empty_env_is_unset():
    # `AGENTIC_PRODUCT_DIR=` must not silently become Path(".") (ADR-0002).
    with pytest.raises(MissingProductDir):
        Configuration.from_sources(None, {"AGENTIC_PRODUCT_DIR": ""})


def test_counters_have_lower_bounds():
    with pytest.raises(ValueError):
        Configuration(product_dir=Path("/tmp/p"), role_retries=-1)
    with pytest.raises(ValueError):
        Configuration(product_dir=Path("/tmp/p"), evaluation_window=0)


def test_the_money_cap_and_the_interview_rounds_have_defaults():
    # One cap for every role, not only the one that executes: a review with sub-agents
    # spends dollars without executing anything (ADR-0004, second addendum).
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.max_budget_usd == 10.0
    assert cfg.interview_max_rounds == 4
    lower = Configuration.from_sources(PRODUCT, {"AGENTIC_MAX_BUDGET_USD": "4"})
    assert lower.max_budget_usd == 4.0


def test_the_task_cap_is_one_flat_ceiling_with_no_formula_fields():
    # One flat ceiling instead of a formula over the plan (ADR-0004, 2026-10-05
    # addendum); the human's own cap for a resumed run is unset unless given.
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.task_max_budget_usd == 250.0 and cfg.task_budget_usd is None
    assert "task_budget_base_usd" not in Configuration.model_fields
    assert "task_budget_per_subtask_usd" not in Configuration.model_fields
    env = {"AGENTIC_TASK_MAX_BUDGET_USD": "50", "AGENTIC_TASK_BUDGET_USD": "180.5"}
    lower = Configuration.from_sources(PRODUCT, env)
    assert lower.task_max_budget_usd == 50.0 and lower.task_budget_usd == 180.5
    with pytest.raises(ValueError):
        Configuration(product_dir=Path("/tmp/p"), task_max_budget_usd=0)
    with pytest.raises(ValueError):
        Configuration(product_dir=Path("/tmp/p"), task_budget_usd=0)


def test_the_old_formula_env_names_are_ignored_not_rejected():
    env = {
        "AGENTIC_PRODUCT_DIR": "/tmp/p",
        "AGENTIC_TASK_BUDGET_BASE_USD": "30",
        "AGENTIC_TASK_BUDGET_PER_SUBTASK_USD": "15",
    }
    cfg = Configuration.from_sources({}, env)
    assert cfg.task_max_budget_usd == 250.0


def test_role_env_carries_the_git_identity_and_the_subagent_model():
    # What every role's process gets on top of the inherited environment: the git
    # identity and the model the Agent tool hands to sub-agents (ADR-0013, addendum),
    # forced over the model an agent type or a call names (issue #19).
    cfg = Configuration.from_sources(PRODUCT, {})
    subagent_model = Configuration.model_fields["subagent_model"].default
    assert cfg.subagent_model == subagent_model
    assert cfg.role_env == {
        **cfg.git_identity,
        "CLAUDE_CODE_SUBAGENT_MODEL": subagent_model,
        "CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1",
    }
    custom = Configuration.from_sources(PRODUCT, {"AGENTIC_SUBAGENT_MODEL": "haiku"})
    assert custom.role_env["CLAUDE_CODE_SUBAGENT_MODEL"] == "haiku"


def test_git_identity_is_the_environment_every_git_honours():
    # One helper for the git adapter and for the roles that execute: the four
    # variables win over any `user.*` in the product's config.
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.git_identity == {
        "GIT_AUTHOR_NAME": "agentic-system",
        "GIT_AUTHOR_EMAIL": "agentic-system@users.noreply.github.com",
        "GIT_COMMITTER_NAME": "agentic-system",
        "GIT_COMMITTER_EMAIL": "agentic-system@users.noreply.github.com",
    }
    custom = Configuration(
        product_dir=Path("/tmp/p"), git_author_name="bot", git_author_email="b@x"
    )
    assert custom.git_identity["GIT_COMMITTER_NAME"] == "bot"
    assert custom.git_identity["GIT_AUTHOR_EMAIL"] == "b@x"


def test_review_mode_and_skip_ephemeral_default_to_todays_path():
    # Both defaults reproduce today's path (issue #28): no other module reads either
    # field in this subtask, only that the switch itself is off by default.
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.review_mode == "full"
    assert cfg.skip_ephemeral is False


def test_review_mode_and_skip_ephemeral_read_from_env():
    env = {"AGENTIC_REVIEW_MODE": "light", "AGENTIC_SKIP_EPHEMERAL": "1"}
    cfg = Configuration.from_sources(PRODUCT, env)
    assert cfg.review_mode == "light"
    assert cfg.skip_ephemeral is True


def test_review_mode_rejects_a_value_outside_the_closed_set():
    # The Literal is the guard: an operator's typo must fail loudly, not run some
    # silent third arm nobody built.
    with pytest.raises(ValueError):
        Configuration.from_sources(PRODUCT, {"AGENTIC_REVIEW_MODE": "medium"})


def test_experiment_snapshot_is_empty_on_the_default_path():
    # Omit-at-default (Tech Lead plan): with both switches at their default, the
    # helper the other two arms call returns nothing to write.
    cfg = Configuration.from_sources(PRODUCT, {})
    assert experiment_snapshot(cfg, "claude-opus-5") == {}


def test_experiment_snapshot_carries_all_its_keys_verbatim_and_in_order():
    cfg = Configuration.from_sources(PRODUCT, {"AGENTIC_REVIEW_MODE": "light"})
    snapshot = experiment_snapshot(cfg, "claude-sonnet-5")
    assert list(snapshot) == ["review_mode", "skip_ephemeral", "plan_review", "reviewer_model"]
    assert snapshot == {
        "review_mode": "light",
        "skip_ephemeral": "False",
        "plan_review": "interview",
        "reviewer_model": "claude-sonnet-5",
    }


def test_experiment_snapshot_is_non_empty_when_only_skip_ephemeral_moves():
    # `reviewer_model` travels even though only the other switch moved: the resolved
    # model is recorded, not only the two switch keys (Tech Lead plan invariant).
    cfg = Configuration.from_sources(PRODUCT, {"AGENTIC_SKIP_EPHEMERAL": "1"})
    snapshot = experiment_snapshot(cfg, "claude-opus-5")
    assert snapshot == {
        "review_mode": "full",
        "skip_ephemeral": "True",
        "plan_review": "interview",
        "reviewer_model": "claude-opus-5",
    }


def test_the_switches_have_one_source():
    # `ARM_SWITCHES` is the single source: `EXPERIMENT_KEYS` is derived from it and adds
    # only the free-text `reviewer_model` (GH-470).
    assert ARM_SWITCHES == ("review_mode", "skip_ephemeral", "plan_review", "plan_shape")
    # The older keys keep their positions: `plan_shape` is the last, after
    # `reviewer_model`, the order `experiment_snapshot` writes.
    assert EXPERIMENT_KEYS == (
        "review_mode",
        "skip_ephemeral",
        "plan_review",
        "reviewer_model",
        "plan_shape",
    )
    assert set(EXPERIMENT_KEYS) == {*ARM_SWITCHES, "reviewer_model"}


def test_experiment_snapshot_carries_plan_shape_only_when_it_is_not_free():
    single = Configuration(product_dir="/tmp/p", plan_shape="single")
    snapshot = experiment_snapshot(single, "m")
    assert snapshot == {
        "review_mode": "full",
        "skip_ephemeral": "False",
        "plan_review": "interview",
        "reviewer_model": "m",
        "plan_shape": "single",
    }
    assert list(snapshot) == list(EXPERIMENT_KEYS)
    assert experiment_snapshot(Configuration(product_dir="/tmp/p", plan_shape="free"), "m") == {}
    light = experiment_snapshot(Configuration(product_dir="/tmp/p", review_mode="light"), "m")
    assert "plan_shape" not in light


def test_plan_review_defaults_to_the_interview_and_the_threshold_to_the_p75():
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.plan_review == "interview"
    assert cfg.plan_interview_min_usd == 55.0
    assert experiment_snapshot(cfg, "claude-opus-5") == {}


def test_plan_review_critic_snapshots_all_four_keys_in_order():
    cfg = Configuration.from_sources(PRODUCT, {"AGENTIC_PLAN_REVIEW": "critic"})
    snapshot = experiment_snapshot(cfg, "m")
    assert list(snapshot) == ["review_mode", "skip_ephemeral", "plan_review", "reviewer_model"]
    assert snapshot == {
        "review_mode": "full",
        "skip_ephemeral": "False",
        "plan_review": "critic",
        "reviewer_model": "m",
    }


def test_plan_review_rejects_a_value_outside_the_closed_set():
    with pytest.raises(ValueError):
        Configuration.from_sources(PRODUCT, {"AGENTIC_PLAN_REVIEW": "both"})


def test_the_threshold_must_be_positive():
    with pytest.raises(ValueError):
        Configuration.from_sources(PRODUCT, {"AGENTIC_PLAN_INTERVIEW_MIN_USD": "0"})


def test_critic_with_skip_ephemeral_is_refused():
    # The critic reviews a cold draft the interview arm would otherwise question; the
    # skip-ephemeral arm already is a cold plan, so the two cannot be combined.
    with pytest.raises(ValueError, match="skip_ephemeral"):
        Configuration(product_dir="/tmp/p", plan_review="critic", skip_ephemeral=True)


def test_arm_input_maps_every_switch_to_its_string():
    default = Configuration(product_dir="/tmp/p")
    assert arm_input(default) == {
        "review_mode": "full",
        "skip_ephemeral": "False",
        "plan_review": "interview",
        "plan_shape": "free",
    }
    critic = Configuration(
        product_dir="/tmp/p", review_mode="light", plan_review="critic", plan_shape="single"
    )
    assert list(arm_input(critic)) == list(ARM_SWITCHES)
    assert arm_input(critic)["plan_review"] == "critic"
    assert arm_input(critic)["plan_shape"] == "single"


@pytest.mark.parametrize("review_mode", ["full", "light"])
@pytest.mark.parametrize("skip_ephemeral", [False, True])
def test_experiment_snapshot_matches_the_literal_it_wrote_before_the_single_source(
    review_mode, skip_ephemeral
):
    cfg = Configuration(
        product_dir="/tmp/p", review_mode=review_mode, skip_ephemeral=skip_ephemeral
    )
    expected = (
        {}
        if (review_mode, skip_ephemeral) == ("full", False)
        else {
            "review_mode": review_mode,
            "skip_ephemeral": str(skip_ephemeral),
            "plan_review": "interview",
            "reviewer_model": "m",
        }
    )
    assert experiment_snapshot(cfg, "m") == expected


def test_decided_cap_is_on_by_default_and_is_not_an_arm():
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.decided_cap is True
    off = Configuration.from_sources(PRODUCT, {"AGENTIC_DECIDED_CAP": "0"})
    assert off.decided_cap is False
    # A switch for the human's counterfactual, never a label: the snapshot is blind to it.
    assert experiment_snapshot(off, "claude-sonnet-5") == {}


def test_the_perf_settings_default_and_read_their_environment():
    cfg = Configuration.from_sources(PRODUCT, {})
    assert (cfg.perf_timeout_s, cfg.perf_node_timeout_s) == (1800, 3600)
    assert (cfg.perf_lock_wait_s, cfg.perf_spread_max) == (1800, 0.25)
    env = {"AGENTIC_PERF_TIMEOUT_S": "30", "AGENTIC_PERF_SPREAD_MAX": "0.1"}
    cfg = Configuration.from_sources(PRODUCT, env)
    assert (cfg.perf_timeout_s, cfg.perf_spread_max) == (30, 0.1)


@pytest.mark.parametrize("name", ["perf_timeout_s", "perf_node_timeout_s", "perf_spread_max"])
@pytest.mark.parametrize("bad", [0, -1])
def test_the_perf_limits_must_be_positive(name, bad):
    with pytest.raises(ValueError):
        Configuration(product_dir=Path("/tmp/p"), **{name: bad})


def test_perf_lock_wait_may_be_zero_but_not_negative():
    assert Configuration(product_dir=Path("/tmp/p"), perf_lock_wait_s=0).perf_lock_wait_s == 0
    with pytest.raises(ValueError):
        Configuration(product_dir=Path("/tmp/p"), perf_lock_wait_s=-1)


def test_perf_lock_path_defaults_under_xdg_state_home_outside_every_product(monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", "/tmp/state")
    assert Configuration.from_sources(PRODUCT, {}).perf_lock_path == Path(
        "/tmp/state/agentic/perf.lock"
    )
    monkeypatch.delenv("XDG_STATE_HOME")
    monkeypatch.setattr(Path, "home", lambda: Path("/home/t"))
    assert Configuration.from_sources(PRODUCT, {}).perf_lock_path == Path(
        "/home/t/.local/state/agentic/perf.lock"
    )


def test_the_scratch_floor_defaults_to_2048_mb_and_reads_its_environment():
    # GH-391: the free space under which the poller starts nothing.
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.scratch_floor_mb == 2048
    assert cfg.scratch_floor_bytes == 2048 * 1024 * 1024
    raised = Configuration.from_sources(PRODUCT, {"AGENTIC_SCRATCH_FLOOR_MB": "512"})
    assert raised.scratch_floor_bytes == 512 * 1024 * 1024


@pytest.mark.parametrize("bad", ["-1", "lots"])
def test_the_scratch_floor_must_be_a_non_negative_number_of_mb(bad):
    with pytest.raises(ValueError):
        Configuration.from_sources(PRODUCT, {"AGENTIC_SCRATCH_FLOOR_MB": bad})


# --- verification_wall_max_s (ADR-0065, addendum GH-451) ----------------------------------


def test_the_verification_wall_ceiling_defaults_to_an_hour():
    cfg = Configuration.from_sources({"product_dir": "/tmp/p"}, {})
    assert cfg.verification_wall_max_s == 3600.0


def test_the_ceiling_is_set_from_the_environment():
    env = {"AGENTIC_VERIFICATION_WALL_MAX_S": "7200"}
    assert (
        Configuration.from_sources({"product_dir": "/tmp/p"}, env).verification_wall_max_s == 7200
    )


def test_a_ceiling_below_the_check_timeout_is_rejected():
    env = {"AGENTIC_CHECK_TIMEOUT_S": "900", "AGENTIC_VERIFICATION_WALL_MAX_S": "899"}
    with pytest.raises(ValueError, match="verification_wall_max_s"):
        Configuration.from_sources({"product_dir": "/tmp/p"}, env)


def test_a_ceiling_equal_to_the_check_timeout_is_accepted():
    env = {"AGENTIC_CHECK_TIMEOUT_S": "900", "AGENTIC_VERIFICATION_WALL_MAX_S": "900"}
    assert Configuration.from_sources({"product_dir": "/tmp/p"}, env).verification_wall_max_s == 900


def test_raising_the_check_timeout_past_the_default_ceiling_is_rejected():
    with pytest.raises(ValueError, match="verification_wall_max_s"):
        Configuration.from_sources({"product_dir": "/tmp/p"}, {"AGENTIC_CHECK_TIMEOUT_S": "4000"})


# --- ci_start_grace_s (GH-462) ---------------------------------------------------------


def test_the_ci_start_grace_defaults_to_three_minutes():
    cfg = Configuration.from_sources({"product_dir": "/tmp/p"}, {})
    assert cfg.ci_start_grace_s == 180.0


def test_the_ci_start_grace_is_set_from_the_environment():
    env = {"AGENTIC_CI_START_GRACE_S": "90"}
    assert Configuration.from_sources({"product_dir": "/tmp/p"}, env).ci_start_grace_s == 90


@pytest.mark.parametrize("grace", ["900", "901"])
def test_a_ci_start_grace_at_or_above_the_check_timeout_is_rejected(grace):
    env = {"AGENTIC_CHECK_TIMEOUT_S": "900", "AGENTIC_CI_START_GRACE_S": grace}
    with pytest.raises(ValueError, match="ci_start_grace_s"):
        Configuration.from_sources({"product_dir": "/tmp/p"}, env)


def test_a_ci_start_grace_just_below_the_check_timeout_is_accepted():
    env = {"AGENTIC_CHECK_TIMEOUT_S": "900", "AGENTIC_CI_START_GRACE_S": "899"}
    assert Configuration.from_sources({"product_dir": "/tmp/p"}, env).ci_start_grace_s == 899


def test_a_ci_start_grace_of_zero_is_rejected():
    with pytest.raises(ValueError, match="ci_start_grace_s"):
        Configuration.from_sources({"product_dir": "/tmp/p"}, {"AGENTIC_CI_START_GRACE_S": "0"})


def test_lowering_the_check_timeout_below_the_default_grace_is_rejected():
    with pytest.raises(ValueError, match="ci_start_grace_s"):
        Configuration.from_sources({"product_dir": "/tmp/p"}, {"AGENTIC_CHECK_TIMEOUT_S": "100"})


def test_github_budget_dir_defaults_under_xdg_cache_home(monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", "/tmp/cache")
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.github_budget_dir == Path("/tmp/cache/agentic/github/budget")


def test_github_budget_dir_falls_back_to_the_home_dot_cache_when_empty(monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", "")
    monkeypatch.setattr(Path, "home", lambda: Path("/home/t"))
    cfg = Configuration.from_sources(PRODUCT, {})
    assert cfg.github_budget_dir == Path("/home/t/.cache/agentic/github/budget")
