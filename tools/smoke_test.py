#!/usr/bin/env python3
"""Headless smoke test of the deployed dashboard.

Catches what a reader would see first: a blank page while the chart CDN
stalls, JavaScript errors, sideways scrolling on a phone (also with every
collapsible block opened), nav controls pushed off screen, an empty
"Lage auf einen Blick" table, a chart that cannot be saved as an image
(desktop), map numbers that disagree with the
independent recomputation in verify_map.py, a combined signal that
disagrees with verify_signal.py or breaks one of its synthetic edge cases,
and an offline reload that does
not come back from the service worker's copy (Chromium only: it runs against
the deployed, compressed files, which a local server does not reproduce).

Usage:
  pip install --require-hashes -r tools/requirements-smoke.txt
  python -m playwright install chromium webkit
  python tools/smoke_test.py --url https://virenradar.at --data-dir <checkout of the data branch>

Exits 1 when any check fails. GoatCounter is blocked, so runs are not
counted as visits.
"""

import argparse
import datetime as dt
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_map  # noqa: E402  (independent reimplementation of the map numbers)
import verify_signal  # noqa: E402  (independent reimplementation of the combined signal)

PHONE = {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True, "device_scale_factor": 3}
DESKTOP = {"viewport": {"width": 1280, "height": 900}}
VIRUSES = ("sarscov2", "influenza", "rsv")

# Every glance cell filled (no "…") and no "Lade …" overlay left
SETTLED_JS = """() => {
  const cells = [...document.querySelectorAll('tr[id^="glance-"] td')];
  if (!cells.length || cells.some(c => c.innerText.trim() === '…')) return false;
  return ![...document.querySelectorAll('.loading-msg')].some(e => e.offsetParent && e.innerText.trim());
}"""

LAYOUT_JS = """() => {
  const W = document.documentElement.clientWidth;
  const out = {hscroll: document.documentElement.scrollWidth > W + 1, scrollW: document.documentElement.scrollWidth, W, offscreen: []};
  for (const sel of ['#share-link', '#theme-toggle', '#my-region', '.time-range']) {
    const el = document.querySelector(sel);
    if (!el || !el.offsetParent) { out.offscreen.push(sel + ' missing'); continue; }
    const b = el.getBoundingClientRect();
    if (b.left < -1 || b.right > W + 1) out.offscreen.push(`${sel} ${Math.round(b.left)}..${Math.round(b.right)}`);
  }
  out.canvases = document.querySelectorAll('canvas').length;
  out.errors = [...document.querySelectorAll('.error-msg')].filter(e => e.offsetParent).map(e => e.innerText.trim()).slice(0, 3);
  out.glanceFailed = [...document.querySelectorAll('tr[id^="glance-"] td')].filter(c => /nicht geladen/.test(c.innerText)).length;
  return out;
}"""


class Report:
    def __init__(self):
        self.failures = []

    def check(self, ok, case, msg):
        print(f"  {'ok  ' if ok else 'FAIL'} {case}: {msg}")
        if not ok:
            self.failures.append(f"{case}: {msg}")


def new_page(browser, opts):
    ctx = browser.new_context(**opts)
    ctx.route("**/gc.zgo.at/**", lambda r: r.abort())
    ctx.route("**/*.goatcounter.com/**", lambda r: r.abort())
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)[:200]))
    return ctx, page, errors


def bust(url):
    return f"{url}{'&' if '?' in url else '?'}smoke={int(time.time())}"


def stalled_cdn(browser, url, rep, case):
    """The CDN never answers: the text must still render (the white-page bug)."""
    ctx, page, _ = new_page(browser, PHONE)
    page.route("**/cdn.jsdelivr.net/**", lambda r: None)  # never fulfilled
    page.goto(bust(url), wait_until="commit", timeout=30000)
    page.wait_for_timeout(8000)
    text = page.evaluate("document.body ? document.body.innerText.trim().length : 0")
    rep.check(text > 500, case, f"visible text with a stalled CDN: {text} characters")
    ctx.close()


