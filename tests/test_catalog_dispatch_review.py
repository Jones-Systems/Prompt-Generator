import unittest

from prompt_generator.catalog import PromptCatalog
from prompt_generator.contracts import canonical_json_bytes, canonical_json_loads
from prompt_generator.dispatch import (
    Carrier,
    DispatchCollisionError,
    DispatchError,
    DispatchLedger,
    DispatchRequest,
    DispatchRecord,
    DuplicateDispatchError,
    NonDispatchableCarrierError,
    payload_digest,
)
from prompt_generator.identity import project_id_from_seed, qualify_prompt_id
from prompt_generator.reviews import ReviewError, ReviewEvidence, ReviewLedger, digest


PROJECT = project_id_from_seed("catalog-dispatch-review-fixture")


def prompt(local_id="A1", revision=1, *, lineage=None, aliases=None, title="Synthetic prompt"):
    return {
        "schema_version": 1,
        "kind": "prompt",
        "prompt_id": qualify_prompt_id(PROJECT, local_id),
        "local_id": local_id,
        "revision": revision,
        "workflow": "implementation",
        "title": title,
        "outcome": {"summary": "Make one bounded artifact", "success_criteria": ["Artifact exists"]},
        "scope": {"included": ["Synthetic data"], "excluded": ["Remote execution"]},
        "authority": {"required": ["Task authorization"], "forbidden": ["Deployment"]},
        "freshness": {"source_revision": "fixture-1", "checked_at": "2026-01-01T00:00:00Z"},
        "dependencies": {"requires": [], "gates": []},
        "ownership": {"accountable": "fixture-owner", "writer_scope": ["src/"]},
        "outputs": {"artifacts": ["artifact"], "formats": ["json"]},
        "verification": {"checks": ["unit"]},
        "continuity": {"checkpoint": "record state", "recovery": "resume state"},
        "finish_line": {"criteria": ["checked"], "owner": "fixture-owner"},
        "reporting": {"fields": ["summary"]},
        "lineage": lineage or {},
        "aliases": aliases or [],
        "intentional_gaps": [],
        "repository_bindings": [],
        "provenance": {"source": "synthetic", "source_revision": "fixture-1", "imported": False},
    }


