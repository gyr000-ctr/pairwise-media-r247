
import time

import cases
import core


def main():
    for case in ("single", "even", "uneven", "blanks", "offset", "cancel", "scale",
                 "subn"):
        raw, _s = cases.stream(case, 11)
        core.reset_stats()
        t0 = time.perf_counter()
        got = core.merge_blocks(cases.split(raw, "whole"))
        dt = (time.perf_counter() - t0) * 1e3
        print("case=%s bytes=%d blocks=%d values=%d empty=%d residues=%d ms=%.3f "
              "total=%.17g block_abs=%.17g"
              % (case, len(raw), got["blocks"], got["values"], got["empty_blocks"],
                 got["residues"], dt, got["total_sum"], got["block_abs_sum"]))
    raw, _s = cases.stream("bulk", 12)
    best = 0.0
    got = None
    for _ in range(3):
        t0 = time.perf_counter()
        got = core.merge_blocks([raw])
        dt = time.perf_counter() - t0
        rate = got["values"] / dt if dt > 0 else 0.0
        if rate > best:
            best = rate
    print("bulk blocks=%d values=%d values_per_s=%.0f"
          % (got["blocks"], got["values"], best))
    print("done")


if __name__ == "__main__":
    main()
