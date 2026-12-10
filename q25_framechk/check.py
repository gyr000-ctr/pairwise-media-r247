
"""公开检查：功能 / 精度 / 资源 / 边界 / 性能 / 稳定性，与两条只读参照同时比对。"""
import gc
import math
import random
import struct
import sys
import threading
import time
import tracemalloc
import zlib

import cases
import core
import witness

REL = 1e-12
MEM_MAX = 4096
ACCEL = 20.0
DROP = 0.10
MAXLEN = 65536
INF = float("inf")
EXACT_KEYS = ("records", "valid_records", "content_bytes", "digest",
              "seg_id_xor", "boundaries", "skipped")
KEYS = EXACT_KEYS + ("value_sum",)


def fail(msg):
    print("FAIL %s" % msg)
    sys.exit(1)


def exact(blob):
    """第二条参照：整块顺序读、按下标推进（不流式、不重同步）。"""
    n = len(blob)
    i = 0
    records = 0
    valid = 0
    content = 0
    skipped = 0
    boundaries = 0
    digest = 0
    seg_xor = 0
    vals = []
    while i < n:
        tag = blob[i]
        i += 1
        length = 0
        shift = 0
        nb = 0
        got = False
        while True:
            if i >= n:
                break
            b = blob[i]
            i += 1
            nb += 1
            length |= (b & 0x7F) << shift
            if not (b & 0x80):
                got = True
                break
            if nb >= 4:
                raise ValueError(40001)
            shift += 7
        if not got:
            break
        need = 1 if length < 0x80 else 2 if length < 0x4000 else 3 if length < 0x200000 else 4
        if nb != need:
            raise ValueError(40001)
        if length > MAXLEN:
            raise ValueError(40002)
        if tag not in (0x01, 0x02, 0x7F):
            raise ValueError(40003)
        if (tag == 0x01 and length < 8) or (tag == 0x02 and length != 4):
            raise ValueError(40004)
        end = i + length
        if end + 4 > n:
            break
        payload = blob[i:end]
        i = end
        decl = int.from_bytes(blob[i:i + 4], "little")
        i += 4
        records += 1
        if (zlib.adler32(payload) & 0xFFFFFFFF) != decl:
            skipped += 1
            continue
        if tag == 0x01:
            x = struct.unpack_from("<d", payload, 0)[0]
            if x != x or x == INF or x == -INF:
                skipped += 1
                continue
            valid += 1
            content += length - 8
            digest ^= decl
            vals.append(x)
        elif tag == 0x02:
            boundaries += 1
            seg_xor ^= int.from_bytes(payload, "little")
    return {"records": records, "valid_records": valid, "content_bytes": content,
            "digest": digest & 0xFFFFFFFF, "value_sum": math.fsum(vals),
            "seg_id_xor": seg_xor & 0xFFFFFFFF, "boundaries": boundaries,
            "skipped": skipped}


def verify(got, exp, tag):
    if not isinstance(got, dict):
        fail("%s 返回值不是字典" % tag)
    for k in KEYS:
        if k not in got:
            fail("%s 缺少输出项 %s" % (tag, k))
    for k in EXACT_KEYS:
        if got.get(k) != exp[k]:
            fail("%s %s=%r 期望 %r" % (tag, k, got.get(k), exp[k]))
    try:
        s = float(got.get("value_sum"))
    except (TypeError, ValueError):
        fail("%s value_sum 不是数值" % tag)
    if abs(s - exp["value_sum"]) > REL * max(abs(exp["value_sum"]), 1e-300):
        fail("%s value_sum=%r 期望 %r" % (tag, s, exp["value_sum"]))


def run(parts):
    pulled = {"n": 0}

    def feed():
        for p in parts:
            pulled["n"] += 1
            yield p

    got = core.audit_stream(feed())
    if pulled["n"] > len(parts):
        fail("片段被重复消费")
    return got


def both(blob, parts, tag):
    exp = exact(blob)
    verify(run(parts), exp, tag + "/整块参照")
    verify(run(parts), witness.audit_stream(iter(parts)), tag + "/只读参照")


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


def per_record_pair(small, big, n_small, n_big, reps=7):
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


