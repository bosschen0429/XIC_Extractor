use std::cmp::Ordering;
use std::slice;

/// Bump with `_ABI_VERSION` in `measurement_kernels.py` whenever an exported
/// function's parameters, return value or their meaning changes.
const ABI_VERSION: u32 = 3;

#[no_mangle]
pub extern "C" fn abi_version() -> u32 {
    ABI_VERSION
}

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

/// Robust local linear fit; returns -1 to use the SVD-based fallback.
#[no_mangle]
pub unsafe extern "C" fn fit_rt_trajectory(
    offsets: *const f64,
    values: *const f64,
    n: usize,
    scale_floor: f64,
    tolerance: f64,
    half_window: f64,
    out: *mut f64,
) -> i32 {
    if n == 0 {
        return -1;
    }
    let offsets = slice::from_raw_parts(offsets, n);
    let values = slice::from_raw_parts(values, n);
    if offsets.iter().chain(values).any(|v| !v.is_finite()) {
        return -1;
    }
    // The usual neighborhood is small, but keep the same fit for larger inputs.
    let mut workspace = [0.0; 12 * 5];
    let mut large;
    let work = if n <= 12 {
        &mut workspace[..n * 5]
    } else {
        large = vec![0.0; n * 5];
        &mut large
    };
    let (x, work) = work.split_at_mut(n);
    let (kernel, work) = work.split_at_mut(n);
    let (weights, work) = work.split_at_mut(n);
    let (residuals, scratch) = work.split_at_mut(n);
    let mean = offsets.iter().sum::<f64>() / n as f64;
    let spread = (offsets.iter().map(|t| (t - mean).powi(2)).sum::<f64>() / n as f64).sqrt();
    if n < 3 || spread < 1e-10 {
        scratch.copy_from_slice(values);
        *out = median(scratch);
        return 0;
    }
    let low = offsets.iter().copied().fold(f64::INFINITY, f64::min);
    let high = offsets.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let reach = low.abs().max(high.abs()).max(1e-10);
    for i in 0..n {
        x[i] = offsets[i] / spread;
        kernel[i] = (1.0 / (1.0 + offsets[i].abs() / reach)).powi(2);
        weights[i] = kernel[i];
    }
    let (mut intercept, mut slope, mut scale, mut leverage) = (0.0, 0.0, 0.0, 0.0);
    for _ in 0..80 {
        let (mut s00, mut s01, mut s11, mut sy0, mut sy1) = (0.0, 0.0, 0.0, 0.0, 0.0);
        for i in 0..n {
            let wx = weights[i] * x[i];
            s00 += weights[i];
            s01 += wx;
            s11 += wx * x[i];
            sy0 += weights[i] * values[i];
            sy1 += wx * values[i];
        }
        let det = s00 * s11 - s01 * s01;
        if !det.is_finite() || det <= 1e-12 * (s00 + s11).powi(2) {
            return -1;
        }
        let next_intercept = (s11 * sy0 - s01 * sy1) / det;
        let next_slope = (s00 * sy1 - s01 * sy0) / det;
        if !(next_intercept.is_finite() && next_slope.is_finite()) {
            return -1;
        }
        for i in 0..n {
            residuals[i] = values[i] - (next_intercept + next_slope * x[i]);
        }
        scratch.copy_from_slice(residuals);
        let center = median(scratch);
        for i in 0..n {
            scratch[i] = (residuals[i] - center).abs();
        }
        scale = scale_floor.max(1.4826 * median(scratch));
        let converged = (next_intercept - intercept)
            .abs()
            .max((next_slope - slope).abs())
            < tolerance;
        (intercept, slope, leverage) = (next_intercept, next_slope, s11 / det);
        if converged {
            break;
        }
        for i in 0..n {
            weights[i] = kernel[i] * (1.345 * scale / residuals[i].abs().max(1e-12)).min(1.0);
        }
    }
    if (low > 0.0 || high < 0.0) && scale * (1.0 + leverage).sqrt() > half_window {
        *out = intercept + slope * low.max(0.0).min(high) / spread;
        return 1;
    }
    *out = intercept;
    0
}

// Real Givens rotation for two entries of a band with a finite squared norm.
#[inline]
fn rotate(a: f64, b: f64) -> (f64, f64, f64) {
    if b == 0.0 {
        return (a, 1.0, 0.0);
    }
    let norm = (a * a + b * b).sqrt();
    (norm, a / norm, b / norm)
}

