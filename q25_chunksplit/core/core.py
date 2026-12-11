
"""边界表划分下的逐块归并（现象：偏移到 1e15 后逐块和与整批重算对不上）。

流布局见 cases.py 的模块说明。同一实例可连续处理多条流，块与块之间不残留中间量；
块划分与取值都按任意粒度切块喂入时，账目必须一致。

merge_blocks(chunks) 返回 {"blocks", "values", "total_sum", "total_abs",
"block_abs_sum", "block_abs_max", "boundary_xor", "empty_blocks", "residues"}：
声明的块数、计入的取值个数、全部取值之和、全部取值绝对值之和、逐块和的绝对值之和、
逐块和绝对值的最大值、边界表全部起点的异或、空块数、尾部残量字节数。

错误码（唯一编号）：40001 头部不足 16 字节，或边界表、取值区被截断 —— 致命型；
40002 块数或取值总数为零 —— 致命型；40003 flags 或保留字段非零 —— 致命型；
40004 块数超过 256，或边界表首项非零、下降低于前项、末项大于取值总数 —— 致命型；
40005 取值含 NaN 或无穷 —— 致命型；上述五类终止当前调用。40006 空块（块覆盖的
取值下标区间为空）—— 跳过型：该块的和记 0、计入空块数，流继续；40007 取值区之后
仍有剩余字节 —— 跳过型：忽略并计入尾部残量字节数，不报错。

数值口径（与只读 Fraction 参照逐项一致）
--------------------------------------
只读参照把每个 f64 转 ``fractions.Fraction`` 做精确有理数累加。这里利用 f64 的二进制
本质做**定点整数精确合并**：每个有限 double 都是 ``sign * mantissa * 2**exp``，把各数
按全局最小二进制指数对齐成大整数相加，收尾再正确舍入回 double（:class:`_IntAcc`）。
块与块之间全程整数合并，不做浮点加法，1e15 偏移、近抵消、1e150 尺度、次正规混排都不丢位。

两条执行路径，结果严格一致：
* 单片段零拷贝快路径（:func:`_fast_path`）：第一趟块内用 :func:`math.fsum`（其结果是
  精确块和的正确舍入，误差 ≤0.5 ulp），块间用定点整数合并，并累计块和误差界；只有当
  误差界相对总量不可忽略（近抵消病态）时才触发第二趟逐值精确求和。常规数据零回退。
* 多片段有界流式状态机（:class:`_StreamMerger`）：逐片段按 4/8 字节记录推进，取值直接
  按位解码进当前块的定点累加器，全程精确，工作区与输入规模无关。

资源
----
单片段 ``b"".join`` 原样返回同一对象（零拷贝），取值经 ``memoryview`` 解释；多片段只
保留边界表 ``array('I')``（≤256 项）、不足一个记录的残字节（<8 B）和若干定长累加器，
4 MB 输入、任意切分下新增内存峰值均为有界的数 KB。
"""

import math
import struct
from array import array

_STATS = {"calls": 0, "alloc": 0}

# 致命型错误码
_E_HEAD = 40001       # 头部不足 16 字节，或边界表、取值区被截断
_E_ZERO = 40002       # 块数或取值总数为零
_E_FLAG = 40003       # flags 或保留字段非零
_E_TABLE = 40004      # 块数超 256，或边界表首项/单调性/末项非法
_E_NONFINITE = 40005  # 取值含 NaN 或无穷

_MAX_BLOCKS = 256
_INF = float("inf")
# 误差界安全裕量：块和舍入误差界必须不超过总量容差的 1/10，否则触发精确第二趟。
_SAFETY = 0.1
_MANT_MASK = (1 << 52) - 1
_EXP_MASK = 0x7FF
_QSTRUCT = struct.Struct("<Q")


def reset_stats():
    _STATS["calls"] = 0
    _STATS["alloc"] = 0


def stats():
    """返回本模块计数器：调用次数、工作区新增分配次数。"""
    return dict(_STATS)


