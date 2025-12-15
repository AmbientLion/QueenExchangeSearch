import os
import random
import time
import argparse
import chess
import chess.pgn
import chess.engine

# -----------------------------
# Defaults / knobs (can be overridden by CLI)
# -----------------------------
DEFAULT_MAX_CP_LOSS_PER_MOVE = 150
DEFAULT_GEN_MOVE_TIME_MS = 60
DEFAULT_CHECK_MOVE_TIME_MS = 150
DEFAULT_DEPTH_FOR_CP_LOSS = 12

DEFAULT_TOPK_CHOICES = 4
DEFAULT_WEIGHTED = True

DEFAULT_MAX_PLIES_PER_GAME = 160
DEFAULT_MAX_GAMES_TO_TRY = 8000

DEFAULT_SEED = 12345

DEFAULT_STATUS_EVERY_ATTEMPTS = 200
DEFAULT_STATUS_EVERY_SECONDS = 10.0

DEFAULT_MIN_PLIES_BEFORE_MOTIF = 16
DEFAULT_MATE_BLACK_MOVES = 2

# New: after motif, how many extra plies we allow to finish the mate line
DEFAULT_POST_MOTIF_MAX_PLIES = 24

# -----------------------------
# Built-in "classic" opening mini-book (SAN tokens are plies/half-moves)
# -----------------------------
OPENING_LIBRARY_SAN: list[list[str]] = [
    ["e4", "e5", "Nf3", "Nc6", "Bb5", "a6", "Ba4", "Nf6", "O-O", "Be7"],
    ["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5", "c3", "Nf6", "d4", "exd4"],
    ["e4", "e5", "Nf3", "Nc6", "d4", "exd4", "Nxd4", "Nf6", "Nc3", "Bb4"],
    ["d4", "d5", "c4", "e6", "Nc3", "Nf6", "Bg5", "Be7", "e3", "O-O"],
    ["d4", "d5", "c4", "c6", "Nc3", "Nf6", "Nf3", "dxc4", "a4", "Bf5"],
    ["e4", "c6", "d4", "d5", "Nc3", "dxe4", "Nxe4", "Bf5", "Ng3", "Bg6"],
    ["e4", "e6", "d4", "d5", "Nc3", "Bb4", "e5", "c5", "a3", "Bxc3+"],
    ["e4", "c5", "Nf3", "d6", "d4", "cxd4", "Nxd4", "Nf6", "Nc3", "a6"],
    ["d4", "Nf6", "c4", "g6", "Nc3", "Bg7", "e4", "d6", "Nf3", "O-O"],
    ["d4", "Nf6", "c4", "e6", "Nc3", "Bb4", "e3", "O-O", "Bd3", "d5"],
]


# -----------------------------
# Scoring helpers
# -----------------------------
def score_to_cp(info_score: chess.engine.PovScore, turn: chess.Color) -> int | None:
    s = info_score.pov(turn)
    if s.is_mate():
        return None
    return s.score(mate_score=100000)


def choose_weighted(moves, scores_cp):
    best = max(scores_cp)
    weights = []
    for cp in scores_cp:
        delta = max(-400, cp - best)
        w = 10 ** (delta / 200.0)
        weights.append(w)
    total = sum(weights)
    r = random.random() * total
    acc = 0.0
    for m, w in zip(moves, weights):
        acc += w
        if acc >= r:
            return m
    return moves[0]


def cp_loss_for_move(engine, board_before, played_move, depth_for_cp_loss: int):
    info_best = engine.analyse(board_before, limit=chess.engine.Limit(depth=depth_for_cp_loss))
    best_cp = score_to_cp(info_best["score"], board_before.turn)
    if best_cp is None:
        return 0

    after = board_before.copy()
    after.push(played_move)
    info_played = engine.analyse(after, limit=chess.engine.Limit(depth=depth_for_cp_loss))
    played_cp = score_to_cp(info_played["score"], board_before.turn)
    if played_cp is None:
        return 0

    return best_cp - played_cp


