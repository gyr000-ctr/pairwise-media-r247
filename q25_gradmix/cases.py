
"""梯度分片流构造（按种子生成；验收侧另有未公开的病态构造）。

分片流布局：16 字节头（维数 u32、片数 u32、flags u32 必须为 0、保留 u32 必须为 0），
随后 片数 个分片，每个分片 = 权重 f64 + 维数 个梯度值 f64（均为小端），
即每个分片 (1 + 维数) × 8 字节。流可以被任意切块，分片边界与取值边界都可能落在
块中间。

返回 (字节串, 分片起始偏移列表)。
"""
import random
import struct

MAXDIM = 64
MAXSHARDS = 65536


def header(dim, shards, flags=0, reserved=0):
    return struct.pack("<IIII", dim, shards, flags, reserved)


def shard(weight, row):
    return struct.pack("<%dd" % (len(row) + 1), weight, *row)


def _pack(dim, shards, weights, rows):
    out = [header(dim, shards)]
    marks = []
    at = 0
    for i in range(shards):
        b = shard(weights[i], rows[i])
        marks.append(at)
        at += len(b)
        out.append(b)
    return b"".join(out), marks


def stream(case="mix", seed=7):
    """返回 (字节串, 分片起始偏移列表)；偏移相对头部之后的主体。"""
    rnd = random.Random(seed)
    if case == "single":
        return _pack(1, 1, [1.0], [[rnd.gauss(0.0, 1.0)]])
    if case == "mix":
        dim, shards = 5, 12
        ws = [rnd.uniform(-2.0, 2.0) for _ in range(shards)]
        rows = [[rnd.gauss(0.0, 1.0) * 10.0 ** (((i + j) % 5) - 2)
                 for j in range(dim)] for i in range(shards)]
        return _pack(dim, shards, ws, rows)
    if case == "wide":
        dim, shards = 64, 24
        ws = [rnd.uniform(0.25, 1.75) for _ in range(shards)]
        rows = [[rnd.gauss(0.0, 1.0) for _ in range(dim)] for _ in range(shards)]
        return _pack(dim, shards, ws, rows)
    if case == "offset":
        dim, shards = 4, 64
        ws = [1.0 + (i % 3) * 0.5 for i in range(shards)]
        rows = [[1e15 + (i * 7 + j) * 0.125 for j in range(dim)] for i in range(shards)]
        return _pack(dim, shards, ws, rows)
    if case == "scale":
        dim, shards = 4, 48
        ws = [1e-3 * (1 + (i % 5)) for i in range(shards)]
        rows = [[rnd.gauss(0.0, 1.0) * 1e150 for _ in range(dim)] for _ in range(shards)]
        return _pack(dim, shards, ws, rows)
    if case == "zero":
        dim, shards = 3, 10
        ws = [0.0 if i % 3 == 1 else 0.5 + i for i in range(shards)]
        rows = [[rnd.gauss(0.0, 2.0) for _ in range(dim)] for _ in range(shards)]
        return _pack(dim, shards, ws, rows)
    if case == "cancel":
        dim, shards = 3, 16
        ws = [(-1.0) ** i * (1e9 + i) for i in range(shards)]
        rows = [[0.5 + i * 1e-3 + j * 1e-6 for j in range(dim)] for i in range(shards)]
        return _pack(dim, shards, ws, rows)
    if case == "subn":
        dim, shards = 8, 32
        ws = [5e-324 * (1 + (i % 7)) for i in range(shards)]
        rows = [[5e-324 * (1 + (i * 3 + j) % 11) for j in range(dim)]
                for i in range(shards)]
        return _pack(dim, shards, ws, rows)
    if case == "bulk":
        dim, shards = 32, 128
        ws = [rnd.uniform(0.5, 1.5) for _ in range(shards)]
        rows = [[rnd.gauss(0.0, 1.0) for _ in range(dim)] for _ in range(shards)]
        return _pack(dim, shards, ws, rows)
    if case == "ten":
        dim, shards = 32, 1280
        ws = [rnd.uniform(0.5, 1.5) for _ in range(shards)]
        rows = [[rnd.gauss(0.0, 1.0) for _ in range(dim)] for _ in range(shards)]
        return _pack(dim, shards, ws, rows)
    if case == "mb":
        dim, shards = 64, 2048
        ws = [rnd.uniform(0.5, 1.5) for _ in range(shards)]
        rows = [[rnd.gauss(0.0, 1.0) for _ in range(dim)] for _ in range(shards)]
        return _pack(dim, shards, ws, rows)
    if case == "xl":
        dim, shards = 64, 8192
        ws = [rnd.uniform(0.5, 1.5) for _ in range(shards)]
        rows = [[rnd.gauss(0.0, 1.0) for _ in range(dim)] for _ in range(shards)]
        return _pack(dim, shards, ws, rows)
    raise ValueError(case)


def split(data, mode="whole", seed=7, k=2, dim=8):
    """把字节串切成片段列表（whole / byte / value / shard / random）。"""
    n = len(data)
    if mode == "whole":
        return [data]
    if mode == "byte":
        return [data[i:i + 1] for i in range(n)] or [b""]
    if mode == "value":
        return [data[i:i + 8] for i in range(0, n, 8)] or [b""]
    if mode == "shard":
        step = 8 * (dim + 1)
        head = data[:16]
        rest = data[16:]
        return [head] + [rest[i:i + step] for i in range(0, len(rest), step)]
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