def normal_load(browser, url, opts, rep, case):
    ctx, page, errors = new_page(browser, opts)
    page.goto(bust(url), wait_until="commit", timeout=30000)
    try:
        page.wait_for_function(SETTLED_JS, timeout=45000, polling=500)
        settled = True
    except Exception:
        settled = False
    rep.check(settled, case, "every feed loaded (glance filled, no loading overlay)")
    lay = page.evaluate(LAYOUT_JS)
    rep.check(not lay["hscroll"], case, f"no sideways scroll ({lay['scrollW']} <= {lay['W']})")
    rep.check(not lay["offscreen"], case, f"nav controls on screen {lay['offscreen'] or ''}".rstrip())
    rep.check(lay["canvases"] >= 13, case, f"{lay['canvases']} charts drawn")
    rep.check(not lay["errors"] and not lay["glanceFailed"], case, f"no error messages {lay['errors'] or ''}".rstrip())
    page.evaluate("document.querySelectorAll('details').forEach(d => d.open = true)")
    page.wait_for_timeout(500)
    lay = page.evaluate(LAYOUT_JS)
    rep.check(not lay["hscroll"], case, f"no sideways scroll with every block opened ({lay['scrollW']} <= {lay['W']})")
    # Desktop saves the image as a download; touch devices open the share sheet
    for chart in () if opts.get("has_touch") else ("abwasser", "signal"):
        name = ""
        try:
            with page.expect_download(timeout=15000) as d:
                page.click(f'.chart-save[data-chart="{chart}"]')
            name = d.value.suggested_filename
        except Exception as e:
            name = f"no download ({str(e).splitlines()[0][:100]})"
        rep.check(bool(re.fullmatch(rf"virenradar-{chart}-\d{{4}}-\d{{2}}-\d{{2}}\.png", name)), case, f"chart saved as image: {name}")
    rep.check(not errors, case, f"no JavaScript errors {errors or ''}".rstrip())
    ctx.close()


def offline_reload(browser, url, rep, case):
    """Online visits fill the service worker's copy; an offline reload must show it."""
    ctx, page, errors = new_page(browser, PHONE)
    page.goto(bust(url), wait_until="load", timeout=30000)
    has_sw = page.evaluate("""async () => { if (!('serviceWorker' in navigator)) return false;
      await Promise.race([navigator.serviceWorker.ready, new Promise(r => setTimeout(r, 15000))]);
      return !!(await navigator.serviceWorker.getRegistration()); }""")
    rep.check(has_sw, case, "service worker registered")
    if not has_sw:
        ctx.close()
        return
    # The reloaded page is controlled, so its own requests fill the cache
    page.reload(wait_until="load", timeout=30000)
    try:
        page.wait_for_function(SETTLED_JS, timeout=45000, polling=500)
    except Exception:
        pass
    page.wait_for_timeout(3000)  # the worker stores the answers after handing them over
    ctx.set_offline(True)
    try:
        page.reload(wait_until="load", timeout=30000)
        page.wait_for_function(SETTLED_JS, timeout=30000, polling=500)
        settled = True
    except Exception:
        settled = False
    info = page.evaluate("""() => { const n = document.getElementById('offline-note');
      return {canvases: document.querySelectorAll('canvas').length, note: !!n && !n.hidden}; }""")
    rep.check(settled and info["canvases"] >= 13, case, f"offline reload from the cached copy: {info['canvases']} charts")
    rep.check(info["note"], case, "offline note shown")
    rep.check(not errors, case, f"no JavaScript errors offline {errors or ''}".rstrip())
    ctx.close()


