function scientific(value, digits = 2) {
  if (value === 0) return '0';
  const [mantissa, exponent] = value.toExponential(digits).split('e');
  const power = Number(exponent);
  return `${mantissa}E${power < 0 ? '-' : '+'}${String(Math.abs(power)).padStart(2, '0')}`;
}
function formatMz(value) { return value.toFixed(4); }
function formatRt(value) { return value.toFixed(2); }
function formatScanRt(value) { return value.toFixed(3); }
function digitsShortOf(value, digits, unmetLimit) {
  let shown = digits;
  if (unmetLimit != null)
    while (shown < digits + 3 && Math.abs(Number(value.toFixed(shown))) === unmetLimit) shown += 1;
  return shown;
}
function signed(value, digits) {
  const text = Math.abs(value).toFixed(digits);
  return (Number(text) === 0 ? '' : value < 0 ? '−' : '+') + text;
}
function formatPpm(value, unmetLimit) { return signed(value, digitsShortOf(value, 1, unmetLimit)); }
function formatPpmDistance(value) {
  return Number(value.toFixed(1)) < 100 ? value.toFixed(1) : Math.round(value).toLocaleString('en-US');
}
function formatPercent(value, unmetLimit) {
  return `${value.toFixed(digitsShortOf(value, Math.abs(Number(value.toFixed(1))) < 10 ? 1 : 0, unmetLimit))}%`;
}
function formatMassError(da) { return signed(da * 1000, 1); }
function formatMassDelta(da) { return signed(da, 4); }
