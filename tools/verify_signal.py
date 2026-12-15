#!/usr/bin/env python3
"""Independent cross-check of the combined signal in index.html.

Recomputes, without sharing any code with the page, the "Kombiniertes
Virensignal": per source the deviation of each week from the 26 calendar
weeks before it (in population standard deviations; no value with fewer
than 8 weeks in that window or a window that does not vary), per virus the
mean over the sources with a value, up to the newest week every source of
the virus has; after it a provisional tail from the sources other than SARI
that have a score in that same week, for as long as each of them keeps one.
The tail is drawn shifted to start on the full value: tail + (full - tail)
at that week. Gesamt is the mean of the three viruses where all three have
a value. Sentinel is the share of the Einsendungen with the virus, its SD
floored at one sample's share; SARI leaves out its newest two weeks.

Usage:
  git worktree add /some/dir data   (or any checkout of the data branch)
  python3 tools/verify_signal.py --data-dir /some/dir [--weeks 4]
"""

import argparse
import datetime as dt
import json
import math
import re
from pathlib import Path

import verify_map

VIRUSES = ('sarscov2', 'influenza', 'rsv')
SARI_COLUMN = verify_map.SARI_COLUMN
SENTINEL_ROWS = {'sarscov2': ('Covid-19',), 'influenza': ('Inf_A', 'Inf_B', 'Inf_C'), 'rsv': ('RSV',)}
WINDOW = 26
MIN_WEEKS = 8
SARI_PROVISIONAL = 2
SARI = 'SARI'


def week_key(d):
    y, w, _ = d.isocalendar()
    return f'{y}-W{w:02d}'


def week_monday(key):
    y, w = key.split('-W')
    return dt.date.fromisocalendar(int(y), int(w), 1)


def wastewater(data_dir):
    out = {}
    for v in VIRUSES:
        samples = verify_map.plant_series(Path(data_dir) / 'ages' / f'{v}.json').get('Österreich', [])
        groups = {}
        for ymd, y, _ in samples:
            if math.isfinite(y):
                groups.setdefault(week_key(dt.date.fromisoformat(ymd)), []).append(y)
        out[v] = {k: sum(ys) / len(ys) for k, ys in groups.items()}
    return out


def sari(data_dir):
    rows = json.loads((Path(data_dir) / 'sari' / 'krankenanstalt.json').read_text())['data']
    sums = {}
    for r in rows:
        m = re.match(r'(\d+)\.\s*KW\s*(\d+)', r.get('KW') or '')
        if not m:
            continue
        k = week_key(dt.date.fromisocalendar(int(m.group(2)), int(m.group(1)), 1))
        acc = sums.setdefault(k, dict.fromkeys(VIRUSES, 0))
        for v in VIRUSES:
            acc[v] += int(r.get(SARI_COLUMN[v]) or 0)
    final = sorted(sums)[:-SARI_PROVISIONAL]
    return {v: {k: sums[k][v] for k in final} for v in VIRUSES}


def sentinel(data_dir):
    bar = json.loads((Path(data_dir) / 'sentinel' / 'barchart.json').read_text())
    share, eins = {v: {} for v in VIRUSES}, {}
    for label in bar['weeks']:
        m = re.match(r'KW(\d+)/(\d+)', label)
        n_eins = float(bar['einsendungen'].get(label) or 0)
        if not m or label not in bar['data'] or n_eins <= 0:
            continue
        k = week_key(dt.date.fromisocalendar(int(m.group(2)), int(m.group(1)), 1))
        eins[k] = n_eins
        for v in VIRUSES:
            n = sum(float(bar['data'][label].get(r) or 0) for r in SENTINEL_ROWS[v])
            share[v][k] = n / n_eins * 100
    return share, eins


def zscores(weekly, floor=None):
    by_date = {week_monday(k): x for k, x in weekly.items()}
    out = {}
    for d, x in by_date.items():
        base = [by_date[d - dt.timedelta(weeks=k)] for k in range(1, WINDOW + 1) if d - dt.timedelta(weeks=k) in by_date]
        if len(base) < MIN_WEEKS:
            continue
        m = sum(base) / len(base)
        sd = math.sqrt(sum((b - m) ** 2 for b in base) / len(base))
        if floor:
            sd = max(sd, floor(d))
        if sd > 1e-9:
            out[week_key(d)] = (x - m) / sd
    return out


