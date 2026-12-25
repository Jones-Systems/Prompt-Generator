"""Synthetic command-line end-to-end checks with no provider or private data."""

from __future__ import annotations

import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from prompt_generator.catalog import PromptCatalog
from prompt_generator.cli import main
from prompt_generator.contracts import canonical_json_bytes, canonical_json_loads
from prompt_generator.migration import copy_then_verify
from prompt_generator.identity import project_id_from_seed, qualify_prompt_id
from prompt_generator.reviews import ReviewLedger, digest


PROJECT = project_id_from_seed("cli-e2e-synthetic")


def prompt() -> dict[str, object]:
    return {
        "schema_version": 1,
        "kind": "prompt",
        "prompt_id": qualify_prompt_id(PROJECT, "A1"),
        "local_id": "A1",
        "revision": 1,
        "workflow": "implementation",
        "title": "Synthetic CLI prompt",
        "outcome": {"summary": "Produce a bounded artifact", "success_criteria": ["Artifact is checked"]},
        "scope": {"included": ["Synthetic inputs"], "excluded": ["Private values"]},
        "authority": {"required": ["Task authorization"], "forbidden": ["Deployment"]},
        "freshness": {"source_revision": "synthetic-1", "checked_at": "2026-01-01T00:00:00Z"},
        "dependencies": {"requires": [], "gates": []},
        "ownership": {"accountable": "synthetic-owner", "writer_scope": ["src/"], "reviewers": []},
        "outputs": {"artifacts": ["artifact"], "formats": ["json"]},
        "verification": {"checks": ["cli"]},
        "continuity": {"checkpoint": "save state", "recovery": "resume from state"},
        "finish_line": {"criteria": ["checked"], "owner": "synthetic-owner"},
        "reporting": {"fields": ["summary"], "channel": "local"},
        "lineage": {},
        "aliases": [],
        "intentional_gaps": [],
        "repository_bindings": [],
        "provenance": {"source": "synthetic", "source_revision": "synthetic-1", "imported": False},
    }


def dispatch_request(*, revision: int = 1) -> dict[str, object]:
    return {
        "schema_version": 1,
        "kind": "dispatch-request",
        "prompt_id": qualify_prompt_id(PROJECT, "A1"),
        "revision": revision,
        "carrier": {"carrier_id": "synthetic-carrier", "kind": "markdown", "dispatchable": False},
        "payload": "synthetic payload",
    }


