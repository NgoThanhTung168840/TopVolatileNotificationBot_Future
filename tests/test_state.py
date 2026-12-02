from __future__ import annotations

import unittest

from top_futures_notification_bot.state import Movement, ReportState

from .helpers import load_json


class StateTests(unittest.TestCase):
    def test_d6_state_01_g06_sequence(self) -> None:
        state = ReportState()
        expected = (
            (3, Movement.NEW, 1),
            (2, Movement.UP, 2),
            (1, Movement.UP, 3),
            (1, Movement.HOLD, 4),
        )
        sequences = (("A", "B", "X"), ("A", "X", "B"), ("X", "A", "B"), ("X", "C", "D"))
        observed: list[str] = []
        for symbols, outcome in zip(sequences, expected, strict=True):
            projection = state.project(symbols)
            x = next(item for item in projection.ranks if item.symbol == "X")
            self.assertEqual((x.rank, x.movement, x.streak), outcome)
            observed.append(f"#{x.rank} {x.movement.value} ×{x.streak}")  # noqa: RUF001
            state.commit(projection)
        self.assertEqual(observed, load_json("golden/g06_state_sequence.json")["sequence"])

    def test_d6_state_02_leave_return_restart_and_stale_commit(self) -> None:
        state = ReportState()
        first = state.project(("X",))
        stale = state.project(("Y",))
        state.commit(first)
        with self.assertRaises(RuntimeError):
            state.commit(stale)
        state.commit(state.project(()))
        returned = state.project(("X",)).ranks[0]
        self.assertEqual((returned.movement, returned.streak), (Movement.NEW, 1))
        restarted = ReportState().project(("X",)).ranks[0]
        self.assertEqual((restarted.movement, restarted.streak), (Movement.NEW, 1))
        with self.assertRaises(TypeError):
            state.committed["X"] = state.committed.get("X")  # type: ignore[index]

    def test_down_transition(self) -> None:
        state = ReportState()
        state.commit(state.project(("X", "Y")))
        moved = state.project(("Y", "X")).ranks[1]
        self.assertEqual((moved.movement, moved.streak), (Movement.DOWN, 2))
