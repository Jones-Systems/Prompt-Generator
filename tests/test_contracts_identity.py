from enum import StrEnum
import unittest
import hashlib
import json
from pathlib import Path
import re
from unittest import mock
from urllib.parse import urljoin

from prompt_generator import catalog as catalog_module
from prompt_generator.catalog import CatalogError, PromptCatalog, validate_catalog
from prompt_generator.contracts import (
    CanonicalJSONError,
    DuplicateKeyError,
    PrivateReferenceError,
    PrivateReferenceRequest,
    PrivateReferenceResult,
    SchemaValidationError,
    UnsupportedVersionError,
    canonical_json_bytes,
    canonical_json_loads,
    CANONICAL_WORKFLOWS,
    parse_json_bytes,
    SCHEMA_RESOURCE_FILES,
    schema_bytes,
    schema_digest,
    schema_manifest,
    schema_resource,
    schema_for,
    validate_contract,
)
from prompt_generator.identity import (
    IdentityError,
    IdentityRegistry,
    ProjectRecord,
    RepositoryBinding,
    canonical_workflow,
    project_id_from_seed,
    qualify_prompt_id,
)


PROJECT = project_id_from_seed("synthetic-project")
SCHEMA_ROOT = Path(__file__).parents[1] / "schemas"


def prompt(local_id: str = "A1", revision: int = 1, **changes):
    value = {
        "schema_version": 1,
        "kind": "prompt",
        "prompt_id": qualify_prompt_id(PROJECT, local_id),
        "local_id": local_id,
        "revision": revision,
        "workflow": "implementation",
        "title": "Synthetic implementation",
        "outcome": {"summary": "Produce a bounded artifact", "success_criteria": ["Artifact is checked"]},
        "scope": {"included": ["Synthetic inputs"], "excluded": ["Live private values"]},
        "authority": {"required": ["Task authorization"], "forbidden": ["Deployment"]},
        "freshness": {"source_revision": "synthetic-1", "checked_at": "2026-01-01T00:00:00Z"},
        "dependencies": {"requires": [], "gates": []},
        "ownership": {"accountable": "synthetic-owner", "writer_scope": ["src/"]},
        "outputs": {"artifacts": ["artifact"], "formats": ["json"]},
        "verification": {"checks": ["unit"]},
        "continuity": {"checkpoint": "save state", "recovery": "resume from state"},
        "finish_line": {"criteria": ["checked"], "owner": "synthetic-owner"},
        "reporting": {"fields": ["summary"]},
        "lineage": {},
        "aliases": [],
        "intentional_gaps": [],
        "repository_bindings": [],
        "provenance": {"source": "synthetic", "source_revision": "synthetic-1", "imported": False},
    }
    value.update(changes)
    return value


class CanonicalContractTests(unittest.TestCase):
    def test_canonical_json_is_sorted_and_has_one_lf(self):
        self.assertEqual(canonical_json_bytes({"z": 1, "a": "x"}), b'{"a":"x","z":1}\n')
        self.assertEqual(canonical_json_loads(b'{"a":"x","z":1}\n'), {"a": "x", "z": 1})

    def test_duplicate_unsafe_version_and_float_are_rejected(self):
        with self.assertRaises(DuplicateKeyError):
            canonical_json_loads(b'{"a":1,"a":2}\n')
        with self.assertRaises(CanonicalJSONError):
            canonical_json_bytes({"value": 1.25})
        for raw in (b'\xef\xbb\xbf{}\n', b'{"a":NaN}\n', b'{"a": 1}\n', b'{"b":1,"a":1}\n', b"{}", b"{}\n\n", b'{"a":9007199254740992}\n'):
            with self.subTest(raw=raw), self.assertRaises(CanonicalJSONError):
                canonical_json_loads(raw)
        with self.assertRaises(UnsupportedVersionError):
            PrivateReferenceRequest("ref_synthetic1", "test", ("read",), schema_version=2)

    def test_error_paths_name_the_rejected_value(self):
        for value, path in (({"a": [0, {"b": 1.5}]}, r"\$\.a\[1\]\.b$"), ({"a": {1: 0}}, r"\$\.a$"), (2**53, r"\$$")):
            with self.subTest(path=path), self.assertRaisesRegex(CanonicalJSONError, path):
                canonical_json_bytes(value)

    def test_text_that_is_not_utf8_encodable_is_a_bounded_error(self):
        with self.assertRaises(CanonicalJSONError):
            parse_json_bytes('"\ud800"')

    def test_private_boundary_has_no_value_field(self):
        request = PrivateReferenceRequest("ref_synthetic1", "test", ("read",))
        result = PrivateReferenceResult("resolved", request.reference, request.purpose, request.scopes, schema="synthetic.v1")
        error = PrivateReferenceError("denied", "not authorized", False, request.reference)
        self.assertNotIn("value", request.to_dict())
        self.assertNotIn("value", result.to_dict())
        self.assertEqual(error.to_dict()["code"], "denied")


