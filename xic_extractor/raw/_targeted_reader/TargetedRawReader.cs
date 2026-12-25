using System;
using System.Collections.Generic;
using System.Globalization;
using ThermoFisher.CommonCore.Data.Business;
using ThermoFisher.CommonCore.Data.FilterEnums;
using ThermoFisher.CommonCore.Data.Interfaces;

namespace XicTargetedReader;

public sealed class TargetedRawReadResult
{
    // The pass stopped at the first lock mass found; nothing else was read.
    public bool LockMassFound { get; init; }
    public string[] Polarities { get; init; } = Array.Empty<string>();
    public bool HasLockMassTrailers { get; init; }
    public int[] Ms1ScanNumbers { get; init; } = Array.Empty<int>();
    public double[] XicRt { get; init; } = Array.Empty<double>();
    // Flattened [nTargets * nMs1] row-major
    public double[] XicIntensities { get; init; } = Array.Empty<double>();

    // Admitted MS2 scans
    public int[] Ms2ScanNumbers { get; init; } = Array.Empty<int>();
    public double[] Ms2Rts { get; init; } = Array.Empty<double>();
    public double[] Ms2PrecursorMzs { get; init; } = Array.Empty<double>();
    public double[] Ms2MonoisotopicMzs { get; init; } = Array.Empty<double>();   // NaN if null
    public int[] Ms2Charges { get; init; } = Array.Empty<int>();                 // -1 if null
    public double[] Ms2IsolationWidths { get; init; } = Array.Empty<double>();   // NaN if null
    public double[] Ms2IsolationOffsets { get; init; } = Array.Empty<double>();  // NaN if null
    public int[] Ms2MasterScanNumbers { get; init; } = Array.Empty<int>();       // -1 if null
    public double[] Ms2BasePeaks { get; init; } = Array.Empty<double>();
    public int[] Ms2SpectrumOffsets { get; init; } = Array.Empty<int>();         // len = nAdmitted + 1
    public double[] Ms2SpectrumMasses { get; init; } = Array.Empty<double>();
    public double[] Ms2SpectrumIntensities { get; init; } = Array.Empty<double>();

    // Scans that threw or had missing reaction; Python replays only these scans.
    public int[] FallbackMs2Scans { get; init; } = Array.Empty<int>();

    // Facts for restoring the admitted MS2 scans; empty unless MS1 scales were given.
    public double[] Ms2LmCorrections { get; init; } = Array.Empty<double>();
    // Restored parent centroids on either side of the selected m/z; NaN if none.
    public double[] Ms2ParentBelow { get; init; } = Array.Empty<double>();
    public double[] Ms2ParentAbove { get; init; } = Array.Empty<double>();
}

public sealed class LockMassResult
{
    public string[] Polarities { get; init; } = Array.Empty<string>();
    public double[] Anchors { get; init; } = Array.Empty<double>();
    public int[] Ms1ScanNumbers { get; init; } = Array.Empty<int>();
    public double[] Ms1LmCorrections { get; init; } = Array.Empty<double>();   // NaN if missing
}

public sealed class Ms1MassWindowsResult
{
    public double[] Rts { get; init; } = Array.Empty<double>();     // NaN if missing
    public int[] Offsets { get; init; } = Array.Empty<int>();       // len = nReq + 1
    public double[] Masses { get; init; } = Array.Empty<double>();
}

public static class TargetedBulkReader
{
    // MS2 scans name a parent among the latest MS1 scans; an older one is replayed by Python.
    private const int ParentsKept = 8;

    private static bool TryParseFiniteDouble(string? text, out double value)
    {
        if (string.IsNullOrWhiteSpace(text))
        {
            value = double.NaN;
            return false;
        }
        if (double.TryParse(
                text,
                NumberStyles.Float | NumberStyles.AllowThousands,
                CultureInfo.InvariantCulture,
                out value)
            && double.IsFinite(value))
        {
            return true;
        }
        value = double.NaN;
        return false;
    }

