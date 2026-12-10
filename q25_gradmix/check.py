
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
MAXDIM = 64
MAXSHARDS = 65536
INF = float("inf")
EXACT_KEYS = ("shards", "used", "dim", "weight_digest", "skipped")
FLOAT_KEYS = ("weight_sum", "mix_abs_sum", "mix_sq_sum", "mix_abs_max")


def fail(msg):
    print("FAIL %s" % msg)
    sys.exit(1)


def head_of(blob):
    dim = int.from_bytes(blob[0:4], "little")
    shards = int.from_bytes(blob[4:8], "little")
    flags = int.from_bytes(blob[8:12], "little")
    res = int.from_bytes(blob[12:16], "little")
    if dim == 0 or shards == 0:
        raise ValueError(40002)
    if flags or res:
        raise ValueError(40003)
    if dim > MAXDIM or shards > MAXSHARDS:
        raise ValueError(40004)
    return dim, shards


def exact(blob):
    """第二条参照：按分片摊成逐维清单，再逐维一次高精度求和（两遍、不补偿增量）。"""
    if len(blob) < 16:
        raise ValueError(40001)
    dim, shards = head_of(blob)
    need = (dim + 1) * 8
    avail = (len(blob) - 16) // need
    complete = shards if avail > shards else avail
    parts = [[] for _ in range(dim)]
    wlist = []
    wdig = 0
    skipped = 0
    o = 16
    for _s in range(complete):
        w = struct.unpack_from("<d", blob, o)[0]
        row = struct.unpack_from("<%dd" % dim, blob, o + 8)
        bits = struct.unpack_from("<Q", blob, o)[0]
        o += need
        if w != w or w == INF or w == -INF:
            raise ValueError(40005)
        if w == 0.0:
            skipped += 1
            continue
        wlist.append(w)
        wdig ^= bits
        for j in range(dim):
            parts[j].append(w * row[j])
    mix = [math.fsum(parts[j]) for j in range(dim)]
    for m in mix:
        if m != m or m == INF or m == -INF:
            raise ValueError(40005)
    return {"shards": complete, "used": len(wlist), "dim": dim,
            "weight_sum": math.fsum(wlist),
            "mix_abs_sum": math.fsum([abs(m) for m in mix]),
            "mix_sq_sum": math.fsum([m * m for m in mix]),
            "mix_abs_max": max([abs(m) for m in mix]) if mix else 0.0,
            "weight_digest": wdig & 0xFFFFFFFFFFFFFFFF, "skipped": skipped}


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
        if s != s:
            fail("%s %s 是非数" % (tag, k))
        if abs(s - exp[k]) > REL * max(abs(exp[k]), 1e-300):
            fail("%s %s=%r 期望 %r" % (tag, k, s, exp[k]))


def run(parts):
    pulled = {"n": 0}

    def feed():
        for p in parts:
            pulled["n"] += 1
            yield p

    got = core.mix_shards(feed())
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


def case_dim(case):
    raw, _m = cases.stream(case, 7)
    return int.from_bytes(raw[0:4], "little")