def map_numbers(browser, url, data_dir, rep):
    """The rendered map list against verify_map.py, newest week, every virus."""
    ctx, page, _ = new_page(browser, DESKTOP)
    for virus in VIRUSES:
        case = f"map {virus}"
        page.goto(bust(f"{url}?virus={virus}"), wait_until="commit", timeout=30000)
        page.wait_for_function("document.querySelectorAll('#map-list-body tr[data-plant]').length > 0", timeout=45000)
        label = page.inner_text("#map-week-label")
        m = re.search(r"KW (\d+)/(\d{4})", label)
        if not m:
            rep.check(False, case, f"week label unreadable: {label!r}")
            continue
        week = dt.date.fromisocalendar(int(m.group(2)), int(m.group(1)), 1).isoformat()
        rows = page.evaluate("""() => ({
          plants: [...document.querySelectorAll('#map-list-body tr[data-plant]')].map(r => ({...r.dataset})),
          regions: [...document.querySelectorAll('#map-list-body tr[data-code]')].map(r => ({...r.dataset}))})""")
        series = verify_map.plant_series(Path(data_dir) / "ages" / f"{virus}.json")
        cases, pop = verify_map.sari_rates(Path(data_dir) / "sari" / "patient.json", week, verify_map.SARI_COLUMN[virus])
        bad = []
        for r in rows["plants"]:
            if r["plant"] not in series:
                bad.append(f"{r['plant']} not in the AGES data")
                continue
            cls, rel, _ = verify_map.trend(series[r["plant"]], week)
            if r["trend"] != cls or (rel is not None and abs(float(r["rel"] or "nan") - rel) > 0.06):
                bad.append(f"{r['plant']} page {r['trend']} {r['rel']} vs {cls} {rel}")
        for r in rows["regions"]:
            if r["rate"] == "" and r["code"] not in pop:
                continue
            expect = cases.get(r["code"], 0) / pop[r["code"]] * 1e5 if pop.get(r["code"]) else None
            if expect is None or r["rate"] == "" or int(r["cases"]) != cases.get(r["code"], 0) or abs(float(r["rate"]) - expect) > 0.006:
                bad.append(f"{r['code']} page {r['cases']}/{r['rate']} vs {cases.get(r['code'])}/{expect}")
        n = len(rows["plants"]) + len(rows["regions"])
        rep.check(n > 0 and not bad, case, f"{week}: {n} values, {len(bad)} mismatches {bad[:3] or ''}".rstrip())
    ctx.close()

