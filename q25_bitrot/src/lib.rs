//! 跨字位旋转批量计数：现状实现与待提速的高频调用段入口。
//!
//! 批量位图布局：32 字节头（查询条数 u32、每条字数 u32、旋转量 u32、flags u32、
//! 偏置 f64、步长 f64），随后是基准位图（字数 个字，小端 u64），再随后是
//! 查询条数 条查询位图，每条同样是 字数 个字。
//!
//! 位编号 p = 字下标 × 64 + 字内位下标。每条查询位图作为一条 字数×64 位的比特串
//! 整体循环左移 旋转量 位（跨字折返），再与基准位图逐位比对。
//!
//! `scan_batch` 逐项交出：查询条数、字数、旋转量、基准置位数、旋转后置位数总和、
//! 命中数总和（旋转后与基准按位与后的置位数之和）、被基准完全覆盖的查询条数、
//! 旋转后字混合值的异或、尾部残量字节数，以及加权得分
//! `偏置 * 命中数总和 + 步长 * 命中位置编号总和`。

use std::alloc::{GlobalAlloc, Layout, System};
use std::cell::Cell;

// ---- 堆分配观测：记录本线程的新增峰值与分配次数 ----

thread_local! {
    static LIVE: Cell<isize> = const { Cell::new(0) };
    static PEAK: Cell<isize> = const { Cell::new(0) };
    static ALLOCS: Cell<u64> = const { Cell::new(0) };
}

pub struct Tracker;

unsafe impl GlobalAlloc for Tracker {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        let p = System.alloc(layout);
        if !p.is_null() {
            count();
            bump(layout.size() as isize);
        }
        p
    }

    unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
        System.dealloc(ptr, layout);
        shrink(layout.size() as isize);
    }

    unsafe fn realloc(&self, ptr: *mut u8, layout: Layout, new_size: usize) -> *mut u8 {
        let p = System.realloc(ptr, layout, new_size);
        if !p.is_null() {
            count();
            bump(new_size as isize - layout.size() as isize);
        }
        p
    }
}

fn count() {
    let _ = ALLOCS.try_with(|c| c.set(c.get() + 1));
}

fn bump(d: isize) {
    let _ = LIVE.try_with(|live| {
        let n = live.get() + d;
        live.set(n);
        let _ = PEAK.try_with(|peak| {
            if n > peak.get() {
                peak.set(n);
            }
        });
    });
}

fn shrink(d: isize) {
    let _ = LIVE.try_with(|live| live.set(live.get() - d));
}

#[global_allocator]
static GLOBAL: Tracker = Tracker;

/// 一次调用的分配记账。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Mem {
    pub peak: usize,
    pub allocs: u64,
}

/// 在闭包执行期间记录本线程的新增分配峰值与分配次数。
pub fn measure<R>(f: impl FnOnce() -> R) -> (R, Mem) {
    let base = LIVE.with(|c| c.get());
    PEAK.with(|p| p.set(base));
    ALLOCS.with(|c| c.set(0));
    let r = f();
    let peak = PEAK.with(|p| p.get());
    let allocs = ALLOCS.with(|c| c.get());
    (r, Mem { peak: (peak - base).max(0) as usize, allocs })
}

// ---- 错误码 ----

#[repr(u32)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Code {
    /// 头部不足 32 字节。
    HeaderTooShort = 40001,
    /// 旋转量超过 63。
    BadRot = 40002,
    /// flags 非零。
    FlagsNotZero = 40003,
    /// 字数为 0 或超过 65536，条数为 0 或超过 4096，或条数×字数超过 524288。
    BadShape = 40004,
    /// 主体字节数与声明不符（不足，或多出整字以上）。
    LengthMismatch = 40005,
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Report {
    pub queries: u64,
    pub words: u64,
    pub rot: u64,
    pub base_bits: u64,
    pub total_bits: u64,
    pub total_hits: u64,
    pub covered: u64,
    pub digest: u32,
    pub residues: u64,
    pub score: f64,
}

pub const MAX_WORDS: usize = 65_536;
pub const MAX_QUERIES: usize = 4_096;
pub const MAX_BODY_WORDS: usize = 524_288;