def has_mate_in_leq(engine, board, max_mate_plies: int, check_move_time_ms: int) -> bool:
    info = engine.analyse(board, limit=chess.engine.Limit(time=check_move_time_ms / 1000))
    s = info["score"].pov(board.turn)
    if not s.is_mate():
        return False
    return abs(s.mate()) <= max_mate_plies


# -----------------------------
# Motif detection / forcing
# -----------------------------
def is_white_queen_capture_of_black_queen(board: chess.Board, move: chess.Move) -> bool:
    if board.turn != chess.WHITE or not board.is_capture(move):
        return False
    mover = board.piece_at(move.from_square)
    captured = board.piece_at(move.to_square)
    return (
        mover and mover.color == chess.WHITE and mover.piece_type == chess.QUEEN and
        captured and captured.color == chess.BLACK and captured.piece_type == chess.QUEEN
    )


def is_black_recapture_of_white_queen(board: chess.Board, move: chess.Move) -> bool:
    if board.turn != chess.BLACK or not board.is_capture(move):
        return False
    captured = board.piece_at(move.to_square)
    return captured and captured.color == chess.WHITE and captured.piece_type == chess.QUEEN


def try_find_motif_from_position(board: chess.Board):
    if board.turn != chess.BLACK:
        return None

    queen_moves = []
    for move in board.legal_moves:
        p = board.piece_at(move.from_square)
        if p and p.color == chess.BLACK and p.piece_type == chess.QUEEN:
            queen_moves.append(move)

    random.shuffle(queen_moves)

    for offer in queen_moves:
        b1 = board.copy()
        b1.push(offer)

        reply = None
        for wm in b1.legal_moves:
            if is_white_queen_capture_of_black_queen(b1, wm) and wm.to_square == offer.to_square:
                reply = wm
                break
        if reply is None:
            continue

        b2 = b1.copy()
        b2.push(reply)

        recapture = None
        for bm in b2.legal_moves:
            if is_black_recapture_of_white_queen(b2, bm):
                recapture = bm
                break
        if recapture is None:
            continue

        return offer, reply, recapture

    return None


def black_mates_within_n_black_moves_after_recapture(
    engine,
    board_after_recapture: chess.Board,
    mate_black_moves: int,
    check_move_time_ms: int
) -> bool:
    if board_after_recapture.turn != chess.WHITE:
        return False
    if board_after_recapture.is_checkmate():
        return True
    if mate_black_moves <= 0:
        return False

    # If it's Black to move and we want mate within N Black moves => <= (2N-1) plies.
    max_mate_plies_for_black = 2 * mate_black_moves - 1

    num = min(6, len(list(board_after_recapture.legal_moves)))
    infos = engine.analyse(
        board_after_recapture,
        limit=chess.engine.Limit(time=check_move_time_ms / 1000),
        multipv=max(1, num),
    )

    defenses = []
    for info in infos:
        pv = info.get("pv")
        if pv:
            defenses.append(pv[0])

    if not defenses:
        defenses = list(board_after_recapture.legal_moves)

    defenses = defenses[:6]

    for wm in defenses:
        b = board_after_recapture.copy()
        b.push(wm)  # Black to move
        if b.is_game_over(claim_draw=True):
            return False
        if not has_mate_in_leq(engine, b, max_mate_plies_for_black, check_move_time_ms):
            return False

    return True


# -----------------------------
# Opening prefix loaders
# -----------------------------
def apply_opening_san(board: chess.Board, san_moves: list[str]):
    for san in san_moves:
        board.push_san(san)


def apply_opening_uci(board: chess.Board, uci_moves: list[str]):
    for uci in uci_moves:
        board.push(chess.Move.from_uci(uci))


def load_opening_from_pgn(pgn_path: str, plies: int) -> list[chess.Move]:
    with open(pgn_path, "r", encoding="utf-8") as f:
        game = chess.pgn.read_game(f)
    if game is None:
        raise ValueError("No game found in PGN.")

    moves = []
    node = game
    while node.variations and len(moves) < plies:
        node = node.variation(0)
        moves.append(node.move)

    return moves


def opening_prefix_from_random_san(plies: int) -> list[chess.Move]:
    if plies <= 0:
        return []
    line = random.choice(OPENING_LIBRARY_SAN)[:plies]
    b = chess.Board()
    apply_opening_san(b, line)
    return list(b.move_stack)


