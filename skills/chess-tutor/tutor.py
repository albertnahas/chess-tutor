#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["chess>=1.11"]
# ///
"""Personal chess tutor: fetch finished games, analyse them locally, coach daily.

    tutor.py setup --lichess NAME [--chesscom NAME]
    tutor.py sync                 fetch new games and analyse them with Stockfish
    tutor.py findings             print the measured patterns as JSON
    tutor.py bite [--force] [--no-open]   write today's page and open it
    tutor.py library              sort and explain every mistake so far, and open the library
    tutor.py daily                sync + bite (what the scheduler runs)
    tutor.py key                  save a Lichess key from standard input, for puzzle advice
"""
import argparse
import datetime as dt
import io
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import chess
import chess.engine
import chess.pgn

HERE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("CHESS_TUTOR_HOME", Path.home() / ".local/share/chess-tutor"))
PGNS, GAMES, BITES = DATA / "pgn", DATA / "games", DATA / "bites"
CONFIG, STATE = DATA / "config.json", DATA / "state.json"
KEY, PUZZLES = DATA / "lichess.key", DATA / "puzzles.json"

# Lichess rejects requests that do not name the application.
USER_AGENT = "chess-tutor/0.1"
BACKFILL = 150
PUZZLE_HISTORY = 300
PUZZLE_WINDOW = 100  # newest puzzles the level advice rests on
WINDOW = 100  # games the patterns are measured on
HALF = 50  # "now" against the 50 games before
BLOCK = 25  # games per point on the charts over time
RECENT = 20  # newest games, compared with the rest of the window
SCAN = chess.engine.Limit(nodes=100_000)
VERIFY = chess.engine.Limit(nodes=400_000)
PHASES = ("opening", "middlegame", "endgame")
VALUES = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9}
# Win-chance points lost. Same cut-offs as Lichess (0.1 / 0.2 / 0.3 on its -1..1 scale).
INACCURACY, MISTAKE, BLUNDER = 5, 10, 15
WINNING, LOSING = 85, 15
DRILL_INTERVALS = (1, 3, 7, 21, 60)


def load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False))
    tmp.replace(path)


# ---------------------------------------------------------------- fetching


def get(url, accept, key=None):
    headers = {"User-Agent": USER_AGENT, "Accept": accept} | ({"Authorization": f"Bearer {key}"} if key else {})
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=300) as response:
        return response.read().decode()


def split_pgn(text):
    return [g.strip() + "\n" for g in re.split(r"\n\n(?=\[Event )", text.strip()) if g.strip()]


def tag(pgn, name):
    match = re.search(rf'^\[{name} "(.*)"\]', pgn, re.M)
    return match[1] if match else ""


def played_at(pgn):
    return f"{tag(pgn, 'UTCDate').replace('.', '-')}T{tag(pgn, 'UTCTime')}"


def lichess_games(user, last):
    url = (
        f"https://lichess.org/api/games/user/{user}"
        "?perfType=ultraBullet,bullet,blitz,rapid,classical&clocks=true&opening=true"
    )
    if last:
        # One day of overlap; games already stored are skipped by id.
        since = dt.datetime.fromisoformat(last + "+00:00") - dt.timedelta(days=1)
        url += f"&since={int(since.timestamp() * 1000)}"
    else:
        url += f"&max={BACKFILL}"
    for pgn in split_pgn(get(url, "application/x-chess-pgn")):
        yield tag(pgn, "Site").rsplit("/", 1)[-1], pgn


def chesscom_games(user, last):
    base = f"https://api.chess.com/pub/player/{user.lower()}/games/archives"
    found = 0
    for month in reversed(json.loads(get(base, "application/json"))["archives"]):
        if last and month[-7:].replace("/", "-") < last[:7]:
            return
        for game in reversed(json.loads(get(month, "application/json"))["games"]):
            if game["rules"] == "chess" and game["time_class"] != "daily" and "pgn" in game:
                yield game["url"].rsplit("/", 1)[-1], game["pgn"]
                found += 1
                if not last and found == BACKFILL:
                    return


def save_key(key):
    """Keep a Lichess key that works. It is never printed."""
    try:
        get("https://lichess.org/api/puzzle/activity?max=1", "application/x-ndjson", key)
    except urllib.error.HTTPError as error:
        sys.exit(f"Lichess did not accept that key ({error.code}). It needs the permission to read puzzle activity.")
    DATA.mkdir(parents=True, exist_ok=True)
    KEY.touch(mode=0o600)
    KEY.write_text(key)
    print("Key works and is saved.")


def fetch_puzzles():
    if not KEY.exists():
        return []
    key = KEY.read_text()
    try:
        lines = get(f"https://lichess.org/api/puzzle/activity?max={PUZZLE_HISTORY}", "application/x-ndjson", key)
        account = json.loads(get("https://lichess.org/api/account", "application/json", key))
    except (urllib.error.URLError, TimeoutError) as error:
        return [f"puzzles: {error}"]
    played = [json.loads(line) for line in lines.splitlines() if line]
    save(PUZZLES, {
        "rating": account["perfs"].get("puzzle", {}).get("rating"),
        "played": [{"date": p["date"], "win": p["win"], "rating": p["puzzle"]["rating"], "themes": p["puzzle"]["themes"]}
                   for p in played],
    })
    return []


SOURCES = {"lichess": lichess_games, "chesscom": chesscom_games}


def usable(pgn):
    return (
        tag(pgn, "Variant") in ("", "Standard")
        and not tag(pgn, "FEN")
        and tag(pgn, "TimeControl") not in ("", "-")
        and tag(pgn, "Result") in ("1-0", "0-1", "1/2-1/2")
        and "BOT" not in (tag(pgn, "WhiteTitle"), tag(pgn, "BlackTitle"))
    )


def fetch(config, state):
    errors = []
    PGNS.mkdir(parents=True, exist_ok=True)
    for source, user in config.items():
        last, newest = state["last"].get(source), []
        try:
            for game_id, pgn in SOURCES[source](user, last):
                newest.append(played_at(pgn))
                path = PGNS / f"{source}-{game_id}.pgn"
                if usable(pgn) and not path.exists():
                    path.write_text(pgn)
        except (urllib.error.URLError, TimeoutError) as error:
            errors.append(f"{source}: {error}")
            continue
        if newest:
            state["last"][source] = max(newest + ([last] if last else []))
    return errors


# ---------------------------------------------------------------- analysis


def win_percent(score):
    """Lichess's win chance (0-100) for a score seen from one side."""
    cp = max(-1000, min(1000, score.score(mate_score=100_000)))
    return 100 / (1 + math.exp(-0.00368208 * cp))