def marks_split(blob, marks, k=2):
    n = len(marks) - 1
    cuts = [marks[(n * j) // k] for j in range(1, k)]
    out = []
    prev = 0
    for c in cuts:
        out.append(blob[prev:c])
        prev = c
    out.append(blob[prev:])
    return out


def main():
    # 一、功能：各类记录形态 × 任意切分
    for case in ("single", "tiny", "mix", "numeric", "padheavy"):
        raw, marks = cases.stream(case, 7)
        exp = exact(raw)
        ref = witness.audit_stream(iter([raw]))
        verify(core.audit_stream([raw]), exp, case + "/whole")
        verify(core.audit_stream([raw]), ref, case + "/whole")
        for mode, k in (("byte", 0), ("pairs", 0), ("random", 2),
                        ("random", 5), ("random", 17)):
            parts = cases.split(raw, mode, seed=k, k=k)
            verify(run(parts), exp, "%s/%s%d" % (case, mode, k))
            verify(run(parts), ref, "%s/%s%d" % (case, mode, k))
        for k in (2, 3, 5):
            verify(run(marks_split(raw, marks, k)), exp, "%s/边界%d" % (case, k))

    # 二、同一实例连续处理多条流、切换后状态复位
    for case in ("mix", "numeric", "tiny"):
        raw, _m = cases.stream(case, 13)
        exp = exact(raw)
        verify(core.audit_stream(cases.split(raw, "whole")), exp, case + "/连续1")
        verify(core.audit_stream(cases.split(raw, "byte")), exp, case + "/连续2")

    # 三、任意切分等价：短流枚举全部两个切点
    raw, _m = cases.stream("tiny", 19)
    exp = exact(raw)
    n = len(raw)
    for a in range(0, n + 1, 2):
        for b in range(a, n + 1, 3):
            verify(core.audit_stream([raw[:a], raw[a:b], raw[b:]]), exp,
                   "切点(%d,%d)" % (a, b))

    # 四、乱序重放：记录按任意顺序回放，账目一致
    raw, marks = cases.stream("mix", 23)
    exp = exact(raw)
    units = [raw[marks[j]:marks[j + 1]] for j in range(len(marks) - 1)]
    rnd = random.Random(5)
    for _ in range(6):
        order = list(units)
        rnd.shuffle(order)
        verify(core.audit_stream(order), exp, "记录乱序")
    verify(core.audit_stream(units + units), exact(raw + raw), "两轮回放")

    # 五、精度：极端尺度混排
    raw, _m = cases.stream("numeric", 9)
    for mode in ("whole", "byte", "random"):
        parts = cases.split(raw, mode, seed=3, k=4)
        verify(run(parts), exact(raw), "numeric/" + mode)
        verify(run(parts), witness.audit_stream(iter(parts)), "numeric/" + mode)

    # 六、边界与畸形：致命型逐类唯一编号
    bad = [
        (40001, cases.record(0x01, b"x" * 20, lenbytes=cases.overlong(20, 3))),
        (40001, cases.record(0x02, b"\x01\x00\x00\x00", lenbytes=b"\x84\x80\x80\x80\x00")),
        (40002, cases.record(0x01, b"x" * (MAXLEN + 1))),
        (40003, cases.record(0x05, b"")),
        (40004, cases.record(0x01, b"abc")),
        (40004, cases.record(0x02, b"abcde")),
    ]
    for code, chunk in bad:
        for parts in ([chunk], [chunk[i:i + 1] for i in range(len(chunk))],
                      cases.split(chunk, "random", seed=2, k=3)):
            try:
                core.audit_stream(parts)
                fail("畸形记录 %d 未报错" % code)
            except ValueError as e:
                if not e.args or e.args[0] != code:
                    fail("畸形记录错误码 %r 期望 %d" % (e.args[:1], code))
            except Exception as e:  # noqa: BLE001
                fail("畸形记录抛了 %r 期望 ValueError(%d)" % (type(e).__name__, code))
    good = cases.stream("tiny", 5)[0]
    verify(core.audit_stream(cases.split(good, "byte")), exact(good), "坏记录之后复算")

    # 七、跳过型：坏校验和与取值非有限都不进账目，流继续
    body = (cases.boundary(1)
            + cases.data(1.0, b"aa")
            + cases.data(2.0, b"bb", adler=0xDEADBEEF)
            + cases.data(4.0, b"cc")
            + cases.boundary(2, adler=0x11223344)
            + cases.data(8.0, b"dd")
            + cases.filler(5))
    got = core.audit_stream([body])
    verify(got, exact(body), "坏校验和记录")
    if (got["records"], got["valid_records"], got["boundaries"], got["skipped"]) != (7, 3, 1, 2):
        fail("坏校验和记录的账目不对: %r" % (got,))
    nanrec = cases.record(0x01, struct.pack("<d", float("nan")) + b"zz")
    infrec = cases.record(0x01, struct.pack("<d", float("-inf")))
    mixed = cases.boundary(0) + nanrec + infrec + cases.data(2.0, b"\x01")
    got = core.audit_stream([mixed])
    verify(got, exact(mixed), "取值非有限")
    if got["skipped"] != 2 or got["valid_records"] != 1:
        fail("取值非有限的账目不对: %r" % (got,))

    # 八、尾部截断：任意前缀都只丢弃残记录，不报错
    raw, _m = cases.stream("mix", 21)
    for cut in (0, 1, 2, 3, 5, 9, 13, 17, 20, 31, len(raw) - 1, len(raw)):
        verify(core.audit_stream([raw[:cut]]), exact(raw[:cut]), "截断%d" % cut)

    # 九、资源：4 KB / 1 MB / 4 MB 三档
    mid = cases.stream("huge", 4)[0]
    big = cases.stream("big", 5)[0]
    for name, blob in (("4KB", mid[:4096]), ("1MB", mid[:1 << 20]), ("4MB", big[:4 << 20])):
        core.reset_stats()
        got, peak = peak_of(lambda: core.audit_stream([blob]))
        st = core.stats()
        if peak > MEM_MAX:
            fail("%s 单次调用新增内存峰值 %d 字节超过 %d" % (name, peak, MEM_MAX))
        if st.get("staging", 0) > MEM_MAX:
            fail("%s 暂存峰值 %d 字节超过 %d" % (name, st["staging"], MEM_MAX))
        if st.get("bytes", 0) != len(blob):
            fail("%s 已拉取字节 %r != %d" % (name, st.get("bytes"), len(blob)))
        if st.get("records", 0) != got["records"]:
            fail("%s 记录计数与自报不一致" % name)

    # 十、性能：与只读参照比吞吐，且规模放大 10 倍后每记录耗时涨幅不超过 10%
    small, ms = cases.stream("bulk", 12)
    large, ml = cases.stream("huge", 12)
    tb, tn = best_pair(lambda: witness.audit_stream([small]),
                       lambda: core.audit_stream([small]))
    got = core.audit_stream([small])
    verify(got, exact(small), "性能档")
    verify(got, witness.audit_stream([small]), "性能档")
    ratio = tb / max(tn, 1e-9)
    if ratio < ACCEL:
        fail("吞吐只有只读参照的 %.2f 倍（参照 %.1f ms，当前 %.3f ms）"
             % (ratio, tb * 1e3, tn * 1e3))
    core.audit_stream([small])
    core.audit_stream([large])
    t_small, t_big = per_record_pair(lambda: core.audit_stream([small]),
                                     lambda: core.audit_stream([large]),
                                     len(ms) - 1, len(ml) - 1)
    if t_big > (1.0 + DROP) * t_small:
        fail("规模放大 10 倍后每记录耗时从 %.2f us 涨到 %.2f us（超过 %.0f%%）"
             % (t_small * 1e6, t_big * 1e6, DROP * 100))

    # 十一、稳定性：八线程并发一致，连续高频调用不退化
    docs = []
    for case in ("mix", "numeric", "padheavy"):
        raw, _m = cases.stream(case, 41)
        docs.append((raw, exact(raw)))
    errors = []
    barrier = threading.Barrier(8)

    def work(k):
        try:
            barrier.wait()
            for r in range(2):
                raw, exp = docs[(k + r) % len(docs)]
                verify(core.audit_stream(cases.split(raw, "random", seed=k + 1, k=7)),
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
    for raw, exp in docs:
        verify(core.audit_stream(cases.split(raw, "byte")), exp, "并发后复算")
    hot, _m = cases.stream("tiny", 31)
    exp = exact(hot)
    for _ in range(200):
        verify(core.audit_stream([hot]), exp, "高频调用")

    # 十二、工具链
    import bench
    bench.main()
    print("OK framechk")
    sys.exit(0)


if __name__ == "__main__":
    main()