/// Solve the SPD pentadiagonal normal system W + D^T D in scan order.
#[no_mangle]
pub unsafe extern "C" fn asls_rt_baseline(
    rt: *const f64,
    values: *const f64,
    n: usize,
    lam: f64,
    p: f64,
    n_iter: usize,
    out: *mut f64,
) -> bool {
    if n < 3 || n_iter == 0 {
        return false;
    }
    let rt = slice::from_raw_parts(rt, n);
    let values = slice::from_raw_parts(values, n);
    let out = slice::from_raw_parts_mut(out, n);
    let spacing: Vec<_> = rt.windows(2).map(|t| t[1] - t[0]).collect();
    if spacing.iter().any(|d| !d.is_finite() || *d <= 0.0) {
        return false;
    }
    let mut widths = Vec::with_capacity(n);
    widths.push(spacing[0] / 2.0);
    widths.extend(spacing.windows(2).map(|d| (d[0] + d[1]) / 2.0));
    widths.push(spacing[n - 2] / 2.0);
    if widths.iter().any(|d| !d.is_finite() || *d <= 0.0) {
        return false;
    }
    let scale = median(&mut widths.clone());
    let mut curvature = vec![[0.0; 3]; n];
    for i in 0..n - 2 {
        let (left, right) = (spacing[i], spacing[i + 1]);
        let derivative_scale = 2.0 / (left + right);
        let weight = (lam * widths[i + 1] / scale).sqrt();
        curvature[i] = [
            weight * (derivative_scale / left),
            weight * (-derivative_scale * (1.0 / left + 1.0 / right)),
            weight * (derivative_scale / right),
        ];
    }
    let mut upper = vec![[0.0; 3]; n];
    let mut weights = vec![1.0; n];
    for _ in 0..n_iter {
        // Square-root Cholesky: triangularize [sqrt(W); D] in scan order
        // rather than subtracting large, nearly equal pivots in D^T D.
        // R^T R = W + D^T D, and the same rotations produce the RHS for R.
        let (mut l0, mut l1, mut next_l0) = (0.0, 0.0, 0.0);
        let (mut rhs0, mut rhs1) = (0.0, 0.0);
        for i in 0..n {
            let data = (widths[i] * weights[i] / scale).sqrt();
            let (pivot, c, s) = rotate(l0, data);
            let target = data * values[i];
            let (next, cn, sn) = rotate(next_l0, -s * l1);
            rhs1 = cn * rhs1 + sn * (c * target - s * rhs0);
            rhs0 = c * rhs0 + s * target;
            l1 *= c;

            let [d0, d1, d2] = curvature[i];
            let (diag, c, s) = rotate(pivot, d0);
            if !diag.is_finite() || diag <= 0.0 {
                return false;
            }
            upper[i] = [diag, c * l1 + s * d1, s * d2];
            out[i] = c * rhs0;
            let (next, cn, sn) = rotate(next, c * d1 - s * l1);
            let remaining = c * d2;
            let next_rhs = -s * rhs0;
            (l0, l1, next_l0) = (next, sn * remaining, (cn * remaining).abs());
            let sign = if cn * remaining < 0.0 { -1.0 } else { 1.0 };
            (rhs0, rhs1) = (
                cn * rhs1 + sn * next_rhs,
                sign * (cn * next_rhs - sn * rhs1),
            );
        }
        let mut changed = false;
        for i in (0..n).rev() {
            let [diag, l1, l2] = upper[i];
            let mut rhs = out[i];
            if i + 2 < n {
                rhs -= l2 * out[i + 2];
            }
            if i + 1 < n {
                rhs -= l1 * out[i + 1];
            }
            let baseline = rhs / diag;
            if !baseline.is_finite() {
                return false;
            }
            out[i] = baseline;
            let weight = if values[i] > baseline { p } else { 1.0 - p };
            changed |= weights[i] != weight;
            weights[i] = weight;
        }
        if !changed {
            break;
        }
    }
    true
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

/// Mark scans whose flattened products could contain a Discovery event.
/// Keep both recorded references (even a coalesced mono) and a widened envelope
/// of the direct windows and isolation-inferred window. Python owns admission.
#[no_mangle]
pub unsafe extern "C" fn screen_nl(
    masses: *const f64,
    intensities: *const f64,
    offsets: *const i32,
    n_products: usize,
    precursors: *const f64,
    monos: *const f64,
    widths: *const f64,
    isolation_offsets: *const f64,
    base_peaks: *const f64,
    n_scans: usize,
    losses: *const f64,
    n_losses: usize,
    max_radius: f64,
    search_ppm: f64,
    loss_ppm: f64,
    intensity_ratio: f64,
    admitted: *mut u8,
) -> bool {
    if n_scans == 0 {
        return true;
    }
    let admitted = slice::from_raw_parts_mut(admitted, n_scans);
    if n_products == 0 || n_losses == 0 {
        admitted.fill(0);
        return true;
    }
    let masses = slice::from_raw_parts(masses, n_products);
    let intensities = slice::from_raw_parts(intensities, n_products);
    let offsets = slice::from_raw_parts(offsets, n_scans + 1);
    let precursors = slice::from_raw_parts(precursors, n_scans);
    let monos = slice::from_raw_parts(monos, n_scans);
    let widths = slice::from_raw_parts(widths, n_scans);
    let isolation_offsets = slice::from_raw_parts(isolation_offsets, n_scans);
    let base_peaks = slice::from_raw_parts(base_peaks, n_scans);
    let losses = slice::from_raw_parts(losses, n_losses);
    for i in 0..n_scans {
        if admitted[i] == 0 {
            continue;
        }
        let start = offsets[i] as usize;
        let end = offsets[i + 1] as usize;
        if start > end || end > n_products {
            return false;
        }
        let base = base_peaks[i];
        let floor = base * intensity_ratio;
        let precursor = precursors[i];
        let offset = isolation_offsets[i];
        let center = precursor + if offset.is_nan() { 0.0 } else { offset };
        let radius = max_radius.min(widths[i] / 2.0);
        admitted[i] = u8::from(
            base > 0.0
                && losses.iter().any(|&loss| {
                    let mut low = (center - radius) - loss;
                    let mut high = (center + radius) - loss;
                    // Allow for cancellation at either end of the inferred interval.
                    let mut slack = 8.0 * f64::EPSILON * (center.abs() + radius.abs() + loss);
                    for reference in [precursor, monos[i]] {
                        let product = reference - loss;
                        if product > 0.0 {
                            let ppm = search_ppm.max(2.0 * reference * loss_ppm / product);
                            // At extreme ppm, leave the decision entirely to Python.
                            if ppm >= 500_000.0 {
                                return true;
                            }
                            let fraction = (ppm + 1e-5) * 1e-6;
                            low = low.min(product - product * fraction);
                            high = high.max(product / (1.0 - fraction));
                            slack = slack.max(8.0 * f64::EPSILON * reference);
                        }
                    }
                    (start..end).any(|j| {
                        masses[j] >= low - slack
                            && masses[j] <= high + slack
                            && intensities[j] >= floor
                    })
                }),
        );
    }
    true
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

fn minimum_index(a: &[f64]) -> usize {
    let mut k = 0;
    for i in 1..a.len() {
        if a[i] < a[k] {
            k = i;
        }
    }
    k
}

fn maximum(a: &[f64]) -> f64 {
    a.iter().copied().fold(f64::NEG_INFINITY, f64::max)
}

fn detection_gaps(
    rt: &[f64],
    raw: &[f64],
    envelope: &[f64],
    resolution: f64,
    fraction: f64,
) -> Vec<usize> {
    let mut gaps = Vec::new();
    let mut previous = None;
    let mut i = 0;
    while i < raw.len() {
        if raw[i] <= 0.0 {
            i += 1;
            continue;
        }
        let start = i;
        while i < raw.len() && raw[i] > 0.0 {
            i += 1;
        }
        if let Some((left, gap)) = previous {
            if gap - left >= 2
                && start - gap >= 2
                && i - start >= 2
                && rt[start] - rt[gap - 1] >= resolution
                && raw[gap - 1] < maximum(&raw[left..gap])
                && raw[start] < maximum(&raw[start..i])
            {
                let cut = gap + minimum_index(&envelope[gap..start]);
                if envelope[cut]
                    <= fraction * maximum(&envelope[left..gap]).min(maximum(&envelope[start..i]))
                {
                    gaps.push(cut);
                }
            }
        }
        previous = Some((start, i));
    }
    gaps
}

fn deepest_valley(
    times: &[f64],
    values: &[f64],
    fraction: f64,
    duration: f64,
    noise_scale: f64,
    mad_factor: f64,
) -> Result<Option<(usize, usize)>, ()> {
    let n = values.len();
    if n < 6 {
        return Ok(None);
    }
    let mut sigma = 0.0;
    if unsafe { short_mad(times.as_ptr(), values.as_ptr(), n, mad_factor, &mut sigma) } < 0 {
        return Err(());
    }
    let mut right_max = values.to_vec();
    for i in (0..n - 1).rev() {
        right_max[i] = right_max[i].max(right_max[i + 1]);
    }
    let mut best = None;
    let mut depth = f64::NEG_INFINITY;
    let mut i = 1;
    let mut left_peak = values[0];
    while i < n - 1 {
        left_peak = left_peak.max(values[i - 1]);
        let minor = left_peak.min(right_max[i + 1]);
        let threshold = (minor - noise_scale * sigma).min(fraction * minor);
        if values[i] > threshold {
            i += 1;
            continue;
        }
        let mut first = i;
        while first > 0 && values[first - 1] <= threshold {
            first -= 1;
        }
        while i < n - 1 && values[i + 1] <= threshold {
            i += 1;
        }
        let last = i;
        i += 1;
        if last == first || first == 0 || last == n - 1 || times[last] - times[first] < duration {
            continue;
        }
        let mut l = first - 1;
        while l > 0 && values[l - 1] > threshold {
            l -= 1;
        }
        let mut r = last + 1;
        while r < n - 1 && values[r + 1] > threshold {
            r += 1;
        }
        let right_peak = right_max[last + 1];
        if (first - l < 2 && left_peak <= right_peak)
            || (r - last < 2 && right_peak <= left_peak)
            || (l > 1 && values[l - 2] > threshold)
            || (r < n - 2 && values[r + 2] > threshold)
        {
            continue;
        }
        let score = minor
            - values[first..=last]
                .iter()
                .copied()
                .fold(f64::INFINITY, f64::min);
        if score > depth || (score == depth && best.is_some_and(|(prior, _)| first < prior)) {
            depth = score;
            best = Some((first, last));
        }
    }
    Ok(best)
}

/// Interior cuts, negative for a non-detection gap and positive for an acquired valley.
#[no_mangle]
pub unsafe extern "C" fn valley_cuts(
    rt: *const f64,
    raw: *const f64,
    env: *const f64,
    res: *const f64,
    n: usize,
    resolution: f64,
    fraction: f64,
    duration: f64,
    noise_scale: f64,
    mad_factor: f64,
    out: *mut isize,
) -> isize {
    let (rt, raw, env, res) = (
        slice::from_raw_parts(rt, n),
        slice::from_raw_parts(raw, n),
        slice::from_raw_parts(env, n),
        slice::from_raw_parts(res, n),
    );
    if !raw.iter().chain(env).chain(res).all(|v| v.is_finite())
        || !resolution.is_finite()
        || !(0.0..1.0).contains(&fraction)
    {
        return -1;
    }
    let mut cuts = Vec::new();
    let mut start = 0;
    for end in detection_gaps(rt, raw, env, resolution, fraction)
        .into_iter()
        .chain(std::iter::once(n))
    {
        let indices: Vec<_> = (start..end).filter(|&i| raw[i] > 0.0).collect();
        if indices.len() >= 6 {
            let times: Vec<_> = indices.iter().map(|&i| rt[i]).collect();
            let vals: Vec<_> = indices.iter().map(|&i| raw[i]).collect();
            let mut pending = vec![(0, indices.len())];
            while let Some((a, b)) = pending.pop() {
                match deepest_valley(
                    &times[a..b],
                    &vals[a..b],
                    fraction,
                    duration,
                    noise_scale,
                    mad_factor,
                ) {
                    Err(()) => return -1,
                    Ok(None) => (),
                    Ok(Some((l, r))) => {
                        let (first, last) = (indices[a + l], indices[a + r]);
                        let cut = first + minimum_index(&res[first..=last]);
                        cuts.push(cut as isize);
                        let inside = &indices[a + l..=a + r];
                        pending.push((a, a + l + inside.partition_point(|&i| i < cut)));
                        pending.push((a + l + inside.partition_point(|&i| i <= cut), b));
                    }
                }
            }
        }
        if end < n {
            cuts.push(-(end as isize));
        }
        start = end;
    }
    cuts.sort_unstable_by_key(|v| v.unsigned_abs());
    std::ptr::copy_nonoverlapping(cuts.as_ptr(), out, cuts.len());
    cuts.len() as isize
}

/// Locate and measure the primary island on an ordered, finite local shape trace.
/// Unordered or missing samples are handled by the NumPy filtering/sorting path.
#[no_mangle]
pub unsafe extern "C" fn primary_island(
    rt: *const f64,
    raw: *const f64,
    n: usize,
    half: f64,
    bounds: *mut usize,
    edges: *mut f64,
) -> bool {
    let (rt, raw) = (slice::from_raw_parts(rt, n), slice::from_raw_parts(raw, n));
    if !rt.iter().chain(raw).all(|x| x.is_finite()) || rt.windows(2).any(|w| w[0] >= w[1]) {
        return false;
    }
    let start = rt.partition_point(|&v| v < -half);
    let end = rt.partition_point(|&v| v <= half);
    let mut left = start;
    let mut right = end;
    let mut count = 0;
    if end - start >= 3 {
        let mut apex = start;
        for i in start + 1..end {
            if rt[i].abs() < rt[apex].abs() {
                apex = i;
            }
        }
        if raw[apex] > 0.0 {
            left = apex;
            right = apex + 1;
            while left > start && raw[left - 1] > 0.0 {
                left -= 1;
            }
            while right < end && raw[right] > 0.0 {
                right += 1;
            }
            let top = maximum(&raw[left..right]);
            let threshold = 0.5 * top;
            count = raw[left..right].iter().filter(|&&v| v >= threshold).count();
            if threshold == 0.0 {
                count += left - start + end - right;
            }
            *edges = if left == start { raw[start] / top } else { 0.0 };
            *edges.add(1) = if right == end {
                raw[end - 1] / top
            } else {
                0.0
            };
        }
    }
    slice::from_raw_parts_mut(bounds, 5).copy_from_slice(&[start, end, left, right, count]);
    true
}

fn prominence_bases(signal: &[f64], i: usize) -> (usize, usize) {
    let mut left = i;
    let mut right = i;
    let mut j = i;
    while j > 0 && signal[j - 1] <= signal[i] {
        j -= 1;
        if signal[j] < signal[left] {
            left = j;
        }
    }
    j = i;
    while j + 1 < signal.len() && signal[j + 1] <= signal[i] {
        j += 1;
        if signal[j] < signal[right] {
            right = j;
        }
    }
    (left, right)
}

/// Plateau midpoints, endpoint maxima and noise-supported seeds on one context.
#[no_mangle]
pub unsafe extern "C" fn apex_seeds(
    rt: *const f64,
    raw: *const f64,
    signal: *const f64,
    n: usize,
    min_height: f64,
    fraction: f64,
    noise_scale: f64,
    clear_fraction: f64,
    mad_factor: f64,
    out: *mut usize,
) -> isize {
    let (rt, raw, s) = (
        slice::from_raw_parts(rt, n),
        slice::from_raw_parts(raw, n),
        slice::from_raw_parts(signal, n),
    );
    if n < 2 || !s.iter().all(|v| v.is_finite()) {
        return -1;
    }
    let mut peaks = Vec::new();
    if s[0] > s[1] {
        peaks.push(0);
    }
    let mut i = 1;
    while i < n - 1 {
        if s[i] > s[i - 1] {
            let first = i;
            while i < n - 1 && s[i + 1] == s[first] {
                i += 1;
            }
            if i < n - 1 && s[i] > s[i + 1] {
                peaks.push(first + (i - first) / 2);
            }
        }
        i += 1;
    }
    if s[n - 1] > s[n - 2] {
        peaks.push(n - 1);
    }
    if peaks.is_empty() {
        let mut top = 0;
        for j in 1..n {
            if s[j] > s[top] {
                top = j;
            }
        }
        peaks.push(top);
    }
    let noise = |left: usize, right: usize| {
        let mut result = 0.0;
        if short_mad(
            rt.as_ptr().add(left),
            raw.as_ptr().add(left),
            right - left + 1,
            mad_factor,
            &mut result,
        ) < 0
        {
            None
        } else {
            Some(result)
        }
    };
    let mut candidates = Vec::new();
    for p in peaks {
        if s[p] < min_height {
            continue;
        }
        let endpoint = p == 0 || p == n - 1;
        let (left, right) = if !endpoint && (fraction > 0.0 || noise_scale > 0.0) {
            prominence_bases(s, p)
        } else {
            (p, p)
        };
        let prominence = s[p] - s[left].max(s[right]);
        if !endpoint && fraction > 0.0 && prominence < fraction * s[p] {
            continue;
        }
        candidates.push((p, prominence, left, right));
    }
    let mut start = 0;
    let mut count = 0;
    let mut supported = Vec::new();
    let mut prev_clear = true;
    for (k, &(p, prominence, left, right)) in candidates.iter().enumerate() {
        let next_clear = if k + 1 < candidates.len() {
            let q = candidates[k + 1].0;
            let height = s[p].min(s[q]);
            let valley = s[p + minimum_index(&s[p..=q])];
            (if height <= 0.0 { 0.0 } else { valley / height }) <= clear_fraction
        } else {
            true
        };
        let endpoint = p == 0 || p == n - 1;
        let mut ok = false;
        if noise_scale > 0.0 && !endpoint {
            let Some(mut sigma) = noise(left, right) else {
                return -1;
            };
            for (neighbor, clear) in [(k.checked_sub(1), prev_clear), (Some(k + 1), next_clear)] {
                if let Some(&(q, ..)) = neighbor.and_then(|j| candidates.get(j)) {
                    if !clear && s[q] > s[p] {
                        let Some(extra) = noise(p.min(q), p.max(q)) else {
                            return -1;
                        };
                        sigma = sigma.max(extra);
                    }
                }
            }
            ok = prominence >= noise_scale * sigma;
        }
        supported.push(ok);
        if next_clear || k + 1 == candidates.len() {
            let any = supported.iter().any(|&v| v);
            for (&(idx, ..), &keep) in candidates[start..=k].iter().zip(&supported) {
                if !any || keep || idx == 0 || idx == n - 1 {
                    *out.add(count) = idx;
                    count += 1;
                }
            }
            start = k + 1;
            supported.clear();
        }
        prev_clear = next_clear;
    }
    count as isize
}

/// Mark the centroids of one mass-ordered scan that have another centroid
/// within `fraction` of their own m/z plus any of `deltas`.
#[no_mangle]
pub unsafe extern "C" fn mark_partnered(
    masses: *const f64,
    n: usize,
    deltas: *const f64,
    n_deltas: usize,
    fraction: f64,
    marked: *mut u8,
) {
    if n == 0 {
        return;
    }
    let masses = slice::from_raw_parts(masses, n);
    let marked = slice::from_raw_parts_mut(marked, n);
    marked.fill(0);
    if n_deltas == 0 {
        return;
    }
    for &delta in slice::from_raw_parts(deltas, n_deltas) {
        let mut near = 0;
        for i in 0..n {
            let target = masses[i] + delta;
            while near < n && masses[near] < target * (1.0 - fraction) {
                near += 1;
            }
            let partner = masses.get(near.max(i + 1));
            marked[i] |= u8::from(partner.is_some_and(|m| *m <= target * (1.0 + fraction)));
        }
    }
}

/// Number the track of every scan-ordered hit, tracks numbered by first hit.
/// A track keeps the m/z of its first hit and takes at most one hit per scan.
#[no_mangle]
pub unsafe extern "C" fn link_tracks(
    scan: *const i64,
    rt: *const f64,
    masses: *const f64,
    n: usize,
    fraction: f64,
    max_gap_sec: f64,
    out: *mut i64,
) {
    if n == 0 {
        return;
    }
    let scan = slice::from_raw_parts(scan, n);
    let rt = slice::from_raw_parts(rt, n);
    let masses = slice::from_raw_parts(masses, n);
    let out = slice::from_raw_parts_mut(out, n);
    // Each track's latest hit; the live tracks by (center, track).
    let mut latest: Vec<usize> = Vec::new();
    let mut live: Vec<(f64, usize)> = Vec::new();
    let mut start = 0;
    while start < n {
        let hits = scan[start..]
            .iter()
            .take_while(|s| **s == scan[start])
            .count();
        live.retain(|&(_, j)| (rt[start] - rt[latest[j]]) * 60.0 <= max_gap_sec);
        let known = live.len();
        for i in start..start + hits {
            let (low, high) = (masses[i] * (1.0 - fraction), masses[i] * (1.0 + fraction));
            let first = live[..known].partition_point(|t| t.0 < low);
            let nearest = live[first..known]
                .iter()
                .take_while(|t| t.0 <= high)
                .filter(|t| latest[t.1] < start)
                .map(|t| ((masses[i] - t.0).abs(), t.1))
                .min_by(|a, b| a.0.total_cmp(&b.0).then(a.1.cmp(&b.1)));
            let track = match nearest {
                Some((_, track)) => track,
                None => {
                    live.push((masses[i], latest.len()));
                    latest.push(i);
                    latest.len() - 1
                }
            };
            latest[track] = i;
            out[i] = track as i64;
        }
        live.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.cmp(&b.1)));
        start += hits;
    }
}

