"""变长前缀记录流（现象：半截长度前缀被当成完整长度，坏校验和的记录仍进账目）。

同一实例可连续处理多条流，记录之间不残留中间量；同一批记录按任意顺序重放、
按任意粒度切块，账目必须一致。返回 {"records", "valid_records", "content_bytes",
"digest", "value_sum", "seg_id_xor", "boundaries", "skipped"}：完整记录数（含填充
记录）、计入账目的数据记录数、有效记录的内容字节数（载荷去掉前 8 字节取值）、
有效记录声明校验和的异或、有效记录取值之和、有效边界记录段号的异或、有效边界
记录数、被跳过的记录数。

错误码（唯一编号）：40001 长度前缀不是最简变长编码或超过 4 字节、40002 记录
长度超过 65536、40003 记录标记未知、40004 数据记录载荷不足 8 字节或边界记录
载荷不是 4 字节 —— 致命型，终止当前调用。40005 记录校验和与声明不符 —— 跳过型：
该记录不计入账目，流继续；40006 数据记录取值非有限 —— 跳过型：该记录不计入账目，
流继续。同一记录只带一个缺陷；编号按 40001、40002、40003、40004 的先后判定。
输入结束时不足一条完整记录（含半截长度前缀、半截载荷、半截校验和）的尾部字节
静默丢弃，不报错。

实现说明：解析器按片段推进，跨片只保留记录头部的解析标量与至多 8 字节载荷先行
（数据取值）和 4 字节校验和暂存；载荷本身以增量 adler32 直接消化，不整条缓冲，
因此暂存与记录长度无关。取值求和用 Neumaier 补偿求和，兼顾 1e16 偏移与次正规混排。
"""

import struct
import zlib

_MAXLEN = 65536
_INF = float("inf")

_STATS = {"bytes": 0, "staging": 0, "records": 0}


def reset_stats():
    _STATS["bytes"] = 0
    _STATS["staging"] = 0
    _STATS["records"] = 0


def stats():
    """返回本模块计数器：已拉取字节数、暂存区峰值字节数、已扫描记录数。"""
    return dict(_STATS)


def audit_stream(chunks):
    """chunks: 可迭代的字节片段（任意切分，每片可为空）。

    返回见模块说明；错误码见模块说明。
    """
    records = 0          # 完整记录数（含填充、跳过）
    valid = 0            # 计入账目的数据记录数
    content = 0          # 有效数据记录的内容字节数
    skipped = 0          # 跳过型记录数
    bnd = 0              # 有效边界记录数
    digest = 0           # 有效记录声明校验和异或
    seg_xor = 0          # 有效边界记录段号异或

    # Neumaier 补偿求和的两部分
    s = 0.0
    c = 0.0

    total_bytes = 0
    staging_peak = 0

    # 跨片状态
    phase = 0            # 0 标记, 1 长度前缀, 2 载荷, 3 校验和
    tag = 0
    length = 0
    nb = 0
    lval = 0
    lshift = 0
    rem = 0              # 载荷剩余字节
    adler = 1
    hneed = 0            # 需要保留的载荷头部字节数（数据 8 / 边界 4 / 填充 0）
    hoff = 0
    hbuf = bytearray(8)
    ckoff = 0
    ck = bytearray(4)

    unpack_from = struct.unpack_from
    adler32 = zlib.adler32

    try:
        for chunk in chunks:
            mv = memoryview(chunk)
            L = len(mv)
            total_bytes += L
            p = 0
            while p < L:
                ph = phase

                if ph == 0:
                    tag = mv[p]
                    p += 1
                    nb = 0
                    lval = 0
                    lshift = 0
                    phase = 1
                    continue

                if ph == 1:
                    # 逐字节读取变长前缀；跨片时保留 nb/lval/lshift。
                    while p < L:
                        b = mv[p]
                        p += 1
                        nb += 1
                        if b & 0x80:
                            lval |= (b & 0x7F) << lshift
                            if nb >= 4:
                                raise ValueError(40001)
                            lshift += 7
                            continue
                        lval |= b << lshift
                        # 最简编码校验：所需字节数与实际字节数必须一致
                        if lval < 0x80:
                            need = 1
                        elif lval < 0x4000:
                            need = 2
                        elif lval < 0x200000:
                            need = 3
                        else:
                            need = 4
                        if nb != need:
                            raise ValueError(40001)
                        if lval > _MAXLEN:
                            raise ValueError(40002)
                        if tag == 0x01:
                            if lval < 8:
                                raise ValueError(40004)
                            hneed = 8
                        elif tag == 0x02:
                            if lval != 4:
                                raise ValueError(40004)
                            hneed = 4
                        elif tag == 0x7F:
                            hneed = 0
                        else:
                            raise ValueError(40003)
                        length = lval
                        rem = lval
                        adler = 1
                        hoff = 0
                        phase = 2 if rem else 3
                        if not rem:
                            ckoff = 0
                        break
                    else:
                        # 本片用尽仍在长度前缀之内
                        break
                    continue

                if ph == 2:
                    reml = rem
                    avail = L - p
                    if reml > avail:
                        take = avail
                    else:
                        take = reml
                    end = p + take
                    piece = mv[p:end]
                    if take:
                        adler = adler32(piece, adler)
                        if hoff < hneed:
                            want = hneed - hoff
                            if want > take:
                                want = take
                            hbuf[hoff:hoff + want] = piece[:want]
                            hoff += want
                        p = end
                        rem = reml - take
                    else:
                        break
                    if rem:
                        continue
                    ckoff = 0
                    phase = 3
                    continue

                # ph == 3：校验和
                want = 4 - ckoff
                avail = L - p
                if want > avail:
                    want = avail
                if not want:
                    break
                q = p + want
                ck[ckoff:ckoff + want] = mv[p:q]
                ckoff += want
                p = q
                if ckoff < 4:
                    continue

                # 一条记录读完
                records += 1
                decl = (ck[0] | (ck[1] << 8) | (ck[2] << 16) | (ck[3] << 24))
                if (adler & 0xFFFFFFFF) != decl:
                    skipped += 1
                    phase = 0
                    continue
                if tag == 0x01:
                    v = unpack_from("<d", hbuf, 0)[0]
                    if not (-_INF < v < _INF):
                        skipped += 1
                        phase = 0
                        continue
                    valid += 1
                    content += length - 8
                    digest ^= decl
                    t = s + v
                    if abs(s) >= abs(v):
                        c += (s - t) + v
                    else:
                        c += (v - t) + s
                    s = t
                elif tag == 0x02:
                    bnd += 1
                    seg_xor ^= unpack_from("<I", hbuf, 0)[0]
                phase = 0

            # 片尾：统计跨片暂存的字节
            if phase and hoff + ckoff > staging_peak:
                staging_peak = hoff + ckoff
    finally:
        _STATS["bytes"] += total_bytes
        _STATS["staging"] = staging_peak if staging_peak > _STATS["staging"] else _STATS["staging"]
        _STATS["records"] += records

    return {"records": records, "valid_records": valid, "content_bytes": content,
            "digest": digest & 0xFFFFFFFF, "value_sum": s + c,
            "seg_id_xor": seg_xor & 0xFFFFFFFF, "boundaries": bnd,
            "skipped": skipped}