def mixedness(board):
    """How entangled the two armies are. Port of Lichess's Divider (scalachess, MIT)."""

    def points(y, white, black):
        table = {
            (0, 1): 1 + y,
            (0, 2): 2 + (6 - y) if y < 6 else 0,
            (0, 3): 3 + (7 - y) if y < 7 else 0,
            (0, 4): 3 + (7 - y) if y < 7 else 0,
            (1, 0): 1 + (8 - y),
            (1, 1): 5 + abs(4 - y),
            (1, 2): 4 + (7 - y),
            (1, 3): 5 + (7 - y),
            (2, 0): 2 + (y - 2) if y > 2 else 0,
            (2, 1): 4 + (y - 1),
            (2, 2): 7,
            (3, 0): 3 + (y - 1) if y > 1 else 0,
            (3, 1): 5 + (y - 1),
            (4, 0): 3 + (y - 1) if y > 1 else 0,
        }
        return table.get((white, black), 0)

    white, black = board.occupied_co[chess.WHITE], board.occupied_co[chess.BLACK]
    total = 0
    for y in range(7):
        for x in range(7):
            region = 0x0303 << (x + 8 * y)
            total += points(y + 1, (white & region).bit_count(), (black & region).bit_count())
    return total


def phase_starts(boards):
    """Ply where the middlegame and the endgame begin, as Lichess divides a game."""

    def pieces(b):
        return (b.occupied & ~(b.kings | b.pawns)).bit_count()

    def middle(b):
        return (
            pieces(b) <= 10
            or (chess.BB_RANK_1 & b.occupied_co[chess.WHITE]).bit_count() < 4
            or (chess.BB_RANK_8 & b.occupied_co[chess.BLACK]).bit_count() < 4
            or mixedness(b) > 150
        )

    never = len(boards)
    mid = next((i for i, b in enumerate(boards) if middle(b)), never)
    end = next((i for i, b in enumerate(boards) if pieces(b) <= 6), never)
    return min(mid, end), end


def material(board, color):
    return sum(
        value * (len(board.pieces(piece, color)) - len(board.pieces(piece, not color)))
        for piece, value in VALUES.items()
    )


def swing(board, line, color):
    """Material change for `color` along a line, measured at its last quiet move."""
    start = quiet = material(board, color)
    b = board.copy(stack=False)
    for move in line[:8]:
        capture = b.is_capture(move) or move.promotion
        b.push(move)
        if not capture:
            quiet = material(b, color)
    return quiet - start


def endgame_kind(board):
    if board.queens:
        return "queen"
    if board.rooks:
        return "rook" if not (board.knights | board.bishops) else "rook and minor piece"
    return "minor piece" if board.knights | board.bishops else "pawn"


def sans(board, line):
    return board.variation_san(line) if line else ""


def base_and_increment(control):
    base, _, increment = control.partition("+")
    return int(base), int(increment or 0)


def speed(control):
    base, increment = base_and_increment(control)
    estimate = base + 40 * increment
    return next((n for n, top in (("bullet", 180), ("blitz", 480), ("rapid", 1500)) if estimate < top), "classical")


def opening_name(headers):
    if name := headers.get("Opening"):
        return name
    slug = headers.get("ECOUrl", "").rsplit("/", 1)[-1]
    return re.sub(r"(-with)?-\d.*", "", slug).replace("-", " ") or headers.get("ECO", "Unknown")


def opening_family(name):
    # Chess.com has no colon between family and variation.
    family = name.split(":")[0]
    match = re.match(r".*?(Defense|Opening|Game|Gambit|Attack|System)\b", family)
    return match[0] if match else family


def engine():
    if not shutil.which("stockfish"):
        sys.exit("Stockfish is missing. Install it with: brew install stockfish")
    return chess.engine.SimpleEngine.popen_uci(shutil.which("stockfish"))


def good_moves(engine, board, side):
    """Every move that keeps the position about as good as the best one, best first."""
    legal = board.legal_moves.count()
    for lines, limit in ((8, VERIFY), (legal, chess.engine.Limit(nodes=1_500_000))):
        found = [(win_percent(i["score"].pov(side)), i["pv"][0].uci()) for i in engine.analyse(board, limit, multipv=min(lines, legal))]
        good = [move for chance, move in found if chance > found[0][0] - INACCURACY]
        if len(good) < lines or lines >= legal:
            break
    return good


def longer(engine, board, line):
    """Extend a line that the engine cut short, so there is something to play through."""
    end, moves = board.copy(stack=False), []
    for san in line:
        moves.append(end.push_san(san))
    if len(moves) < 4 and not end.is_game_over():
        moves += engine.analyse(end, VERIFY).get("pv", [])
    return sans(board, moves[:6])


def analyse_game(path, user):
    pgn = path.read_text()
    game = chess.pgn.read_game(io.StringIO(pgn))
    nodes = list(game.mainline())
    boards = [game.board()] + [n.board() for n in nodes]
    me = chess.WHITE if game.headers["White"].lower() == user.lower() else chess.BLACK
    base, increment = base_and_increment(game.headers["TimeControl"])
    mid, end = phase_starts(boards)

    with engine() as fish:
        fish.configure({"Threads": 1, "Hash": 64})
        scores, lines = [], []
        for board in boards:
            if board.is_checkmate():
                scores.append(chess.engine.PovScore(chess.engine.Mate(0), board.turn))
                lines.append([])
            elif board.is_game_over():
                scores.append(chess.engine.PovScore(chess.engine.Cp(0), board.turn))
                lines.append([])
            else:
                info = fish.analyse(board, SCAN)
                scores.append(info["score"])
                lines.append(info.get("pv", []))

        clocks = {chess.WHITE: base, chess.BLACK: base}
        moves, errors, previous_loss = [], [], 0
        for ply, node in enumerate(nodes):
            board, move, side = boards[ply], node.move, boards[ply].turn
            before, after = (win_percent(scores[i].pov(side)) for i in (ply, ply + 1))
            loss = 0 if lines[ply][:1] == [move] else round(max(0, before - after), 1)
            clock = node.clock()
            spent = None if clock is None else max(0, round(clocks[side] + increment - clock, 1))
            left = clocks[side] / base if base and clock is not None else None
            clocks[side] = clock if clock is not None else clocks[side]
            phase = PHASES[(ply >= mid) + (ply >= end)]
            moves.append([side == me, phase, round(before, 1), loss, spent, left and round(left, 3)])

            if side == me and loss >= INACCURACY:
                error = {
                    "ply": ply,
                    "phase": phase,
                    "fen": board.fen(),
                    "played": board.san(move),
                    "before": round(before),
                    "after": round(after),
                    "loss": loss,
                    "clock": clock,
                    "spent": spent,
                    "after_opponent_error": previous_loss >= MISTAKE,
                }
                if phase == "endgame":
                    error["endgame"] = endgame_kind(board)
                if loss >= MISTAKE:
                    error |= verify(fish, board, move, side)
                errors.append(error)
            previous_loss = loss

    mine = [win_percent(s.pov(me)) for s in scores]
    result = game.headers["Result"]
    name = opening_name(game.headers)
    return {
        "id": path.stem,
        "url": game.headers["Site"] if path.stem.startswith("lichess") else game.headers.get("Link", ""),
        "played": played_at(pgn),
        "speed": speed(game.headers["TimeControl"]),
        "color": "white" if me else "black",
        "score": 0.5 if result.startswith("1/2") else float((result == "1-0") == me),
        "termination": game.headers.get("Termination", ""),
        "rating": int(game.headers.get("WhiteElo" if me else "BlackElo", 0)),
        "opponent_rating": int(game.headers.get("BlackElo" if me else "WhiteElo", 0)),
        "opening": name,
        "family": opening_family(name),
        "after_opening": round(mine[min(20, len(mine) - 1)], 1),
        "best": round(max(mine[:-1] or mine), 1),
        "worst": round(min(mine[:-1] or mine), 1),
        "moves": moves,
        "errors": errors,
    }


