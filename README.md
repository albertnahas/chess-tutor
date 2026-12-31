# ♞ Chess tutor

[![test](https://github.com/albertnahas/chess-tutor/actions/workflows/test.yml/badge.svg)](https://github.com/albertnahas/chess-tutor/actions/workflows/test.yml) ![Claude Code plugin](https://img.shields.io/badge/Claude%20Code-plugin-17694a) [![MIT](https://img.shields.io/badge/license-MIT-lightgrey)](./LICENSE)

**You blundered last night. By breakfast, it's a puzzle.**

Chess tutor reads the games you just played on Lichess and Chess.com, finds where they went wrong, and opens one short page every morning. No generic puzzles: the mistakes are all yours.

![Solving an exercise: a wrong move bounces back, the right one scores points and the best line plays out](docs/train.gif)

## ♟️ Train on your own blunders

Up to three positions a day where you missed the best move. Click, drag or use the keyboard. Wrong moves bounce back, right ones fly points to your score, then the best line plays itself out and the next exercise opens. Each position returns after 1, 3, 7, 21 and 60 days, until it sticks.

## 📚 Every mistake, until it's solved

The library keeps every serious mistake from all your games, not only the latest ones, in five drawers:

- **Missed tactics**: you could win material or give mate
- **Tactical mistakes**: your move let them do it
- **Missed plans**: you were fine, but a stronger plan was there
- **Positional mistakes**: nothing was lost, except a good position
- **Opening mistakes**: sorted by opening

Each drawer tells you what to look for, how often it happens lately, and splits into topics such as forks, pawn breaks or king safety. Every position is playable, and any strong move counts, not only the engine's favourite. Quiet positions come with a short note on the position before you try, and on the purpose of the move after. Find the move without help and it gets a check mark.

## 🎧 Or just press play

![The guided tour: it opens the lesson, moves to an exercise, waits for the move and explains it](docs/tour.gif)

The guided tour reads the page aloud, walks you through it and waits while you think. The voice runs on your own machine.

## 📈 See your shape change

![The progress screen with a radar chart, trophies and rating, then the numbers screen comparing then and now](docs/progress.gif)

- **Radar chart**: up to six skills measured against the people you actually played, now and 50 games ago
- **Then and now**: your score, your mistakes and how often you finish a won game, with an honest arrow up or down
- **Charts over time**: mistakes in the opening, middlegame and endgame, you against your opponents
- **Openings**: which ones leave you worse after 10 moves
- **Lichess puzzles**: your weakest themes, and a nudge when you are ready for harder ones (optional)

The demos show a made-up player with positions from real games.

## 🏆 Trophies you can't get on Lichess

They come from your real games, in bronze, silver, gold and diamond.

| Trophy | How to earn it |
|---|---|
| 🏔️ **Giant Slayer** | Beat someone rated 100 or more above you |
| 👻 **Houdini** | Escape with a win or draw from under 10% winning chances |
| ❄️ **Ice Cold** | Win 20 moves or more without a serious mistake |
| ⏱️ **Buzzer Beater** | Win after dropping under 5% of your time |
| ⛏️ **Stone Grinder** | Win a game of 60 moves or more |
| 🚀 **Lift-off** | Win within 25 moves |
| 🐦‍🔥 **Phoenix** | Win right after three losses in a row |
| 🧭 **Explorer** | Win with different openings |

Practice has its own rewards: seven badges, a count of pages finished in a row, and levels from Pawn to King.

## 🧠 How it works

```mermaid
flowchart LR
  A[Your new games<br>Lichess, Chess.com] --> B[Stockfish<br>judges every move]
  B --> C[A script counts<br>patterns and trophies]
  C --> D[Claude explains<br>in plain words]
  D --> E[One page<br>every morning]
```

**The engine judges, the script counts, Claude explains.** Claude gets computed facts and no tools, so it does not have to judge a position itself.

**Your opponents are the yardstick.** "Weak endgames" means you make more endgame mistakes than the people you played, and both numbers are on the page.

On 63 games that Lichess had also analysed, it found 397 of the same 452 mistakes and flagged 52 that Lichess did not.

Similar tools worth knowing: [Aimchess](https://aimchess.com) and [Knightly](https://www.knightlychess.com) are subscriptions, [chess-coach](https://github.com/Quentin209/chess-coach) and [chess-self-coach](https://github.com/Bobain/chess-self-coach) are open source.

## Install

You need [Claude Code](https://claude.com/claude-code), [uv](https://docs.astral.sh/uv/) and [Stockfish](https://stockfishchess.org) (`brew install stockfish` or `apt install stockfish`).

```bash
claude plugin marketplace add albertnahas/chess-tutor
claude plugin install chess-tutor@chess-tutor
```

Then tell Claude Code: "set up my chess tutor, my Lichess name is ...". Games need no login, because finished games are public on both sites. The first run analyses up to 150 games and takes several minutes; after that, only new games.

Or run it yourself from a clone:

```bash
uv run --script skills/chess-tutor/tutor.py setup --lichess YOUR_NAME --chesscom YOUR_NAME
uv run --script skills/chess-tutor/tutor.py daily
```

One account is enough, and with two your games are combined: exercises, strengths, openings and trophies draw on both. Your rating, radar and then-and-now charts use the site and speed you play most, because ratings on the two sites do not compare. The page is always at `~/.local/share/chess-tutor/bites/index.html`. To get it every morning, schedule the `daily` command with cron or launchd. Twice a week works too: each lesson covers every game since the last page.

### Puzzles (optional)

The page can also track your Lichess puzzles: how many you solve, your weakest themes, and when it is time to go harder. This needs a Lichess key, because puzzle history is private. [Create one](https://lichess.org/account/oauth/token/create?scopes[]=puzzle:read&description=Chess+Tutor) with only "Read puzzle activity" ticked, copy it, and run:

```bash
pbpaste | uv run --script skills/chess-tutor/tutor.py key
```

The key is stored in `~/.local/share/chess-tutor/lichess.key`, readable only by you. On Linux, use `xclip -o` instead of `pbpaste`.

### Voice (optional)

The voice runs on your machine with [Kokoro](https://github.com/thewh1teagle/kokoro-onnx). Put `kokoro-v1.0.onnx` in a `models` folder and `voices-v1.0.bin` in a `voices` folder, and point `KOKORO_DIR` at the folder that holds both. Without it, the page has no guided tour.

## Your data

Games, analysis and pages stay in `~/.local/share/chess-tutor`, and points stay in your browser. For each page, Claude receives the counted patterns, the exercise positions, a summary of your newest games and the quiet positions that still need a note. Opponents' names are not sent.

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
