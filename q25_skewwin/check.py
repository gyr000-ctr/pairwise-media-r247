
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
MAXW = 256
INF = float("inf")
EXACT_KEYS = ("windows", "values", "degenerate")
FLOAT_KEYS = ("skew_abs_sum", "kurt_abs_sum", "skew_abs_max", "kurt_abs_max")


def fail(msg):
    print("FAIL %s" % msg)
    sys.exit(1)


def head_of(blob):
    if len(blob) < 12:
        raise ValueError(40001)
    w = int.from_bytes(blob[0:4], "little")
    flags = int.from_bytes(blob[4:8], "little")
    res = int.from_bytes(blob[8:12], "little")
    if w == 0:
        raise ValueError(40002)
    if flags or res:
        raise ValueError(40003)
    if w > MAXW:
        raise ValueError(40004)
    return w


def exact(blob):
    """第二条参照：每窗两遍、偏差先按标准差归一化再求幂和（不复用中间量）。"""
    w = head_of(blob)
    step = w * 8
    n = (len(blob) - 12) // step
    sk = []
    ku = []
    degen = 0
    for kwin in range(n):
        off = 12 + kwin * step
        vs = struct.unpack_from("<%dd" % w, blob, off)
        base = vs[0]
        y = [t - base for t in vs]
        mean = math.fsum(y) / w
        d = [t - mean for t in y]
        m2 = math.fsum([t * t for t in d])
        if not (-INF < m2 < INF):
            raise ValueError(40005)
        if m2 <= 0.0:
            degen += 1
            continue
        s = math.sqrt(m2 / w)
        u = [t / s for t in d]
        sk.append(abs(math.fsum([t * t * t for t in u]) / w))
        ku.append(abs(math.fsum([t * t * t * t for t in u]) / w - 3.0))
    return {"windows": n, "values": (n - degen) * w,
            "skew_abs_sum": math.fsum(sk), "kurt_abs_sum": math.fsum(ku),
            "skew_abs_max": max(sk) if sk else 0.0,
            "kurt_abs_max": max(ku) if ku else 0.0,
            "degenerate": degen}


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

    got = core.window_stats(feed())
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


