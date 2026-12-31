"""The library: every serious mistake from every game, sorted by kind, explained, and playable until it is solved.

The board decides the topic and the facts. Claude only turns those facts into two short notes for quiet
positions, and `honest` throws away any note that names a move or a piece that is not there.
"""
import json
import os
import re
import subprocess
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

import chess

import tutor
from tutor import INACCURACY, MISTAKE, VALUES

NOTES = tutor.DATA / "notes.json"
BATCH = 10  # positions per request to Claude
PER_PAGE = 60  # notes a scheduled page may ask for; the `library` command writes all of them
NAMES = {p: chess.piece_name(p) for p in chess.PIECE_TYPES}
WORTH = VALUES | {chess.KING: 100}

GROUPS = {
    "missed": ("Missed tactics", "crosshair", "You could win material or give mate, and played something else.",
               "Before every move, look at your checks, captures and threats. All of them, even the silly ones."),
    "tactical": ("Tactical mistakes", "triangle-alert", "Your move let them win material or give mate.",
                 "Before you let go of the piece, ask what they will check, capture or attack next."),
    "plans": ("Missed plans", "compass", "You were fine, but a stronger plan was there. Nothing was lost, only a chance to play for more.",
              "When there is no tactic, find your worst piece or the pawn push that opens lines for you."),
    "positional": ("Positional mistakes", "mountain", "No piece was lost, but the move left you with a worse game.",
                   "Ask what your move gives up: a square, a good piece, or the safety of your king."),
    "opening": ("Opening mistakes", "book-open", "Everything that went wrong before the middlegame, sorted by opening.",
                "Develop, castle, fight for the centre. Then learn the one position where you keep going wrong."),
}

# What to look for, then a question to ask yourself. The question doubles as the hint, so it never names the move.
TOPICS = {
    "Checkmate": ("The king has no safe square left. Forcing moves decide, so look at every check first.",
                  "Which checks are there, and where can the king go after each one?"),
    "Loose piece": ("A piece without enough protection can simply be taken.",
                    "Which pieces on the board are not protected?"),
    "Fork": ("One piece attacks two targets at once, and only one of them can be saved.",
             "Is there a square from where one piece hits two targets?"),
    "Discovered attack": ("A piece steps aside and opens the line of the piece behind it, so two threats appear in one move.",
                          "Which piece stands in the way of a bishop, rook or queen behind it?"),
    "Pin or skewer": ("Two pieces stand on one line, and the first cannot move without losing the second.",
                      "Which two pieces stand on the same line or diagonal?"),
    "Promotion": ("The pawn is worth more than anything else on the board, because it is about to become a queen.",
                  "How close is the nearest pawn to the last rank, and who can stop it?"),
    "Combination": ("It takes more than one move. The first one forces a reply, and the win comes after it.",
                    "Which move forces a reply, and what does that reply leave behind?"),
    "Pawn breaks": ("A pawn break opens lines and changes the structure. It is how most plans really start.",
                    "Which pawn push would challenge their pawns and open a line for you?"),
    "Passed pawns": ("A passed pawn grows stronger with every step, and ties down the pieces that must stop it.",
                     "Which pawn has no enemy pawn left in its way?"),
    "Space and centre": ("Pawns in the centre give your pieces room and take squares away from theirs.",
                         "Which pawn move takes more of the centre?"),
    "Quiet pawn moves": ("A small pawn move can take a square from them or give your pieces room.",
                         "Which small pawn move would stop their idea or help your own?"),
    "King safety": ("A safe king lets every other piece attack. An unsafe one ties them down.",
                    "Is your king safe if the position opens now?"),
    "Active king": ("With few pieces left, the king is a strong piece and belongs near the action.",
                    "Where would your king do the most work?"),
    "Trading pieces": ("A trade is a decision. Swap your bad pieces for their good ones, and simplify when you are ahead.",
                       "Which trade would leave you with the better pieces?"),
    "Development": ("A piece on its first square does nothing. The side with more pieces out can act first.",
                    "Which of your pieces has not moved yet?"),
    "Rooks on open files": ("Rooks need a file without pawns to get into the game.",
                            "Which file is open, or about to open, for a rook?"),
    "Pieces under attack": ("An attacked piece needs an answer. The best one also improves the piece.",
                            "Which of your pieces is attacked, and which square improves it?"),
    "Better squares": ("When nothing is forced, move the piece that does the least to a square where it does more.",
                       "Which of your pieces is doing the least?"),
}


