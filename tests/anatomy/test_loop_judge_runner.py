"""Anatomy gate — the judge runner may not report a false green.

Contract: ``ssot/doctrine/loop-contract.md`` §2. This pins the PROPERTIES
of ``files/anatomy/bone/judges.py``:

  1. a FAILING judge produces a FAILING verdict;
  2. an ABSENT judge produces a NON-PASSING verdict — in every flavour of
     absence measured in the contract's §0, not just the convenient one;
  3. two runs of the same gate set against the same tree agree.

WHY THIS FILE EXISTS AT ALL, stated plainly: three of the five judges in
``state/judge-sets.yml`` return exit 0 when they did no work. That is the same
defect as ``docs/hidden_fees/08-empty-stack-reads-as-success.md`` — sitting
inside the judges the loop depends on. The runner is the layer that has to
refuse to launder those zeros into a PASS, so the absence cases below are the
spine of this file and not its edge cases.

WHAT THIS FILE CAN AND CANNOT DO, so nobody mistakes it for proof the loop
works:

  CAN: prove the runner's decision logic — that absence, crashes, unparseable
  reports, held locks, missing sandboxes and shrunken scope all resolve to
  INDETERMINATE; that a FAIL survives; that the verdict is reproducible; that
  no caller can inject a result. It does this with a spawn double that replaces
  THE PROCESS (an exit code and some bytes), never THE JUDGMENT — the adapters
  under test still compute every verdict. One test runs a REAL judge twice.

  CANNOT: prove the five judges are correct oracles, or that a green `fast` set
  means the tree is good. A judge that is wrong-but-consistent is invisible here
  and the contract says so (§9.9). Runtime truth stays with the judges
  themselves.

CI-safe: no network, no daemon, no Docker. The one real subprocess is
``tools/genome-codegen.py --check``, which is pure repo I/O.
"""

from __future__ import annotations

import importlib.util
import shutil
import os
import pathlib
import sys

import pytest
import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
JUDGES_PY = REPO / "files" / "anatomy" / "bone" / "judges.py"
REGISTRY_YML = REPO / "state" / "judge-sets.yml"


def _load_judges():
    """Import judges.py by path — Bone's modules are flat, not a package."""
    spec = importlib.util.spec_from_file_location("nos_loop_judges", JUDGES_PY)
    assert spec and spec.loader, f"cannot load {JUDGES_PY}"
    module = importlib.util.module_from_spec(spec)
    sys.modules["nos_loop_judges"] = module
    spec.loader.exec_module(module)
    return module


J = _load_judges()


# ── helpers ────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True, scope="module")
def _judge_executables_exist():
    """Every judge's argv[0] resolvable, so these tests measure the RUNNER.

    MEASURED 2026-08-11: six tests in this file failed on CI with

        ansible-lint: executable 'ansible-lint' not found on PATH — not run

    and passed on the operator's Mac, where it happens to be installed. The
    runner was right — `_executable_present` refuses to report PASS or FAIL for
    a judge that cannot be spawned, and INDETERMINATE is the honest answer. The
    tests were wrong: they carefully replace `spawn` (the process) and `probe`
    (the requirements) and then let the EXECUTABLE be whatever the host has, so
    what they actually asserted was "ansible-lint is installed here".

    A stub on PATH closes that. It is never executed — `spawn` is a double in
    every one of these tests — it exists only to be resolved, which is the one
    thing the runner asks of it. The registry declares exactly two argv[0]s
    (`ansible-lint`, `python3`); python3 is running this file, so one stub is
    the whole fix.

    NOT a skip. Skipping would have made six real assertions vanish on the only
    machine that gates merges, which is the calm-by-absence shape this suite
    exists to refuse.
    """
    import tempfile

    tmp = tempfile.mkdtemp(prefix="nos-judge-stubs-")
    stub = pathlib.Path(tmp) / "ansible-lint"
    stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    stub.chmod(0o755)

    previous = os.environ.get("PATH", "")
    os.environ["PATH"] = f"{tmp}{os.pathsep}{previous}"
    try:
        yield tmp
    finally:
        os.environ["PATH"] = previous
        shutil.rmtree(tmp, ignore_errors=True)



def _registry():
    return J.load_registry(REPO)


def _spec(name: str):
    return _registry().judges[name]


def _one_judge_registry(name: str, gate_set: str = "solo"):
    """A registry holding ONE real judge spec, so a test can run it alone."""
    reg = _registry()
    return J.Registry(
        judges={name: reg.judges[name]},
        gate_sets={gate_set: J.GateSetSpec(name=gate_set, judges=(name,))},
    )


def _fake_spawn(**by_judge):
    """A spawn double. It replaces THE PROCESS, not THE JUDGMENT.

    It returns exactly what a real subprocess returns — an exit code and some
    bytes. It cannot return a Result; the adapters compute that. Mapping is by
    the script/executable name found in argv.
    """

    def spawn(argv, cwd, timeout_s):
        key = _argv_key(argv)
        if key not in by_judge:
            raise AssertionError(f"unexpected judge spawned: {argv}")
        return by_judge[key]

    return spawn


def _argv_key(argv) -> str:
    """Map an argv to the judge's short name.

    ``-m pytest`` is handled explicitly. An earlier draft did not, so
    ``["python3","-m","pytest",...]`` keyed as "python3", missed the double's
    table, and the double raised — which the runner correctly turned into a
    CRASHED/INDETERMINATE run. Two pytest tests then passed while asserting
    "not PASS" without ever exercising the adapter they were written for. The
    retro-verification harness is what surfaced it: their defect was
    reintroduced and they stayed green.
    """
    argv = list(argv)
    if "-m" in argv:
        i = argv.index("-m")
        if i + 1 < len(argv):
            return argv[i + 1]
    for arg in argv:
        if arg.endswith(".py"):
            return pathlib.Path(arg).stem
    return pathlib.Path(argv[0]).name


# Realistic process outputs, copied from MEASURED runs (contract §0 + the
# build-time re-measurement). Using the real text matters: a parser tuned to
# invented output is a parser nobody has tested.
GREEN_ANSIBLE_LINT = J.Completed(
    exit_code=0,
    stdout="",
    # NOTE: this line really is on STDERR. A stdout-only parser reads no work
    # count and turns every green ansible-lint run INDETERMINATE.
    stderr=(
        "Passed: 0 failure(s), 0 warning(s) in 1475 files processed "
        "of 3147 encountered. Last profile that met the validation criteria "
        "was 'production'."
    ),
)
GREEN_GENOME = J.Completed(exit_code=0, stdout="genome artifacts current (2 checked)\n")
STALE_GENOME = J.Completed(
    exit_code=1,
    stdout="STALE generated artifacts: files/anatomy/module_utils/nos_entity.py\n",
)


def _green_fast():
    return _fake_spawn(**{"ansible-lint": GREEN_ANSIBLE_LINT, "genome-codegen": GREEN_GENOME})


def _always_true(_requirement: str) -> bool:
    return True


# ── 0. Guard the guard ─────────────────────────────────────────────────────


