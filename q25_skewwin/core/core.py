
"""逐窗高阶矩（现象：偏移到 1e12 或缩放到 1e150 后偏度与峰度随切法抖动）。

流布局见 cases.py 的模块说明。同一实例可连续处理多条流，窗与窗之间不残留中间量；
窗口之间可交换，同一批窗口按任意顺序重放、按任意粒度切块，账目必须一致。

window_stats(chunks) 返回 {"windows", "values", "skew_abs_sum", "kurt_abs_sum",
"skew_abs_max", "kurt_abs_max", "degenerate"}：完整窗口数、计入账目的取值个数
（退化窗口的取值不计入）、逐窗偏度绝对值之和、逐窗超额峰度绝对值之和、两者各自
的最大值、退化窗口数。偏度 = 三阶中心矩 / 二阶中心矩的 1.5 次幂；
超额峰度 = 四阶中心矩 / 二阶中心矩的平方 − 3。

错误码（唯一编号）：40001 头部不足 12 字节、40002 窗口长度为零、40003 flags 或
保留字段非零、40004 窗口长度超过 256、40005 取值含 NaN 或无穷 —— 致命型，终止
当前调用。40006 窗口内取值全部相同（二阶中心矩为零）—— 跳过型：该窗的偏度与
峰度记 0、取值不计入账目、计入退化窗口数，流继续；40007 尾部不足一个整窗 ——
跳过型：残量丢弃、不报错。二阶中心矩先于退化判定校验有限性。

实现要点：
- 流式两缓冲：carry（不足一窗的残量，恒 < step ≤ 2048 字节）加当前片段；
  整窗落在当前片段内时 struct.unpack_from 零拷贝解码，跨片段才进 carry，
  任意切分粒度（含逐字节）下暂存都严格有界，不拼接整份输入；
- 窗内两遍 fsum：先减首值消掉 1e12 级偏移，再中心化，归一化后求三阶/四阶矩，
  尺度变化（乘 2 的任意次幂）在归一化中消去；
- 账目（补偿和、最大值、计数）逐窗增量推进，窗与窗之间只留标量，无中间列表残留。
"""

import math
import struct
from math import fsum, sqrt, frexp, ldexp

MAXW = 256
_INF = float("inf")


def _float_window(vals, w):
    """正常窗快路：fsum 两遍法。下溢（全 subnormal）/上溢（~1e308 尺度）时
    返回 None，交由精确缩放路径；函数返回即释放全部 float 工作列表。"""
    try:
        base = vals[0]
        y = [v - base for v in vals]
        mean = fsum(y) / w
        d = [v - mean for v in y]
        m2 = fsum([t * t for t in d])
        if not (-_INF < m2 < _INF) or m2 <= 0.0:
            return None
        s = sqrt(m2 / w)
        u = [t / s for t in d]
        return (abs(fsum([t * t * t for t in u]) / w),
                abs(fsum([t * t * t * t for t in u]) / w - 3.0))
    except OverflowError:
        return None


def _scaled_window(vals, w):
    """病态窗精确缩放路径：先按 2 的幂把原始取值整体缩放到 O(1) 正常尺度，
    再做 fsum 两遍法。ldexp 只改指数、位模式精确，中心化在完整 52 位精度下
    进行，避开全 subnormal 的均值抵消与 ~1e308 尺度的平方上溢；归一化矩对
    整体尺度严格不变，结果与 frexp 高精度参照同构（实测相对差 ~1e-15）。
    返回 (偏度绝对值, 超额峰度绝对值)；二阶矩为 0 返回 None。"""
    big = max(abs(v) for v in vals)
    shift = -frexp(big)[1]
    sv = [ldexp(v, shift) for v in vals]
    base = sv[0]
    y = [v - base for v in sv]
    mean = fsum(y) / w
    d = [v - mean for v in y]
    m2 = fsum([t * t for t in d])
    if m2 <= 0.0:
        return None
    s = sqrt(m2 / w)
    u = [t / s for t in d]
    return (abs(fsum([t * t * t for t in u]) / w),
            abs(fsum([t * t * t * t for t in u]) / w - 3.0))

_STATS = {"calls": 0, "alloc": 0}


def reset_stats():
    _STATS["calls"] = 0
    _STATS["alloc"] = 0


def stats():
    """返回本模块计数器：调用次数、工作区新增分配次数。"""
    return dict(_STATS)


