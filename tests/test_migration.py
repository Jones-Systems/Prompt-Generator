import errno
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from prompt_generator import migration
from prompt_generator.migration import (
    MigrationCollisionError,
    MigrationError,
    UnsafeMigrationPathError,
    copy_then_verify,
    dry_run_import,
)


class MigrationTests(unittest.TestCase):
    def test_apply_cleans_up_when_temporary_identity_cannot_be_read(self):
        import errno
        import os

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source.txt"
            source.write_bytes(b"sample")
            fd, name = tempfile.mkstemp(dir=root)
            try:
                with (
                    mock.patch.object(tempfile, "mkstemp", return_value=(fd, name)),
                    mock.patch.object(os, "fstat", side_effect=OSError(errno.EIO, "temporary stat failed")),
                    self.assertRaises(OSError) as caught,
                ):
                    copy_then_verify(source, root / "output.txt")
                self.assertEqual(caught.exception.errno, errno.EIO)
                with self.assertRaises(OSError) as closed:
                    os.fstat(fd)
                self.assertEqual(closed.exception.errno, errno.EBADF)
                self.assertEqual(list(root.iterdir()), [source])
            finally:
                try:
                    os.close(fd)
                except OSError as exc:
                    if exc.errno != errno.EBADF:
                        raise

    def test_macos_system_alias_paths_are_normalized(self):
        import sys

        for root in ("tmp", "var", "etc"):
            with self.subTest(root=root), mock.patch.object(sys, "platform", "darwin"):
                alias = Path("/") / root
                with mock.patch.object(Path, "readlink", return_value=Path("private") / root):
                    path = migration._reject_symlink_components(alias / "example.json")
                self.assertEqual(path, Path("/private") / root / "example.json")

    def test_macos_unexpected_root_link_is_still_refused(self):
        import stat
        import sys
        from types import SimpleNamespace

        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(Path, "readlink", return_value=Path("unexpected")),
            mock.patch.object(Path, "lstat", return_value=SimpleNamespace(st_mode=stat.S_IFLNK)),
            self.assertRaisesRegex(UnsafeMigrationPathError, "symlink"),
        ):
            migration._reject_symlink_components(Path("/tmp/example.json"))

    def test_dry_run_then_copy_preserves_source_and_verifies(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root).resolve() / "source"
            destination = Path(root).resolve() / "destination"
            source.mkdir()
            original = b'{"prompt_id":"prj_00000000000000000000000000000001:A1","revision":1}\n'
            (source / "prompt.json").write_bytes(original)
            report = dry_run_import(source, destination)
            self.assertTrue(report.ok)
            self.assertFalse(destination.exists())
            applied = copy_then_verify(source, destination)
            self.assertTrue(applied.verified)
            self.assertEqual((source / "prompt.json").read_bytes(), original)
            self.assertEqual((destination / "prompt.json").read_bytes(), original)

    def test_different_existing_target_is_reported_and_not_overwritten(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root).resolve() / "source"
            destination = Path(root).resolve() / "destination"
            source.mkdir()
            destination.mkdir()
            (source / "payload.txt").write_text("source", encoding="utf-8")
            (destination / "payload.txt").write_text("other", encoding="utf-8")
            report = dry_run_import(source, destination)
            self.assertFalse(report.ok)
            with self.assertRaises(MigrationCollisionError):
                copy_then_verify(source, destination)
            self.assertEqual((destination / "payload.txt").read_text(encoding="utf-8"), "other")

    def test_single_file_destination_preserves_explicit_rename(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root).resolve()
            source = root_path / "source.txt"
            destination = root_path / "renamed.txt"
            source.write_bytes(b"source")

            plan = dry_run_import(source, destination)
            applied = copy_then_verify(source, destination, plan=plan)

            self.assertTrue(applied.verified)
            self.assertEqual(destination.read_bytes(), b"source")
            self.assertEqual(source.read_bytes(), b"source")

    def test_symlink_component_is_rejected_without_following_escape(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root).resolve()
            source = root_path / "source"
            outside = root_path / "outside"
            source.mkdir()
            outside.mkdir()
            (source / "payload.txt").write_bytes(b"source")
            linked_destination = root_path / "linked-destination"
            linked_destination.symlink_to(outside, target_is_directory=True)

            with self.assertRaises(UnsafeMigrationPathError):
                dry_run_import(source, linked_destination / "payload.txt")
            self.assertFalse((outside / "payload.txt").exists())

    def test_apply_uses_exact_plan_without_recomputing(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root).resolve()
            source = root_path / "source"
            destination = root_path / "destination"
            source.mkdir()
            (source / "payload.txt").write_bytes(b"source")
            plan = dry_run_import(source, destination)

            with mock.patch.object(migration, "dry_run_import", side_effect=AssertionError("recomputed")):
                applied = copy_then_verify(source, destination, plan=plan)
            self.assertTrue(applied.verified)
            self.assertEqual((destination / "payload.txt").read_bytes(), b"source")

    def test_source_mutation_after_plan_is_rejected_before_publication(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root).resolve()
            source = root_path / "source"
            destination = root_path / "destination"
            source.mkdir()
            payload = source / "payload.txt"
            payload.write_bytes(b"before")
            plan = dry_run_import(source, destination)
            payload.write_bytes(b"after")

            with self.assertRaises(MigrationError):
                copy_then_verify(source, destination, plan=plan)
            self.assertFalse(destination.exists())

    def test_new_source_file_after_plan_is_rejected_before_publication(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root).resolve()
            source = root_path / "source"
            destination = root_path / "destination"
            source.mkdir()
            (source / "payload.txt").write_bytes(b"source")
            plan = dry_run_import(source, destination)
            (source / "new.txt").write_bytes(b"new")

            with self.assertRaises(MigrationError):
                copy_then_verify(source, destination, plan=plan)
            self.assertFalse(destination.exists())

    def test_race_collision_never_clobbers_competing_target(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root).resolve()
            source = root_path / "source"
            destination = root_path / "destination"
            source.mkdir()
            (source / "payload.txt").write_bytes(b"source")
            plan = dry_run_import(source, destination)
            destination.mkdir()

            publish = migration._publish_no_clobber

            def race(temporary: Path, target: Path) -> bool:
                target.write_bytes(b"racer")
                return publish(temporary, target)

            with mock.patch.object(migration, "_publish_no_clobber", side_effect=race):
                with self.assertRaises(MigrationCollisionError):
                    copy_then_verify(source, destination, plan=plan)
            self.assertEqual((destination / "payload.txt").read_bytes(), b"racer")
            self.assertEqual([path.name for path in destination.iterdir()], ["payload.txt"])

    def test_documented_unsafe_sources_and_targets_fail_closed(self):
        document = b'{"prompt_id":"prj_00000000000000000000000000000001:A1","revision":1}\n'
        for case in ("malformed-json", "duplicate-identity", "hardlinked-target", "source-symlink"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as root:
                root_path = Path(root).resolve()
                source = root_path / "source"
                destination = root_path / "destination"
                source.mkdir()
                destination.mkdir()
                (source / "a.json").write_bytes(document)
                if case == "malformed-json":
                    (source / "b.json").write_bytes(b'{"prompt_id":')
                elif case == "duplicate-identity":
                    (source / "b.json").write_bytes(document)
                elif case == "hardlinked-target":
                    (destination / "a.json").write_bytes(document)
                    (root_path / "other.json").hardlink_to(destination / "a.json")
                else:
                    (root_path / "outside.txt").write_bytes(b"outside")
                    (source / "b.txt").symlink_to(root_path / "outside.txt")
                before = sorted(destination.iterdir())
                with self.assertRaises(MigrationError):
                    copy_then_verify(source, destination)
                self.assertEqual(sorted(destination.iterdir()), before)

    def test_unreadable_source_directory_stops_the_plan(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root).resolve() / "source"
            (source / "locked").mkdir(parents=True)
            (source / "a.txt").write_bytes(b"a")
            (source / "locked" / "b.txt").write_bytes(b"b")
            real_scandir = os.scandir

            def scandir(path):
                if Path(path).name == "locked":
                    raise PermissionError(errno.EACCES, "Permission denied", str(path))
                return real_scandir(path)

            # A mock keeps the check meaningful when the suite runs as root.
            with mock.patch.object(os, "scandir", side_effect=scandir):
                with self.assertRaisesRegex(MigrationError, "cannot read source directory.*locked"):
                    dry_run_import(source, Path(root).resolve() / "destination")

    def test_destination_inside_source_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root).resolve() / "source"
            source.mkdir()
            (source / "a.txt").write_bytes(b"a")
            with self.assertRaises(UnsafeMigrationPathError):
                dry_run_import(source, source / "out")
            self.assertEqual([item.name for item in source.iterdir()], ["a.txt"])
            for accepted in (source, Path(root).resolve() / "source-copy"):
                self.assertTrue(copy_then_verify(source, accepted).verified)

    def test_target_inside_source_is_rejected_when_planning_and_applying(self):
        with tempfile.TemporaryDirectory() as root:
            destination = Path(root).resolve() / "project"
            source = destination / "prompts"
            (source / "prompts").mkdir(parents=True)
            (source / "prompts" / "x.txt").write_bytes(b"x")
            with self.assertRaises(UnsafeMigrationPathError):
                dry_run_import(source, destination)
            with mock.patch.object(migration, "_reject_target_in_source"):
                plan = dry_run_import(source, destination)
            with self.assertRaises(UnsafeMigrationPathError):
                copy_then_verify(source, destination, plan=plan)
            self.assertFalse((source / "x.txt").exists())

    def test_non_positive_revision_is_an_error_only_for_a_prompt(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root).resolve() / "source"
            source.mkdir()
            (source / "config.json").write_bytes(b'{"name":"config","revision":0}\n')
            report = dry_run_import(source, Path(root).resolve() / "destination")
            self.assertTrue(report.ok)
            self.assertNotIn("revision", report.to_dict()["items"][0])
            (source / "prompt.json").write_bytes(b'{"prompt_id":"synthetic:A1","revision":0}\n')
            report = dry_run_import(source, Path(root).resolve() / "destination")
            self.assertFalse(report.ok)
            self.assertEqual(report.collisions[0].error, "revision is not a positive integer")

    def test_concurrent_apply_link_window_is_not_a_hard_linked_target(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root).resolve() / "source"
            destination = Path(root).resolve() / "destination"
            source.mkdir()
            (source / "a.txt").write_bytes(b"a")
            copy_then_verify(source, destination)
            other = destination / ".migration-other"
            os.link(destination / "a.txt", other)
            with mock.patch.object(migration.time, "sleep", side_effect=lambda _: other.unlink()):
                applied = copy_then_verify(source, destination)
            self.assertEqual([item.action for item in applied.items], ["unchanged"])
            os.link(destination / "a.txt", other)
            with mock.patch.object(migration.time, "sleep"):
                with self.assertRaisesRegex(UnsafeMigrationPathError, "hard-linked"):
                    dry_run_import(source, destination)

    def test_ambiguous_absolute_path_is_refused_during_planning(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory).resolve() / "source"
            source.mkdir()
            (source / "sample.txt").write_bytes(b"sample")
            with self.assertRaises(UnsafeMigrationPathError):
                dry_run_import(source, "/" + str(source / "destination"))

    def test_destination_retry_requires_the_original_regular_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "target"
            target.touch()
            linked = root / "linked"
            linked.hardlink_to(target)
            other = root / "other"
            other.touch()
            alias = root / "alias"
            alias.symlink_to(other)
            for observation in (other.lstat(), alias.lstat()):
                with self.subTest(mode=observation.st_mode):
                    real_lstat = Path.lstat
                    sleep = mock.Mock()

                    def observed(path):
                        return observation if path == target and sleep.called else real_lstat(path)

                    with mock.patch.object(migration.time, "sleep", sleep), mock.patch.object(Path, "lstat", observed):
                        with self.assertRaises(UnsafeMigrationPathError):
                            migration._safe_target(root, target)

    def test_empty_detected_identity_makes_plan_invalid(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source.json"
            source.write_bytes(b'{"prompt_id":"","revision":1}\n')
            report = dry_run_import(source, root / "destination.json")
            self.assertFalse(report.ok)
            self.assertIsNone(report.items[0].identity)

    def test_destination_retry_rejects_a_same_inode_content_change(self):
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "target"
            target.write_bytes(b"sample")
            (root / "linked").hardlink_to(target)
            original = target.lstat()
            real_lstat = Path.lstat
            for changed in ("st_size", "st_mtime_ns"):
                with self.subTest(changed=changed):
                    observation = {name: getattr(original, name) for name in (
                        "st_mode", "st_nlink", "st_ino", "st_dev", "st_size", "st_mtime_ns",
                    )}
                    observation["st_nlink"] = 1
                    observation[changed] += 1
                    sleep = mock.Mock()

                    def observed(path):
                        return SimpleNamespace(**observation) if path == target and sleep.called else real_lstat(path)

                    with mock.patch.object(migration.time, "sleep", sleep), mock.patch.object(Path, "lstat", observed):
                        with self.assertRaisesRegex(UnsafeMigrationPathError, "changed"):
                            migration._safe_target(root, target)


    def test_apply_refuses_when_no_no_replace_method_is_supported(self):
        from prompt_generator import integrity

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source.txt"
            source.write_bytes(b"sample")
            target = root / "destination.txt"
            with (
                mock.patch.object(os, "link", side_effect=OSError(errno.ENOTSUP, "unsupported link")),
                mock.patch.object(integrity, "_rename_noreplace", return_value=False),
                self.assertRaisesRegex(MigrationError, "without replacement"),
            ):
                copy_then_verify(source, target)
            self.assertEqual(list(root.iterdir()), [source])
            self.assertEqual(source.read_bytes(), b"sample")


if __name__ == "__main__":
    unittest.main()
