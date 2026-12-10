use std::time::Instant;

use q25_bitrot::{
    baseline, measure, mix, scan_batch, Code, Report, MAX_BODY_WORDS, MAX_QUERIES, MAX_WORDS,
};

// ---- 造批量位图（只给测试与基准脚本用） ----

fn batch<F>(queries: usize, words: usize, rot: u32, bias: f64, step: f64, mut fill: F) -> Vec<u8>
where
    F: FnMut(usize, usize) -> u64,
{
    let mut out = Vec::with_capacity(32 + (queries + 1) * words * 8);
    out.extend_from_slice(&(queries as u32).to_le_bytes());
    out.extend_from_slice(&(words as u32).to_le_bytes());
    out.extend_from_slice(&rot.to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes());
    out.extend_from_slice(&bias.to_le_bytes());
    out.extend_from_slice(&step.to_le_bytes());
    for i in 0..=queries {
        for w in 0..words {
            out.extend_from_slice(&fill(i, w).to_le_bytes());
        }
    }
    out
}

fn xorshift(state: &mut u64) -> u64 {
    let mut x = *state;
    x ^= x << 13;
    x ^= x >> 7;
    x ^= x << 17;
    *state = x;
    x
}

fn sparse(queries: usize, words: usize, rot: u32, one_in: u32, seed: u64) -> Vec<u8> {
    let mut st = seed | 1;
    batch(queries, words, rot, 0.5, 0.25, move |_i, _w| {
        let mut word = 0u64;
        for _b in 0..(64 / one_in.max(1)) {
            let bit = (xorshift(&mut st) % 64) as u32;
            word |= 1u64 << bit;
        }
        word
    })
}

/// 第二参照：整串位向量物化 + 逐位搬移（算法与现状实现不同，慢得多）。
fn slow_ref(data: &[u8]) -> Result<Report, Code> {
    let m = u32::from_le_bytes([data[0], data[1], data[2], data[3]]) as usize;
    let w = u32::from_le_bytes([data[4], data[5], data[6], data[7]]) as usize;
    let rot = u32::from_le_bytes([data[8], data[9], data[10], data[11]]) as usize;
    let bias = f64::from_le_bytes([
        data[16], data[17], data[18], data[19], data[20], data[21], data[22], data[23],
    ]);
    let step = f64::from_le_bytes([
        data[24], data[25], data[26], data[27], data[28], data[29], data[30], data[31],
    ]);
    let body = &data[32..];
    let word = |idx: usize| -> u64 {
        let mut b = [0u8; 8];
        b.copy_from_slice(&body[idx * 8..idx * 8 + 8]);
        u64::from_le_bytes(b)
    };
    let nbits = w * 64;
    let mut base = vec![0u8; nbits];
    for k in 0..w {
        let x = word(k);
        for b in 0..64 {
            base[k * 64 + b] = ((x >> b) & 1) as u8;
        }
    }
    let base_bits = base.iter().filter(|v| **v == 1).count() as u64;
    let mut total_bits = 0u64;
    let mut total_hits = 0u64;
    let mut covered = 0u64;
    let mut digest = 0u32;
    let mut pos_sum = 0u64;
    let shift = if rot == 0 { 0 } else { rot % nbits };
    for i in 0..m {
        let mut spun = vec![0u8; nbits];
        for p in 0..nbits {
            let from = (p + nbits - shift) % nbits;
            let k = from / 64;
            let b = from % 64;
            spun[p] = ((word(w + i * w + k) >> b) & 1) as u8;
        }
        let mut bits = 0u64;
        let mut hits = 0u64;
        let mut miss = false;
        for p in 0..nbits {
            if spun[p] == 1 {
                bits += 1;
                if base[p] == 1 {
                    hits += 1;
                    pos_sum += p as u64;
                } else {
                    miss = true;
                }
            }
        }
        for k in 0..w {
            let mut x = 0u64;
            for b in 0..64 {
                if spun[k * 64 + b] == 1 {
                    x |= 1u64 << b;
                }
            }
            digest ^= mix(x);
        }
        total_bits += bits;
        total_hits += hits;
        if !miss {
            covered += 1;
        }
    }
    Ok(Report {
        queries: m as u64,
        words: w as u64,
        rot: rot as u64,
        base_bits,
        total_bits,
        total_hits,
        covered,
        digest,
        residues: 0,
        score: bias * (total_hits as f64) + step * (pos_sum as f64),
    })
}

fn close(a: f64, b: f64) -> bool {
    (a - b).abs() <= 1e-12 * a.abs().max(b.abs()).max(1e-300)
}