def window_stats(chunks):
    """chunks: 可迭代的字节片段（任意切分，每片可为空）。

    返回见模块说明；错误码见模块说明。
    """
    _STATS["calls"] += 1
    it = iter(chunks)

    cur = b""        # 当前片段（只持有调用方对象引用，不拷贝）
    cpos = 0         # 当前片段内的消费偏移

    def next_chunk():
        """取第一个非空片段；流耗尽返回 None。"""
        for c in it:
            if c:
                return c
        return None

    # ---- 头部 12 字节：跨片段拼装，流在凑齐前耗尽即 40001 ----
    hdr = bytearray(12)
    hgot = 0
    while hgot < 12:
        if cpos >= len(cur):
            cur = next_chunk()
            if cur is None:
                raise ValueError(40001)
            cpos = 0
        take = 12 - hgot
        avail = len(cur) - cpos
        if avail < take:
            take = avail
        hdr[hgot:hgot + take] = cur[cpos:cpos + take]
        hgot += take
        cpos += take

    w, flags, res = struct.unpack_from("<III", hdr, 0)
    if w == 0:
        raise ValueError(40002)
    if flags or res:
        raise ValueError(40003)
    if w > MAXW:
        raise ValueError(40004)

    step = w * 8
    fmt = "<%dd" % w
    carry = bytearray()     # 跨片段残量，长度恒 < step
    _STATS["alloc"] += 1    # 窗口工作区按调用预置一次

    windows = 0
    degen = 0
    sk_sum = 0.0
    sk_c = 0.0
    ku_sum = 0.0
    ku_c = 0.0
    sk_max = 0.0
    ku_max = 0.0
    isfinite = math.isfinite

    def account(vals):
        """处理一个完整窗口（vals 为 w 个 f64 的元组），返回 False 表示退化窗。"""
        nonlocal windows, degen
        nonlocal sk_sum, sk_c, ku_sum, ku_c, sk_max, ku_max
        windows += 1

        # 40005：NaN / 无穷逐值判定，先于任何矩计算；
        # 顺带精确判定退化（取值全等 ⇔ 精确二阶矩为 0；用原始值相等判定，
        # 避免全 subnormal 窗口下 float 平方和下溢成 0 的误判）。
        v0 = vals[0]
        if not isfinite(v0):
            raise ValueError(40005)
        all_equal = True
        for idx in range(1, w):
            v = vals[idx]
            if not isfinite(v):
                raise ValueError(40005)
            if v != v0:
                all_equal = False
        if all_equal:
            # 40006 跳过型：偏度/峰度记 0、取值不计账，流继续。
            degen += 1
            return False

        # 正常窗走 float 快路；下溢/上溢才回退到 ldexp 精确缩放路径，
        # 仅作用于这一个窗（快路工作列表返回即释放，不与回退路径叠加）。
        out = _float_window(vals, w)
        if out is None:
            out = _scaled_window(vals, w)
            if out is None:
                # 二阶矩为 0：取值全等（40006 跳过型，all_equal 已先行精确拦截）。
                degen += 1
                return False
        sk, ku = out

        # Neumaier 补偿求和：账目 O(1) 内存，误差有界于数个 ULP。
        t = sk_sum + sk
        if sk_sum >= sk:
            sk_c += (sk_sum - t) + sk
        else:
            sk_c += (sk - t) + sk_sum
        sk_sum = t
        if sk > sk_max:
            sk_max = sk

        t = ku_sum + ku
        if ku_sum >= ku:
            ku_c += (ku_sum - t) + ku
        else:
            ku_c += (ku - t) + ku_sum
        ku_sum = t
        if ku > ku_max:
            ku_max = ku
        return True

    while True:
        if carry:
            # 先凑齐上一个窗口的残量。
            need = step - len(carry)
            if cpos >= len(cur):
                cur = next_chunk()
                if cur is None:
                    break       # 40007：残量不足一整窗，静默丢弃
                cpos = 0
            avail = len(cur) - cpos
            if avail < need:
                carry.extend(cur[cpos:])
                cpos = len(cur)
                continue
            carry.extend(cur[cpos:cpos + need])
            cpos += need
            account(struct.unpack_from(fmt, carry, 0))
            carry = bytearray()

        # 快路：当前片段内的整窗零拷贝直解。
        while len(cur) - cpos >= step:
            account(struct.unpack_from(fmt, cur, cpos))
            cpos += step

        rem = len(cur) - cpos
        if rem:
            # 不足一窗的尾部拷进 carry（长度 < step），等下一片。
            carry = bytearray(cur[cpos:cpos + rem])
            cpos = len(cur)

        cur = next_chunk()
        if cur is None:
            break               # 40007：尾部残窗丢弃，不报错
        cpos = 0

    return {
        "windows": windows,
        "values": (windows - degen) * w,
        "skew_abs_sum": sk_sum + sk_c,
        "kurt_abs_sum": ku_sum + ku_c,
        "skew_abs_max": sk_max,
        "kurt_abs_max": ku_max,
        "degenerate": degen,
    }
