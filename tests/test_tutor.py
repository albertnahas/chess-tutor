# /// script
# requires-python = ">=3.11"
# dependencies = ["chess>=1.11", "pytest"]
# ///
import datetime as dt
import sys
from pathlib import Path

import chess
import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "skills/chess-tutor"))
import tutor

PGN = """[Event "rated rapid game"]
[Site "https://lichess.org/abcd1234"]
[White "Me"]
[Black "Them"]
[Result "0-1"]
[UTCDate "2026.12.01"]
[UTCTime "10:00:00"]
[WhiteElo "1500"]
[BlackElo "1510"]
[Variant "Standard"]
[TimeControl "600+0"]
[Opening "Bird Opening: Fool's Mate"]
[Termination "Normal"]

1. f3 { [%clk 0:10:00] } 1... e5 { [%clk 0:10:00] } 2. g4 { [%clk 0:09:50] } 2... Qh4# { [%clk 0:09:58] } 0-1
"""


def test_win_percent_matches_lichess():
    assert tutor.win_percent(chess.engine.Cp(0)) == 50
    assert tutor.win_percent(chess.engine.Cp(100)) == pytest.approx(59.1, abs=0.1)
    assert tutor.win_percent(chess.engine.Mate(0)) < 3


def test_split_and_filter():
    games = tutor.split_pgn(PGN + "\n\n" + PGN)
    assert len(games) == 2
    assert tutor.usable(games[0])
    assert not tutor.usable(PGN.replace("Standard", "Atomic"))
    assert not tutor.usable(PGN.replace("600+0", "-"))


def test_opening_family():
    assert tutor.opening_family("Sicilian Defense: Najdorf Variation") == "Sicilian Defense"
    assert tutor.opening_family("Queens Pawn Opening Zukertort Variation") == "Queens Pawn Opening"


def test_starting_position_is_opening():
    boards = [chess.Board()]
    assert tutor.phase_starts(boards) == (1, 1)
    assert tutor.phase_starts([chess.Board("4k3/8/8/8/8/8/4P3/4K3 w - - 0 1")]) == (0, 0)


def test_swing_waits_for_the_recapture():
    board = chess.Board("4k3/2p5/3p4/8/8/8/3R4/4K3 w - - 0 1")
    line = [chess.Move.from_uci(m) for m in ("d2d6", "c7d6", "e1e2")]
    assert tutor.swing(board, line, chess.WHITE) == -4


def test_analysis_sees_the_blunder_from_both_sides(tmp_path):
    path = tmp_path / "lichess-abcd1234.pgn"
    path.write_text(PGN)
    lost, won = tutor.analyse_game(path, "me"), tutor.analyse_game(path, "Them")
    blunder = lost["errors"][-1]
    assert (blunder["played"], blunder["kind"], blunder["spent"]) == ("g4", "allowed mate", 10)
    assert (lost["score"], won["score"]) == (0, 1)
    assert won["errors"] == []


def test_tell_counts_a_sacrifice_as_a_sacrifice():
    fen = "rnbqkb1r/pp2p1pp/2p2p2/3pP3/3P4/5N2/PPP2PPP/RNBQKB1R w KQkq - 0 6"
    told = tutor.tell(fen, "6. exf6 exf6 7. Ne5 fxe5 8. Qh5+")
    assert told["moves"][0] == "you: exf6, pawn from e5 takes pawn"
    assert told["moves"][-1] == "you: Qh5+, queen from d1, check"
    assert told["your_material_change_in_pawns"] == -3


def drill(game, ply, **extra):
    return {"ply": ply, "phase": "endgame", "kind": "positional", "loss": 20, "drill": True, **extra}


def test_drills_repeat_when_due_and_vary_by_game():
    games = [{"id": str(i), "errors": [drill(i, 1), drill(i, 3)]} for i in range(4)]
    today = dt.date(2026, 12, 10)
    due = tutor.pick_drills(games, {"3:1": ["2026-12-09"]}, today, None)
    assert [d["key"] for d in due] == ["3:1", "0:1", "1:1"]
    seen_today = tutor.pick_drills(games, {"0:1": ["2026-12-10"]}, today, None)
    assert "0:1" not in [d["key"] for d in seen_today]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