fn same(a: Report, b: Report, tag: &str) {
    assert_eq!(a.queries, b.queries, "{} 查询条数不一致", tag);
    assert_eq!(a.words, b.words, "{} 字数不一致", tag);
    assert_eq!(a.rot, b.rot, "{} 旋转量不一致", tag);
    assert_eq!(a.base_bits, b.base_bits, "{} 基准置位数 {} != {}", tag, a.base_bits, b.base_bits);
    assert_eq!(a.total_bits, b.total_bits, "{} 旋转后置位数 {} != {}", tag, a.total_bits, b.total_bits);
    assert_eq!(a.total_hits, b.total_hits, "{} 命中数 {} != {}", tag, a.total_hits, b.total_hits);
    assert_eq!(a.covered, b.covered, "{} 覆盖条数 {} != {}", tag, a.covered, b.covered);
    assert_eq!(a.digest, b.digest, "{} 摘要 {:08x} != {:08x}", tag, a.digest, b.digest);
    assert!(close(a.score, b.score), "{} 得分 {} != {}", tag, a.score, b.score);
}

fn code_of(data: &[u8]) -> u32 {
    match scan_batch(data) {
        Err(c) => c as u32,
        Ok(r) => panic!("期望报错，实际返回 {:?}", r),
    }
}

// ---- 一、功能矩阵 ----

#[test]
fn zero_and_all_ones() {
    let zero = batch(3, 2, 1, 0.0, 0.0, |_i, _w| 0);
    let got = scan_batch(&zero).unwrap();
    assert_eq!(got.base_bits, 0);
    assert_eq!(got.total_bits, 0);
    assert_eq!(got.total_hits, 0);
    assert_eq!(got.covered, 3);
    assert_eq!(got.digest, 0);
    assert_eq!(got.score, 0.0);

    let ones = batch(2, 3, 1, 1.0, 1.0, |_i, _w| u64::MAX);
    let got = scan_batch(&ones).unwrap();
    assert_eq!(got.base_bits, 192);
    assert_eq!(got.total_bits, 2 * 192);
    assert_eq!(got.total_hits, 2 * 192);
    assert_eq!(got.covered, 2);
    let idx: u64 = (0..192).sum();
    assert!(close(got.score, 384.0 + idx as f64 * 2.0), "得分 {}", got.score);
    same(got, baseline(&ones).unwrap(), "全 1");
    same(got, slow_ref(&ones).unwrap(), "全 1 朴素参照");
}

#[test]
fn single_word_and_rotation() {
    // 单字里旋转量 1：0b1010 -> 0b0101
    let one = batch(1, 1, 1, 2.0, 0.5, |i, _w| {
        if i == 0 {
            0b1010
        } else {
            0b0101
        }
    });
    let got = scan_batch(&one).unwrap();
    assert_eq!(got.base_bits, 2);
    assert_eq!(got.total_bits, 2);
    assert_eq!(got.total_hits, 2);
    assert_eq!(got.covered, 1);
    same(got, baseline(&one).unwrap(), "单字旋转");
    same(got, slow_ref(&one).unwrap(), "单字旋转朴素参照");

    // 高位字：最高位循环到最低位
    let high = batch(1, 2, 1, 0.0, 1.0, |i, _w| {
        if i == 0 {
            0
        } else {
            1u64 << 63
        }
    });
    let got = scan_batch(&high).unwrap();
    assert_eq!(got.total_hits, 0);
    same(got, slow_ref(&high).unwrap(), "高位折返");

    // 旋转量 63 与 0 两个端点
    for rot in [0u32, 63] {
        let d = sparse(6, 5, rot, 8, 23 + rot as u64);
        same(scan_batch(&d).unwrap(), baseline(&d).unwrap(), "端点旋转");
        same(scan_batch(&d).unwrap(), slow_ref(&d).unwrap(), "端点旋转朴素参照");
    }
}

#[test]
fn sparse_dense_and_mix() {
    let s = sparse(16, 4, 3, 4, 7);
    same(scan_batch(&s).unwrap(), baseline(&s).unwrap(), "稀疏");
    same(scan_batch(&s).unwrap(), slow_ref(&s).unwrap(), "稀疏朴素参照");
    let mut st = 11u64;
    let d = batch(16, 4, 5, 0.25, 0.5, move |_i, _w| xorshift(&mut st));
    same(scan_batch(&d).unwrap(), baseline(&d).unwrap(), "稠密");
    same(scan_batch(&d).unwrap(), slow_ref(&d).unwrap(), "稠密朴素参照");
    let mixed = batch(8, 8, 7, -1.5, 0.125, |i, w| {
        if (i + w) % 3 == 0 {
            u64::MAX
        } else if (i + w) % 3 == 1 {
            0
        } else {
            0x8000_0000_0000_0001u64 << (i % 32)
        }
    });
    same(scan_batch(&mixed).unwrap(), slow_ref(&mixed).unwrap(), "混布");
}