/// How many of a tile's centroids belong to scans `a..b`.
#[no_mangle]
pub unsafe extern "C" fn count_between(scan: *const u32, n: usize, a: u32, b: u32) -> usize {
    if n == 0 || a >= b {
        return 0;
    }
    let inside = |s: &&u32| s.wrapping_sub(a) < b - a;
    slice::from_raw_parts(scan, n).iter().filter(inside).count()
}

/// Copy the `total` centroids of scans `a..b` out of one tile, their scans
/// numbered from `a`.
#[no_mangle]
pub unsafe extern "C" fn centroids_between(
    mass: *const f64,
    signal: *const f64,
    scan: *const u32,
    n: usize,
    a: u32,
    b: u32,
    total: usize,
    out_mass: *mut f64,
    out_signal: *mut f64,
    out_scan: *mut i64,
) {
    if total == 0 {
        return;
    }
    let mass = slice::from_raw_parts(mass, n);
    let signal = slice::from_raw_parts(signal, n);
    let scan = slice::from_raw_parts(scan, n);
    let out_mass = slice::from_raw_parts_mut(out_mass, total);
    let out_signal = slice::from_raw_parts_mut(out_signal, total);
    let out_scan = slice::from_raw_parts_mut(out_scan, total);
    let mut count = 0;
    for i in 0..n {
        // Every row is written and the next one overwrites it unless it counts.
        let position = scan[i].wrapping_sub(a);
        out_mass[count] = mass[i];
        out_signal[count] = signal[i];
        out_scan[count] = i64::from(position);
        count += usize::from(position < b - a);
        if count == total {
            return;
        }
    }
}