# ---------------------------------------------------------------- topics


def play(board, sans):
    """The moves of a stored line, and the board after each of them."""
    board, moves, boards = board.copy(stack=False), [], []
    for san in sans:
        moves.append(board.push_san(san))
        boards.append(board.copy(stack=False))
    return moves, boards


def targets(board, square):
    """Enemy pieces that the piece on `square` really threatens: worth more than itself, or unprotected."""
    piece = board.piece_at(square)
    return [s for s in board.attacks(square) & board.occupied_co[not piece.color]
            if board.piece_type_at(s) != chess.PAWN
            and (WORTH[board.piece_type_at(s)] > WORTH[piece.piece_type] or not board.is_attacked_by(not piece.color, s))]


def lined_up(board, square):
    """Two enemy pieces behind each other on a line of the piece on `square`: (front, back)."""
    piece = board.piece_at(square)
    if piece.piece_type not in (chess.BISHOP, chess.ROOK, chess.QUEEN):
        return None
    for front in board.attacks(square) & board.occupied_co[not piece.color]:
        behind = board.copy(stack=False)
        behind.remove_piece_at(front)
        for back in behind.attacks(square) & ~board.attacks(square) & board.occupied_co[not piece.color]:
            pair = [WORTH[board.piece_type_at(s)] for s in (front, back)]
            if min(pair) >= 3 and max(pair) > WORTH[piece.piece_type]:
                return front, back
    return None


def tactic(board, line):
    """The first clear idea in a winning line: its topic, the squares that show it, and at which move it comes."""
    moves, boards = play(board, line)
    if boards[-1].is_checkmate():
        return "Checkmate", [], 0
    for at in range(0, len(moves), 2):
        # Taking back on the same square is part of a trade, not a new idea.
        if at and moves[at].to_square == moves[at - 1].to_square:
            continue
        topic, shown = idea([board, *boards][at], moves[at], boards[at])
        if topic:
            return topic, shown, at
    return ("Promotion" if any(m.promotion for m in moves[::2]) else "Combination"), [], 0


def idea(board, move, after):
    """What one move does to the pieces on the board, or nothing special."""
    taken = chess.PAWN if board.is_en_passant(move) else board.piece_type_at(move.to_square)
    mover = board.piece_type_at(move.from_square)
    if taken and (WORTH[taken] > WORTH[mover] or not board.is_attacked_by(not board.turn, move.to_square)):
        return "Loose piece", [move.to_square]
    hit = targets(after, move.to_square)
    if len(hit) > 1:
        return "Fork", hit
    for slider in after.pieces(chess.BISHOP, board.turn) | after.pieces(chess.ROOK, board.turn) | after.pieces(chess.QUEEN, board.turn):
        if slider != move.to_square and (opened := [s for s in targets(after, slider) if s not in board.attacks(slider)]):
            return "Discovered attack", opened
    if pair := lined_up(after, move.to_square):
        return "Pin or skewer", list(pair)
    return None, []


def is_passed(board, square, color):
    file, rank = chess.square_file(square), chess.square_rank(square)
    return not any(abs(chess.square_file(s) - file) <= 1 and (chess.square_rank(s) > rank if color else chess.square_rank(s) < rank)
                   for s in board.pieces(chess.PAWN, not color))


