use std::time::Instant;

use q25_bitrot::{baseline, measure, scan_batch};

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

fn main() {
    let queries = 15usize;
    let words = 32768usize;
    let rot = 23u32;
    let mut st = 29u64 | 1;
    let data = batch(queries, words, rot, 0.5, 0.25, move |_i, _w| {
        let mut word = 0u64;
        for _b in 0..4 {
            word |= 1u64 << (xorshift(&mut st) % 64);
        }
        word
    });

    let t0 = Instant::now();
    let base = baseline(&data).unwrap();
    let tb = t0.elapsed().as_secs_f64();

    let mut tn = f64::INFINITY;
    let mut peak = 0usize;
    let mut allocs = 0u64;
    for _ in 0..3 {
        let t0 = Instant::now();
        let (rep, mem) = measure(|| scan_batch(&data).unwrap());
        let dt = t0.elapsed().as_secs_f64();
        if dt < tn {
            tn = dt;
        }
        peak = mem.peak;
        allocs = mem.allocs;
        std::hint::black_box(rep);
    }
    println!(
        "bitrot bytes={} queries={} words={} rot={} base_ms={:.3} scan_ms={:.3} ns_per_word={:.2}",
        data.len(),
        queries,
        words,
        rot,
        tb * 1e3,
        tn * 1e3,
        tn * 1e9 / ((queries * words) as f64)
    );
    println!(
        "bitrot ratio={:.2}x peak_extra={} B allocs={} hits={} score={:.17e}",
        tb / tn.max(1e-9),
        peak,
        allocs,
        base.total_hits,
        base.score
    );
}