class DispatchAndReviewTests(unittest.TestCase):
    def test_alias_revision_carrier_and_lineage_guards(self):
        old = prompt(aliases=["old-A1"])
        correction = prompt("B1", lineage={"corrects": [old["prompt_id"]]})
        catalog = PromptCatalog([old, correction])
        ledger = DispatchLedger()
        carrier = Carrier("carrier-a")
        ledger.record("old-A1", 1, carrier, payload="payload", catalog=catalog)
        with self.assertRaises(DuplicateDispatchError):
            ledger.record(old["prompt_id"], 1, carrier, payload="payload", catalog=catalog)
        with self.assertRaises(DuplicateDispatchError):
            ledger.record(correction["prompt_id"], 1, carrier, payload="new", catalog=catalog)
        self.assertTrue(ledger.check(correction["prompt_id"], 1, Carrier("carrier-b"), payload="new", catalog=catalog))
        self.assertEqual(ledger.records[0].payload_digest, payload_digest("payload"))

    def test_review_is_bound_to_exact_source_and_payload(self):
        prompt_id = qualify_prompt_id(PROJECT, "A2")
        ledger = ReviewLedger()
        ledger.record(
            prompt_id=prompt_id,
            revision=1,
            source_revision="source-1",
            payload_digest=digest("payload-1"),
            source_digest=digest("whole-1"),
            reviewer="reviewer-a",
        )
        self.assertTrue(ledger.is_valid(prompt_id, 1, source_revision="source-1", payload_digest=digest("payload-1"), source_digest=digest("whole-1"), reviewer="reviewer-a"))
        self.assertFalse(ledger.is_valid(prompt_id, 1, source_revision="source-2", payload_digest=digest("payload-1"), source_digest=digest("whole-1"), reviewer="reviewer-a"))
        self.assertFalse(ledger.is_valid(prompt_id, 1, source_revision="source-1", payload_digest=digest("payload-2"), source_digest=digest("whole-1"), reviewer="reviewer-a"))
        for revision, outcome in enumerate(("fail", "rejected", "pending"), start=2):
            with self.subTest(outcome=outcome):
                ledger.record(
                    prompt_id=prompt_id, revision=revision, source_revision="source-1",
                    payload_digest=digest("payload-1"), reviewer="reviewer-a", outcome=outcome,
                )
                self.assertFalse(ledger.is_valid(prompt_id, revision, source_revision="source-1", payload_digest=digest("payload-1")))
        self.assertEqual(len(ledger.invalidate_if_changed(prompt_id, 1, source_revision="source-2", payload_digest=digest("payload-1"))), 1)

    def test_review_notes_round_trip_accepts_empty_and_populated_arrays(self):
        empty = ReviewLedger()
        empty.record(
            prompt_id=qualify_prompt_id(PROJECT, "A5"),
            revision=1,
            source_revision="source-1",
            payload_digest=digest("payload-empty"),
            reviewer="reviewer-a",
            notes=[],
        )
        empty_document = empty.to_dict()
        self.assertNotIn("notes", empty_document["entries"][0])
        restored_empty = ReviewLedger.from_dict(empty_document)
        self.assertEqual(restored_empty.to_dict(), empty_document)
        self.assertEqual(
            ReviewLedger.from_dict(canonical_json_loads(empty.to_bytes())).to_bytes(),
            empty.to_bytes(),
        )

        populated = ReviewLedger()
        populated.record(
            prompt_id=qualify_prompt_id(PROJECT, "A6"),
            revision=1,
            source_revision="source-1",
            payload_digest=digest("payload-populated"),
            reviewer="reviewer-a",
            notes=["first note", "second note"],
        )
        populated_document = populated.to_dict()
        self.assertEqual(populated_document["entries"][0]["notes"], ["first note", "second note"])
        restored_populated = ReviewLedger.from_dict(populated_document)
        self.assertEqual(restored_populated.to_dict(), populated_document)
        self.assertEqual(
            ReviewLedger.from_dict(canonical_json_loads(populated.to_bytes())).to_bytes(),
            populated.to_bytes(),
        )

        malformed = {"entries": [dict(populated_document["entries"][0])]}
        malformed["entries"][0]["notes"] = "not-an-array"
        with self.assertRaises(ReviewError):
            ReviewLedger.from_dict({**populated_document, "entries": malformed["entries"]})

    def test_dispatch_and_carrier_wire_types_are_strict(self):
        with self.assertRaises(NonDispatchableCarrierError):
            Carrier.from_value({"carrier_id": "carrier-a", "dispatchable": "false"})
        request = {
            "schema_version": 1,
            "kind": "dispatch-request",
            "prompt_id": qualify_prompt_id(PROJECT, "A3"),
            "revision": 1,
            "carrier": {"carrier_id": "carrier-a", "dispatchable": False},
            "payload": "payload",
        }
        record = DispatchRecord.from_request(DispatchRequest.from_value(request)).to_dict()
        with self.assertRaises(DispatchError):
            DispatchLedger.from_dict({"schema_version": True, "kind": "dispatch-ledger", "records": []})
        record["schema_version"] = True
        with self.assertRaises(DispatchError):
            DispatchLedger.from_dict({"schema_version": 1, "kind": "dispatch-ledger", "records": [record]})

    def test_review_wire_types_are_strict(self):
        prompt_id = qualify_prompt_id(PROJECT, "A4")
        ledger = ReviewLedger()
        ledger.record(
            prompt_id=prompt_id,
            revision=1,
            source_revision="source-1",
            payload_digest=digest("payload-1"),
            reviewer="reviewer-a",
        )
        document = ledger.to_dict()
        document["schema_version"] = True
        with self.assertRaises(ReviewError):
            ReviewLedger.from_dict(document)
        document = ledger.to_dict()
        document["entries"][0]["kind"] = "review-record"
        with self.assertRaises(ReviewError):
            ReviewLedger.from_dict(document)

    def test_lineage_guard_does_not_depend_on_recording_order(self):
        original = prompt()
        correction = prompt("B1", lineage={"corrects": [original["prompt_id"]]})
        catalog = PromptCatalog([original, correction])
        for first, second in ((original, correction), (correction, original)):
            for options in ({"catalog": catalog}, {}):
                with self.subTest(first=first["local_id"], catalog=bool(options)):
                    def arguments(item):
                        return {"payload": item["local_id"], "lineage": item["lineage"].get("corrects", ()), **options}

                    ledger = DispatchLedger()
                    ledger.record(first["prompt_id"], 1, "carrier-a", **arguments(first))
                    decision = ledger.check(second["prompt_id"], 1, "carrier-a", **arguments(second))
                    self.assertFalse(decision)
                    self.assertEqual(decision.reason, "lineage already recorded for carrier")
                    self.assertEqual(decision.conflict.prompt_id, first["prompt_id"])
                    with self.assertRaises(DuplicateDispatchError):
                        ledger.record(second["prompt_id"], 1, "carrier-a", **arguments(second))
                    self.assertTrue(ledger.check(second["prompt_id"], 1, "carrier-b", **arguments(second)))

    def test_own_earlier_record_does_not_block_a_later_revision(self):
        original, correction = qualify_prompt_id(PROJECT, "A1"), qualify_prompt_id(PROJECT, "B1")
        ledger = DispatchLedger()
        ledger.record(original, 2, "carrier-a", payload="two", lineage=[original, correction])
        self.assertTrue(ledger.check(original, 3, "carrier-a", payload="three"))

    def test_dispatch_digest_must_match_supplied_payload(self):
        prompt_id = qualify_prompt_id(PROJECT, "A5")
        request = {"schema_version": 1, "kind": "dispatch-request", "prompt_id": prompt_id, "revision": 1, "carrier": "carrier-a", "payload": "payload"}
        ledger = DispatchLedger()
        with self.assertRaisesRegex(DispatchCollisionError, "payload_digest does not match payload"):
            ledger.record({**request, "payload_digest": payload_digest("other")})
        with self.assertRaisesRegex(DispatchCollisionError, "payload_digest does not match payload"):
            ledger.record(prompt_id, 1, "carrier-a", "payload", payload_digest_value=payload_digest("other"))
        self.assertEqual(ledger.records, ())
        ledger.record({**request, "payload_digest": payload_digest("payload")})
        self.assertEqual(ledger.records[0].payload_digest, payload_digest("payload"))

    def test_review_digest_must_match_supplied_payload_and_source(self):
        fields = {
            "prompt_id": qualify_prompt_id(PROJECT, "A5"), "revision": 1, "source_revision": "source-1",
            "payload_digest": digest("payload"), "reviewer": "reviewer-a",
        }
        for name in ("payload", "source"):
            conflicting = {**fields, name: name, f"{name}_digest": digest("other")}
            matching = {**fields, name: name, f"{name}_digest": digest(name)}
            with self.subTest(name=name):
                ledger = ReviewLedger()
                with self.assertRaisesRegex(ReviewError, f"{name}_digest does not match {name}"):
                    ledger.record(**conflicting)
                with self.assertRaisesRegex(ReviewError, f"{name}_digest does not match {name}"):
                    ledger.record(conflicting)
                self.assertEqual(ledger.entries, ())
                self.assertEqual(ledger.record(**matching), ledger.record(matching))
        self.assertIsNone(ReviewLedger().record(**fields, payload=None, source=None, source_digest=None).source_digest)

    def test_recorded_review_digests_are_immutable(self):
        evidence = ReviewEvidence(
            qualify_prompt_id(PROJECT, "A1"), 1, "source-1", digest("payload"), "reviewer-a",
            source_digest=digest("source"),
        )
        for entry in (evidence, evidence.to_dict()):
            self.assertEqual(ReviewLedger().record(entry, payload="payload", source="source"), evidence)
            for supplied in ({"payload": "other"}, {"source": "other"}, {"payload_digest": digest("other")}):
                with self.subTest(entry=type(entry).__name__, field=next(iter(supplied))):
                    ledger = ReviewLedger()
                    with self.assertRaisesRegex(ReviewError, "does not match"):
                        ledger.record(entry, **supplied)
                    self.assertEqual(ledger.entries, ())

    def test_carrier_id_rejects_surrounding_whitespace(self):
        prompt_id = qualify_prompt_id(PROJECT, "A5")
        ledger = DispatchLedger()
        ledger.record(prompt_id, 1, "carrier-a", payload="payload")
        for carrier_id in (" carrier-a", "carrier-a ", "carrier-a\n"):
            with self.subTest(carrier_id=carrier_id):
                with self.assertRaisesRegex(NonDispatchableCarrierError, "leading or trailing whitespace"):
                    ledger.record(prompt_id, 1, carrier_id, payload="payload")
        self.assertEqual(len(ledger.records), 1)

    def test_previously_written_ledgers_reload_to_identical_bytes(self):
        original, correction = qualify_prompt_id(PROJECT, "A1"), qualify_prompt_id(PROJECT, "B1")

        def record(prompt_id, carrier_id, **extra):
            carrier = {"carrier_id": carrier_id, "dispatchable": False, "kind": "markdown"}
            return {
                "schema_version": 1, "kind": "dispatch-record", "prompt_id": prompt_id, "revision": 1,
                "carrier_id": carrier_id, "carrier_digest": payload_digest(carrier),
                "payload_digest": payload_digest("payload"), "status": "recorded", **extra,
            }

        # Entries that today's input checks refuse must stay readable as history.
        dispatches = canonical_json_bytes({"schema_version": 1, "kind": "dispatch-ledger", "records": [
            record(original, "carrier-a"),
            record(original, "carrier-a "),
            record(correction, "carrier-a", lineage=[original]),
        ]})
        self.assertEqual(DispatchLedger.from_dict(canonical_json_loads(dispatches)).to_bytes(), dispatches)
        reviews = canonical_json_bytes({"schema_version": 1, "kind": "review-ledger", "entries": [{
            "schema_version": 1, "kind": "review-evidence", "prompt_id": original, "revision": 1,
            "source_revision": "source-1", "payload_digest": digest("payload"), "source_digest": digest("source"),
            "reviewer": "reviewer-a", "outcome": "pending", "notes": ["note"],
        }]})
        self.assertEqual(ReviewLedger.from_dict(canonical_json_loads(reviews)).to_bytes(), reviews)

    def test_review_status_reports_the_outcome_of_exact_evidence(self):
        prompt_id = qualify_prompt_id(PROJECT, "A6")
        exact = {"source_revision": "source-1", "payload_digest": digest("payload")}
        for outcome in ("fail", "rejected", "pending"):
            with self.subTest(outcome=outcome):
                ledger = ReviewLedger()
                ledger.record(prompt_id=prompt_id, revision=1, source_revision="source-0", payload="old", reviewer="reviewer-a")
                evidence = ledger.record(prompt_id=prompt_id, revision=1, reviewer="reviewer-b", outcome=outcome, **exact)
                status = ledger.status(prompt_id, 1, **exact)
                self.assertFalse(status)
                self.assertEqual(status.reason, f"exact source revision and payload review outcome is {outcome}")
                self.assertEqual(status.evidence, evidence)
                for changed in ({"payload_digest": digest("new")}, {"source_revision": "source-2"}, {"source_digest": digest("source")}):
                    drifted = ledger.status(prompt_id, 1, **{**exact, **changed})
                    self.assertFalse(drifted)
                    self.assertIn("invalidated by source or payload change", drifted.reason)

    def test_records_do_not_keep_caller_lists(self):
        prompt_id, parent = qualify_prompt_id(PROJECT, "A7"), qualify_prompt_id(PROJECT, "A1")
        evidence = ReviewEvidence(prompt_id, 1, "source-1", digest("payload"), "reviewer-a", notes=["note"])
        reloaded = ReviewLedger.from_dict(canonical_json_loads(ReviewLedger([evidence]).to_bytes()))
        self.assertEqual(reloaded.record(evidence), evidence)
        self.assertEqual(hash(reloaded.entries[0]), hash(evidence))
        lineage = [parent]
        request = DispatchRequest(prompt_id, 1, Carrier("carrier-a"), payload_digest("payload"), lineage=lineage)
        record = DispatchRecord(prompt_id, 1, "carrier-a", request.carrier.digest, request.payload_digest, lineage=lineage)
        ledger = DispatchLedger([record])
        lineage.append("not-a-prompt-id")
        self.assertEqual(request.lineage, (parent,))
        self.assertEqual(DispatchLedger.from_dict(canonical_json_loads(ledger.to_bytes())).records, (record,))


if __name__ == "__main__":
    unittest.main()