def quiet_topic(board, move, phase):
    """What kind of improvement a move without a tactic is."""
    side, piece = board.turn, board.piece_type_at(move.from_square)
    file, home = chess.square_file(move.to_square), chess.BB_RANK_1 if board.turn else chess.BB_RANK_8
    if piece == chess.KING:
        return "Active king" if phase == "endgame" and not board.is_castling(move) else "King safety"
    if piece == chess.PAWN:
        after = board.copy(stack=False)
        after.push(move)
        theirs = after.pieces(chess.PAWN, not side)
        if board.is_capture(move) or after.attacks(move.to_square) & theirs or after.attackers(not side, move.to_square) & theirs:
            return "Pawn breaks"
        if is_passed(after, move.to_square, side):
            return "Passed pawns"
        return "Space and centre" if 2 <= file <= 5 and chess.square_rank(move.to_square) in (3, 4) else "Quiet pawn moves"
    if board.is_capture(move):
        return "Trading pieces"
    attackers = board.attackers(not side, move.from_square)
    if attackers and (not board.is_attacked_by(side, move.from_square)
                      or min(WORTH[board.piece_type_at(s)] for s in attackers) < WORTH[piece]):
        return "Pieces under attack"
    if piece in (chess.KNIGHT, chess.BISHOP) and chess.BB_SQUARES[move.from_square] & home and phase != "endgame":
        return "Development"
    if piece == chess.ROOK and not chess.BB_FILES[file] & board.pieces_mask(chess.PAWN, side) and file != chess.square_file(move.from_square):
        return "Rooks on open files"
    return "Better squares"


def sort_error(error):
    """The groups a mistake belongs to, its topic, and what shows a tactic: squares and move."""
    board, groups, shown = chess.Board(error["fen"]), [], ([], 0)
    best = board.parse_san(error["best"])
    if error["kind"].startswith("missed"):
        groups, (topic, *shown) = ["missed"], tactic(board, tutor.line_sans(error["best_line"]))
    elif error["kind"] != "positional":
        after = chess.Board(tutor.after(error["fen"], error["played"]))
        reply = tutor.line_sans(error.get("punished_by", ""))
        groups, (topic, *shown) = ["tactical"], tactic(after, reply) if reply else ("Checkmate", [], 0)
    else:
        topic = quiet_topic(board, best, error["phase"])
        if error["phase"] != "opening":
            quiet = not board.is_capture(best) and not board.gives_check(best)
            groups = ["plans" if quiet and error["after"] >= 45 else "positional"]
    return groups + ["opening"] * (error["phase"] == "opening"), topic, shown


# ---------------------------------------------------------------- the words


def named(board, squares):
    return " and ".join(f"the {NAMES[board.piece_type_at(s)]} on {chess.square_name(s)}" for s in squares[:2])


def tactic_note(error, topic, shown):
    """What the winning move does, read straight off the board."""
    missed = error["kind"].startswith("missed")
    board = chess.Board(error["fen"] if missed else tutor.after(error["fen"], error["played"]))
    line = tutor.line_sans(error["best_line"] if missed else error.get("punished_by", ""))
    if not line:
        return f"{error['played']} ended the game at once. {error['best']} kept it going."
    moves, boards = play(board, line)
    squares, at = shown
    now, then, key = [board, *boards][at], boards[at], line[at]
    does = {
        "Checkmate": f"{key} leads to checkmate",
        "Loose piece": f"{key} takes {named(now, squares)}, which was not protected well enough" if squares and now.piece_at(squares[0]) else f"{key} wins a pawn",
        "Fork": f"{key} attacks {named(then, squares)} at the same time",
        "Discovered attack": f"{key} opens a line, and {named(then, squares[:1])} is suddenly under attack",
        "Pin or skewer": f"{key} lines up {named(then, squares)}",
        "Promotion": f"{key} helps a pawn to the last rank",
        "Combination": f"{key} starts a short combination",
    }[topic]
    lead = f"{line[0]} prepares it: after {line[at - 1]}, " if at else ""
    gain = tutor.swing(board, moves, board.turn)
    size = {1: "a pawn", 2: "two pawns", 3: "a piece", 5: "a rook", 9: "a queen"}.get(gain, f"{gain} points of material")
    prize = f" The whole line wins {size}." if gain >= 1 and topic != "Checkmate" else ""
    return f"{lead}{does}.{prize}" if missed else f"You played {error['played']}. {lead}{does}.{prize} {error['best']} avoided it."