/// The most intense centroid of scan `j` in `[low, high]` of its mass-ordered tile.
/// Returns 0 without one, 1 for a single maximum, 2 where several share it (the
/// lowest m/z is written), and -1 when a signal is not finite.
#[no_mangle]
pub unsafe extern "C" fn scan_apex(
    mass: *const f64,
    signal: *const f64,
    scan: *const u32,
    n: usize,
    j: u32,
    low: f64,
    high: f64,
    out: *mut f64,
) -> i32 {
    if n == 0 {
        return 0;
    }
    let mass = slice::from_raw_parts(mass, n);
    let signal = slice::from_raw_parts(signal, n);
    let scan = slice::from_raw_parts(scan, n);
    let first = mass.partition_point(|m| *m < low);
    let mut best: Option<usize> = None;
    let mut maxima = 0;
    for i in first..n {
        if mass[i] > high {
            break;
        }
        if scan[i] != j {
            continue;
        }
        if !signal[i].is_finite() {
            return -1;
        }
        match best {
            Some(k) if signal[i] < signal[k] => {}
            Some(k) if signal[i] == signal[k] => maxima = 2,
            _ => {
                best = Some(i);
                maxima = 1;
            }
        }
    }
    if let Some(k) = best {
        *out = mass[k];
        *out.add(1) = signal[k];
    }
    maxima
}