def test_the_registry_actually_loads_and_is_not_empty():
    """A registry that silently yields nothing passes every case below."""
    reg = _registry()
    assert len(reg.judges) >= 5, f"only {len(reg.judges)} judges — registry drift?"
    assert {"fast", "repo", "live", "full"} <= set(reg.gate_sets)


def test_a_green_fast_set_really_does_pass():
    """The counterweight to every fail-closed test here.

    Without this, a runner hard-wired to return INDETERMINATE would satisfy the
    entire rest of the file. A gate that can only ever go red is not measuring
    anything.
    """
    verdict = J.run_gate_set(
        "fast", registry=_registry(), repo_root=REPO, spawn=_green_fast(), probe=_always_true
    )
    assert verdict.result is J.Result.PASS, verdict.reason
    assert verdict.passed is True
    assert not verdict.blocks_acceptance
    assert [r.work for r in verdict.runs] == [1475, 2]


# ── 1. A FAILING judge produces a FAILING verdict ──────────────────────────


def test_a_failing_judge_fails_the_set():
    verdict = J.run_gate_set(
        "fast",
        registry=_registry(),
        repo_root=REPO,
        spawn=_fake_spawn(**{"ansible-lint": GREEN_ANSIBLE_LINT, "genome-codegen": STALE_GENOME}),
        probe=_always_true,
    )
    assert verdict.result is J.Result.FAIL
    assert verdict.blocks_acceptance
    assert "genome-codegen" in verdict.reason


def test_ansible_lint_fails_on_exit_two_not_one():
    """MEASURED: ansible-lint's failure code is 2.

    A naive ``!= 0`` check is right by accident; a naive ``== 1`` check is
    wrong. Exit 2 must be a clean FAIL — not INDETERMINATE, which would let a
    genuinely red lint be reported as "we don't know" and stop blocking.
    """
    verdict = J.run_gate_set(
        "fast",
        registry=_one_judge_registry("ansible-lint", "fast"),
        repo_root=REPO,
        spawn=_fake_spawn(**{"ansible-lint": J.Completed(exit_code=2, stderr="Failed: 3 failure(s)")}),
        probe=_always_true,
    )
    assert verdict.result is J.Result.FAIL


def test_one_fail_beats_any_number_of_passes():
    """DECISION 2a — no majority, no weighting, no "mostly green"."""
    verdict = J.run_gate_set(
        "fast",
        registry=_registry(),
        repo_root=REPO,
        spawn=_fake_spawn(**{"ansible-lint": GREEN_ANSIBLE_LINT, "genome-codegen": STALE_GENOME}),
        probe=_always_true,
    )
    assert verdict.result is J.Result.FAIL


def test_a_fail_outranks_an_indeterminate():
    """A red judge must not be masked by a broken one — and vice versa.

    If INDETERMINATE won, a proposer could silence a real FAIL by breaking any
    other judge in the set.
    """
    verdict = J.run_gate_set(
        "fast",
        registry=_registry(),
        repo_root=REPO,
        spawn=_fake_spawn(
            **{
                "ansible-lint": J.Completed(exit_code=99, stderr="who knows"),
                "genome-codegen": STALE_GENOME,
            }
        ),
        probe=_always_true,
    )
    assert verdict.result is J.Result.FAIL


# ── 2. An ABSENT judge produces a NON-PASSING verdict ──────────────────────
#
# Every case below is a measured shape from the contract's §0. Each asserts
# `is not PASS` first (the property that matters) and then the specific value.


def test_absent_requirement_is_indeterminate_and_the_judge_never_runs():
    """DECISION 2c — a judge whose requires: are absent never runs degraded."""
    spawned: list = []

    def spy(argv, cwd, timeout_s):
        spawned.append(argv)
        return J.Completed(exit_code=0)

    verdict = J.run_gate_set(
        "live",
        registry=_registry(),
        repo_root=REPO,
        spawn=spy,
        probe=lambda _r: False,  # nothing is available
    )
    assert verdict.result is not J.Result.PASS
    assert verdict.result is J.Result.INDETERMINATE
    assert verdict.blocks_acceptance
    assert spawned == [], "a judge with absent requirements was executed anyway"
    assert all(r.status == "skipped" for r in verdict.runs)


def test_nos_smoke_zero_entries_is_not_a_pass():
    """M2, re-confirmed at build time:

        $ python3 tools/nos-smoke.py --include zzz-nonexistent-service --no-jsonl
        smoke catalog yielded zero entries (check filters / install_* flags)
        EXIT=0

    Exit 0 with no probes run is the headline false green this engine exists to
    refuse. It must never be a PASS.
    """
    verdict = J.run_gate_set(
        "live",
        registry=_one_judge_registry("nos-smoke", "live"),
        repo_root=REPO,
        spawn=_fake_spawn(
            **{
                "nos-smoke": J.Completed(
                    exit_code=0,
                    stderr="smoke catalog yielded zero entries (check filters / install_* flags)\n",
                )
            }
        ),
        probe=_always_true,
    )
    assert verdict.result is not J.Result.PASS
    assert verdict.result is J.Result.INDETERMINATE
    assert "could not be read" in verdict.reason or "min_work" in verdict.reason


@pytest.mark.parametrize("summary", ["2 skipped in 0.22s\n", "250 skipped in 4.10s\n"])
def test_pytest_all_skipped_is_not_a_pass(summary):
    """M3, re-confirmed at build time:

        $ env -u WING_API_TOKEN HOME=/tmp/emptyhome python3 -m pytest \
              tests/anatomy/test_hub_url_audit.py -q -rs
        2 skipped in 0.22s
        EXIT=0

    Skipped is not executed. A suite that ran nothing proves nothing.

    THE 250-SKIPPED CASE IS THE LOAD-BEARING ONE, and the small one alone was
    not enough. At "2 skipped" the min_work ratchet refuses the run whether or
    not skipped counts as work, so a runner that wrongly counted skips would
    still look correct. 250 is what the whole anatomy suite skipping out
    actually looks like — above min_work — so only the "skipped is not
    executed" rule itself can refuse it. Retro-verification caught this: the
    defect was reintroduced and the single-case test stayed green.
    """
    verdict = J.run_gate_set(
        "repo",
        registry=_one_judge_registry("pytest-anatomy", "repo"),
        repo_root=REPO,
        spawn=_fake_spawn(**{"pytest": J.Completed(exit_code=0, stdout=summary)}),
        probe=_always_true,
        sandbox_factory=lambda root: (root, "sha-fake", lambda: None),
    )
    assert verdict.result is not J.Result.PASS
    assert verdict.result is J.Result.INDETERMINATE
    assert verdict.runs[0].work == 0, "skipped tests were counted as executed work"


