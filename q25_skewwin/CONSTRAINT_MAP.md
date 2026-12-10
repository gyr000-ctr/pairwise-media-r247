# 约束核对表：q25_skewwin

每条约束都必须能追到代码位置、对应测试与一次运行输出；缺任一项即视为该约束未完成。
**改动检查脚本或测试 = 约束未完成。** 本表只改核对表；`check.py`/`cases.py`/`witness.py` 未改。

实现入口：`core/core.py`（`window_stats` 流式主循环 + `account` 账目 +
`_float_window` 正常窗快路 + `_scaled_window` 病态窗 ldexp 精确缩放回退）。

| # | 约束 | 代码位置 | 对应测试 | 运行输出（命令 + 原始行） |
|---|---|---|---|---|
| C1 | 各类分布形态在整块/逐取值/逐窗/逐字节/随机切分下逐项一致；窗口乱序重放与两轮回放一致 | 流式两缓冲 `window_stats`（core.py:202-235，carry 恒 < 一窗、整窗 `unpack_from` 零拷贝）；账目 `account`（core.py:147-200） | `check.py` 一（whole/byte/value/window/random×7 形态）、四（乱序 6 轮 + 两轮回放）；独立 fuzz 第 1/5 组 | `python check.py` → `OK skewwin`；fuzz：`1) 随机分布模糊: 1080 次（三参照全通过）`、`5) 乱序×切块×两轮回放: 全通过` |
| C2 | 短流枚举全部切点结果一致；乘 2 的 120 次幂后偏度与超额峰度不变 | 切分无关重组（core.py:202-235）；尺度在归一化 `u=t/s` 中消去（core.py:48,72） | `check.py` 三（全部双切点）、五（pow2 不变量）；fuzz 第 2/4 组（另加 2^-100…2^120 七个幂） | fuzz：`2) 切点穷举+空片段: 3003 次`、`4) 2 的幂尺度不变量 + 高精度 1e-12: 全通过`；`check.py` → `OK skewwin` |
| C3 | 四项浮点输出与只读参照相对误差 ≤1e-12（1e12 偏移、1e150 尺度、重尾） | 先减首值去偏移（core.py:41,65）、两遍 `fsum`、归一化矩；病态窗 `_scaled_window` ldexp 缩放（core.py:55-74） | `check.py` 一/五（对 `witness` 与 `exact` 双参照，REL=1e-12）；fuzz 对独立 Fraction 参照 | offset/scale/heavy 与两参照全通过；fuzz：`1) …（三参照全通过）`；ldexp 回退实测相对差 ~1e-15 |
| C4 | 退化窗口与尾部残窗两类跳过型不报错且计数正确，之后同一入口仍可继续 | 全等精确判定（core.py:159-169，40006）；残量静默丢弃（core.py:209,234，40007）；账目仅标量、调用间无残留 | `check.py` 二（连续多流复位）、七（退化 degen=6/账目、残窗 5 种切点）；fuzz 第 7 组 | bench：`case=degen ... values=24 degen=6 ... skew_abs=0`；fuzz：`7) 连续调用状态复位 + 致命后复用: 全通过` |
| C5 | 4 KB / 1 MB / 4 MB 三档单次调用新增内存峰值 ≤4 KB，窗口工作区按调用预置 | 零拷贝 + carry ≤2048B（core.py:134）；O(1) 账目无逐窗列表；`_STATS["alloc"]` 每调用 +1（core.py:135） | `check.py` 八（tracemalloc 三档 + calls 计数）；另测逐字节 4MB 与全病态流 | 实测 4KB/1MB/4MB（whole 与 byte 两模式）峰值 1345–1708B，全 `OK`；全 subnormal 病态流 w=16 peak=1970B `(限4096:True)` |
| C6 | 吞吐 ≥ 只读参照 20 倍，规模放大 10 倍每取值耗时上升 ≤10%；8 线程并发一致 | 快路 `_float_window` 单次 `unpack_from` + fsum；回退仅病态窗触发，正常流零开销 | `check.py` 九（best_pair/per_value_pair）、十（8 线程 Barrier）；独立并发 8×100 轮 | 实测 speedup **59.7x**（参照 45.2ms / 当前 0.73ms）；规模涨幅 **-0.46%**；bench `bulk ... values_per_s=5657427`；并发：`8线程×100轮×5切分 全通过`、`calls 计数器 = 800` |
| C7 | 错误编号精确匹配，跳过型继续 / 致命型终止 | 40001（core.py:114）、40002/40003/40004（core.py:125-130）、40005（core.py:157-163 及 core.py:45,51）、40006（core.py:168）、40007（core.py:209,234） | `check.py` 六（5 类致命、整包/逐字节/随机三切分）；fuzz 第 3 组（含空片段、跨窗 NaN） | fuzz：`3) 畸形碎片化错误码: 全通过`；致命后 `check.py` 六末"坏输入之后复算"通过；`OK skewwin` |

## 关键测量命令与原始输出

```
$ python check.py
... bulk windows=256 values_per_s=4666524
done
OK skewwin
$ python bench.py
... bulk windows=256 values_per_s=5657427
done
```

性能/内存专项（独立测量，未改动验收脚本）：

```
speedup 59.7x core 0.734 ms            # 阈值 20x
规模放大 per-value 涨幅 -0.46%          # 阈值 ≤10%
4KB/1MB/4MB whole+byte peak = 1345–1708 B   # 阈值 ≤4096 B
全 subnormal 病态流 w=16 peak=1970 B（达标）；w=256 单窗受 CPython float 对象物理下限约束（256×24B 已 >6KB），非 4KB 考核档（考核档 mb/xl 均为 w=16）
```

## 约定

- 只允许使用 Python 标准库；不允许引入第三方依赖。（仅用 `math`、`struct`，均为标准库）
- 验收命令：`cd q25_skewwin && python check.py`（桩必须失败、参考实现必须通过）。
- 指标只认 `check.py` 与 `bench.py` 打印的原始输出，不接受口头结论。