#[test]
fn multi_word_carry() {
    // 跨字折返：整串全 1 旋转任意量仍是全 1
    for rot in [1u32, 17, 31, 33, 63] {
        let d = batch(2, 4, rot, 0.5, 0.5, |_i, _w| u64::MAX);
        let got = scan_batch(&d).unwrap();
        assert_eq!(got.total_bits, 2 * 256);
        assert_eq!(got.covered, 2);
        same(got, slow_ref(&d).unwrap(), "全 1 跨字");
    }
    // 单个最高位置位在多字串里循环左移 1 位应落到下一个字的最低位
    let d = batch(1, 3, 1, 0.0, 1.0, |i, w| {
        if i == 0 || w != 0 {
            0
        } else {
            1u64 << 63
        }
    });
    let got = scan_batch(&d).unwrap();
    assert_eq!(got.total_bits, 1);
    same(got, slow_ref(&d).unwrap(), "跨字搬运");
}

#[test]
fn empty_base_and_covering_queries() {
    let data = batch(4, 2, 9, 1.0, 1.0, |i, w| {
        if i == 0 || i % 2 == 0 {
            0
        } else {
            (w as u64) + 1
        }
    });
    let got = scan_batch(&data).unwrap();
    assert_eq!(got.base_bits, 0);
    assert_eq!(got.total_hits, 0);
    assert_eq!(got.covered, 2);
    same(got, slow_ref(&data).unwrap(), "基准为空");

    let cover = batch(3, 2, 4, 0.0, 1.0, |i, w| {
        if i == 0 {
            u64::MAX
        } else if i == 1 {
            0xFF
        } else if i == 2 {
            u64::MAX ^ (1u64 << w)
        } else {
            0
        }
    });
    let got = scan_batch(&cover).unwrap();
    assert_eq!(got.covered, 3);
    same(got, slow_ref(&cover).unwrap(), "覆盖关系");
}

// ---- 二、错误码 ----

#[test]
fn error_codes_are_fixed_numbers() {
    assert_eq!(Code::HeaderTooShort as u32, 40001);
    assert_eq!(Code::BadRot as u32, 40002);
    assert_eq!(Code::FlagsNotZero as u32, 40003);
    assert_eq!(Code::BadShape as u32, 40004);
    assert_eq!(Code::LengthMismatch as u32, 40005);

    assert_eq!(code_of(&[]), 40001);
    assert_eq!(code_of(&[0u8; 31]), 40001);

    let mut rot = batch(1, 1, 0, 0.0, 0.0, |_i, _w| 0);
    rot[8..12].copy_from_slice(&64u32.to_le_bytes());
    assert_eq!(code_of(&rot), 40002);

    let mut flags = batch(1, 1, 0, 0.0, 0.0, |_i, _w| 0);
    flags[15] = 1;
    assert_eq!(code_of(&flags), 40003);

    let mut w0 = batch(1, 1, 0, 0.0, 0.0, |_i, _w| 0);
    w0[4..8].copy_from_slice(&0u32.to_le_bytes());
    assert_eq!(code_of(&w0), 40004);

    let mut wbig = batch(1, 1, 0, 0.0, 0.0, |_i, _w| 0);
    wbig[4..8].copy_from_slice(&((MAX_WORDS as u32) + 1).to_le_bytes());
    assert_eq!(code_of(&wbig), 40004);

    let mut m0 = batch(1, 1, 0, 0.0, 0.0, |_i, _w| 0);
    m0[0..4].copy_from_slice(&0u32.to_le_bytes());
    assert_eq!(code_of(&m0), 40004);

    let mut mbig = batch(1, 1, 0, 0.0, 0.0, |_i, _w| 0);
    mbig[0..4].copy_from_slice(&((MAX_QUERIES as u32) + 1).to_le_bytes());
    assert_eq!(code_of(&mbig), 40004);

    let mut mb = batch(1, 1, 0, 0.0, 0.0, |_i, _w| 0);
    mb[0..4].copy_from_slice(&(((MAX_BODY_WORDS / 1) as u32) + 1).to_le_bytes());
    mb[4..8].copy_from_slice(&1u32.to_le_bytes());
    assert_eq!(code_of(&mb), 40004);

    let trunc = batch(2, 2, 0, 0.0, 0.0, |_i, _w| 3);
    assert_eq!(code_of(&trunc[..trunc.len() - 1]), 40005);
    assert_eq!(code_of(&trunc[..trunc.len() - 8]), 40005);

    let mut extra = batch(1, 1, 0, 0.0, 0.0, |_i, _w| 3);
    extra.extend_from_slice(&[0u8; 8]);
    assert_eq!(code_of(&extra), 40005);

    // 坏输入之后同一入口仍可用
    let good = batch(1, 1, 0, 0.0, 0.0, |_i, _w| 3);
    assert_eq!(scan_batch(&good).unwrap().total_bits, 2);
}

