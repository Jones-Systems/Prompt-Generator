from pathlib import Path
import unittest

from prompt_generator.contracts import parse_json_bytes
from prompt_generator.coordination import (
    CoordinationError,
    CoordinationGate,
    CoordinationUnavailableError,
    GateResult,
    require_coordination,
    validate_coordination,
    validate_sibling_or_stack,
    validate_stack,
)


ROOT = Path(__file__).parents[1]


class CoordinationTests(unittest.TestCase):
    def test_coordination_gate_owns_its_inputs(self):
        participants = ["real"]
        required = ["real"]
        gates = [GateResult("real", "fail")]
        gate = CoordinationGate("real", participants, gates, required)
        original = validate_coordination(gate)
        self.assertFalse(original.ready)
        participants.clear()
        required.clear()
        gates.clear()
        self.assertEqual((gate.participants, gate.required_participants), (("real",), ("real",)))
        self.assertEqual(gate.gates, (GateResult("real", "fail"),))
        self.assertEqual(validate_coordination(gate), original)

    def test_gate_membership_checks_scale_with_participants(self):
        class GateID(str):
            comparisons = 0
            __hash__ = str.__hash__

            def __eq__(self, other):
                GateID.comparisons += 1
                return super().__eq__(other)

        participants = tuple(f"participant-{index}" for index in range(64))
        gates = tuple(GateResult(GateID(participant), "pass") for participant in participants)
        gate = CoordinationGate(participants[0], participants, gates)
        GateID.comparisons = 0
        self.assertTrue(validate_coordination(gate).ready)
        self.assertLess(GateID.comparisons, 4 * len(participants))

    def test_fictional_silent_and_unavailable_gates_fail_closed(self):
        decision = validate_coordination({"coordinator": "fictional-coordinator", "participants": ["fictional-coordinator"], "required_participants": ["review"], "gates": {}})
        self.assertFalse(decision)
        with self.assertRaises(CoordinationUnavailableError):
            require_coordination({"coordinator": "real", "participants": ["real"], "required_participants": ["review"], "gates": {"review": "unavailable"}})

    def test_duplicate_gate_ids_are_rejected_in_both_orders(self):
        for statuses in (("pass", "fail"), ("fail", "pass")):
            with self.assertRaisesRegex(CoordinationError, "duplicate gate_id: review"):
                validate_coordination({
                    "coordinator": "real",
                    "participants": ["real", "review"],
                    "required_participants": ["review"],
                    "gates": [
                        {"gate_id": "review", "status": statuses[0]},
                        {"gate_id": "review", "status": statuses[1]},
                    ],
                })

    def test_sibling_default_and_stack_cumulative_parent_contract(self):
        self.assertTrue(validate_sibling_or_stack({"mode": "sibling"}))
        self.assertFalse(validate_sibling_or_stack({"mode": "sibling", "depends_on": "base"}))
        layers = [
            {"branch": "task/base", "oid": "aaa", "layer": 1, "path_prefix": "src/base", "checks": ["base"], "cumulative_checks": ["base"]},
            {"branch": "task/child", "oid": "bbb", "layer": 2, "path_prefix": "src/base/child", "parent_branch": "task/base", "parent_oid": "aaa", "parent_current_oid": "aaa", "checks": ["child"], "cumulative_checks": ["base", "child"]},
        ]
        self.assertTrue(validate_stack(layers))
        layers[1]["parent_current_oid"] = "changed"
        self.assertFalse(validate_stack(layers))

    def test_stack_requires_current_parent_oid_and_rejects_boolean_coercion(self):
        layers = [
            {"branch": "task/base", "oid": "aaa", "layer": 1, "path_prefix": "src/base", "checks": ["base"], "cumulative_checks": ["base"]},
            {"branch": "task/child", "oid": "bbb", "layer": 2, "path_prefix": "src/base/child", "parent_branch": "task/base", "parent_oid": "aaa", "checks": ["child"], "cumulative_checks": ["base", "child"]},
        ]
        decision = validate_stack(layers)
        self.assertFalse(decision)
        self.assertIn("missing current parent OID", " ".join(decision.failures))
        layers[1]["parent_current_oid"] = "aaa"
        layers[1]["parent_invalidated"] = "false"
        with self.assertRaises(CoordinationError):
            validate_stack(layers)

    def test_failed_gate_blocks_when_not_required(self):
        gate = {"coordinator": "real", "participants": ["real"], "gates": {"real": "pass", "extra": "pass"}}
        self.assertTrue(validate_coordination(gate))
        gate["gates"]["extra"] = "fail"
        decision = validate_coordination(gate)
        self.assertFalse(decision)
        self.assertEqual(decision.failures, ("failed gate: extra",))

    def test_required_participants_default_matches_mapping_input(self):
        gates = (GateResult("real", "pass"),)
        value = {"coordinator": "real", "participants": ["real", "review"], "gates": {"real": "pass"}}
        direct = validate_coordination(CoordinationGate("real", ("real", "review"), gates))
        self.assertEqual(direct.failures, ("silent required gate: review",))
        self.assertEqual(direct, validate_coordination(value))
        self.assertTrue(validate_coordination(CoordinationGate("real", ("real", "review"), gates, ())))
        self.assertTrue(validate_coordination({**value, "required_participants": []}))

    def test_gate_name_does_not_select_the_error_class(self):
        for gate_id in ("unavailable-check", "silent-check"):
            with self.subTest(gate_id=gate_id):
                gate = {"coordinator": "real", "participants": ["real"], "required_participants": [gate_id], "gates": {gate_id: "fail"}}
                with self.assertRaises(CoordinationError) as caught:
                    require_coordination(gate)
                self.assertNotIsInstance(caught.exception, CoordinationUnavailableError)
                gate["gates"][gate_id] = "silent"
                with self.assertRaises(CoordinationUnavailableError):
                    require_coordination(gate)

    def test_explicit_sibling_with_overlapping_paths_is_refused(self):
        decision = validate_sibling_or_stack({"mode": "sibling"}, changed_paths=["src/a.py", "src/b.py"], sibling_paths=["src/b.py"])
        self.assertFalse(decision)
        self.assertEqual(decision.reason, "dependent or overlapping work must be stacked")
        self.assertTrue(validate_sibling_or_stack({"mode": "sibling"}, changed_paths=["src/a.py"], sibling_paths=["src/b.py"]))

    def test_coordination_examples_satisfy_their_branch_contract(self):
        for name in ("sibling", "stack"):
            with self.subTest(name=name):
                example = parse_json_bytes((ROOT / "examples" / "coordination" / f"{name}.json").read_bytes())
                decision = validate_sibling_or_stack(example)
                self.assertTrue(decision, decision.failures)
                self.assertEqual(decision.mode, name)


if __name__ == "__main__":
    unittest.main()
