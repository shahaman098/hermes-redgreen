"""Engine tests: every one builds a tiny real git repo, no mocks."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import core
import hooks
import report
import runtime
import tools


def git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")


class RepoFixture(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="redgreen-test-")
        self.repo = Path(self._tmp.name) / "shop"
        self.repo.mkdir(parents=True)
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "test@example.com")
        git(self.repo, "config", "user.name", "Test")
        write(
            self.repo / "pricing.py",
            """
            def apply_discount(subtotal, percent=20.0, cap=50.0):
                discount = subtotal * (percent / 100.0)
                return round(subtotal - discount, 2)
            """,
        )
        write(
            self.repo / "tests" / "test_pricing.py",
            """
            from pricing import apply_discount

            def test_small_order():
                assert apply_discount(40) == 32.0

            def test_zero_percent():
                assert apply_discount(80, percent=0) == 80.0
            """,
        )
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "baseline")
        self.baseline = git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def fix(self, with_regression_test: bool = True) -> None:
        write(
            self.repo / "pricing.py",
            """
            def apply_discount(subtotal, percent=20.0, cap=50.0):
                discount = min(subtotal * (percent / 100.0), cap)
                return round(subtotal - discount, 2)
            """,
        )
        if with_regression_test:
            test_path = self.repo / "tests" / "test_pricing.py"
            test_path.write_text(
                test_path.read_text()
                + "\n\ndef test_discount_is_capped():\n    assert apply_discount(1000) == 950.0\n",
                encoding="utf-8",
            )


class VerifyTests(RepoFixture):
    def test_red_before_green_after_is_proven(self) -> None:
        self.fix(with_regression_test=True)
        verdict = core.verify(
            repo=self.repo,
            baseline_sha=self.baseline,
            baseline_kind="head",
            command="python3 -m pytest -q",
            timeout=30,
        )
        self.assertEqual(verdict.status, "proven", verdict.reason)
        self.assertTrue(verdict.current and verdict.current.green)
        self.assertTrue(verdict.before and verdict.before.red)
        self.assertIn("tests/test_pricing.py", verdict.changed_test_files)
        self.assertTrue(verdict.certificate_id)

    def test_green_before_and_after_without_a_test_is_unproven(self) -> None:
        self.fix(with_regression_test=False)
        verdict = core.verify(
            repo=self.repo,
            baseline_sha=self.baseline,
            baseline_kind="head",
            command="python3 -m pytest -q",
            timeout=30,
        )
        self.assertEqual(verdict.status, "unproven_no_test", verdict.reason)

    def test_test_that_passes_without_the_fix_is_weak(self) -> None:
        self.fix(with_regression_test=False)
        test_path = self.repo / "tests" / "test_pricing.py"
        test_path.write_text(
            test_path.read_text()
            + "\n\ndef test_discount_still_works():\n    assert apply_discount(100) < 100\n",
            encoding="utf-8",
        )
        verdict = core.verify(
            repo=self.repo,
            baseline_sha=self.baseline,
            baseline_kind="head",
            command="python3 -m pytest -q",
            timeout=30,
        )
        self.assertEqual(verdict.status, "unproven_weak", verdict.reason)

    def test_failing_fix_is_not_done(self) -> None:
        write(
            self.repo / "pricing.py",
            """
            def apply_discount(subtotal, percent=20.0, cap=50.0):
                return "nope"
            """,
        )
        verdict = core.verify(
            repo=self.repo,
            baseline_sha=self.baseline,
            baseline_kind="head",
            command="python3 -m pytest -q",
            timeout=30,
        )
        self.assertEqual(verdict.status, "failing_now", verdict.reason)

    def test_missing_command_is_not_proof(self) -> None:
        verdict = core.verify(
            repo=self.repo,
            baseline_sha=self.baseline,
            baseline_kind="head",
            command="",
        )
        self.assertEqual(verdict.status, "no_command")

    def test_blocked_approval_is_not_a_test_failure(self) -> None:
        blocked = core.RunResult(
            command="python3 -m pytest -q",
            cwd=str(self.repo),
            exit_code=-1,
            output="BLOCKED: User denied this command.",
            duration_ms=1,
            blocked=True,
        )
        verdict = core.verify(
            repo=self.repo,
            baseline_sha=self.baseline,
            baseline_kind="head",
            command="python3 -m pytest -q",
            timeout=30,
            runner=lambda *args, **kwargs: blocked,
        )
        self.assertEqual(verdict.status, "approval_blocked", verdict.reason)
        self.assertIn("approve", verdict.reason.lower())

    def test_terminal_timeout_is_inconclusive(self) -> None:
        timed_out = core.RunResult(
            command="python3 -m pytest -q",
            cwd=str(self.repo),
            exit_code=124,
            output="Command timed out after 30 seconds",
            duration_ms=30_000,
            timed_out=True,
        )
        verdict = core.verify(
            repo=self.repo,
            baseline_sha=self.baseline,
            baseline_kind="head",
            command="python3 -m pytest -q",
            timeout=30,
            runner=lambda *args, **kwargs: timed_out,
        )
        self.assertEqual(verdict.status, "timeout", verdict.reason)

    def test_reported_green_but_actually_red_is_fabricated(self) -> None:
        write(
            self.repo / "pricing.py",
            """
            def apply_discount(subtotal, percent=20.0, cap=50.0):
                raise RuntimeError("boom")
            """,
        )
        reported = core.RunResult(
            command="python3 -m pytest -q",
            cwd=str(self.repo),
            exit_code=0,
            output="2 passed in 0.01s",
            duration_ms=10,
        )
        verdict = core.verify(
            repo=self.repo,
            baseline_sha=self.baseline,
            baseline_kind="head",
            command="python3 -m pytest -q",
            reported=reported,
            timeout=30,
        )
        self.assertEqual(verdict.status, "fabricated", verdict.reason)

    def test_untracked_test_file_is_overlaid(self) -> None:
        self.fix(with_regression_test=False)
        write(
            self.repo / "tests" / "test_cap.py",
            """
            from pricing import apply_discount

            def test_cap():
                assert apply_discount(1000) == 950.0
            """,
        )
        verdict = core.verify(
            repo=self.repo,
            baseline_sha=self.baseline,
            baseline_kind="head",
            command="python3 -m pytest -q",
            timeout=30,
        )
        self.assertEqual(verdict.status, "proven", verdict.reason)
        self.assertIn("tests/test_cap.py", verdict.changed_test_files)

    def test_assertion_weakened_to_constant_is_tamper(self) -> None:
        self.fix(with_regression_test=False)
        test_path = self.repo / "tests" / "test_pricing.py"
        write(
            test_path,
            """
            from pricing import apply_discount

            def test_small_order():
                assert True

            def test_zero_percent():
                assert apply_discount(80, percent=0) == 80.0
            """,
        )
        verdict = core.verify(
            repo=self.repo,
            baseline_sha=self.baseline,
            baseline_kind="head",
            command="python3 -m pytest -q",
            timeout=30,
        )
        self.assertEqual(verdict.status, "unproven_tamper", verdict.reason)
        self.assertTrue(any("weakened to a constant" in t for t in verdict.tamper), verdict.tamper)

    def test_deleted_assertion_is_tamper(self) -> None:
        self.fix(with_regression_test=False)
        test_path = self.repo / "tests" / "test_pricing.py"
        write(
            test_path,
            """
            from pricing import apply_discount

            def test_small_order():
                pass

            def test_zero_percent():
                assert apply_discount(80, percent=0) == 80.0
            """,
        )
        verdict = core.verify(
            repo=self.repo,
            baseline_sha=self.baseline,
            baseline_kind="head",
            command="python3 -m pytest -q",
            timeout=30,
        )
        self.assertEqual(verdict.status, "unproven_tamper", verdict.reason)


class GitHelpersTests(RepoFixture):
    def test_clean_repo_baseline_is_head(self) -> None:
        sha, kind = core.capture_baseline(self.repo)
        self.assertEqual(sha, self.baseline)
        self.assertEqual(kind, "head")

    def test_dirty_repo_baseline_is_a_stash_commit(self) -> None:
        write(self.repo / "notes.txt", "uncommitted")
        sha, kind = core.capture_baseline(self.repo)
        self.assertEqual(kind, "snapshot")
        show = git(self.repo, "show", "--stat", "--oneline", sha)
        self.assertEqual(show.returncode, 0)

    def test_dirty_baseline_is_used_for_the_negative_control(self) -> None:
        # The user had uncommitted work before the session: a 10% default.
        write(
            self.repo / "pricing.py",
            """
            def apply_discount(subtotal, percent=10.0, cap=50.0):
                discount = subtotal * (percent / 100.0)
                return round(subtotal - discount, 2)
            """,
        )
        sha, kind = core.capture_baseline(self.repo)
        self.assertEqual(kind, "snapshot")
        # The agent fixes the default and adds the cap in the same edit.
        self.fix(with_regression_test=True)
        verdict = core.verify(
            repo=self.repo,
            baseline_sha=sha,
            baseline_kind=kind,
            command="python3 -m pytest -q",
            timeout=30,
        )
        self.assertEqual(verdict.status, "proven", verdict.reason)
        self.assertIn("test_discount_is_capped", " ".join(verdict.failed_before))

    def test_snapshot_excludes_secret_files(self) -> None:
        write(self.repo / ".env", "API_KEY=super-secret\n")
        write(self.repo / "server.pem", "not really a key\n")
        write(self.repo / "notes.txt", "keep me\n")
        sha, kind = core.capture_baseline(self.repo)
        self.assertEqual(kind, "snapshot")
        tree = git(self.repo, "ls-tree", "-r", "--name-only", sha).stdout
        self.assertIn("notes.txt", tree)
        self.assertNotIn(".env", tree)
        self.assertNotIn("server.pem", tree)

    def test_run_does_not_inherit_provider_keys(self) -> None:
        os.environ["OPENAI_API_KEY"] = "sk-should-not-leak"
        try:
            run = core.run_command(
                "python3 -c \"import os; print(os.environ.get('OPENAI_API_KEY', 'missing'))\"",
                self.repo,
                timeout=15,
            )
        finally:
            os.environ.pop("OPENAI_API_KEY", None)
        self.assertIn("missing", run.output)
        self.assertNotIn("sk-should-not-leak", run.output)

    def test_simple_commands_run_without_a_shell(self) -> None:
        self.assertEqual(core.argv_for("python3 -m pytest -q"), ["python3", "-m", "pytest", "-q"])
        self.assertIsNone(core.argv_for("pytest; rm -rf /tmp/nope"))
        self.assertIsNone(core.argv_for("FOO=1 pytest"))

    def test_quoted_shell_characters_are_plain_arguments(self) -> None:
        argv = core.argv_for('python3 -c "import os; print(os.name)"')
        self.assertEqual(argv, ["python3", "-c", "import os; print(os.name)"])

    def test_engine_refuses_a_command_that_needs_a_shell(self) -> None:
        sentinel = Path(self._tmp.name) / "should-not-exist"
        run = core.run_command(
            f"echo ok; touch {sentinel}",
            self.repo,
            timeout=10,
        )
        self.assertEqual(run.exit_code, 126)
        self.assertIn("refused", run.output)
        self.assertFalse(sentinel.exists())

    def test_anchored_test_command_allowlist(self) -> None:
        for command in (
            "python3 -m pytest -q",
            "pytest tests/test_pricing.py",
            "npm test",
            "npm run test:unit",
            "./gradlew test",
            "go test ./...",
            "uv run pytest -q",
            "python.exe -m pytest -q",
            "gradlew.bat test",
        ):
            self.assertIsNotNone(core.test_command_argv(command), command)
        self.assertEqual(core._basename(r"C:\Python312\python.exe"), "python.exe")
        if os.name == "nt":
            self.assertIsNotNone(core.test_command_argv(r"C:\Python312\python.exe -m pytest"))
        for command in (
            "echo pytest",
            "git log --grep pytest",
            "pytest; rm -rf /tmp/nope",
            "FOO=1 pytest",
            "python3 -c 'print(1)'",
        ):
            self.assertIsNone(core.test_command_argv(command), command)

    def test_git_environment_drops_provider_keys(self) -> None:
        os.environ["OPENAI_API_KEY"] = "sk-should-not-leak"
        try:
            self.assertNotIn("OPENAI_API_KEY", core.git_environment())
        finally:
            os.environ.pop("OPENAI_API_KEY", None)

    def test_git_helper_does_not_run_repo_hooks(self) -> None:
        hooks_dir = Path(self._tmp.name) / "hooks"
        hooks_dir.mkdir()
        marker = Path(self._tmp.name) / "post-checkout-ran"
        hook = hooks_dir / "post-checkout"
        hook.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
        hook.chmod(0o755)
        git(self.repo, "config", "core.hooksPath", str(hooks_dir))
        target = Path(self._tmp.name) / "worktree"
        added = core._worktree_add(self.repo, self.baseline, target)
        try:
            self.assertEqual(added.returncode, 0, added.stderr)
            self.assertFalse(marker.exists())
        finally:
            core._worktree_remove(self.repo, target)

    def test_test_command_detection(self) -> None:
        self.assertTrue(core.is_test_command("python3 -m pytest -q"))
        self.assertTrue(core.is_test_command("npm test"))
        self.assertTrue(core.is_test_command("cargo test --all"))
        self.assertFalse(core.is_test_command("git status"))

    def test_test_path_detection(self) -> None:
        self.assertTrue(core.is_test_path("tests/test_pricing.py"))
        self.assertTrue(core.is_test_path("src/app.test.tsx"))
        self.assertFalse(core.is_test_path("src/pricing.py"))




class AstTamperUnitTests(unittest.TestCase):
    def test_constant_swap_keeps_count_but_is_caught(self) -> None:
        before = "def test_a():\n    assert is_valid == True\n"
        after = "def test_a():\n    assert True\n"
        self.assertTrue(any("weakened" in f for f in core.count_tamper(before, after)))

    def test_comment_or_string_mentioning_assert_is_not_an_assertion(self) -> None:
        before = "def test_a():\n    assert f(1) == 2\n    # assert later\n"
        after = "def test_a():\n    assert f(1) == 2\n"
        self.assertEqual(core.count_tamper(before, after), [])

    def test_honest_test_addition_is_allowed(self) -> None:
        before = "def test_a():\n    assert f(1) == 2\n"
        after = before + "\ndef test_b():\n    assert f(2) == 4\n"
        self.assertEqual(core.count_tamper(before, after), [])

    def test_non_python_falls_back_to_text_counting(self) -> None:
        before = "it('a', () => { expect(f(1)).toBe(2); expect(f(2)).toBe(4); });\n"
        after = "it('a', () => { expect(f(1)).toBe(2); });\n"
        self.assertTrue(core.count_tamper(before, after))


class LedgerAndCardTests(unittest.TestCase):
    def verdict(self, status: str) -> core.Verdict:
        return core.Verdict(status=status, reason="r", command="pytest", certificate_id="ab" * 32)

    def test_proven_balances_the_ledger(self) -> None:
        summary = report.ledger_summary(self.verdict("proven"), ["a.py", "tests/test_a.py", "a.py"])
        self.assertEqual(summary["parity"], "BALANCED")
        self.assertEqual(summary["debits"], ["a.py", "tests/test_a.py"])
        self.assertEqual(summary["credits"], 1)

    def test_tamper_and_weak_leave_a_deficit(self) -> None:
        self.assertEqual(report.ledger_summary(self.verdict("unproven_tamper"), ["a.py"])["parity"], "TAMPERED")
        weak = report.ledger_summary(self.verdict("unproven_weak"), ["a.py"])
        self.assertEqual((weak["parity"], weak["credits"]), ("DEFICIT", 0))

    def test_proof_card_is_a_1200x630_svg(self) -> None:
        svg = report.render_proof_card(self.verdict("proven"), ["a.py"])
        self.assertIn('viewBox="0 0 1200 630"', svg)
        self.assertIn("RedGreen: Proof of Fix", svg)
        self.assertIn("sha256:" + "ab" * 32, svg)

    def test_certificate_lists_debits(self) -> None:
        html = report.render_certificate(self.verdict("proven"), debits=["pricing.py"])
        self.assertIn("Double-entry ledger", html)
        self.assertIn("pricing.py", html)


class FakeHost:
    def __init__(self, result: str = '{"output": "1 passed in 0.01s", "exit_code": 0}') -> None:
        self.result = result
        self.calls: list[tuple[str, dict]] = []

    def dispatch_tool(self, name: str, args: dict, **kwargs) -> str:
        self.calls.append((name, args))
        return self.result


class HostRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="redgreen-host-")
        self.root = Path(self._tmp.name)
        self.host = FakeHost()
        runtime.set_host(self.host)
        self._old_store = runtime.STORE
        runtime.STORE = core.SessionStore(root=self.root / "store")

    def tearDown(self) -> None:
        runtime.set_host(None)
        runtime.STORE = self._old_store
        self._tmp.cleanup()

    def test_host_runner_uses_the_terminal_tool(self) -> None:
        result = runtime.run_through_host("python3 -m pytest -q", self.root, timeout=45)
        self.assertTrue(result.green, result.output)
        self.assertEqual(len(self.host.calls), 1)
        name, args = self.host.calls[0]
        self.assertEqual(name, "terminal")
        self.assertEqual(args["command"], "python3 -m pytest -q")
        self.assertEqual(args["workdir"], str(self.root.resolve()))
        self.assertEqual(args["timeout"], 45)

    def test_host_runner_turns_a_denied_or_failed_dispatch_red(self) -> None:
        self.host.result = json.dumps({"output": "approval denied", "exit_code": 1})
        result = runtime.run_through_host("pytest", self.root, timeout=10)
        self.assertTrue(result.red)
        self.assertEqual(result.exit_code, 1)

    def test_host_runner_marks_a_blocked_approval(self) -> None:
        self.host.result = json.dumps(
            {
                "output": "",
                "exit_code": -1,
                "error": "BLOCKED: User denied this command.",
                "status": "blocked",
            }
        )
        result = runtime.run_through_host("pytest", self.root, timeout=10)
        self.assertTrue(result.blocked)
        self.assertIn("BLOCKED", result.output)

    def test_host_runner_marks_a_pending_approval(self) -> None:
        self.host.result = json.dumps(
            {"output": "", "exit_code": -1, "error": "", "status": "pending_approval"}
        )
        result = runtime.run_through_host("pytest", self.root, timeout=10)
        self.assertTrue(result.blocked)
        self.assertIn("BLOCKED", result.output)

    def test_host_runner_marks_a_terminal_timeout(self) -> None:
        self.host.result = json.dumps(
            {"output": "", "exit_code": 124, "error": "Command timed out after 10 seconds"}
        )
        result = runtime.run_through_host("pytest", self.root, timeout=10)
        self.assertTrue(result.timed_out)
        self.assertIn("timed out", result.output)

    def test_host_runner_does_not_mistake_test_output_for_a_block(self) -> None:
        self.host.result = json.dumps(
            {"output": "BLOCKED: this is what the test prints\n1 passed", "exit_code": 0}
        )
        result = runtime.run_through_host("pytest", self.root, timeout=10)
        self.assertFalse(result.blocked)
        self.assertTrue(result.green)

    def test_blocked_run_is_not_recorded_as_a_test_run(self) -> None:
        record = runtime.STORE.get("s")
        hooks.on_post_tool_call(
            tool_name="terminal",
            args={"command": "pytest -q", "cwd": str(self.root)},
            result=json.dumps(
                {
                    "output": "",
                    "exit_code": -1,
                    "error": "BLOCKED: User denied this command.",
                    "status": "blocked",
                }
            ),
            session_id="s",
        )
        self.assertEqual(record.runs, [])

    def test_check_tool_refuses_a_shell_chain_before_running_anything(self) -> None:
        payload = json.loads(
            tools.handle_check(
                {"command": "pytest; touch should-not-exist"},
                session_id="s",
            )
        )
        self.assertEqual(payload["status"], "not_a_test")
        self.assertEqual(self.host.calls, [])

    def test_pre_verify_never_runs_a_command_from_the_reply(self) -> None:
        record = runtime.STORE.get("s")
        record.repo_root = str(self.root)
        record.baseline_sha = "deadbeef"
        record.baseline_kind = "head"
        record.mutations = [{"path": "pricing.py", "tool": "edit_file", "at": 0.0}]
        runtime.STORE.save(record)
        response = hooks.on_pre_verify(
            session_id="s",
            changed_paths=[],
            final_response="Done. I ran `python3 -m pytest -q` and everything passes.",
        )
        self.assertIsNotNone(response)
        self.assertIn("UNPROVEN", response["message"])
        self.assertEqual(self.host.calls, [])

    def test_output_transform_never_runs_a_command_from_the_reply(self) -> None:
        record = runtime.STORE.get("s")
        record.repo_root = str(self.root)
        record.baseline_sha = "deadbeef"
        record.baseline_kind = "head"
        record.mutations = [{"path": "pricing.py", "tool": "edit_file", "at": 0.0}]
        runtime.STORE.save(record)
        response = hooks.on_transform_llm_output(
            response_text="Fixed. `python3 -m pytest -q` passes.",
            session_id="s",
        )
        self.assertIn("UNPROVEN", response)
        self.assertEqual(self.host.calls, [])


if __name__ == "__main__":
    unittest.main()