def main():
    # 一、功能：各类分片形态 × 任意切分
    for case in ("single", "mix", "wide", "offset", "scale", "zero", "cancel", "subn"):
        raw, _m = cases.stream(case, 7)
        dim = int.from_bytes(raw[0:4], "little")
        exp = exact(raw)
        ref = witness.mix_shards([raw])
        verify(core.mix_shards([raw]), exp, case + "/whole")
        verify(core.mix_shards([raw]), ref, case + "/whole")
        for mode, k in (("byte", 0), ("value", 0), ("shard", 0),
                        ("random", 2), ("random", 7)):
            parts = cases.split(raw, mode, seed=k, k=k, dim=dim)
            verify(run(parts), exp, "%s/%s%d" % (case, mode, k))
            if case in ("single", "mix", "zero"):
                verify(run(parts), witness.mix_shards(parts), "%s/%s%d" % (case, mode, k))

    # 二、同一实例连续处理多条流、切换后状态复位
    for case in ("mix", "wide", "offset"):
        raw, _m = cases.stream(case, 13)
        dim = int.from_bytes(raw[0:4], "little")
        exp = exact(raw)
        verify(core.mix_shards(cases.split(raw, "byte", dim=dim)), exp, case + "/连续1")
        verify(core.mix_shards(cases.split(raw, "shard", dim=dim)), exp, case + "/连续2")

    # 三、任意切分等价：短流枚举全部两个切点
    raw, _m = cases.stream("single", 19)
    exp = exact(raw)
    n = len(raw)
    for a in range(0, n + 1, 2):
        for b in range(a, n + 1, 3):
            verify(core.mix_shards([raw[:a], raw[a:b], raw[b:]]), exp,
                   "切点(%d,%d)" % (a, b))

    # 四、分片乱序：分片之间可交换，账目一致
    raw, marks = cases.stream("mix", 23)
    dim = int.from_bytes(raw[0:4], "little")
    exp = exact(raw)
    head = raw[:16]
    body = raw[16:]
    step = 8 * (dim + 1)
    units = [body[i:i + step] for i in range(0, len(body), step)]
    rnd = random.Random(5)
    for _ in range(6):
        order = list(units)
        rnd.shuffle(order)
        verify(core.mix_shards([head] + order), exp, "分片乱序")
    verify(core.mix_shards([head] + units + units), exact(head + body + body), "两轮回放")

    # 五、精度：极端偏移、极大尺度、抵消、次正规
    for case in ("offset", "scale", "cancel", "subn"):
        raw, _m = cases.stream(case, 9)
        dim = int.from_bytes(raw[0:4], "little")
        for mode in ("whole", "byte", "random"):
            parts = cases.split(raw, mode, seed=3, k=4, dim=dim)
            verify(run(parts), exact(raw), "精度/" + case + "/" + mode)

    # 六、边界与畸形：致命型逐类唯一编号
    good = cases.stream("mix", 5)[0]
    base = good[:16] + good[16:16 + 8 * 6 + 8]
    bad = [
        (40001, good[:15]),
        (40002, cases.header(0, 3) + base[16:]),
        (40002, cases.header(4, 0)),
        (40003, cases.header(4, 2, flags=1) + base[16:]),
        (40003, cases.header(4, 2, reserved=1) + base[16:]),
        (40004, cases.header(65, 2) + base[16:]),
        (40004, cases.header(4, MAXSHARDS + 1) + base[16:]),
        (40005, cases.header(2, 1) + cases.shard(float("nan"), [1.0, 2.0])),
        (40005, cases.header(2, 1) + cases.shard(1.0, [1.0, float("inf")])),
        (40005, cases.header(2, 1) + cases.shard(float("inf"), [1.0, 2.0])),
    ]
    for code, chunk in bad:
        for parts in ([chunk], [chunk[i:i + 1] for i in range(len(chunk))],
                      cases.split(chunk, "random", seed=2, k=3)):
            try:
                core.mix_shards(parts)
                fail("畸形分片流 %d 未报错" % code)
            except ValueError as e:
                if not e.args or e.args[0] != code:
                    fail("畸形分片流错误码 %r 期望 %d" % (e.args[:1], code))
            except Exception as e:  # noqa: BLE001
                fail("畸形分片流抛了 %r 期望 ValueError(%d)" % (type(e).__name__, code))
    verify(core.mix_shards(cases.split(good, "byte", dim=5)), exact(good), "坏输入之后复算")

    # 七、跳过型：零权分片不计入，残片丢弃不报错
    raw, _m = cases.stream("zero", 7)
    got = core.mix_shards([raw])
    verify(got, exact(raw), "零权分片")
    if got["skipped"] < 3 or got["used"] + got["skipped"] != got["shards"]:
        fail("零权分片的账目不对: %r" % (got,))
    raw, _m = cases.stream("mix", 8)
    dim = int.from_bytes(raw[0:4], "little")
    step = 8 * (dim + 1)
    for cut in (1, 3, 7, step - 1, step + 5, 2 * step - 2):
        body = raw[:len(raw) - cut]
        got = core.mix_shards([body])
        verify(got, exact(body), "残片%d" % cut)
        if got["shards"] != (len(body) - 16) // step:
            fail("残片%d 的完整分片数不对" % cut)

    # 八、资源：4 KB / 1 MB / 4 MB 三档
    for name, case in (("4KB", "bulk"), ("1MB", "mb"), ("4MB", "xl")):
        raw, _m = cases.stream(case, 4)
        blob = raw if name != "4KB" else raw[:4096]
        core.reset_stats()
        got, peak = peak_of(lambda: core.mix_shards([blob]))
        st = core.stats()
        if peak > MEM_MAX:
            fail("%s 单次调用新增内存峰值 %d 字节超过 %d" % (name, peak, MEM_MAX))
        if st.get("calls", 0) != 1:
            fail("%s 调用计数不对: %r" % (name, st))
        if len(blob) >= (len(raw[:16]) + got["shards"] * 8 * (got["dim"] + 1)):
            if got["dim"] < 1:
                fail("%s 维数不对" % name)

    # 九、性能：与只读参照比吞吐，且规模放大 10 倍后每取值耗时涨幅不超过 10%
    small, _m = cases.stream("bulk", 12)
    large, _m2 = cases.stream("ten", 12)
    tb, tn = best_pair(lambda: witness.mix_shards([small]),
                       lambda: core.mix_shards([small]))
    got = core.mix_shards([small])
    verify(got, exact(small), "性能档")
    verify(got, witness.mix_shards([small]), "性能档")
    ratio = tb / max(tn, 1e-9)
    if ratio < ACCEL:
        fail("吞吐只有只读参照的 %.2f 倍（参照 %.1f ms，当前 %.3f ms）"
             % (ratio, tb * 1e3, tn * 1e3))
    ns = got["shards"] * got["dim"]
    g2 = core.mix_shards([large])
    nb = g2["shards"] * g2["dim"]
    core.mix_shards([small])
    core.mix_shards([large])
    t_small, t_big = per_value_pair(lambda: core.mix_shards([small]),
                                    lambda: core.mix_shards([large]), ns, nb)
    if t_big > (1.0 + DROP) * t_small:
        fail("规模放大 10 倍后每取值耗时从 %.1f ns 涨到 %.1f ns（超过 %.0f%%）"
             % (t_small * 1e9, t_big * 1e9, DROP * 100))

    # 十、稳定性：八线程并发一致，连续高频调用不退化
    docs = []
    for case in ("mix", "wide", "offset"):
        raw, _m = cases.stream(case, 41)
        docs.append((raw, exact(raw), int.from_bytes(raw[0:4], "little")))
    errors = []
    barrier = threading.Barrier(8)

    def work(k):
        try:
            barrier.wait()
            for r in range(2):
                raw, exp, dim = docs[(k + r) % len(docs)]
                verify(core.mix_shards(cases.split(raw, "random", seed=k + 1, k=7, dim=dim)),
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
    for raw, exp, dim in docs:
        verify(core.mix_shards(cases.split(raw, "byte", dim=dim)), exp, "并发后复算")
    hot, _m = cases.stream("mix", 31)
    exp = exact(hot)
    for _ in range(200):
        verify(core.mix_shards([hot]), exp, "高频调用")

    # 十一、工具链
    import bench
    bench.main()
    print("OK gradmix")
    sys.exit(0)


if __name__ == "__main__":
    main()