#: MEASURED on this tree: `python3 -m pytest tests/anatomy -q`, SIGINT to the
#: child 20 s in. pytest prints its interrupt banner and THEN a well-formed,
#: entirely pass-shaped summary, and exits 2.
INTERRUPTED_PYTEST = J.Completed(
    exit_code=2,
    stdout=(
        "\n!!!!!!!!!!!!!!!!!!!!!!!!!! KeyboardInterrupt !!!!!!!!!!!!!!!!!!!!!!!!!!\n"
        "/opt/homebrew/lib/python3.13/site-packages/_pytest/runner.py:341: "
        "KeyboardInterrupt\n(to show a full traceback on KeyboardInterrupt use "
        "--full-trace)\n454 passed in 19.94s\n"
    ),
)


def test_an_interrupted_pytest_is_not_a_pass():
    """A judge killed 20% of the way through read PASS.

    `_adapt_pytest_summary` never looked at `done.exit_code`; it parsed the
    summary line, saw no failures, and returned PASS. 454 of 2432 tests, exit 2,
    reported green — and the work ratchet could not catch it either, because 454
    was above the old min_work of 200. The signal decided the verdict: SIGTERM
    (no summary) was INDETERMINATE while SIGINT (a partial summary) was a pass.

    Reachable without any parent involvement: a supervisor signalling the child
    pid alone, `pytest.exit()`, or a plugin/fixture raising KeyboardInterrupt.
    """
    verdict = J.run_gate_set(
        "repo",
        registry=_one_judge_registry("pytest-anatomy", "repo"),
        repo_root=REPO,
        spawn=_fake_spawn(**{"pytest": INTERRUPTED_PYTEST}),
        probe=_always_true,
        sandbox_factory=lambda root: (root, "sha-fake", lambda: None),
    )
    assert verdict.result is not J.Result.PASS
    assert verdict.result is J.Result.INDETERMINATE
    assert "exited 2" in verdict.reason, verdict.reason

    # The adapter is where it must hold — via the registry's real spec, so this
    # is not a claim about a hand-built one.
    result, reason = J.ADAPTERS["pytest_summary"](_spec("pytest-anatomy"), INTERRUPTED_PYTEST)
    assert result is J.Result.INDETERMINATE, reason


def test_a_completed_pytest_run_still_passes():
    """The counterweight: exit 0 with a real summary is a real PASS. Without
    this, an adapter hard-wired to INDETERMINATE would satisfy the test above."""
    verdict = J.run_gate_set(
        "repo",
        registry=_one_judge_registry("pytest-anatomy", "repo"),
        repo_root=REPO,
        spawn=_fake_spawn(
            **{"pytest": J.Completed(exit_code=0, stdout=f"{MEASURED_WORK['pytest-anatomy']} passed, 66 skipped in 351.00s\n")}
        ),
        probe=_always_true,
        sandbox_factory=lambda root: (root, "sha-fake", lambda: None),
    )
    assert verdict.result is J.Result.PASS, verdict.reason
    assert verdict.runs[0].work == MEASURED_WORK["pytest-anatomy"]


def test_an_interrupted_pytest_that_did_fail_is_still_a_fail():
    """Ordering, and it is deliberate (DECISION 2b): a red is a red. Downgrading
    a real failure to INDETERMINATE because the run was cut short would hide
    it, and INDETERMINATE means "we do not know", not "we know it is broken"."""
    result, _ = J.ADAPTERS["pytest_summary"](
        _spec("pytest-anatomy"),
        J.Completed(exit_code=2, stdout="KeyboardInterrupt\n3 failed, 451 passed in 20s\n"),
    )
    assert result is J.Result.FAIL


def test_work_below_the_ratchet_is_not_a_pass():
    """min_work is a BLAST_RADIUS_CEILING-style ratchet.

    ansible-lint processes 1475 of 3147 encountered files and nothing else pins
    that ratio, so silent scope loss would read as green. A run that suddenly
    processes 12 files is not a smaller success, it is an unexplained one.
    """
    verdict = J.run_gate_set(
        "fast",
        registry=_one_judge_registry("ansible-lint", "fast"),
        repo_root=REPO,
        spawn=_fake_spawn(
            **{
                "ansible-lint": J.Completed(
                    exit_code=0,
                    stderr="Passed: 0 failure(s), 0 warning(s) in 12 files processed of 2979 encountered.",
                )
            }
        ),
        probe=_always_true,
    )
    assert verdict.result is not J.Result.PASS
    assert verdict.result is J.Result.INDETERMINATE
    assert "min_work" in verdict.reason


def test_corpus_diff_exit_zero_while_disagreeing_is_a_fail_not_a_pass():
    """MEASURED: under --no-ledger the script returns `3 if removalShaped else 0`.

    So a DISAGREE report exits 0. The exit code is not the verdict; ``.agrees``
    is. Reading the exit code here would invert the result.
    """
    verdict = J.run_gate_set(
        "live",
        registry=_one_judge_registry("cortex-corpus-diff", "live"),
        repo_root=REPO,
        spawn=_fake_spawn(
            **{
                "cortex-corpus-diff": J.Completed(
                    exit_code=0,
                    stdout='{"agrees": false, "tables": [{"name": "knowledge_objects"}]}',
                )
            }
        ),
        probe=_always_true,
    )
    assert verdict.result is not J.Result.PASS
    assert verdict.result is J.Result.FAIL


def test_corpus_diff_void_night_is_indeterminate_not_a_pass():
    """The organ-unreachable path prints NO json and still exits 0.

    Note the asymmetry it corrects: in the script itself an unreachable
    incumbent is red (exit 2) but an unreachable organ is green (`night VOID`
    → 0). An unparseable report is "we do not know", which is what that
    situation actually is.
    """
    verdict = J.run_gate_set(
        "live",
        registry=_one_judge_registry("cortex-corpus-diff", "live"),
        repo_root=REPO,
        spawn=_fake_spawn(
            **{
                "cortex-corpus-diff": J.Completed(
                    exit_code=0,
                    stdout="",
                    stderr="cortex-corpus-diff: cortex unreachable — night VOID: timeout",
                )
            }
        ),
        probe=_always_true,
    )
    assert verdict.result is not J.Result.PASS
    assert verdict.result is J.Result.INDETERMINATE


def test_an_unknown_exit_code_is_indeterminate_not_a_pass():
    """Outside pass_exit and fail_exit is unknown, and unknown is not success."""
    verdict = J.run_gate_set(
        "fast",
        registry=_one_judge_registry("ansible-lint", "fast"),
        repo_root=REPO,
        spawn=_fake_spawn(**{"ansible-lint": J.Completed(exit_code=137, stderr="Killed")}),
        probe=_always_true,
    )
    assert verdict.result is not J.Result.PASS
    assert verdict.result is J.Result.INDETERMINATE


def test_a_killed_judge_is_indeterminate_not_a_pass():
    """CONSTRAINT B — a process that never delivered an exit status.

    Being killed is an unattended loop's NORMAL failure mode, which is exactly
    why it may not resolve to the value that lets a proposal through.
    """
    verdict = J.run_gate_set(
        "fast",
        registry=_one_judge_registry("genome-codegen", "fast"),
        repo_root=REPO,
        spawn=_fake_spawn(
            **{"genome-codegen": J.Completed(exit_code=None, stdout="", timed_out=True)}
        ),
        probe=_always_true,
    )
    assert verdict.result is not J.Result.PASS
    assert verdict.result is J.Result.INDETERMINATE
    assert verdict.runs[0].status == "crashed"


