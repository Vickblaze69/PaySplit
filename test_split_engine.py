import unittest

from split_engine import SplitRule, SplitRuleError, percent_of, plan_split

NAIRA = 100  # kobo


def rule(rid, method, value, priority, order=None, kind="beneficiary", active=True):
    return SplitRule(
        rule_id=rid, name=rid, destination_type=kind, destination_ref=f"{kind}:{rid}",
        method=method, value=value, priority=priority,
        created_order=order if order is not None else int(rid.strip("r") or 0), active=active,
    )


class SplitEngineTests(unittest.TestCase):
    def test_brief_example_600k(self):
        # The role brief: 10% to one destination, N100k to mother, N50k to brother, save N200k.
        rules = [
            rule("r1", "percentage", 1000, 1, kind="destination"),
            rule("r2", "fixed", 100_000 * NAIRA, 2),
            rule("r3", "fixed", 50_000 * NAIRA, 3),
            rule("r4", "fixed", 200_000 * NAIRA, 4, kind="savings"),
        ]
        plan = plan_split(600_000 * NAIRA, rules)
        self.assertEqual([a.allocated_kobo for a in plan.allocations],
                         [60_000 * NAIRA, 100_000 * NAIRA, 50_000 * NAIRA, 200_000 * NAIRA])
        self.assertEqual(plan.total_allocated_kobo, 410_000 * NAIRA)
        self.assertEqual(plan.remainder_kobo, 190_000 * NAIRA)
        self.assertEqual(plan.status, "Successful")

    def test_rule_that_does_not_fit_is_skipped_and_later_rules_still_run(self):
        rules = [
            rule("r1", "fixed", 70_000 * NAIRA, 1),
            rule("r2", "fixed", 50_000 * NAIRA, 2),   # only N30k left: skipped, not part-paid
            rule("r3", "fixed", 20_000 * NAIRA, 3),   # still fits
        ]
        plan = plan_split(100_000 * NAIRA, rules)
        skipped = plan.allocations[1]
        self.assertEqual(skipped.outcome, "skipped")
        self.assertEqual(skipped.skip_reason, "insufficient_funds")
        self.assertEqual(skipped.as_dict()["skip_label"], "Skipped - Insufficient Funds")
        self.assertEqual((skipped.requested_kobo, skipped.available_kobo, skipped.allocated_kobo),
                         (50_000 * NAIRA, 30_000 * NAIRA, 0))
        self.assertEqual(plan.allocations[2].allocated_kobo, 20_000 * NAIRA)
        self.assertEqual(plan.remainder_kobo, 10_000 * NAIRA)
        self.assertEqual(plan.status, "Partially Completed")

    def test_priority_order_and_tie_goes_to_earlier_created_rule(self):
        rules = [
            rule("r1", "fixed", 10 * NAIRA, 5, order=3),
            rule("r2", "fixed", 10 * NAIRA, 2, order=2),
            rule("r3", "fixed", 10 * NAIRA, 2, order=1),
        ]
        plan = plan_split(1_000 * NAIRA, rules)
        self.assertEqual([a.rule_id for a in plan.allocations], ["r3", "r2", "r1"])

    def test_percentage_uses_original_salary_not_what_is_left(self):
        rules = [rule("r1", "fixed", 50_000 * NAIRA, 1), rule("r2", "percentage", 2000, 2)]
        plan = plan_split(100_000 * NAIRA, rules)
        self.assertEqual(plan.allocations[1].requested_kobo, 20_000 * NAIRA)

    def test_percentage_rounds_down_and_never_over_allocates(self):
        self.assertEqual(percent_of(1, 5000), 0)
        self.assertEqual(percent_of(3, 5000), 1)
        self.assertEqual(percent_of(10_001, 3333), 3333)
        rules = [rule("r1", "percentage", 3333, 1), rule("r2", "percentage", 3333, 2), rule("r3", "percentage", 3334, 3)]
        plan = plan_split(10_001, rules)
        self.assertLessEqual(plan.total_allocated_kobo, 10_001)
        self.assertEqual(plan.total_allocated_kobo + plan.remainder_kobo, 10_001)

    def test_percentages_over_100_are_refused(self):
        rules = [rule("r1", "percentage", 6000, 1), rule("r2", "percentage", 5000, 2)]
        with self.assertRaises(SplitRuleError):
            plan_split(100_000 * NAIRA, rules)

    def test_paused_rules_are_ignored(self):
        rules = [rule("r1", "fixed", 10 * NAIRA, 1, active=False), rule("r2", "fixed", 5 * NAIRA, 1)]
        plan = plan_split(100 * NAIRA, rules)
        self.assertEqual([a.rule_id for a in plan.allocations], ["r2"])

    def test_one_rule_per_destination(self):
        a = rule("r1", "fixed", 10, 1)
        b = SplitRule("r2", "r2", a.destination_type, a.destination_ref, "fixed", 10, 2, 2)
        with self.assertRaises(SplitRuleError):
            plan_split(1000, [a, b])

    def test_available_funds_lower_than_salary(self):
        # Run Now on funds partly committed elsewhere: percentages still use the salary base.
        plan = plan_split(100_000, [rule("r1", "percentage", 5000, 1), rule("r2", "fixed", 30_000, 2)], available_kobo=60_000)
        self.assertEqual(plan.allocations[0].allocated_kobo, 50_000)
        self.assertEqual(plan.allocations[1].outcome, "skipped")
        self.assertEqual(plan.remainder_kobo, 10_000)

    def test_floats_and_bad_priorities_are_refused(self):
        with self.assertRaises(SplitRuleError):
            plan_split(100.5, [])
        with self.assertRaises(SplitRuleError):
            plan_split(100, [rule("r1", "fixed", 10, 11)])
        with self.assertRaises(SplitRuleError):
            plan_split(100, [rule("r1", "fixed", 0, 1)])

    def test_no_rules_leaves_everything_in_salary(self):
        plan = plan_split(500, [])
        self.assertEqual(plan.remainder_kobo, 500)
        self.assertEqual(plan.status, "Failed")


if __name__ == "__main__":
    unittest.main()
