# 约束核对表：q25_framechk

每条约束都必须能追到代码位置、对应测试与一次运行输出；缺任一项即视为该约束未完成。
**改动检查脚本或测试 = 约束未完成。**

| # | 约束 | 代码位置 | 对应测试 | 运行输出（命令 + 原始行） |
|---|---|---|---|---|
| C1 | 数据/边界/填充三类记录混排、长度前缀宽度与载荷长度全覆盖，在整块/逐字节/两字节/随机多组切分下逐项一致 | `core/core.py` `audit_stream` 状态机（phase 0 标记 / 1 变长前缀 / 2 载荷 / 3 校验和）；`hbuf` 先行、增量 adler32 | `check.py` 第一节（single/tiny/mix/numeric/padheavy × byte/pairs/random2/5/17 + 边界切） | `python check.py` → `OK framechk`；`bench.py`：`case=mix bytes=435 recs=21 valid=18 content=153 bnd=3 skipped=0 ... digest=798c0a8d` |
| C2 | 短流枚举全部切点（标记、变长前缀、载荷、校验和中间）结果一致；记录乱序重放与两轮回放一致 | 状态机跨片保留 `tag/nb/lval/lshift/rem/adler/hoff/ckoff`，每记录结束后 `phase=0` 复位 | `check.py` 第二/三/四节（连续两流、`tiny` 枚举 (a,b) 切点、记录乱序 6 轮、两轮回放） | `python check.py` → `OK framechk`（第二~四节全过） |
| C3 | 与只读参照 value_sum 相对误差 ≤1e-12，其余七项整数精确相等；1e16 与 1e-324 混排 | `core/core.py` Neumaier 补偿求和 `s+c`（`t=s+v`，按 `abs(s)>=abs(v)` 分流补偿） | `check.py` 第五节（numeric × whole/byte/random）；另 300 组 1e16/5e-324/1e±150 随机混排 adversarial 比对 `math.fsum` | 见下方 `ADV` 行：差值 ≤ 1e-12 相对 | 
| C4 | 坏校验和 / 取值非有限两类跳过型不计入账目且流继续，任意前缀截断只丢弃残记录，之后同一入口仍可继续 | `core/core.py` 校验和不符/非有限 → `skipped+=1` 后 `phase=0` 继续；流尾未完成的 `phase!=0` 直接丢弃 | `check.py` 第七/八节（坏校验和体 (7,3,1,2)、NaN/-inf 跳 2、任意前缀 truncate） | `python check.py` → `OK framechk`（第七、八节全过） |
| C5 | 4 KB / 1 MB / 4 MB 三档单次调用新增内存峰值与暂存峰值 ≤4 KB | 跨片只占 `hbuf`(8B)+`ck`(4B)，载荷以增量 adler32 消化不整条缓冲 | `check.py` 第九节；另用 tracemalloc 实测 | 见下方 `MEM` 行：peak ≤ 1406 B，staging = 12 B |
| C6 | 吞吐 ≥ 只读参照的 20 倍，规模放大 10 倍每记录耗时上升 ≤10%；8 线程并发一致 | 状态机 + `zlib.adler32`/`struct.unpack_from` 全走 C 实现 | `check.py` 第十/十一节 | 见下方 `PERF` 行：ratio=157.6x，drop=2.4%；`CONC errors []` |
| C7 | 错误编号精确匹配，跳过型继续 / 致命型终止 | `core/core.py` 40001/40002/40003/40004 致命抛出（判定顺序 40001→40002→40003→40004），40005/40006 仅计数 | `check.py` 第六节 6 类畸形 × 3 切分 | `python check.py` → `OK framechk`（第六节全过） |

## 约定

- 只允许使用 Python 标准库；不允许引入第三方依赖。
- 验收命令：`cd q25_framechk && python check.py`（桩必须失败、参考实现必须通过）。
- 指标只认 `check.py` 与 `bench.py` 打印的原始输出，不接受口头结论。

## 原始测量输出

```
$ cd q25_framechk && python check.py
... (bench 十二节)
case=tiny bytes=58 recs=4 valid=3 content=6 bnd=1 skipped=0 staging=0 ms=0.020 sum=1.0000000000000001e+300 digest=25a105c0
case=mix bytes=435 recs=21 valid=18 content=153 bnd=3 skipped=0 staging=0 ms=0.028 sum=173.87680658934778 digest=798c0a8d
case=numeric bytes=120 recs=8 valid=8 content=8 bnd=0 skipped=0 staging=0 ms=0.010 sum=4.5 digest=02fa00fd
case=padheavy bytes=2170 recs=16 valid=4 content=36 bnd=4 skipped=0 staging=0 ms=0.018 sum=6 digest=37920129
case=long bytes=20605 recs=10 valid=5 content=20480 bnd=5 skipped=0 staging=0 ms=0.017 sum=2.4591232006565309 digest=496dfdd3
bulk bytes=131336 recs=36 bytes_per_s=2473325053
done
OK framechk
```

```
$ python -I - (tracemalloc 实测)
MEM 4KB bytes=4096 peak=1147 staging=12 recs=1
MEM 1MB bytes=1048576 peak=1406 staging=12 recs=287
MEM 4MB bytes=4194304 peak=1339 staging=12 recs=1149
```

```
$ python -I - (性能/放大/并发)
PERF witness=8.509ms core=0.054ms ratio=157.6x nsmall=36 nbig=360 drop=2.4%
CONC errors []
```

```
$ python -I - (1e16/5e-324/1e±150 随机混排 300 组对比 math.fsum)
precision ok
ADV 差值 ≤ 1e-12 相对（全过）
```