class SchemaResourceTests(unittest.TestCase):
    def test_installed_schema_resources_match_public_schema_bytes(self):
        manifest = schema_manifest()
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["kind"], "schema-manifest")
        self.assertEqual(set(manifest["schemas"]), set(SCHEMA_RESOURCE_FILES))
        for kind, filename in SCHEMA_RESOURCE_FILES.items():
            expected = (SCHEMA_ROOT / filename).read_bytes()
            self.assertTrue(schema_resource(kind).is_file())
            self.assertEqual(schema_bytes(kind), expected)
            digest = "sha256:" + hashlib.sha256(expected).hexdigest()
            self.assertEqual(schema_digest(kind), digest)
            self.assertEqual(manifest["schemas"][kind]["digest"], digest)
            self.assertEqual(manifest["schemas"][kind]["bytes"], len(expected))

    def test_runtime_schemas_match_public_schemas(self):
        documents = {}
        for path in SCHEMA_ROOT.glob("*.json"):
            document = json.loads(path.read_text(encoding="utf-8"))
            # The catalog refers to its sibling by file name, not by "$id".
            documents[document["$id"]] = documents[urljoin(document["$id"], path.name)] = document

        def expand(node, base):
            """Inline references and drop what the runtime tables leave out."""
            if isinstance(node, list):
                return [expand(item, base) for item in node]
            if not isinstance(node, dict):
                return node
            result = {}
            if "$ref" in node:
                document, _, pointer = urljoin(base, node["$ref"]).partition("#/$defs/")
                target = documents[document]
                result.update(expand(target["$defs"][pointer] if pointer else target, document))
            for key, value in node.items():
                if key == "properties":
                    result[key] = {name: expand(child, base) for name, child in value.items()}
                elif key == "pattern":
                    result[key] = value.removeprefix("^").removesuffix("$")
                elif key == "required":
                    result[key] = sorted(value)
                elif key not in {"$ref", "$schema", "$id", "$defs", "title"}:
                    result[key] = expand(value, base)
            if result.get("type") == "object":
                result.setdefault("required", [])
            return result

        for kind, name, definition in (
            ("prompt", "prompt", None),
            ("catalog", "catalog", None),
            ("private-reference-request", "private-reference", "request"),
            ("private-reference-result", "private-reference", "result"),
            ("private-reference-error", "private-reference", "error"),
        ):
            with self.subTest(kind=kind):
                public = json.loads((SCHEMA_ROOT / f"{name}.schema.json").read_text(encoding="utf-8"))
                node = public["$defs"][definition] if definition else public
                self.assertEqual(expand(node, public["$id"]), expand(schema_for(kind), public["$id"]))

    def test_catalog_alias_values_are_checked_by_the_contract(self):
        catalog = PromptCatalog([prompt()]).to_dict()
        validate_contract({**catalog, "aliases": {"old-A1": f"{PROJECT}:A1"}}, "catalog")
        for target in (5, None, {"nested": []}, "A1"):
            with self.subTest(target=target), self.assertRaisesRegex(SchemaValidationError, r"^\$\.aliases\['a\\nb'\]: "):
                validate_contract({**catalog, "aliases": {"a\nb": target}}, "catalog")

    def test_runtime_constraints_match_external_prompt_schema(self):
        external = json.loads((SCHEMA_ROOT / "prompt.schema.json").read_text(encoding="utf-8"))
        runtime = schema_for("prompt")
        self.assertEqual(external["properties"]["workflow"]["enum"], list(CANONICAL_WORKFLOWS))
        self.assertEqual(runtime["properties"]["workflow"]["enum"], list(CANONICAL_WORKFLOWS))
        self.assertEqual(
            external["$defs"]["outcome"]["properties"]["success_criteria"]["minItems"],
            runtime["properties"]["outcome"]["properties"]["success_criteria"]["minItems"],
        )
        external_binding_pattern = external["$defs"]["repository_binding"]["properties"]["binding_id"]["pattern"]
        runtime_binding_pattern = runtime["properties"]["repository_bindings"]["items"]["properties"]["binding_id"]["pattern"]
        for value in ("a", "bind-one", "a.b", "P1", "-invalid"):
            self.assertEqual(
                re.fullmatch(external_binding_pattern, value) is not None,
                re.fullmatch(runtime_binding_pattern, value) is not None,
            )


