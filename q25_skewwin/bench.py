
import time

import cases
import core


def main():
    for case in ("single", "flat", "skewed", "heavy", "offset", "scale", "degen"):
        raw, _m = cases.stream(case, 11)
        core.reset_stats()
        t0 = time.perf_counter()
        got = core.window_stats(cases.split(raw, "whole"))
        dt = (time.perf_counter() - t0) * 1e3
        print("case=%s bytes=%d windows=%d values=%d degen=%d ms=%.3f "
              "skew_abs=%.17g kurt_abs=%.17g skew_max=%.17g"
              % (case, len(raw), got["windows"], got["values"], got["degenerate"],
                 dt, got["skew_abs_sum"], got["kurt_abs_sum"], got["skew_abs_max"]))
    raw, _m = cases.stream("bulk", 12)
    best = 0.0
    got = None
    for _ in range(3):
        t0 = time.perf_counter()
        got = core.window_stats([raw])
        dt = time.perf_counter() - t0
        rate = (got["windows"] * 16) / dt if dt > 0 else 0.0
        if rate > best:
            best = rate
    print("bulk windows=%d values_per_s=%.0f" % (got["windows"], best))
    print("done")


if __name__ == "__main__":
    main()
