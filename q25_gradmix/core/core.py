"""梯度分片加权合并（现象：逐维加权和与整批重算对不上，偏移越大差得越远）。

分片流布局见 cases.py 的模块说明。同一实例可连续处理多条流，流间不残留状态；
同一批分片按任意顺序重放、按任意粒度切块，账目必须一致。

mix_shards(chunks) 返回 {"shards", "used", "dim", "weight_sum", "mix_abs_sum",
"mix_sq_sum", "mix_abs_max", "weight_digest", "skipped"}：完整读到的分片数、计入
账目的分片数、维数、计入分片权重之和、逐维加权和绝对值之和、逐维加权和平方和、
逐维加权和绝对值的最大值、计入分片权重位模式的异或、被跳过的分片数。
逐维加权和 = 全部计入分片的 (权重 × 该维取值) 之和，按维下标对齐。

错误码（唯一编号）：40001 头部不足 16 字节、40002 维数或片数为零、40003 flags 或
保留字段非零、40004 维数超过 64 或片数超过 65536、40005 分片权重非有限或逐维加权和
出现非有限值 —— 致命型，终止当前调用。40006 分片权重恰为零 —— 跳过型：该分片不计入
账目、其取值不再校验，流继续；40007 尾部不足一整片 —— 跳过型：残片丢弃、按已完整
分片计入，不报错。零权判定先于取值有限性判定。

实现要点（仅标准库）：
- 单遍消费 chunks 迭代器，绝不 join 整条流；跨块记录只在 <= 一个分片
  （<= 8*(64+1)=520 字节）的小缓冲内重组，热点路径直接在调用方给出的字节块上
  用 struct 解包，工作区只有两个长度 dim 的 double 数组（<= 1024 字节）。
- 逐维 Kahan 补偿求和，1e15 偏移下被浮点舍入吞掉的低位仍由补偿项带回，
  与 math.fsum / Fraction 只读参照保持 1e-12 以内一致。
- 所有状态都是 mix_shards 调用内的局部对象，多次调用 / 多线程并发互不残留。
"""

import math
import struct
from array import array

_STATS = {"calls": 0, "alloc": 0}

MAX_DIM = 64
MAX_SHARDS = 65536
HEADER_SIZE = 16
MASK64 = (1 << 64) - 1

ERR_HEADER_SHORT = 40001
ERR_ZERO_DIM_OR_SHARDS = 40002
ERR_FLAGS_RESERVED = 40003
ERR_LIMIT = 40004
ERR_NONFINITE = 40005
# 40006 零权分片 / 40007 尾部残片为跳过型，不抛错，仅在账目或流推进中处理。

_Q = struct.Struct("<Q")

# 预编译各维的整记录解包格式（权重 + dim 个取值，共 dim+1 个 f64）。
# 在模块导入期建好，避免 tracemalloc 统计的调用峰值里出现 Struct 编译分配，
# 同时让并发线程共享只读对象。
_RECORD_STRUCTS = {
    d: struct.Struct("<%dd" % (d + 1)) for d in range(1, MAX_DIM + 1)
}


def reset_stats():
    _STATS["calls"] = 0
    _STATS["alloc"] = 0


def stats():
    """返回本模块计数器：调用次数、工作区新增分配次数。"""
    return dict(_STATS)


class _Reader:
    """按任意切块推进的字节读取器。

    热点路径（一条完整记录落在当前块内）直接暴露 (cur, pos) 供调用方零拷贝
    解包；只有记录跨越块边界时才用 read_exact 在小块内重组，重组长度至多
    一个记录（<= 520 字节）。
    """

    __slots__ = ("it", "cur", "pos")

    def __init__(self, chunks):
        self.it = iter(chunks)
        self.cur = b""
        self.pos = 0

    def remaining(self):
        return len(self.cur) - self.pos

    def read_exact(self, n):
        """从当前位置取至多 n 字节并推进；流结束时返回不足 n 的 bytes。"""
        out = bytearray()
        while len(out) < n:
            cur = self.cur
            pos = self.pos
            if pos < len(cur):
                avail = len(cur) - pos
                take = n - len(out)
                if take > avail:
                    take = avail
                out += cur[pos:pos + take]
                self.pos = pos + take
            else:
                try:
                    chunk = next(self.it)
                except StopIteration:
                    break
                if chunk:  # 空片段直接跳过
                    self.cur = chunk
                    self.pos = 0
        return bytes(out)