def test_a_spawn_that_raises_is_indeterminate_not_a_pass():
    def exploding(argv, cwd, timeout_s):
        raise OSError("no fork for you")

    verdict = J.run_gate_set(
        "fast",
        registry=_one_judge_registry("genome-codegen", "fast"),
        repo_root=REPO,
        spawn=exploding,
        probe=_always_true,
    )
    assert verdict.result is not J.Result.PASS
    assert verdict.runs[0].status == "crashed"


def test_a_missing_executable_is_indeterminate_not_a_pass():
    """The judge binary being absent is a requirement being absent."""
    reg = _registry()
    broken = J.JudgeSpec(
        name="ghost",
        argv=("nos-judge-that-does-not-exist",),
        adapter="exit_zero",
        pass_exit=(0,),
        fail_exit=(1,),
    )
    registry = J.Registry(
        judges={"ghost": broken},
        gate_sets={"fast": J.GateSetSpec(name="fast", judges=("ghost",))},
    )
    verdict = J.run_gate_set("fast", registry=registry, repo_root=REPO, probe=_always_true)
    assert verdict.result is not J.Result.PASS
    assert verdict.result is J.Result.INDETERMINATE
    assert verdict.runs[0].status == "skipped"


def test_an_empty_gate_set_is_indeterminate_not_a_pass():
    """`all([])` is True — the hidden-fee-08 shape, in the aggregator itself.

    A gate set that ran no judges has proved nothing. This is the same bug as
    an empty Docker stack passing a health probe as `0/0 ready`, one layer up.
    """
    registry = J.Registry(
        judges={},
        gate_sets={"empty": J.GateSetSpec(name="empty", judges=())},
    )
    verdict = J.run_gate_set("empty", registry=registry, repo_root=REPO)
    assert verdict.result is not J.Result.PASS
    assert verdict.result is J.Result.INDETERMINATE


def test_a_held_exclusive_resource_is_indeterminate_not_a_pass(tmp_path):
    """The MECHANISM: a held lock never blocks, never runs, never passes.

    The committed registry declares no exclusive_resource since 2026-08-20 —
    the per-set sandbox subsumed M7's mutex, and the machine-wide lock was
    what starved these very gates when the `repo` set judged them (see
    test_the_engine_judges_its_own_gates.py). The RUNNER's held-lock behaviour
    stays pinned here against a spec that declares one explicitly: the
    assertion is unchanged, only the fixture spec stopped leaning on the
    registry.
    """
    import dataclasses

    spec = dataclasses.replace(_spec("genome-codegen"), exclusive_resource="nos_entity")
    registry = J.Registry(
        judges={"genome-codegen": spec},
        gate_sets={"fast": J.GateSetSpec(name="fast", judges=("genome-codegen",))},
    )
    (tmp_path / "nos-loop-nos_entity.lock").write_text("999999\n")
    verdict = J.run_gate_set(
        "fast",
        registry=registry,
        repo_root=REPO,
        spawn=_fake_spawn(**{"genome-codegen": GREEN_GENOME}),
        probe=_always_true,
        lock_dir=tmp_path,
    )
    assert verdict.result is not J.Result.PASS
    assert verdict.result is J.Result.INDETERMINATE


def test_an_unknown_gate_set_raises_rather_than_verdicting():
    """A typo must not be reportable as either "tree is bad" or "tree is fine"."""
    with pytest.raises(J.ConfigError):
        J.run_gate_set("no-such-set", registry=_registry(), repo_root=REPO)


# ── 3. Two runs agree (determinism) ────────────────────────────────────────


def test_two_runs_of_the_same_tree_agree():
    """Same tree, same inputs → identical digest, twice."""
    kwargs = dict(registry=_registry(), repo_root=REPO, probe=_always_true)
    first = J.run_gate_set("fast", spawn=_green_fast(), **kwargs)
    second = J.run_gate_set("fast", spawn=_green_fast(), **kwargs)
    assert first.result is second.result
    assert first.digest() == second.digest()


def test_a_real_judge_run_twice_agrees():
    """The same property with a REAL subprocess, not a double.

    ``tools/genome-codegen.py --check`` is pure repo I/O and ~2 s. If the digest
    moved between two runs against an unchanged tree, every verdict this engine
    produces would be unreplayable — and §11 makes replay the actual guarantee.
    """
    registry = _one_judge_registry("genome-codegen", "fast")
    first = J.run_gate_set("fast", registry=registry, repo_root=REPO, probe=_always_true)
    second = J.run_gate_set("fast", registry=registry, repo_root=REPO, probe=_always_true)
    assert first.runs[0].status == "exited", first.runs[0].reason
    assert first.result is second.result
    assert first.digest() == second.digest()


def test_the_digest_ignores_wall_clock_but_not_evidence():
    """A digest stable because it hashes nothing would pass the test above.

    Times and sandbox paths are excluded (they vary and are not evidence);
    exit codes, work counts and stdout hashes are included.
    """
    identity = J.run_gate_set(
        "fast", registry=_registry(), repo_root=REPO, spawn=_green_fast(), probe=_always_true
    ).identity()
    blob = str(identity)
    assert "started_at" not in blob and "sandbox_path" not in blob
    assert "1475" in blob and "stdout_sha" in blob


def test_a_different_outcome_changes_the_digest():
    kwargs = dict(registry=_registry(), repo_root=REPO, probe=_always_true)
    green = J.run_gate_set("fast", spawn=_green_fast(), **kwargs)
    red = J.run_gate_set(
        "fast",
        spawn=_fake_spawn(**{"ansible-lint": GREEN_ANSIBLE_LINT, "genome-codegen": STALE_GENOME}),
        **kwargs,
    )
    assert green.digest() != red.digest()


# ── 4. CONSTRAINT A — the proposer can never supply a verdict ──────────────


def test_no_seam_can_supply_a_result():
    """The public API takes a gate set NAME and nothing that means "pass".

    The spawn seam replaces the process (an exit code and bytes); the adapters
    remain the only constructors of a Result. If a caller could hand in a
    result, the verdict would stop being a reward signal and start being an
    output of the thing being rewarded.
    """
    import inspect

    params = set(inspect.signature(J.run_gate_set).parameters)
    forbidden = {"result", "verdict", "outcome", "passed", "status", "force"}
    assert not (params & forbidden), f"run_gate_set accepts a verdict-shaped input: {params}"

    src = JUDGES_PY.read_text(encoding="utf-8")
    # A Result is constructed only by the adapters and the fail-closed paths of
    # the runner — never from parsed caller input.
    assert "Result(" not in src.replace("Result(str, Enum)", ""), (
        "judges.py builds a Result from a dynamic value; a verdict must be "
        "computed from a process, never cast from input"
    )