class CLIE2ETests(unittest.TestCase):
    def invoke(self, *args: str) -> tuple[int, str, str]:
        output = io.BytesIO()
        stream = io.TextIOWrapper(output, encoding="utf-8")
        errors = io.StringIO()
        with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(errors):
            status = main(list(args))
        stream.flush()
        value = output.getvalue().decode("utf-8")
        stream.detach()
        return status, value, errors.getvalue()

    def test_positive_catalog_generation_lookup_search_and_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            catalog_path = root / "catalog.json"
            catalog_path.write_bytes(PromptCatalog([prompt()], catalog_id="synthetic").to_bytes())
            generated = root / "generated"
            self.assertEqual(self.invoke("validate", str(catalog_path), "--kind", "catalog")[0], 0)
            self.assertEqual(self.invoke("generate", str(catalog_path), str(generated))[0], 0)
            self.assertEqual(self.invoke("check", str(generated), "--catalog", str(catalog_path))[0], 0)
            for args, field, expected in (
                (("lookup", str(catalog_path), f"{PROJECT}:A1"), "prompt_id", f"{PROJECT}:A1"),
                (("search", str(catalog_path), "bounded"), "count", 1),
                (("manifest", str(generated)), "kind", "generation-manifest"),
                (("index", str(generated)), "kind", "generation-index"),
                (("recovery", str(generated), "--dry-run"), "dry_run", True),
            ):
                with self.subTest(command=args[0]):
                    status, output, _ = self.invoke(*args)
                    self.assertEqual(status, 0)
                    self.assertEqual(canonical_json_loads(output)[field], expected)

            changed = root / "changed.json"
            changed.write_bytes(PromptCatalog([{**prompt(), "title": "Changed"}], catalog_id="synthetic").to_bytes())
            self.assertNotEqual(self.invoke("check", str(generated), "--catalog", str(changed))[0], 0)

    def test_module_entry_point_matches_the_cli(self) -> None:
        environment = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")}
        with tempfile.TemporaryDirectory() as directory:
            catalog_path = Path(directory).resolve() / "catalog.json"
            catalog_path.write_bytes(PromptCatalog([prompt()], catalog_id="synthetic").to_bytes())
            for path, valid in ((catalog_path, True), (Path(directory).resolve() / "missing.json", False)):
                with self.subTest(valid=valid):
                    command = ("validate", str(path), "--kind", "catalog")
                    completed = subprocess.run(
                        [sys.executable, "-m", "prompt_generator", *command],
                        env=environment, capture_output=True, encoding="utf-8", timeout=60,
                    )
                    self.assertEqual((completed.returncode, completed.stdout), self.invoke(*command)[:2])
                    self.assertEqual(completed.returncode == 0, valid)

    def test_negative_unknown_field_and_duplicate_dispatch_are_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            malformed = root / "bad.json"
            malformed.write_bytes(canonical_json_bytes({"schema_version": 1, "kind": "catalog", "prompts": [], "unknown": True}))
            self.assertNotEqual(self.invoke("validate", str(malformed), "--kind", "catalog")[0], 0)
            request = root / "request.json"
            request.write_bytes(canonical_json_bytes({
                "schema_version": 1,
                "kind": "dispatch-request",
                "prompt_id": f"{PROJECT}:A1",
                "revision": 1,
                "carrier": {"carrier_id": "synthetic-carrier", "dispatchable": False, "kind": "markdown"},
                "payload_digest": "sha256:" + "a" * 64,
            }))
            ledger = root / "dispatch.json"
            self.assertEqual(self.invoke("dispatch", "record", str(ledger), str(request))[0], 0)
            self.assertNotEqual(self.invoke("dispatch", "check", str(ledger), str(request))[0], 0)

    def test_review_ledger_cli_round_trip_accepts_empty_and_populated_notes(self) -> None:
        for local_id, notes in (("A2", []), ("A3", ["first note", "second note"])):
            with self.subTest(notes=notes):
                with tempfile.TemporaryDirectory() as directory:
                    path = Path(directory).resolve() / "review.json"
                    ledger = ReviewLedger()
                    ledger.record(
                        prompt_id=qualify_prompt_id(PROJECT, local_id),
                        revision=1,
                        source_revision="synthetic-1",
                        payload_digest=digest(f"payload-{local_id}"),
                        reviewer="synthetic-reviewer",
                        notes=notes,
                    )
                    path.write_bytes(ledger.to_bytes())
                    status, output, errors = self.invoke("validate", str(path), "--kind", "review-ledger")
                    self.assertEqual(status, 0)
                    self.assertEqual(errors, "")
                    result = canonical_json_loads(output)
                    self.assertEqual(result["document"], ledger.to_dict())

    def test_plan_refuses_symlink_before_parent_segment(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source"
            nested = source / "nested"
            nested.mkdir(parents=True)
            document = source / "document.txt"
            document.write_bytes(b"original")
            alias = root / "alias"
            alias.symlink_to(nested, target_is_directory=True)
            status, _, error = self.invoke(
                "import", str(source), str(root / "destination"), "--plan", str(alias / ".." / document.name),
            )
            self.assertEqual(status, 2)
            self.assertIn("symlink", error)
            self.assertEqual(document.read_bytes(), b"original")
            self.assertFalse((root / document.name).exists())

    def test_same_plan_spelling_works_for_dry_run_and_apply(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source.txt"
            source.write_bytes(b"sample")
            destination = root / "destination.txt"
            plan = root / "missing" / ".." / "saved.json"
            args = ("import", str(source), str(destination), "--plan", str(plan))
            for action in ("--dry-run", "--apply"):
                with self.subTest(action=action):
                    status, _, error = self.invoke(*args, action)
                    self.assertEqual(status, 0, error)
            self.assertEqual(destination.read_bytes(), b"sample")
            self.assertFalse((root / "missing").exists())

    def test_dash_plan_output_is_refused_before_binding_paths(self) -> None:
        with mock.patch("prompt_generator.cli._bind_path") as bind:
            status, output, error = self.invoke("import", "sample.txt", "destination.txt", "--plan", "-", "--dry-run")
        self.assertEqual((status, output), (2, ""))
        self.assertIn("--plan output requires a local path", error)
        bind.assert_not_called()

    def test_apply_reads_a_saved_plan_from_stdin(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source.txt"
            source.write_bytes(b"sample")
            destination = root / "destination.txt"
            args = ("import", str(source), str(destination))
            status, output, error = self.invoke(*args, "--dry-run")
            self.assertEqual(status, 0, error)
            plan = canonical_json_loads(output)["plan"]
            stdin = mock.Mock(buffer=io.BytesIO(canonical_json_bytes(plan)))
            with mock.patch("sys.stdin", stdin):
                status, _, error = self.invoke(*args, "--apply", "--plan", "-")
            self.assertEqual(status, 0, error)
            self.assertEqual(destination.read_bytes(), b"sample")

    def test_stdin_is_read_before_binding_outputs(self) -> None:
        import stat
        from types import SimpleNamespace

        for command in ("import", "dispatch", "generate"):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                parent = root / "output"
                target = parent / "nested" / "result"
                target.parent.mkdir(parents=True)
                if command == "import":
                    source = root / "source.txt"
                    source.write_bytes(b"sample")
                    args = ("import", str(source), str(root / "destination"), "--plan", str(target), "--provenance", "-")
                    content = canonical_json_bytes({"source": "synthetic", "source_revision": "synthetic"})
                elif command == "dispatch":
                    args = ("dispatch", "record", str(target), "-")
                    content = canonical_json_bytes({
                        "schema_version": 1,
                        "kind": "dispatch-request",
                        "prompt_id": f"{PROJECT}:A1",
                        "revision": 1,
                        "carrier": {"carrier_id": "synthetic", "dispatchable": False, "kind": "markdown"},
                        "payload_digest": "sha256:" + "a" * 64,
                    })
                else:
                    args = ("generate", "-", str(target))
                    content = PromptCatalog([prompt()]).to_bytes()
                stdin = mock.Mock()
                stdin.buffer.read.return_value = content
                real_lstat = Path.lstat

                def observed_lstat(path):
                    if path == parent and stdin.buffer.read.called:
                        return SimpleNamespace(st_mode=stat.S_IFLNK)
                    return real_lstat(path)

                with mock.patch("sys.stdin", stdin), mock.patch.object(Path, "lstat", observed_lstat):
                    status, _, error = self.invoke(*args)
                stdin.buffer.read.assert_called_once_with()
                self.assertEqual(status, 2)
                self.assertIn("symlink", error)
                self.assertEqual(list(target.parent.iterdir()), [])

    def test_plan_cannot_be_an_ancestor_of_an_empty_destination_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "empty"
            source.mkdir()
            plan = root / "planned"
            status, _, error = self.invoke("import", str(source), str(plan / "target"), "--dry-run", "--plan", str(plan))
            self.assertEqual(status, 2)
            self.assertIn("destination", error)
            self.assertFalse(plan.exists())

    def test_dispatch_uses_one_ledger_spelling_for_reads_and_writes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            bound = root / "ledger.json"
            alias = root / "system-alias"
            supplied = alias / bound.name
            request = ("--prompt-id", f"{PROJECT}:A1", "--revision", "1",
                       "--carrier-id", "synthetic", "--payload", "synthetic")
            with mock.patch("prompt_generator.migration._macos_root_alias", return_value=bound):
                status, _, error = self.invoke("dispatch", "record", str(supplied), *request)
                self.assertEqual(status, 0, error)
                status, _, _ = self.invoke("dispatch", "check", str(supplied), *request)
                self.assertEqual(status, 1)
            self.assertTrue(bound.is_file())
            self.assertFalse(alias.exists())

    def test_dispatch_refuses_unsafe_ancestors_before_side_effects(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            actual = root / "actual"
            actual.mkdir()
            link = root / "link"
            link.symlink_to(actual, target_is_directory=True)
            ledger = root / "ledger.json"
            request = ("--prompt-id", f"{PROJECT}:A1", "--revision", "1",
                       "--carrier-id", "synthetic", "--payload", "synthetic")
            self.assertEqual(self.invoke("dispatch", "record", str(ledger), *request)[0], 0)
            before = ledger.read_bytes()
            invalid_paths = (link / ".." / ledger.name, link / "missing" / ledger.name, ledger / "nested" / ledger.name)
            for path in invalid_paths:
                for action in ("check", "record"):
                    with self.subTest(path=path, action=action):
                        status, _, error = self.invoke("dispatch", action, str(path), *request)
                        self.assertEqual(status, 2)
                        self.assertRegex(error, "symlink|not a real directory")
            self.assertEqual(list(actual.iterdir()), [])
            self.assertEqual(ledger.read_bytes(), before)
            self.assertEqual({path.name for path in root.iterdir()}, {"actual", "link", "ledger.json"})

    def test_prompt_cross_field_and_generation_metadata_validation_are_strict(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            catalog_path = root / "catalog.json"
            catalog_path.write_bytes(PromptCatalog([prompt()], catalog_id="synthetic").to_bytes())
            malformed_prompt = prompt()
            malformed_prompt["local_id"] = "B1"
            malformed_prompt["prompt_id"] = f"{PROJECT}:A1"
            prompt_path = root / "prompt.json"
            prompt_path.write_bytes(canonical_json_bytes(malformed_prompt))
            self.assertNotEqual(self.invoke("validate", str(prompt_path), "--kind", "prompt")[0], 0)

            generated = root / "generated"
            self.assertEqual(self.invoke("generate", str(catalog_path), str(generated))[0], 0)
            current_id = (generated / "CURRENT").read_text(encoding="ascii").strip()
            manifest_path = generated / ".generations" / current_id / "manifest.json"
            metadata = canonical_json_loads(manifest_path.read_bytes())
            metadata["kind"] = "generation-record"
            malformed_metadata = root / "manifest.json"
            malformed_metadata.write_bytes(canonical_json_bytes(metadata))
            self.assertNotEqual(self.invoke("validate", str(malformed_metadata), "--kind", "generation-manifest")[0], 0)

    def test_dispatch_lock_and_saved_migration_plan_binding(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            request = root / "request.json"
            request.write_bytes(canonical_json_bytes({
                "schema_version": 1,
                "kind": "dispatch-request",
                "prompt_id": f"{PROJECT}:A1",
                "revision": 1,
                "carrier": {"carrier_id": "synthetic-carrier", "dispatchable": False, "kind": "markdown"},
                "payload_digest": "sha256:" + "a" * 64,
            }))
            ledger = root / "dispatch.json"
            busy_lock = root / "dispatch.json.lock"
            busy_lock.write_bytes(b"busy\n")
            try:
                self.assertNotEqual(self.invoke("dispatch", "record", str(ledger), str(request))[0], 0)
            finally:
                busy_lock.unlink()

            source = root / "source"
            destination = root / "destination"
            source.mkdir()
            (source / "prompt.txt").write_bytes(b"synthetic inert prompt\n")
            plan = root / "plan.json"
            self.assertEqual(self.invoke("import", str(source), str(destination), "--dry-run", "--plan", str(plan))[0], 0)
            with mock.patch("prompt_generator.cli.copy_then_verify", wraps=copy_then_verify) as apply:
                self.assertEqual(self.invoke("import", str(source), str(destination), "--apply", "--plan", str(plan))[0], 0)
            self.assertIn("plan", apply.call_args.kwargs)
            self.assertIsNotNone(apply.call_args.kwargs["plan"])

    def test_dispatch_check_reads_without_locking_or_creating_paths(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root).resolve()
            request = root_path / "request.json"
            request.write_bytes(canonical_json_bytes(dispatch_request()))
            missing = root_path / "missing" / "ledger.json"
            status, output, error = self.invoke("dispatch", "check", str(missing), str(request))
            self.assertEqual(status, 0, error)
            self.assertTrue(canonical_json_loads(output)["allowed"])
            self.assertFalse(missing.parent.exists())

            status, _, error = self.invoke("dispatch", "check", str(request / "ledger.json"), str(request))
            self.assertEqual(status, 2)
            self.assertIn("not a real directory", error)

            ledger = root_path / "ledger.json"
            self.assertEqual(self.invoke("dispatch", "record", str(ledger), str(request))[0], 0)
            lock = root_path / "ledger.json.lock"
            lock.touch()
            self.assertEqual(self.invoke("dispatch", "check", str(ledger), str(request))[0], 1)
            status, _, error = self.invoke("dispatch", "record", str(ledger), str(request))
            self.assertEqual(status, 2)
            self.assertIn(str(lock), error)
            self.assertTrue(lock.exists())

    def test_result_is_written_completely_or_reported(self) -> None:
        class Partial(io.RawIOBase):
            def __init__(self, limit: int) -> None:
                self.received = b""
                self.limit = limit

            def writable(self) -> bool:
                return True

            def write(self, data: object) -> int | None:
                chunk = bytes(data)[: min(7, self.limit - len(self.received))]
                self.received += chunk
                return len(chunk) or None

        with tempfile.TemporaryDirectory() as root:
            catalog = Path(root).resolve() / "catalog.json"
            catalog.write_bytes(PromptCatalog([prompt()]).to_bytes())
            _, expected, _ = self.invoke("validate", str(catalog))
            for limit, status in ((len(expected) + 1, 0), (20, 2)):
                raw = Partial(limit)
                stream = mock.Mock(buffer=raw)
                errors = io.StringIO()
                with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(errors):
                    self.assertEqual(main(["validate", str(catalog)]), status, errors.getvalue())
                self.assertEqual(raw.received.decode("utf-8"), expected[:limit])

    def test_empty_option_values_do_not_skip_the_requested_check(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root).resolve()
            catalog = root_path / "catalog.json"
            catalog.write_bytes(PromptCatalog([prompt()]).to_bytes())
            generated = root_path / "generated"
            self.assertEqual(self.invoke("generate", str(catalog), str(generated))[0], 0)
            self.assertEqual(self.invoke("check", str(generated), "--catalog", "")[0], 2)
            source = root_path / "source.txt"
            source.write_bytes(b"source")
            target = root_path / "target.txt"
            self.assertEqual(self.invoke("import", str(source), str(target), "--apply", "--plan", "")[0], 2)
            self.assertFalse(target.exists())

    def test_generate_without_a_valid_catalog_creates_no_root(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            generated = Path(root).resolve() / "generated"
            self.assertEqual(self.invoke("generate", str(Path(root).resolve() / "missing.json"), str(generated))[0], 2)
            self.assertFalse(generated.exists())

    def test_migration_report_validation_matches_the_public_schema(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root).resolve()
            source = root_path / "source.txt"
            source.write_bytes(b"source")
            plan = root_path / "plan.json"
            self.assertEqual(self.invoke("import", str(source), str(root_path / "target.txt"), "--plan", str(plan))[0], 0)
            self.assertEqual(self.invoke("validate", str(plan))[0], 0)
            document = canonical_json_loads(plan.read_bytes())
            for change in ({"ok": False}, *({"items": [{**document["items"][0], **field}]} for field in (
                {"identity": None}, {"revision": None}, {"collision": 1}, {"error": []},
                {"identity": ""}, {"collision": ""}, {"error": ""},
            ))):
                plan.write_bytes(canonical_json_bytes({**document, **change}))
                self.assertEqual(self.invoke("validate", str(plan))[0], 2, change)

    def test_positive_source_preserving_migration_and_exact_plan(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source"
            destination = root / "destination"
            source.mkdir()
            original = b"synthetic inert prompt text\n"
            (source / "prompt.txt").write_bytes(original)
            plan = root / "plan.json"
            self.assertEqual(self.invoke("import", str(source), str(destination), "--dry-run", "--plan", str(plan))[0], 0)
            self.assertEqual(self.invoke("import", str(source), str(destination), "--apply", "--plan", str(plan))[0], 0)
            self.assertEqual((source / "prompt.txt").read_bytes(), original)
            self.assertEqual((destination / "prompt.txt").read_bytes(), original)

    def test_dry_run_plan_replaces_only_an_empty_file_or_an_earlier_plan(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root).resolve()
            source = root_path / "source"
            destination = root_path / "destination"
            source.mkdir()
            destination.mkdir()
            (source / "a.txt").write_bytes(b"source")
            kept = {
                destination / "a.txt": b"destination",
                root_path / "notes.txt": b"notes",
                root_path / "ledger.json": b'{"kind":"dispatch-ledger"}\n',
                root_path / "applied.json": b'{"dry_run":false,"kind":"migration-report"}\n',
                root_path / "unsupported.json": b'{"dry_run":true,"kind":"migration-report","schema_version":2}\n',
                root_path / "incomplete.json": b'{"dry_run":true,"kind":"migration-report"}\n',
            }
            for path, data in kept.items():
                path.write_bytes(data)
                status, _, error = self.invoke("import", str(source), str(destination), "--dry-run", "--plan", str(path))
                self.assertEqual(status, 2)
                self.assertIn("migration plan", error)
                self.assertEqual(path.read_bytes(), data)
            status, _, _ = self.invoke("import", str(source), str(root_path / "new"), "--dry-run", "--plan", str(root_path / "new" / "a.txt"))
            self.assertEqual(status, 2)
            self.assertFalse((root_path / "new").exists())
            plan = root_path / "plan.json"
            plan.touch()
            for expected in (1, 1):
                status, _, _ = self.invoke("import", str(source), str(destination), "--dry-run", "--plan", str(plan))
                self.assertEqual(status, expected)
            (destination / "a.txt").unlink()
            status, _, _ = self.invoke("import", str(source), str(destination), "--dry-run", "--plan", str(plan))
            self.assertEqual(status, 0)
            status, _, _ = self.invoke("import", str(source), str(destination), "--apply", "--plan", str(plan))
            self.assertEqual(status, 0)

    def test_plan_uses_the_normalized_output_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source"
            source.mkdir()
            (source / "sample.txt").write_bytes(b"sample")
            plan = source / "unused" / ".." / ".." / "plan.json"
            status, _, error = self.invoke("import", str(source), str(root / "destination"), "--plan", str(plan))
            self.assertEqual(status, 0, error)
            self.assertTrue((root / "plan.json").is_file())
            self.assertFalse((source / "unused").exists())

    def test_plan_cannot_occupy_a_destination_root_or_file_subtree(self) -> None:
        for empty in (False, True):
            with self.subTest(empty=empty), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                source = root / "source"
                source.mkdir()
                destination = root / "destination"
                if not empty:
                    (source / "sample.txt").write_bytes(b"sample")
                plan = destination if empty else destination / "sample.txt" / "plan.json"
                status, _, _ = self.invoke("import", str(source), str(destination), "--plan", str(plan))
                self.assertEqual(status, 2)
                self.assertFalse(destination.exists())

    def test_plan_rewrite_requires_the_validated_preimage(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source.txt"
            source.write_bytes(b"sample")
            plan = root / "plan.json"
            args = ("import", str(source), str(root / "destination"), "--plan", str(plan))
            self.assertEqual(self.invoke(*args)[0], 0)
            previous = plan.read_bytes()
            plan.write_bytes(b"new contents")
            with mock.patch("prompt_generator.cli._read_bytes", return_value=previous):
                status, _, _ = self.invoke(*args)
            self.assertEqual(status, 2)
            self.assertEqual(plan.read_bytes(), b"new contents")

    def test_dispatch_check_refuses_non_directory_ancestors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            parent = root / "file.txt"
            parent.touch()
            request = root / "request.json"
            request.write_bytes(canonical_json_bytes(dispatch_request()))
            status, _, _ = self.invoke("dispatch", "check", str(parent / "nested" / "ledger.json"), str(request))
            self.assertEqual(status, 2)

    def test_colliding_or_altered_plan_is_nonzero_and_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source"
            destination = root / "destination"
            source.mkdir()
            (source / "prompt.txt").write_bytes(b"synthetic inert prompt text\n")
            plan = root / "plan.json"
            arguments = ("import", str(source), str(destination))
            self.assertEqual(self.invoke(*arguments, "--dry-run", "--plan", str(plan))[0], 0)
            altered = canonical_json_loads(plan.read_bytes())
            altered["provenance"] = {"source": "other", "source_revision": "other", "imported": True}
            plan.write_bytes(canonical_json_bytes(altered))
            self.assertNotEqual(self.invoke(*arguments, "--apply", "--plan", str(plan))[0], 0)
            self.assertFalse(destination.exists())

            destination.mkdir()
            (destination / "prompt.txt").write_bytes(b"different\n")
            for flags in (("--dry-run",), ("--apply",)):
                with self.subTest(flags=flags):
                    self.assertNotEqual(self.invoke(*arguments, *flags)[0], 0)
            self.assertEqual((destination / "prompt.txt").read_bytes(), b"different\n")

    def test_dry_run_plan_cannot_replace_or_modify_source(self) -> None:
        cases = ("same", "normalized", "symlink", "ancestor-symlink", "hardlink", "within-source", "new-in-source")
        for command in ("import", "migrate"):
            for flags in ((), ("--dry-run",)):
                for case in cases:
                    with self.subTest(command=command, flags=flags, case=case):
                        with tempfile.TemporaryDirectory() as directory:
                            root = Path(directory).resolve()
                            source_root = root / "source"
                            source_root.mkdir()
                            source = source_root / "prompt.txt"
                            original = b"synthetic inert source bytes\n"
                            source.write_bytes(original)
                            plan = source
                            import_source = source
                            if case == "normalized":
                                plan = source_root / ".." / "source" / "prompt.txt"
                            elif case == "symlink":
                                plan = root / "plan.json"
                                plan.symlink_to(source)
                            elif case == "ancestor-symlink":
                                alias = root / "alias"
                                alias.symlink_to(root, target_is_directory=True)
                                plan = alias / "source" / "prompt.txt"
                            elif case == "hardlink":
                                plan = root / "plan.json"
                                plan.hardlink_to(source)
                            elif case in {"within-source", "new-in-source"}:
                                import_source = source_root
                                if case == "new-in-source":
                                    plan = source_root / "new" / "plan.json"
                            before = set(source_root.rglob("*"))
                            destination = root / "destination"
                            status, _, errors = self.invoke(
                                command, str(import_source), str(destination), *flags, "--plan", str(plan),
                            )
                            self.assertEqual(source.read_bytes(), original)
                            self.assertEqual(set(source_root.rglob("*")), before)
                            self.assertFalse(destination.exists())
                            self.assertNotEqual(status, 0)
                            self.assertTrue(errors)


if __name__ == "__main__":
    unittest.main()
