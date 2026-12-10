
"""窗口取值流构造（按种子生成；验收侧另有未公开的病态构造）。

流布局：12 字节头（窗口长度 u32、flags u32 必须为 0、保留 u32 必须为 0），
随后取值 f64（小端）。流可以被任意切块，窗口边界与取值边界都可能落在块中间。

返回 (字节串, 窗口起始偏移列表)。
"""
import math
import random
import struct

MAXW = 256

_SPEC = {
    "flat": (8, 12, 0.0, 1.0, "log"),
    "skewed": (16, 10, 0.0, 1.0, "log"),
    "heavy": (8, 14, 0.0, 1.0, "pareto"),
    "offset": (8, 12, 1e12, 1.0, "log"),
    "scale": (8, 12, 0.0, 1e150, "log"),
    "pow2": (8, 12, 0.0, 1.0, "pow2"),
    "degen": (4, 12, 0.0, 1.0, "degen"),
    "bulk": (16, 256, 0.0, 1.0, "log"),
    "ten": (16, 2560, 0.0, 1.0, "log"),
}


def header(w, flags=0, reserved=0):
    return struct.pack("<III", w, flags, reserved)


def _fixed(w, n, seed=5):
    """重复同一个窗口（用于大流量档，避开逐值生成的开销）。"""
    rnd = random.Random(seed)
    win = [math.exp(rnd.gauss(0.0, 1.0)) for _ in range(w)]
    body = struct.pack("<%dd" % w, *win) * n
    return header(w) + body


def stream(case="flat", seed=7):
    """返回 (字节串, 窗口起始偏移列表)。"""
    rnd = random.Random(seed)
    if case == "empty":
        return header(8), [0]
    if case == "single":
        return header(1) + struct.pack("<d", 2.5), [0]
    if case == "mb":
        return _fixed(16, 8192), [0]
    if case == "xl":
        return _fixed(16, 32768), [0]
    w, n, base, unit, kind = _SPEC[case]
    parts = [header(w)]
    marks = []
    at = 0
    for i in range(n):
        win = []
        for j in range(w):
            if kind == "degen":
                v = base + (3.0 if i % 4 else 0.0)
                if i % 2:
                    v += j * 0.5
            else:
                u = rnd.random()
                if kind == "pareto":
                    z = 1.0 / (1.0 - u)
                else:
                    z = math.exp(rnd.gauss(0.0, 1.0))
                v = base + z * unit
            if kind == "pow2":
                v = v * 1.329227995784916e36
            win.append(v)
        if i == n - 1 and kind in ("log", "pareto", "pow2"):
            b = base
            st = 1000.0 * unit if kind != "pow2" else 1000.0 * unit * 1.329227995784916e36
            win = [b] * (w - 1) + [b + st]
        b = struct.pack("<%dd" % w, *win)
        marks.append(at)
        at += len(b)
        parts.append(b)
    return b"".join(parts), marks


def split(data, mode="whole", seed=7, k=2, w=8):
    """把字节串切成片段列表（whole / byte / value / window / random）。"""
    n = len(data)
    if mode == "whole":
        return [data]
    if mode == "byte":
        return [data[i:i + 1] for i in range(n)] or [b""]
    if mode == "value":
        return [data[i:i + 8] for i in range(0, n, 8)] or [b""]
    if mode == "window":
        step = 8 * w
        head = data[:12]
        rest = data[12:]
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
