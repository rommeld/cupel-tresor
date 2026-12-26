"""Read-only snapshot checks. Run this file from a trusted checkout with python -I."""

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile


RUFF_VERSION = "0.12.3"
CONFIG = Path(__file__).resolve().with_name("ruff.toml")
GIT_MINIMUM = (2, 31, 0)


class CheckError(Exception):
    """An incomplete or unsafe check, not a rule violation."""


def environment():
    # Do not let caller overrides redirect Git or Ruff output/configuration.
    result = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("GIT_", "RUFF_"))
    }
    # Missing promisor objects must fail without fetching or writing packs.
    # The empty transport allowlist also protects Git versions before
    # GIT_NO_LAZY_FETCH was supported, overriding repo protocol allowances.
    result.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")
    return result


def execute(arguments, cwd, data=None):
    try:
        return subprocess.run(
            arguments,
            cwd=cwd,
            env=environment(),
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except OSError as error:
        raise CheckError("could not execute required tool") from error


def require_ruff(cwd):
    ruff = shutil.which("ruff")
    if not ruff:
        raise CheckError(
            "Ruff is missing; provision quality/requirements.txt separately"
        )
    result = execute([ruff, "--version"], cwd)
    if result.returncode or result.stdout.strip() != f"ruff {RUFF_VERSION}".encode():
        raise CheckError(f"Ruff {RUFF_VERSION} is required; setup is separate")
    return ruff


class Git:
    def __init__(self, repo, cwd):
        self.executable = shutil.which("git")
        if not self.executable:
            raise CheckError("Git >= 2.31 is required for Git snapshot modes")
        result = execute([self.executable, "--version"], cwd)
        match = re.fullmatch(
            rb"git version (\d+)\.(\d+)\.(\d+)(?:[^\n]*)\n?", result.stdout
        )
        if (
            result.returncode
            or not match
            or tuple(map(int, match.groups())) < GIT_MINIMUM
        ):
            raise CheckError("Git >= 2.31 is required for Git snapshot modes")
        self.repo = Path(repo).resolve()
        root = self.run("rev-parse", "--show-toplevel").removesuffix(b"\n")
        if not root:
            raise CheckError("select a non-bare Git worktree with --repo")
        self.repo = Path(os.fsdecode(root))

    def run(self, *arguments):
        result = execute(
            [
                self.executable,
                "--no-optional-locks",
                "--no-replace-objects",
                "-c",
                "core.fsmonitor=false",
                "-C",
                str(self.repo),
                *arguments,
            ],
            self.repo,
        )
        if result.returncode:
            # Git errors can include source contents or untrusted configuration values.
            raise CheckError(
                "Git snapshot read failed; check revisions, index, and repository"
            )
        return result.stdout

    def revision(self, value):
        return (
            self.run("rev-parse", "--verify", "--end-of-options", value + "^{commit}")
            .strip()
            .decode("ascii")
        )

    def snapshot(self, base=None, head=None):
        arguments = [
            "diff",
            "--raw",
            "-z",
            "--no-abbrev",
            "--no-renames",
            "--no-ext-diff",
            "--no-textconv",
            "--ignore-submodules=none",
        ]
        if base is None:
            # Git's cached diff handles unborn HEAD without writing an empty tree.
            arguments.append("--cached")
        else:
            arguments.extend((self.revision(base), self.revision(head)))
        records = self.run(*arguments, "--").split(b"\0")
        if records.pop() != b"" or len(records) % 2:
            raise CheckError("unexpected Git diff response")
        selected = []
        for header, raw_path in zip(records[::2], records[1::2]):
            fields = header.split()
            if len(fields) != 5 or not fields[0].startswith(b":"):
                raise CheckError("unexpected Git diff entry")
            _, mode, _, oid, status = fields
            if status not in (b"A", b"M", b"D", b"T"):
                raise CheckError(
                    "unmerged or unsupported index entry; resolve it first"
                )
            if status == b"D":
                continue
            path = safe_path(os.fsdecode(raw_path))
            if path.suffix not in (".py", ".pyi"):
                continue
            if mode not in (b"100644", b"100755"):
                raise CheckError(f"Python path is not a regular file: {label(path)}")
            if not re.fullmatch(rb"[0-9a-f]{40}|[0-9a-f]{64}", oid):
                raise CheckError("unexpected Git object ID")
            selected.append((path, self.run("cat-file", "blob", oid.decode("ascii"))))
        return selected


def safe_path(value):
    path = PurePosixPath(value)
    if (
        not value
        or "\0" in value
        or path.is_absolute()
        or any(part in ("", ".", "..", ".git") for part in value.split("/"))
    ):
        raise CheckError(
            "scope paths must be normalized repository-relative file paths"
        )
    return path


def label(path):
    return json.dumps(str(path), ensure_ascii=True)


def candidate_snapshot(tree, paths):
    root = Path(tree).resolve(strict=True)
    if not root.is_dir():
        raise CheckError("candidate tree must be a directory")
    selected = []
    for path in sorted({safe_path(value) for value in paths}):
        current = root
        for part in path.parts:
            current = current / part
            if current.is_symlink():
                raise CheckError(
                    f"candidate scope must not traverse symlinks: {label(path)}"
                )
        if not stat.S_ISREG(current.stat().st_mode):
            raise CheckError(
                f"candidate scope must name existing regular files: {label(path)}"
            )
        if path.suffix in (".py", ".pyi"):
            selected.append((path, current.read_bytes()))
    return selected


def check_files(ruff, selected, cwd):
    failed = False
    for path, data in selected:
        common = [
            "--config",
            str(CONFIG),
            "--no-cache",
            "--no-respect-gitignore",
            f"--stdin-filename={path}",
        ]
        lint = execute(
            [ruff, "check", *common, "--no-fix", "--output-format", "json", "-"],
            cwd,
            data,
        )
        if lint.returncode not in (0, 1):
            raise CheckError(f"Ruff lint could not check {label(path)}")
        try:
            diagnostics = json.loads(lint.stdout)
            if not isinstance(diagnostics, list) or bool(diagnostics) != bool(
                lint.returncode
            ):
                raise ValueError
            for diagnostic in diagnostics:
                # Ruff 0.12.3 uses null for parser errors, not a rule identifier.
                code = diagnostic["code"]
                if code is None:
                    code = "invalid-syntax"
                    diagnostic["code"] = code
                location = diagnostic["location"]
                row, column = location["row"], location["column"]
                if (
                    not isinstance(code, str)
                    or not re.fullmatch(r"[A-Z]+[0-9]+|invalid-syntax", code)
                    or type(row) is not int
                    or type(column) is not int
                    or min(row, column) < 1
                ):
                    raise ValueError
                print(f"{label(path)}:{row}:{column}: {code} (lint)")
        except (ValueError, KeyError, TypeError) as error:
            raise CheckError(f"invalid Ruff lint response for {label(path)}") from error
        formatted = execute([ruff, "format", *common, "--check", "-"], cwd, data)
        if formatted.returncode not in (0, 1):
            # Invalid syntax is already an actionable lint failure.
            if not any(item["code"] == "invalid-syntax" for item in diagnostics):
                raise CheckError(f"Ruff format could not check {label(path)}")
        elif formatted.returncode:
            print(f"{label(path)}: FORMAT (run Ruff format locally)")
        failed |= bool(lint.returncode or formatted.returncode)
    return int(failed)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo", default=".", help="Git worktree (default: current directory)"
    )
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser(
        "index", help="compare HEAD to the Git index, including unborn HEAD"
    )
    revisions = modes.add_parser(
        "revisions", help="compare exact base and head commits"
    )
    revisions.add_argument("--base", required=True)
    revisions.add_argument("--head", required=True)
    candidate = modes.add_parser(
        "candidate", help="check explicit existing candidate paths"
    )
    candidate.add_argument("--tree", required=True)
    candidate.add_argument("--path", action="append", required=True)
    args = parser.parse_args(argv)
    try:
        if sys.version_info < (3, 11):
            raise CheckError("Python >= 3.11 is required")
        if args.mode == "index" and "GIT_INDEX_FILE" in os.environ:
            raise CheckError(
                "index mode does not support GIT_INDEX_FILE; "
                "alternate commit indexes require a separate snapshot check"
            )
        with tempfile.TemporaryDirectory(prefix="tresor-quality-") as temporary:
            ruff = require_ruff(temporary)
            if args.mode == "candidate":
                selected = candidate_snapshot(args.tree, args.path)
            else:
                git = Git(args.repo, temporary)
                selected = (
                    git.snapshot()
                    if args.mode == "index"
                    else git.snapshot(args.base, args.head)
                )
            result = check_files(ruff, selected, temporary)
        print(f"quality: {'FAIL' if result else 'PASS'} ({len(selected)} Python files)")
        return result
    except (CheckError, OSError) as error:
        # OSError messages can expose filenames or other untrusted values.
        message = (
            str(error) if isinstance(error, CheckError) else "snapshot file read failed"
        )
        print(f"quality: ERROR: {message}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
