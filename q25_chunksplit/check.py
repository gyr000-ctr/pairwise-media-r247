
"""公开检查：功能 / 精度 / 资源 / 边界 / 性能 / 稳定性，与两条只读参照同时比对。"""
import gc
import math
import random
import struct
import sys
import threading
import time
import tracemalloc

import cases
import core
import witness

REL = 1e-12
MEM_MAX = 4096
ACCEL = 20.0
DROP = 0.10
MAXBLOCKS = 256
INF = float("inf")
EXACT_KEYS = ("blocks", "values", "boundary_xor", "empty_blocks", "residues")
FLOAT_KEYS = ("total_sum", "total_abs", "block_abs_sum", "block_abs_max")


def fail(msg):
    print("FAIL %s" % msg)
    sys.exit(1)


def exact(blob):
    """第二条参照：整块顺序读，逐块切片后一次高精度求和（不逐值增量归约）。"""
    if len(blob) < 16:
        raise ValueError(40001)
    blocks = int.from_bytes(blob[0:4], "little")
    n = int.from_bytes(blob[4:8], "little")
    flags = int.from_bytes(blob[8:12], "little")
    res = int.from_bytes(blob[12:16], "little")
    if blocks == 0 or n == 0:
        raise ValueError(40002)
    if flags or res:
        raise ValueError(40003)
    if blocks > MAXBLOCKS:
        raise ValueError(40004)
    tbl = 16 + 4 * blocks
    if len(blob) < tbl:
        raise ValueError(40001)
    bl = []
    prev = 0
    bxor = 0
    for i in range(blocks):
        b = int.from_bytes(blob[16 + 4 * i:20 + 4 * i], "little")
        if i == 0:
            if b != 0:
                raise ValueError(40004)
        elif b < prev:
            raise ValueError(40004)
        if b > n:
            raise ValueError(40004)
        bl.append(b)
        bxor ^= b
        prev = b
    if len(blob) < tbl + 8 * n:
        raise ValueError(40001)
    vals = struct.unpack_from("<%dd" % n, blob, tbl)
    for x in vals:
        if x != x or x == INF or x == -INF:
            raise ValueError(40005)
    block_abs = []
    empty = 0
    for i in range(blocks):
        lo = bl[i]
        hi = bl[i + 1] if i + 1 < blocks else n
        if hi == lo:
            empty += 1
            continue
        block_abs.append(abs(math.fsum(vals[lo:hi])))
    return {"blocks": blocks, "values": n, "total_sum": math.fsum(vals),
            "total_abs": math.fsum([abs(x) for x in vals]),
            "block_abs_sum": math.fsum(block_abs),
            "block_abs_max": max(block_abs) if block_abs else 0.0,
            "boundary_xor": bxor, "empty_blocks": empty,
            "residues": len(blob) - tbl - 8 * n}


def verify(got, exp, tag):
    if not isinstance(got, dict):
        fail("%s 返回值不是字典" % tag)
    for k in EXACT_KEYS + FLOAT_KEYS:
        if k not in got:
            fail("%s 缺少输出项 %s" % (tag, k))
    for k in EXACT_KEYS:
        if got.get(k) != exp[k]:
            fail("%s %s=%r 期望 %r" % (tag, k, got.get(k), exp[k]))
    for k in FLOAT_KEYS:
        try:
            s = float(got.get(k))
        except (TypeError, ValueError):
            fail("%s %s 不是数值" % (tag, k))
        if abs(s - exp[k]) > REL * max(abs(exp[k]), 1e-300):
            fail("%s %s=%r 期望 %r" % (tag, k, s, exp[k]))


def run(parts):
    pulled = {"n": 0}

    def feed():
        for p in parts:
            pulled["n"] += 1
            yield p

    got = core.merge_blocks(feed())
    if pulled["n"] > len(parts):
        fail("片段被重复消费")
    return got


def best_pair(a, b, reps=3):
    gc.disable()
    try:
        ta = float("inf")
        tb = float("inf")
        for _ in range(reps):
            t0 = time.perf_counter()
            a()
            dt = time.perf_counter() - t0
            if dt < ta:
                ta = dt
            t0 = time.perf_counter()
            b()
            dt = time.perf_counter() - t0
            if dt < tb:
                tb = dt
        return ta, tb
    finally:
        gc.enable()