def test_the_spawn_double_cannot_return_a_verdict():
    """Structural: Completed carries an exit code and bytes, and no result."""
    fields = set(J.Completed.__dataclass_fields__)
    assert fields == {"exit_code", "stdout", "stderr", "timed_out"}, fields


# ── 5. CONSTRAINT B — a step may not record its own success ────────────────


def test_the_run_record_is_open_before_the_process_exists():
    """The record is written by the exit READER, never by the judge.

    Precedent: tests/anatomy/test_post_wiring_is_not_self_reporting.py. The
    v0.10-beta lesson was a notification stamping delivery on failure and a scan
    stamping freshness without scanning — the record must not be authored by the
    code whose success it describes.
    """
    seen: list[str] = []

    def introspecting_spawn(argv, cwd, timeout_s):
        # At this instant the run exists and is UNDECIDED.
        seen.append("spawned")
        return GREEN_GENOME

    verdict = J.run_gate_set(
        "fast",
        registry=_one_judge_registry("genome-codegen", "fast"),
        repo_root=REPO,
        spawn=introspecting_spawn,
        probe=_always_true,
    )
    assert seen == ["spawned"]
    run = verdict.runs[0]
    assert run.status == "exited"
    assert run.started_at is not None and run.finished_at is not None
    assert run.started_at <= run.finished_at

    src = JUDGES_PY.read_text(encoding="utf-8")
    body = src.split("def _spawn_and_read", 1)[1]
    open_at = body.index('status="running"')
    spawn_at = body.index("spawn(spec.argv")
    assert open_at < spawn_at, (
        "the run record must be opened BEFORE the subprocess starts, so a judge "
        "that is killed leaves evidence it ran at all"
    )


def test_work_count_is_parsed_from_the_process_not_supplied():
    """A judge reports its work in its own stdout; nobody hands it a number."""
    import inspect

    params = set(inspect.signature(J.work_count).parameters)
    assert params == {"spec", "done"}, params
    spec = _spec("ansible-lint")
    assert J.work_count(spec, GREEN_ANSIBLE_LINT) == 1475
    assert J.work_count(spec, J.Completed(exit_code=0, stdout="nothing useful")) is None


def test_a_crashed_run_is_never_left_looking_successful():
    run = J.JudgeRun(judge_name="x", gate_set="fast", argv=("x",))
    assert run.status == "running"
    assert run.result is None, "a fresh run must not be born with a verdict"


# ── 6. Honesty about side-effecting judges (DECISIONS 2d/2e/2f) ────────────


def test_pytest_never_runs_against_the_live_tree():
    """DECISION 2d — always sandboxed, attended and unattended alike."""
    seen_cwd: list[str] = []

    def spy(argv, cwd, timeout_s):
        seen_cwd.append(cwd)
        # SYNTHETIC scaffolding, not a measurement: it stands for "the judge env
        # produced a plausible amount of work". It must stay ABOVE min_work or
        # this test asserts PASS against a run the runner rightly calls
        # INDETERMINATE — which is how it failed when the floor moved on
        # 2026-08-24 and the fixture did not.
        return J.Completed(exit_code=0, stdout=f"{MEASURED_WORK['pytest-anatomy']} passed in 351.00s\n")

    sandbox = REPO.parent / "fake-sandbox"
    verdict = J.run_gate_set(
        "repo",
        registry=_one_judge_registry("pytest-anatomy", "repo"),
        repo_root=REPO,
        spawn=spy,
        probe=_always_true,
        sandbox_factory=lambda root: (sandbox, "sha-fake", lambda: None),
    )
    assert verdict.result is J.Result.PASS
    assert seen_cwd == [str(sandbox)]
    assert str(REPO) not in seen_cwd, "pytest was run against the operator's live tree"


def test_every_judge_in_a_set_observes_exactly_one_tree():
    """§2.5, against the REAL `repo` set — which is where the defect lived.

    The test above uses a ONE-JUDGE registry, so it could never see the shape it
    was named for: with only `mutates_worktree` judges sandboxed, `repo` linted
    the operator's live (possibly dirty) tree with ansible-lint and
    genome-codegen while pytest-anatomy tested HEAD, and aggregated the two as
    if they described one thing. An uncommitted `.ansible-lint` edit — no
    proposal, no fingerprint, no diff — then turned that judge green everywhere,
    and the sealed verdict named whatever `tree_sha` the caller typed.

    Three judges, one cwd, one recorded sha, and the live tree in neither.
    """
    seen_cwd: list[str] = []

    def spy(argv, cwd, timeout_s):
        seen_cwd.append(cwd)
        return {
            "ansible-lint": GREEN_ANSIBLE_LINT,
            "genome-codegen": GREEN_GENOME,
            "pytest": J.Completed(exit_code=0, stdout=f"{MEASURED_WORK['pytest-anatomy']} passed in 351.00s\n"),
        }[_argv_key(argv)]

    sandbox = REPO.parent / "one-tree-sandbox"
    verdict = J.run_gate_set(
        "repo",
        registry=_registry(),
        repo_root=REPO,
        spawn=spy,
        probe=_always_true,
        sandbox_factory=lambda root: (sandbox, "0123456789abcdef", lambda: None),
    )
    assert len(verdict.runs) == 3, verdict.runs
    assert set(seen_cwd) == {str(sandbox)}, f"the set observed >1 tree: {set(seen_cwd)}"
    assert str(REPO) not in seen_cwd, "a judge graded the operator's working copy"
    assert {r.tree_sha for r in verdict.runs} == {"0123456789abcdef"}


def test_a_run_records_the_tree_it_judged_and_the_digest_covers_it():
    """§11 makes replay the guarantee — "re-run the recorded argv against the
    recorded tree". Nothing recorded the tree, at any layer: judges.py had no
    `rev-parse`, `JudgeRun.identity()` excluded the sandbox on purpose, and the
    ledger took `tree_sha` as a caller-supplied string. A verdict that cannot
    say what it judged is a claim."""
    registry = _one_judge_registry("genome-codegen", "fast")
    verdict = J.run_gate_set(
        "fast", registry=registry, repo_root=REPO, probe=_always_true,
        spawn=_fake_spawn(**{"genome-codegen": GREEN_GENOME}),
    )
    sha = verdict.runs[0].tree_sha
    assert sha and len(sha) == 40, f"the sandbox did not name its commit: {sha!r}"
    assert "tree_sha" in verdict.runs[0].identity()
    assert sha in str(verdict.identity())


def test_a_sandbox_that_will_not_name_its_commit_is_not_a_tree():
    """The real factory reads the sha back OUT of the created worktree. If that
    read fails the sandbox is torn down and the set is INDETERMINATE — a tree
    with no identity is worth less than no tree, because judges would still run
    in it."""
    import subprocess as _sp

    real = J.git_worktree_sandbox
    path, sha, cleanup = real(REPO)
    try:
        assert sha == _sp.run(
            ["git", "rev-parse", "HEAD"], cwd=str(REPO),
            capture_output=True, text=True, check=True).stdout.strip()
        assert (path / ".git").exists()
    finally:
        cleanup()
    assert not path.exists(), "the sandbox outlived its cleanup"


