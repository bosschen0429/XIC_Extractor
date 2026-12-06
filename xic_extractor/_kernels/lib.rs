use std::cmp::Ordering;
use std::slice;

fn median(v: &mut [f64]) -> f64 {
    let n = v.len();
    let (left, center, _) =
        v.select_nth_unstable_by(n / 2, |a, b| a.partial_cmp(b).unwrap_or(Ordering::Equal));
    if n % 2 == 1 {
        *center
    } else {
        (left.iter().copied().fold(f64::NEG_INFINITY, f64::max) + *center) / 2.0
    }
}

#[no_mangle]
pub unsafe extern "C" fn short_mad(
    rt: *const f64,
    y: *const f64,
    n: usize,
    factor: f64,
    out: *mut f64,
) -> i32 {
    if n < 3 {
        return 0;
    }
    let times = slice::from_raw_parts(rt, n);
    let signal = slice::from_raw_parts(y, n);
    if !times.iter().chain(signal).all(|x| x.is_finite()) || times.windows(2).any(|p| p[1] <= p[0])
    {
        return 0;
    }
    let mut residuals = Vec::with_capacity(n - 2);
    for i in 1..n - 1 {
        let w = (times[i + 1] - times[i]) / (times[i + 1] - times[i - 1]);
        let q = 1.0 - w;
        let residual =
            (w * signal[i - 1] + q * signal[i + 1] - signal[i]) / (1.0 + w * w + q * q).sqrt();
        if !residual.is_finite() {
            return -1;
        }
        residuals.push(residual);
    }
    let m = median(&mut residuals);
    for x in &mut residuals {
        *x = (*x - m).abs();
        if !x.is_finite() {
            return -1;
        }
    }
    let z = median(&mut residuals) * factor;
    if !z.is_finite() {
        return -1;
    }
    *out = z;
    1
}

#[no_mangle]
pub unsafe extern "C" fn gather(
    mz: *const f64,
    intensity: *const f64,
    scan: *const u32,
    n: usize,
    offsets: *const i64,
    tiles: usize,
    tile_size: usize,
    a: usize,
    b: usize,
    low: f64,
    high: f64,
    out: *mut f64,
) -> bool {
    if a >= b
        || tile_size == 0
        || (b - 1) / tile_size >= tiles
        || !low.is_finite()
        || !high.is_finite()
        || low > high
    {
        return false;
    }
    let mz = slice::from_raw_parts(mz, n);
    let intensity = slice::from_raw_parts(intensity, n);
    let scan = slice::from_raw_parts(scan, n);
    let offsets = slice::from_raw_parts(offsets, tiles + 1);
    let out = slice::from_raw_parts_mut(out, b - a);
    let mut paired = vec![false; b - a];
    for tile in a / tile_size..=(b - 1) / tile_size {
        let p = offsets[tile] as usize;
        let z = offsets[tile + 1] as usize;
        if p > z || z > n {
            return false;
        }
        let masses = &mz[p..z];
        let first = p + masses.partition_point(|m| *m < low);
        let stop = p + masses.partition_point(|m| *m <= high);
        // Positive restored intensities only. Delegate three or more hits to NumPy
        // so its scan-local reduction order remains the sole dense-sum definition.
        for j in first..stop {
            let s = scan[j] as usize;
            if s >= a && s < b {
                let i = s - a;
                if out[i] != 0.0 {
                    if paired[i] {
                        return false;
                    }
                    paired[i] = true;
                }
                out[i] += intensity[j];
            }
        }
    }
    true
}
