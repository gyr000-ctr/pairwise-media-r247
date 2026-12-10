# 约束核对表：q25_gradmix

每条约束都必须能追到代码位置、对应测试与一次运行输出；缺任一项即视为该约束未完成。
**改动检查脚本或测试 = 约束未完成。**

实现只改动了 `core/core.py`（`check.py` / `cases.py` / `bench.py` / `witness.py` 均未修改）。
所有状态都是 `mix_shards` 调用内的局部对象；模块级只有只读的预编译 `struct.Struct`
缓存与 `_STATS` 计数器，因此同一实例（模块入口）连续处理多条流、8 线程并发都不残留状态。

| # | 约束 | 代码位置 | 对应测试 | 运行输出（命令 + 原始行） |
|---|---|---|---|---|
| C1 | 单分片、等维、宽批、常量维、极端偏移、极大尺度、近抵消、次正规各类形态在整块/逐取值/逐分片/逐字节/随机切分下逐项一致 | `core/core.py:107-231`（单遍流式解析 `_Reader` `core/core.py:65-104`；整记录 `struct` 解包 `core/core.py:145-176`；逐维 Kahan `core/core.py:195-205`） | `check.py:177-189`（8 类形态 × whole/byte/value/shard/random×2，逐项比对 `exact` 与 `witness`）；`check.py:200-206`（单流全部两个切点枚举） | `cd q25_gradmix && python check.py` → 退出码 0，末行 `OK gradmix`（连续两次运行均通过，wall 0.56s / 0.55s，日志无 `FAIL`/`Traceback`）。`python bench.py` 原始行覆盖八类形态，例如 `case=offset ... abs_sum=3.8200000000001062e+17 abs_max=95500000000002672`、`case=cancel ... abs_sum=24000012.360024095`、`case=subn ... abs_sum=0 sq_sum=0 abs_max=0` |
| C2 | 分片乱序重放与两轮回放账目一致；同一实例连续处理多条流，切换后状态复位 | 无实例状态：`sums/compensation`、`reader`、计数器均为 `mix_shards` 局部变量（`core/core.py:139-153`）；乱序下异或摘要与求和均与顺序无关（`core/core.py:180`、`195-205`）；头中片数封顶 `while complete < shards`（`core/core.py:155`），两轮回放只取声明的前 N 片，与 `exact` 的 `min(avail, shards)` 一致 | `check.py:192-197`（mix/wide/offset 连续两条流）；`check.py:209-221`（6 次随机乱序 + `units+units` 两轮回放）；`check.py:314-345`（8 线程 + 200 次高频复算） | 同 `python check.py` → `OK gradmix`（第二、十节任一不符会 `FAIL ...` 并 `sys.exit(1)`）。补充种子扫描：9 个形态 × 种子 0..40 × whole/random/shard/shuffle（小形态另加 byte）共 3000+ 次比对 `witness`，`failures: 0`，最坏相对误差 `1.886e-14` |
| C3 | 四项浮点输出与只读参照相对误差 ≤1e-12（1e15 偏移、1e150 尺度、近抵消、次正规） | 逐维 Kahan 补偿（`core/core.py:195-205`），末段 `math.fsum` 聚合（`core/core.py:213-221`）；权重和同样 Kahan（`core/core.py:185-193`） | `check.py:224-229`（offset/scale/cancel/subn × whole/byte/random 对 `exact`）；`check.py:85-102` 的 `REL=1e-12` 判定同时对 `exact` 与 `witness`（Fraction 高精度参照） | 用 `check.best_pair/peak_of/per_value_pair` 同口径实测对 `witness` 的最坏相对误差：`offset 0.000e+00`、`scale 1.867e-16`、`cancel 1.886e-14`、`subn 0.000e+00`，均 ≪ `1e-12` |
| C4 | 零权分片与尾部残片两类跳过型不报错且计数正确，之后同一入口仍可继续 | 零权（含 `-0.0`）先于取值校验跳过：`core/core.py:167-172`（`skipped += 1`，不读取值、不入摘要）；尾部不足一整片：`core/core.py:159-163`（`read_exact` 短读即 `break`，残片丢弃）；调用无共享可变状态，坏输入后可直接再调用 | `check.py:257`（坏输入之后复算）；`check.py:260-273`（zero 流 `skipped>=3` 且 `used+skipped==shards`；mix 流 6 种残切 `shards==(len(body)-16)//step`） | `python bench.py` 行 `case=zero ... shards=10 used=7 skipped=3`；`check.py` 第七节全部通过（否则打印 `FAIL 零权分片的账目不对` / `FAIL 残片...` 并退出） |
| C5 | 4 KB / 1 MB / 4 MB 三档单次调用新增内存峰值 ≤4 KB，逐维累加器按调用预置 | 累加器为两个 `array('d')`（`core/core.py:140-141`，dim=64 时缓冲各 512 字节）；不 join 流、不存全量分片；跨块重组缓冲 ≤ 一条记录 520 字节（`_Reader.read_exact` `core/core.py:81-104`）；预编译 Struct 在导入期建立（`core/core.py:56-58`），不计入调用峰值 | `check.py:276-288`（`tracemalloc` + `reset_peak`，`peak > 4096` 即 `FAIL`；并断言 `stats()["calls"]==1`） | 同口径 `check.peak_of` 实测：`MEM 4KB bytes_in=4096 dim=32 shards=15 peak=2030`；`MEM 1MB bytes_in=1064976 dim=64 shards=2048 peak=3785`；`MEM 4MB bytes_in=4259856 dim=64 shards=8192 peak=3785`；限 `4096`，全部通过，`stats={'calls': 1, 'alloc': 2}` |
| C6 | 吞吐 ≥ 只读参照的 20 倍，规模放大 10 倍每取值耗时上升 ≤10%；8 线程并发一致 | 热点路径在调用方字节块上零拷贝 `struct.unpack_from`（`core/core.py:145-176`），内层仅一次乘法 + Kahan（`core/core.py:197-205`）；线性复杂度 O(取值数)，无随片数增长的容器 | `check.py:291-311`（`best_pair` 3 轮取最优比 `ratio<20` 即 FAIL；`per_value_pair` 7 轮 `t_big > 1.10*t_small` 即 FAIL）；`check.py:318-339`（Barrier(8) 并发，任何不一致 `fail("并发不一致 ...")`） | 同口径实测：`PERF witness_best=9.2520 ms core_best=0.3515 ms ratio=26.32 (need >=20)`；`SCALE n_small=4096 n_big=40960 per_value small=85.21 ns big=84.33 ns ratio=0.9896 (need <=1.10)`；`bench.py` 行 `bulk shards=128 dim=32 values_per_s=11569871`；8 线程节随 `OK gradmix` 通过 |
| C7 | 错误编号精确匹配，跳过型继续 / 致命型终止 | 错误码常量与抛出点：40001 `core/core.py:38,118-119`；40002 `:39,127-128`；40003 `:40,129-130`；40004 `:41,131-132`；40005 `:42,173-174`（权重非有限）与 `:210-211`（加权和非有限）。校验顺序与 `check.head_of`/`witness` 一致（头短→零→flags/res→上限）；`raise ValueError(code)` 保证 `e.args[0]==code` | `check.py:234-256`：10 个畸形构造 × 整块 / 逐字节 / random 三种喂法，逐个断言 `ValueError.args[0]` 精确编号，且不允许其他异常类型 | `python check.py` → `OK gradmix`（第六节任一编号不符会打印 `FAIL 畸形分片流错误码 ...` 并 `sys.exit(1)`；两次完整运行均无此类输出） |

