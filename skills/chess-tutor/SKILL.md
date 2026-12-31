---
name: chess-tutor
description: Personal chess tutor built on the player's own Lichess and Chess.com games. Fetches finished games, analyses them locally with Stockfish, measures opening, middlegame, endgame, clock and conversion weaknesses against the opponents they faced, and makes a daily page with one lesson and exercises from their own mistakes. Use when the player asks about their chess ("how is my chess", "what should I work on", "review my last game", "why did I lose", "my openings"), wants today's chess bite, or wants to connect an account.
---

# Chess tutor

`tutor.py` in this folder does the fetching, engine work and counting. You explain. Never judge a position or a move from your own reading of it: every evaluation, best move and line comes from the script's data.

Run it with `uv run --quiet --script <this folder>/tutor.py <command>`:

| Command | Does |
|---|---|
| `setup --lichess NAME --chesscom NAME` | Connects one or both accounts. Public games need no login. |
| `sync` | Fetches new games and analyses them. The first run covers 150 games and takes a while: run it in the background. |
| `findings` | Prints the measured patterns over the last 100 games as JSON. |
| `bite` | Builds and opens today's page, with voice when Kokoro is installed. `--force` rebuilds it. |
| `key` | Saves a Lichess key from standard input, for puzzle advice. Never ask for the key in chat: have the player pipe it in, e.g. `pbpaste \| ... key`. |
| `library` | Sorts and explains every serious mistake so far, and opens the library. New games are added by `bite` on its own. The first run writes a note for every quiet position and takes several minutes; a scheduled page writes at most 60 notes and catches up over time. |
| `publish` | Applies a changed `page.html` to every day, without calling Claude. |
| `daily` | `sync` then `bite`. This is what the scheduler runs. |

Data lives in `~/.local/share/chess-tutor`: `games/<id>.json` per analysed game, `bites/index.html` (always the newest page, with all past days in its menu), `bites/<date>.js` per day, `bites/library.js` with every mistake sorted by kind and topic, `notes.json` with the written explanations, `state.json` with the weekly focus and which exercises were shown.

## Answering questions

- **"What should I work on?"** Run `sync`, then `findings`. Follow the claim rules in [coach.md](coach.md): compare with `opponents`, give the count behind every pattern, call anything under 8 games a hint. Name one priority, not a list.
- **"Review my last game."** Run `sync`, then read the newest file in `games/` (sort by `played`). Walk through the `errors` with `loss` of 10 or more, in order: what was played, `best_line`, `punished_by`, and what to watch for next time.
- **"What am I good at?"** The newest `bites/<date>.js` holds `strengths`, `weaknesses`, `radar`, `over_time`, `trophies` and `progress`, already compared with the opponents or with earlier games.
- **"Are my puzzles too hard?"** `puzzles` in the newest `bites/<date>.js` has the solve rate, the level advice and the weakest themes. About half solved is the right level; 60% means go harder.
- **"Which tactics do I keep missing?"** Read `bites/library.js`: `groups` has the counts and the trend, `items` has the `topic` of every mistake. Point the player to the Library tab to solve them.
- **An opening question.** Use `openings_worst_first` and `repeated_errors` first; they show where the player actually goes wrong.

Only finished games are ever fetched. Never help with a game in progress: that is cheating on both sites.