# Synthetic series through the page's own combined-signal functions. Weeks are
# counted from 2024-W01; each case returns [name, ok, detail].
SIGNAL_CASES_JS = """() => {
  const wk = i => dateToISOWeek(new Date(2024, 0, 1 + 7 * i));
  const series = (from, to, f) => Object.fromEntries(Array.from({length: to - from + 1}, (_, k) => [wk(from + k), f(from + k)]));
  const near = (a, b) => a != null && b != null && Math.abs(a - b) < 1e-9;
  const keys = o => Object.keys(o).sort().join(',');
  const label = i => { const {year, week} = dateToISOWeekParts(new Date(2024, 0, 1 + 7 * i)); return `KW${String(week).padStart(2, '0')}/${year}`; };
  const bar = rows => ({  // rows: [week index, Covid-19 count, Einsendungen] or [i, null] for a label without record
    weeks: rows.map(([i]) => label(i)),
    data: Object.fromEntries(rows.filter(r => r[1] != null).map(([i, n]) => [label(i), {'Covid-19': n}])),
    einsendungen: Object.fromEntries(rows.map(([i, , e]) => [label(i), e ?? 0]))
  });
  const noSent = {share: {}, eins: {}};
  const out = [];
  let z = calculateZScores(series(0, 8, i => i + 1));
  out.push(['fewer than 8 weeks give no value', keys(z) === wk(8) && near(z[wk(8)], 4.5 / Math.sqrt(5.25)), JSON.stringify(z)]);
  z = Object.assign(calculateZScores({...series(0, 11, () => 5), [wk(12)]: 9}), calculateZScores(series(0, 12, () => 0.1)));
  out.push(['a window that does not vary gives no value', keys(z) === '', JSON.stringify(z)]);
  z = calculateZScores({...series(0, 9, i => i), [wk(40)]: 40});
  out.push(['window is calendar weeks: a week after a long gap gets no value', !(wk(40) in z) && wk(9) in z, JSON.stringify(z)]);
  z = calculateZScores({...series(0, 19, i => i), [wk(30)]: 30});
  out.push(['window reaches back 26 calendar weeks only', near(z[wk(30)], 18.5 / Math.sqrt(21.25)), String(z[wk(30)])]);
  const d0 = new Date(2026, 5, 1);
  const yearEnd = Object.fromEntries(Array.from({length: 40}, (_, k) => { const d = new Date(d0); d.setDate(d.getDate() + 7 * k); return [dateToISOWeek(d), k]; }));
  z = calculateZScores(yearEnd);
  const full = Object.entries(yearEnd).filter(([, k]) => k >= 26).map(([w]) => w);
  out.push(['W53 and the turn of the year', '2026-W53' in yearEnd && full.includes('2027-W01') && full.every(w => near(z[w], 1.8)), full.filter(w => !near(z[w], 1.8)).join(',')]);
  let sig = computeCombinedSignals({ww: {}, sari: {}, sent: getSentinelWeekly(bar([...Array.from({length: 8}, (_, i) => [i, i % 2 ? 6 : 4, 50]), [8, 12, 200]]))});
  out.push(['Sentinel uses the share of Einsendungen', near(sig.perVirus.sarscov2[wk(8)], -2), String(sig.perVirus.sarscov2[wk(8)])]);
  const one = n => computeCombinedSignals({ww: {}, sari: {}, sent: getSentinelWeekly(bar([...Array.from({length: 8}, (_, i) => [i, 0, 100]), [8, n, 100]]))}).perVirus.sarscov2[wk(8)];
  out.push(['Sentinel SD floor: one detection moves the score by 1', near(one(1), 1) && near(one(0), 0) && near(one(3), 3), [one(1), one(0), one(3)].join(',')]);
  const sb = getSentinelWeekly(bar([[0, 1, 50], [1, null, 50], [2, 1, 0], [3, 2, 40]]));
  out.push(['Sentinel week without record or Einsendungen is left out', keys(sb.share.sarscov2) === [wk(0), wk(3)].join(','), keys(sb.share.sarscov2)]);
  const wwS = series(0, 11, i => 10 + (i * 37) % 11);
  sig = computeCombinedSignals({ww: {sarscov2: wwS}, sari: {sarscov2: series(0, 11, () => 7)}, sent: noSent});
  const zw = calculateZScores(wwS);
  out.push(['an undefined source is left out, not averaged as 0', [8, 9, 10, 11].every(i => near(sig.perVirus.sarscov2[wk(i)], zw[wk(i)]) && sig.sources.sarscov2[wk(i)].join() === 'Abwasser'), JSON.stringify(sig.sources.sarscov2)]);
  const rows = Array.from({length: 4}, (_, i) => ({date: new Date(2024, 0, 1 + 7 * i), COVID: i, INFLUENZA: 0, RSV: 0}));
  out.push(['SARI drops its two newest weeks', keys(getSariWeekly(rows).sarscov2) === [wk(0), wk(1)].join(','), keys(getSariWeekly(rows).sarscov2)]);
  const ww2 = series(0, 20, i => 10 + (i * 37) % 11);
  const sariRows = Array.from({length: 20}, (_, i) => ({date: new Date(2024, 0, 1 + 7 * i), COVID: 20 + (i * 53) % 13, INFLUENZA: 0, RSV: 0}));
  const sent2 = getSentinelWeekly(bar(Array.from({length: 20}, (_, i) => [i, 1 + (i * 7) % 5, 50])));
  sig = computeCombinedSignals({ww: {sarscov2: ww2}, sari: getSariWeekly(sariRows), sent: sent2});
  const zs = calculateZScores(getSariWeekly(sariRows).sarscov2), zn = calculateZScores(sent2.share.sarscov2, w => 100 / sent2.eins[w]), z2 = calculateZScores(ww2);
  const w17 = wk(17);
  out.push(['solid line ends at the newest week of every source', sig.endWeek.sarscov2 === w17 && Object.keys(sig.perVirus.sarscov2).every(w => w <= w17)
    && near(sig.perVirus.sarscov2[w17], (z2[w17] + zs[w17] + zn[w17]) / 3), `${sig.endWeek.sarscov2} ${sig.perVirus.sarscov2[w17]}`]);
  out.push(['tail: from the join week to the newest non-SARI week, without SARI', sig.tailEnd.sarscov2 === wk(19) && keys(sig.tail.sarscov2) === [17, 18, 19].map(wk).join(',')
    && near(sig.tail.sarscov2[w17], (z2[w17] + zn[w17]) / 2) && sig.tailSources.sarscov2[wk(18)].join() === 'Abwasser,Sentinel', JSON.stringify(sig.tail.sarscov2)]);
  // Drawn tail: starts on the solid value, keeps the raw tail's changes;
  // Gesamt drawn = mean of the drawn virus tails
  const sh = sig.tailShown.sarscov2;
  out.push(['drawn tail starts on the solid line and keeps the raw changes', near(sh[w17], sig.perVirus.sarscov2[w17]) && Math.abs(sig.shift.sarscov2) > 1e-6
    && Object.keys(sh).every(w => near(sh[w] - sig.tail.sarscov2[w], sig.shift.sarscov2)), JSON.stringify(sh)]);
  // A source without a score at the join week stays out of the tail even once it has one
  const flat = series(0, 20, i => i < 18 ? 0 : 5 + i);
  sig = computeCombinedSignals({ww: {sarscov2: flat}, sari: getSariWeekly(sariRows), sent: sent2});
  out.push(['tail keeps the sources of the join week: a source scored only later stays out', !(w17 in calculateZScores(flat)) && wk(19) in calculateZScores(flat)
    && near(sig.tail.sarscov2[wk(19)], zn[wk(19)]) && sig.tailSources.sarscov2[wk(19)].join() === 'Sentinel', JSON.stringify(sig.tailSources.sarscov2)]);
  const gap = getSentinelWeekly(bar(Array.from({length: 21}, (_, i) => [i, i === 19 ? null : 1 + (i * 7) % 5, 50])));
  sig = computeCombinedSignals({ww: {sarscov2: ww2}, sari: getSariWeekly(sariRows), sent: gap});
  out.push(['tail ends where one of its sources has no score', sig.tailEnd.sarscov2 === wk(18) && keys(sig.tail.sarscov2) === [17, 18].map(wk).join(','), keys(sig.tail.sarscov2)]);
  const three = v => series(0, 15, i => 10 + ((i * (v + 3) * 7) % 11));
  const ww3 = () => ({sarscov2: three(0), influenza: three(1), rsv: three(2)});
  let w3 = ww3(); delete w3.rsv[wk(12)];
  sig = computeCombinedSignals({ww: w3, sari: {}, sent: noSent});
  const w10 = wk(10);
  out.push(['Gesamt only where all three viruses have a value', !(wk(12) in sig.gesamt) && wk(13) in sig.gesamt
    && near(sig.gesamt[w10], (sig.perVirus.sarscov2[w10] + sig.perVirus.influenza[w10] + sig.perVirus.rsv[w10]) / 3), keys(sig.gesamt)]);
  w3 = ww3(); delete w3.rsv[wk(14)];
  const sari3 = {sarscov2: series(0, 12, i => i % 3), influenza: series(0, 12, i => i % 4), rsv: series(0, 12, i => i % 5)};
  sig = computeCombinedSignals({ww: w3, sari: sari3, sent: noSent});
  out.push(['drawn Gesamt tail is the mean of the drawn virus tails', Object.keys(sig.tailGesamtShown).length > 0
    && Object.entries(sig.tailGesamtShown).every(([w, x]) => near(x, (sig.tailShown.sarscov2[w] + sig.tailShown.influenza[w] + sig.tailShown.rsv[w]) / 3))
    && near(sig.tailGesamtShown[wk(12)], sig.gesamt[wk(12)]), keys(sig.tailGesamtShown)]);
  out.push(['Gesamt tail only where all three tails have a value', keys(sig.tailGesamtShown) === [12, 13].map(wk).join(',') && sig.tailEnd.sarscov2 === wk(15), keys(sig.tailGesamtShown)]);
  return out;
}"""


