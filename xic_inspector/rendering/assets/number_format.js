function scientific(value, digits = 2) {
  if (value === 0) return '0';
  const [mantissa, exponent] = value.toExponential(digits).split('e');
  const power = Number(exponent);
  return `${mantissa}E${power < 0 ? '-' : '+'}${String(Math.abs(power)).padStart(2, '0')}`;
}
function formatMz(value) { return value.toFixed(4); }
function formatRt(value) { return value.toFixed(2); }
function formatScanRt(value) { return value.toFixed(3); }
