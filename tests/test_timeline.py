"""Timeline tests: statements built directly, fictitious figures."""
import unittest

from bank_explorer.statements.model import Statement, StatementOperation
from bank_explorer.statements.timeline import stitch


def op(day, cents):
    return StatementOperation(date=day, value_date=None, label="X", details=[], amount_cents=cents)


def stmt(start, end, opening, ops):
    d = -sum(o.amount_cents for o in ops if o.amount_cents < 0)
    c = sum(o.amount_cents for o in ops if o.amount_cents > 0)
    return Statement("chq", start, end, opening, opening + c - d, d, c, ops)


def chain(*specs, opening=1000):
    """specs: (start, end, [ops]) -> statements linked by balance."""
    out = []
    for start, end, ops in specs:
        s = stmt(start, end, opening, ops)
        out.append(s)
        opening = s.closing_cents
    return out


class TimelineTest(unittest.TestCase):
    def modes(self, plan):
        return [p.mode for p in plan.pieces]

    def test_plain_monthly_chain(self):
        a, b, c = chain(("2026-01-21", "2026-02-21", [op("2026-02-01", -100)]),
                        ("2026-02-21", "2026-03-21", [op("2026-03-01", 50)]),
                        ("2026-03-21", "2026-04-21", []))
        plan = stitch([c, a, b])
        self.assertEqual(self.modes(plan), ["start", "full", "full"])
        self.assertEqual((plan.gaps, plan.redundant, plan.unresolved), ([], [], []))

    def test_transition_statements_printing_a_longer_period_than_they_cover(self):
        # Like 2018: Y prints 03-24..04-24 but only holds 03-26..03-29; X runs 03-29..04-12;
        # Z starts 04-12. Dates overlap, balances chain.
        m, y, x, z, b = chain(
            ("2018-02-24", "2018-03-24", [op("2018-03-01", -5)]),
            ("2018-03-24", "2018-04-24", [op("2018-03-26", -1), op("2018-03-29", -2)]),
            ("2018-03-29", "2018-04-12", [op("2018-04-05", -7)]),
            ("2018-04-12", "2018-05-12", [op("2018-04-20", -9)]),
            ("2018-05-12", "2018-06-12", [op("2018-05-20", 4)]))
        plan = stitch([b, z, x, y, m])
        self.assertEqual([p.statement.period_start for p in plan.pieces],
                         ["2018-02-24", "2018-03-24", "2018-03-29", "2018-04-12", "2018-05-12"])
        self.assertEqual((plan.gaps, plan.redundant, plan.unresolved), ([], [], []))
        total = sum(o.amount_cents for p in plan.pieces for o in p.operations)
        self.assertEqual(total, b.closing_cents - m.opening_cents)  # every operation once

    def test_missing_statement_is_a_gap_with_dates(self):
        a, b, c = chain(("2018-01-24", "2018-02-24", [op("2018-02-01", -5)]),
                        ("2018-02-24", "2018-03-24", [op("2018-03-01", -5)]),
                        ("2018-03-24", "2018-04-24", [op("2018-04-01", -5)]))
        plan = stitch([a, c])  # b missing
        self.assertEqual(plan.gaps, [("2018-02-24", "2018-03-24")])
        self.assertEqual(self.modes(plan), ["start", "after-gap"])

    def test_exact_duplicate_is_redundant(self):
        a, b = chain(("2026-01-21", "2026-02-21", [op("2026-02-01", -100)]),
                     ("2026-02-21", "2026-03-21", []))
        copy = stmt(a.period_start, a.period_end, a.opening_cents, a.operations)
        plan = stitch([a, copy, b])
        self.assertEqual(len(plan.pieces), 2)
        self.assertEqual(len(plan.redundant), 1)
        self.assertEqual(plan.unresolved, [])

    def test_unlinked_overlapping_statement_is_set_aside(self):
        a, b = chain(("2026-01-21", "2026-02-21", [op("2026-02-01", -100)]),
                     ("2026-02-21", "2026-03-21", [op("2026-03-01", -10)]))
        stray = stmt("2026-02-01", "2026-03-01", 123456, [op("2026-02-15", -1)])
        plan = stitch([a, stray, b])
        self.assertEqual(len(plan.pieces), 2)
        self.assertEqual(len(plan.unresolved), 1)
        self.assertNotRegex(plan.unresolved[0][1], r"\d")  # no amount, no date digits

    def test_equal_balances_by_coincidence_do_not_break_the_chain(self):
        # Two statements end on the same balance; the longer chain wins.
        a, b, c = chain(("2026-01-01", "2026-02-01", []),  # 1000 -> 1000
                        ("2026-02-01", "2026-03-01", []),
                        ("2026-03-01", "2026-04-01", [op("2026-03-05", -1)]))
        plan = stitch([a, b, c])
        self.assertEqual(self.modes(plan), ["start", "full", "full"])


if __name__ == "__main__":
    unittest.main()