def signal_cases(browser, url, rep):
    """The combined signal's rules on synthetic series, in the page's own code."""
    ctx, page, _ = new_page(browser, DESKTOP)
    page.goto(bust(url), wait_until="commit", timeout=30000)
    page.wait_for_function("typeof computeCombinedSignals === 'function'", timeout=45000)
    for name, ok, detail in page.evaluate(SIGNAL_CASES_JS):
        rep.check(ok, "signal case", f"{name}{'' if ok else ' ' + str(detail)[:200]}")
    ctx.close()


def signal_numbers(browser, url, data_dir, rep):
    """Every value of the combined signal against verify_signal.py."""
    case = "signal numbers"
    ctx, page, _ = new_page(browser, DESKTOP)
    page.goto(bust(url), wait_until="commit", timeout=30000)
    page.wait_for_function("(e => e.style.display === 'none' || e.classList.contains('notice-msg') || e.classList.contains('error-msg'))"
                           "(document.getElementById('combined-loading'))", timeout=45000)
    status = page.evaluate("(e => e.style.display === 'none' ? '' : e.innerText)(document.getElementById('combined-loading'))")
    if status:
        rep.check(False, case, f"a source is missing on the page: {status}")
        ctx.close()
        return
    got = page.evaluate("computeCombinedSignals()")
    want = verify_signal.compute(data_dir)
    bad, n = [], 0
    for key in ("perVirus", "tail", "tailShown"):
        for v in VIRUSES:
            g, w = got[key].get(v, {}), want[key].get(v, {})
            if set(g) != set(w):
                bad.append(f"{key} {v} weeks {sorted(set(g) ^ set(w))[:4]}")
            for k in set(g) & set(w):
                n += 1
                if abs(g[k] - w[k]) > 1e-6:
                    bad.append(f"{key} {v} {k} page {g[k]:.4f} vs {w[k]:.4f}")
    for key in ("gesamt", "tailGesamtShown"):
        g, w = got[key], want[key]
        if set(g) != set(w):
            bad.append(f"{key} weeks {sorted(set(g) ^ set(w))[:4]}")
        n += len(g)
        bad += [f"{key} {k} page {g[k]:.4f} vs {w[k]:.4f}" for k in set(g) & set(w) if abs(g[k] - w[k]) > 1e-6]
    if set(got["shift"]) != set(want["shift"]):
        bad.append("shift viruses differ")
    bad += [f"shift {v}" for v in set(got["shift"]) & set(want["shift"]) if abs(got["shift"][v] - want["shift"][v]) > 1e-6]
    for key in ("sources", "tailSources", "endWeek", "tailEnd"):
        if got[key] != want[key]:
            bad.append(f"{key} differs")
    rep.check(n > 0 and not bad, case, f"{n} values, {len(bad)} mismatches {bad[:3] or ''}".rstrip())
    ends = page.evaluate("""() => Object.fromEntries(combinedChart.getOption().series
        .map(s => [s.id || s.name, s.data.length ? s.data[s.data.length - 1][0] : null]))""")
    # Each drawn tail starts on its solid line (the level shift)
    joins = page.evaluate("""() => {
        const s = combinedChart.getOption().series, y = (id, x) => (s.find(t => t.id === id).data.find(p => p[0] === x) || [])[1];
        return s.filter(t => String(t.id).startsWith('tail-')).map(t => [t.id, t.data[0][1], y(t.id.slice(5), t.data[0][0])]);
    }""")
    rep.check(joins and all(b is not None and abs(a - b) < 1e-9 for _, a, b in joins), case,
              f"{len(joins)} drawn tails start on their solid line {[j for j in joins if j[2] is None or abs(j[1] - j[2]) >= 1e-9] or ''}".rstrip())
    monday = lambda k: verify_signal.week_monday(k).isoformat() if k else None  # noqa: E731
    want_ends = {"gesamt": monday(max(want["gesamt"], default=None)), "tail-gesamt": monday(max(want["tailGesamtShown"], default=None))}
    rep.check(all(ends.get(k) == x for k, x in want_ends.items() if x) and not any(str(k).startswith("__") for k in ends),
              case, f"Gesamt ends at {ends.get('gesamt')}, its provisional tail at {ends.get('tail-gesamt')}, no provisional box")
    ctx.close()