/// 位编号平面的掩码：第 p 个掩码里，位置 j 的 bit p 为 1 的那些位被置位。
pub const fn plane_mask(p: u32) -> u64 {
    let mut j = 0u32;
    let mut m = 0u64;
    while j < 64 {
        if (j >> p) & 1 == 1 {
            m |= 1u64 << j;
        }
        j += 1;
    }
    m
}

pub static PLANES: [u64; 6] = [
    plane_mask(0),
    plane_mask(1),
    plane_mask(2),
    plane_mask(3),
    plane_mask(4),
    plane_mask(5),
];

/// 字混合值，`digest` 就是各查询字混合值的异或。
pub fn mix(w: u64) -> u32 {
    let mut x = w ^ (w >> 33);
    x = x.wrapping_mul(0xff51_afd7_ed55_8ccd);
    x ^= x >> 33;
    x = x.wrapping_mul(0xc4ce_b9fe_1a85_ec53);
    ((x ^ (x >> 33)) & 0xFFFF_FFFF) as u32
}

fn word_at(body: &[u8], idx: usize) -> u64 {
    let mut b = [0u8; 8];
    b.copy_from_slice(&body[idx * 8..idx * 8 + 8]);
    u64::from_le_bytes(b)
}

fn header(data: &[u8]) -> Result<(usize, usize, u32, f64, f64, usize), Code> {
    if data.len() < 32 {
        return Err(Code::HeaderTooShort);
    }
    let m = u32::from_le_bytes([data[0], data[1], data[2], data[3]]) as usize;
    let w = u32::from_le_bytes([data[4], data[5], data[6], data[7]]) as usize;
    let rot = u32::from_le_bytes([data[8], data[9], data[10], data[11]]);
    let flags = u32::from_le_bytes([data[12], data[13], data[14], data[15]]);
    if rot > 63 {
        return Err(Code::BadRot);
    }
    if flags != 0 {
        return Err(Code::FlagsNotZero);
    }
    if w == 0 || w > MAX_WORDS || m == 0 || m > MAX_QUERIES || m * w > MAX_BODY_WORDS {
        return Err(Code::BadShape);
    }
    let bias = f64::from_le_bytes([
        data[16], data[17], data[18], data[19], data[20], data[21], data[22], data[23],
    ]);
    let step = f64::from_le_bytes([
        data[24], data[25], data[26], data[27], data[28], data[29], data[30], data[31],
    ]);
    let need = 32 + (m + 1) * w * 8;
    if data.len() < need {
        return Err(Code::LengthMismatch);
    }
    let extra = data.len() - need;
    if extra >= 8 {
        return Err(Code::LengthMismatch);
    }
    Ok((m, w, rot, bias, step, extra))
}

