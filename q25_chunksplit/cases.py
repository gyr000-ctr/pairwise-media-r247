
"""带边界表的取值流构造（按种子生成；验收侧另有未公开的病态构造）。

流布局：16 字节头（块数 u32、取值总数 u32、flags u32 必须为 0、保留 u32 必须为 0），
随后 块数 个块起点 u32（首项必须为 0、非递减、末项不得大于取值总数），
再随后 取值总数 个 f64（小端）。第 i 块覆盖取值下标 [起点(i), 起点(i+1))，
最后一块覆盖到取值总数。流可以被任意切块。

返回 (字节串, 块起点表)。
"""
import random
import struct

MAXBLOCKS = 256


def header(blocks, n, flags=0, reserved=0):
    return struct.pack("<IIII", blocks, n, flags, reserved)


def table(starts):
    return b"".join(struct.pack("<I", s) for s in starts)


def stream(case="even", seed=7):
    """返回 (字节串, 块起点表)。"""
    rnd = random.Random(seed)
    if case == "single":
        vals = [1.5, -2.25, 3.0, 1e-3]
        return header(1, len(vals)) + table([0]) + struct.pack("<4d", *vals), [0]
    if case == "even":
        n, blocks = 64, 8
        vals = [rnd.gauss(0.0, 2.0) for _ in range(n)]
        starts = [i * (n // blocks) for i in range(blocks)]
        return header(blocks, n) + table(starts) + struct.pack("<%dd" % n, *vals), starts
    if case == "uneven":
        n, blocks = 53, 7
        vals = [rnd.gauss(0.0, 1.0) * 10.0 ** ((i % 5) - 2) for i in range(n)]
        starts = [0, 3, 4, 17, 18, 40, 49]
        return header(blocks, n) + table(starts) + struct.pack("<%dd" % n, *vals), starts
    if case == "blanks":
        n, blocks = 40, 9
        vals = [rnd.gauss(0.0, 1.0) for _ in range(n)]
        starts = [0, 5, 5, 12, 12, 12, 30, 40, 40]
        return header(blocks, n) + table(starts) + struct.pack("<%dd" % n, *vals), starts
    if case == "offset":
        n, blocks = 96, 12
        vals = [1e15 + (i * 3 - 140) * 0.125 for i in range(n)]
        starts = [i * 8 for i in range(blocks)]
        return header(blocks, n) + table(starts) + struct.pack("<%dd" % n, *vals), starts
    if case == "cancel":
        n, blocks = 64, 8
        vals = [(1e15 if i % 2 else -1e15) + i * 0.5 for i in range(n)]
        starts = [i * 8 for i in range(blocks)]
        return header(blocks, n) + table(starts) + struct.pack("<%dd" % n, *vals), starts
    if case == "scale":
        n, blocks = 48, 6
        vals = [rnd.gauss(0.0, 1.0) * 1e150 for _ in range(n)]
        starts = [i * 8 for i in range(blocks)]
        return header(blocks, n) + table(starts) + struct.pack("<%dd" % n, *vals), starts
    if case == "subn":
        n, blocks = 32, 4
        vals = [5e-324 * (1 + (i % 9)) for i in range(n)]
        starts = [i * 8 for i in range(blocks)]
        return header(blocks, n) + table(starts) + struct.pack("<%dd" % n, *vals), starts
    if case == "small":
        return _repeat(8, 500, 20, 10)
    if case == "bulk":
        return _repeat(64, 4096, 64, 11)
    if case == "ten":
        return _repeat(64, 40960, 64, 12)
    if case == "mb":
        return _repeat(128, 131072, 64, 13)
    if case == "xl":
        return _repeat(128, 524288, 64, 14)
    raise ValueError(case)


def _repeat(blocks, n, unit, seed):
    """用 unit 个取值的重复图案拼大流量档。"""
    rnd = random.Random(seed)
    win = [rnd.gauss(0.0, 1.0) * (1.0 + (i % 4)) for i in range(unit)]
    body = struct.pack("<%dd" % unit, *win) * (n // unit)
    starts = [i * (n // blocks) for i in range(blocks)]
    return header(blocks, n) + table(starts) + body, starts


def split(data, mode="whole", seed=7, k=2, table_end=32):
    """把字节串切成片段列表（whole / byte / value / block / random）。"""
    n = len(data)
    if mode == "whole":
        return [data]
    if mode == "byte":
        return [data[i:i + 1] for i in range(n)] or [b""]
    if mode == "value":
        return [data[i:i + 8] for i in range(0, n, 8)] or [b""]
    if mode == "block":
        head = data[:table_end]
        rest = data[table_end:]
        return [head] + [rest[i:i + 64] for i in range(0, len(rest), 64)]
    if mode == "random":
        rnd = random.Random(seed)
        cuts = sorted(rnd.sample(range(1, n), min(k, max(n - 1, 0)))) if n > 1 else []
        out = []
        prev = 0
        for c in cuts:
            out.append(data[prev:c])
            prev = c
        out.append(data[prev:])
        return out
    raise ValueError(mode)
