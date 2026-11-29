"""Timeline stitching tests: statements built directly, fictitious figures."""
import unittest

from bank_explorer.statements.model import Statement, StatementOperation
from bank_explorer.statements.timeline import stitch


def op(day, cents):
    return StatementOperation(date=day, value_date=None, label="X", details=[], amount_cents=cents)


def stmt(start, end, opening, ops):
    d = -sum(o.amount_cents for o in ops if o.amount_cents < 0)
    c = sum(o.amount_cents for o in ops if o.amount_cents > 0)
    return Statement("chq", start, end, opening, opening + c - d, d, c, ops)


class TimelineTest(unittest.TestCase):
    def test_contiguous_statements_all_kept_in_full(self):
        a = stmt("2026-01-21", "2026-02-21", 1000, [op("2026-02-01", -100)])
        b = stmt("2026-02-21", "2026-03-21", a.closing_cents, [op("2026-03-01", 50)])
        plan = stitch([b, a])
        self.assertEqual([p.mode for p in plan.pieces], ["start", "full"])
        self.assertEqual((plan.gaps, plan.redundant, plan.unresolved), ([], [], []))

    def test_cycle_change_with_overlapping_series_like_2022(self):
        # old cycle ends 05-12; two overlapping series follow: V (05-12..06-12),
        # a short W (05-19..05-21) and U (05-21..06-21).
        s1 = stmt("2022-04-12", "2022-05-12", 1000, [op("2022-04-20", -100)])
        v = stmt("2022-05-12", "2022-06-12", s1.closing_cents,
                 [op("2022-05-16", -10), op("2022-05-25", -20), op("2022-06-05", 300)])
        w = stmt("2022-05-19", "2022-05-21", s1.closing_cents - 10, [])
        u = stmt("2022-05-21", "2022-06-21", s1.closing_cents - 10,
                 [op("2022-05-25", -20), op("2022-06-05", 300), op("2022-06-15", -40)])
        plan = stitch([u, w, s1, v])
        self.assertEqual([p.mode for p in plan.pieces], ["start", "full", "tail"])
        self.assertEqual([o.date for o in plan.pieces[-1].operations], ["2022-06-15"])  # no duplicate
        self.assertEqual([(s.period_start, s.period_end) for s in plan.redundant],
                         [("2022-05-19", "2022-05-21")])
        self.assertEqual((plan.gaps, plan.unresolved), ([], []))
        total = sum(o.amount_cents for p in plan.pieces for o in p.operations)
        self.assertEqual(total, plan.pieces[-1].statement.closing_cents - 1000)

    def test_overlap_with_operation_dated_before_the_cut_but_booked_after(self):
        # c is dated 04-23 (before P's closing date) but booked after it: it appears only
        # in Q. A date cut would lose it; matching known operations keeps it.
        p = Statement("chq", "2026-03-01", "2026-04-24", 1000, 970, 30, 0,
                      [op("2026-03-10", -10), op("2026-04-20", -20)])
        q = Statement("chq", "2026-04-12", "2026-05-12", 990, 972, 25, 7,
                      [op("2026-04-20", -20), op("2026-04-23", -5), op("2026-05-01", 7)])
        plan = stitch([p, q])
        self.assertEqual([x.mode for x in plan.pieces], ["start", "tail"])
        self.assertEqual([o.date for o in plan.pieces[1].operations], ["2026-04-23", "2026-05-01"])
        self.assertEqual(plan.unresolved, [])

    def test_unresolved_reason_has_counts_and_link_info_but_no_amounts(self):
        a = stmt("2026-01-21", "2026-02-21", 1000, [op("2026-02-01", -100)])
        bad = Statement("chq", "2026-02-01", "2026-03-21", 900, 12345, 0, 0, [op("2026-03-01", 5)])
        reason = stitch([a, bad]).unresolved[0][1]
        self.assertIn("1 new of 1 operations", reason)
        self.assertIn("no statement ends where it starts", reason)
        self.assertIn("operations dated 2026-03-01..2026-03-01", reason)
        self.assertIn("0 match on date and amount only", reason)
        self.assertNotRegex(reason, r"12345|900|-100")  # no amount

    def test_missing_statement_is_reported_as_gap(self):
        a = stmt("2018-01-24", "2018-02-24", 500, [op("2018-02-01", -5)])
        y = stmt("2018-03-24", "2018-04-24", 400, [op("2018-04-01", -5)])
        x = stmt("2018-03-29", "2018-04-12", 395, [])
        plan = stitch([a, x, y])
        self.assertEqual(plan.gaps, [("2018-02-24", "2018-03-24")])
        self.assertEqual([p.mode for p in plan.pieces], ["start", "after-gap"])
        self.assertEqual(len(plan.redundant), 1)  # x lies inside y

    def test_overlap_that_does_not_reconcile_is_set_aside(self):
        a = stmt("2026-01-21", "2026-02-21", 1000, [op("2026-02-01", -100)])
        bad = Statement("chq", "2026-02-01", "2026-03-21", 900, 12345, 0, 0, [op("2026-03-01", 5)])
        plan = stitch([a, bad])
        self.assertEqual(len(plan.pieces), 1)
        self.assertTrue(plan.unresolved[0][1].startswith("overlap does not reconcile with the balance reached"))

    def test_balance_break_between_contiguous_statements(self):
        a = stmt("2026-01-21", "2026-02-21", 1000, [])
        b = stmt("2026-02-21", "2026-03-21", 777, [])
        plan = stitch([a, b])
        self.assertEqual(len(plan.pieces), 1)
        self.assertEqual(plan.unresolved[0][1], "opening balance differs from the balance reached")


if __name__ == "__main__":
    unittest.main()