def verify(engine, board, played, side):
    """Look deeper at a mistake: best line, how it gets punished, and what kind it was."""
    top = engine.analyse(board, VERIFY, multipv=3)
    best = top[0]
    values = [win_percent(info["score"].pov(side)) for info in top]
    after = board.copy(stack=False)
    after.push(played)
    detail = {
        "best": board.san(best["pv"][0]),
        "best_uci": best["pv"][0].uci(),
        "best_line": longer(engine, board, line_sans(sans(board, best["pv"][:6]))),
        # Only one good move: usable as an exercise.
        "drill": best["pv"][0] != played and (len(values) == 1 or values[0] - values[1] >= MISTAKE),
        "good": good_moves(engine, board, side),
        "kind": "positional",
    }
    if after.is_game_over():
        return detail
    reply = engine.analyse(after, VERIFY)
    detail["punished_by"] = longer(engine, after, line_sans(sans(after, reply["pv"][:6])))
    mate_for, mate_against = best["score"].pov(side).mate(), reply["score"].pov(side).mate()
    if mate_against is not None and mate_against <= 0:
        detail["kind"] = "allowed mate"
    elif mate_for is not None and mate_for > 0:
        detail["kind"] = "missed mate"
    elif swing(board, [played, *reply["pv"]], side) <= -2:
        detail["kind"] = "lost material"
    elif swing(board, best["pv"], side) >= 2:
        detail["kind"] = "missed winning material"
    return detail


def analyse_new(config):
    GAMES.mkdir(parents=True, exist_ok=True)
    newest = sorted(PGNS.glob("*.pgn"), key=lambda p: played_at(p.read_text()), reverse=True)[:BACKFILL]
    todo = [p for p in newest if not (GAMES / f"{p.stem}.json").exists()]
    if not todo:
        return 0
    engine().quit()  # fail here with a clear message, not inside a worker
    with ProcessPoolExecutor(max(1, os.cpu_count() - 3)) as pool:
        jobs = {pool.submit(analyse_game, p, config[p.stem.split("-")[0]]): p for p in todo}
        for done, job in enumerate(as_completed(jobs), 1):
            save(GAMES / f"{jobs[job].stem}.json", job.result())
            print(f"analysed {done}/{len(todo)}", flush=True)
    return len(todo)


def sync():
    config = load(CONFIG, {})
    if not config:
        sys.exit("Run setup first: tutor.py setup --lichess NAME")
    state = load(STATE, {"last": {}})
    errors = fetch(config, state) + fetch_puzzles()
    save(STATE, state)
    print(f"{analyse_new(config)} new games analysed", *errors, sep="\n")
    return errors


# ---------------------------------------------------------------- patterns


def rate(moves):
    """Mistakes and blunders per 100 moves, and win chance lost per move."""
    if not moves:
        return None
    return {
        "moves": len(moves),
        "errors_per_100": round(100 * sum(m[3] >= MISTAKE for m in moves) / len(moves), 1),
        "loss_per_move": round(sum(m[3] for m in moves) / len(moves), 2),
    }


def versus(moves, keep=lambda m: True):
    kept = [m for m in moves if keep(m)]
    return {"me": rate([m for m in kept if m[0]]), "opponents": rate([m for m in kept if not m[0]])}


def average(values):
    values = list(values)
    return round(sum(values) / len(values), 2) if values else None


def record(games):
    return {"games": len(games), "score_percent": round(100 * average(g["score"] for g in games)) if games else None}


def openings(games):
    groups = defaultdict(list)
    for game in games:
        groups[game["color"], game["family"]].append(game)
    rows = [
        {
            "color": color,
            "opening": family,
            **record(group),
            "win_chance_after_10_moves": average(g["after_opening"] for g in group),
        }
        for (color, family), group in groups.items()
        if len(group) >= 4
    ]
    return sorted(rows, key=lambda r: r["win_chance_after_10_moves"])


def repeated_errors(games):
    """The same wrong move in the same position, in more than one game."""
    seen = defaultdict(list)
    for game in games:
        for e in game["errors"]:
            position = " ".join(e["fen"].split()[:4])
            seen[position, e["played"]].append((game, e))
    rows = [
        {"times": len(hits), "played": played, "opening": hits[0][0]["opening"], "color": hits[0][0]["color"],
         "move_number": hits[0][1]["ply"] // 2 + 1, "win_chance_lost": hits[0][1]["loss"],
         "best_line": next((e["best_line"] for _, e in hits if "best_line" in e), None)}
        for (_, played), hits in seen.items()
        if len(hits) > 1
    ]
    return sorted(rows, key=lambda r: -r["times"] * r["win_chance_lost"])[:5]


