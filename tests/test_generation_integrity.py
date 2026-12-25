"""Bounded generation/integrity checks using synthetic public prompts only."""

from __future__ import annotations

import errno
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from prompt_generator import generation
from prompt_generator.catalog import PromptCatalog
from prompt_generator.cli import _dispatch_ledger_lock
from prompt_generator.generation import (
    BEGIN_MARKER,
    END_MARKER,
    GenerationBusy,
    GenerationStore,
    RenderError,
    parse_prompt_markdown,
    prompt_payload_bytes,
    render_prompt,
)
from prompt_generator.contracts import canonical_json_bytes, canonical_json_loads
from prompt_generator.integrity import IntegrityError, atomic_write_bytes, fsync_directory, payload_and_file_integrity
from prompt_generator.identity import project_id_from_seed, qualify_prompt_id
from prompt_generator.paths import PathSafetyError, rooted_path, safe_relative_path


PROJECT = project_id_from_seed("generation-integrity-synthetic")


def prompt(local_id: str = "A1", revision: int = 1, **changes):
    document = {
        "schema_version": 1,
        "kind": "prompt",
        "prompt_id": qualify_prompt_id(PROJECT, local_id),
        "local_id": local_id,
        "revision": revision,
        "workflow": "implementation",
        "title": "Synthetic `` implementation",
        "outcome": {"summary": "Produce a bounded artifact", "success_criteria": ["Artifact is checked"]},
        "scope": {"included": ["Synthetic inputs"], "excluded": ["Live private values"]},
        "authority": {"required": ["Task authorization"], "forbidden": ["Deployment"]},
        "freshness": {"source_revision": "synthetic-1", "checked_at": "2026-01-01T00:00:00Z"},
        "dependencies": {"requires": [], "gates": []},
        "ownership": {"accountable": "synthetic-owner", "writer_scope": ["src/"]},
        "outputs": {"artifacts": ["artifact"], "formats": ["markdown"]},
        "verification": {"checks": ["generation-integrity"]},
        "continuity": {"checkpoint": "save state", "recovery": "resume from state"},
        "finish_line": {"criteria": ["checked"], "owner": "synthetic-owner"},
        "reporting": {"fields": ["summary"]},
        "lineage": {},
        "aliases": [],
        "intentional_gaps": [],
        "repository_bindings": [],
        "provenance": {"source": "synthetic", "source_revision": "synthetic-1", "imported": False},
    }
    document.update(changes)
    return document


class RenderingTests(unittest.TestCase):
    def test_render_is_canonical_and_round_trips(self):
        raw = render_prompt(prompt())
        self.assertEqual(raw.count(BEGIN_MARKER.encode()), 1)
        self.assertEqual(raw.count(END_MARKER.encode()), 1)
        self.assertEqual(parse_prompt_markdown(raw), prompt())
        self.assertIn(b"```json\n", raw)

    def test_fence_grows_past_payload_backticks(self):
        document = prompt(title="Synthetic ````` implementation")
        raw = render_prompt(document)
        self.assertIn(b"\n``````json\n", raw)
        self.assertEqual(parse_prompt_markdown(raw), document)

    def test_prompt_text_may_mention_document_markers(self):
        for marker in (BEGIN_MARKER, END_MARKER):
            with self.subTest(marker=marker):
                document = prompt(title=f"Explain {marker} to a reader")
                self.assertEqual(parse_prompt_markdown(render_prompt(document)), document)

    def test_prompt_text_cannot_add_a_marker_line(self):
        for separator in ("\u2028", "\u2029", "\x85"):
            document = prompt(outcome={"summary": f"a{separator}{END_MARKER}{separator}b", "success_criteria": ["checked"]})
            with self.subTest(separator=separator), self.assertRaisesRegex(RenderError, document["prompt_id"]):
                render_prompt(document)

    def test_malformed_markers_and_fences_are_rejected(self):
        raw = render_prompt(prompt())
        with self.assertRaises(RenderError):
            parse_prompt_markdown(raw.replace(b"<!-- prompt-generator:end -->", b"<!-- prompt-generator:end -->\n<!-- prompt-generator:end -->", 1))
        with self.assertRaises(RenderError):
            parse_prompt_markdown(raw.replace(b"```json\n", b"``json\n", 1))


