#!/usr/bin/env python3
"""Build a trusted release bundle and promote it on a provisioned Linux host."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import time
from zipfile import BadZipFile, ZipFile


SHA_PATTERN = re.compile(r"[0-9a-f]{40}")
DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}")
WHEEL_PATTERN = re.compile(r"baychronicle-([0-9][a-zA-Z0-9_.]*)-py3-none-any\.whl")
TEST_PATTERN = re.compile(r"tests/test_\w+\.py")
RELEASE_FILES = {"LICENSE", "README.md", "pyproject.toml", "uv.lock", "deploy/linux/release.py"}
COMMANDS = ("baychronicle", "baychronicle-mcp")
UNITS = ("baychronicle-mcp.service", "baychronicle-chatgpt-tunnel.service")


class ReleaseError(Exception):
    """A release preflight, installation, or health check failed."""


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run(*args, cwd=None, timeout=120, capture=False):
    return subprocess.run(args, cwd=cwd, timeout=timeout, check=True, text=capture,
                          stdout=subprocess.PIPE if capture else None).stdout


def uv_path():
    executable = shutil.which("uv") or Path.home() / ".local/bin/uv"
    if not os.access(executable, os.X_OK):
        raise ReleaseError("uv is required")
    return executable


def build(revision, output):
    root = Path(__file__).resolve().parents[2]
    commit = run("git", "rev-parse", "--verify", "--end-of-options", revision + "^{commit}",
                 cwd=root, capture=True).strip()
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as directory:
        checkout = Path(directory) / "source"
        checkout.mkdir()
        archive = subprocess.check_output(["git", "archive", commit], cwd=root, timeout=60)
        with tarfile.open(fileobj=io.BytesIO(archive)) as source:
            source.extractall(checkout, filter="data")
        wheel_dir = Path(directory) / "wheel"
        run(uv_path(), "build", "--wheel", "--out-dir", wheel_dir, checkout)
        wheels = list(wheel_dir.glob("*.whl"))
        if len(wheels) != 1 or not WHEEL_PATTERN.fullmatch(wheels[0].name):
            raise ReleaseError("Expected one platform-independent BayChronicle wheel")
        wheel = wheels[0]
        manifest = {"format": 1, "commit": commit, "wheel": wheel.name, "sha256": sha256(wheel)}
        destination = output / f"baychronicle-{commit}.zip"
        files = sorted(RELEASE_FILES | {
            file.relative_to(checkout).as_posix() for file in (checkout / "tests").glob("test_*.py")
        })
        with TemporaryDirectory(dir=output) as staging:
            candidate = Path(staging) / destination.name
            with ZipFile(candidate, "w") as bundle:
                bundle.writestr("manifest.json", json.dumps(manifest, sort_keys=True) + "\n")
                bundle.write(wheel, wheel.name)
                for relative in files:
                    bundle.write(checkout / relative, relative)
            os.replace(candidate, destination)
        digest = sha256(destination)
        destination.with_suffix(".sha256").write_text(f"{digest}  {destination.name}\n", encoding="utf-8")
    print(f"{digest}  {destination}")


def bundle_manifest(bundle):
    names = bundle.namelist()
    if len(names) != len(set(names)) or "manifest.json" not in names:
        raise ReleaseError("Invalid bundle file list")
    manifest = json.loads(bundle.read("manifest.json"))
    if not isinstance(manifest, dict) or manifest.get("format") != 1:
        raise ReleaseError("Unsupported bundle format")
    commit, wheel, digest = (manifest.get(key) for key in ("commit", "wheel", "sha256"))
    if not (isinstance(commit, str) and SHA_PATTERN.fullmatch(commit)
            and isinstance(wheel, str) and WHEEL_PATTERN.fullmatch(wheel)
            and isinstance(digest, str) and DIGEST_PATTERN.fullmatch(digest)):
        raise ReleaseError("Invalid release manifest")
    required = RELEASE_FILES | {"manifest.json", wheel}
    extra = set(names) - required
    if not required.issubset(names) or not extra or not all(TEST_PATTERN.fullmatch(name) for name in extra):
        raise ReleaseError("Unexpected bundle contents")
    return manifest


@contextmanager
def deployment_lock(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / ".deploy.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ReleaseError("A BayChronicle release is already in progress") from None
        yield


def verify_release(release, commit):
    if (release.is_symlink() or not release.is_dir()
            or (release / "RELEASE_COMMIT").read_text().strip() != commit
            or any(not os.access(release / ".venv/bin" / name, os.X_OK) for name in COMMANDS)):
        raise ReleaseError("The selected release is incomplete")


def stage(bundle_path, expected_digest, root):
    with bundle_path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != expected_digest:
            raise ReleaseError("Bundle SHA-256 mismatch")
        source.seek(0)
        with ZipFile(source) as bundle:
            manifest = bundle_manifest(bundle)
            commit = manifest["commit"]
            release = root / f"release-{commit}"
            wheel = release / manifest["wheel"]
            if release.is_symlink():
                raise ReleaseError("Release directory is a symlink")
            if release.exists():
                verify_release(release, commit)
                if ((release / "BUNDLE_SHA256").read_text().strip() != expected_digest
                        or sha256(wheel) != manifest["sha256"]):
                    raise ReleaseError("The commit already has a different staged bundle")
                return release
            release.mkdir(mode=0o700)
            try:
                bundle.extractall(release)
                if sha256(wheel) != manifest["sha256"]:
                    raise ReleaseError("Wheel SHA-256 mismatch")
                uv = uv_path()
                run(uv, "sync", "--locked", "--no-install-project", "--python", "3.12", cwd=release)
                python = release / ".venv/bin/python"
                run(uv, "pip", "install", "--python", python, "--no-deps", wheel, cwd=release)
                run(python, "-m", "unittest", "discover", "-s", "tests", "-q", cwd=release)
                (release / "BUNDLE_SHA256").write_text(expected_digest + "\n")
                (release / "RELEASE_COMMIT").write_text(commit + "\n")
            except BaseException:
                shutil.rmtree(release)
                raise
    return release


def switch_links(bin_dir, targets):
    with TemporaryDirectory(dir=bin_dir) as directory:
        staging = Path(directory)
        for name, target in targets.items():
            (staging / name).symlink_to(target)
        for name in targets:
            os.replace(staging / name, bin_dir / name)


def verify_running(probe, release):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        states = [json.loads(run(probe, component, timeout=12, capture=True))
                  for component in ("backend", "tunnel")]
        if all(state.get("ready") is True and state.get("active") == "active"
               and state.get("enabled") == "enabled" for state in states):
            pid = int(run("systemctl", "--user", "show", "-p", "MainPID", "--value",
                          UNITS[0], timeout=5, capture=True))
            executable = Path(os.fsdecode(Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0", 1)[0]))
            if executable.parent == release / ".venv/bin":
                return
            raise ReleaseError("Backend process is not running from the selected release")
        time.sleep(0.5)
    raise ReleaseError("Backend or tunnel readiness check did not pass")


def restart_and_verify(probe, release):
    run("systemctl", "--user", "restart", *UNITS, timeout=35)
    verify_running(probe, release)


def promote(release, bin_dir, probe):
    targets = {name: release / ".venv/bin" / name for name in COMMANDS}
    previous = {name: (bin_dir / name).readlink() for name in COMMANDS}
    if any(not path.is_absolute() or path.parent.name != "bin" or path.parent.parent.name != ".venv"
           or not os.access(path, os.X_OK) for path in previous.values()):
        raise ReleaseError("Both current entry points need executable absolute rollback targets")
    previous_releases = {path.parents[2] for path in previous.values()}
    if len(previous_releases) != 1 or not os.access(probe, os.X_OK):
        raise ReleaseError("Current entry points must share one release and the health probe must be installed")
    previous_release = previous_releases.pop()
    if previous != targets:
        try:
            switch_links(bin_dir, targets)
            restart_and_verify(probe, release)
        except BaseException as original:
            try:
                switch_links(bin_dir, previous)
                restart_and_verify(probe, previous_release)
            except Exception as rollback_error:
                raise ReleaseError(f"Promotion failed and rollback could not be verified: {rollback_error}") from original
            raise ReleaseError(f"Promotion failed and previous release was restored: {original}") from original
    else:
        print("Release already selected. Checking readiness.")
        verify_running(probe, release)
    print(f"Active {release.name}; prior {previous_release.name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("build")
    prepare.add_argument("revision")
    prepare.add_argument("--output", type=Path, default=Path("dist/release"))
    deploy = commands.add_parser("deploy")
    deploy.add_argument("bundle", type=Path)
    deploy.add_argument("--sha256", required=True)
    deploy.add_argument("--stage-only", action="store_true")
    rollback = commands.add_parser("rollback")
    rollback.add_argument("commit")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.command == "build":
            build(args.revision, args.output)
            return 0
        home = Path.home()
        root = home / ".local/share/baychronicle"
        bin_dir = home / ".local/bin"
        probe = home / ".local/libexec/baychronicle-mcp-status"
        with deployment_lock(root):
            if args.command == "deploy":
                if not DIGEST_PATTERN.fullmatch(args.sha256):
                    raise ReleaseError("Provide the expected 64-character lowercase bundle SHA-256")
                release = stage(args.bundle, args.sha256, root)
                verify_release(release, release.name.removeprefix("release-"))
                if args.stage_only:
                    print(f"Staged and tested {release.name}")
                    return 0
            else:
                if not SHA_PATTERN.fullmatch(args.commit):
                    raise ReleaseError("Provide the full 40-character rollback commit")
                release = root / f"release-{args.commit}"
                verify_release(release, args.commit)
            promote(release, bin_dir, probe)
    except (ReleaseError, OSError, ValueError, BadZipFile, subprocess.SubprocessError) as error:
        print(f"Release failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