def test_a_sandbox_that_cannot_be_created_is_indeterminate_not_a_pass():
    """If the sandbox fails, the judge does not fall back to the live tree.

    test_genome_contract.py appends HAND_EDITED to a TRACKED file and restores
    it in a `finally`; a killed run leaves that source corrupted. Falling back
    would put the operator's uncommitted work behind that risk.
    """
    def failing_sandbox(root):
        raise J.SandboxError("git worktree add failed: fatal: not a working tree")

    ran: list = []

    verdict = J.run_gate_set(
        "repo",
        registry=_one_judge_registry("pytest-anatomy", "repo"),
        repo_root=REPO,
        spawn=lambda *a: ran.append(a) or J.Completed(exit_code=0, stdout="250 passed"),
        probe=_always_true,
        sandbox_factory=failing_sandbox,
    )
    assert verdict.result is not J.Result.PASS
    assert verdict.result is J.Result.INDETERMINATE
    assert ran == [], "the judge ran even though its sandbox could not be created"


def test_the_sandbox_is_cleaned_up_even_when_the_judge_fails():
    cleaned: list[str] = []

    def sandbox(root):
        return REPO, "sha-fake", lambda: cleaned.append("cleaned")

    J.run_gate_set(
        "repo",
        registry=_one_judge_registry("pytest-anatomy", "repo"),
        repo_root=REPO,
        spawn=_fake_spawn(**{"pytest": J.Completed(exit_code=1, stdout="3 failed, 247 passed")}),
        probe=_always_true,
        sandbox_factory=sandbox,
    )
    assert cleaned == ["cleaned"]


def test_committed_argv_pins_the_side_effect_suppressing_flags():
    """DECISION 2e — the flags are part of the committed argv, not runtime hope.

    Without --no-jsonl, nos-smoke appends to ~/.nos/events/smoke.jsonl, OUTSIDE
    the repo, where `git status` can never reveal it. Without --no-ledger,
    corpus-diff advances or zeroes agreeStreak, may page the operator via A9,
    and may run --halt-cmd, stopping the organ's fs-sync. A judge that can page
    the operator and halt an organ is not a judge.
    """
    reg = _registry()
    assert "--no-jsonl" in reg.judges["nos-smoke"].argv
    corpus = reg.judges["cortex-corpus-diff"].argv
    assert "--no-ledger" in corpus and "--json" in corpus


def test_keap_lint_is_not_a_judge_in_any_gate_set():
    """DECISION 2f — it needs a RW token, POSTs /lint/run which reconciles
    state, pages via A9, and its exit 0 means "ran", not "clean".

    That is a scheduled maintenance job with an alerting side effect. Admitting
    it would give the loop a judge that mutates the thing being measured.
    """
    reg = _registry()
    assert "keap-lint" not in reg.judges
    for name, gs in reg.gate_sets.items():
        assert "keap-lint" not in gs.judges, f"keap-lint admitted to {name}"


def test_every_judge_that_mutates_the_worktree_says_so():
    """A judge that mutates the tree without declaring it gets no sandbox."""
    reg = _registry()
    assert reg.judges["pytest-anatomy"].mutates_worktree is True
    # M7's mutex is retired (2026-08-20): the per-set sandbox isolates the
    # mutated file, and the machine-wide lock starved the engine's own gates.
    # test_the_engine_judges_its_own_gates.py owns the registry-wide claim.
    assert reg.judges["pytest-anatomy"].exclusive_resource is None
    assert reg.judges["genome-codegen"].exclusive_resource is None