def combine(series, start, end):
    """Mean of the series' scores per week in [start, end] and the sources used."""
    vals, names = {}, {}
    for k in sorted({k for _, z in series for k in z}):
        if start <= k <= end:
            have = [(n, z[k]) for n, z in series if k in z]
            if have:
                vals[k] = sum(x for _, x in have) / len(have)
                names[k] = [n for n, _ in have]
    return vals, names


def compute(data_dir):
    ww, sr = wastewater(data_dir), sari(data_dir)
    share, eins = sentinel(data_dir)
    res = {key: {} for key in ('perVirus', 'sources', 'endWeek', 'tail', 'tailSources', 'tailEnd', 'shift', 'tailShown')}
    for v in VIRUSES:
        raw = [(n, d, f) for n, d, f in (('Abwasser', ww[v], None), (SARI, sr[v], None),
                                          ('Sentinel', share[v], lambda d: 100 / eins[week_key(d)])) if d]
        series = [(n, zscores(d, f)) for n, d, f in raw]
        newest = {n: max(d) for n, d, _ in raw}
        res['perVirus'][v], res['sources'][v] = {}, {}
        res['tail'][v], res['tailSources'][v] = {}, {}
        if not raw:
            continue
        end = res['endWeek'][v] = min(newest.values())
        res['perVirus'][v], res['sources'][v] = combine(series, '', end)
        join = [(n, z) for n, z in series if n != SARI and end in z]
        if not join or SARI not in newest:
            continue
        t_end = week_monday(min(newest[n] for n, _ in join))
        weeks, d = [], week_monday(end)
        while d <= t_end and all(week_key(d) in z for _, z in join):
            weeks.append(week_key(d))
            d += dt.timedelta(weeks=1)
        if len(weeks) > 1:
            res['tailEnd'][v] = weeks[-1]
            res['tail'][v] = {k: sum(z[k] for _, z in join) / len(join) for k in weeks}
            res['tailSources'][v] = {k: [n for n, _ in join] for k in weeks}
            shift = res['shift'][v] = res['perVirus'][v][end] - res['tail'][v][end]
            res['tailShown'][v] = {k: x + shift for k, x in res['tail'][v].items()}
            assert abs(res['tailShown'][v][end] - res['perVirus'][v][end]) < 1e-12
    for src, dst in (('perVirus', 'gesamt'), ('tailShown', 'tailGesamtShown')):
        by = {v: res[src].get(v, {}) for v in VIRUSES}
        weeks = set().union(*(by[v] for v in VIRUSES))
        res[dst] = {k: sum(by[v][k] for v in VIRUSES) / 3 for k in weeks if all(k in by[v] for v in VIRUSES)}
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--data-dir', required=True)
    ap.add_argument('--weeks', type=int, default=4, help='newest weeks to print')
    a = ap.parse_args()
    r = compute(a.data_dir)
    fmt = lambda x: f'{x:6.2f}'  # noqa: E731
    for v in VIRUSES:
        print(f"{v}: mit SARI bis {r['endWeek'].get(v)}, gestrichelt fortgeschrieben bis {r['tailEnd'].get(v, '-')}")
        for k in sorted(r['perVirus'][v])[-a.weeks:]:
            print(f"  {k} {fmt(r['perVirus'][v][k])}  ({', '.join(r['sources'][v][k])})")
        for k in sorted(r['tail'][v]):
            print(f"  {k} {fmt(r['tailShown'][v][k])}  fortgeschrieben ({', '.join(r['tailSources'][v][k])} allein {fmt(r['tail'][v][k])})")
    print('Gesamt')
    for k in sorted(r['gesamt'])[-a.weeks:]:
        print(f"  {k} {fmt(r['gesamt'][k])}")
    for k in sorted(r['tailGesamtShown']):
        print(f"  {k} {fmt(r['tailGesamtShown'][k])}  fortgeschrieben")


if __name__ == '__main__':
    main()
