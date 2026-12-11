# 约束核对表：q25_chunksplit

每条约束都必须能追到代码位置、对应测试与一次运行输出；缺任一项即视为该约束未完成。
**改动检查脚本或测试 = 约束未完成。**

| # | 约束 | 代码位置 | 对应测试 | 运行输出（命令 + 原始行） |
|---|---|---|---|---|
| C1 | 单块、等分、非等分、含空块四类划分与各类取值分布在整块/逐值/逐段/逐字节/随机切分下逐项一致 | `core/core.py:277` `_fast_path`（单片段零拷贝）；`core/core.py:363` `_StreamMerger`（多片段流式）；块账目 `core/core.py:296-318` | `check.py` 第一节（single/even/uneven/blanks/offset/cancel/scale/subn × whole/byte/value/block/random，双参照比对） | `cd q25_chunksplit && python3 check.py` → `OK chunksplit`；另差分模糊 400 随机流 × 多切分 `FUZZ OK ... 全部一致` |
| C2 | 短流枚举全部切点结果一致；两轮回放与同一实例连续处理多条流时状态复位 | 路由 `core/core.py:213` `merge_blocks`；流式状态在每次调用新建 `_StreamMerger`，无跨调用残留 | `check.py` 第二节（连续两条流）、第三节（单流全部两切点枚举）、第四节（`[raw, raw]` 回放） | `python3 check.py` → `OK chunksplit`（回放比对 `exact(raw+raw)`，连续流复算通过） |
| C3 | 四项浮点输出与只读参照相对误差 ≤1e-12（1e15 偏移、近抵消、1e150 尺度、次正规） | 定点整数内核 `core/core.py:127` `_IntAcc`；整数→double 半偶舍入 `core/core.py:75` `_big_to_float`；快路径误差界两趟 `core/core.py:319-344` | `check.py` 第五节（offset/cancel/scale/subn × whole/byte/random，对 `exact` 高精度参照） | 实测四档最大相对误差均为 `0.00e+00`（门限 1e-12）；流式路径与 Fraction 参照整数累加 500 组 0 组不符 |
| C4 | 空块与尾部残量两类跳过型不报错且计数正确，之后同一入口仍可继续 | 空块跳过 `core/core.py:476-484` 与快路径 `core/core.py:296-297`；残量只计数 `core/core.py:447-449` | `check.py` 第七节（blanks 空块=5；tail=1/3/5/7/9/40 残量） | `python3 check.py` → `OK chunksplit`（`empty_blocks=5`、各 `residues=tail`，随后入口继续复算通过） |
| C5 | 1 MB / 4 MB 两档单次调用新增内存峰值 ≤4 KB，块表与累加器按调用预置 | 流式工作区仅 `array('I')` 边界表（`core/core.py:474`）、残字节 `<8B`、定长 `_IntAcc`；单片 `b"".join` 零拷贝（`core/core.py:213-237`） | `check.py` 第八节（small/mb/xl 三档 `tracemalloc` 峰值门限 4096） | `python3 check.py` 通过；实测 4MB 单片峰值 1692B、生成器逐字节 2242B、8 字节 2315B，均 ≤4096B |
| C6 | 吞吐 ≥ 只读参照的 20 倍，规模放大 10 倍每取值耗时上升 ≤10%；8 线程并发一致 | 快路径 `math.fsum` + 仅病态触发精确第二趟（`core/core.py:277-360`），常规数据零回退 | `check.py` 第九节（bulk 对 witness 倍数、bulk→ten 每值耗时）、第十节（8 线程 Barrier 并发） | 实测 witness 7.202ms / core 0.166ms = **43.4x**（门限20x，约 2.43e7 值/秒）；ten 每值 26.5ns vs bulk 40.5ns，涨幅 **-34.6%**（门限+10%）；8 线程 `一致` |
| C7 | 错误编号精确匹配，跳过型继续 / 致命型终止 | 头部/表校验 `core/core.py:240-274`；流式延迟校验 `core/core.py:543-568`；NaN/inf 按位识别 `core/core.py:510-541`（40001–40005 致命、40006/40007 跳过） | `check.py` 第六节（13 个畸形构造 × 整片/逐字节/随机三切分，逐码断言 `ValueError(编号)`） | `python3 check.py` → `OK chunksplit`；全前缀截断 + 优先级组合模糊对拍，core 与 witness 错误码逐一相同 |

## 约定

- 只允许使用 Python 标准库；不允许引入第三方依赖。
- 验收命令：`cd q25_chunksplit && python check.py`（桩必须失败、参考实现必须通过）。
- 指标只认 `check.py` 与 `bench.py` 打印的原始输出，不接受口头结论。