#[test]
fn residue_is_skipped() {
    let mut data = batch(2, 2, 1, 0.5, 0.5, |_i, w| (w as u64) + 7);
    let clean = scan_batch(&data).unwrap();
    data.extend_from_slice(&[1, 2, 3]);
    let got = scan_batch(&data).unwrap();
    assert_eq!(got.residues, 3);
    assert_eq!(got.total_bits, clean.total_bits);
    assert_eq!(got.digest, clean.digest);
    assert!(close(got.score, clean.score));
    let base = baseline(&data).unwrap();
    assert_eq!(got.total_hits, base.total_hits);
}

// ---- 三、精度 ----

#[test]
fn precision_on_extreme_weights() {
    // 极大偏置 2^52 加单位步长：逐项累加会把后面的 +k 全部吃掉
    let words = 128usize;
    let nbits = words * 64;
    let rot = 11u32;
    let pat = |p: usize| -> bool { p % 3 == 0 };
    let data = batch(2, words, rot, 4_503_599_627_370_496.0, 1.0, |_i, w| {
        let mut v = 0u64;
        for b in 0..64usize {
            if (w * 64 + b) % 3 == 0 {
                v |= 1u64 << b;
            }
        }
        v
    });
    let got = scan_batch(&data).unwrap();
    let mut exact_hits = 0i128;
    let mut idx = 0i128;
    for p in 0..nbits {
        if pat(p) {
            let from = (p + nbits - rot as usize) % nbits;
            if pat(from) {
                exact_hits += 1;
                idx += p as i128;
            }
        }
    }
    let want = 4_503_599_627_370_496.0f64 * (2 * exact_hits) as f64 + idx as f64 * 2.0;
    assert_eq!(got.total_hits, (2 * exact_hits) as u64);
    assert!(close(got.score, want), "偏置位图得分 {} 与精确参照 {} 不一致", got.score, want);

    // 次正规步长
    let sub = batch(1, 1, 1, 0.0, 5e-324, |i, _w| if i == 0 { 0 } else { 0xFF });
    let got = scan_batch(&sub).unwrap();
    let want = 5e-324 * (0..8).sum::<i64>() as f64;
    assert!(close(got.score, want), "次正规得分 {} 与 {} 不一致", got.score, want);

    // 1e150 尺度
    let huge = batch(4, 4, 3, 1e150, -1e140, |i, w| {
        ((i as u64 + 1) << (w % 17)) ^ 0x0F0F_0F0F_0F0F_0F0F
    });
    same(scan_batch(&huge).unwrap(), slow_ref(&huge).unwrap(), "1e150");
}

// ---- 四、资源：单次调用零堆分配 ----

#[test]
fn zero_heap_allocation() {
    let small = sparse(4, 4, 5, 4, 11);
    let big = sparse(64, 4096, 21, 16, 13);
    let (r0, m0) = measure(|| scan_batch(&small).unwrap());
    assert!(r0.queries == 4);
    assert_eq!(m0.allocs, 0, "小批量堆分配次数 {} 不是 0", m0.allocs);
    assert_eq!(m0.peak, 0, "小批量分配峰值 {} 不是 0", m0.peak);
    let (r1, m1) = measure(|| scan_batch(&big).unwrap());
    assert!(r1.queries == 64 && r1.words == 4096);
    assert_eq!(m1.allocs, 0, "大批量堆分配次数 {} 不是 0", m1.allocs);
    assert_eq!(m1.peak, 0, "大批量分配峰值 {} 不是 0", m1.peak);
}

// ---- 五、吞吐：同一份批量位图上比现状实现快 20 倍以上 ----