def main():
    # 一、功能：各类分布形态 × 任意切分
    for case in ("single", "flat", "skewed", "heavy", "offset", "scale", "degen"):
        raw, _m = cases.stream(case, 7)
        w = int.from_bytes(raw[0:4], "little") if len(raw) >= 12 else 8
        exp = exact(raw)
        ref = witness.window_stats([raw])
        verify(core.window_stats([raw]), exp, case + "/whole")
        verify(core.window_stats([raw]), ref, case + "/whole")
        for mode, k in (("byte", 0), ("value", 0), ("window", 0),
                        ("random", 2), ("random", 7)):
            parts = cases.split(raw, mode, seed=k, k=k, w=w)
            verify(run(parts), exp, "%s/%s%d" % (case, mode, k))
            if case in ("single", "flat", "degen"):
                verify(run(parts), witness.window_stats(parts), "%s/%s%d" % (case, mode, k))

    # 二、同一实例连续处理多条流、切换后状态复位
    for case in ("flat", "offset", "skewed"):
        raw, _m = cases.stream(case, 13)
        w = int.from_bytes(raw[0:4], "little")
        exp = exact(raw)
        verify(core.window_stats(cases.split(raw, "byte", w=w)), exp, case + "/连续1")
        verify(core.window_stats(cases.split(raw, "window", w=w)), exp, case + "/连续2")

    # 三、任意切分等价：短流枚举全部两个切点
    raw, _m = cases.stream("degen", 19)
    exp = exact(raw)
    n = len(raw)
    for a in range(0, n + 1, 3):
        for b in range(a, n + 1, 5):
            verify(core.window_stats([raw[:a], raw[a:b], raw[b:]]), exp,
                   "切点(%d,%d)" % (a, b))

    # 四、窗口乱序：窗口之间可交换，账目一致
    raw, marks = cases.stream("flat", 23)
    w = int.from_bytes(raw[0:4], "little")
    exp = exact(raw)
    head = raw[:12]
    step = w * 8
    body = raw[12:]
    units = [body[i:i + step] for i in range(0, len(body), step)]
    rnd = random.Random(5)
    for _ in range(6):
        order = list(units)
        rnd.shuffle(order)
        verify(core.window_stats([head] + order), exp, "窗口乱序")
    verify(core.window_stats([head] + units + units), exact(head + body + body), "两轮回放")

    # 五、精度与不变量：偏移、极大尺度、乘 2 的幂
    for case in ("offset", "scale"):
        raw, _m = cases.stream(case, 9)
        w = int.from_bytes(raw[0:4], "little")
        for mode in ("whole", "byte", "random"):
            parts = cases.split(raw, mode, seed=3, k=4, w=w)
            verify(run(parts), exact(raw), "精度/" + case + "/" + mode)
    flat, _m = cases.stream("flat", 17)
    powr, _m2 = cases.stream("pow2", 17)
    a = core.window_stats([flat])
    b = core.window_stats([powr])
    for k in FLOAT_KEYS:
        if abs(b[k] - a[k]) > REL * max(abs(a[k]), 1e-300):
            fail("乘 2 的 120 次幂后 %s 从 %r 变到 %r" % (k, a[k], b[k]))

    # 六、边界与畸形：致命型逐类唯一编号
    good = cases.stream("flat", 5)[0]
    bad = [
        (40001, good[:11]),
        (40002, cases.header(0) + good[12:]),
        (40003, cases.header(8, flags=1) + good[12:]),
        (40003, cases.header(8, reserved=1) + good[12:]),
        (40004, cases.header(257) + good[12:]),
        (40005, cases.header(2) + struct.pack("<2d", 1.0, float("nan"))),
        (40005, cases.header(2) + struct.pack("<2d", 1.0, float("inf"))),
        (40005, cases.header(2) + struct.pack("<2d", float("-inf"), 1.0)),
    ]
    for code, chunk in bad:
        for parts in ([chunk], [chunk[i:i + 1] for i in range(len(chunk))],
                      cases.split(chunk, "random", seed=2, k=3)):
            try:
                core.window_stats(parts)
                fail("畸形窗口流 %d 未报错" % code)
            except ValueError as e:
                if not e.args or e.args[0] != code:
                    fail("畸形窗口流错误码 %r 期望 %d" % (e.args[:1], code))
            except Exception as e:  # noqa: BLE001
                fail("畸形窗口流抛了 %r 期望 ValueError(%d)" % (type(e).__name__, code))
    verify(core.window_stats(cases.split(good, "byte")), exact(good), "坏输入之后复算")

    # 七、跳过型：退化窗口记 0 且取值不计入，尾部不足一个整窗丢弃
    raw, _m = cases.stream("degen", 7)
    got = core.window_stats([raw])
    verify(got, exact(raw), "退化窗口")
    if got["degenerate"] != 6 or got["values"] != (got["windows"] - 6) * 4:
        fail("退化窗口的账目不对: %r" % (got,))
    raw, _m = cases.stream("flat", 8)
    w = int.from_bytes(raw[0:4], "little")
    step = w * 8
    for cut in (1, 3, 7, step - 1, step + 5):
        body = raw[:len(raw) - cut]
        got = core.window_stats([body])
        verify(got, exact(body), "残窗%d" % cut)
        if got["windows"] != (len(body) - 12) // step:
            fail("残窗%d 的完整窗口数不对" % cut)

    # 八、资源：4 KB / 1 MB / 4 MB 三档
    for name, case in (("4KB", "flat"), ("1MB", "mb"), ("4MB", "xl")):
        raw, _m = cases.stream(case, 4)
        blob = raw if name != "4KB" else raw[:4096]
        core.reset_stats()
        got, peak = peak_of(lambda: core.window_stats([blob]))
        st = core.stats()
        if peak > MEM_MAX:
            fail("%s 单次调用新增内存峰值 %d 字节超过 %d" % (name, peak, MEM_MAX))
        if st.get("calls", 0) != 1:
            fail("%s 调用计数不对: %r" % (name, st))
        if got["windows"] < 1:
            fail("%s 窗口数为 0" % name)

    # 九、性能：与只读参照比吞吐，且规模放大 10 倍后每取值耗时涨幅不超过 10%
    small, _m = cases.stream("bulk", 12)
    large, _m2 = cases.stream("ten", 12)
    tb, tn = best_pair(lambda: witness.window_stats([small]),
                       lambda: core.window_stats([small]))
    got = core.window_stats([small])
    verify(got, exact(small), "性能档")
    verify(got, witness.window_stats([small]), "性能档")
    ratio = tb / max(tn, 1e-9)
    if ratio < ACCEL:
        fail("吞吐只有只读参照的 %.2f 倍（参照 %.1f ms，当前 %.3f ms）"
             % (ratio, tb * 1e3, tn * 1e3))
    ns = 256 * 16
    g2 = core.window_stats([large])
    nb = g2["windows"] * 16
    core.window_stats([small])
    core.window_stats([large])
    t_small, t_big = per_value_pair(lambda: core.window_stats([small]),
                                    lambda: core.window_stats([large]), ns, nb)
    if t_big > (1.0 + DROP) * t_small:
        fail("规模放大 10 倍后每取值耗时从 %.1f ns 涨到 %.1f ns（超过 %.0f%%）"
             % (t_small * 1e9, t_big * 1e9, DROP * 100))

    # 十、稳定性：八线程并发一致，连续高频调用不退化
    docs = []
    for case in ("flat", "skewed", "offset"):
        raw, _m = cases.stream(case, 41)
        docs.append((raw, exact(raw), int.from_bytes(raw[0:4], "little")))
    errors = []
    barrier = threading.Barrier(8)

    def work(k):
        try:
            barrier.wait()
            for r in range(2):
                raw, exp, w = docs[(k + r) % len(docs)]
                verify(core.window_stats(cases.split(raw, "random", seed=k + 1, k=7, w=w)),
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
    for raw, exp, w in docs:
        verify(core.window_stats(cases.split(raw, "byte", w=w)), exp, "并发后复算")
    hot, _m = cases.stream("flat", 31)
    exp = exact(hot)
    for _ in range(200):
        verify(core.window_stats([hot]), exp, "高频调用")

    # 十一、工具链
    import bench
    bench.main()
    print("OK skewwin")
    sys.exit(0)


if __name__ == "__main__":
    main()