/// 现状实现：逐位摊平、逐位搬移旋转后的位，再铺成二维网格二次归集。
pub fn baseline(data: &[u8]) -> Result<Report, Code> {
    let (m, w, rot, bias, step, residues) = header(data)?;
    let body = &data[32..];
    let nbits = w * 64;
    let mut base: Vec<u8> = Vec::with_capacity(nbits);
    for k in 0..w {
        let word = word_at(body, k);
        for b in 0..64usize {
            base.push(((word >> b) & 1) as u8);
        }
    }
    let stride = w * 8;
    let mut rows: Vec<Vec<(u32, f64)>> = Vec::with_capacity(m);
    for i in 0..m {
        let off = stride + i * stride;
        let mut bits = vec![0u8; nbits];
        for k in 0..w {
            let word = word_at(body, off / 8 + k);
            for b in 0..64usize {
                bits[k * 64 + b] = ((word >> b) & 1) as u8;
            }
        }
        let mut spun = vec![0u8; nbits];
        for p in 0..nbits {
            let from = (p + nbits - (rot as usize % nbits)) % nbits;
            spun[p] = bits[from];
        }
        let mut row: Vec<(u32, f64)> = Vec::new();
        for p in 0..nbits {
            if spun[p] == 1 && base[p] == 1 {
                row.push((p as u32, bias + (p as f64) * step));
            }
        }
        rows.push(row);
    }
    let base_bits = base.iter().filter(|v| **v == 1).count() as u64;
    let mut total_bits = 0u64;
    let mut total_hits = 0u64;
    let mut covered = 0u64;
    let mut digest = 0u32;
    let mut acc = 0.0f64;
    let mut comp = 0.0f64;
    for i in 0..m {
        let off = (stride + i * stride) / 8;
        let mut hits = 0u64;
        let mut miss = false;
        let mut qbits = vec![0u8; nbits];
        for k in 0..w {
            let word = word_at(body, off + k);
            for b in 0..64usize {
                qbits[k * 64 + b] = ((word >> b) & 1) as u8;
            }
        }
        let mut spun = vec![0u8; nbits];
        for p in 0..nbits {
            let from = (p + nbits - (rot as usize % nbits)) % nbits;
            spun[p] = qbits[from];
        }
        let mut wsum = 0u64;
        for k in 0..w {
            let mut word = 0u64;
            for b in 0..64usize {
                if spun[k * 64 + b] == 1 {
                    word |= 1u64 << b;
                    wsum += 1;
                }
            }
            digest ^= mix(word);
        }
        total_bits += wsum;
        for p in 0..nbits {
            if spun[p] == 1 {
                if base[p] == 1 {
                    hits += 1;
                } else {
                    miss = true;
                }
            }
        }
        total_hits += hits;
        if !miss {
            covered += 1;
        }
        for &(pos, val) in rows[i].iter() {
            if base[pos as usize] == 1 {
                let t = acc + val;
                if acc.abs() >= val.abs() {
                    comp += (acc - t) + val;
                } else {
                    comp += (val - t) + acc;
                }
                acc = t;
            }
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
        residues: residues as u64,
        score: acc + comp,
    })
}

// ---- 待实现 ----

/// 逐项返回基准位图与旋转后查询位图的统计量与加权得分；错误码见 Code。
///
/// 字级实现：旋转量 ≤ 63，故跨字偏移恒为 0，旋转后第 k 字只由查询第 k 字与
/// 第 (k+w-1) mod w 字拼出；全程无堆分配、无可变全局状态，可并发重入。
pub fn scan_batch(data: &[u8]) -> Result<Report, Code> {
    let (m, w, rot, bias, step, residues) = header(data)?;
    let body = &data[32..];
    let s = rot; // 0..=63

    let mut base_bits = 0u64;
    for k in 0..w {
        base_bits += word_at(body, k).count_ones() as u64;
    }

    let mut total_bits = 0u64;
    let mut total_hits = 0u64;
    let mut covered = 0u64;
    let mut digest = 0u32;
    let mut pos_sum = 0u64; // 命中位置编号总和（精确整数，≤ 2^42 量级）

    for i in 0..m {
        let qoff = (i + 1) * w;
        let mut miss = false;
        // 旋转后第 k 字的低 s 位来自查询第 (k+w-1) mod w 字的高 s 位。
        let mut prev = word_at(body, qoff + w - 1);
        for k in 0..w {
            let cur = word_at(body, qoff + k);
            let spun = if s == 0 {
                cur
            } else {
                (cur << s) | (prev >> (64 - s))
            };
            prev = cur;
            let bw = word_at(body, k);
            let hit = spun & bw;
            total_bits += spun.count_ones() as u64;
            let h = hit.count_ones() as u64;
            total_hits += h;
            if spun & !bw != 0 {
                miss = true;
            }
            digest ^= mix(spun);
            // 命中位编号和：按位编号平面拆成 6 次 popcount，分支无关。
            let mut idx_sum = 0u64;
            for p in 0..6u32 {
                idx_sum += (1u64 << p) * (hit & PLANES[p as usize]).count_ones() as u64;
            }
            pos_sum += 64 * k as u64 * h + idx_sum;
        }
        if !miss {
            covered += 1;
        }
    }

    // 命中位置编号总和为精确整数；该式与整数精确参照的相对误差 ≤ 数次舍入。
    let score = bias * (total_hits as f64) + step * (pos_sum as f64);
    Ok(Report {
        queries: m as u64,
        words: w as u64,
        rot: rot as u64,
        base_bits,
        total_bits,
        total_hits,
        covered,
        digest,
        residues: residues as u64,
        score,
    })
}