def findings(games):
    """Everything the coach may claim, already counted. `games` is newest first."""
    window = games[:WINDOW]
    moves = [m for g in window for m in g["moves"]]
    serious = [e for g in window for e in g["errors"] if e["loss"] >= MISTAKE]
    recent, earlier = window[:RECENT], window[RECENT:]
    winning = [g for g in window if g["best"] >= WINNING]
    losing = [g for g in window if g["worst"] <= LOSING]
    return {
        "games": len(window),
        "from": window[-1]["played"][:10],
        "to": window[0]["played"][:10],
        "speeds": Counter(g["speed"] for g in window),
        # Ratings of different sites and speeds do not compare, so each keeps its own.
        "ratings": {f"{g['id'].split('-')[0]} {g['speed']}": g["rating"] for g in reversed(window)},
        "overall": record(window),
        "as_white": record([g for g in window if g["color"] == "white"]),
        "as_black": record([g for g in window if g["color"] == "black"]),
        "phases": {p: versus(moves, lambda m, p=p: m[1] == p) for p in PHASES},
        "clock": {
            "under_10_percent_left": versus(moves, lambda m: m[5] is not None and m[5] < 0.1),
            "more_time_left": versus(moves, lambda m: m[5] is not None and m[5] >= 0.1),
            "lost_on_time": sum(g["termination"].lower().startswith("time") or "on time" in g["termination"]
                                for g in window if g["score"] == 0),
        },
        "winning_positions": {"games": len(winning), "won": sum(g["score"] == 1 for g in winning),
                              "opponents_games": len(losing), "opponents_won": sum(g["score"] == 0 for g in losing)},
        "mistake_kinds": Counter(e["kind"] for e in serious),
        "mistakes_right_after_opponent_mistake": sum(e["after_opponent_error"] for e in serious),
        "mistakes_played_in_under_5_seconds": sum(e["spent"] is not None and e["spent"] < 5 for e in serious),
        "mistakes": len(serious),
        "endgame_mistakes": Counter(e["endgame"] for e in serious if "endgame" in e),
        "openings_worst_first": openings(window),
        "repeated_errors": repeated_errors(window),
        "trend": {
            name: {"games": len(group), **{p: rate([m for g in group for m in g["moves"] if m[0] and m[1] == p])
                                           for p in PHASES}}
            for name, group in (("newest", recent), ("before", earlier))
        },
    }


def z_score(good_a, all_a, good_b, all_b):
    """How surely rate a beats rate b; about 1.3 and up is worth mentioning."""
    pooled = (good_a + good_b) / (all_a + all_b)
    spread = math.sqrt(pooled * (1 - pooled) * (1 / all_a + 1 / all_b))
    return (good_a / all_a - good_b / all_b) / spread if spread else 0


def clean(moves):
    return sum(m[3] < MISTAKE for m in moves), len(moves)


def good_replies(games):
    """Moves right after the other side's mistake, for the player and for the opponents."""
    replies = {True: [], False: []}
    for game in games:
        for before, reply in zip(game["moves"], game["moves"][1:]):
            if before[3] >= MISTAKE:
                replies[reply[0]].append(reply)
    return clean(replies[True]), clean(replies[False])


def conversions(games):
    """Clearly winning games that were won, by the player and by the opponents."""
    winning = [g for g in games if g["best"] >= WINNING]
    losing = [g for g in games if g["worst"] <= LOSING]
    return (sum(g["score"] == 1 for g in winning), len(winning)), (sum(g["score"] == 0 for g in losing), len(losing))


def skills(games):
    """Six skills from 0 to 100. 50 is level with the opponents, 75 is a third of their failures."""
    moves = [m for g in games for m in g["moves"]]
    pairs = {phase.capitalize(): [clean([m for m in moves if m[0] == me and m[1] == phase]) for me in (True, False)]
             for phase in PHASES}
    hurried = [m for m in moves if m[5] is not None and m[5] < 0.1]
    pairs["Time pressure"] = [clean([m for m in hurried if m[0] == me]) for me in (True, False)]
    pairs["Punishing"] = good_replies(games)
    pairs["Finishing"] = conversions(games)
    result = {}
    for name, (mine, theirs) in pairs.items():
        if min(mine[1], theirs[1]) >= 8:
            # Half a failure each keeps a perfect but short record away from the extremes.
            my_rate, their_rate = ((total - good + 0.5) / (total + 1) for good, total in (mine, theirs))
            result[name] = round(100 * their_rate / (my_rate + their_rate))
    return result


def main_pool(games):
    """Games from the site and speed played most. Mixing pools would show a change of opponents, not of skill."""
    pool = lambda g: (g["id"].split("-")[0], g["speed"])
    favourite = Counter(map(pool, games[:WINDOW])).most_common(1)[0][0]
    return [g for g in games if pool(g) == favourite]


def radar(games):
    """The skills now, and in the games before that."""
    games = main_pool(games)
    now, before = skills(games[:HALF]), skills(games[HALF:WINDOW])
    axes = [name for name in now if name in before] if len(games) >= 2 * HALF else list(now)
    return {"axes": axes, "now": [now[a] for a in axes], "before": [before[a] for a in axes] if len(games) >= 2 * HALF else [],
            "games": min(HALF, len(games))}


def over_time(games):
    """Mistakes per 100 moves in blocks of games, oldest first, and a then-and-now summary."""
    games = main_pool(games)
    blocks = [games[i:i + BLOCK] for i in range(0, len(games) - BLOCK + 1, BLOCK)][:6][::-1]
    series = {
        phase: [{side: rate([m for g in block for m in g["moves"] if m[0] == me and m[1] == phase])
                 for side, me in (("me", True), ("opponents", False))} for block in blocks]
        for phase in PHASES}
    lines = {phase: [{side: value["errors_per_100"] if value else None for side, value in point.items()} for point in points]
             for phase, points in series.items()}
    rows = []
    if len(games) >= 2 * HALF:
        now, then = games[:HALF], games[HALF:WINDOW]
        mine = lambda group: [m for g in group for m in g["moves"] if m[0]]
        percent = lambda pair: round(100 * pair[0] / pair[1]) if pair[1] else None
        rows = [row for row in (
            {"name": "Score", "then": record(then)["score_percent"], "now": record(now)["score_percent"], "unit": "%", "up_is_good": True},
            {"name": "Mistakes per 100 moves", "then": rate(mine(then))["errors_per_100"], "now": rate(mine(now))["errors_per_100"],
             "unit": "", "up_is_good": False},
            {"name": "Won games finished", "then": percent(conversions(then)[0]), "now": percent(conversions(now)[0]), "unit": "%", "up_is_good": True},
            {"name": "Average opponent", "then": round(statistics.mean(g["opponent_rating"] for g in then)),
             "now": round(statistics.mean(g["opponent_rating"] for g in now)), "unit": "", "up_is_good": True},
        ) if None not in (row["then"], row["now"])]
    return {"block": BLOCK, "half": HALF, "lines": lines, "then_and_now": rows}


# Tags about length, result or source, which say nothing about a skill.
NOT_A_SKILL = {"oneMove", "short", "long", "veryLong", "crushing", "advantage", "equality", "mate", "master",
               "masterVsMaster", "superGM", "middlegame"}


def puzzle_advice(share):
    """At your own level you solve about half, so that is where the difficulty should sit."""
    if share >= 0.6:
        return {"level": "harder", "text": "Time to go harder. Turn Rated on."}
    if share >= 0.4:
        return {"level": "right", "text": "Good level. At 60%, turn Rated on and go harder."}
    return {"level": "easier", "text": "Too hard for now. Go easier until you solve 50%."}


