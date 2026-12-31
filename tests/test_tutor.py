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
import library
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


def test_frames_follow_the_line():
    steps = tutor.frames(chess.STARTING_FEN, tutor.line_sans("1. e4 e5 2. Nf3"))
    assert [s["move"] for s in steps] == ["e2e4", "e7e5", "g1f3"]
    assert steps[-1]["board"] == "rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R"


def test_moment_draws_both_moves():
    shown = tutor.moment({"fen": chess.STARTING_FEN, "played": "f3", "best": "e4", "best_uci": "e2e4", "before": 54, "after": 44})
    assert (shown["played"], shown["best"], shown["white"]) == ("f2f3", "e2e4", True)


def test_publish_lists_days_newest_first(tmp_path, monkeypatch):
    monkeypatch.setattr(tutor, "BITES", tmp_path)
    for date, coach in (("2026-12-01", {"headline": "Look (twice)"}), ("2026-12-02", None)):
        (tmp_path / f"{date}.js").write_text(tutor.as_script("day", {"date": date, "coach": coach, "drills": []}))
    tutor.publish()
    days = (tmp_path / "days.js").read_text()
    assert days.index("2026-12-02") < days.index("Look (twice)")
    assert "__PIECES__" not in (tmp_path / "index.html").read_text()


@pytest.mark.parametrize("written, said", [
    ("13. Ng6+ was hasty.", "knight to G 6, check was hasty."),
    ("Nfxe5 fxe5 wins", "knight F takes E 5 F takes E 5 wins"),
    ("play O-O-O, then e8=Q#", "play castles queenside, then E 8 promotes to a queen, checkmate"),
    ("7.8 per 100 moves in 20 games", "7.8 per 100 moves in 20 games"),
])
def test_spoken_notation(written, said):
    assert tutor.spoken(written) == said


def fake_game(i, my_loss, their_loss, score, rating):
    moves = [[side, "endgame", 50, loss, 5, 0.5] for _ in range(20) for side, loss in ((True, my_loss), (False, their_loss))]
    return {"id": f"lichess-{i}", "speed": "rapid", "color": "white", "family": "X", "score": score, "rating": rating,
            "opponent_rating": 1500, "best": 60, "worst": 40, "after_opening": 50, "played": "2026-12-01T10", "moves": moves}


def test_strengths_and_weaknesses_are_relative_to_opponents():
    better, worse = [fake_game(i, 0, 20, 1, 1500) for i in range(9)], [fake_game(i, 20, 0, 0, 1500) for i in range(9)]
    assert [r["title"] for r in tutor.strengths_and_weaknesses(better)[0]] == ["Endgame"]
    assert [r["title"] for r in tutor.strengths_and_weaknesses(worse)[1]][:1] == ["Endgame"]
    assert tutor.strengths_and_weaknesses([fake_game(i, 0, 0, 1, 1500) for i in range(9)]) == ([], [])


def test_radar_puts_equal_players_in_the_middle():
    equal = [fake_game(i, 0, 0, 1, 1500) for i in range(100)]
    assert tutor.radar(equal) == {"axes": ["Endgame"], "now": [50], "before": [50], "games": 50}
    better = [fake_game(i, 0, 20, 1, 1500) for i in range(50)] + equal[:50]
    assert tutor.radar(better)["now"][0] > 90 and tutor.radar(better)["before"] == [50, 50][:len(tutor.radar(better)["axes"])]
    assert tutor.radar(equal[:60])["before"] == []


def test_change_over_time_reads_oldest_first():
    games = [fake_game(i, 0, 0, 1, 1500) for i in range(50)] + [fake_game(i, 20, 0, 0, 1500) for i in range(50)]
    result = tutor.over_time(games)
    assert [p["me"] for p in result["lines"]["endgame"]] == [100, 100, 0, 0]
    assert result["then_and_now"][0] == {"name": "Score", "then": 0, "now": 100, "unit": "%", "up_is_good": True}


def test_puzzle_advice_follows_the_newest_hundred():
    puzzle = lambda win, theme: {"date": 0, "win": win, "rating": 2000, "themes": [theme, "short"]}
    data = {"rating": 2100, "played": [puzzle(i % 4 != 0, "fork") for i in range(100)] + [puzzle(False, "pawnEndgame")] * 40}
    result = tutor.puzzles(data)
    assert (result["solved"], result["before"], result["advice"]["level"]) == (75, 0, "harder")
    assert result["performance"] == 2191
    assert [row["theme"] for row in result["weakest"]] == ["pawn endgame", "fork"]
    assert tutor.puzzle_advice(0.5)["level"] == "right" and tutor.puzzle_advice(0.3)["level"] == "easier"
    assert tutor.puzzles({"played": []}) is None


def test_trophies_come_from_real_games():
    games = [fake_game(i, 0, 0, 1 if i == 0 else 0, 1300) for i in range(4)]
    games[0] |= {"worst": 4, "url": "u"}
    earned = {t["name"]: t["count"] for t in tutor.trophies(games)}
    assert earned == {"Giant Slayer": 1, "Houdini": 1, "Ice Cold": 1, "Phoenix": 1, "Explorer": 1, "Lift-off": 1, "Buzzer Beater": 0, "Stone Grinder": 0}


def test_progress_only_celebrates_what_happened():
    losing = [fake_game(i, 20, 0, 0, 1500 + i) for i in range(40)]
    down = tutor.progress(losing)
    assert down["wins"] == [] and down["next_goal"] == {"rating": 1539, "points_away": 39, "is_personal_best": True}
    rising = [fake_game(i, 0 if i < 20 else 20, 0, 1, 1600 - i) for i in range(40)]
    assert [w["title"] for w in tutor.progress(rising)["wins"]] == ["A new high", "Up 20 points", "40 wins in a row", "A cleaner endgame"]