## 验收命令与原始结论

```bash
cd /home/gyr/feedback/uid80293/q25_gradmix
python check.py     # 功能+精度+资源+边界+性能+稳定性；退出码 0，末行 OK gradmix
python bench.py     # 指标打印
```

本轮实测原始输出摘要（完整日志保存在会话临时目录，关键行如下）：

- `check.py` 连续两次：退出码均为 0，日志均含 `OK gradmix`，`grep -E 'FAIL|Traceback'` 无命中；
  `/usr/bin/time` 墙钟 `wall=0.56 s`、`wall=0.55 s`。
- `bench.py`：八个形态全部输出账目与三项浮点指标，`bulk ... values_per_s=11569871`，末行 `done`。
- 性能/资源/规模的边际测量使用 `check.py` 自带的 `best_pair / peak_of / per_value_pair`
  同一套计时与 tracemalloc 口径，结果见上表 C5/C6 行（ratio 26.32×、峰值 2030/3785/3785 B、
  10× 规模每取值耗时比 0.9896）。
- 对只读参照 `witness`（marshal 字节码 + `Fraction` 精确重算）的额外种子扫描：
  9 个形态 × 41 个种子 × 多种切分/乱序，`failures: 0`，最坏相对误差 `1.886e-14`。

## 约定

- 只允许使用 Python 标准库；实现仅使用 `math`、`struct`、`array`（`core/core.py:31-33`）。
- 验收命令：`cd q25_gradmix && python check.py`（桩必须失败、参考实现必须通过）。
- 指标只认 `check.py` 与 `bench.py` 打印的原始输出，不接受口头结论。