def standing(chance):
    return next(text for floor, text in ((85, "winning"), (60, "better"), (40, "about level"), (15, "worse"), (0, "close to lost")) if chance >= floor)


def structure(board, side):
    """Plain facts about one side: pawns, king, and pieces that do little."""
    pawns = board.pieces(chess.PAWN, side)
    files = [chess.square_file(s) for s in pawns]
    names = lambda squares: [chess.square_name(s) for s in squares]
    king, home = board.king(side), chess.BB_RANK_1 if side else chess.BB_RANK_8
    other = board.copy(stack=False)
    other.turn = side
    moves = {s: 0 for p in (chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN) for s in board.pieces(p, side)}
    for move in other.pseudo_legal_moves:
        if move.from_square in moves:
            moves[move.from_square] += 1
    return {
        "king": chess.square_name(king),
        "isolated_pawns": names(s for s in pawns if not {chess.square_file(s) - 1, chess.square_file(s) + 1} & set(files)),
        "doubled_pawns_on_files": sorted({chess.FILE_NAMES[f] for f in files if files.count(f) > 1}),
        "passed_pawns": names(s for s in pawns if is_passed(board, s, side)),
        "minor_pieces_on_first_rank": [f"{NAMES[p]} on {chess.square_name(s)}" for p in (chess.KNIGHT, chess.BISHOP)
                                       for s in board.pieces(p, side) if chess.BB_SQUARES[s] & home],
        "pieces_with_almost_no_moves": [f"{NAMES[board.piece_type_at(s)]} on {chess.square_name(s)}" for s, n in moves.items() if n <= 2],
        "moves_per_piece": {f"{NAMES[board.piece_type_at(s)]} on {chess.square_name(s)}": n for s, n in moves.items()},
    }


def facts(item):
    """Everything Claude may use for one quiet position."""
    game, error = item["game"], item["error"]
    board = chess.Board(error["fen"])
    side, after = board.turn, chess.Board(tutor.after(error["fen"], error["best"]))
    before, later = structure(board, side), structure(after, side)
    pawns = lambda color: {chess.square_file(s) for s in board.pieces(chess.PAWN, color)}
    return {
        "you_play": game["color"], "opening": game["opening"], "phase": error["phase"], "move_number": error["ply"] // 2 + 1,
        "you_stood": standing(error["before"]), "chances_before": error["before"], "chances_after_your_move": error["after"],
        "your_material_lead_in_pawns": tutor.material(board, side), "pieces": tutor.piece_list(error["fen"]),
        "you": {k: v for k, v in before.items() if v and k != "moves_per_piece"},
        "opponent": {k: v for k, v in structure(board, not side).items() if v and k != "moves_per_piece"},
        "open_files": [chess.FILE_NAMES[f] for f in range(8) if f not in pawns(True) | pawns(False)],
        "best": error["best"], "idea_of_best": item["topic"], "best_line": tutor.tell(error["fen"], error["best_line"]),
        "after_best": tutor.effects(error["fen"], error["best"]),
        "pieces_with_more_moves_after_best": [
            f"{name}, from {before['moves_per_piece'][name]} to {count} moves" for name, count in later["moves_per_piece"].items()
            if name in before["moves_per_piece"] and count >= before["moves_per_piece"][name] + 2],
        "played": error["played"], "after_played": tutor.effects(error["fen"], error["played"]),
        "played_line": tutor.tell(error["fen"], f"{error['played']} {error.get('punished_by', '')}"),
    }


