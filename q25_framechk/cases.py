
"""记录流构造（按种子生成；验收侧另有未公开的畸形构造）。

记录布局：标记 1 字节 + 长度前缀 + 载荷 + adler32 校验和（4 字节小端）。
  标记 0x01 数据记录：载荷前 8 字节为 f64（小端），其余为内容字节
  标记 0x02 边界记录：载荷为 4 字节段号（u32 小端）
  标记 0x7F 填充记录：载荷任意，只计入记录数
长度前缀：取值的最简变长编码（每字节低 7 位，最高位为续位），最多 3 字节。
校验和覆盖载荷全部字节。

返回 (字节串, 记录起始偏移列表)。
"""
import random
import struct
import zlib

MAXLEN = 65536


def varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def overlong(n, k):
    """把 n 编成 k 字节的非最简编码（k >= 2）。"""
    v = bytearray(varint(n))
    while len(v) < k:
        v[-1] |= 0x80
        v.append(0x00)
    return bytes(v)


def record(tag, payload, adler=None, lenbytes=None):
    a = (zlib.adler32(payload) & 0xFFFFFFFF) if adler is None else (adler & 0xFFFFFFFF)
    head = bytes([tag]) + (varint(len(payload)) if lenbytes is None else bytes(lenbytes))
    return head + bytes(payload) + struct.pack("<I", a)


def data(value, content=b"", **kw):
    return record(0x01, struct.pack("<d", value) + content, **kw)


def boundary(seg, **kw):
    return record(0x02, struct.pack("<I", seg), **kw)


def filler(n, byte=0x5A, **kw):
    return record(0x7F, bytes([byte]) * n, **kw)


def _join(parts):
    out = b"".join(parts)
    marks = []
    at = 0
    for p in parts:
        marks.append(at)
        at += len(p)
    marks.append(at)
    return out, marks


def stream(case="mix", seed=7):
    """返回 (字节串, 记录起始偏移列表)。"""
    rnd = random.Random(seed)
    parts = []
    if case == "empty":
        return b"", [0]
    if case == "single":
        parts.append(data(1.5, b"x"))
    elif case == "tiny":
        parts.append(boundary(1))
        parts.append(data(1.0, b"aa"))
        parts.append(data(-2.5, b""))
        parts.append(data(1e300, b"bbbb"))
    elif case == "mix":
        for s in range(3):
            parts.append(boundary(s))
            for i in range(6):
                e = (i % 5) - 2
                body = bytes([(i * 13 + j) & 0xFF for j in range(1 + i * 3)])
                parts.append(data(rnd.gauss(0.0, 1.0) * (10.0 ** e), body))
    elif case == "numeric":
        for v in (1e16, 1.0, -1e16, 5e-324, -5e-324, 1e150, -1e150, 3.5):
            parts.append(data(v, b"\x00"))
    elif case == "padheavy":
        for s in range(4):
            parts.append(filler(rnd.randrange(0, 700)))
            parts.append(boundary(s))
            parts.append(data(float(s), b"z" * 9))
            parts.append(filler(3))
    elif case == "long":
        for i in range(5):
            parts.append(boundary(i))
            body = bytes([(i * 31 + j) & 0xFF for j in range(4096)])
            parts.append(data(rnd.uniform(-3.0, 3.0), body))
    elif case == "bulk":
        for s in range(4):
            parts.append(boundary(s))
            for i in range(8):
                parts.append(data(0.25 + i, bytes([(i + s) & 0xFF]) * 4088))
    elif case == "huge":
        for s in range(40):
            parts.append(boundary(s))
            for i in range(8):
                parts.append(data(0.25 + i, bytes([(i + s) & 0xFF]) * 4088))
    elif case == "big":
        for s in range(128):
            parts.append(boundary(s))
            for i in range(8):
                parts.append(data(0.25 + i, bytes([(i + s) & 0xFF]) * 4088))
    else:
        raise ValueError(case)
    return _join(parts)


def split(data, mode="whole", seed=7, k=2):
    """把字节串切成片段列表（whole / byte / pairs / random）。"""
    n = len(data)
    if mode == "whole":
        return [data]
    if mode == "byte":
        return [data[i:i + 1] for i in range(n)] or [b""]
    if mode == "pairs":
        return [data[i:i + 2] for i in range(0, n, 2)] or [b""]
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
