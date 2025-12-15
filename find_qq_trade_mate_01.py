import os
import random
import time
import chess
import chess.pgn
import chess.engine

# -----------------------------
# User-configurable settings
# -----------------------------

STOCKFISH_PATH = os.environ.get("STOCKFISH_PATH", "./stockfish")  # or set env var
SEED = 12345

# "Good game" constraint (centipawn loss relative to best):
#  - 100 is pretty strict, 150 moderate, 200 permissive.
MAX_CP_LOSS_PER_MOVE = 150

# Engine effort:
GEN_MOVE_TIME_MS = 60          # time per move during game generation
CHECK_MOVE_TIME_MS = 150       # time for evaluating candidate motifs
DEPTH_FOR_CP_LOSS = 12         # depth for cp-loss measurement

# Randomness / uniqueness:
TOPK_CHOICES = 4               # choose among top K moves
WEIGHTED = True                # weight toward best

# Search budget:
MAX_PLIES_PER_GAME = 140       # stop if too long
MAX_GAMES_TO_TRY = 5000        # how many generated games to attempt

# Mate requirement after recapture:
# "mate in <=2 for Black from the position after Black recaptures the queen"
MAX_MATE_PLY = 2

# -----------------------------
# Helpers
# -----------------------------

def score_to_cp(info_score: chess.engine.PovScore, turn: chess.Color) -> int | None:
    """Convert engine score to cp from side-to-move POV; return None if it's a mate score."""
    s = info_score.pov(turn)
    if s.is_mate():
        return None
    return s.score(mate_score=100000)

def is_white_queen_capture_of_black_queen(board: chess.Board, move: chess.Move) -> bool:
    """True if White's move is QxQ (white queen captures black queen)."""
    if board.turn != chess.WHITE:
        return False
    piece = board.piece_at(move.from_square)
    if piece is None or piece.piece_type != chess.QUEEN or piece.color != chess.WHITE:
        return False
    if not board.is_capture(move):
        return False
    captured = board.piece_at(move.to_square)
    return captured is not None and captured.piece_type == chess.QUEEN and captured.color == chess.BLACK

def is_black_recapture_of_white_queen(board: chess.Board, move: chess.Move) -> bool:
    """True if Black's move captures the white queen."""
    if board.turn != chess.BLACK:
        return False
    if not board.is_capture(move):
        return False
    captured = board.piece_at(move.to_square)
    return captured is not None and captured.piece_type == chess.QUEEN and captured.color == chess.WHITE

def choose_weighted(moves, scores_cp):
    """Pick among top moves. Higher cp is better for side to move."""
    # Convert cp scores into positive weights with a softmax-ish trick
    # Normalize around best.
    best = max(scores_cp)
    weights = []
    for cp in scores_cp:
        # Penalize being worse than best; clamp
        delta = max(-400, cp - best)
        # exponent-ish without math.exp (keep it simple)
        w = 10 ** (delta / 200.0)  # delta -200 => ~0.1, -400 => ~0.01
        weights.append(w)
    total = sum(weights)
    r = random.random() * total
    acc = 0.0
    for m, w in zip(moves, weights):
        acc += w
        if acc >= r:
            return m
    return moves[0]

def analyze(engine, board, limit):
    return engine.analyse(board, limit=limit, multipv=TOPK_CHOICES)

def cp_loss_for_move(engine, board_before, played_move):
    """Compute centipawn loss for the side to move in board_before."""
    # Best move eval
    info_best = engine.analyse(board_before, limit=chess.engine.Limit(depth=DEPTH_FOR_CP_LOSS))
    best_score_cp = score_to_cp(info_best["score"], board_before.turn)
    if best_score_cp is None:
        # If it's a forced mate already, we consider it "good enough"
        return 0

    # Played move eval
    board_after = board_before.copy()
    board_after.push(played_move)
    info_played = engine.analyse(board_after, limit=chess.engine.Limit(depth=DEPTH_FOR_CP_LOSS))
    played_score_cp = score_to_cp(info_played["score"], board_before.turn)
    if played_score_cp is None:
        # played move also leads to mate, treat as 0 loss
        return 0

    return best_score_cp - played_score_cp

def has_mate_in_leq(engine, board, max_mate_ply):
    """True if engine reports mate in <= max_mate_ply for side to move."""
    info = engine.analyse(board, limit=chess.engine.Limit(time=CHECK_MOVE_TIME_MS / 1000))
    s = info["score"].pov(board.turn)
    if not s.is_mate():
        return False
    m = abs(s.mate())
    return m <= max_mate_ply