    private static bool TryParsePositiveDouble(string? text, out double value)
    {
        if (TryParseFiniteDouble(text, out value) && value > 0.0)
            return true;
        value = double.NaN;
        return false;
    }

    private static bool TryParsePositiveInt(string? text, out int value)
    {
        if (TryParsePositiveDouble(text, out double d)
            && d == Math.Truncate(d)
            && d <= int.MaxValue)
        {
            value = (int)d;
            return true;
        }
        value = -1;
        return false;
    }

    private static bool OverlapsScope(
        double selectedMz,
        double monoMz,
        double isoWidth,
        double isoOffset,
        double maxInferenceRadiusDa,
        double[] scopeLows,
        double[] scopeHighs)
    {
        double radius = double.IsNaN(isoWidth)
            ? maxInferenceRadiusDa
            : Math.Min(isoWidth * 0.5, maxInferenceRadiusDa);
        double center = selectedMz + (double.IsNaN(isoOffset) ? 0.0 : isoOffset);
        double lower = center - radius;
        double upper = center + radius;

        double spanLow = Math.Min(Math.Min(lower, upper), selectedMz);
        double spanHigh = Math.Max(Math.Max(lower, upper), selectedMz);
        if (!double.IsNaN(monoMz))
        {
            if (monoMz < spanLow) spanLow = monoMz;
            if (monoMz > spanHigh) spanHigh = monoMz;
        }

        int lo = 0, hi = scopeLows.Length;
        while (lo < hi)
        {
            int mid = (lo + hi) >> 1;
            if (scopeLows[mid] < spanLow) lo = mid + 1;
            else hi = mid;
        }
        if (lo > 0 && scopeLows[lo - 1] <= spanHigh && spanLow <= scopeHighs[lo - 1])
            return true;
        if (lo < scopeLows.Length && scopeLows[lo] <= spanHigh && spanLow <= scopeHighs[lo])
            return true;
        return false;
    }

    private static int LowerBound(double[] arr, int count, double target)
    {
        int lo = 0, hi = count;
        while (lo < hi)
        {
            int mid = (lo + hi) >> 1;
            if (arr[mid] < target) lo = mid + 1;
            else hi = mid;
        }
        return lo;
    }

    private static int UpperBound(double[] arr, int count, double target)
    {
        int lo = 0, hi = count;
        while (lo < hi)
        {
            int mid = (lo + hi) >> 1;
            if (arr[mid] <= target) lo = mid + 1;
            else hi = mid;
        }
        return lo;
    }

    private static string[] ToArray(HashSet<string> values)
    {
        var array = new string[values.Count];
        values.CopyTo(array);
        return array;
    }

    // Polarity of every scan and the lock-mass trailers of every MS1 scan; no spectra.
    // A trailer the file lacks has index -1.
    public static LockMassResult ReadLockMass(IRawDataPlus rawFile, int lmIdx, int lmFoundIdx)
    {
        bool hasLmTrailers = lmIdx >= 0 && lmFoundIdx >= 0;
        var polarities = new HashSet<string>(StringComparer.Ordinal);
        var anchors = new List<double>(4096);
        var ms1Scans = new List<int>(4096);
        var corrections = new List<double>(4096);
        int lastScan = rawFile.RunHeaderEx.LastSpectrum;
        for (int scan = rawFile.RunHeaderEx.FirstSpectrum; scan <= lastScan; scan++)
        {
            var scanEvent = rawFile.GetScanEventForScanNumber(scan);
            string polarity = scanEvent.Polarity.ToString();
            polarities.Add(polarity);
            if (scanEvent.MSOrder != MSOrderType.Ms) continue;

            double correction = double.NaN;
            var vals = hasLmTrailers ? rawFile.GetTrailerExtraInformation(scan)?.Values : null;
            if (vals != null && lmIdx < vals.Length)
                TryParseFiniteDouble(vals[lmIdx], out correction);
            ms1Scans.Add(scan);
            corrections.Add(correction);
            if (polarity == "Positive"
                && !double.IsNaN(correction)
                && lmFoundIdx < vals!.Length
                && TryParsePositiveDouble(vals[lmFoundIdx], out _))
            {
                anchors.Add(correction);
            }
        }
        return new LockMassResult
        {
            Polarities = ToArray(polarities),
            Anchors = anchors.ToArray(),
            Ms1ScanNumbers = ms1Scans.ToArray(),
            Ms1LmCorrections = corrections.ToArray(),
        };
    }