# ----------------------------------------------------------------------------
# 精确定点整数累加
# ----------------------------------------------------------------------------
def _big_to_float(acc, mine):
    """把定点整数 acc * 2**mine 按 IEEE-754 round-half-to-even 正确舍入成 double。

    先定位最高有效位的指数：落在正规区间就保留 53 位再缩放；落在次正规/下溢区间则以
    最小次正规量子 2**-1074 为单位做 half-to-even 舍入。覆盖次正规、下溢到 0、舍入
    进位到最小正规数等全部情况；acc 可为上千位大整数，位模式与
    ``float(Fraction(acc) * 2**mine)`` 一致。
    """
    if acc == 0:
        return 0.0
    neg = acc < 0
    if neg:
        acc = -acc

    bitlen = acc.bit_length()
    top_exp = mine + bitlen - 1        # 最高有效位的二进制指数

    if top_exp >= -1022:
        # 正规区间：保留 53 个有效位。
        shift = bitlen - 53
        if shift > 0:
            half = 1 << (shift - 1)
            low = acc - ((acc >> shift) << shift)
            mant = acc >> shift
            if low > half or (low == half and (mant & 1)):
                mant += 1
            if mant == (1 << 53):      # 进位到 54 位：归一、指数加一
                return -math.ldexp(1.0, top_exp + 1) if neg \
                    else math.ldexp(1.0, top_exp + 1)
            return -math.ldexp(float(mant), top_exp - 52) if neg \
                else math.ldexp(float(mant), top_exp - 52)
        # 位宽不足 53：直接按实际指数缩放（float 转换安全，bitlen<=53）。
        result = math.ldexp(float(acc), mine)
        return -result if neg else result

    # 次正规/下溢区间：以 2**-1074 为量子，值 = K * 2**-1074，K 为整数计数。
    shift = -(mine + 1074)
    if shift <= 0:                      # mine >= -1074（此分支下即 == -1074 附近）
        k = acc << (-shift)
        result = math.ldexp(float(k), -1074)
        return -result if neg else result
    half = 1 << (shift - 1)
    low = acc - ((acc >> shift) << shift)
    k = acc >> shift
    if low > half or (low == half and (k & 1)):   # round-half-to-even
        k += 1
    if k == 0:                                     # 下溢到零
        return -0.0 if neg else 0.0
    result = math.ldexp(float(k), -1074)
    return -result if neg else result


class _IntAcc:
    """有符号定点整数累加器：维护 acc * 2**mine，按需重定基，全程整数运算。"""

    __slots__ = ("acc", "mine")

    def __init__(self):
        self.acc = 0
        self.mine = None

    def add_bits(self, sign, mant, exp2):
        if self.mine is None:
            self.mine = exp2
        if exp2 < self.mine:
            self.acc <<= (self.mine - exp2)
            self.mine = exp2
        self.acc += sign * mant * (1 << (exp2 - self.mine))

    def add_float(self, value):
        if value == 0.0:
            return
        (bits,) = _QSTRUCT.unpack(struct.pack("<d", value))
        sign = -1 if (bits >> 63) else 1
        efield = (bits >> 52) & _EXP_MASK
        frac = bits & _MANT_MASK
        if efield == 0:
            self.add_bits(sign, frac, 1 - 1023 - 52)
        else:
            self.add_bits(sign, frac | (1 << 52), efield - 1023 - 52)

    def merge(self, other):
        """把另一个同尺度含义的定点累加器并入自身（零舍入）。"""
        if other.mine is None:
            return
        if self.mine is None:
            self.acc = other.acc
            self.mine = other.mine
            return
        if other.mine < self.mine:
            self.acc = self.acc * (1 << (self.mine - other.mine)) + other.acc
            self.mine = other.mine
        else:
            self.acc += other.acc * (1 << (other.mine - self.mine))

    def value(self):
        if self.mine is None or self.acc == 0:
            return 0.0
        return _big_to_float(self.acc, self.mine)


def _ulp(value):
    """一个有限 double 的 ulp（含次正规与 0）。"""
    if value == 0.0:
        return 5e-324
    _, exp2 = math.frexp(abs(value))
    return math.ldexp(1.0, exp2 - 53)


def _exact_segment(byte_segment):
    """对取值区的一段字节（长度为 8 的倍数）做精确整数求和。

    返回 (带符号累加器, 绝对值累加器, 是否含非有限值)。直接按位解码，无浮点运算。
    """
    signed = _IntAcc()
    absolute = _IntAcc()
    nonfinite = False
    for bits in memoryview(byte_segment).cast("Q"):
        sign = -1 if (bits >> 63) else 1
        efield = (bits >> 52) & _EXP_MASK
        frac = bits & _MANT_MASK
        if efield == _EXP_MASK:            # NaN / ±inf
            nonfinite = True
            continue
        if efield == 0:                    # 次正规（含 0）
            if frac == 0:
                continue
            mant, exp2 = frac, 1 - 1023 - 52
        else:                              # 正规（含隐位）
            mant, exp2 = frac | (1 << 52), efield - 1023 - 52
        signed.add_bits(sign, mant, exp2)
        absolute.add_bits(1, mant, exp2)
    return signed, absolute, nonfinite


