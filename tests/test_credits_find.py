"""a dim night scene that scores as text on black must not be taken as the credits start."""
import credits


def _f(flags, blacks, step=12.0, t0=2500.0):
    ks = list(flags)
    ts = [t0 + step * i for i in range(len(ks))]
    return ks, ts, ts[-1] + 10


def test_dim_scene_before_real_credits_is_skipped():   # Carrie S1E4 pattern
    flags = "....TTTTTT......T..TT.........BTTTTTTTTT.TTTTTTTTTTT"
    blacks = [0.6] * 4 + [0.73, 0.73, 0.80, 0.87, 0.82, 0.92] + [0.6] * 20 + [1.0] + [0.99] * 9 + [0.6] + [0.95] * 11
    ks, ts, dur = _f(flags, blacks)
    assert credits._find(ks, ts, dur, blacks) == 31   # first text frame after the fade


def test_strong_first_block_before_preview_is_kept():   # Carrie S1E1 pattern: credits, preview, more credits
    flags = "..................T....TTTTT............TT...TTTTTTTTTT"
    blacks = [0.5] * 18 + [0.85] + [0.2] * 4 + [0.98] * 5 + [0.3] * 12 + [0.96, 0.9] + [0.5] * 3 + [0.88] * 10
    ks, ts, dur = _f(flags, blacks)
    assert credits._find(ks, ts, dur, blacks) == 23


def test_dim_credits_that_reach_the_end_still_count():
    flags = "..............................TTTTTTTTTT"
    blacks = [0.5] * 30 + [0.85] * 10
    ks, ts, dur = _f(flags, blacks)
    assert credits._find(ks, ts, dur, blacks) == 30