    // ms1Scales: recorded / restored m/z of each MS1 scan in scan order, or null to
    // read recorded masses. MS1 windows then apply to restored masses; MS2 masses
    // stay recorded, and scopeLows/scopeHighs apply to recorded precursors.
    public static TargetedRawReadResult ReadSinglePass(
        IRawDataPlus rawFile,
        double[] xicLows,
        double[] xicHighs,
        bool readMs2,
        double[] scopeLows,
        double[] scopeHighs,
        double maxInferenceRadiusDa,
        bool stopAtLockMass,
        double[]? ms1Scales)
    {
        int firstScan = rawFile.RunHeaderEx.FirstSpectrum;
        int lastScan = rawFile.RunHeaderEx.LastSpectrum;
        int nTargets = xicLows.Length;

        int lmIdx = -1, lmFoundIdx = -1;
        int monoIdx = -1, chargeIdx = -1, masterIdx = -1, isoWidthIdx = -1;
        var headers = rawFile.GetTrailerExtraHeaderInformation();
        if (headers != null)
        {
            for (int i = 0; i < headers.Length; i++)
            {
                string label = (headers[i].Label ?? string.Empty).Trim().TrimEnd(':').ToLowerInvariant();
                switch (label)
                {
                    case "lm correction (ppm)": lmIdx = i; break;
                    case "number of lm found": lmFoundIdx = i; break;
                    case "monoisotopic m/z": monoIdx = i; break;
                    case "charge state": chargeIdx = i; break;
                    case "master scan number": masterIdx = i; break;
                    case "ms2 isolation width": isoWidthIdx = i; break;
                }
            }
        }
        bool hasLmTrailers = lmIdx >= 0 && lmFoundIdx >= 0;

        var polarities = new HashSet<string>(StringComparer.Ordinal);
        var ms1Scans = new List<int>(4096);
        var xicRts = new List<double>(4096);
        var xicCols = new List<double[]>(nTargets);
        for (int t = 0; t < nTargets; t++)
            xicCols.Add(new double[4096]);
        int ms1Cap = 4096;

        var ms2Scans = new List<int>(2048);
        var ms2Rts = new List<double>(2048);
        var ms2Precursors = new List<double>(2048);
        var ms2Monos = new List<double>(2048);
        var ms2Charges = new List<int>(2048);
        var ms2Widths = new List<double>(2048);
        var ms2Offsets = new List<double>(2048);
        var ms2Masters = new List<int>(2048);
        var ms2BasePeaks = new List<double>(2048);
        var ms2OffsetsArr = new List<int>(2049) { 0 };
        var ms2MassesAll = new List<double>(65536);
        var ms2IntsAll = new List<double>(65536);
        var fallbackScans = new List<int>();
        var ms2Lms = new List<double>();
        var ms2Below = new List<double>();
        var ms2Above = new List<double>();
        var parents = new Queue<(int Scan, double Scale, double[] Masses)>(ParentsKept);

        double[] cleanMasses = new double[4096];
        double[] cleanInts = new double[4096];

        for (int scan = firstScan; scan <= lastScan; scan++)
        {
            var scanEvent = rawFile.GetScanEventForScanNumber(scan);
            string polarity = scanEvent.Polarity.ToString();
            polarities.Add(polarity);

            if (scanEvent.MSOrder == MSOrderType.Ms)
            {
                if (stopAtLockMass && polarity == "Positive" && hasLmTrailers)
                {
                    var trailer = rawFile.GetTrailerExtraInformation(scan);
                    var vals = trailer?.Values;
                    if (vals != null && lmIdx < vals.Length && lmFoundIdx < vals.Length)
                    {
                        if (TryParseFiniteDouble(vals[lmIdx], out _)
                            && TryParseFiniteDouble(vals[lmFoundIdx], out double found)
                            && found > 0.0)
                        {
                            return new TargetedRawReadResult { LockMassFound = true };
                        }
                    }
                }

                int col = ms1Scans.Count;
                if (col == ms1Cap)
                {
                    int newCap = ms1Cap * 2;
                    for (int t = 0; t < nTargets; t++)
                    {
                        var grown = new double[newCap];
                        Array.Copy(xicCols[t], grown, ms1Cap);
                        xicCols[t] = grown;
                    }
                    ms1Cap = newCap;
                }
                ms1Scans.Add(scan);
                xicRts.Add(rawFile.RetentionTimeFromScanNumber(scan));

                double scale = ms1Scales != null ? ms1Scales[col] : 1.0;
                double[] parentMasses = Array.Empty<double>();
                if (nTargets > 0 || ms1Scales != null)
                {
                    var stream = rawFile.GetCentroidStream(scan, false);
                    var rawM = stream?.Masses;
                    var rawI = stream?.Intensities;
                    int len = (rawM != null && rawI != null) ? Math.Min(rawM.Length, rawI.Length) : 0;
                    if (len > 0)
                    {
                        if (len > cleanMasses.Length)
                        {
                            int newLen = Math.Max(len, cleanMasses.Length * 2);
                            cleanMasses = new double[newLen];
                            cleanInts = new double[newLen];
                        }
                        int count = 0;
                        bool sorted = true;
                        double prevM = double.NegativeInfinity;
                        for (int k = 0; k < len; k++)
                        {
                            double m = rawM![k];
                            double v = rawI![k];
                            if (m > 0.0 && v > 0.0 && double.IsFinite(m) && double.IsFinite(v))
                            {
                                if (m < prevM) sorted = false;
                                prevM = m;
                                cleanMasses[count] = m;
                                cleanInts[count] = v;
                                count++;
                            }
                        }
                        if (count > 0)
                        {
                            if (!sorted)
                            {
                                Array.Sort(cleanMasses, cleanInts, 0, count);
                            }
                            if (ms1Scales != null)
                            {
                                for (int k = 0; k < count; k++)
                                    cleanMasses[k] /= scale;
                                parentMasses = cleanMasses.AsSpan(0, count).ToArray();
                            }
                            for (int t = 0; t < nTargets; t++)
                            {
                                int lo = LowerBound(cleanMasses, count, xicLows[t]);
                                int hi = UpperBound(cleanMasses, count, xicHighs[t]);
                                if (hi > lo)
                                {
                                    double sum = 0.0;
                                    for (int k = lo; k < hi; k++)
                                        sum += cleanInts[k];
                                    xicCols[t][col] = sum;
                                }
                            }
                        }
                    }
                }
                if (ms1Scales != null)
                {
                    if (parents.Count == ParentsKept) parents.Dequeue();
                    parents.Enqueue((scan, scale, parentMasses));
                }
            }
            else if (readMs2 && scanEvent.MSOrder == MSOrderType.Ms2)
            {
                try
                {
                    IReaction? reaction = null;
                    try { reaction = scanEvent.GetReaction(0); } catch { reaction = null; }
                    if (reaction == null)
                    {
                        fallbackScans.Add(scan);
                        continue;
                    }
                    double precursorMz = reaction.PrecursorMass;
                    if (!double.IsFinite(precursorMz) || precursorMz <= 0.0)
                    {
                        fallbackScans.Add(scan);
                        continue;
                    }

                    var trailer = rawFile.GetTrailerExtraInformation(scan);
                    var vals = trailer?.Values;

                    double monoMz = double.NaN;
                    if (vals != null && monoIdx >= 0 && monoIdx < vals.Length)
                        TryParsePositiveDouble(vals[monoIdx], out monoMz);

                    int charge = -1;
                    if (vals != null && chargeIdx >= 0 && chargeIdx < vals.Length)
                        TryParsePositiveInt(vals[chargeIdx], out charge);

                    int masterScan = -1;
                    if (vals != null && masterIdx >= 0 && masterIdx < vals.Length)
                        TryParsePositiveInt(vals[masterIdx], out masterScan);

                    double isoWidth = reaction.IsolationWidth;
                    if (!double.IsFinite(isoWidth) || isoWidth <= 0.0)
                    {
                        isoWidth = double.NaN;
                        if (vals != null && isoWidthIdx >= 0 && isoWidthIdx < vals.Length)
                            TryParsePositiveDouble(vals[isoWidthIdx], out isoWidth);
                    }
                    double isoOffset = reaction.IsolationWidthOffset;
                    if (!double.IsFinite(isoOffset))
                        isoOffset = double.NaN;

                    // Before the scope: an unrestorable scan is an error whatever its mass.
                    double lm = double.NaN, below = double.NaN, above = double.NaN;
                    if (ms1Scales != null)
                    {
                        bool readable = vals != null && lmIdx >= 0 && lmIdx < vals.Length
                            && TryParseFiniteDouble(vals[lmIdx], out lm);
                        if (masterScan > 0)
                        {
                            bool kept = false;
                            foreach (var parent in parents)
                            {
                                if (parent.Scan != masterScan) continue;
                                kept = true;
                                var masses = parent.Masses;
                                int at = LowerBound(masses, masses.Length, precursorMz / parent.Scale);
                                if (at > 0) below = masses[at - 1];
                                if (at < masses.Length) above = masses[at];
                            }
                            readable &= kept;
                        }
                        else
                        {
                            readable &= double.IsNaN(monoMz);
                        }
                        if (!readable)
                        {
                            fallbackScans.Add(scan);
                            continue;
                        }
                    }

                    if (scopeLows.Length > 0 && !OverlapsScope(
                            precursorMz, monoMz, isoWidth, isoOffset,
                            maxInferenceRadiusDa, scopeLows, scopeHighs))
                    {
                        continue;
                    }

                    double rt = rawFile.RetentionTimeFromScanNumber(scan);
                    var simple = rawFile.GetSimplifiedScan(scan);
                    var sM = simple?.Masses;
                    var sI = simple?.Intensities;
                    int sLen = (sM != null && sI != null) ? Math.Min(sM.Length, sI.Length) : 0;

                    double basePeak = 0.0;
                    if (sLen > 0)
                    {
                        basePeak = sI![0];
                        for (int k = 0; k < sLen; k++)
                        {
                            double mv = sM![k];
                            double iv = sI![k];
                            ms2MassesAll.Add(mv);
                            ms2IntsAll.Add(iv);
                            if (iv > basePeak) basePeak = iv;
                        }
                    }

                    ms2Scans.Add(scan);
                    ms2Rts.Add(rt);
                    ms2Precursors.Add(precursorMz);
                    ms2Monos.Add(monoMz);
                    ms2Charges.Add(charge);
                    ms2Widths.Add(isoWidth);
                    ms2Offsets.Add(isoOffset);
                    ms2Masters.Add(masterScan);
                    ms2BasePeaks.Add(basePeak);
                    ms2OffsetsArr.Add(ms2MassesAll.Count);
                    if (ms1Scales != null)
                    {
                        ms2Lms.Add(lm);
                        ms2Below.Add(below);
                        ms2Above.Add(above);
                    }
                }
                catch
                {
                    fallbackScans.Add(scan);
                }
            }
        }

        int nMs1 = ms1Scans.Count;
        var flatXic = new double[nTargets * nMs1];
        for (int t = 0; t < nTargets; t++)
        {
            Array.Copy(xicCols[t], 0, flatXic, t * nMs1, nMs1);
        }

        return new TargetedRawReadResult
        {
            Polarities = ToArray(polarities),
            HasLockMassTrailers = hasLmTrailers,
            Ms1ScanNumbers = ms1Scans.ToArray(),
            XicRt = xicRts.ToArray(),
            XicIntensities = flatXic,
            Ms2ScanNumbers = ms2Scans.ToArray(),
            Ms2Rts = ms2Rts.ToArray(),
            Ms2PrecursorMzs = ms2Precursors.ToArray(),
            Ms2MonoisotopicMzs = ms2Monos.ToArray(),
            Ms2Charges = ms2Charges.ToArray(),
            Ms2IsolationWidths = ms2Widths.ToArray(),
            Ms2IsolationOffsets = ms2Offsets.ToArray(),
            Ms2MasterScanNumbers = ms2Masters.ToArray(),
            Ms2BasePeaks = ms2BasePeaks.ToArray(),
            Ms2SpectrumOffsets = ms2OffsetsArr.ToArray(),
            Ms2SpectrumMasses = ms2MassesAll.ToArray(),
            Ms2SpectrumIntensities = ms2IntsAll.ToArray(),
            FallbackMs2Scans = fallbackScans.ToArray(),
            Ms2LmCorrections = ms2Lms.ToArray(),
            Ms2ParentBelow = ms2Below.ToArray(),
            Ms2ParentAbove = ms2Above.ToArray(),
        };
    }

