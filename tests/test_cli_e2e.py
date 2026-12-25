"""Synthetic command-line end-to-end checks with no provider or private data."""

from __future__ import annotations

import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from prompt_generator.catalog import PromptCatalog
from prompt_generator.cli import main
from prompt_generator.contracts import canonical_json_bytes, canonical_json_loads
from prompt_generator.migration import copy_then_verify
from prompt_generator.identity import project_id_from_seed, qualify_prompt_id
from prompt_generator.modes import LEVEL_3, load_mode_template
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
            self.assertEqual(self.invoke("lookup", str(catalog_path), f"{PROJECT}:A1")[0], 0)
            self.assertEqual(self.invoke("search", str(catalog_path), "bounded")[0], 0)
            self.assertEqual(self.invoke("manifest", str(generated))[0], 0)
            self.assertEqual(self.invoke("index", str(generated))[0], 0)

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


    def test_local_outputs_use_private_defaults_and_keep_existing_modes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source.txt"
            source.write_text("synthetic input\n", encoding="utf-8")
            plan = root / "plan.json"
            ledger = root / "ledger.json"
            request = root / "request.json"
            dispatch = {
                "schema_version": 1,
                "kind": "dispatch-request",
                "prompt_id": f"{PROJECT}:A1",
                "revision": 1,
                "carrier": {"carrier_id": "synthetic-carrier", "dispatchable": False, "kind": "markdown"},
                "payload_digest": "sha256:" + "a" * 64,
            }
            plan_args = ("import", str(source), str(root / "destination"), "--dry-run", "--plan", str(plan))
            for revision, mode in ((1, 0o600), (2, 0o640)):
                dispatch["revision"] = revision
                request.write_bytes(canonical_json_bytes(dispatch))
                for target, args in ((plan, plan_args), (ledger, ("dispatch", "record", str(ledger), str(request)))):
                    with self.subTest(target=target.name, revision=revision):
                        status, _, errors = self.invoke(*args)
                        self.assertEqual(status, 0, errors)
                        self.assertEqual(target.stat().st_mode & 0o777, mode)
                if revision == 1:
                    plan.chmod(0o640)
                    ledger.chmod(0o640)

    def test_validate_reports_excess_json_nesting_as_an_input_error(self) -> None:
        import sys

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "document.json"
            depth = sys.getrecursionlimit() + 1
            path.write_bytes(b"[" * depth + b"]" * depth + b"\n")
            status, output, error = self.invoke("validate", str(path))
        self.assertEqual((status, output), (2, ""))
        self.assertIn("JSON nesting is too deep", error)

    def test_validate_error_is_one_printable_line(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "missing\nfile.json"
            status, output, error = self.invoke("validate", str(path))
        self.assertEqual((status, output), (2, ""))
        self.assertEqual(error.count("\n"), 1)
        self.assertTrue(error.removesuffix("\n").isprintable())
        self.assertIn(r"missing\nfile.json", error)

    def test_mode_request_validation_returns_only_a_summary(self) -> None:
        document = load_mode_template(LEVEL_3)
        raw = canonical_json_bytes(document)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "mode.json"
            path.write_bytes(raw)
            for options in ((), ("--kind", "mode-request")):
                with self.subTest(options=options):
                    status, output, error = self.invoke("validate", str(path), *options)
                    self.assertEqual((status, error), (0, ""))
                    self.assertEqual(canonical_json_loads(output), {
                        "valid": True,
                        "kind": "mode-request",
                        "digest": digest(raw),
                    })
                    self.assertNotIn(document["project_request"]["workspace_handle"], output)

    def test_argument_errors_escape_control_characters(self) -> None:
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), self.assertRaises(SystemExit) as caught:
            main(["validate", "sample.json", "--sample\n\x1b"])
        self.assertEqual(caught.exception.code, 2)
        message = errors.getvalue().splitlines()[-1]
        self.assertIn(r"--sample\n\x1b", message)
        self.assertTrue(message.isprintable())

    def test_invalid_mode_selectors_are_not_echoed(self) -> None:
        document = load_mode_template(LEVEL_3)
        handle = document["project_request"]["workspace_handle"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "mode.json"
            for value in (handle, {"value": handle}):
                with self.subTest(selector_type=type(value).__name__):
                    path.write_bytes(canonical_json_bytes({**document, "mode": value}))
                    status, output, error = self.invoke("validate", str(path))
                    self.assertEqual((status, output), (2, ""))
                    self.assertIn("unsupported mode", error)
                    self.assertNotIn(handle, error)

    def test_plan_rewrite_refuses_access_control_metadata(self) -> None:
        import fcntl
        import os

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source.txt"
            source.write_text("synthetic input\n", encoding="utf-8")
            plan = root / "plan.json"
            plan.touch()
            for location, attribute in (
                (plan, "system.posix_acl_access"), (plan, "system.nfs4_acl"),
                (plan, "system.nfs4_dacl"), (root, "system.posix_acl_default"),
            ):
                with self.subTest(attribute=attribute):
                    def list_attributes(candidate, *, follow_symlinks=True):
                        if isinstance(candidate, int):
                            flock.assert_called_once()
                            self.assertTrue(os.path.samestat(os.fstat(candidate), plan.lstat()))
                            candidate = plan
                        return [attribute] if candidate == location else []

                    with (
                        mock.patch.object(fcntl, "flock", wraps=fcntl.flock) as flock,
                        mock.patch("prompt_generator.cli.os.listxattr", side_effect=list_attributes, create=True),
                    ):
                        status, output, error = self.invoke("import", str(source), str(root / "destination"), "--plan", str(plan))
                    self.assertEqual((status, output), (2, ""))
                    self.assertIn("access control", error)
                    self.assertEqual(plan.read_bytes(), b"")

    def test_dispatch_records_twice_without_listxattr(self) -> None:
        import os

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            ledger = root / "ledger.json"
            request = root / "request.json"
            document = {
                "schema_version": 1,
                "kind": "dispatch-request",
                "prompt_id": f"{PROJECT}:A1",
                "revision": 1,
                "carrier": {"carrier_id": "synthetic-carrier", "dispatchable": False, "kind": "markdown"},
                "payload_digest": "sha256:" + "a" * 64,
            }
            with mock.patch.dict(os.__dict__):
                os.__dict__.pop("listxattr", None)
                for revision in (1, 2):
                    document["revision"] = revision
                    request.write_bytes(canonical_json_bytes(document))
                    status, _, error = self.invoke("dispatch", "record", str(ledger), str(request))
                    self.assertEqual(status, 0, error)
                    if revision == 1:
                        ledger.chmod(0o640)
                self.assertEqual(ledger.stat().st_mode & 0o777, 0o640)
                self.assertEqual(len(canonical_json_loads(ledger.read_bytes())["records"]), 2)

    def test_plan_rewrite_when_acl_attributes_are_unavailable_or_unrelated(self) -> None:
        import errno

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source.txt"
            source.write_text("synthetic input\n", encoding="utf-8")
            plan = root / "plan.json"
            plan.touch()
            plan.chmod(0o640)
            args = ("import", str(source), str(root / "destination"), "--plan", str(plan))
            for code in sorted({errno.ENOTSUP, errno.EOPNOTSUPP}):
                with self.subTest(errno=code):
                    with mock.patch("prompt_generator.cli.os.listxattr", side_effect=OSError(code, "unsupported"), create=True):
                        status, _, error = self.invoke(*args)
                    self.assertEqual(status, 0, error)
                    self.assertEqual(plan.stat().st_mode & 0o777, 0o640)

            def unrelated_attributes(path, *, follow_symlinks=True):
                attributes = ["user.acl_note"]
                if path == root:
                    attributes.append("system.posix_acl_access")
                return attributes

            with mock.patch("prompt_generator.cli.os.listxattr", side_effect=unrelated_attributes, create=True):
                status, _, error = self.invoke(*args)
            self.assertEqual(status, 0, error)
            with mock.patch("prompt_generator.cli.os.listxattr", side_effect=PermissionError(errno.EACCES, "denied"), create=True):
                status, _, error = self.invoke(*args)
            self.assertEqual(status, 2)
            self.assertIn("cannot check access control", error)

    def test_plan_output_requires_real_ancestor_directories(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source.txt"
            source.write_text("synthetic input\n", encoding="utf-8")
            real = root / "real"
            real.mkdir()
            alias = root / "alias"
            alias.symlink_to(real, target_is_directory=True)
            status, output, error = self.invoke(
                "import", str(source), str(root / "destination"), "--plan", str(alias / "nested" / "plan.json"),
            )
            self.assertEqual((status, output), (2, ""))
            self.assertIn("symlink", error)
            self.assertEqual(list(real.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
