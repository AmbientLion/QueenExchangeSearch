# Queen-Offer Mate Generator

A **constraint-driven chess game generator** built on Stockfish that searches for *original*, human-like games featuring a very specific tactical motif:

> **Black offers its queen → White captures with their queen → Black recaptures → Black forces checkmate within N moves and wins.**

Unlike database searches, this tool **generates new games** by steering a strong engine under explicit structural and quality constraints.

---

## Features

* ♟️ **Original games**
  No database copying. Each run generates a unique PGN.

* 🎭 **Specific tactical motif**

  * Black *offers* its queen
  * White captures with their queen
  * Black recaptures
  * Black forces mate within *N Black moves*

* 📐 **Quality control via centipawn loss**
  Rejects blunders and terrible moves; games feel *classical* and human.

* 📚 **Opening-aware**
  Start from:

  * a SAN move list
  * a PGN prefix
  * UCI moves
  * a randomly chosen classic opening

* 🔍 **Robust mate validation**
  Checks multiple White defenses and verifies forced mate using Stockfish.

* 🕒 **Progress reporting + time limits**
  Long searches are observable and interruptible.

* 🗃️ **Timestamped outputs**
  No PGN overwrites—every successful game is preserved.

---

## Requirements

* **Python 3.10+**
* **Stockfish 16+** (CPU build)
* Python packages:

  ```bash
  pip install python-chess
  ```

---

## Installing Stockfish

1. Download Stockfish from
   [https://stockfishchess.org/download/](https://stockfishchess.org/download/)

2. Make it executable (macOS/Linux):

   ```bash
   chmod +x stockfish
   ```

3. (macOS) Remove quarantine flag if needed:

   ```bash
   xattr -dr com.apple.quarantine stockfish
   ```

4. Either:

   * place it next to the script, **or**
   * set an environment variable:

     ```bash
     export STOCKFISH_PATH=/path/to/stockfish
     ```

---

## Basic Usage

```bash
python find_qq_offer_mate_from_opening.py
```

This starts from the initial position and searches until it finds a valid game.

When successful, it prints the PGN and writes a timestamped file such as:

```
generated_qq_offer_mate_2025-03-14_11-42-07.pgn
```

---

## Opening Control

### Use a specific opening (SAN)

```bash
python find_qq_offer_mate_from_opening.py \
  --san e4 e5 Nf3 Nc6 Bb5 a6
```

### Use a PGN prefix

```bash
python find_qq_offer_mate_from_opening.py \
  --pgn opening_game.pgn \
  --plies 10
```

### Use a random classic opening

```bash
python find_qq_offer_mate_from_opening.py \
  --random-opening 12
```

(Chooses from Ruy Lopez, Italian, QGD, Sicilian, etc.)

---

## Key Parameters

### Mate constraint

```bash
--mate-black-moves N
```

> Black must force checkmate within **N Black moves** after the queen exchange
> (Default: `2`)

---

### Prevent early tactics

```bash
--min-plies-before-motif 20
```

Prevents “cheap traps” and forces a more natural game flow.

---

### Move quality (centipawn loss)

```bash
--max-cp-loss 150
```

Typical ranges:

* `≤ 50` → master-like
* `≤ 100` → strong club
* `≤ 150` → human but clean (default)
* `≤ 200+` → looser, more tactical chaos

---

### Exploration / uniqueness

```bash
--topk 4
```

Controls how many strong candidate moves Stockfish may choose from per position.

* Low → deterministic, book-like
* Higher → creative, unique games

Use `--uniform` to remove weighting.

---

### Time control & progress

```bash
--time-limit 600
--status-every-seconds 5
```

Stops after 10 minutes and prints regular progress updates.

---

## Example: “Classic” Search

```bash
python find_qq_offer_mate_from_opening.py \
  --random-opening 10 \
  --min-plies-before-motif 24 \
  --mate-black-moves 2 \
  --topk 4 \
  --max-cp-loss 120 \
  --time-limit 900
```

Produces:

* Opening-theory feel
* Clean middlegame
* Dramatic queen offer
* Forced Black checkmate

---

## Output

* **PGN file** (timestamped)
* Guaranteed:

  * motif present
  * no major blunders
  * game result is **0–1 (Black wins)**

You can visualize the PGN via:

* Lichess “Import Game”
* ChessX / Scid vs PC
* Any chess GUI

---

## Design Notes

* Uses **Stockfish NNUE** (CPU-optimized, not GPU)
* Mate validation is done using **mate-distance scores**, not heuristics
* Defensive robustness is enforced by testing **multiple White replies**
* Randomness is controlled and reproducible via `--seed`

---

## Limitations

* This is a **search problem**, not a puzzle composer—some runs may take time.
* Extremely strict constraints may require:

  * higher time limits
  * relaxed cp-loss thresholds
* GPU acceleration is **not applicable** (alpha-beta search).

---

## Why This Exists

Chess databases can find *what has happened*.
This tool explores **what *could* happen**, under rules you define.

It’s designed for:

* study creation
* composition-adjacent experiments
* engine research
* “What if?” chess exploration

---

## License

MIT License
Copyright (c) 2025, Leopold Bushkin