def add_prefix_to_pgn(game: chess.pgn.Game, prefix_moves: list[chess.Move]):
    node = game
    for m in prefix_moves:
        node = node.add_variation(m)
    return node


# -----------------------------
# NEW: deterministic post-motif playout to actual game end + enforce 0-1
# -----------------------------
def play_out_to_game_over(engine, board: chess.Board, node: chess.pgn.GameNode,
                          check_move_time_ms: int, max_extra_plies: int):
    """
    Plays best-engine moves until game over or max_extra_plies is reached.
    Returns (ended: bool, result_str: str).
    """
    for _ in range(max_extra_plies):
        if board.is_game_over(claim_draw=True):
            return True, board.result(claim_draw=True)

        info = engine.analyse(board, limit=chess.engine.Limit(time=check_move_time_ms / 1000))
        pv = info.get("pv")
        if not pv:
            break
        m = pv[0]
        node = node.add_variation(m)
        board.push(m)

    return board.is_game_over(claim_draw=True), (board.result(claim_draw=True) if board.is_game_over(claim_draw=True) else "*")


# -----------------------------
# Main search loop
# -----------------------------
def generate_from_opening_and_find(
    engine,
    prefix_moves: list[chess.Move],
    *,
    min_plies_before_motif: int,
    max_cp_loss_per_move: int,
    gen_move_time_ms: int,
    check_move_time_ms: int,
    depth_for_cp_loss: int,
    topk_choices: int,
    weighted: bool,
    max_plies_per_game: int,
    mate_black_moves: int,
    post_motif_max_plies: int
):
    board = chess.Board()

    for m in prefix_moves:
        if m not in board.legal_moves:
            return None, f"Illegal prefix move {m.uci()} encountered"
        board.push(m)

    game = chess.pgn.Game()
    node = add_prefix_to_pgn(game, prefix_moves)

    for _ply in range(len(prefix_moves), max_plies_per_game):
        if board.is_game_over(claim_draw=True):
            return None, "Game ended before motif found"

        if board.turn == chess.BLACK and _ply >= min_plies_before_motif:
            motif = try_find_motif_from_position(board)
            if motif is not None:
                offer, reply, recapture = motif

                for forced in (offer, reply, recapture):
                    loss = cp_loss_for_move(engine, board, forced, depth_for_cp_loss)
                    if loss > max_cp_loss_per_move:
                        return None, f"Motif rejected: forced move too weak (cp loss {loss})"
                    node = node.add_variation(forced)
                    board.push(forced)

                if black_mates_within_n_black_moves_after_recapture(
                    engine, board, mate_black_moves, check_move_time_ms
                ):
                    ended, result = play_out_to_game_over(
                        engine, board, node,
                        check_move_time_ms=check_move_time_ms,
                        max_extra_plies=post_motif_max_plies
                    )

                    if not ended:
                        return None, "Motif accepted but playout did not reach game over (increase --post-motif-plies)"

                    # Enforce: Black must win
                    if result != "0-1":
                        return None, f"Motif accepted but final result was {result} (not a Black win)"

                    game.headers["Event"] = "Generated motif game"
                    game.headers["Site"] = "Local"
                    game.headers["Date"] = time.strftime("%Y.%m.%d")
                    game.headers["Round"] = "?"
                    game.headers["White"] = "White"
                    game.headers["Black"] = "Black"
                    game.headers["Result"] = result
                    return game, None

                return None, f"Motif found but mate-within-{mate_black_moves}-black-moves failed"

        infos = engine.analyse(
            board,
            limit=chess.engine.Limit(time=gen_move_time_ms / 1000),
            multipv=topk_choices
        )

        cand_moves, cand_scores = [], []
        for info in infos:
            pv = info.get("pv")
            if not pv:
                continue
            m = pv[0]
            sc = score_to_cp(info["score"], board.turn)
            if sc is None:
                sc = 99999
            cand_moves.append(m)
            cand_scores.append(sc)

        if not cand_moves:
            return None, "No candidate moves returned by engine"

        move = choose_weighted(cand_moves, cand_scores) if weighted else random.choice(cand_moves)

        loss = cp_loss_for_move(engine, board, move, depth_for_cp_loss)
        if loss > max_cp_loss_per_move:
            viable = []
            for cm in cand_moves:
                l = cp_loss_for_move(engine, board, cm, depth_for_cp_loss)
                if l <= max_cp_loss_per_move:
                    viable.append(cm)
            if not viable:
                return None, f"Rejected: no moves under cp-loss threshold (best tried loss {loss})"
            move = random.choice(viable)

        node = node.add_variation(move)
        board.push(move)

    return None, f"Reached max plies ({max_plies_per_game}) without motif"


