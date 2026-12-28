from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile


SCRIPT = Path(__file__).resolve().parents[1] / "deploy/linux/release.py"
SPEC = importlib.util.spec_from_file_location("linux_release", SCRIPT)
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_invalid_bundle_does_not_create_a_release(self):
        path = self.root / "candidate.zip"
        wheel = "baychronicle-0.2.0-py3-none-any.whl"
        with ZipFile(path, "w") as bundle:
            bundle.writestr("manifest.json", json.dumps({
                "format": 1, "commit": "a" * 40, "wheel": wheel, "sha256": "a" * 64,
            }))
            for name in release.RELEASE_FILES | {wheel, "tests/test_fixture.py", "../escaped"}:
                bundle.writestr(name, "")
        install_root = self.root / "install"
        with self.assertRaisesRegex(release.ReleaseError, "Bundle SHA-256 mismatch"):
            release.stage(path, "b" * 64, install_root)
        with self.assertRaisesRegex(release.ReleaseError, "Unexpected bundle contents"):
            release.stage(path, release.sha256(path), install_root)
        self.assertFalse(install_root.exists())

    def test_install_failure_removes_only_the_new_release(self):
        path = self.root / "candidate.zip"
        wheel = self.root / "baychronicle-0.2.0-py3-none-any.whl"
        wheel.write_bytes(b"fixture")
        commit = "a" * 40
        with ZipFile(path, "w") as bundle:
            bundle.writestr("manifest.json", json.dumps({
                "format": 1, "commit": commit, "wheel": wheel.name, "sha256": release.sha256(wheel),
            }))
            bundle.write(wheel, wheel.name)
            for name in release.RELEASE_FILES | {"tests/test_fixture.py"}:
                bundle.writestr(name, "")
        prior = self.root / ("release-" + "b" * 40)
        prior.mkdir()
        with patch.object(release, "uv_path", return_value="uv"), patch.object(
            release, "run", side_effect=release.ReleaseError("fixture failure"),
        ):
            with self.assertRaisesRegex(release.ReleaseError, "fixture failure"):
                release.stage(path, release.sha256(path), self.root)
        self.assertTrue(prior.is_dir())
        self.assertFalse((self.root / f"release-{commit}").exists())

    def test_failed_promotion_restores_both_links_and_verifies_recovery(self):
        old, new = (self.root / f"release-{name}" for name in ("old", "new"))
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        probe = self.root / "probe"
        probe.touch(mode=0o700)
        for version in (old, new):
            (version / ".venv/bin").mkdir(parents=True)
            for name in release.COMMANDS:
                (version / ".venv/bin" / name).touch(mode=0o700)
        for name in release.COMMANDS:
            (bin_dir / name).symlink_to(old / ".venv/bin" / name)
        observed = []

        def verify(_, version):
            observed.append(version)
            for name in release.COMMANDS:
                self.assertEqual((bin_dir / name).readlink(), version / ".venv/bin" / name)
            if version == new:
                raise release.ReleaseError("fixture readiness failure")

        with patch.object(release, "restart_and_verify", side_effect=verify):
            with self.assertRaisesRegex(release.ReleaseError, "previous release was restored"):
                release.promote(new, bin_dir, probe)
        self.assertEqual(observed, [new, old])
        with (patch.object(release, "restart_and_verify") as restart,
              patch.object(release, "verify_running") as check,
              redirect_stdout(io.StringIO())):
            release.promote(old, bin_dir, probe)
            restart.assert_not_called()
            check.assert_called_once_with(probe, old)