PLACED = re.compile(r"\b(king|queen|rook|bishop|knight|pawn)s? on (?:the )?([a-h][1-8])\b", re.I)


def honest(note, error):
    """True when every move and every placed piece in the note exists in this position or its lines."""
    board = chess.Board(error["fen"])
    lines = [tutor.line_sans(error["best_line"]), [error["played"], *tutor.line_sans(error.get("punished_by", ""))]]
    boards = [board, *(b for line in lines for b in play(board, line)[1])]
    bare = lambda san: san.rstrip("+#")
    known = {bare(san) for line in lines for san in line}
    text = f"{note['background']} {note['purpose']}"
    said = {bare(m.group(0)) for m in tutor.SAN.finditer(text)}
    squares = {name for name in said if re.fullmatch(r"[a-h][1-8]", name)}  # a square, or a pawn move: both are fine
    if said - squares - known or bare(error["best"]) in {bare(m.group(0)) for m in tutor.SAN.finditer(note["background"])}:
        return False
    return all(any(b.piece_type_at(chess.parse_square(square.lower())) == chess.PIECE_NAMES.index(name.lower()) for b in boards)
               for name, square in PLACED.findall(text))


NOTE_SCHEMA = {"type": "object", "required": ["notes"], "properties": {"notes": {"type": "array", "items": {
    "type": "object", "required": ["id", "background", "purpose"],
    "properties": {"id": {"type": "string"}, "background": {"type": "string"}, "purpose": {"type": "string"}}}}}}


def write_notes(items, limit=None):
    """Ask Claude for the missing notes, in small batches. What fails is asked again next time."""
    notes = tutor.load(NOTES, {})
    todo = [i for i in items if i["error"]["kind"] == "positional" and i["key"] not in notes][:limit]
    batches = [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)]

    def ask(batch):
        payload = [{"id": i["key"], **facts(i)} for i in batch]
        try:
            return batch, tutor.ask_claude("notes.md", NOTE_SCHEMA, payload)["notes"]
        except (RuntimeError, OSError, KeyError, ValueError, subprocess.TimeoutExpired) as error:
            print(f"notes unavailable: {error}")
            return batch, []

    with ThreadPoolExecutor(4) as pool:
        for done, (batch, written) in enumerate(pool.map(ask, batches), 1):
            errors = {i["key"]: i["error"] for i in batch}
            for note in written:
                if note["id"] in errors and honest(note, errors[note["id"]]):
                    notes[note["id"]] = {"background": note["background"], "purpose": note["purpose"]}
            tutor.save(NOTES, notes)
            print(f"notes {done}/{len(batches)}", flush=True)
    return notes


# ---------------------------------------------------------------- building


def judge_file(path):
    """Add good moves and longer lines to the mistakes of a game that was analysed before the library existed."""
    game = json.loads(path.read_text())
    missing = [e for e in game["errors"] if "best" in e and "good" not in e]
    if missing:
        with tutor.engine() as engine:
            for error in missing:
                board = chess.Board(error["fen"])
                error["good"] = tutor.good_moves(engine, board, board.turn)
                error["best_line"] = tutor.longer(engine, board, tutor.line_sans(error["best_line"]))
                if "punished_by" in error:
                    after = chess.Board(tutor.after(error["fen"], error["played"]))
                    error["punished_by"] = tutor.longer(engine, after, tutor.line_sans(error["punished_by"]))
        tutor.save(path, game)
    return len(missing)


def judge_old():
    paths = [p for p in tutor.GAMES.glob("*.json")
             if any("best" in e and "good" not in e for e in json.loads(p.read_text())["errors"])]
    if paths:
        with ProcessPoolExecutor(max(1, os.cpu_count() - 3)) as pool:
            print(f"{sum(pool.map(judge_file, paths))} older mistakes prepared for the library", flush=True)