class IdentityTests(unittest.TestCase):
    def test_optional_serialized_binding_fields_cannot_be_null(self):
        binding = RepositoryBinding("bind-synthetic", "example/repo", "task/example").to_dict()
        for field in ("root", "base", "head", "workspace"):
            with self.subTest(field=field), self.assertRaisesRegex(IdentityError, field):
                RepositoryBinding.from_dict({**binding, field: None})

    def test_workflow_aliases_do_not_create_identity(self):
        self.assertEqual(canonical_workflow("build"), "implementation")
        self.assertEqual(qualify_prompt_id(PROJECT, "A1"), f"{PROJECT}:A1")
        with self.assertRaises(IdentityError):
            qualify_prompt_id(PROJECT, "P1")

    def test_bindings_are_separate_from_project_identity(self):
        project = ProjectRecord(PROJECT, "Synthetic")
        registry = IdentityRegistry([project])
        registry.bind_repository(PROJECT, RepositoryBinding("bind-one", "synthetic/repo", "task/a"))
        registry.bind_repository(PROJECT, RepositoryBinding("bind-two", "synthetic/repo", "task/b"))
        self.assertEqual(len(registry.get_project(PROJECT).bindings), 2)
        with self.assertRaises(IdentityError):
            registry.bind_repository("prj_00000000000000000000000000000000", RepositoryBinding("bind-three", "synthetic/repo", "task/a"))


    def test_registry_deserializer_is_strict_and_bounded(self):
        binding = {"binding_id": "bind-one", "repository": "synthetic/repo", "branch": "task/a", "delivery": "local"}
        project = {"project_id": PROJECT, "title": "Synthetic", "bindings": [binding]}
        document = {"schema_version": 1, "kind": "identity-registry", "projects": [project]}
        self.assertEqual(IdentityRegistry.from_dict(document).to_dict(), document)

        def with_binding(value):
            return {**document, "projects": [{**project, "bindings": [value]}]}

        malformed = [
            [], {**document, "schema_version": True}, {**document, "schema_version": 1.0},
            *({**document, "projects": value} for value in (None, "", {}, [5])),
            *({**document, "projects": [{**project, "bindings": value}]} for value in (None, "", {})),
            with_binding(5),
            *(with_binding({key: value for key, value in binding.items() if key != name}) for name in binding),
            *(with_binding({**binding, name: value}) for name in binding for value in (5, None, [])),
        ]
        for value in malformed:
            with self.subTest(value=value), self.assertRaises(IdentityError):
                IdentityRegistry.from_dict(value)
        with self.assertRaises(IdentityError):
            IdentityRegistry([]).create_project("Synthetic", project_id="")