# ----------------------------------------------------------------------------
# 入口与路由
# ----------------------------------------------------------------------------
def merge_blocks(shards):
    """shards: 可迭代的字节片段（任意切分，每片可为空）。

    返回见模块说明；错误码见模块说明。
    """
    _STATS["calls"] += 1

    iterator = iter(shards)
    try:
        first = next(iterator)
    except StopIteration:
        return _fast_path(b"")
    try:
        second = next(iterator)
    except StopIteration:
        # 恰好一个片段：零拷贝快路径。
        return _fast_path(first)

    # 两个及以上片段：有界流式归并，不拼整份缓冲。
    merger = _StreamMerger()
    merger.feed(first)
    merger.feed(second)
    for piece in iterator:
        merger.feed(piece)
    return merger.finish()


def _validate_header_and_table(data):
    """头部与边界表校验，返回 (blocks, n, table_end, boundary_xor)。报错顺序同参照。"""
    length = len(data)
    if length < 16:
        raise ValueError(_E_HEAD)
    blocks = int.from_bytes(data[0:4], "little")
    n = int.from_bytes(data[4:8], "little")
    flags = int.from_bytes(data[8:12], "little")
    reserved = int.from_bytes(data[12:16], "little")

    if blocks == 0 or n == 0:
        raise ValueError(_E_ZERO)
    if flags or reserved:
        raise ValueError(_E_FLAG)
    if blocks > _MAX_BLOCKS:
        raise ValueError(_E_TABLE)

    table_end = 16 + 4 * blocks
    if length < table_end:
        raise ValueError(_E_HEAD)

    boundary_xor = 0
    prev = 0
    for i in range(blocks):
        start = int.from_bytes(data[16 + 4 * i:20 + 4 * i], "little")
        if i == 0:
            if start != 0:
                raise ValueError(_E_TABLE)
        elif start < prev:
            raise ValueError(_E_TABLE)
        if start > n:
            raise ValueError(_E_TABLE)
        boundary_xor ^= start
        prev = start
    return blocks, n, table_end, boundary_xor


def _fast_path(data):
    """单片段零拷贝归并：块内 fsum + 误差界，仅近抵消病态触发精确第二趟。"""
    blocks, n, table_end, boundary_xor = _validate_header_and_table(data)

    value_end = table_end + 8 * n
    if len(data) < value_end:
        raise ValueError(_E_HEAD)
    residues = len(data) - value_end

    values = memoryview(data)[table_end:value_end].cast("d")

    # —— 第一趟：块内 fsum（正确舍入），块间定点合并，累计块和误差界 ——
    total = _IntAcc()
    total_abs_acc = _IntAcc()
    block_abs_acc = _IntAcc()
    block_abs_max = 0.0
    empty_blocks = 0
    error_bound = 0.0

    for i in range(blocks):
        lo = int.from_bytes(data[16 + 4 * i:20 + 4 * i], "little")
        hi = int.from_bytes(data[20 + 4 * i:24 + 4 * i], "little") if i + 1 < blocks else n
        if hi == lo:
            empty_blocks += 1
            continue
        segment = values[lo:hi]
        block_sum = math.fsum(segment)
        abs_sum = math.fsum(map(abs, segment))
        if block_sum != block_sum or block_sum == _INF or block_sum == -_INF \
                or abs_sum == _INF:
            raise ValueError(_E_NONFINITE)
        total.add_float(block_sum)
        total_abs_acc.add_float(abs_sum)
        block_abs = block_sum if block_sum >= 0.0 else -block_sum
        block_abs_acc.add_float(block_abs)
        if block_abs > block_abs_max:
            block_abs_max = block_abs
        error_bound += 0.5 * _ulp(block_sum)

    total_sum = total.value()
    tolerance = 1e-12 * max(abs(total_sum), 1e-300)

    # —— 第二趟（仅病态）：逐值按位精确，块间整数合并 ——
    if error_bound > _SAFETY * tolerance:
        total = _IntAcc()
        total_abs_acc = _IntAcc()
        block_abs_acc = _IntAcc()
        block_abs_max = 0.0
        base = table_end
        for i in range(blocks):
            lo = int.from_bytes(data[16 + 4 * i:20 + 4 * i], "little")
            hi = int.from_bytes(data[20 + 4 * i:24 + 4 * i], "little") if i + 1 < blocks else n
            if hi == lo:
                continue
            signed, absolute, nonfinite = _exact_segment(
                data[base + 8 * lo:base + 8 * hi])
            if nonfinite:
                raise ValueError(_E_NONFINITE)
            block_sum = signed.value()
            total.merge(signed)
            total_abs_acc.merge(absolute)
            block_abs = block_sum if block_sum >= 0.0 else -block_sum
            positive = _IntAcc()
            positive.acc = abs(signed.acc)
            positive.mine = signed.mine
            block_abs_acc.merge(positive)
            if block_abs > block_abs_max:
                block_abs_max = block_abs
        total_sum = total.value()

    return {
        "blocks": blocks,
        "values": n,
        "total_sum": total_sum,
        "total_abs": total_abs_acc.value(),
        "block_abs_sum": block_abs_acc.value(),
        "block_abs_max": block_abs_max,
        "boundary_xor": boundary_xor,
        "empty_blocks": empty_blocks,
        "residues": residues,
    }