def per_value_pair(small, big, n_small, n_big, reps=7):
    gc.disable()
    try:
        ta = float("inf")
        tb = float("inf")
        for _ in range(reps):
            t0 = time.perf_counter()
            small()
            dt = time.perf_counter() - t0
            if dt < ta:
                ta = dt
            t0 = time.perf_counter()
            big()
            dt = time.perf_counter() - t0
            if dt < tb:
                tb = dt
        return ta / n_small, tb / n_big
    finally:
        gc.enable()


def peak_of(fn):
    tracemalloc.start()
    tracemalloc.reset_peak()
    r = fn()
    _cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return r, peak


def table_end(raw):
    blocks = int.from_bytes(raw[0:4], "little")
    return 16 + 4 * blocks


def main():
    # 一、功能：各类块划分与取值分布 × 任意切分
    for case in ("single", "even", "uneven", "blanks", "offset", "cancel", "scale",
                 "subn"):
        raw, _s = cases.stream(case, 7)
        te = table_end(raw)
        exp = exact(raw)
        ref = witness.merge_blocks([raw])
        verify(core.merge_blocks([raw]), exp, case + "/whole")
        verify(core.merge_blocks([raw]), ref, case + "/whole")
        for mode, k in (("byte", 0), ("value", 0), ("block", 0),
                        ("random", 2), ("random", 7), ("random", 23)):
            parts = cases.split(raw, mode, seed=k, k=k, table_end=te)
            verify(run(parts), exp, "%s/%s%d" % (case, mode, k))
            if case in ("single", "blanks", "offset"):
                verify(run(parts), witness.merge_blocks(parts), "%s/%s%d" % (case, mode, k))

    # 二、同一实例连续处理多条流、切换后状态复位
    for case in ("even", "offset", "blanks"):
        raw, _s = cases.stream(case, 13)
        te = table_end(raw)
        exp = exact(raw)
        verify(core.merge_blocks(cases.split(raw, "byte", table_end=te)), exp,
               case + "/连续1")
        verify(core.merge_blocks(cases.split(raw, "value", table_end=te)), exp,
               case + "/连续2")

    # 三、任意切分等价：短流枚举全部两个切点
    raw, _s = cases.stream("single", 19)
    exp = exact(raw)
    n = len(raw)
    for a in range(0, n + 1, 2):
        for b in range(a, n + 1, 3):
            verify(core.merge_blocks([raw[:a], raw[a:b], raw[b:]]), exp,
                   "切点(%d,%d)" % (a, b))

    # 四、乱序重放：取值与块划分整体回放，账目一致
    raw, _s = cases.stream("even", 23)
    exp = exact(raw)
    verify(core.merge_blocks([raw, raw]), exact(raw + raw), "两轮回放")

    # 五、精度：偏移、抵消、极大尺度、次正规
    for case in ("offset", "cancel", "scale", "subn"):
        raw, _s = cases.stream(case, 9)
        te = table_end(raw)
        for mode in ("whole", "byte", "random"):
            parts = cases.split(raw, mode, seed=3, k=4, table_end=te)
            verify(run(parts), exact(raw), "精度/" + case + "/" + mode)

    # 六、边界与畸形：致命型逐类唯一编号
    good, _s = cases.stream("even", 5)
    te = table_end(good)
    head, rest = good[:16], good[te:]
    bad = [
        (40001, good[:15]),
        (40001, head + cases.table([0, 8])[:4]),
        (40001, good[:te + 8 * 3]),
        (40002, cases.header(0, 64) + rest),
        (40002, cases.header(8, 0) + rest),
        (40003, cases.header(8, 64, flags=1) + rest),
        (40003, cases.header(8, 64, reserved=1) + rest),
        (40004, cases.header(MAXBLOCKS + 1, 64) + rest),
        (40004, cases.header(8, 64) + cases.table([8] + [8] * 7) + rest),
        (40004, cases.header(8, 64) + cases.table([0, 16, 8, 24, 32, 40, 48, 56]) + rest),
        (40004, cases.header(8, 64) + cases.table([0, 8, 16, 24, 32, 40, 48, 72]) + rest),
        (40005, cases.header(1, 4) + cases.table([0])
         + struct.pack("<4d", 1.0, float("nan"), 2.0, 3.0)),
        (40005, cases.header(1, 4) + cases.table([0])
         + struct.pack("<4d", 1.0, 2.0, float("inf"), 3.0)),
    ]
    for code, chunk in bad:
        for parts in ([chunk], [chunk[i:i + 1] for i in range(len(chunk))],
                      cases.split(chunk, "random", seed=2, k=3)):
            try:
                core.merge_blocks(parts)
                fail("畸形取值流 %d 未报错" % code)
            except ValueError as e:
                if not e.args or e.args[0] != code:
                    fail("畸形取值流错误码 %r 期望 %d" % (e.args[:1], code))
            except Exception as e:  # noqa: BLE001
                fail("畸形取值流抛了 %r 期望 ValueError(%d)" % (type(e).__name__, code))
    verify(core.merge_blocks(cases.split(good, "byte", table_end=te)), exact(good),
           "坏输入之后复算")

    # 七、跳过型：空块记 0 且计数正确，尾部残量只计数不报错
    raw, _s = cases.stream("blanks", 7)
    got = core.merge_blocks([raw])
    verify(got, exact(raw), "空块")
    if got["empty_blocks"] != 5:
        fail("空块的账目不对: %r" % (got,))
    for tail in (1, 3, 5, 7, 9, 40):
        blob = good + bytes([0xA7]) * tail
        got = core.merge_blocks([blob])
        verify(got, exact(blob), "残量%d" % tail)
        if got["residues"] != tail:
            fail("残量%d 的账目不对: %r" % (tail, got))

    # 八、资源：约 4 KB / 1 MB / 4 MB 三档
    for name, case in (("4KB", "small"), ("1MB", "mb"), ("4MB", "xl")):
        raw, _s = cases.stream(case, 4)
        core.reset_stats()
        got, peak = peak_of(lambda: core.merge_blocks([raw]))
        st = core.stats()
        if peak > MEM_MAX:
            fail("%s 单次调用新增内存峰值 %d 字节超过 %d" % (name, peak, MEM_MAX))
        if st.get("calls", 0) != 1:
            fail("%s 调用计数不对: %r" % (name, st))
        if got["values"] < 1:
            fail("%s 取值个数为 0" % name)

    # 九、性能：与只读参照比吞吐，且规模放大 10 倍后每取值耗时涨幅不超过 10%
    small, _s = cases.stream("bulk", 12)
    large, _s2 = cases.stream("ten", 12)
    tb, tn = best_pair(lambda: witness.merge_blocks([small]),
                       lambda: core.merge_blocks([small]))
    got = core.merge_blocks([small])
    verify(got, exact(small), "性能档")
    verify(got, witness.merge_blocks([small]), "性能档")
    ratio = tb / max(tn, 1e-9)
    if ratio < ACCEL:
        fail("吞吐只有只读参照的 %.2f 倍（参照 %.1f ms，当前 %.3f ms）"
             % (ratio, tb * 1e3, tn * 1e3))
    ns = got["values"]
    g2 = core.merge_blocks([large])
    nb = g2["values"]
    core.merge_blocks([small])
    core.merge_blocks([large])
    t_small, t_big = per_value_pair(lambda: core.merge_blocks([small]),
                                    lambda: core.merge_blocks([large]), ns, nb)
    if t_big > (1.0 + DROP) * t_small:
        fail("规模放大 10 倍后每取值耗时从 %.1f ns 涨到 %.1f ns（超过 %.0f%%）"
             % (t_small * 1e9, t_big * 1e9, DROP * 100))

    # 十、稳定性：八线程并发一致，连续高频调用不退化
    docs = []
    for case in ("even", "offset", "uneven"):
        raw, _s = cases.stream(case, 41)
        docs.append((raw, exact(raw), table_end(raw)))
    errors = []
    barrier = threading.Barrier(8)

    def work(k):
        try:
            barrier.wait()
            for r in range(2):
                raw, exp, te = docs[(k + r) % len(docs)]
                verify(core.merge_blocks(
                    cases.split(raw, "random", seed=k + 1, k=7, table_end=te)),
                    exp, "并发%d" % k)
        except SystemExit:
            errors.append("线程 %d 断言失败" % k)
        except Exception as e:  # noqa: BLE001
            errors.append("线程 %d 抛 %r" % (k, e))

    threads = [threading.Thread(target=work, args=(k,)) for k in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        fail("并发不一致: " + errors[0])
    for raw, exp, te in docs:
        verify(core.merge_blocks(cases.split(raw, "byte", table_end=te)), exp, "并发后复算")
    hot, _s = cases.stream("even", 31)
    exp = exact(hot)
    for _ in range(200):
        verify(core.merge_blocks([hot]), exp, "高频调用")

    # 十一、工具链
    import bench
    bench.main()
    print("OK chunksplit")
    sys.exit(0)


if __name__ == "__main__":
    main()