def generate_reasonable_game_and_find_motif(engine):
    """Generate a decent-ish game; return (game, motif_ply_index) if motif found, else None."""
    board = chess.Board()
    game = chess.pgn.Game()
    node = game

    # Track cp loss to enforce quality
    cp_losses = []

    for ply in range(MAX_PLIES_PER_GAME):
        # Stop if game ended
        if board.is_game_over(claim_draw=True):
            break

        # Get top candidate moves
        infos = engine.analyse(
            board, limit=chess.engine.Limit(time=GEN_MOVE_TIME_MS / 1000), multipv=TOPK_CHOICES
        )

        # Extract moves & scores for side to move
        cand_moves = []
        cand_scores = []
        for info in infos:
            pv = info.get("pv")
            if not pv:
                continue
            m = pv[0]
            sc = score_to_cp(info["score"], board.turn)
            # If mate scores appear, treat as huge cp in favor
            if sc is None:
                # mate score from POV side-to-move: treat as very good
                sc = 99999
            cand_moves.append(m)
            cand_scores.append(sc)

        if not cand_moves:
            break

        # Choose a move (random among topK, weighted or uniform)
        if WEIGHTED:
            move = choose_weighted(cand_moves, cand_scores)
        else:
            move = random.choice(cand_moves)

        # Enforce "no terrible moves" online (fast gate)
        loss = cp_loss_for_move(engine, board, move)
        if loss > MAX_CP_LOSS_PER_MOVE:
            # Try a different move among candidates
            # Pick the best candidate under the threshold if possible
            viable = []
            for cm in cand_moves:
                l = cp_loss_for_move(engine, board, cm)
                if l <= MAX_CP_LOSS_PER_MOVE:
                    viable.append((cm, l))
            if viable:
                # Choose among viable (still with some variety)
                viable_moves = [v[0] for v in viable]
                move = random.choice(viable_moves)
                loss = min(v[1] for v in viable if v[0] == move) if any(v[0] == move for v in viable) else loss
            else:
                # Can't keep it "good" here
                return None

        # Before making the move, see if THIS position allows the required motif for BLACK
        # Motif starts with BLACK offering its queen, so we only test on Black-to-move.
        if board.turn == chess.BLACK:
            motif = try_find_motif_from_position(engine, board)
            if motif is not None:
                offer_move, white_qxq, black_recapture = motif
                # We will override the generated line: play the motif moves now
                for forced in [offer_move, white_qxq, black_recapture]:
                    # Quality gate for forced moves too
                    forced_loss = cp_loss_for_move(engine, board, forced)
                    if forced_loss > MAX_CP_LOSS_PER_MOVE:
                        return None
                    cp_losses.append(forced_loss)
                    node = node.add_variation(forced)
                    board.push(forced)

                # After recapture, require mate in <=2 for BLACK (side to move should be White now)
                # Wait: after black recaptures, it becomes White to move.
                # Your requirement is "Black checkmates within two moves" meaning Black's next one or two moves.
                # That is equivalent to: from this White-to-move position, Black has a forced mate in <=3 plies (White, Black, White, Black).
                # But you asked "within two moves by Black", so we'll test:
                # - If White has a defense, Black must still mate by its second move.
                # Easiest robust check: require that after White's reply, Black has mate in <=2.
                # We'll do a conservative test by checking the worst-case White defense among top lines.

                if black_mates_within_two_moves_after_recapture(engine, board):
                    # Build PGN result
                    game.headers["Event"] = "Generated motif game"
                    game.headers["Site"] = "Local"
                    game.headers["Date"] = time.strftime("%Y.%m.%d")
                    game.headers["Round"] = "?"
                    game.headers["White"] = "White"
                    game.headers["Black"] = "Black"
                    game.headers["Result"] = board.result(claim_draw=True) if board.is_game_over(claim_draw=True) else "*"
                    return game

                return None

        # Normal progression move
        cp_losses.append(loss)
        node = node.add_variation(move)
        board.push(move)

    return None

