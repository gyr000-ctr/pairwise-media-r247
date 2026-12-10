# 约束核对表：q25_bitrot

每条约束都必须能追到代码位置、对应测试与一次运行输出；缺任一项即视为该约束未完成。
**改动检查脚本或测试 = 约束未完成。**

| # | 约束 | 代码位置 | 对应测试 | 运行输出（命令 + 原始行） |
|---|---|---|---|---|
| C1 | 全零 / 全 1 / 单字 / 稀疏 / 稠密 / 高低位混布 / 旋转量 0 与 63 各档逐项与现状实现一致 | `src/lib.rs:316` `scan_batch`（字级旋转 `spun = (cur << s) \| (prev >> (64 - s))`，逐字 popcount / 与运算 / `mix` 异或） | `zero_and_all_ones`、`single_word_and_rotation`、`sparse_dense_and_mix`、`multi_word_carry`、`empty_base_and_covering_queries` | `cargo test --release --offline -q` → `test result: ok. 12 passed; 0 failed` |
| C2 | 同一份批量位图上比现状实现快 20 倍以上 | `src/lib.rs:316`（每字常数次运算，无逐位摊平） | `speedup_over_baseline` | `cargo run --release --offline --bin bench` → `bitrot ratio=68.60x peak_extra=0 B allocs=0 hits=117448 score=3.07558334305000000e10` |
| C3 | 单次调用堆分配次数为 0、分配峰值 0 字节，且不随输入增长 | `src/lib.rs:316`（全程栈上累加器，无 `Vec`/堆分配） | `zero_heap_allocation`、`size_matrix` | `cargo test --release --offline -q -- --nocapture size_matrix` → `4MB bytes=4194336 ... allocs=0 peak=0`（4KB/1MB 档同为 `allocs=0 peak=0`） |
| C4 | 极大偏置 2^52 + 单位步长、次正规步长与 1e150 尺度下与整数精确参照相对误差 ≤1e-12 | `src/lib.rs:367` 命中位置编号和以整数精确累加（PLANES 六位平面 popcount），得分 `bias * total_hits + step * pos_sum` 仅两次舍入 | `precision_on_extreme_weights` | `cargo test --release --offline -q` → `test result: ok. 12 passed; 0 failed` |
| C5 | 头部不足 / 旋转量越界 / flags 非零 / 字数或条数越界 / 主体长度不符各返回唯一错误码，尾部残量跳过，不 panic | `src/lib.rs:166` `header`（40001–40005 顺序校验，残量 0–7 字节计入 `residues`）；`scan_batch` 复用同一校验 | `error_codes_are_fixed_numbers`、`residue_is_skipped` | `cargo test --release --offline -q` → `test result: ok. 12 passed; 0 failed` |
| C6 | 8 线程并发结果与单线程一致，轮转覆盖与逐字搬运在任意字数下自洽 | `src/lib.rs:316`（只读入参、纯栈状态、无可变全局，可重入） | `concurrent_matches_single`、`multi_word_carry` | `cargo test --release --offline -q` → `test result: ok. 12 passed; 0 failed` |

## 约定

- 只允许使用标准库，不引入第三方 crate，离线构建。
- 验收命令：`cd q25_bitrot && cargo test --release --offline -q`。
- 指标只认测试与 `bench` 打印的原始输出，不接受口头结论。

## 实测原始输出（2026-12-11）

```
$ cargo test --release --offline -q
test result: ok. 12 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.08s

$ cargo test --release --offline -q -- --nocapture size_matrix
4KB bytes=544 queries=3 words=16 set_bits=191 hits=9 ns_per_word=13.54 allocs=0 peak=0
1MB bytes=262176 queries=7 words=4096 set_bits=112084 hits=6797 ns_per_word=4.07 allocs=0 peak=0
4MB bytes=4194336 queries=15 words=32768 set_bits=1920419 hits=116843 ns_per_word=4.16 allocs=0 peak=0
scale10 small_ns_per_word=4.06 big_ns_per_word=4.05

$ cargo run --release --offline --bin bench
bitrot bytes=4194336 queries=15 words=32768 rot=23 base_ms=138.406 scan_ms=2.018 ns_per_word=4.10
bitrot ratio=68.60x peak_extra=0 B allocs=0 hits=117448 score=3.07558334305000000e10
```
