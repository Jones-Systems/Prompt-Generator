"""Bounded mode-contract tests using synthetic nondispatchable fixtures."""

from __future__ import annotations

import json
import hashlib
from importlib import resources
from pathlib import Path
import tempfile
import unittest

from prompt_generator.coordination import validate_coordination, validate_sibling_or_stack
from prompt_generator.modes import (
    LEVEL_1,
    LEVEL_2,
    LEVEL_3,
    ModeActivationError,
    ModeBindingError,
    ModeResumeError,
    ModeValidationError,
    UnsupportedModeError,
    load_mode_template,
    parse_mode_template,
    project_request_digest,
    render_mode_template,
    validate_level_three,
    validate_mode,
)


ROOT = Path(__file__).parents[1]
FIXTURES = ROOT / "examples" / "synthetic"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class ModeContractTests(unittest.TestCase):
    def test_recovery_errors_do_not_echo_supplied_effect_values(self):
        for effect in ("synthetic-effect-canary", {"value": "synthetic-effect-canary"}):
            with self.subTest(effect_type=type(effect).__name__):
                document = fixture("level-2.v1.json")
                document["recovery"]["effect"] = effect
                with self.assertRaisesRegex(ModeResumeError, "unsupported recovery effect") as caught:
                    validate_mode(document)
                self.assertNotIn("synthetic-effect-canary", str(caught.exception))

    def test_each_versioned_mode_is_explicit_and_nondispatchable(self):
        for name, mode in (
            ("level-1.v1.json", LEVEL_1),
            ("level-2.v1.json", LEVEL_2),
            ("level-3.v1.json", LEVEL_3),
        ):
            document = validate_mode(fixture(name))
            self.assertEqual(document["mode"], mode)
            self.assertFalse(document["dispatchable"])

    def test_templates_keep_composer_instruction_outside_payload(self):
        for mode in (LEVEL_1, LEVEL_2, LEVEL_3):
            document = load_mode_template(mode, root=ROOT)
            rendered = render_mode_template(document, ephemeral=(mode == LEVEL_3))
            self.assertEqual(parse_mode_template(rendered), document)
            payload = rendered.split("```json\n", 1)[1].split("\n```", 1)[0]
            self.assertNotIn("@Web search", payload)

    def test_packaged_templates_are_available_without_checkout_lookup(self):
        for mode in (LEVEL_1, LEVEL_2, LEVEL_3):
            resource = resources.files("prompt_generator").joinpath("templates", f"{mode}.md")
            self.assertTrue(resource.is_file())
            self.assertEqual(resource.read_bytes(), (ROOT / "templates" / f"{mode}.md").read_bytes())

    def test_level_one_requires_explicit_fallback(self):
        document = fixture("level-1.v1.json")
        document["activation"]["explicit_fallback"] = False
        with self.assertRaises(ModeActivationError):
            validate_mode(document)

    def test_level_two_requires_intake_and_rejects_cross_mode_handle(self):
        document = fixture("level-2.v1.json")
        document["instructions"]["complete"] = False
        with self.assertRaises(ModeActivationError):
            validate_mode(document)
        document = fixture("level-2.v1.json")
        document["workspace_handle"] = "ws-01.AAAAAAAAAAAAAAAAAAAAAA"
        with self.assertRaises(ModeValidationError):
            validate_mode(document)

    def test_level_three_requires_exact_app_and_project_request_shape(self):
        document = fixture("level-3.v1.json")
        document["app"]["name"] = "ChatGPT Web Connector — Research"
        with self.assertRaises(ModeBindingError):
            validate_mode(document)
        document = fixture("level-3.v1.json")
        document["project_request"]["connector_tools"] = ["read"]
        with self.assertRaises(ModeBindingError):
            validate_mode(document)

    def test_unknown_effect_and_stale_resume_fail_closed(self):
        document = fixture("level-2.v1.json")
        document["recovery"]["effect"] = "unknown"
        document["recovery"]["status"] = "unknown"
        with self.assertRaises(ModeResumeError):
            validate_mode(document)
        document = fixture("level-3.v1.json")
        document["resume"]["fresh"] = False
        with self.assertRaises(ModeResumeError):
            validate_mode(document)

    def test_level_three_resume_requires_a_new_handle_and_bound_previous_digest(self):
        document = fixture("level-3.v1.json")
        request = document["project_request"]
        digest = project_request_digest(request)
        previous_handle = "ws-01.AQEBAQEBAQEBAQEBAQEBAQ"
        document["resume"].update(
            {
                "kind": "resume",
                "project_request_sha256": digest,
                "previous_workspace_handle_sha256": hashlib.sha256(previous_handle.encode()).hexdigest(),
                "fresh": True,
            }
        )
        validate_level_three(document, previous_workspace_handle=previous_handle)
        document["resume"]["previous_workspace_handle_sha256"] = hashlib.sha256(
            request["workspace_handle"].encode()
        ).hexdigest()
        with self.assertRaises(ModeResumeError):
            validate_level_three(document, previous_workspace_handle=request["workspace_handle"])

    def test_level_three_render_is_explicitly_ephemeral(self):
        document = fixture("level-3.v1.json")
        from prompt_generator.modes import render_project_request

        with self.assertRaises(ModeBindingError):
            render_mode_template(document)
        with self.assertRaises(ModeBindingError):
            render_project_request(document["project_request"])
        rendered = render_project_request(document["project_request"], ephemeral=True)
        self.assertEqual(
            json.loads(rendered)["workspace_handle"],
            "ws-01.AAAAAAAAAAAAAAAAAAAAAA",
        )

    def test_negative_fixtures_fail_for_their_own_reason(self):
        for name, error, message in (
            ("negative/missing-activation.json", ModeValidationError, "missing required field.*: activation$"),
            ("negative/stale-level-3.json", ModeResumeError, "bound to a different ProjectRequestV2 revision"),
        ):
            with self.subTest(name=name), self.assertRaisesRegex(error, message):
                validate_mode(fixture(name))

    def test_each_guard_rejects_one_changed_field(self):
        current = fixture("level-3.v1.json")["project_request"]["workspace_handle"]
        noncanonical = current[:-1] + "B"
        cases = [
            (level, ("dispatchable",), True, ModeBindingError, "must be nondispatchable")
            for level in (LEVEL_1, LEVEL_2, LEVEL_3)
        ]
        for level, section in ((LEVEL_1, "repository"), (LEVEL_2, "repository"), (LEVEL_3, "project_request")):
            for branch in ("main", "master", "refs/heads/main", "refs/heads/master"):
                cases.append((level, (section, "branch"), branch, ModeBindingError, "non-main task branch"))
            for branch in ("HEAD", "task/x.lock", "task.lock/x", "task//x", "task/.x", "task/x.", "task/x/", "a..b", "task x"):
                cases.append((level, (section, "branch"), branch, ModeBindingError, "not a safe branch name"))
        cases += [
            (LEVEL_1, ("repository", "initial_head"), "HEAD", ModeBindingError, "initial_head must be the actual"),
            (LEVEL_1, ("repository", "initial_head"), None, ModeValidationError, "initial_head must be non-empty text"),
            (LEVEL_2, ("activation", "reason"), None, ModeValidationError, "activation.reason must be non-empty text"),
            (LEVEL_3, ("activation", "reason"), {}, ModeValidationError, "activation.reason must be non-empty text"),
            (LEVEL_1, ("goal",), "cut \ud83d", ModeValidationError, "goal must be valid UTF-8 text"),
            (LEVEL_2, ("goal",), "cut \ud83d", ModeValidationError, "goal must be valid UTF-8 text"),
            (LEVEL_3, ("project_request", "goal"), "cut \ud83d", ModeValidationError, "goal must be valid UTF-8 text"),
            (LEVEL_2, ("recovery", "effect"), ["applied"], ModeResumeError, "unsupported recovery effect"),
            (LEVEL_3, ("project_request", "delivery"), ["local-only"], ModeBindingError, "delivery is invalid"),
            (LEVEL_3, ("project_request", "publication_transport"), {}, ModeBindingError, "transport is invalid"),
            (LEVEL_3, ("project_request", "publication_transport"), "direct-github-token", ModeBindingError, "publication_transport=none"),
            (LEVEL_3, ("project_request", "delivery"), "draft-pr", ModeBindingError, "requires a publication transport"),
            (LEVEL_3, ("project_request", "workspace_handle"), noncanonical, ModeBindingError, "canonical 128-bit token"),
            (LEVEL_3, ("resume", "workspace_handle"), noncanonical, ModeResumeError, "does not match ProjectRequestV2"),
            (LEVEL_3, ("resume", "project_request_sha256"), "0" * 64, ModeResumeError, "different ProjectRequestV2 revision"),
            (LEVEL_3, ("resume", "previous_workspace_handle_sha256"), hashlib.sha256(current.encode()).hexdigest(), ModeResumeError, "reuses the current workspace handle"),
        ]
        for level, path, value, error, message in cases:
            with self.subTest(level=level, path=path, value=value):
                document = fixture(f"{level}.json")
                target = document
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
                with self.assertRaisesRegex(error, message):
                    validate_mode(document)

    def test_optional_fields_and_qualified_task_branches_remain_valid(self):
        document = fixture("level-1.v1.json")
        document["repository"].update({"initial_head": "synthetic-initial", "branch": "refs/heads/task/v1.2"})
        self.assertEqual(validate_mode(document), document)
        document = fixture("level-2.v1.json")
        document["activation"]["reason"] = "Synthetic reason"
        self.assertEqual(validate_mode(document), document)

    def test_level_three_resume_requires_the_matching_prior_handle(self):
        document = fixture("level-3.v1.json")
        previous_handle = "ws-01.AQEBAQEBAQEBAQEBAQEBAQ"
        document["resume"].update(
            {
                "kind": "resume",
                "previous_workspace_handle_sha256": hashlib.sha256(previous_handle.encode()).hexdigest(),
            }
        )
        with self.assertRaisesRegex(ModeResumeError, "supply the prior issued handle"):
            validate_mode(document)
        with self.assertRaisesRegex(ModeResumeError, "does not match the bound prior generation"):
            validate_mode(document, previous_workspace_handle="ws-02.AQEBAQEBAQEBAQEBAQEBAQ")
        self.assertEqual(validate_mode(document, previous_workspace_handle=previous_handle), document)

    def test_carrier_framing_is_exact(self):
        carrier = render_mode_template(fixture("level-2.v1.json"))
        composer, opening, rest = carrier.partition("<!-- mode-payload:begin -->\n```json\n")
        payload, closing, _ = rest.partition("```\n<!-- mode-payload:end -->\n")
        self.assertEqual(composer + opening + payload + closing, carrier)
        for name, text in (
            ("text before the payload", composer + "Note.\n\n" + opening + payload + closing),
            ("text after the payload", carrier + "Note.\n"),
            ("repeated opening", composer + opening + opening + payload + closing),
            ("repeated closing", carrier + closing),
            ("empty payload", composer + opening + closing),
            ("blank payload", composer + opening + "\n" + closing),
            ("closing before opening", composer + payload + closing + opening),
        ):
            with self.subTest(name=name), self.assertRaisesRegex(ModeValidationError, "one bounded JSON payload"):
                parse_mode_template(text)
        with self.assertRaisesRegex(ModeValidationError, "valid UTF-8 text"):
            parse_mode_template(carrier.replace("synthetic", "\ud83d", 1))

    def test_template_loading_errors_are_bounded(self):
        for mode in ("level-4.v1", "level-1.v1\x00"):
            for root in (None, ROOT):
                with self.subTest(mode=mode, root=root), self.assertRaises(UnsupportedModeError):
                    load_mode_template(mode, root=root)
        with tempfile.TemporaryDirectory() as directory:
            templates = Path(directory) / "templates"
            templates.mkdir()
            (templates / f"{LEVEL_1}.md").write_bytes(b"\xff\n")
            with self.assertRaisesRegex(ModeValidationError, "template is unavailable"):
                load_mode_template(LEVEL_1, root=Path(directory))

    def test_coordination_examples_satisfy_their_contracts(self):
        examples = ROOT / "examples" / "coordination"
        sibling = json.loads((examples / "sibling.json").read_text(encoding="utf-8"))
        stack = json.loads((examples / "stack.json").read_text(encoding="utf-8"))
        self.assertTrue(validate_coordination(sibling))
        self.assertTrue(validate_sibling_or_stack(sibling))
        self.assertTrue(validate_sibling_or_stack(stack))


if __name__ == "__main__":
    unittest.main()