def signal_tooltip(browser, url, rep):
    """At 390 px the tooltip on the newest provisional week stays on screen."""
    case = "signal tooltip 390"
    ctx, page, _ = new_page(browser, PHONE)
    page.goto(bust(url), wait_until="commit", timeout=30000)
    page.wait_for_function("document.getElementById('combined-loading').style.display === 'none'", timeout=45000)
    page.locator("#combined-chart-ec").scroll_into_view_if_needed()
    shown = page.evaluate("""() => {
        const s = combinedChart.getOption().series, i = s.findIndex(t => String(t.id).startsWith('tail-'));
        if (i >= 0) combinedChart.dispatchAction({type: 'showTip', seriesIndex: i, dataIndex: s[i].data.length - 1});
        return i >= 0;
    }""")
    page.wait_for_timeout(600)
    box = None if not shown else page.evaluate("""() => {
        const tip = [...document.querySelectorAll('#combined-chart-ec > div')].find(d => d.innerText.includes('allein'));
        if (!tip) return {missing: true};
        const r = tip.getBoundingClientRect();
        return {left: r.left, right: r.right, W: document.documentElement.clientWidth, overflow: tip.scrollWidth > tip.clientWidth + 1};
    }""")
    if box is None:
        rep.check(True, case, "no provisional tail to show")
    else:
        rep.check(not box.get("missing") and box["left"] >= 0 and box["right"] <= box["W"] and not box["overflow"], case,
                  f"tooltip on the newest week within the screen {box}")
    ctx.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default="https://virenradar.at/")
    ap.add_argument("--data-dir", help="checkout of the data branch; enables the map and signal cross-checks")
    ap.add_argument("--chrome", action="store_true", help="use the installed Google Chrome instead of Playwright's Chromium")
    a = ap.parse_args()
    url = a.url if a.url.endswith("/") or "?" in a.url else a.url + "/"
    rep = Report()
    t0 = time.time()
    with sync_playwright() as p:
        for name, btype in (("chromium", p.chromium), ("webkit", p.webkit)):
            browser = btype.launch(**({"channel": "chrome"} if a.chrome and name == "chromium" else {}))
            print(name)
            stalled_cdn(browser, url, rep, f"{name} 390 stalled CDN")
            normal_load(browser, url, PHONE, rep, f"{name} 390")
            normal_load(browser, url, {**DESKTOP, "color_scheme": "dark"}, rep, f"{name} 1280 dark")
            if name == "chromium":
                offline_reload(browser, url, rep, f"{name} 390 offline")
                signal_cases(browser, url, rep)
                signal_tooltip(browser, url, rep)
                if a.data_dir:
                    map_numbers(browser, url, a.data_dir, rep)
                    signal_numbers(browser, url, a.data_dir, rep)
            browser.close()
    print(f"{len(rep.failures)} failures in {time.time() - t0:.0f} s")
    for f in rep.failures:
        print("  " + f)
    sys.exit(1 if rep.failures else 0)


if __name__ == "__main__":
    main()
