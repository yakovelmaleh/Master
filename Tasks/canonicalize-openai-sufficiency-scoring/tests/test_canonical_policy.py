import copy
import math
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import canonical_policy as policy
from cloud_control import ControlError
from protocol import digest


def response():
    value = policy.previous.numeric.synthetic_response("tiny-positive")
    value.model = "gpt-4.1-mini-2025-04-14"
    value.choices[0].message.content = "0"
    token = value.choices[0].logprobs.content[0]
    token.token, token.logprob = "0", -0.06194877624511719
    token.top_logprobs = [NS(token="0", logprob=-0.06195068359375),
                         NS(token="1", logprob=-2.81195068359375)]
    return value


class PolicyTests(unittest.TestCase):
    def test_exact_observed_values_use_top_pair_preserving_raw(self):
        value = response()
        original = copy.deepcopy(value)
        adjusted, raw, annotation = policy.adjust(value, value.model)
        self.assertEqual(value, original)
        self.assertEqual(raw, policy.previous.numeric.response_evidence(value, value.model))
        self.assertEqual(annotation["raw_numeric_sha256"], digest(raw))
        self.assertEqual(annotation["score"], 0.06008665017400762)
        self.assertTrue(annotation["generated_value_replaced"])
        self.assertFalse(annotation["common_offset_applied"])
        self.assertEqual(adjusted.choices[0].logprobs.content[0].logprob, -0.06195068359375)

    def test_exact_tolerance_boundary_and_next_float(self):
        for delta, accepts in ((.0001, True), (math.nextafter(.0001, 0), True),
                               (math.nextafter(.0001, math.inf), False)):
            value = response()
            token = value.choices[0].logprobs.content[0]
            token.top_logprobs[0].logprob, token.logprob = 0., -delta
            with self.subTest(delta=delta):
                if accepts:
                    policy.adjust(value, value.model)
                else:
                    with self.assertRaises(ControlError):
                        policy.adjust(value, value.model)

    def test_each_original_number_must_be_finite_numeric_within_positive_limit(self):
        for source in ("generated", "top0", "top1"):
            for number in (float("nan"), float("inf"), -float("inf"), True, "0",
                           math.nextafter(.0001, math.inf)):
                value = response()
                token = value.choices[0].logprobs.content[0]
                target = token if source == "generated" else token.top_logprobs[int(source[-1])]
                target.logprob = number
                with self.subTest(source=source, number=number), self.assertRaises((ControlError, ValueError)):
                    policy.adjust(value, value.model)

    def test_top_conflicts_missing_classes_and_generated_identity_reject(self):
        for mutation in ("duplicate", "missing", "token", "output", "refused", "model", "usage", "length"):
            value = response()
            token = value.choices[0].logprobs.content[0]
            if mutation == "duplicate":
                token.top_logprobs.append(NS(token="0", logprob=token.logprob))
            elif mutation == "missing":
                token.top_logprobs.pop(0)
            elif mutation == "token":
                token.token = "1"
            elif mutation == "output":
                value.choices[0].message.content = "01"
            elif mutation == "refused":
                value.choices[0].message.refusal = "refused"
            elif mutation == "model":
                value.model = "other"
            elif mutation == "usage":
                value.usage.prompt_tokens = True
            else:
                value.choices[0].logprobs.content.append(copy.deepcopy(token))
            with self.subTest(mutation=mutation), self.assertRaises((ControlError, ValueError)):
                policy.adjust(value, "gpt-4.1-mini-2025-04-14")

    def test_compatible_scores_unchanged_and_offsets_distinct(self):
        for lp0, lp1 in ((-.2, -1.7), (0., -.1), (-10**20, -10**20 + 1), (.0001, -3.)):
            value = response()
            token = value.choices[0].logprobs.content[0]
            token.logprob = token.top_logprobs[0].logprob = lp0
            token.top_logprobs[1].logprob = lp1
            _, _, old = policy.previous.adjust(value, value.model)
            _, _, new = policy.adjust(value, value.model)
            self.assertEqual(new["score"], old["score"])
            self.assertFalse(new["generated_value_replaced"])
            self.assertEqual(new["common_offset_applied"], lp0 > 0)
        value = response()
        token = value.choices[0].logprobs.content[0]
        token.logprob, token.top_logprobs[0].logprob = .00008, .00009
        _, _, annotation = policy.adjust(value, value.model)
        self.assertTrue(annotation["common_offset_applied"])
        self.assertTrue(annotation["generated_value_replaced"])


if __name__ == "__main__":
    unittest.main()