def puzzles(data):
    """How the newest puzzles went, whether the level fits, and the themes that stand out."""
    played = data["played"]  # newest first
    if len(played) < 30:
        return None
    recent, earlier = played[:PUZZLE_WINDOW], played[PUZZLE_WINDOW:]
    solved = lambda group: sum(p["win"] for p in group) / len(group)
    share, average_rating = solved(recent), statistics.mean(p["rating"] for p in recent)
    themes = defaultdict(list)
    for p in played:
        for theme in set(p["themes"]) - NOT_A_SKILL:
            themes[theme].append(p)
    rows = sorted(({"theme": re.sub(r"([A-Z])", r" \1", name).lower(), "solved": round(100 * solved(group)), "played": len(group)}
                   for name, group in themes.items() if len(group) >= 12), key=lambda row: row["solved"])
    bounded = min(0.95, max(0.05, share))
    return {
        "played": len(recent), "solved": round(100 * share),
        "before": round(100 * solved(earlier)) if len(earlier) >= 30 else None,
        "rating": data["rating"], "puzzle_rating": round(average_rating),
        "performance": round(average_rating + 400 * math.log10(bounded / (1 - bounded))),
        "advice": puzzle_advice(share), "weakest": rows[:3], "strongest": rows[:-4:-1] if len(rows) >= 6 else [],
    }


def my_moves(game):
    return [m for m in game["moves"] if m[0]]


def after_three_losses(game, games):
    """`games` is newest first, so the three games before this one follow it."""
    at = games.index(game)
    previous = games[at + 1:at + 4]
    return len(previous) == 3 and all(g["score"] == 0 for g in previous)


# Trophies are earned over the board, in real games. Practice earns badges on the page.
TROPHIES = [
    ("Giant Slayer", "mountain", "Beat someone rated 100 or more above you",
     lambda g, _: g["score"] == 1 and g["opponent_rating"] - g["rating"] >= 100),
    ("Houdini", "ghost", "Escape with a win or draw from under 10% winning chances",
     lambda g, _: g["score"] > 0 and g["worst"] < 10),
    ("Ice Cold", "snowflake", "Win 20 moves or more without a serious mistake",
     lambda g, _: g["score"] == 1 and len(my_moves(g)) >= 20 and all(m[3] < MISTAKE for m in my_moves(g))),
    ("Buzzer Beater", "timer", "Win after dropping under 5% of your time",
     lambda g, _: g["score"] == 1 and any(m[5] is not None and m[5] < 0.05 for m in my_moves(g))),
    ("Stone Grinder", "pickaxe", "Win a game of 60 moves or more", lambda g, _: g["score"] == 1 and len(g["moves"]) >= 120),
    ("Lift-off", "rocket", "Win within 25 moves", lambda g, _: g["score"] == 1 and 20 <= len(g["moves"]) <= 50),
    ("Phoenix", "bird", "Win right after three losses in a row", lambda g, games: g["score"] == 1 and after_three_losses(g, games)),
]
TIERS = (1, 5, 15, 40)  # bronze, silver, gold, diamond


def trophies(games):
    rows = []
    for name, icon, how, earned in TROPHIES:
        hits = [g for g in games if earned(g, games)]
        rows.append({"name": name, "icon": icon, "how": how, "count": len(hits)})
        if hits:
            rows[-1] |= {"last": hits[0]["played"][:10], "url": hits[0]["url"]}
    won_with = {g["family"] for g in games if g["score"] == 1}
    rows.append({"name": "Explorer", "icon": "compass", "how": "Win with different openings", "count": len(won_with)})
    for row in rows:
        row["tier"] = sum(row["count"] >= step for step in TIERS)
        row["next"] = next((step for step in TIERS if step > row["count"]), None)
    return sorted(rows, key=lambda row: (-row["tier"], -row["count"]))


def strengths_and_weaknesses(games):
    """Where the player clearly differs from their opponents, or from an equal position."""
    rows = []

    def compare(title, icon, mine, theirs, minimum, detail, bars=None):
        if min(mine[1], theirs[1]) >= minimum:
            rows.append((z_score(*mine, *theirs), {
                "title": title, "icon": icon, "detail": detail,
                **(bars or {"mine": round(100 * mine[0] / mine[1]), "theirs": round(100 * theirs[0] / theirs[1]), "unit": "%"})}))

    def mistakes(side):
        return {"mine": side["me"]["errors_per_100"], "theirs": side["opponents"]["errors_per_100"], "unit": "mistakes"}

    moves = [m for g in games for m in g["moves"]]
    for phase in PHASES:
        side = versus(moves, lambda m: m[1] == phase)
        if side["me"] and side["opponents"]:
            compare(phase.capitalize(), phase, clean([m for m in moves if m[0] and m[1] == phase]),
                    clean([m for m in moves if not m[0] and m[1] == phase]), 100,
                    f"{side['me']['errors_per_100']} serious mistakes per 100 moves. "
                    f"Your opponents make {side['opponents']['errors_per_100']}.", mistakes(side))

    hurried = [m for m in moves if m[5] is not None and m[5] < 0.1]
    side = versus(hurried)
    if side["me"] and side["opponents"]:
        compare("Playing with little time", "clock", clean([m for m in hurried if m[0]]),
                clean([m for m in hurried if not m[0]]), 50,
                f"{side['me']['errors_per_100']} serious mistakes per 100 moves when under a tenth of your time is left. "
                f"Your opponents make {side['opponents']['errors_per_100']}.", mistakes(side))

    mine, theirs = good_replies(games)
    if mine[1] and theirs[1]:
        compare("Punishing mistakes", "punish", mine, theirs, 30,
                f"You answer an opponent's mistake well {100 * mine[0] / mine[1]:.0f}% of the time. "
                f"They do it {100 * theirs[0] / theirs[1]:.0f}% of the time.")

    mine, theirs = conversions(games)
    compare("Winning won games", "win", mine, theirs, 10,
            f"You won {mine[0]} of the {mine[1]} games where you were clearly ahead. "
            f"Your opponents won {theirs[0]} of {theirs[1]}.")

    groups = defaultdict(list)
    for game in games:
        groups[game["family"], game["color"]].append(game)
    for (family, color), group in groups.items():
        chances = [g["after_opening"] for g in group]
        if len(group) >= 8 and (spread := statistics.stdev(chances)):
            mean, score = statistics.mean(chances), average(g["score"] for g in group)
            # Bad positions that still bring points, or the reverse, are neither.
            if (mean - 50) * (score - 0.5) <= 0:
                continue
            rows.append(((mean - 50) / (spread / math.sqrt(len(group))), {
                "title": f"{family} as {color.capitalize()}", "icon": color,
                "detail": f"After 10 moves your winning chances are {mean:.0f}% on average. "
                          f"You scored {record(group)['score_percent']}% in {len(group)} games.",
                "mine": round(mean), "theirs": 50, "unit": "%", "against": "Even"}))

    rows.sort(key=lambda r: r[0], reverse=True)
    pick = lambda chosen: [row for _, row in chosen[:3]]
    return pick([r for r in rows if r[0] >= 1.3]), pick([r for r in reversed(rows) if r[0] <= -1.3])