def mix_shards(chunks):
    """chunks: 可迭代的字节片段（任意切分，每片可为空）。

    返回见模块说明；错误码见模块说明。
    """
    _STATS["calls"] += 1

    reader = _Reader(chunks)

    # ---- 16 字节头（可能跨任意多个片段）----
    header = reader.read_exact(HEADER_SIZE)
    if len(header) < HEADER_SIZE:
        raise ValueError(ERR_HEADER_SHORT)

    dim = int.from_bytes(header[0:4], "little")
    shards = int.from_bytes(header[4:8], "little")
    flags = int.from_bytes(header[8:12], "little")
    reserved = int.from_bytes(header[12:16], "little")

    # 校验顺序与只读参照 / check.head_of 完全一致。
    if dim == 0 or shards == 0:
        raise ValueError(ERR_ZERO_DIM_OR_SHARDS)
    if flags != 0 or reserved != 0:
        raise ValueError(ERR_FLAGS_RESERVED)
    if dim > MAX_DIM or shards > MAX_SHARDS:
        raise ValueError(ERR_LIMIT)

    record_size = 8 * (dim + 1)
    record_struct = _RECORD_STRUCTS[dim]
    unpack_record = record_struct.unpack_from
    unpack_bits = _Q.unpack_from

    # 逐维 Kahan 累加器：紧凑 double 数组，整组工作区 <= 2*8*64 字节。
    sums = array("d", [0.0]) * dim
    compensation = array("d", [0.0]) * dim
    _STATS["alloc"] += 2

    weight_sum = 0.0
    weight_comp = 0.0
    weight_digest = 0

    complete = 0   # 已完整读到（并按头中片数封顶）的分片数
    used = 0       # 计入账目的分片数（权重非零）
    skipped = 0    # 权重恰为零而跳过的分片数

    inf = math.inf
    neg_inf = -math.inf

    while complete < shards:
        # 取一条记录的可直接寻址位置：完整落在当前块内则零拷贝；
        # 否则跨块重组（尾部不足一整片时 read_exact 返回短字节，即 40007）。
        if reader.remaining() >= record_size:
            data = reader.cur
            offset = reader.pos
            reader.pos = offset + record_size
        else:
            record = reader.read_exact(record_size)
            if len(record) < record_size:
                break  # 尾部残片：丢弃，按已完整分片入账，流正常结束
            data = record
            offset = 0

        fields = unpack_record(data, offset)
        weight = fields[0]

        # 权重有限性先判（NaN / +inf / -inf -> 40005）。
        if weight != weight or weight == inf or weight == neg_inf:
            raise ValueError(ERR_NONFINITE)

        # 零权分片（含 -0.0）：不计账目、位模式不入异或、取值不再校验。
        if weight == 0.0:
            skipped += 1
            complete += 1
            continue

        used += 1
        weight_digest ^= unpack_bits(data, offset)[0]

        # 权重和的 Kahan 补偿；极端溢出时退化为普通累加，得到 inf 与参照一致。
        y = weight - weight_comp
        total_weight = weight_sum + y
        if math.isfinite(total_weight):
            weight_comp = (total_weight - weight_sum) - y
            weight_sum = total_weight
        else:
            weight_sum += weight
            weight_comp = 0.0

        # 逐维加权和：Kahan 补偿，保留 1e15 偏移量级下的低位修正。
        for j in range(dim):
            product = weight * fields[j + 1]
            sj = sums[j]
            cj = compensation[j]
            y = product - cj
            t = sj + y
            compensation[j] = (t - sj) - y
            sums[j] = t

        complete += 1

    # 加权和非有限 -> 40005（含取值为 inf/NaN 经乘法传播的情形）。
    for j in range(dim):
        m = sums[j]
        if m != m or m == inf or m == neg_inf:
            raise ValueError(ERR_NONFINITE)

    mix_abs_sum = math.fsum(abs(sums[j]) for j in range(dim))
    mix_sq_sum = math.fsum(sums[j] * sums[j] for j in range(dim))

    mix_abs_max = 0.0
    for j in range(dim):
        m = sums[j]
        absolute = -m if m < 0.0 else m
        if absolute > mix_abs_max:
            mix_abs_max = absolute

    return {
        "shards": complete,
        "used": used,
        "dim": dim,
        "weight_sum": weight_sum,
        "mix_abs_sum": mix_abs_sum,
        "mix_sq_sum": mix_sq_sum,
        "mix_abs_max": mix_abs_max,
        "weight_digest": weight_digest & MASK64,
        "skipped": skipped,
    }
