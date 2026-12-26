# Chess tutor

A chess coach for Claude Code that learns from your own games.

Every day it fetches your new Lichess and Chess.com games, checks every move with Stockfish on your machine, and opens a page with one lesson, up to three exercises from your own mistakes, and a weekly focus. Exercises come back after 1, 3, 7, 21 and 60 days.

Your opponents are the yardstick. "Your endgames are weak" only means something if you make more endgame mistakes than the people you play, so every number is shown next to theirs.

Stockfish finds the mistakes and a script counts them. Claude only explains the results, so it never has to judge a position itself.

## Install

You need [uv](https://docs.astral.sh/uv/), Stockfish and Claude Code.

```bash
brew install stockfish
ln -s "$PWD/skills/chess-tutor" ~/.claude/skills/chess-tutor
uv run --script skills/chess-tutor/tutor.py setup --lichess YOUR_NAME --chesscom YOUR_NAME
uv run --script skills/chess-tutor/tutor.py daily
```

One account is enough. There is no login, because finished games are public on both sites. To get the page every day, schedule the last command with cron or launchd.

Your games and pages stay in `~/.local/share/chess-tutor`. Claude receives the counted patterns, the exercise positions and a summary of your newest games. Opponents' names are not sent.

## Test

```bash
uv run --script tests/test_tutor.py
```

## Credits

Win chance, mistake thresholds and the opening/middlegame/endgame split follow [Lichess](https://github.com/lichess-org/scalachess) (MIT). Rules and board drawing come from [python-chess](https://python-chess.readthedocs.io), analysis from [Stockfish](https://stockfishchess.org).