    // scales: recorded / restored m/z of each request's scan, or null for recorded masses.
    public static Ms1MassWindowsResult ReadMs1MassWindows(
        IRawDataPlus rawFile,
        int[] scanNumbers,
        double[] lows,
        double[] highs,
        double[]? scales)
    {
        int n = scanNumbers.Length;
        var rts = new double[n];
        Array.Fill(rts, double.NaN);
        var byScan = new Dictionary<int, List<int>>();
        for (int i = 0; i < n; i++)
        {
            if (!byScan.TryGetValue(scanNumbers[i], out var list))
            {
                list = new List<int>();
                byScan[scanNumbers[i]] = list;
            }
            list.Add(i);
        }

        var perReq = new List<double>?[n];
        foreach (var kv in byScan)
        {
            int scan = kv.Key;
            var ev = rawFile.GetScanEventForScanNumber(scan);
            if (ev.MSOrder != MSOrderType.Ms) continue;
            double rt = rawFile.RetentionTimeFromScanNumber(scan);
            var stream = rawFile.GetCentroidStream(scan, false);
            var rawM = stream?.Masses;
            var rawI = stream?.Intensities;
            int len = (rawM != null && rawI != null) ? Math.Min(rawM.Length, rawI.Length) : 0;
            foreach (int reqIdx in kv.Value)
            {
                rts[reqIdx] = rt;
                double lo = lows[reqIdx], hi = highs[reqIdx];
                double scale = scales != null ? scales[reqIdx] : 1.0;
                var hits = new List<double>();
                for (int k = 0; k < len; k++)
                {
                    double m = rawM![k] / scale, v = rawI![k];
                    if (m >= lo && m <= hi && m > 0.0 && v > 0.0 && double.IsFinite(m) && double.IsFinite(v))
                        hits.Add(m);
                }
                perReq[reqIdx] = hits;
            }
        }

        var offsets = new int[n + 1];
        var allMasses = new List<double>(n * 2);
        for (int i = 0; i < n; i++)
        {
            offsets[i] = allMasses.Count;
            if (perReq[i] != null)
                allMasses.AddRange(perReq[i]!);
        }
        offsets[n] = allMasses.Count;
        return new Ms1MassWindowsResult
        {
            Rts = rts,
            Offsets = offsets,
            Masses = allMasses.ToArray(),
        };
    }
}