#: MEASURED, and every entry has a transcript. The gate that carried this claim
#: asserted two of five and skipped the one that did not hold — pytest-anatomy
#: sat at min_work 200 against 2428 executed tests, 12x below reality, unable to
#: notice a 91% scope loss. A ratchet nobody checks is a comment.
#:
#:   ansible-lint    "in 1475 files processed of 3147 encountered"   EXIT=0
#:   genome-codegen  "genome artifacts current (2 checked)"          EXIT=0
#:   pytest-anatomy  "2456 passed, 4 skipped in 194.76s"   (2026-08-02, this tree)
#:   nos-smoke       len(state/smoke-catalog.yml: smoke_endpoints)   — see below
#:   corpus-diff     one table compared is the floor for a diff
#: RE-MEASURED 2026-08-05: ansible-lint "in 1463 files processed of 3133
#: encountered" EXIT=0; pytest-anatomy "2788 passed, 25 skipped in 228.85s".
#: Re-measured 2026-08-06 on this tree, both by running the tools:
#:   pytest tests/anatomy -q  → "2911 passed, 25 skipped"
#:   ansible-lint             → "0 failure(s) ... in 1475 files processed of 3147"
#: The pytest number moved because the gate below FORCED it: the suite had
#: grown to 2936 collected against a 2788 record, and a ratchet left behind by
#: growth certifies a fraction of the suite it names. That is the second way a
#: ratchet rots and the only one a file-vs-file comparison cannot see.
#: RE-DERIVED 2026-08-06 (second time that day): "2943 passed, 26 skipped" after
#: the anatomy-graph gate landed (+19 tests, plus unrelated growth). The
#: collection gate below did NOT fire this time — 2943 against a 2911 record
#: was inside its 5% allowance — but a record known stale is re-derived anyway:
#: the allowance is slack for host variance, not a budget to spend.
#: RE-DERIVED 2026-08-06 (fourth pass that day), both by running the tools:
#:   pytest tests/anatomy -q  → "3050 passed, 27 skipped in 252s"
#:   ansible-lint             → "0 failure(s) ... in 1489 files processed of 3193"
#: RE-DERIVED 2026-08-07 after R1 (service→service dependency edges, +11 tests),
#: both by running the tools:
#:   pytest tests/anatomy -q  → "3061 passed, 27 skipped in 253s"
#:   ansible-lint             → "0 failure(s) ... in 1495 files processed of 3227"
#: The collection gate did NOT fire (3050 against 3088 collected is inside its
#: 5% allowance) — re-derived anyway, because a record known stale is stale.
#: RE-DERIVED 2026-08-07 after R2 (the probe's fixture gates + the layer
#: derivation + two compiler refusals, +30 tests), both by running the tools:
#:   pytest tests/anatomy -q  → "3091 passed, 27 skipped in 250s"
#:   ansible-lint             → "0 failure(s) ... in 1497 files processed of 3229"
#: RE-DERIVED 2026-08-07 after R4 (the genome `axes` facet — one declaration for
#: form/build/layer, +17 tests), both by running the tools:
#:   pytest tests/anatomy -q  → "3113 passed, 27 skipped in 259s"
#:   ansible-lint             → "0 failure(s) ... in 1500 files processed of 3232"
#: ansible-lint moved by 3 and only 1 of those is this diff's new test file:
#: the two commits after R2 (`654cf3ee`, `44c90677`) grew the tree without
#: re-deriving, which is the drift this record exists to make visible.
#: RE-DERIVED 2026-08-09 — the collection gate FIRED (3281 collected against a
#: 3113 record, a 5% gap) during the truth pass that sharpened the roadmap
#: probes. The suite had grown by 139 tests across the intervening commits and
#: 13 more from the prerelease-comparison gate; only the last 13 belong to the
#: diff that tripped it, which is exactly the drift this record is for.
#:   pytest tests/anatomy -q  → "3252 passed, 28 skipped in 244s"
#: RE-DERIVED 2026-08-12 — the collection gate FIRED (3429 collected against the
#: 3252 record) after the readiness batch added its gate files (traefik-api,
#: agent-model-pins, discovery-scan-scan-data, minimax-prepared). Fresh run:
#: "3400 passed, 29 skipped" (3399 + this ratchet, which passes once re-measured).
#: RE-DERIVED 2026-08-17 — FIRED again (3582 collected against the 3400 record),
#: grown by the apex font + web-root gates, the tool-result encoding gate and the
#: bound-loop gate. Fresh run: "3548 passed, 33 skipped in 258s". Third firing in
#: eleven days, every one by growth and none by a bad guess: the cadence this
#: ratchet replaces would have had to run three times in that window to match it.
#: RE-DERIVED 2026-08-19 — FIRED again (3737 collected against the 3548 record),
#: grown by the environment-contract batch and the loop bookkeeping gates
#: (driver refresh-in-place, passed-awaiting-act, fixture segregation). Fresh
#: run: "3865 passed, 39 skipped in 277s". Synthetic counts in this file moved
#: to 4075 on 2026-08-24 when min_work went to 4060, to 4255 on 2026-08-29, and
#: to 4425 on 2026-08-30 when min_work went to 4370, and to 4496 on 2026-09-01
#: (min_work 4440)
#: when it went to 4200 — they are scaffolding
#: that must stay above the floor, not observations of anything.
#: RE-DERIVED 2026-08-24, forced by the collection gate (4085 collected against
#: a 3877 record — 5.4%, just past its allowance). Both by running the tools:
#:   pytest tests/anatomy --collect-only -q  → "4085 tests collected"
#:   ansible-lint                            → "0 failure(s) ... in 1729 files
#:                                              processed of 7112 encountered"
#: The ansible-lint FLOOR is deliberately left at 1500. Its measured count has
#: moved 1495 → 1729 as the tree grew, and a floor is a refusal threshold:
#: raising it to today's reading buys nothing and would refuse a legitimate run
#: on a tree that shrinks by a hundred files. Re-derive the MEASUREMENT often,
#: raise the FLOOR only when the gap stops being slack.
#: RE-DERIVED 2026-08-30, forced by the collection gate a third time (4485
#: collected against the 4255 record — 5.1%, just past its allowance). The
#: growth is the organ-joining night: the wing map's two dialects, the bounded
#: ledger payload, the earned audit anchor, the check-mode evidence gate, the
#: scheduler-to-session lineage, and a dashboard gate that parametrises per
#: dashboard file. Measured by running the tool:
#:   pytest tests/anatomy -q  → "4496 passed, 166 skipped in 323s"  (2026-09-01)
#: RE-DERIVED 2026-09-01, a FOURTH time, hours after the third — two sessions
#: merged in one afternoon (the voice/caddy arc and the ops/security arc), and
#: the collection gate caught the sum. Nothing about the suite is wrong; the
#: number that certifies it was measured before half of it existed:
#:   pytest tests/anatomy -q  → "5724 passed, 125 skipped in 241s"  (Woodpecker #107)
#:
#: THE GATE IS DOING ITS JOB EACH TIME. Three re-derivations in a month is not
#: churn — it is the only mechanism that notices the suite outgrowing the
#: number that certifies it.
MEASURED_WORK = {
    "ansible-lint": 1500,
    "genome-codegen": 2,
    # RE-DERIVED 2026-09-21 — the collection gate FIRED (6240 collected against
    # the 5921 record) after the Dolibarr onboarding + n8n-packs batch grew the
    # suite. Fresh run: "6126 passed, 114 skipped" of 6240 collected. Same
    # shape as every prior bump — growth, not a regression.
    # RE-DERIVED 2026-10-01 — fired at 6763 collected vs 6405 (identities +
    # test users batch). Fresh run: 6635 passed, 127 skipped, 1 failed (this
    # ratchet), so 6636.
    # RE-DERIVED 2026-10-03 — fired at 7006 collected vs 6636 (forum, ears,
    # MikoPBX, geo batch). Fresh run: 6870 passed, 135 skipped, 1 failed
    # (this ratchet), so 6871.
    # RE-DERIVED 2026-10-08 — fired at 7587 collected vs 7095 (organ fold,
    # dnsmasq, identities, review-v015 follow-ups). Fresh run: 7431 passed,
    # 155 skipped, 1 failed (this ratchet), so 7432. That is the OPERATOR
    # reading (vendor present). The judge sandbox has no wing/vendor and reads
    # 7291 / 301 skipped on the same tip; min_work derives from THAT number.
    # RE-DERIVED 2026-10-12 — fired at 7837 collected vs 7432 (thalamus slice 1,
    # receptor, memory-pressure preflight). Fresh run: 7680 passed, 156 skipped,
    # 1 failed (this ratchet), so 7681. Operator reading; min_work not re-derived.
    # RE-DERIVED 2026-10-15 — fired at 8122 collected vs 7681 (iris v3, quick wins, CI tiers,
    # installed set). Operator run (vendor): 7956 passed, 165 skipped, 1 failed, so 7957.
    # Judge-env run (no wing/vendor): 7807 passed, 314 skipped, 1 failed -> min_work 7808-120.
    # RE-DERIVED 2026-10-16 — fired at 8381 collected vs 7957 (septum, model picker, rebind,
    # bench provenance + per-turn scoring). Operator run (vendor): 8214 passed, 169 skipped,
    # 1 failed, so 8215. Judge-env run (no wing/vendor): 8062 passed, 321 skipped, 1 failed -> 8063-120.
    # RE-DERIVED 2026-10-21 — fired at 8682 collected vs 8215 (dendrogram, start_agent, propose_app,
    # grounding, wing multipart, toggles bool). Operator run (vendor): 8510 passed, 171 skipped,
    # 1 failed, so 8511. Judge-env run (no vendor): 8348 passed, 330 skipped, 3 failed (2 since fixed) -> 8351-120.
    # RE-DERIVED 2026-10-24 — fired at 9041 collected vs 8511 (advisory patrol, estate split,
    # paperclip workspace/drain/leases). Operator run (vendor): 8859 passed, 177 skipped, 5 failed
    # (4 fixed in the same branch, 1 the apex signature the operator renews), so 8863. NOT re-derived:
    # min_work from a judge-env run: derived from the 10-21 vendor offset instead (judge-sets.yml).
    # RE-DERIVED 2026-11-04 — fired at 9390 collected vs 8863 (the v0.19 wave: 26 branches). Judge-env
    # run (no wing/vendor): 9061 passed, 366 skipped, 3 failed (all 3 fixed on the same branch), so 9064;
    # no operator (vendor) reading taken, so this is the lower of the two. min_work 9064-120.
    # 2026-11-13 judge-env run (no vendor), the lane cut applied as the judge runs it: 8505 passed +
    # 1 failed (this ratchet, red on growth) = 8506 executed; 690 deselected by tests/_lanes.yml.
    # RE-DERIVED 2026-11-23 — fired at 8962 collected vs 8506 (dev had grown past 5% before the session
    # branch). Run on session/2026-11-23 without the Wing vendor, as the judge runs (lane cut applied): 8592 passed + 1 failed (this
    # ratchet) = 8593 executed, 369 skipped, 693 deselected. min_work 8593-120.
    # RE-DERIVED 2026-12-11 (GATE CHANGE, operator ruling 2026-12-11) — fired at 9046 collected vs 8593
    # (signing-keys indicator, KEAP revision units). Run on feat/secretive-onboarding without the Wing
    # vendor, lane cut applied: 8662 passed + 1 failed (this ratchet) = 8663, 383 skipped, 702 deselected.
    # RE-DERIVED 2026-12-12 (GATE CHANGE, ruling 2026-12-11) — fired at 9123 collected vs 8663 (agent-identity
    # F1/F2 units). Integration tip without the Wing vendor, lane cut: 8727 passed + 1 failed (this ratchet)
    # = 8728, 394 skipped; a 2nd failure (iris eye, no face node_modules in a fresh tree) not counted.
    # RE-DERIVED 2026-12-18 (same ruling) — fired at 9188 vs 8728 (microbiome + KEAP 2.2.0 units):
    # 8791 passed + 1 failed (this ratchet) = 8792, 395 skipped, 704 deselected; iris eye again not counted.
    "pytest-anatomy": 8792,
    "cortex-corpus-diff": 1,
}