def progress(games):
    """What went well lately, only when the numbers show it. `games` is newest first."""
    window = games[:WINDOW]
    recent, earlier = window[:RECENT], window[RECENT:]
    rated = main_pool(games)
    now, best = rated[0]["rating"], max(g["rating"] for g in rated)
    wins = []

    def won(icon, title, detail):
        wins.append({"icon": icon, "title": title, "detail": detail})

    if now == best and len(rated) >= RECENT:
        won("crown", "A new high", f"{now} is your best rating in your last {len(rated)} games.")
    if len(rated) > RECENT and now - rated[RECENT]["rating"] >= 10:
        won("trending-up", f"Up {now - rated[RECENT]['rating']} points", f"From {rated[RECENT]['rating']} to {now} in your last {RECENT} games.")
    streak = next((i for i, g in enumerate(games) if g["score"] != 1), len(games))
    if streak >= 3:
        won("flame", f"{streak} wins in a row", "And still running.")
    for phase in PHASES:
        new, old = ([m for g in group for m in g["moves"] if m[0] and m[1] == phase] for group in (recent, earlier))
        if min(len(new), len(old)) >= 100 and z_score(*clean(new), *clean(old)) >= 1.3:
            won("sparkles", f"A cleaner {phase}", f"{rate(new)['errors_per_100']} serious mistakes per 100 moves in your last "
                                      f"{RECENT} games, down from {rate(old)['errors_per_100']}.")
    flawless = [g for g in recent if g["score"] == 1 and sum(m[0] for m in g["moves"]) >= 20
                and all(m[3] < MISTAKE for m in g["moves"] if m[0])]
    if flawless:
        won("star", "Flawless wins" if len(flawless) > 1 else "A flawless win",
            f"{len(flawless)} of your last {RECENT} games won without one serious mistake.")
    upset = max((g for g in recent if g["score"] == 1), key=lambda g: g["opponent_rating"] - g["rating"], default=None)
    if upset and upset["opponent_rating"] - upset["rating"] >= 40:
        won("swords", f"Beat a {upset['opponent_rating']}", f"They were rated {upset['opponent_rating'] - upset['rating']} points above you.")
    target = best if best > now else (now // 50 + 1) * 50
    return {
        "wins": wins[:4],
        "ratings": [{"date": g["played"][:10], "rating": g["rating"]} for g in reversed(rated[:WINDOW])],
        "next_goal": {"rating": target, "points_away": target - now, "is_personal_best": best > now},
    }


def all_games():
    games = [json.loads(p.read_text()) for p in GAMES.glob("*.json")]
    return sorted(games, key=lambda g: g["played"], reverse=True)


# ---------------------------------------------------------------- daily bite


def pick_drills(games, shown, today, focus, count=3):
    """Own mistakes with one right answer: due repeats, then fresh ones, then the focus."""
    ranked = []
    for age, game in enumerate(games[:WINDOW]):
        for e in game["errors"]:
            if not e.get("drill"):
                continue
            key = f"{game['id']}:{e['ply']}"
            dates = shown.get(key, [])
            if dates:
                if len(dates) > len(DRILL_INTERVALS):
                    continue
                wait = (today - dt.date.fromisoformat(dates[-1])).days
                if wait < DRILL_INTERVALS[len(dates) - 1]:
                    continue
            order = (not dates, focus not in (e["phase"], e["kind"]), age, -e["loss"])
            ranked.append((order, {"key": key, "game": game, **e}))
    ranked.sort(key=lambda r: r[0])
    # At most one repeat a day, so new mistakes always get room.
    repeats = [d for order, d in ranked if not order[0]][:1]
    fresh, used = [], set()
    for order, drill in ranked:
        if order[0] and drill["game"]["id"] not in used:
            used.add(drill["game"]["id"])
            fresh.append(drill)
    return (repeats + fresh)[:count]


FOCUS_THEMES = [*PHASES, "allowed mate", "missed mate", "lost material", "missed winning material",
                "time management", "converting winning positions"]
COACH_SCHEMA = {
    "type": "object",
    "required": ["headline", "lesson", "talk", "moment", "evidence", "do_today", "cheer", "drill_notes", "focus"],
    "properties": {
        "headline": {"type": "string"},
        "lesson": {"type": "string"},
        "talk": {"type": "string"},
        "moment": {"type": "string"},
        "evidence": {"type": "string"},
        "do_today": {"type": "string"},
        "cheer": {"type": "string"},
        "drill_notes": {"type": "array", "items": {
            "type": "object", "required": ["hint", "why"],
            "properties": {"hint": {"type": "string"}, "why": {"type": "string"}}}},
        "focus": {"type": "object", "required": ["theme", "why", "plan"], "properties": {
            "theme": {"enum": FOCUS_THEMES},
            "why": {"type": "string"},
            "plan": {"type": "array", "items": {"type": "string"}, "minItems": 3, "maxItems": 3}}},
    },
}


def ask_claude(prompt, schema, payload):
    command = [
        "claude", "-p", "--model", "sonnet", "--tools", "", "--strict-mcp-config", "--setting-sources", "",
        "--no-session-persistence", "--output-format", "json",
        "--json-schema", json.dumps(schema), "--system-prompt", (HERE / prompt).read_text(),
    ]
    run = subprocess.run(command, input=json.dumps(payload), capture_output=True, text=True, timeout=300, cwd=DATA)
    if run.returncode:
        raise RuntimeError((run.stderr or run.stdout)[-500:])
    return json.loads(run.stdout)["structured_output"]


def since_last_page(games, today):
    """Games from the day of the previous page on, so no game is missed whatever the schedule."""
    pages = [p.stem for p in BITES.glob("????-??-??.js") if p.stem < str(today)]
    start = max(pages, default=str(today - dt.timedelta(days=1)))
    return [g for g in games if g["played"][:10] >= start]


def bite(force=False, show=True, sync_errors=()):
    today = dt.date.today()
    page = BITES / f"{today}.js"
    if page.exists() and not force:
        print(f"Today's page already exists: {BITES / 'index.html'}")
        return
    games = all_games()
    if not games:
        sys.exit("No analysed games yet. Run: tutor.py sync")
    state = load(STATE, {"last": {}})
    focus = state.get("focus")
    new_week = not focus or (today - dt.date.fromisoformat(focus["since"])).days >= 7
    shown = state.setdefault("shown", {})
    # A forced rebuild replaces today's page, so today's own drills do not count as seen.
    for dates in shown.values():
        if dates and dates[-1] == str(today):
            dates.pop()
    drills = pick_drills(games, shown, today, focus["theme"] if focus else None)
    measured = findings(games)
    strengths, weaknesses = strengths_and_weaknesses(games[:WINDOW])
    measured |= {"strengths": strengths, "weaknesses": weaknesses, "progress": progress(games)}
    pictures = {"radar": radar(games), "over_time": over_time(games), "trophies": trophies(games),
                "puzzles": puzzles(load(PUZZLES, {"played": []}))}
    measured["puzzles"] = training = pictures["puzzles"]
    if training and training["advice"]["level"] == "harder":
        measured["progress"]["wins"].insert(0, {
            "icon": "rocket", "title": "Ready for harder puzzles",
            "detail": f"You solved {training['solved']}% of your last {training['played']}. Turn Rated on and raise the difficulty."})
    fresh = since_last_page(games, today)
    # Positions the lesson may show. Exercises are left out: the board would give the answer away.
    asked = {d["key"] for d in drills}
    moments = {f"{g['id']}:{e['ply']}": e for g in fresh or games[:3] for e in g["errors"]
               if "best_uci" in e and f"{g['id']}:{e['ply']}" not in asked}
    payload = {
        "today": str(today),
        "findings": measured | {"progress": {k: v for k, v in measured["progress"].items() if k != "ratings"}},
        "current_focus": focus,
        "choose_new_focus": new_week,
        "recent_lessons": state.get("lessons", [])[-7:],
        "played_since_last_page": bool(fresh),
        "newest_games": [
            {k: g[k] for k in ("color", "score", "opening", "speed", "best", "worst", "rating", "opponent_rating")}
            | {"date": g["played"][:10],
               "mistakes": [{"moment": key if (key := f"{g['id']}:{e['ply']}") in moments else None}
                             | {k: e.get(k) for k in ("ply", "phase", "played", "best", "kind", "before", "after")}
                             for e in g["errors"] if e["loss"] >= MISTAKE]}
            for g in fresh or games[:3]],
        "drills": [{"color": d["game"]["color"], "opening": d["game"]["opening"], "pieces": piece_list(d["fen"]),
                    "best_line": tell(d["fen"], d["best_line"]), "after_best": effects(d["fen"], d["best"]),
                    "after_played": effects(d["fen"], d["played"]),
                    "punished_by": tell(after(d["fen"], d["played"]), d["punished_by"]) if "punished_by" in d else None}
                   | {k: d.get(k) for k in ("phase", "fen", "played", "best", "kind", "before", "after", "spent")} for d in drills],
    }
    notes = list(sync_errors)
    try:
        coach = ask_claude("coach.md", COACH_SCHEMA, payload)
    except (RuntimeError, OSError, KeyError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"coach unavailable: {error}", file=sys.stderr)
        notes.append("Claude could not be reached, so today has exercises and numbers only.")
        coach = None

    if coach:
        if new_week:
            focus = {**coach["focus"], "since": str(today)}
        state["focus"] = focus
        state["lessons"] = [x for x in state.get("lessons", []) if x["date"] != str(today)] + [
            {"date": str(today), "headline": coach["headline"]}]
    for d in drills:
        shown.setdefault(d["key"], []).append(str(today))
    BITES.mkdir(parents=True, exist_ok=True)
    data = day_data(today, measured, coach, focus, drills, notes) | pictures
    # The coach picks the position; the costliest mistake stands in when there is no valid pick.
    key = coach["moment"] if coach and coach["moment"] in moments else max(moments, key=lambda k: moments[k]["loss"], default=None)
    data["moment"] = key and moment(moments[key])
    data["audio"] = record_voice(BITES / "audio" / str(today), voice_script(data))
    page.write_text(as_script("day", data))
    import library

    library.refresh(library.PER_PAGE)
    publish()
    save(STATE, state)
    print(BITES / "index.html")
    if show and sys.platform == "darwin":
        headline = coach["headline"] if coach else "Your exercises are ready"
        script = "on run argv\ndisplay notification (item 1 of argv) with title \"Chess bite\"\nend run"
        subprocess.run(["/usr/bin/osascript", "-e", script, headline])
        subprocess.run(["/usr/bin/open", str(BITES / "index.html")])


def tell(fen, line):
    """Spell out a line move by move, so the coach never has to work out captures itself."""
    board, moves = chess.Board(fen), []
    side, start = board.turn, material(board, board.turn)
    for san in line_sans(line):
        move = board.parse_san(san)
        taken = chess.PAWN if board.is_en_passant(move) else board.piece_type_at(move.to_square)
        text = f"{'you' if board.turn == side else 'opponent'}: {san}"
        if board.is_castling(move):
            text += ", castles"
        else:
            text += f", {chess.piece_name(board.piece_type_at(move.from_square))} from {chess.square_name(move.from_square)}"
            text += f" takes {chess.piece_name(taken)}" if taken else ""
        board.push(move)
        moves.append(text + (", checkmate" if board.is_checkmate() else ", check" if board.is_check() else ""))
    return {"moves": moves, "your_material_change_in_pawns": material(board, side) - start}


def after(fen, san):
    board = chess.Board(fen)
    board.push_san(san)
    return board.fen()


def effects(fen, san):
    """What the board looks like right after one move, from the mover's side."""
    board = chess.Board(fen)
    side, move = board.turn, board.parse_san(san)
    board.push(move)

    def named(squares):
        return [f"{chess.piece_name(board.piece_type_at(s))} on {chess.square_name(s)}" for s in squares]

    return {
        "moved_piece_attacks": named(board.attacks(move.to_square) & board.occupied_co[not side]),
        "your_undefended_pieces_under_attack": named(
            s for s in chess.SquareSet(board.occupied_co[side] & ~board.kings)
            if board.is_attacked_by(not side, s) and not board.is_attacked_by(side, s)),
    }


def piece_list(fen):
    board = chess.Board(fen)
    return {
        name: [chess.piece_symbol(p.piece_type).upper() + chess.square_name(s)
               for s, p in sorted(board.piece_map().items()) if p.color == color]
        for name, color in (("white", chess.WHITE), ("black", chess.BLACK))
    }


def frames(fen, sans):
    """Every position along a line, for stepping through it on the page."""
    board, steps = chess.Board(fen), []
    for san in sans:
        move = board.push_san(san)
        steps.append({"san": san, "move": move.uci(), "board": board.board_fen()})
    return steps


def moment(error):
    board = chess.Board(error["fen"])
    return {"board": board.board_fen(), "white": board.turn, "played": board.parse_san(error["played"]).uci(),
            "playedSan": error["played"], "best": error["best_uci"], "bestSan": error["best"],
            "before": error["before"], "after": error["after"]}


def line_sans(line):
    return re.sub(r"\d+\.+", "", line).split()


def card(game, error, hint, why):
    """One playable position for the page."""
    board = chess.Board(error["fen"])
    return {
        "board": board.board_fen(), "white": board.turn, "legal": [m.uci() for m in board.legal_moves],
        "best": error["best_uci"], "bestSan": error["best"], "bestLine": frames(error["fen"], line_sans(error["best_line"])),
        "played": error["played"],
        "playedLine": frames(error["fen"], [error["played"], *line_sans(error.get("punished_by", ""))]),
        "before": error["before"], "after": error["after"],
        "url": game["url"] + ("" if game["id"].startswith("chesscom") else f"#{error['ply']}"),
        "date": game["played"][:10], "opening": game["opening"], "family": game["family"], "phase": error["phase"],
        "hint": hint, "why": why, "move": error["ply"] // 2 + 1,
    }


def day_data(today, measured, coach, focus, drills, notes):
    cards = []
    for i, d in enumerate(drills):
        note = coach["drill_notes"][i] if coach and i < len(coach["drill_notes"]) else {}
        cards.append(card(d["game"], d, note.get("hint", ""), note.get("why", "")) | {"good": d.get("good", [])})
    return {
        "date": str(today), "coach": coach, "focus": focus, "notes": notes, "drills": cards,
        "stats": {"games": measured["games"], "from": measured["from"], "phases": measured["phases"],
                  "winning": measured["winning_positions"], "openings": measured["openings_worst_first"],
                  "ratings": measured["ratings"]},
        "strengths": measured["strengths"], "weaknesses": measured["weaknesses"], "progress": measured["progress"],
    }


SAN = re.compile(r"\b(?:\d+\.+ ?)?(O-O-O|O-O|(?:([KQRBN])([a-h]?[1-8]?)|([a-h])(?=x))?(x?)([a-h])([1-8])(?:=([QRBN]))?)([+#]?)(?!\w)")
SPOKEN = {"K": "king", "Q": "queen", "R": "rook", "B": "bishop", "N": "knight"}


def spoken(text):
    """Chess notation as a person would say it: Nxe5+ becomes "knight takes E 5, check"."""

    def say(match):
        whole, piece, origin, pawn, takes, file, rank, promoted, sign = match.groups()
        if whole.startswith("O"):
            words = ["castles queenside" if whole == "O-O-O" else "castles kingside"]
        else:
            words = [SPOKEN[piece] if piece else "", " ".join(origin or "").upper(), (pawn or "").upper(),
                     "takes" if takes else "to" if piece else "", f"{file.upper()} {rank}",
                     f"promotes to a {SPOKEN[promoted]}" if promoted else ""]
        return " ".join(filter(None, words)) + {"+": ", check", "#": ", checkmate"}.get(sign, "")

    return SAN.sub(say, text)


def voice_script(data):
    """The words for each stop of the guided tour."""
    coach = data["coach"]
    if not coach:
        return {}
    listing = lambda rows: ". ".join(row["title"] for row in rows)
    clips = {"lesson": f"{coach['headline']}. {coach['talk']} In your next game: {coach['do_today']}"}
    for i, drill in enumerate(data["drills"], 1):
        side = "White" if drill["white"] else "Black"
        clips[f"ask-{i}"] = f"Exercise {i}. {side} to move. You missed this one. Find the best move."
        clips[f"why-{i}"] = f"The move is {drill['bestSan']}. {drill['why']}"
    clips["progress"] = " ".join(filter(None, [
        coach["cheer"],
        data["strengths"] and f"Your top strengths: {listing(data['strengths'])}.",
        data["weaknesses"] and f"What to work on: {listing(data['weaknesses'])}.",
    ]))
    clips["week"] = f"Your focus this week: {data['focus']['theme']}. {data['focus']['why']}"
    clips["done"] = "That is today's page. Go and play a good game."
    return {name: spoken(text) for name, text in clips.items()}


def record_voice(folder, clips):
    """Names of the clips that were recorded. The page works without them."""
    if not clips:
        return []
    run = subprocess.run(["uv", "run", "--quiet", "--script", str(HERE / "voice.py"), str(folder)],
                         input=json.dumps(clips), capture_output=True, text=True)
    if run.returncode:
        print(f"no voice today: {run.stderr[-300:]}", file=sys.stderr)
        return []
    return list(clips)


def as_script(function, value):
    # Scripts, not JSON: a page opened from disk may load the first but not the second.
    return f"{function}({json.dumps(value)})\n"


def read_day(path):
    return json.loads(path.read_text().removeprefix("day(").rstrip().removesuffix(")"))


def publish():
    """Refresh index.html and the list of days. Old days get the current design too."""
    import chess.svg

    days = []
    for path in sorted(BITES.glob("????-??-??.js"), reverse=True):
        data = read_day(path)
        days.append({"date": data["date"], "title": data["coach"]["headline"] if data["coach"] else "Exercises",
                     "drills": len(data["drills"])})
    (BITES / "days.js").write_text(as_script("days", days))
    pieces = {letter: chess.svg.piece(chess.Piece.from_symbol(letter)) for letter in "KQRBNPkqrbnp"}
    template = (HERE / "page.html").read_text()
    (BITES / "index.html").write_text(template.replace("__PIECES__", json.dumps(pieces).replace("<", "\\u003c")))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("setup")
    for source in SOURCES:
        setup.add_argument(f"--{source}")
    commands.add_parser("sync")
    commands.add_parser("findings")
    commands.add_parser("key", help="save a Lichess key read from standard input")
    commands.add_parser("library", help="sort and explain every mistake so far, and open the library")
    commands.add_parser("publish", help="apply a changed page.html to every day")
    for name in ("bite", "daily"):
        command = commands.add_parser(name)
        command.add_argument("--force", action="store_true", help="rebuild today's page")
        command.add_argument("--no-open", action="store_true")
    args = parser.parse_args()

    if args.command == "setup":
        given = {s: getattr(args, s) for s in SOURCES if getattr(args, s)}
        save(CONFIG, load(CONFIG, {}) | given)
        print(f"Saved to {CONFIG}")
    elif args.command == "sync":
        sys.exit(1 if sync() else 0)
    elif args.command == "findings":
        print(json.dumps(findings(all_games()), indent=1))
    elif args.command == "key":
        save_key(sys.stdin.read().strip())
    elif args.command == "library":
        import library

        library.refresh()
        publish()
        if sys.platform == "darwin":
            # A plain `open` drops the part after #.
            subprocess.run(["/usr/bin/osascript", "-e", f'open location "{(BITES / "index.html").as_uri()}#library"'])
    elif args.command == "publish":
        publish()
    else:
        errors = sync() if args.command == "daily" else ()
        bite(args.force, not args.no_open, errors)


if __name__ == "__main__":
    main()