class PathTests(unittest.TestCase):
    def test_public_writer_uses_the_bound_macos_alias(self):
        from unittest import mock

        from prompt_generator import integrity

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            actual = root / "private-tmp"
            actual.mkdir()
            alias = root / "system-tmp"
            alias.symlink_to(actual, target_is_directory=True)

            def bind_system_alias(path):
                return actual / path.relative_to(alias) if path.is_relative_to(alias) else path

            with mock.patch.object(integrity, "_macos_root_alias", side_effect=bind_system_alias, create=True):
                integrity.atomic_write_bytes(alias / "output", b"sample")
                with self.assertRaisesRegex(PathSafetyError, "parent traversal"):
                    integrity.atomic_write_bytes(alias / ".." / "other", b"sample")
            self.assertEqual((actual / "output").read_bytes(), b"sample")
            self.assertFalse((root / "other").exists())

    def test_atomic_write_cleans_up_when_temporary_identity_cannot_be_read(self):
        import errno
        import os
        from unittest import mock

        from prompt_generator import integrity

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            fd, name = tempfile.mkstemp(dir=root)
            try:
                with (
                    mock.patch.object(tempfile, "mkstemp", return_value=(fd, name)),
                    mock.patch.object(os, "fstat", side_effect=OSError(errno.EIO, "temporary stat failed")),
                    self.assertRaises(OSError) as caught,
                ):
                    integrity.atomic_write_bytes(root / "output", b"sample")
                self.assertEqual(caught.exception.errno, errno.EIO)
                with self.assertRaises(OSError) as closed:
                    os.fstat(fd)
                self.assertEqual(closed.exception.errno, errno.EBADF)
                self.assertEqual(list(root.iterdir()), [])
            finally:
                try:
                    os.close(fd)
                except OSError as exc:
                    if exc.errno != errno.EBADF:
                        raise

    def test_atomic_write_rechecks_ancestors_after_staging(self):
        import os
        import stat
        from types import SimpleNamespace
        from unittest import mock

        from prompt_generator.integrity import atomic_write_bytes

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            parent = root / "output"
            parent.mkdir()
            target = parent / "sample"
            lstat = Path.lstat
            with mock.patch.object(os, "fsync", wraps=os.fsync) as flush:
                def observed(path):
                    if path == parent and flush.called:
                        return SimpleNamespace(st_mode=stat.S_IFLNK)
                    return lstat(path)

                with mock.patch.object(Path, "lstat", observed):
                    with self.assertRaisesRegex(PathSafetyError, "not a real directory"):
                        atomic_write_bytes(target, b"sample")
            self.assertFalse(target.exists())
            self.assertEqual(list(parent.iterdir()), [])

    def test_new_output_uses_native_no_replace_rename_if_links_are_unsupported(self):
        import errno
        import os
        from unittest import mock

        from prompt_generator import integrity

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory).resolve() / "output"
            link = os.link

            def publish(source, destination):
                link(source, destination)
                source.unlink()
                return True

            with (
                mock.patch.object(os, "link", side_effect=OSError(errno.EOPNOTSUPP, "unsupported link")),
                mock.patch.object(integrity, "_rename_noreplace", side_effect=publish) as rename,
            ):
                integrity.atomic_write_bytes(target, b"sample")
            rename.assert_called_once()
            self.assertEqual(target.read_bytes(), b"sample")

    def test_atomic_write_falls_back_to_replace_and_cleans_up_failed_temporary(self):
        import errno
        import os
        from unittest import mock

        from prompt_generator import integrity

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with (
                mock.patch.object(os, "link", side_effect=OSError(errno.EPERM, "unsupported link")),
                mock.patch.object(integrity, "_rename_noreplace", return_value=False),
            ):
                target = root / "output"
                integrity.atomic_write_bytes(target, b"sample")
                self.assertEqual(target.read_bytes(), b"sample")
                with mock.patch.object(os, "replace", side_effect=OSError(errno.EIO, "publication failure")):
                    with self.assertRaises(OSError):
                        integrity.atomic_write_bytes(root / "failed", b"sample")
            self.assertEqual(list(root.iterdir()), [target])

    def test_traversal_and_ambiguous_components_are_rejected(self):
        with self.assertRaises(PathSafetyError):
            safe_relative_path("../outside")
        with self.assertRaises(PathSafetyError):
            safe_relative_path("a\\b")
        with self.assertRaises(PathSafetyError):
            safe_relative_path("e\u0301")
        for reserved in ("CON", "nul.txt", "a/Lpt1"):
            with self.subTest(reserved=reserved), self.assertRaises(PathSafetyError):
                safe_relative_path(reserved)

    def test_linked_output_targets_are_never_replaced(self):
        for link in (Path.symlink_to, Path.hardlink_to):
            with self.subTest(link=link.__name__), tempfile.TemporaryDirectory() as directory:
                original = Path(directory).resolve() / "original"
                original.write_bytes(b"original")
                target = Path(directory).resolve() / "target"
                link(target, original)
                with self.assertRaises(PathSafetyError):
                    atomic_write_bytes(target, b"replaced", replace=True)
                self.assertEqual(target.read_bytes(), b"original")

    def test_interrupted_write_leaves_no_temporary(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory).resolve() / "target"
            target.write_bytes(b"original")
            with mock.patch.object(os, "fsync", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    atomic_write_bytes(target, b"replaced", replace=True)
            self.assertEqual([item.name for item in Path(directory).resolve().iterdir()], ["target"])
            self.assertEqual(target.read_bytes(), b"original")

    def test_published_write_succeeds_when_the_directory_cannot_be_opened(self):
        real_open = os.open

        def no_directory(path, flags, *args, **kwargs):
            if Path(path).is_dir():
                raise PermissionError(errno.EACCES, "Permission denied", str(path))
            return real_open(path, flags, *args, **kwargs)

        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(os, "open", side_effect=no_directory):
                atomic_write_bytes(Path(directory).resolve() / "target", b"written")
                store = GenerationStore(Path(directory).resolve() / "generated")
                result = store.publish(PromptCatalog([prompt()]))
            self.assertEqual((Path(directory).resolve() / "target").read_bytes(), b"written")
            self.assertEqual(store.read_current().generation_id, result.generation_id)

    def test_directory_flush_propagates_io_errors(self):
        with mock.patch.object(os, "open", side_effect=OSError(errno.EIO, "directory I/O error")):
            with self.assertRaises(OSError) as caught:
                fsync_directory(Path("sample"))
        self.assertEqual(caught.exception.errno, errno.EIO)

    def test_new_output_propagates_a_no_clobber_conflict(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with mock.patch.object(os, "link", side_effect=FileExistsError(errno.EEXIST, "name already in use")):
                with self.assertRaises(FileExistsError):
                    atomic_write_bytes(root / "output", b"sample")
            self.assertEqual(list(root.iterdir()), [])

    def test_replacement_rechecks_metadata_after_writing_the_temporary(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory).resolve() / "output"
            target.write_bytes(b"original")
            prior = target.stat()
            real_fsync = os.fsync

            def flush_and_update_timestamp(fd):
                real_fsync(fd)
                os.utime(target, ns=(prior.st_atime_ns, prior.st_mtime_ns + 1_000_000_000))

            with mock.patch.object(os, "fsync", side_effect=flush_and_update_timestamp):
                with self.assertRaisesRegex(IntegrityError, "output changed"):
                    atomic_write_bytes(target, b"replacement", replace=True, expected=b"original")
            self.assertEqual(target.read_bytes(), b"original")
            self.assertEqual(list(Path(directory).resolve().iterdir()), [target])

    def test_atomic_output_accepts_platforms_without_optional_open_flags(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory).resolve() / "output"
            with mock.patch.dict(os.__dict__):
                os.__dict__.pop("O_NOFOLLOW", None)
                os.__dict__.pop("O_DIRECTORY", None)
                atomic_write_bytes(target, b"first")
                atomic_write_bytes(target, b"second", replace=True, expected=b"first")
            self.assertEqual(target.read_bytes(), b"second")

    def test_symlink_escape_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            outside = root / "outside"
            outside.mkdir()
            (root / "link").symlink_to(outside, target_is_directory=True)
            with self.assertRaises(PathSafetyError):
                rooted_path(root, "link/file")


class SnapshotTests(unittest.TestCase):
    def test_temporary_current_is_removed_if_its_directory_flush_fails(self):
        import errno
        from unittest import mock

        from prompt_generator import integrity

        with tempfile.TemporaryDirectory() as directory:
            store = GenerationStore(Path(directory).resolve())
            with (
                mock.patch.object(integrity, "fsync_directory", side_effect=OSError(errno.EIO, "directory flush failed")),
                self.assertRaises(OSError) as caught,
            ):
                store._publish_current("a" * 64)
            self.assertEqual(caught.exception.errno, errno.EIO)
            self.assertFalse(store.current_path.exists())
            self.assertEqual(list(store.root.glob(".CURRENT.tmp-*")), [])

    @staticmethod
    def _make_snapshot_writable(snapshot: Path) -> None:
        os.chmod(snapshot, 0o755)
        for path in snapshot.rglob("*"):
            os.chmod(path, 0o755 if path.is_dir() else 0o644)

    def test_publish_check_and_manifest_index_are_exact(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog = PromptCatalog([prompt()])
            store = GenerationStore(directory)
            result = store.publish(catalog)
            self.assertTrue(result.snapshot.is_dir())
            self.assertEqual(store.read_current().generation_id, result.generation_id)
            self.assertTrue(store.check(catalog).valid)
            self.assertFalse(store.check(catalog).stale)
            manifest = (result.snapshot / "manifest.json").read_bytes()
            index = (result.snapshot / "index.json").read_bytes()
            self.assertEqual(parse_prompt_markdown((result.snapshot / "prompts" / PROJECT / "A1" / "r1.md").read_bytes()), prompt())
            self.assertEqual(__import__("prompt_generator.contracts", fromlist=["canonical_json_loads"]).canonical_json_loads(manifest)["files"], __import__("prompt_generator.contracts", fromlist=["canonical_json_loads"]).canonical_json_loads(index)["files"])

    def test_second_generation_is_byte_identical_in_any_record_order(self):
        def tree(root):
            return {str(path.relative_to(root)): path.read_bytes() for path in sorted(Path(root).rglob("*")) if path.is_file()}

        records = [prompt(), prompt(revision=2), prompt("B1")]
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            store = GenerationStore(first)
            store.publish(PromptCatalog(records))
            expected = tree(first)
            store.publish(PromptCatalog(records))
            self.assertEqual(tree(first), expected)
            GenerationStore(second).publish(PromptCatalog(reversed(records)))
            self.assertEqual(tree(second), expected)

    def test_failed_publication_keeps_prior_current_readable(self):
        write = generation.atomic_write_bytes

        def interrupted(path, data, **options):
            if Path(path).name == "manifest.json":
                raise OSError("synthetic interruption")
            return write(path, data, **options)

        def corrupted(path, data, **options):
            return write(path, data + b"x" if Path(path).name == "r1.md" else data, **options)

        for fault in (interrupted, corrupted):
            with self.subTest(fault=fault.__name__), tempfile.TemporaryDirectory() as directory:
                catalog = PromptCatalog([prompt()])
                store = GenerationStore(directory)
                first = store.publish(catalog)
                with mock.patch.object(generation, "atomic_write_bytes", side_effect=fault):
                    with self.assertRaises((OSError, generation.GenerationError)):
                        store.publish(PromptCatalog([prompt(title="Changed")]))
                self.assertEqual(store.read_current().generation_id, first.generation_id)
                self.assertTrue(store.check(catalog).valid)

    def test_failed_lock_acquisition_leaves_no_lock(self):
        for error, expected in ((OSError(errno.ENOSPC, "No space left on device"), GenerationBusy), (KeyboardInterrupt(), KeyboardInterrupt)):
            with self.subTest(expected=expected.__name__), tempfile.TemporaryDirectory() as directory:
                store = GenerationStore(directory)
                with mock.patch.object(os, "fsync", side_effect=error), self.assertRaises(expected):
                    store.publish(PromptCatalog([prompt()]))
                self.assertFalse(store.lock_path.exists())
                store.publish(PromptCatalog([prompt()]))

    def test_release_keeps_a_lock_taken_by_someone_else(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "lock"
            for release in (generation._GenerationLock(path), _dispatch_ledger_lock(path.with_suffix(""))):
                with self.subTest(release=type(release).__name__):
                    with release:
                        held, = Path(directory).resolve().iterdir()
                        held.unlink()
                        held.write_bytes(b"another holder")
                    self.assertEqual(held.read_bytes(), b"another holder")
                    held.unlink()

    def test_first_use_tolerates_a_concurrent_creator(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "generated"
            real_mkdir = Path.mkdir

            def raced(path, *args, **kwargs):
                real_mkdir(path, parents=True, exist_ok=True)
                return real_mkdir(path, *args, **kwargs)

            with mock.patch.object(Path, "mkdir", autospec=True, side_effect=raced):
                store = GenerationStore(root)
            self.assertTrue(store.generations.is_dir())

    def test_recovery_reports_lock_leftovers_and_unusable_current(self):
        def statuses(store):
            return {(item.path, item.status) for item in store.recover().actionable}

        with tempfile.TemporaryDirectory() as directory:
            store = GenerationStore(directory)
            result = store.publish(PromptCatalog([prompt()]))
            self.assertEqual(statuses(store), set())
            store.lock_path.touch()
            (store.root / ".CURRENT.tmp-0").touch()
            self.assertEqual(statuses(store), {(".generation.lock", "lock-present"), (".CURRENT.tmp-0", "interrupted")})
            self.assertTrue(store.lock_path.exists())
            store.lock_path.unlink()
            (store.root / ".CURRENT.tmp-0").unlink()

            os.link(store.current_path, store.root / "other")
            self.assertEqual(statuses(store), {("CURRENT", "invalid-current")})
            (store.root / "other").unlink()

            missing = "0" * 64
            self.assertNotEqual(missing, result.generation_id)
            store.current_path.unlink()
            store.current_path.write_bytes(missing.encode("ascii") + b"\n")
            self.assertEqual(statuses(store), {("CURRENT", "invalid-current")})

    def test_metadata_must_match_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as directory:
            store = GenerationStore(directory)
            result = store.publish(PromptCatalog([prompt()]))
            for name in ("manifest.json", "index.json"):
                with self.subTest(name=name):
                    path = result.snapshot / name
                    original = path.read_bytes()
                    path.chmod(0o644)
                    path.write_bytes(original.replace(b'"schema_version":1', b'"schema_version":true'))
                    self.assertNotEqual(path.read_bytes(), original)
                    self.assertFalse(store.check().valid)
                    path.write_bytes(original)
                    self.assertTrue(store.check().valid)

    def test_republishing_validates_the_current_snapshot_once(self):
        with tempfile.TemporaryDirectory() as directory:
            store = GenerationStore(directory)
            catalog = PromptCatalog([prompt()])
            store.publish(catalog)
            for records, expected in (([prompt()], 1), ([prompt(title="Changed")], 2)):
                with self.subTest(expected=expected):
                    with mock.patch.object(store, "_validate_snapshot", wraps=store._validate_snapshot) as validate:
                        store.publish(PromptCatalog(records))
                    self.assertEqual(validate.call_count, expected)

    def test_stale_catalog_does_not_replace_prior_current(self):
        with tempfile.TemporaryDirectory() as directory:
            store = GenerationStore(directory)
            first = store.publish(PromptCatalog([prompt()]))
            stale_catalog = PromptCatalog([prompt(title="Changed")])
            report = store.check(stale_catalog)
            self.assertTrue(report.stale)
            self.assertEqual(store.read_current().generation_id, first.generation_id)

    def test_recovery_is_report_only_and_keeps_unreachable_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            store = GenerationStore(directory)
            store.publish(PromptCatalog([prompt()]))
            interrupted = store.generations / ".interrupted"
            interrupted.mkdir()
            (interrupted / "partial").write_bytes(b"partial\n")
            report = store.recover(dry_run=True)
            self.assertTrue(any(item.status == "interrupted" for item in report.items))
            self.assertTrue(interrupted.exists())

    def test_self_consistent_prompt_hashes_do_not_authorize_altered_rendering(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog = PromptCatalog([prompt()])
            store = GenerationStore(directory)
            result = store.publish(catalog)
            self._make_snapshot_writable(result.snapshot)

            prompt_path = result.snapshot / "prompts" / PROJECT / "A1" / "r1.md"
            altered_prompt = prompt(title="Altered but valid payload")
            altered_bytes = render_prompt(altered_prompt)
            prompt_path.write_bytes(altered_bytes)
            altered_integrity = payload_and_file_integrity(prompt_payload_bytes(altered_prompt), altered_bytes)

            for metadata_name in ("manifest.json", "index.json"):
                metadata_path = result.snapshot / metadata_name
                metadata = canonical_json_loads(metadata_path.read_bytes())
                for entry in metadata["files"]:
                    if entry["path"] == str(prompt_path.relative_to(result.snapshot)):
                        entry.update(altered_integrity)
                for entry in metadata["prompts"]:
                    if entry["path"] == str(prompt_path.relative_to(result.snapshot)):
                        entry.update(altered_integrity)
                metadata_path.write_bytes(canonical_json_bytes(metadata))

            report = store.check(catalog)
            self.assertFalse(report.valid)
            self.assertIn("manifest files do not match validated catalog outputs", report.issues)

    def test_self_consistent_manifest_cannot_hide_missing_catalog_prompt_output(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog = PromptCatalog([prompt()])
            store = GenerationStore(directory)
            result = store.publish(catalog)
            self._make_snapshot_writable(result.snapshot)

            prompt_path = result.snapshot / "prompts" / PROJECT / "A1" / "r1.md"
            prompt_path.unlink()
            for metadata_name in ("manifest.json", "index.json"):
                metadata_path = result.snapshot / metadata_name
                metadata = canonical_json_loads(metadata_path.read_bytes())
                metadata["files"] = [entry for entry in metadata["files"] if entry["kind"] != "prompt"]
                metadata["prompts"] = []
                metadata_path.write_bytes(canonical_json_bytes(metadata))

            report = store.check(catalog)
            self.assertFalse(report.valid)
            self.assertIn("manifest files do not match validated catalog outputs", report.issues)


if __name__ == "__main__":
    unittest.main()