/// Ions whose trace rises and falls around scan `middle`; see `ions_with_apex` in
/// `alignment/co_moving_ions.py` for the rules. Each output holds `n / min_scans`.
/// Returns -1 where rounding in the logarithm could decide which centroids are one ion.
#[no_mangle]
pub unsafe extern "C" fn ions_with_apex(
    masses: *const f64,
    scans: *const i64,
    signals: *const f64,
    n: usize,
    middle: i64,
    same_ion_ppm: f64,
    min_scans: usize,
    edge_scans: usize,
    max_edge_fraction: f64,
    max_apex_difference: i64,
    apex_reach: i64,
    min_trace_scans: usize,
    out_mz: *mut f64,
    out_height: *mut f64,
) -> isize {
    if n == 0 || min_scans == 0 {
        return -1;
    }
    let masses = slice::from_raw_parts(masses, n);
    let scans = slice::from_raw_parts(scans, n);
    let signals = slice::from_raw_parts(signals, n);
    let mut width = 0;
    for i in 0..n {
        if !(masses[i].is_finite() && masses[i] > 0.0 && signals[i].is_finite()) || scans[i] < 0 {
            return -1;
        }
        width = width.max(scans[i] as usize + 1);
    }
    let mut rows: Vec<(f64, f64, usize)> = (0..n)
        .map(|i| (masses[i], signals[i], scans[i] as usize))
        .collect();
    rows.sort_by(|a, b| a.0.total_cmp(&b.0));
    let (joined, parted) = (same_ion_ppm * 0.99e-6, same_ion_ppm * 1.01e-6);
    let mut trace = vec![0.0; width];
    let mut edge = Vec::with_capacity(edge_scans);
    let mut count = 0;
    let mut start = 0;
    while start < n {
        let mut end = start + 1;
        while end < n {
            let (below, above) = (rows[end - 1].0, rows[end].0);
            if above - below > below * joined {
                if above - below > below * parted {
                    break;
                }
                let gap = above.ln() * 1e6 - below.ln() * 1e6;
                if (gap - same_ion_ppm).abs() < 1e-6 {
                    return -1;
                }
                if gap > same_ion_ppm {
                    break;
                }
            }
            end += 1;
        }
        let ion = &rows[start..end];
        start = end;
        // An apex near `middle` needs its own scans there.
        let near = max_apex_difference + apex_reach;
        if ion.len() < min_scans
            || ion
                .iter()
                .filter(|row| (row.2 as i64 - middle).abs() <= near)
                .count()
                < min_trace_scans
        {
            continue;
        }
        trace.fill(0.0);
        let (mut weight, mut moment) = (0.0, 0.0);
        for &(mass, signal, scan) in ion {
            weight += signal;
            moment += mass * signal;
            trace[scan] = f64::max(trace[scan], signal);
        }
        let height = maximum(&trace);
        let apex = trace.iter().position(|y| *y == height).unwrap_or(0) as i64;
        if !(weight > 0.0) || (apex - middle).abs() > max_apex_difference {
            continue;
        }
        let side = edge_scans.min(width);
        let mut level = |part: &[f64]| {
            edge.clear();
            edge.extend_from_slice(part);
            median(&mut edge)
        };
        let outside = f64::max(level(&trace[..side]), level(&trace[width - side..]));
        let seen = trace
            .iter()
            .enumerate()
            .filter(|(k, y)| **y > 0.0 && (*k as i64 - apex).abs() <= apex_reach)
            .count();
        if outside < max_edge_fraction * height && seen >= min_trace_scans {
            *out_mz.add(count) = moment / weight;
            *out_height.add(count) = height;
            count += 1;
        }
    }
    count as isize
}