def fmt_hms(seconds: float) -> str:
    seconds = int(seconds)
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    if h > 0:
        return f"{h}h{m:02d}m{s:02d}s"
    if m > 0:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stockfish", default=os.environ.get("STOCKFISH_PATH", "./stockfish"))
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)

    grp = ap.add_mutually_exclusive_group(required=False)
    grp.add_argument("--san", nargs="+", help="Opening prefix as SAN plies, e.g. e4 e5 Nf3 Nc6 Bb5 a6")
    grp.add_argument("--uci", nargs="+", help="Opening prefix as UCI plies, e.g. e2e4 e7e5 g1f3 b8c6")
    grp.add_argument("--pgn", help="PGN file containing a game; use first N plies as the opening prefix")

    ap.add_argument("--plies", type=int, default=12)
    ap.add_argument("--random-opening", type=int, default=0)

    ap.add_argument("--min-plies-before-motif", type=int, default=DEFAULT_MIN_PLIES_BEFORE_MOTIF)
    ap.add_argument("--mate-black-moves", type=int, default=DEFAULT_MATE_BLACK_MOVES)

    ap.add_argument("--tries", type=int, default=DEFAULT_MAX_GAMES_TO_TRY)

    ap.add_argument("--out", default="generated_qq_offer_mate.pgn",
                    help="Base output PGN filename (timestamp will be added automatically).")


    ap.add_argument("--time-limit", type=float, default=0.0)
    ap.add_argument("--status-every-attempts", type=int, default=DEFAULT_STATUS_EVERY_ATTEMPTS)
    ap.add_argument("--status-every-seconds", type=float, default=DEFAULT_STATUS_EVERY_SECONDS)

    ap.add_argument("--max-cp-loss", type=int, default=DEFAULT_MAX_CP_LOSS_PER_MOVE)
    ap.add_argument("--gen-ms", type=int, default=DEFAULT_GEN_MOVE_TIME_MS)
    ap.add_argument("--check-ms", type=int, default=DEFAULT_CHECK_MOVE_TIME_MS)
    ap.add_argument("--cp-depth", type=int, default=DEFAULT_DEPTH_FOR_CP_LOSS)
    ap.add_argument("--topk", type=int, default=DEFAULT_TOPK_CHOICES)
    ap.add_argument("--uniform", action="store_true")
    ap.add_argument("--max-plies", type=int, default=DEFAULT_MAX_PLIES_PER_GAME)

    # NEW: if mate line takes a bit longer, allow more playout after motif
    ap.add_argument("--post-motif-plies", type=int, default=DEFAULT_POST_MOTIF_MAX_PLIES,
                    help="After motif is accepted, play out up to this many additional plies to reach game end.")

    args = ap.parse_args()
    random.seed(args.seed)
    out_pgn = timestamped_filename(args.out)

    if not os.path.exists(args.stockfish):
        raise SystemExit(f"Stockfish not found at: {args.stockfish}")

    if args.random_opening > 0 and (args.san or args.uci or args.pgn):
        raise SystemExit("Use either --random-opening N OR one of --san/--uci/--pgn (not both).")

    prefix_moves: list[chess.Move] = []
    b = chess.Board()
    try:
        if args.san:
            apply_opening_san(b, args.san)
            prefix_moves = list(b.move_stack)
        elif args.uci:
            apply_opening_uci(b, args.uci)
            prefix_moves = list(b.move_stack)
        elif args.pgn:
            prefix_moves = load_opening_from_pgn(args.pgn, args.plies)
        elif args.random_opening > 0:
            prefix_moves = opening_prefix_from_random_san(args.random_opening)
    except Exception as e:
        raise SystemExit(f"Failed to apply opening prefix: {e}")

    engine = chess.engine.SimpleEngine.popen_uci(args.stockfish)
    start = time.monotonic()
    last_status_time = start
    last_failure = "n/a"

    print("=== Motif search ===")
    if prefix_moves:
        print(f"Prefix plies: {len(prefix_moves)}")
    else:
        print("Prefix: none (starting from initial position)")
    if args.random_opening > 0:
        print(f"Random opening: ON ({args.random_opening} plies)")
    print(f"Min plies before motif: {args.min_plies_before_motif}")
    print(f"Mate requirement: within {args.mate_black_moves} Black moves")
    print("Constraint: Black must win (0-1)")
    print(f"Post-motif playout cap: {args.post_motif_plies} plies")
    print(f"Max cp loss/move: {args.max_cp_loss}")
    print(f"Gen time: {args.gen_ms} ms | Check time: {args.check_ms} ms | CP-depth: {args.cp_depth}")
    print(f"TopK: {args.topk} | Choice: {'uniform' if args.uniform else 'weighted'}")
    print(f"Time limit: {'infinite' if args.time_limit <= 0 else str(args.time_limit)+'s'}")
    print("--------------------")

    try:
        engine.configure({
            "Threads": max(1, os.cpu_count() or 1),
            "Hash": 256,
        })

        for i in range(1, args.tries + 1):
            now = time.monotonic()
            elapsed = now - start

            if args.time_limit > 0 and elapsed >= args.time_limit:
                print(f"\n⏱️  Time limit reached after {fmt_hms(elapsed)}. Stopping.")
                print(f"Last failure reason: {last_failure}")
                return

            game, failure = generate_from_opening_and_find(
                engine,
                prefix_moves,
                min_plies_before_motif=args.min_plies_before_motif,
                max_cp_loss_per_move=args.max_cp_loss,
                gen_move_time_ms=args.gen_ms,
                check_move_time_ms=args.check_ms,
                depth_for_cp_loss=args.cp_depth,
                topk_choices=args.topk,
                weighted=not args.uniform,
                max_plies_per_game=args.max_plies,
                mate_black_moves=args.mate_black_moves,
                post_motif_max_plies=args.post_motif_plies
            )

            if game is not None:
                print(f"\n✅ FOUND on attempt {i} after {fmt_hms(elapsed)}!\n")
                print(game, end="\n\n")
                with open(out_pgn, "w", encoding="utf-8") as f:
                    print(game, file=f, end="\n\n")
                print(f"Saved to {out_pgn}")
                return

            last_failure = failure or "unknown"

            if (i % args.status_every_attempts == 0) or ((now - last_status_time) >= args.status_every_seconds):
                rate = i / elapsed if elapsed > 0 else 0.0
                remaining = ""
                if args.time_limit > 0:
                    rem = max(0.0, args.time_limit - elapsed)
                    remaining = f" | remaining {fmt_hms(rem)}"
                print(f"[{fmt_hms(elapsed)}] attempts={i} ({rate:.2f}/s){remaining} | last: {last_failure}")
                last_status_time = now

        elapsed = time.monotonic() - start
        print(f"\nNo matching game found in {args.tries} attempts ({fmt_hms(elapsed)}).")
        print(f"Last failure reason: {last_failure}")
        print("Try: --tries 50000, or relax --max-cp-loss, or increase --check-ms, or raise --post-motif-plies.")
    finally:
        engine.quit()

def timestamped_filename(base: str) -> str:
    """
    If base ends with .pgn, insert a timestamp before the extension.
    Otherwise, append a timestamp.
    """
    ts = time.strftime("%Y-%m-%d_%H-%M-%S")
    if base.lower().endswith(".pgn"):
        return base[:-4] + f"_{ts}.pgn"
    return base + f"_{ts}"


if __name__ == "__main__":
    main()