def try_find_motif_from_position(engine, board: chess.Board):
    """
    From a Black-to-move position, try to find:
      1) Black queen offer move
      2) White responds QxQ (must be queen capture)
      3) Black captures White queen
    such that after (3), Black is set up to mate within two of Black moves.
    """
    assert board.turn == chess.BLACK

    # Enumerate plausible black queen moves as "offers":
    black_queen_squares = [sq for sq in chess.SQUARES
                          if (p := board.piece_at(sq)) and p.piece_type == chess.QUEEN and p.color == chess.BLACK]
    if not black_queen_squares:
        return None

    # Prefer forcing-looking queen offers: checks, captures, or moving onto a queen-attacked square
    queen_moves = []
    for move in board.legal_moves:
        piece = board.piece_at(move.from_square)
        if piece and piece.color == chess.BLACK and piece.piece_type == chess.QUEEN:
            queen_moves.append(move)

    random.shuffle(queen_moves)

    for offer in queen_moves:
        b1 = board.copy()
        b1.push(offer)

        # White must have a legal QxQ capturing the black queen (the offered queen)
        # Specifically, their queen captures the black queen on offer.to_square (where black queen now sits),
        # and it must be a queen capture.
        white_reply = chess.Move.from_uci("0000")
        found = False
        for wm in b1.legal_moves:
            if is_white_queen_capture_of_black_queen(b1, wm) and wm.to_square == offer.to_square:
                white_reply = wm
                found = True
                break
        if not found:
            continue

        b2 = b1.copy()
        b2.push(white_reply)

        # Now black must recapture the white queen
        recapture = None
        for bm in b2.legal_moves:
            if is_black_recapture_of_white_queen(b2, bm):
                recapture = bm
                break
        if recapture is None:
            continue

        b3 = b2.copy()
        b3.push(recapture)

        # At this point, it's White to move.
        # We’ll defer the strict “mate within two Black moves” check to a more robust function.
        return offer, white_reply, recapture

    return None

def black_mates_within_two_moves_after_recapture(engine, board_after_recapture: chess.Board) -> bool:
    """
    board_after_recapture is the position AFTER Black recaptured White queen.
    It's now White to move.
    Requirement: regardless of White's reply, Black can mate by its 2nd move.
    We'll approximate conservatively by:
      - Consider top N White defenses
      - For each defense, check if Black has mate in <=2 from the resulting Black-to-move position.
    """
    if board_after_recapture.turn != chess.WHITE:
        return False

    # If White is already checkmated (rare here), accept
    if board_after_recapture.is_checkmate():
        return True

    # Get candidate white moves (defenses)
    infos = engine.analyse(
        board_after_recapture,
        limit=chess.engine.Limit(time=CHECK_MOVE_TIME_MS / 1000),
        multipv=min(6, len(list(board_after_recapture.legal_moves)))
    )

    candidate_white_moves = []
    for info in infos:
        pv = info.get("pv")
        if pv:
            candidate_white_moves.append(pv[0])

    # If analysis didn't return PVs, fall back to legal moves
    if not candidate_white_moves:
        candidate_white_moves = list(board_after_recapture.legal_moves)

    # Test up to 6 plausible defenses
    candidate_white_moves = candidate_white_moves[:6]

    for wm in candidate_white_moves:
        b = board_after_recapture.copy()
        b.push(wm)  # now Black to move
        if b.is_game_over(claim_draw=True):
            # if white stalemates or draws, doesn't meet "checkmate" goal
            return False

        # Does Black have mate in <=2 from here?
        if not has_mate_in_leq(engine, b, MAX_MATE_PLY):
            return False

    return True

# -----------------------------
# Main
# -----------------------------

def main():
    random.seed(SEED)

    if not os.path.exists(STOCKFISH_PATH):
        raise SystemExit(
            f"Stockfish not found at {STOCKFISH_PATH}\n"
            f"Set STOCKFISH_PATH env var or edit the script.\n"
        )

    engine = chess.engine.SimpleEngine.popen_uci(STOCKFISH_PATH)
    try:
        # Make engine deterministic-ish but still allow some variety via our randomness.
        engine.configure({
            "Threads": max(1, os.cpu_count() or 1),
            "Hash": 256,
        })

        for i in range(1, MAX_GAMES_TO_TRY + 1):
            g = generate_reasonable_game_and_find_motif(engine)
            if g is not None:
                print(f"FOUND on attempt {i}!\n")
                print(g, end="\n\n")
                # Also write PGN
                with open("generated_qq_offer_mate.pgn", "w", encoding="utf-8") as f:
                    print(g, file=f, end="\n\n")
                print("Saved to generated_qq_offer_mate.pgn")
                return

            if i % 100 == 0:
                print(f"Tried {i} games... (no match yet)")

        print("No matching game found within the search budget.")
        print("Try loosening MAX_CP_LOSS_PER_MOVE (e.g., 200), increasing MAX_GAMES_TO_TRY,")
        print("or increasing CHECK_MOVE_TIME_MS / GEN_MOVE_TIME_MS.")
    finally:
        engine.quit()

if __name__ == "__main__":
    main()