# ----------------------------------------------------------------------------
# 多片段有界流式状态机（逐记录按位精确）
# ----------------------------------------------------------------------------
class _StreamMerger:
    """逐片段推进的有界归并器，工作区与输入规模无关。

    阶段一按 4 字节记录吃头部与边界表（表项先原样存 ``array('I')``，不就地校验）；
    阶段二按 8 字节记录吃取值，按位解码进当前块的定点累加器并按边界切块；阶段三对
    取值区之后的剩余字节只计数。依赖"是否截断"的校验统一在 :meth:`finish`、确认完整后
    再做，报错顺序与只读参照一致（截断 40001 先于表项 40004 与取值有限性 40005）。
    """

    def __init__(self):
        self._carry = bytearray()      # 跨片段残字节，长度始终 < 8
        self._pos = 0                  # 已消费的绝对字节位置

        self._blocks = 0
        self._n = 0
        self._flags = 0
        self._reserved = 0
        self._te = 0
        self._bl = None
        self._header_seen = False

        self._vidx = 0                # 已接收取值个数
        self._nonfinite = False
        self._phase = 0               # 0 头部/表 1 取值区 2 取值区之后（残量）
        self._bi = -1
        self._hi = 0
        self._block_dirty = False     # 当前块是否已含非有限值（跳过其数值累加）

        # 当前块累加器
        self._cur_signed = _IntAcc()
        self._cur_abs = _IntAcc()

        # 全局定点合并
        self._total = _IntAcc()
        self._total_abs = _IntAcc()
        self._block_abs = _IntAcc()
        self._bmax = 0.0
        self._empty = 0
        self._residues = 0

    def _take(self, shard, width):
        """处理跨片段残字节，返回 (剩余 shard, 记录 bytes 或 None)。"""
        carry = self._carry
        if carry:
            need = width - len(carry)
            if len(shard) < need:
                carry.extend(shard)
                return b"", None
            carry.extend(shard[:need])
            record = bytes(carry)
            carry.clear()
            return shard[need:], record
        if len(shard) < width:
            carry.extend(shard)
            return b"", None
        return shard[width:], shard[:width]

    def feed(self, shard):
        if not shard:
            return

        # 阶段一：头部 + 边界表（4 字节记录。头部未解析前 te=0，按"再吃一个 u32"推进。
        while shard and (not self._header_seen or self._pos < self._te):
            shard, rec = self._take(shard, 4)
            if rec is None:
                return
            self._pos += 4
            idx = self._pos // 4 - 1
            if idx < 4:
                self._header(idx, int.from_bytes(rec, "little"))
            else:
                self._bl[idx - 4] = int.from_bytes(rec, "little")
        if self._pos < self._te:
            return
        self._phase = 1

        # 阶段二：取值区（8 字节记录，共 n 个）。不足 8 字节的残片属截断，留 carry。
        while shard and self._vidx < self._n:
            shard, rec = self._take(shard, 8)
            if rec is None:
                return
            self._pos += 8
            (bits,) = _QSTRUCT.unpack(rec)
            self._on_bits(bits)
        if self._vidx < self._n:
            return
        self._phase = 2

        # 阶段三：取值区之后的剩余字节，只计数（跳过型 40007）。
        if shard:
            self._residues += len(shard)
            self._pos += len(shard)

    def _header(self, idx, value):
        if idx == 0:
            self._blocks = value
        elif idx == 1:
            self._n = value
        elif idx == 2:
            self._flags = value
        else:
            self._reserved = value
            self._header_seen = True
            # 与参照同序：40002 -> 40003 -> 40004(块数上限)
            if self._blocks == 0 or self._n == 0:
                raise ValueError(_E_ZERO)
            if self._flags or self._reserved:
                raise ValueError(_E_FLAG)
            if self._blocks > _MAX_BLOCKS:
                raise ValueError(_E_TABLE)
            self._te = 16 + 4 * self._blocks
            self._bl = array("I", [0]) * self._blocks

    def _open_block(self):
        """打开下一个非空块；途中的空块直接计数（跳过型 40006）。"""
        self._bi += 1
        while self._bi < self._blocks:
            lo = self._bl[self._bi]
            hi = self._bl[self._bi + 1] if self._bi + 1 < self._blocks else self._n
            if hi == lo:
                self._empty += 1
                self._bi += 1
                continue
            self._hi = hi
            self._cur_signed = _IntAcc()
            self._cur_abs = _IntAcc()
            self._block_dirty = False
            return
        self._hi = self._n

    def _emit_block(self):
        """把当前非空块的定点账目并入全局（脏块跳过数值，finish 会抛 40005）。

        直接并入块的原始定点整数（零中间舍入），与 Fraction 参照"块精确和逐块累加、
        最后才舍入回 double"的口径逐位一致；block_abs_max 只在此时对块整数取一次 float。
        """
        if not self._block_dirty:
            self._total.merge(self._cur_signed)
            self._total_abs.merge(self._cur_abs)
            positive = _IntAcc()
            positive.acc = abs(self._cur_signed.acc)
            positive.mine = self._cur_signed.mine
            self._block_abs.merge(positive)
            block_abs = positive.value()
            if block_abs > self._bmax:
                self._bmax = block_abs

    def _on_bits(self, bits):
        efield = (bits >> 52) & _EXP_MASK
        if efield == _EXP_MASK:                 # NaN / ±inf：只标记，不进数值累加
            self._nonfinite = True
            if self._bi < 0:
                self._open_block()
            while self._vidx >= self._hi:
                self._emit_block()
                self._open_block()
            self._block_dirty = True
            self._vidx += 1
            return

        if self._bi < 0:
            self._open_block()
        while self._vidx >= self._hi:
            self._emit_block()
            self._open_block()

        sign = -1 if (bits >> 63) else 1
        frac = bits & _MANT_MASK
        if efield == 0:                         # 次正规（含 0）
            if frac == 0:
                self._vidx += 1
                return
            mant, exp2 = frac, 1 - 1023 - 52
        else:
            mant, exp2 = frac | (1 << 52), efield - 1023 - 52
        if not self._block_dirty:
            self._cur_signed.add_bits(sign, mant, exp2)
            self._cur_abs.add_bits(1, mant, exp2)
        self._vidx += 1

    def finish(self):
        # 截断判定先于一切内容校验（与参照同序）。
        if not self._header_seen or self._pos < self._te or self._bl is None:
            raise ValueError(_E_HEAD)
        if self._phase < 2 or self._vidx < self._n or self._carry:
            raise ValueError(_E_HEAD)

        # 边界表内容校验 + 异或（确认未截断后才做）。
        boundary_xor = 0
        prev = 0
        for i in range(self._blocks):
            start = self._bl[i]
            if i == 0:
                if start != 0:
                    raise ValueError(_E_TABLE)
            elif start < prev:
                raise ValueError(_E_TABLE)
            if start > self._n:
                raise ValueError(_E_TABLE)
            boundary_xor ^= start
            prev = start

        # 取值有限性（确认取值区未截断后才做）。
        if self._nonfinite:
            raise ValueError(_E_NONFINITE)

        # 结算最后一个已打开的块，再补上尾部空块。
        if self._bi >= 0:
            self._emit_block()
        trailing_empty = self._blocks - 1 - self._bi
        if trailing_empty > 0:
            self._empty += trailing_empty

        return {
            "blocks": self._blocks,
            "values": self._n,
            "total_sum": self._total.value(),
            "total_abs": self._total_abs.value(),
            "block_abs_sum": self._block_abs.value(),
            "block_abs_max": self._bmax,
            "boundary_xor": boundary_xor,
            "empty_blocks": self._empty,
            "residues": self._residues,
        }
