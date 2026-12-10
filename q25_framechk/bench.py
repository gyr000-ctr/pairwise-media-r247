
import time

import cases
import core


def main():
    for case in ("tiny", "mix", "numeric", "padheavy", "long"):
        raw, _m = cases.stream(case, 11)
        core.reset_stats()
        t0 = time.perf_counter()
        got = core.audit_stream(cases.split(raw, "whole"))
        dt = (time.perf_counter() - t0) * 1e3
        st = core.stats()
        print("case=%s bytes=%d recs=%d valid=%d content=%d bnd=%d skipped=%d "
              "staging=%d ms=%.3f sum=%.17g digest=%08x"
              % (case, len(raw), st["records"], got["valid_records"],
                 got["content_bytes"], got["boundaries"], got["skipped"],
                 st["staging"], dt, got["value_sum"], got["digest"]))
    raw, _m = cases.stream("bulk", 12)
    best = 0.0
    got = None
    for _ in range(3):
        t0 = time.perf_counter()
        got = core.audit_stream([raw])
        dt = time.perf_counter() - t0
        rate = len(raw) / dt if dt > 0 else 0.0
        if rate > best:
            best = rate
    print("bulk bytes=%d recs=%d bytes_per_s=%.0f" % (len(raw), got["records"], best))
    print("done")


if __name__ == "__main__":
    main()