/// The apex of a trace that holds one clear peak; see `single_peak_rt_min` in
/// `alignment/co_moving_ions.py` for the rules. Returns -1 without one and -2 where
/// a sample is not finite.
#[no_mangle]
pub unsafe extern "C" fn single_peak(
    rt: *const f64,
    signal: *const f64,
    n: usize,
    min_scans: usize,
    reach: f64,
    max_second_fraction: f64,
) -> isize {
    if n < 3 || n < min_scans {
        return -1;
    }
    let rt = slice::from_raw_parts(rt, n);
    let signal = slice::from_raw_parts(signal, n);
    if !rt.iter().chain(signal).all(|x| x.is_finite()) {
        return -2;
    }
    if signal.iter().filter(|y| **y > 0.0).count() < min_scans {
        return -1;
    }
    let smooth: Vec<f64> = (0..n)
        .map(|i| {
            let before = if i > 0 { 0.25 * signal[i - 1] } else { 0.0 };
            let after = if i + 1 < n { 0.25 * signal[i + 1] } else { 0.0 };
            (before + 0.5 * signal[i]) + after
        })
        .collect();
    let height = maximum(&smooth);
    let apex = smooth.iter().position(|y| *y == height).unwrap_or(0);
    let rival = (0..n)
        .any(|i| (rt[i] - rt[apex]).abs() > reach && smooth[i] >= max_second_fraction * height);
    if rival {
        -1
    } else {
        apex as isize
    }
}