class CatalogTests(unittest.TestCase):
    def test_revision_lookup_alias_and_search_are_deterministic(self):
        first = prompt(aliases=["old-A1"])
        second = prompt(revision=2, title="A later implementation")
        catalog = PromptCatalog([first, second], catalog_id="synthetic")
        self.assertEqual(catalog.lookup(PROJECT + ":A1").revision, 2)
        self.assertEqual(catalog.lookup("old-A1").revision, 2)
        self.assertEqual(catalog.search("later")[0].revision, 2)
        self.assertEqual(catalog.to_bytes(), catalog.to_bytes())
        self.assertEqual(PromptCatalog([second, first], catalog_id="synthetic").to_bytes(), catalog.to_bytes())

    def test_latest_revision_does_not_depend_on_insertion_order(self):
        catalog = PromptCatalog([prompt(revision=revision) for revision in (2, 10, 3)] + [prompt("B1")])
        self.assertEqual(catalog.lookup(f"{PROJECT}:A1").revision, 10)
        self.assertEqual(catalog.lookup(f"{PROJECT}:A1", 3).revision, 3)
        catalog.add_alias("old-A1", f"{PROJECT}:A1")
        self.assertEqual(catalog.lookup("old-A1").revision, 10)
        self.assertEqual(catalog.lookup("old-A1", 2).revision, 2)
        for missing in (f"{PROJECT}:C1", f"{PROJECT}:A1x"):
            with self.subTest(missing=missing), self.assertRaises(CatalogError):
                catalog.lookup(missing)
        with self.assertRaises(CatalogError):
            catalog.add_alias("old-C1", f"{PROJECT}:C1")

    def test_rejected_prompt_leaves_the_catalog_unchanged(self):
        catalog = PromptCatalog([prompt(aliases=["taken"])])
        before = catalog.to_bytes()
        with self.assertRaises(CatalogError):
            catalog.add(prompt("B1", aliases=["free", "taken"]))
        self.assertEqual(catalog.to_bytes(), before)
        with self.assertRaises(IdentityError):
            catalog.lookup("free")
        catalog.add(prompt("C1", aliases=["free"]))
        self.assertEqual(catalog.lookup("free").local_id, "C1")

    def test_catalog_validation_checks_each_prompt_once(self):
        document = PromptCatalog([prompt("A1"), prompt("B1")]).to_dict()
        with mock.patch.object(catalog_module, "validate_contract", wraps=catalog_module.validate_contract) as validate:
            self.assertEqual(validate_catalog(document), document)
        self.assertEqual([call.args[1] for call in validate.call_args_list], ["catalog"])
        Key = StrEnum("Key", {"title": "title"})
        Key.__str__ = lambda self: "renamed"
        renamed = {Key.title if key == "title" else key: value for key, value in document["prompts"][0].items()}
        with self.assertRaisesRegex(SchemaValidationError, "missing required field 'title'"):
            validate_catalog({**document, "prompts": [renamed]})
        mismatched = {**document, "prompts": [{**document["prompts"][0], "local_id": "B1"}]}
        with self.assertRaisesRegex(CatalogError, "local_id must match"):
            validate_catalog(mismatched)

    def test_collisions_and_unknown_fields_fail_closed(self):
        with self.assertRaises(CatalogError):
            PromptCatalog([prompt(), prompt()])
        malformed = prompt(extra="reject")
        with self.assertRaises(Exception):
            validate_catalog({"schema_version": 1, "kind": "catalog", "prompts": [malformed]})

    def test_catalog_copy_rejects_colliding_key_spellings(self):
        document = PromptCatalog([prompt()]).to_dict()
        Alias = StrEnum("Alias", {"other": "other"})
        Alias.__str__ = lambda self: "first"
        document["aliases"] = {"first": f"{PROJECT}:A1", Alias.other: f"{PROJECT}:A1"}

        with self.assertRaisesRegex(CatalogError, "duplicate field name"):
            validate_catalog(document)


if __name__ == "__main__":
    unittest.main()