#[test]
fn speedup_over_baseline() {
    let data = sparse(32, 8192, 13, 16, 29);
    let t0 = Instant::now();
    let base = baseline(&data).unwrap();
    let tb = t0.elapsed().as_secs_f64();
    let mut tn = f64::INFINITY;
    let mut got = scan_batch(&data).unwrap();
    for _ in 0..3 {
        let t0 = Instant::now();
        got = scan_batch(&data).unwrap();
        let dt = t0.elapsed().as_secs_f64();
        if dt < tn {
            tn = dt;
        }
    }
    same(got, base, "性能档");
    assert!(got.total_bits > 10_000, "性能档旋转后置位数太少");
    let ratio = tb / tn.max(1e-9);
    assert!(
        ratio >= 20.0,
        "加速比 {:.2}x 未到 20x（现状 {:.3} ms，当前 {:.3} ms）",
        ratio,
        tb * 1e3,
        tn * 1e3
    );
}

// ---- 六、规模矩阵：约 4 KB / 1 MB / 4 MB 三档 ----

fn per_word_min(data: &[u8], reps: usize) -> f64 {
    let mut best = f64::INFINITY;
    for _ in 0..reps {
        let t0 = Instant::now();
        let rep = scan_batch(data).unwrap();
        let dt = t0.elapsed().as_secs_f64();
        std::hint::black_box(rep);
        let per = dt / ((rep.queries * rep.words).max(1) as f64);
        if per < best {
            best = per;
        }
    }
    best
}

#[test]
fn size_matrix() {
    for (name, queries, words, rot) in [
        ("4KB", 3usize, 16usize, 5u32),
        ("1MB", 7, 4096, 17),
        ("4MB", 15, 32768, 23),
    ] {
        let data = sparse(queries, words, rot, 16, 31);
        let t0 = Instant::now();
        let (rep, mem) = measure(|| scan_batch(&data).unwrap());
        let dt = t0.elapsed().as_secs_f64();
        assert!(rep.total_bits > 0, "{} 档旋转后置位数为 0", name);
        assert_eq!(mem.allocs, 0, "{} 档堆分配次数 {} 不是 0", name, mem.allocs);
        assert_eq!(mem.peak, 0, "{} 档分配峰值 {} 不是 0", name, mem.peak);
        assert!(dt < 0.5, "{} 档单次调用耗时 {:.3} ms 过长", name, dt * 1e3);
        println!(
            "{} bytes={} queries={} words={} set_bits={} hits={} ns_per_word={:.2} allocs={} peak={}",
            name,
            data.len(),
            rep.queries,
            rep.words,
            rep.total_bits,
            rep.total_hits,
            dt * 1e9 / ((rep.queries * rep.words).max(1) as f64),
            mem.allocs,
            mem.peak
        );
    }

    // 规模放大 10 倍：每字耗时不得上升
    let small = sparse(8, 256, 3, 16, 33);
    let big = sparse(8, 2560, 3, 16, 34);
    per_word_min(&small, 3);
    per_word_min(&big, 3);
    let s = per_word_min(&small, 15);
    let b = per_word_min(&big, 15);
    assert!(s > 0.0 && b > 0.0, "每字耗时测不出来");
    assert!(
        b <= s * 1.1,
        "规模放大 10 倍后每字耗时从 {:.2} ns 涨到 {:.2} ns",
        s * 1e9,
        b * 1e9
    );
    println!("scale10 small_ns_per_word={:.2} big_ns_per_word={:.2}", s * 1e9, b * 1e9);
}

// ---- 七、并发 ----

#[test]
fn concurrent_matches_single() {
    let blocks: Vec<Vec<u8>> = (0..4u64)
        .map(|k| sparse(8, 512, (7 + 3 * k) as u32 % 64, 8, 17 + k))
        .collect();
    let single: Vec<Report> = blocks.iter().map(|d| scan_batch(d).unwrap()).collect();
    let results: Vec<Vec<Report>> = std::thread::scope(|s| {
        let mut handles = Vec::new();
        for k in 0..8usize {
            let blocks = &blocks;
            handles.push(s.spawn(move || {
                let mut got = Vec::new();
                for r in 0..2 {
                    got.push(scan_batch(&blocks[(k + r) % blocks.len()]).unwrap());
                }
                got
            }));
        }
        handles.into_iter().map(|h| h.join().expect("线程 panic")).collect()
    });
    for (k, got) in results.into_iter().enumerate() {
        for (r, rep) in got.iter().enumerate() {
            same(*rep, single[(k + r) % single.len()], &format!("线程 {}", k));
        }
    }
    for (d, exp) in blocks.iter().zip(single.iter()) {
        same(scan_batch(d).unwrap(), *exp, "并发后复算");
    }
}