def test_the_ratchets_match_measured_reality():
    """The ratchet records TODAY's scope so tomorrow's cannot silently shrink.

    Every judge is asserted, not a chosen subset: the one this gate used to skip
    is the one that was wrong. The floor may sit at or just below the
    measurement (host-conditional skips are real); it may not sit an order of
    magnitude below it, which is what "cannot silently shrink" means.
    """
    reg = _registry()
    assert set(MEASURED_WORK) | {"nos-smoke"} == set(reg.judges), (
        "a judge was added or removed without re-measuring its ratchet: "
        f"{set(reg.judges) ^ (set(MEASURED_WORK) | {'nos-smoke'})}"
    )
    for name, measured in MEASURED_WORK.items():
        floor = reg.judges[name].min_work
        assert floor <= measured, f"{name}: min_work {floor} exceeds measured {measured}"
        assert floor >= measured * 0.95, (
            f"{name}: min_work {floor} is {measured / max(floor, 1):.1f}x below the "
            f"measured {measured} — that gap is the ratchet's own scope loss"
        )

    # nos-smoke's floor is DERIVED from its catalog rather than transcribed, so
    # the two cannot drift apart. That catalog is this judge's own oracle (§5.1),
    # so a proposal cannot lower the floor by emptying the catalog.
    catalog = yaml.safe_load(
        (REPO / "state" / "smoke-catalog.yml").read_text(encoding="utf-8"))
    entries = len(catalog["smoke_endpoints"])
    assert reg.judges["nos-smoke"].min_work == entries, (
        f"nos-smoke min_work={reg.judges['nos-smoke'].min_work} but the committed "
        f"catalog declares {entries} probes — at 1, the catalog could shrink to a "
        f"single probe and still read PASS (only literal zero was caught)"
    )

    assert all(j.min_work >= 1 for j in reg.judges.values()), (
        "a min_work of 0 disables the ratchet and re-opens the zero-work false green"
    )


def test_the_pytest_ratchet_is_remeasured_against_collection(pytestconfig):
    """A ratchet that only compares committed numbers decays as the suite grows.

    The gate above pins `min_work` to `MEASURED_WORK`, and both live in this
    repo. That catches a floor set too low against the measurement of the day.
    It cannot catch the other direction, and the other direction is what
    happened: floor 2400, measurement 2456 from 2026-08-02, real suite 2788 by
    2026-08-05. Neither number moved, both still agreed with each other, and a
    run that had lost 14% of its collection cleared the floor. Same defect as
    the 12x gap the comment in judge-sets.yml warns about — reached by growth
    rather than by a guess, which is why nothing noticed.

    So this one asks the suite instead of the file. `--collect-only` is the
    cheap question (~7s, no test bodies run) and counts skips, which executed
    work does not — hence the 5% allowance rather than equality.

    nos-smoke does not need this: its floor is DERIVED from its catalog, so the
    two cannot drift apart in either direction. That is the better shape, and
    pytest cannot have it directly — collection is not a committed artifact —
    but it can be forced to re-derive.
    """
    import _shard
    # The whole corpus, before the tests/_lanes.yml cut: the total a collect-only reports.
    selected, collected = _shard.collection(pytestconfig, "tests/anatomy")
    assert collected >= len(selected), f"the lane cut invented tests: {len(selected)} selected of {collected}"
    assert collected > 1000, f"collection returned {collected} — the run is broken, not the ratchet"

    # The judge executes the lane cut (tests/_lanes.yml deselects), so the record is held against
    # what is SELECTED, not the whole corpus: against the corpus a true reading can never pass
    # (2026-11-13: 8506 executed vs 9550 collected). GATE CHANGE, row ratchet-follows-lane-cut.
    # The cut is applied HERE, from tests/_lanes.yml, whatever NOS_LANE says: the nightly, a manual run
    # and a PR to master set NOS_LANE=all and select the whole corpus (2026-11-14: 9539 vs 8506, red).
    import _lanes
    cut = set(_lanes.listed())
    recorded = MEASURED_WORK["pytest-anatomy"]
    collected = len([n for n in selected if n.split("::")[0] not in cut])
    assert recorded >= collected * 0.95, (
        f"tests/anatomy now collects {collected} tests but the recorded "
        f"measurement is {recorded}, a {1 - recorded / collected:.0%} gap. The "
        f"ratchet has decayed by growth: re-run `pytest tests/anatomy -q`, put "
        f"the passed count here, and raise min_work in state/judge-sets.yml to "
        f"just below it. Leaving it is how a judge comes to certify a fraction "
        f"of the suite it names."
    )


def test_the_registry_is_literal_yaml_with_no_jinja():
    """CONSTRAINT G, defensively: this file must never enter a template path."""
    text = REGISTRY_YML.read_text(encoding="utf-8")
    assert "{{" not in text and "{%" not in text
    assert isinstance(yaml.safe_load(text), dict)


def test_cli_exit_codes_are_a_fixed_enum_not_a_count():
    """DECISION 6a — explicitly not nos-smoke's exit-as-count, and INDETERMINATE
    is separated from FAIL at the shell boundary so a wrapper cannot collapse
    them."""
    assert J.CLI_EXIT == {
        "pass": 0,
        "fail": 1,
        "indeterminate": 2,
        "refused": 3,
        "config_error": 4,
    }