def collect(games):
    """Every serious mistake that a deeper look confirms, newest first."""
    items = []
    for game in games:
        for error in game["errors"]:
            if error["loss"] < MISTAKE or "good" not in error:
                continue
            if chess.Board(error["fen"]).parse_san(error["played"]).uci() in error["good"]:
                continue  # the deeper look says this move was fine after all
            groups, topic, shown = sort_error(error)
            items.append({"key": f"{game['id']}:{error['ply']}", "game": game, "error": error,
                          "groups": groups, "topic": topic, "shown": shown})
    return items


def families(games):
    """One name per opening: the two sites spell them differently. Openings seen once share a drawer."""
    plain = lambda name: re.sub(r"[^a-z]", "", re.sub(r" (Opening|Game)$", "", name).lower())
    spelled = {}
    for game in games:
        spelled.setdefault(plain(game["family"]), Counter())[game["family"]] += 1
    return {game["id"]: names.most_common(1)[0][0] if (names := spelled[plain(game["family"])]).total() > 1 else "Other openings"
            for game in games}


def seen_on_pages():
    """Which day pages already asked a position, so a find there counts here too."""
    seen = {}
    for path in tutor.BITES.glob("????-??-??.js"):
        data = tutor.read_day(path)
        for index, drill in enumerate(data["drills"]):
            seen.setdefault((drill["board"], drill["best"]), []).append([data["date"], index])
    return seen


def guide(group, items, games):
    """The numbers behind a group: how often lately, how often before, and how many were rushed."""
    mine = [i for i in items if group in i["groups"]]
    dates = [g["played"] for g in games]
    per_ten = lambda part: round(10 * sum(i["game"]["played"] in part for i in mine) / len(part), 1) if len(part) >= 20 else None
    timed = [i["error"]["spent"] for i in mine if i["error"]["spent"] is not None]
    title, icon, what, ask = GROUPS[group]
    return {"id": group, "title": title, "icon": icon, "what": what, "ask": ask,
            "now": per_ten(set(dates[:tutor.HALF])), "before": per_ten(set(dates[tutor.HALF:2 * tutor.HALF])), "half": tutor.HALF,
            "rushed": round(100 * sum(s < 5 for s in timed) / len(timed)) if timed else None}


def build(notes=None):
    """Write library.js: the groups with their guidance, and one card per mistake."""
    games = tutor.all_games()
    items = collect(games)
    notes = tutor.load(NOTES, {}) if notes is None else notes
    seen, drawer, rows = seen_on_pages(), families(games), []
    for item in items:
        game, error, note = item["game"], item["error"], notes.get(item["key"], {})
        look, ask = TOPICS[item["topic"]]
        quiet = error["kind"] == "positional"
        why = note.get("purpose") or (f"{error['best']} was the move." if quiet else tactic_note(error, item["topic"], item["shown"]))
        card = tutor.card(game, error, hint=ask, why=why)
        rows.append(card | {
            "key": item["key"], "groups": item["groups"], "topic": item["topic"], "lesson": look, "good": error["good"],
            "color": game["color"], "drawer": drawer[game["id"]], "background": note.get("background") or
            f"You play {game['color']} and are {standing(error['before'])}. {error['played']} took your winning chances from {error['before']}% to {error['after']}%.",
            "seen": seen.get((card["board"], card["best"]), [])})
    tutor.BITES.mkdir(parents=True, exist_ok=True)
    (tutor.BITES / "library.js").write_text(tutor.as_script("library", {
        "games": len(games), "from": games[-1]["played"][:10], "groups": [guide(g, items, games) for g in GROUPS], "items": rows}))
    return items


def refresh(limit=None):
    """Bring the library up to date with the newest games, notes included."""
    judge_old()
    build(write_notes(collect(tutor.all_games()), limit))
