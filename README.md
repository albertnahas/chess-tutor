# Chess tutor

[![test](https://github.com/albertnahas/chess-tutor/actions/workflows/test.yml/badge.svg)](https://github.com/albertnahas/chess-tutor/actions/workflows/test.yml) ![Claude Code plugin](https://img.shields.io/badge/Claude%20Code-plugin-17694a) [![MIT](https://img.shields.io/badge/license-MIT-lightgrey)](./LICENSE)

A chess coach that opens every morning with a lesson from the games you just played.

![An exercise from a real game: the board, a winning-chances bar, and buttons for a hint or the answer](docs/train.png)

It fetches your new Lichess and Chess.com games, checks every move with Stockfish on your machine, and builds one short page:

- **Today**: one lesson, shown as a position from your own game with your move and the better one
- **Train**: up to three positions you got wrong. They come back after 1, 3, 7, 21 and 60 days
- **Progress**: your top strengths and weaknesses, recent wins, rating, points and badges
- **Numbers**: mistakes by phase, and how each opening works out for you

Press **Play tour** and it reads the page aloud, moves along by itself and waits while you solve.

## Why this one

Other tools also train you on your own mistakes: [Aimchess](https://aimchess.com) and [Knightly](https://www.knightlychess.com) as subscriptions, [chess-coach](https://github.com/Quentin209/chess-coach) and [chess-self-coach](https://github.com/Bobain/chess-self-coach) as open source. This one differs in three ways:

- **The engine judges, a script counts, Claude explains.** Claude gets computed facts and no tools, so it does not have to judge a position itself.
- **Your real opponents are the yardstick.** "Weak endgames" means you make more endgame mistakes than the people you played, and both numbers are on the page.
- **It comes to you.** One page a day, spoken if you like, on your own machine with no account.

On 63 games that Lichess had also analysed, it found 397 of the same 452 mistakes and flagged 52 that Lichess did not.

## Install

You need [Claude Code](https://claude.com/claude-code), [uv](https://docs.astral.sh/uv/) and [Stockfish](https://stockfishchess.org) (`brew install stockfish` or `apt install stockfish`).

```bash
claude plugin marketplace add albertnahas/chess-tutor
claude plugin install chess-tutor@chess-tutor
```

Then tell Claude Code: "set up my chess tutor, my Lichess name is ...". There is no login, because finished games are public on both sites. The first run analyses up to 150 games and takes several minutes; after that, only new games.

Or run it yourself from a clone:

```bash
uv run --script skills/chess-tutor/tutor.py setup --lichess YOUR_NAME --chesscom YOUR_NAME
uv run --script skills/chess-tutor/tutor.py daily
```

One account is enough. The page is always at `~/.local/share/chess-tutor/bites/index.html`. To get it every morning, schedule the `daily` command with cron or launchd.

### Voice (optional)

The voice runs on your machine with [Kokoro](https://github.com/thewh1teagle/kokoro-onnx). Put `kokoro-v1.0.onnx` in a `models` folder and `voices-v1.0.bin` in a `voices` folder, and point `KOKORO_DIR` at the folder that holds both. Without it, the page has no guided tour.

## Your data

Games, analysis and pages stay in `~/.local/share/chess-tutor`, and points stay in your browser. Once a day, Claude receives the counted patterns, the exercise positions and a summary of your newest games. Opponents' names are not sent.

Only finished games are fetched. Never use it, or any engine, during a game.

## Limits

- Tested on macOS. Tests also run on Linux, where the page is built but does not open by itself.
- The written explanations come from a language model. The moves and numbers come from Stockfish; the sentences around them can still be clumsy or wrong.
- Lichess and Chess.com are not affiliated with this project.

## Test

```bash
uv run --script tests/test_tutor.py
```

## Credits

Win chance, mistake thresholds and the split into opening, middlegame and endgame follow Lichess's [scalachess](https://github.com/lichess-org/scalachess) (MIT). Rules and piece drawings come from [python-chess](https://python-chess.readthedocs.io) (GPL-3.0), installed as a dependency. Icons are from [Lucide](https://lucide.dev) (ISC). Analysis is by [Stockfish](https://stockfishchess.org) (GPL-3.0).

[MIT](./LICENSE)
