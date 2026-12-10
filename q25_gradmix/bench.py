
import time

import cases
import core


def main():
    for case in ("single", "mix", "wide", "offset", "scale", "zero", "cancel", "subn"):
        raw, _m = cases.stream(case, 11)
        core.reset_stats()
        t0 = time.perf_counter()
        got = core.mix_shards(cases.split(raw, "whole"))
        dt = (time.perf_counter() - t0) * 1e3
        print("case=%s bytes=%d dim=%d shards=%d used=%d skipped=%d ms=%.3f "
              "abs_sum=%.17g sq_sum=%.17g abs_max=%.17g"
              % (case, len(raw), got["dim"], got["shards"], got["used"],
                 got["skipped"], dt, got["mix_abs_sum"], got["mix_sq_sum"],
                 got["mix_abs_max"]))
    raw, _m = cases.stream("bulk", 12)
    best = 0.0
    got = None
    for _ in range(3):
        t0 = time.perf_counter()
        got = core.mix_shards([raw])
        dt = time.perf_counter() - t0
        rate = (got["shards"] * got["dim"]) / dt if dt > 0 else 0.0
        if rate > best:
            best = rate
    print("bulk shards=%d dim=%d values_per_s=%.0f"
          % (got["shards"], got["dim"], best))
    print("done")


if __name__ == "__main__":
    main()
