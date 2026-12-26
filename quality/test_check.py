"""Disposable repositories only; no setup, network, hooks, or global Git edits."""

import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


CHECKER = Path(__file__).with_name("check.py").resolve()
SPEC = importlib.util.spec_from_file_location("quality_check", CHECKER)
quality = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(quality)
GOOD = b"answer = 42\n"
BAD = b"import os\n"


def run(arguments, cwd, env=None, data=None):
    return subprocess.run(
        arguments,
        cwd=cwd,
        env=env,
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


class PolicyTests(unittest.TestCase):
    def test_pins_agree(self):
        pin = CHECKER.with_name("requirements.txt").read_text()
        self.assertIn(f"ruff=={quality.RUFF_VERSION}\n", pin)

    def test_missing_ruff_is_error_even_for_empty_scope(self):
        with patch.object(quality.shutil, "which", return_value=None):
            with self.assertRaisesRegex(quality.CheckError, "Ruff is missing"):
                quality.require_ruff(".")

    def test_wrong_ruff_is_error(self):
        response = subprocess.CompletedProcess([], 0, b"ruff 0.12.2\n", b"")
        with (
            patch.object(quality.shutil, "which", return_value="ruff"),
            patch.object(quality, "execute", return_value=response),
        ):
            with self.assertRaisesRegex(quality.CheckError, "0.12.3 is required"):
                quality.require_ruff(".")

    def test_missing_and_old_git_are_errors(self):
        with patch.object(quality.shutil, "which", return_value=None):
            with self.assertRaisesRegex(quality.CheckError, "Git >= 2.31"):
                quality.Git(".", ".")
        response = subprocess.CompletedProcess([], 0, b"git version 2.30.0\n", b"")
        with (
            patch.object(quality.shutil, "which", return_value="git"),
            patch.object(quality, "execute", return_value=response),
        ):
            with self.assertRaisesRegex(quality.CheckError, "Git >= 2.31"):
                quality.Git(".", ".")

    def test_environment_overrides_removed(self):
        with patch.dict(
            os.environ,
            {
                "RUFF_OUTPUT_FILE": "bad",
                "GIT_DIR": "bad",
                "GIT_ALLOW_PROTOCOL": "file:https",
                "GIT_NO_LAZY_FETCH": "0",
            },
        ):
            self.assertNotIn("RUFF_OUTPUT_FILE", quality.environment())
            self.assertNotIn("GIT_DIR", quality.environment())
            self.assertEqual(quality.environment()["GIT_ALLOW_PROTOCOL"], "")
            self.assertEqual(quality.environment()["GIT_NO_LAZY_FETCH"], "1")

    def test_python_floor(self):
        with (
            patch.object(quality.sys, "version_info", (3, 10)),
            patch("sys.stderr", new_callable=io.StringIO) as errors,
        ):
            self.assertEqual(quality.main(["index"]), 2)
            self.assertIn("Python >= 3.11", errors.getvalue())

    def test_malformed_tool_output_fails_closed(self):
        for output in (b"not json", b"{}", b"[]"):
            response = subprocess.CompletedProcess([], 1, output, b"sensitive")
            with patch.object(quality, "execute", return_value=response):
                with self.assertRaisesRegex(quality.CheckError, "invalid Ruff"):
                    quality.check_files("ruff", [(Path("a.py"), GOOD)], ".")

    def test_tool_error_does_not_expose_stderr(self):
        response = subprocess.CompletedProcess([], 2, b"secret", b"sensitive")
        with patch.object(quality, "execute", return_value=response):
            with self.assertRaisesRegex(quality.CheckError, "could not check") as error:
                quality.check_files("ruff", [(Path("a.py"), GOOD)], ".")
        self.assertNotIn("secret", str(error.exception))
        self.assertNotIn("sensitive", str(error.exception))


class SnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("git") or not shutil.which("ruff"):
            raise unittest.SkipTest("integration tests require Git and Ruff 0.12.3")
        result = run(["ruff", "--version"], CHECKER.parent)
        if result.stdout.strip() != b"ruff 0.12.3":
            raise unittest.SkipTest("integration tests require Ruff 0.12.3")

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="quality-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo with spaces"
        self.repo.mkdir()
        self.env = quality.environment()
        self.env.update(
            {
                "GIT_ALLOW_PROTOCOL": "file",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_AUTHOR_NAME": "Fixture",
                "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                "GIT_COMMITTER_NAME": "Fixture",
                "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
            }
        )
        self.git("init", "-q")
        # All configuration is disposable and repo-local.
        self.git("config", "core.hooksPath", str(self.root / "no-hooks"))
        self.git("config", "commit.gpgsign", "false")

    def git(self, *arguments, data=None, expected=0, repo=None):
        result = run(["git", *arguments], repo or self.repo, self.env, data)
        self.assertEqual(result.returncode, expected, result.stderr.decode())
        return result.stdout.strip()

    def write(self, name, data=GOOD, stage=True, repo=None):
        repo = repo or self.repo
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if stage:
            self.git("add", "--", name, repo=repo)
        return path

    def commit(self):
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD").decode()

    def check(self, *arguments, expected=0, repo=None, extra_env=None):
        env = self.env.copy()
        env.update(extra_env or {})
        result = run(
            [
                sys.executable,
                "-I",
                str(CHECKER),
                "--repo",
                str(repo or self.repo),
                *arguments,
            ],
            self.root,
            env,
        )
        output = result.stdout.decode() + result.stderr.decode()
        self.assertEqual(result.returncode, expected, output)
        return output

    def test_unborn_head_and_partial_staging_both_directions(self):
        path = self.write("some file.py")
        path.write_bytes(BAD)
        self.assertIn("PASS (1 Python files)", self.check("index"))
        self.git("add", ".")
        path.write_bytes(GOOD)
        self.assertIn("F401", self.check("index", expected=1))

    def test_empty_index_and_intent_to_add(self):
        self.assertIn("PASS (0 Python files)", self.check("index"))
        self.write("intent.py", BAD, stage=False)
        self.git("add", "-N", "intent.py")
        self.assertIn("PASS (0 Python files)", self.check("index"))

    def test_existing_head_and_unchanged_bad_file_not_checked(self):
        self.write("old.py", BAD)
        self.commit()
        self.write("new.py")
        self.assertIn("PASS (1 Python files)", self.check("index"))

    def test_exact_revision_pair_ignores_index_worktree_and_merge_base(self):
        self.write("a.py")
        base = self.commit()
        self.write("a.py", BAD)
        head = self.commit()
        self.git("checkout", "-qb", "divergent", base)
        self.write("a.py", BAD)
        divergent = self.commit()
        # Divergent and head trees match; a merge-base comparison would fail.
        self.assertIn(
            "PASS (0 Python files)",
            self.check("revisions", "--base", divergent, "--head", head),
        )
        self.write("a.py", GOOD)
        self.assertIn(
            "F401",
            self.check("revisions", "--base", base, "--head", head, expected=1),
        )

    def test_bad_revision_is_error(self):
        self.write("a.py")
        head = self.commit()
        self.check("revisions", "--base", "missing", "--head", head, expected=2)

    def test_missing_promisor_blob_never_fetches_or_mutates_repository(self):
        real_git = shutil.which("git")
        for mode in ("index", "revisions"):
            for ignore_no_lazy_fetch in (False, True):
                with self.subTest(mode=mode, legacy=ignore_no_lazy_fetch):
                    self.repo = self.root / f"promisor-{mode}-{ignore_no_lazy_fetch}"
                    self.repo.mkdir()
                    self.git("init", "-q")
                    self.git("config", "core.hooksPath", str(self.root / "no-hooks"))
                    self.git("config", "commit.gpgsign", "false")
                    self.write("notes.txt", b"base\n")
                    base = self.commit()
                    self.write("a.py")
                    head = self.commit()
                    oid = self.git("rev-parse", "HEAD:a.py").decode()
                    remote = self.root / (self.repo.name + "-remote.git")
                    self.git(
                        "clone", "--bare", "--no-hardlinks", str(self.repo), str(remote)
                    )
                    marker = self.root / (self.repo.name + "-helper-called")
                    helper = self.root / (self.repo.name + "-upload-pack")
                    helper.write_text(
                        f"#!{sys.executable}\n"
                        "import os, pathlib, sys\n"
                        f"pathlib.Path({str(marker)!r}).touch()\n"
                        f"os.execv({real_git!r}, ['git', 'upload-pack', *sys.argv[1:]])\n"
                    )
                    helper.chmod(0o700)
                    self.git("config", "remote.origin.url", str(remote))
                    self.git("config", "remote.origin.promisor", "true")
                    self.git("config", "remote.origin.partialclonefilter", "blob:none")
                    self.git("config", "remote.origin.uploadpack", str(helper))
                    self.git("config", "protocol.file.allow", "always")
                    self.git("reset", "--soft", base)
                    (self.repo / ".git" / "objects" / oid[:2] / oid[2:]).unlink()
                    extra_env = {}
                    if ignore_no_lazy_fetch:
                        # Exercise the transport defense even if Git ignores the
                        # newer lazy-fetch environment control (as at our floor).
                        tools = self.root / (self.repo.name + "-tools")
                        tools.mkdir()
                        wrapper = tools / "git"
                        wrapper.write_text(
                            f"#!{sys.executable}\n"
                            "import os, sys\n"
                            "os.environ.pop('GIT_NO_LAZY_FETCH', None)\n"
                            f"os.execv({real_git!r}, ['git', *sys.argv[1:]])\n"
                        )
                        wrapper.chmod(0o700)
                        extra_env["PATH"] = str(tools) + os.pathsep + os.environ["PATH"]

                    def state():
                        return {
                            path.relative_to(self.repo): (
                                path.stat().st_mode,
                                path.stat().st_mtime_ns,
                                path.read_bytes() if path.is_file() else None,
                            )
                            for path in self.repo.rglob("*")
                        }

                    before = state()
                    arguments = (
                        ("index",)
                        if mode == "index"
                        else ("revisions", "--base", base, "--head", head)
                    )
                    try:
                        self.check(*arguments, expected=2, extra_env=extra_env)
                    finally:
                        self.assertFalse(marker.exists(), "upload-pack helper invoked")
                        self.assertEqual(before, state())

    def test_alternate_commit_index_fails_explicitly_instead_of_checking_default(self):
        self.write("a.py")
        self.commit()
        alternate = self.root / "commit index"
        shutil.copyfile(self.repo / ".git" / "index", alternate)
        self.write("a.py", BAD, stage=False)
        env = self.env | {"GIT_INDEX_FILE": str(alternate)}
        result = run(["git", "add", "a.py"], self.repo, env)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertIn("PASS (0 Python files)", self.check("index"))
        before = alternate.read_bytes()
        for value in (str(alternate), ""):
            with self.subTest(index=value):
                output = self.check(
                    "index", expected=2, extra_env={"GIT_INDEX_FILE": value}
                )
                self.assertIn("GIT_INDEX_FILE", output)
                self.assertNotIn("PASS", output)
        self.assertEqual(before, alternate.read_bytes())

    def test_rename_checks_destination_and_deletions_are_skipped(self):
        self.write("old name.py", BAD)
        self.write("delete.py", BAD)
        self.commit()
        self.git("mv", "old name.py", "new name.py")
        self.git("rm", "delete.py")
        output = self.check("index", expected=1)
        self.assertIn('"new name.py":1:8: F401', output)
        self.assertNotIn("delete.py", output)
        self.assertNotIn("old name.py", output)

    def test_deletion_only(self):
        self.write("a.py", BAD)
        base = self.commit()
        self.git("rm", "a.py")
        self.assertIn("PASS (0 Python files)", self.check("index"))
        head = self.commit()
        self.assertIn(
            "PASS (0 Python files)",
            self.check("revisions", "--base", base, "--head", head),
        )

    def test_linked_worktree_uses_its_own_index(self):
        self.write("a.py")
        self.commit()
        linked = self.root / "linked worktree"
        self.git("worktree", "add", "-qb", "worker", str(linked))
        self.write("a.py", BAD, repo=linked)
        self.assertIn("F401", self.check("index", repo=linked, expected=1))
        self.assertIn("PASS (0 Python files)", self.check("index"))

    def test_unmerged_index_fails_closed(self):
        self.write("a.py")
        base = self.commit()
        self.git("checkout", "-qb", "other")
        self.write("a.py", b"answer = 1\n")
        self.commit()
        self.git("checkout", "-qb", "main-test", base)
        self.write("a.py", b"answer = 2\n")
        self.commit()
        self.git("merge", "other", expected=1)
        self.assertIn("unmerged", self.check("index", expected=2))

    def test_python_symlink_fails_closed(self):
        self.write("target", GOOD)
        (self.repo / "a.py").symlink_to("target")
        self.git("add", "a.py")
        self.assertIn("regular file", self.check("index", expected=2))

    def test_non_python_files_are_not_linted(self):
        self.write("notes.txt", b"not Python\n")
        self.assertIn("PASS (0 Python files)", self.check("index"))

    def test_formatter_and_stub_paths(self):
        self.write("a.pyi", b"answer=42\n")
        self.assertIn("FORMAT", self.check("index", expected=1))

    def test_syntax_error_and_diagnostics_do_not_expose_source_values(self):
        self.write("a.py", b"print(PRIVATE_VALUE_123)\n")
        output = self.check("index", expected=1)
        self.assertIn("F821", output)
        self.assertNotIn("PRIVATE_VALUE_123", output)
        self.write("a.py", b"def PRIVATE_VALUE_123(\n")
        output = self.check("index", expected=1)
        self.assertIn("invalid-syntax", output)
        self.assertNotIn("PRIVATE_VALUE_123", output)

    def test_newline_and_dash_paths_are_escaped_and_not_options(self):
        name = "-odd\nname.py"
        self.write(name, BAD)
        output = self.check("index", expected=1)
        self.assertIn(json.dumps(name) + ":1:8: F401", output)

    def test_untrusted_repo_policy_and_environment_cannot_weaken_rules(self):
        self.write("ruff.toml", b'[lint]\nignore = ["ALL"]\n')
        self.write(".gitignore", b"*.py\n")
        self.write("a.py", BAD, stage=False)
        self.git("add", "-f", "a.py")
        output_file = self.root / "should not exist"
        self.check(
            "index",
            expected=1,
            extra_env={
                "RUFF_OUTPUT_FILE": str(output_file),
            },
        )
        self.assertFalse(output_file.exists())

    def test_candidate_checks_only_explicit_scope_and_ignores_policy(self):
        self.write("selected.py")
        self.write("not selected.py", BAD)
        self.write("ruff.toml", b'[lint]\nignore = ["ALL"]\n')
        arguments = ("candidate", "--tree", str(self.repo), "--path", "selected.py")
        self.assertIn("PASS (1 Python files)", self.check(*arguments))
        self.write("selected.py", BAD, stage=False)
        self.assertIn("F401", self.check(*arguments, expected=1))

    def test_candidate_requires_explicit_existing_safe_regular_paths(self):
        self.write("a.py")
        for path in (
            "../escape.py",
            "/absolute.py",
            "./a.py",
            "missing.py",
            ".git/config",
        ):
            self.check(
                "candidate", "--tree", str(self.repo), "--path", path, expected=2
            )
        self.check("candidate", "--tree", str(self.repo), expected=2)
        (self.repo / "linked").symlink_to(self.root, target_is_directory=True)
        self.check(
            "candidate", "--tree", str(self.repo), "--path", "linked/a.py", expected=2
        )

    def test_no_repository_index_worktree_or_cache_mutations(self):
        self.write("a.py")
        self.commit()
        self.write("a.py", BAD)
        self.write("a.py", GOOD, stage=False)
        index = self.repo / ".git" / "index"
        before_index = index.read_bytes()
        before_index_stat = index.stat()
        before_files = {
            path.relative_to(self.repo): path.read_bytes()
            for path in self.repo.rglob("*")
            if path.is_file()
        }
        self.check("index", expected=1)
        self.assertEqual(index.read_bytes(), before_index)
        self.assertEqual(index.stat().st_mtime_ns, before_index_stat.st_mtime_ns)
        after_files = {
            path.relative_to(self.repo): path.read_bytes()
            for path in self.repo.rglob("*")
            if path.is_file()
        }
        self.assertEqual(before_files, after_files)


if __name__ == "__main__":
    unittest.main()
