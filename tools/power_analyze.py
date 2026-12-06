#!/usr/bin/env python3
"""Summarise a current recording of the tag (CSV from the power meter).

Expects the columns time_ms and current_uA (others are ignored), as in the
meter's export: sequence,time_ms,current_uA,voltage_V,power_mW,range,overload

Prints: length and sample rate, average current, the quiet (sleep) level,
the radio bursts (how often, how big, charge each), and battery-life figures
for a CR2032.

Gaps: some exports record in windows (e.g. ~230 ms of samples, then ~770 ms
of nothing, every second). A plain time-weighted average would then give the
last sample before each gap ~770 ms of weight, and bursts that fall in the
gaps are missed. So when gaps are found, the average is rebuilt as
sleep level + (charge per burst x bursts per second, from the burst period).

Run:  python3 -I tools/power_analyze.py power_profile.csv [--spike-ua 30] [--mah 220]
"""
import argparse
import csv
import statistics as st


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--spike-ua", type=float, default=30.0,
                    help="above this a sample counts as a radio burst (default 30 uA)")
    ap.add_argument("--mah", type=float, default=220.0, help="battery capacity (CR2032 ~220 mAh)")
    a = ap.parse_args()

    rows = list(csv.DictReader(open(a.csv, newline="")))
    t = [int(float(r["time_ms"])) for r in rows]
    i = [float(r["current_uA"]) for r in rows]
    over = sum(1 for r in rows if r.get("overload", "0") not in ("0", ""))
    span = t[-1] - t[0]
    dts = [b - x for x, b in zip(t, t[1:])]

    gap_ms = 50
    gaps = [d for d in dts if d > gap_ms]
    covered = span - sum(gaps)
    # Time-weighted average over the recorded stretches only.
    avg = sum(i[k] * (t[k + 1] - t[k]) for k in range(len(t) - 1) if t[k + 1] - t[k] <= gap_ms) / covered
    quiet = [v for v in i if v <= a.spike_ua]
    sleep = st.mean(quiet)

    bursts, k = [], 0
    while k < len(i):
        if i[k] > a.spike_ua:
            s = k
            while k < len(i) and i[k] > a.spike_ua:
                k += 1
            bursts.append((s, k))
        k += 1

    print(f"{len(rows)} samples over {span / 1000:.1f} s; spacing median {st.median(dts)} ms, max {max(dts)} ms")
    print(f"meter overload flags: {over}; highest reading {max(i):.0f} uA")
    if gaps:
        print(f"recording has {len(gaps)} gaps over {gap_ms} ms ({sum(gaps) / 1000:.1f} s); "
              f"samples cover {100 * covered / span:.0f} % of the time")
    else:
        print(f"average current: {avg:.2f} uA")
    print(f"quiet (sleep) level: mean {sleep:.2f} uA, median {st.median(quiet):.2f} uA")
    if len(bursts) > 1:
        starts = [t[s] for s, _ in bursts]
        per = [y - x for x, y in zip(starts, starts[1:])]
        q = []
        for s, e in bursts:
            lo, hi = t[s] - 6, t[e - 1] + 15
            idx = [j for j in range(max(0, s - 10), min(len(t) - 1, e + 15)) if lo <= t[j] <= hi]
            # min(): a burst just before a gap must not take the gap's length as weight
            q.append(sum((i[j] - sleep) * min(t[j + 1] - t[j], 10) for j in idx) / 1000)
        period = st.median(per)
        print(f"radio bursts seen: {len(bursts)}, every {period:.0f} ms (min {min(per)}, max {max(per)})")
        print(f"charge per burst as recorded: median {st.median(q):.1f} uC (more if the meter clipped)")
        share = st.median(q) / (period / 1000)
        print(f"bursts' share of the average: {share:.2f} uA")
        if gaps:
            avg = sleep + share
            print(f"average current (sleep + bursts): {avg:.2f} uA")
    hours = a.mah * 1000 / avg
    print(f"CR2032 {a.mah:.0f} mAh at {avg:.1f} uA: {hours:.0f} h = {hours / 24 / 365:.2f} years "
          "(no screen changes, no self-discharge)")


if __name__ == "__main__":
    main()
