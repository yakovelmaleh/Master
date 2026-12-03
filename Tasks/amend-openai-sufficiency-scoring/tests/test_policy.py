import copy
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import amendment_policy as policy


class PolicyTests(unittest.TestCase):
    def response(self, zero=-11.124980926513672, one=1.9073486328125e-05):
        response = policy.numeric.synthetic_response("valid")
        token = response.choices[0].logprobs.content[0]
        token.logprob = one
        token.top_logprobs[0].logprob = zero
        token.top_logprobs[1].logprob = one
        return response

    def test_common_offset_preserves_raw_and_relative_score(self):
        response = self.response()
        raw = policy.numeric.response_evidence(response, response.model)
        adjusted, captured, annotation = policy.adjust(response, response.model)
        self.assertEqual(raw, captured)
        self.assertEqual(raw, policy.numeric.response_evidence(response, response.model))
        self.assertEqual(annotation["score"], 0.9999852610180254)
        self.assertEqual(adjusted.choices[0].logprobs.content[0].top_logprobs[0].logprob, -11.125)
        self.assertTrue(annotation["adjusted"])
        with self.assertRaisesRegex(ValueError, "Invalid class"):
            policy.numeric.positive_score(response)
        reconstructed = policy.reconstruct(raw, response.model)
        self.assertIsNone(reconstructed.id)
        self.assertEqual(policy.adjust(reconstructed, response.model)[2], annotation)

    def test_nonpositive_scores_and_raw_usage_unchanged(self):
        for zero in (-100.0, -11.125, -.7, 0.0, 1e-8, 1e-5, 1e-4):
            for one in (-100.0, -11.125, -.7, 0.0, 1e-8, 1e-5, 1e-4):
                with self.subTest(zero=zero, one=one):
                    response = self.response(zero, one)
                    fixed, _, annotation = policy.adjust(response, response.model)
                    maximum = max(zero, one)
                    expected = math.exp(one - maximum) / (
                        math.exp(zero - maximum) + math.exp(one - maximum))
                    self.assertAlmostEqual(annotation["score"], expected, places=15)
                    if max(zero, one) <= 0:
                        self.assertEqual(policy.numeric.positive_score(fixed),
                                         policy.numeric.positive_score(response))
        response = self.response(-10**20, -10**20 + 1)
        fixed = policy.adjust(response, response.model)[0]
        self.assertEqual(policy.numeric.positive_score(fixed), policy.numeric.positive_score(response))

    def test_rejects_original_invalid_values_and_structures(self):
        for value in (float("nan"), float("inf"), -float("inf"), True, "0",
                      math.nextafter(1e-4, math.inf), .001, 1):
            with self.subTest(value=value), self.assertRaises(policy.ControlError):
                policy.adjust(self.response(zero=value), "synthetic-model")
        for case in ("conflicting", "missing-class", "non-numeric"):
            with self.subTest(case=case), self.assertRaises(policy.ControlError):
                policy.adjust(policy.numeric.synthetic_response(case), "synthetic-model")
        response = self.response()
        response.usage.completion_tokens = 2
        with self.assertRaises(ValueError):
            policy.adjust(response, response.model)
        with self.assertRaises(policy.ControlError):
            policy.adjust(self.response(), "wrong-model")

    def test_original_conflict_cannot_disappear_after_subtraction(self):
        response = self.response(zero=0.0, one=1e-4)
        duplicate = copy.deepcopy(response.choices[0].logprobs.content[0].top_logprobs[0])
        duplicate.logprob = math.nextafter(0.0, 1.0)
        self.assertEqual(duplicate.logprob - 1e-4, -1e-4)
        response.choices[0].logprobs.content[0].top_logprobs.append(duplicate)
        with self.assertRaisesRegex(policy.ControlError, "Conflicting original"):
            policy.adjust(response, response.model)

    def test_exact_batches_keep_every_row_and_only_reduce_future_per_row_term(self):
        config = {"schema": "openai-instability-prompt-v1", "batch_rows": 400, "request_attempts": 3}
        prepared = {"entries": {
            policy.cell_key(*cell): {"partitions": {
                split: {"rows": rows} for split, rows in (
                    ("validation", 314 if cell[0] == "Jira" else 1222),
                    ("test", 316 if cell[0] == "Jira" else 1223))
            }} for cell in policy.CELLS
        }}
        batches = policy.batches(prepared, config)
        self.assertEqual(len(batches), 40)
        original = policy.control_requests("validate", prepared, config)
        self.assertEqual(sum(original - policy.batch_limit(prepared, config, b) for b in batches), 444000)
        self.assertEqual(policy.schedule(prepared, config)["requests"], 2558920)
        for key, entry in prepared["entries"].items():
            for split, part in entry["partitions"].items():
                covered = [i for b in batches if b["cell"] == key and b["split"] == split
                           for i in range(b["start"], b["start"] + b["rows"])]
                self.assertEqual(covered, list(range(part["rows"])))
        with self.assertRaises(policy.ControlError):
            policy.batch_limit(prepared, config, {**batches[0], "rows": 313})
        with self.assertRaises(policy.ControlError):
            policy.batch_limit(prepared, config, {**batches[0], "start": False})

    def test_short_final_batch_refuses_every_outside_operation(self):
        from amended_ledger import AmendedLedger
        ledger = object.__new__(AmendedLedger)
        ledger.target = {"split": "test", "cell": "Qt-20-text", "start": 1200, "rows": 23}
        for name in ("test-Qt-20-text-1199", "test-Qt-20-text-1223",
                     "validation-Qt-20-text-1200", "test-Qt-20-structured-1200"):
            with self.subTest(name=name), self.assertRaisesRegex(policy.ControlError, "next batch"):
                ledger.begin("unused", name, 0, "inference", {})


if __name__ == "__main__":
    unittest.main()