def drill(game, ply, **extra):
    return {"ply": ply, "phase": "endgame", "kind": "positional", "loss": 20, "drill": True, **extra}


def test_lesson_covers_every_game_since_the_last_page(tmp_path, monkeypatch):
    monkeypatch.setattr(tutor, "BITES", tmp_path)
    today = tutor.dt.date(2026, 1, 10)
    games = [{"played": f"2026-01-{day:02}T12:00:00"} for day in (9, 8, 7, 6)]
    assert tutor.since_last_page(games, today) == games[:1]
    for name in ("2026-01-03.js", "2026-01-07.js", "2026-01-10.js", "index.js"):
        (tmp_path / name).touch()
    assert tutor.since_last_page(games, today) == games[:3]


def test_drills_repeat_when_due_and_vary_by_game():
    games = [{"id": str(i), "errors": [drill(i, 1), drill(i, 3)]} for i in range(4)]
    today = dt.date(2026, 12, 10)
    due = tutor.pick_drills(games, {"3:1": ["2026-12-09"]}, today, None)
    assert [d["key"] for d in due] == ["3:1", "0:1", "1:1"]
    seen_today = tutor.pick_drills(games, {"0:1": ["2026-12-10"]}, today, None)
    assert "0:1" not in [d["key"] for d in seen_today]


# Positions made for one idea each: the side to move plays the first move of the line.
@pytest.mark.parametrize("fen, line, topic, squares", [
    ("4k3/8/8/3r4/8/8/8/3RK3 w - - 0 1", ["Rxd5"], "Loose piece", ["d5"]),
    ("r3k3/8/8/3N4/8/8/8/4K3 w - - 0 1", ["Nc7+"], "Fork", ["a8", "e8"]),
    ("3rk3/8/8/3N4/8/8/8/3RK3 w - - 0 1", ["Nb6"], "Combination", []),
    ("4k3/8/2q5/8/8/8/8/4KB2 w - - 0 1", ["Bb5"], "Pin or skewer", ["c6", "e8"]),
    ("6k1/5ppp/8/8/8/8/8/R3K3 w - - 0 1", ["Ra8#"], "Checkmate", []),
    ("4k3/8/2q5/8/4N3/8/8/4RK2 w - - 0 1", ["Nf6+", "Kd8", "Re8+"], "Discovered attack", ["e8"]),
])
def test_tactics_are_named_from_the_board(fen, line, topic, squares):
    named, shown, _ = library.tactic(chess.Board(fen), line)
    assert (named, sorted(chess.square_name(s) for s in shown)) == (topic, squares)


@pytest.mark.parametrize("fen, move, phase, topic", [
    ("r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 0 3", "Bb5", "opening", "Development"),
    ("rnbqkbnr/ppp1pppp/8/3p4/3P4/8/PPP1PPPP/RNBQKBNR w KQkq - 0 2", "c4", "opening", "Pawn breaks"),
    ("4k3/pp6/8/8/8/8/PP6/R3K3 w - - 0 1", "Rc1", "middlegame", "Better squares"),
    ("4k3/pp6/8/8/8/8/PP6/4K3 w - - 0 1", "Kd2", "endgame", "Active king"),
    ("4k3/8/8/8/8/8/P7/4K3 w - - 0 1", "a4", "endgame", "Passed pawns"),
])
def test_quiet_moves_get_a_topic(fen, move, phase, topic):
    board = chess.Board(fen)
    found = library.quiet_topic(board, board.parse_san(move), phase)
    assert found == ("Rooks on open files" if move == "Rc1" else topic)


def test_notes_may_only_mention_what_is_there():
    error = {"fen": chess.STARTING_FEN, "played": "f3", "best": "e4", "best_line": "1. e4 e5 2. Nf3", "punished_by": "1... e5"}
    good = {"background": "Your bishop on f1 cannot move yet.", "purpose": "e4 opens a line for the bishop on f1."}
    assert library.honest(good, error)
    assert not library.honest(good | {"purpose": "Bc4 comes next."}, error), "a move from nowhere"
    assert not library.honest(good | {"purpose": "It helps the knight on d5."}, error), "a piece that is not there"
    assert not library.honest(good | {"background": "You should think about e4 here."}, error), "gives the answer away"


def test_library_has_a_topic_lesson_for_every_mistake():
    base = {"fen": chess.STARTING_FEN, "best": "e4", "best_uci": "e2e4", "best_line": "1. e4 e5", "played": "f3", "punished_by": "1... e5",
            "before": 54, "after": 44, "loss": 10, "phase": "opening", "good": ["e2e4", "d2d4"]}
    groups, topic, _ = library.sort_error(base | {"kind": "positional"})
    assert groups == ["opening"] and topic in library.TOPICS
    assert library.sort_error(base | {"kind": "positional", "phase": "middlegame", "after": 30})[0] == ["positional"]
    assert library.sort_error(base | {"kind": "positional", "phase": "middlegame"})[0] == ["positional"]
    assert library.sort_error(base | {"kind": "positional", "phase": "middlegame", "after": 47})[0] == ["plans"]


def test_good_moves_accept_more_than_one_answer():
    with tutor.engine() as engine:
        assert len(tutor.good_moves(engine, chess.Board(), chess.WHITE)) > 3
        mate = chess.Board("6k1/5ppp/8/8/8/8/8/R3K3 w - - 0 1")
        assert tutor.good_moves(engine, mate, chess.WHITE) == ["a1a8"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
