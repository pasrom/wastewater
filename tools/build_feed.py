#!/usr/bin/env python3
"""Atom feed of new data weeks, written to the data branch by the data job.

One entry per data state: the newest week of each source (Abwasser, Sentinel,
SARI). A fetch that brings a new week for any source adds an entry; a fetch
without news leaves feed.xml byte for byte unchanged, so the data commit stays
empty. Entries already in the feed are read back and re-rendered unchanged.

The entry text is the page's Wochensatz, computed with verify_map's trend rule
(the AGES rule the map and the glance card use), the Sentinel and SARI
sentences of the weekly post, and the Datenstand line.

It also holds the glance card's Sentinel and SARI numbers as sentences
(sentinel_facts, sari_facts), shared with post_social.py, and the map's
trend classes and projection, shared with build_og_image.py and
build_carousel.py (standard library only, so post_social.py stays so too).

Usage: python3 tools/build_feed.py --data-dir <checkout of the data branch>
"""

import argparse
import datetime as dt
import json
import math
import xml.etree.ElementTree as ET
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from verify_map import monday, plant_series, trend

SITE = 'https://virenradar.at/'
GEO_DIR = Path(__file__).resolve().parent.parent / 'geo'
FEED_URL = 'https://raw.githubusercontent.com/pasrom/wastewater/data/feed.xml'
FEED_FILE = 'feed.xml'
ATOM = 'http://www.w3.org/2005/Atom'
MAX_ENTRIES = 20
# Same names and words as WW_SOURCES and TREND_CLASSES in index.html
VIRUSES = {'sarscov2': 'SARS-CoV-2', 'influenza': 'Influenza', 'rsv': 'RSV'}
LABELS = {'down': 'sinkt', 'stable': 'stabil', 'up': 'steigt', 'strong': 'steigt stark',
          'low': 'niedrig', 'none': 'keine Daten'}
SAME = {'up': ('up', 'strong'), 'strong': ('up', 'strong'), 'down': ('down',)}
# Glance card rows: SENTINEL_HEATMAP_ROWS in index.html (same order, same bar-chart
# viruses per row) with a readable name; the page's charts keep MedUni's labels
SENTINEL_ROWS = {
    'SARS-CoV-2': ('Covid-19',), 'Influenza': ('Inf_A', 'Inf_B', 'Inf_C'), 'Enteroviren': ('Entero',),
    'Metapneumovirus': ('Metapneumo_V',), 'RSV': ('RSV',), 'Rhinoviren': ('Rhino',), 'Adenoviren': ('Adeno',),
    'Parainfluenza': ('ParaInfluenza',), 'andere Coronaviren': ('Corona',),
}
MAP_VIRUS = ('sarscov2', 'SARS-CoV-2')  # the map's default virus, drawn on the images
MAP_KX = 0.6756  # cos(47.5°): longitude scale that keeps Austria's familiar shape
SARI_COLUMNS = {'SARS-CoV-2': 'COVID', 'Influenza': 'INFLUENZA', 'RSV': 'RSV'}  # MAP_SARI_COLUMN
SARI_PROVISIONAL_WEEKS = 2  # as in index.html: the newest two weeks still receive late reports
# A sentence whose week lags the Abwasser week by more than this is left out
# (usual lag: Sentinel one week, SARI's newest final week three)
MAX_LAG_WEEKS = {'Sentinel': 3, 'SARI': 5}
SOURCES_TEXT = ('Quellen: AGES (Abwasser), MedUni Wien (Sentinel), Dachverband der '
                'Sozialversicherungsträger (SARI, CC BY 4.0). Rein beschreibend, '
                'keine medizinische Beratung.')


def kw(day, year=True):
    """'KW 47/2026' (or 'KW 47') for the ISO week containing `day`."""
    y, week, _ = day.isocalendar()
    return f'KW {week:02d}/{y}' if year else f'KW {week:02d}'


def fmt_de(v, digits=1):
    """The page's fmtDe: rounded half away from zero on the shortest decimal
    that reads back as the same float, as Intl.NumberFormat does (Python's format
    rounds the binary value half to even: 1.25 -> '1.2', 1.005 -> '1.00' at two
    digits, where the page shows 1,3 and 1,01), dot grouping, decimal comma and
    a real minus sign."""
    d = Decimal(repr(float(v))).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    text = f'{abs(d):,.{digits}f}'.translate(str.maketrans(',.', '.,'))
    return ('\u2212' if d.is_signed() else '') + text


def fmt_pct(v):
    """The page's fmtPct: one decimal and a no-break space before '%'."""
    return fmt_de(v) + '\u00a0%'


def sentinel_monday(label):
    """Monday of a Sentinel week label 'KW49/2026'."""
    w, y = label.replace('KW', '').split('/')
    return dt.date.fromisocalendar(int(y), int(w), 1)


def count(v):
    """A count from a data file as a float: missing is 0; ValueError for one
    that is not a number, not finite or negative, so the sentence is left out."""
    n = float(v or 0)
    if not math.isfinite(n) or n < 0:
        raise ValueError('count not finite or negative')
    return n


def too_old(source, week, abwasser):
    return abwasser is not None and (abwasser - week).days > 7 * MAX_LAG_WEEKS[source]


def week_key(day):
    year, week, _ = day.isocalendar()
    return f'{year}-W{week:02d}'


def virus_weeks(data_dir):
    """Per virus with an Österreich series, in VIRUSES order: its newest sample
    week (a Monday), the Österreich trend class there and its word, for a rising
    or falling virus how many plants with a trend move the same way (`count`:
    same, with a trend, 'steigend'/'sinkend'), and the Österreich samples.
    Plant trends are computed only for a rising or falling virus, as before, so
    a malformed plant sample of another virus cannot break the Wochensatz."""
    items = []
    for key, name in VIRUSES.items():
        path = data_dir / 'ages' / f'{key}.json'
        if not path.exists():
            continue
        series = plant_series(path)
        at = series.get('Österreich')
        if not at:
            continue
        week = max(monday(x) for x, _, _ in at)
        cls = trend(at, week.isoformat())[0]
        count = None
        if cls in SAME:
            plants = [trend(s, week.isoformat())[0] for n, s in series.items() if n != 'Österreich']
            with_trend = [c for c in plants if c != 'none']
            count = (sum(c in SAME[cls] for c in with_trend), len(with_trend), 'sinkend' if cls == 'down' else 'steigend')
        items.append({'key': key, 'name': name, 'week': week, 'cls': cls, 'label': LABELS[cls], 'count': count,
                      'series': at})
    return items


def week_groups(items):
    """The groups of the page's weekSummary() from virus_weeks(): viruses
    without a count that share a word (and, unless every virus has the same
    week, that week) form one group. Each group has `names`, `label`, `count`,
    `week` and `shared` (whether every virus has the same week); [] without data."""
    shared = len({i['week'] for i in items}) == 1
    groups = []
    for it in items:
        g = None if it['count'] else next((g for g in groups if not g['count'] and g['label'] == it['label']
                                           and (shared or g['week'] == it['week'])), None)
        if g:
            g['names'].append(it['name'])
        else:
            groups.append({'names': [it['name']], 'label': it['label'], 'count': it['count'], 'week': it['week'],
                           'shared': shared})
    return groups


def group_parts(groups, short=False):
    """(head, parenthesis or None) per group: the head is '{names} {label}'; the
    parenthesis holds the plant count and, when the weeks differ, the week.
    `short` keeps only the week."""
    join = lambda names: f"{', '.join(names[:-1])} und {names[-1]}" if len(names) > 1 else names[0]  # noqa: E731
    parts = []
    for g in groups:
        extra = [None if short or not (g['count'] and g['count'][1])
                 else f'{g["count"][0]} von {g["count"][1]} Kläranlagen {g["count"][2]}',
                 None if g['shared'] else kw(g['week'])]
        extra = [e for e in extra if e]
        parts.append((f"{join(g['names'])} {g['label']}", ', '.join(extra) or None))
    return parts


def join_parts(parts):
    """'head (parenthesis), head' from group_parts()."""
    return ', '.join(head + (f' ({extra})' if extra else '') for head, extra in parts)


def week_summary(data_dir):
    """The page's weekSummary(): per virus the Österreich trend at its newest
    sample week, for a rising or falling virus how many plants with a trend
    move the same way; viruses without a count that share a word are grouped."""
    groups = week_groups(virus_weeks(data_dir))
    if not groups:
        return None
    shared = groups[0]['shared']
    return f"Abwasser{' ' + kw(groups[0]['week']) if shared else ''}: {join_parts(group_parts(groups))}."


def plant_classes(data_dir):
    """Trend class per plant name at the newest Österreich week, or ({}, None)."""
    path = Path(data_dir) / 'ages' / f'{MAP_VIRUS[0]}.json'
    if not path.exists():
        return {}, None
    series = plant_series(path)
    at = series.get('Österreich')
    if not at:
        return {}, None
    week = max(monday(x) for x, _, _ in at).isoformat()
    return {n: trend(s, week)[0] for n, s in series.items() if n != 'Österreich'}, week


def map_geometry():
    """(rings, plants) from geo/: every outline ring of the Länder as (lon, lat)
    points, and the AGES plants, largest load first (small dots on top)."""
    geo = json.loads((GEO_DIR / 'bundeslaender.json').read_text(encoding='utf-8'))
    plants = json.loads((GEO_DIR / 'plants.json').read_text(encoding='utf-8'))['plants']
    rings = []
    for f in geo['features']:
        polys = f['geometry']['coordinates'] if f['geometry']['type'] == 'MultiPolygon' else [f['geometry']['coordinates']]
        rings += [ring for poly in polys for ring in poly]
    return rings, sorted(plants, key=lambda p: -p['load'])


def map_projection(rings, box):
    """(lon, lat) -> (x, y) fitting the rings into box (x0, y0, x1, y1), centred:
    equirectangular with the longitude scaled by MAP_KX. With y1 None the
    height follows from the width."""
    xs = [lon * MAP_KX for r in rings for lon, _ in r]
    ys = [lat for r in rings for _, lat in r]
    left, top, width, height = min(xs), max(ys), max(xs) - min(xs), max(ys) - min(ys)
    x0, y0, x1, y1 = box
    if y1 is None:
        y1 = y0 + (x1 - x0) * height / width
    s = min((x1 - x0) / width, (y1 - y0) / height)
    ox = x0 + ((x1 - x0) - width * s) / 2
    oy = y0 + ((y1 - y0) - height * s) / 2
    return lambda lon, lat: (ox + (lon * MAP_KX - left) * s, oy + (top - lat) * s)


def newest_weeks(data_dir):
    """Monday of the newest week per source, as the page's Datenstand line."""
    out = {}
    at = [plant_series(data_dir / 'ages' / f'{k}.json').get('Österreich') or []
          for k in VIRUSES if (data_dir / 'ages' / f'{k}.json').exists()]
    days = [monday(x) for s in at for x, _, _ in s]
    if days:
        out['Abwasser'] = max(days)
    bar = data_dir / 'sentinel' / 'barchart.json'
    if bar.exists():
        weeks = json.loads(bar.read_text()).get('weeks') or []
        if weeks:
            out['Sentinel'] = sentinel_monday(weeks[-1])
    sari = [r.get('date') for f in ('krankenanstalt.json', 'patient.json') if (data_dir / 'sari' / f).exists()
            for r in json.loads((data_dir / 'sari' / f).read_text())['data'] if r.get('date')]
    if sari:
        out['SARI'] = monday(max(sari))
    return out


def sentinel_facts(data_dir, abwasser):
    """The glance card's Sentinel column (glanceSentinel): the newest week, its
    Einsendungen and the detections per row of SENTINEL_ROWS. None without data
    or when the week lags the Abwasser week (a date) by more than MAX_LAG_WEEKS."""
    path = data_dir / 'sentinel' / 'barchart.json'
    if not path.exists():
        return None
    bar = json.loads(path.read_text())
    if not bar.get('weeks'):
        return None
    label = bar['weeks'][-1]
    week = sentinel_monday(label)
    if too_old('Sentinel', week, abwasser):
        return None
    counts = bar['data'].get(label) or {}
    return {'week': week, 'eins': count(bar['einsendungen'].get(label)),
            'counts': {row: sum(count(counts.get(v)) for v in viruses) for row, viruses in SENTINEL_ROWS.items()}}


def sentinel_share(n, eins):
    """'13,5\u00a0%' of the Einsendungen, '0\u00a0%' for none. n / eins * 100 in this
    order, as the page's positivity(), so both round the same float."""
    return '0\u00a0%' if n == 0 else fmt_pct(n / eins * 100)


def sentinel_sentence(facts, long=False, tail=True):
    """'Sentinel KW 49: SARS-CoV-2 13,5 %, Influenza 13,5 %, RSV 0 % positiv.' with
    the share of the Einsendungen per virus, as on the glance card. No overall
    share: a sample can carry several viruses. `tail` names the most frequent
    row ('; am häufigsten Rhinoviren (16,7 %)'; two tied rows both, three or more
    none); `long` adds the year and 'der Proben'."""
    head = f"Sentinel {kw(facts['week'], long)}"
    eins, counts = facts['eins'], facts['counts']
    if eins <= 0:
        return f'{head}: keine Einsendungen.'
    share = lambda n: sentinel_share(n, eins)  # noqa: E731
    parts = ', '.join(f'{name} {share(counts[name])}' for name in VIRUSES.values())
    text = f"{head}: {parts}{' der Proben' if long else ''} positiv"
    top = max(counts.values())
    tied = [name for name, n in counts.items() if n == top]
    if tail and top > 0 and len(tied) <= 2:
        text += f"; am häufigsten {' und '.join(tied)}"
        # The share is already in the list when every tied row is one of the three
        if any(name not in VIRUSES.values() for name in tied):
            text += f" ({'je ' if len(tied) > 1 else ''}{share(top)})"
    return text + '.'


def sari_weeks(data_dir):
    """(weeks, sums) from sari/patient.json: the weeks with a population
    (sariGlanceWeeks), oldest first as 'YYYY-MM-DD', and per week the
    admissions per SARI_COLUMNS name in Austria; ([], {}) without the file."""
    path = data_dir / 'sari' / 'patient.json'
    if not path.exists():
        return [], {}
    weeks, sums = set(), {}
    for r in json.loads(path.read_text())['data']:
        day = (r.get('date') or '')[:10]
        if not day:
            continue
        if r.get('BEV_ZAHL'):
            weeks.add(day)
        week = sums.setdefault(day, dict.fromkeys(SARI_COLUMNS, 0))
        for name, column in SARI_COLUMNS.items():
            week[name] += count(r.get(column))
    return sorted(weeks), sums


def sari_facts(data_dir, abwasser):
    """The glance card's SARI column (sariGlanceWeeks, glanceSari): admissions
    per virus in Austria (all Wohnorte, both stations) in the newest final week,
    the third newest of the weeks with a population. None with fewer than three
    weeks or when the final week lags the Abwasser week by more than MAX_LAG_WEEKS."""
    weeks, sums = sari_weeks(data_dir)
    if len(weeks) <= SARI_PROVISIONAL_WEEKS:
        return None
    final = weeks[-1 - SARI_PROVISIONAL_WEEKS]
    week = dt.date.fromisoformat(final)
    if too_old('SARI', week, abwasser):
        return None
    return {'week': week, 'counts': sums[final]}


def sari_sentence(facts, long=False):
    """'SARI-Aufnahmen KW 47: SARS-CoV-2 109, Influenza 61, RSV 1.' No total: a
    case can carry several diagnoses. `long` adds the year and says the week is final."""
    head = f"SARI-Aufnahmen {kw(facts['week'], long)}{' (letzte vollständige Woche)' if long else ''}"
    parts = ', '.join(f'{name} {fmt_de(n, 0)}' for name, n in facts['counts'].items())
    return f'{head}: {parts}.'


def glance_facts(data_dir, abwasser):
    """{'sentinel': ..., 'sari': ...} for the sentences. A readable file with
    unexpected content leaves its entry None with a warning: it must never hold
    up the Abwasser part. (A file that is not JSON at all already fails in
    newest_weeks, as before.)"""
    out = {}
    for name, load in (('sentinel', sentinel_facts), ('sari', sari_facts)):
        try:
            out[name] = load(data_dir, abwasser)
        except Exception as e:  # noqa: BLE001 - any failure only drops the sentence
            print(f'::warning title=Sentence left out::{name}: {type(e).__name__}')
            out[name] = None
    return out


def read_entries(path):
    """Entries of an existing feed as dicts, newest first; [] if none or broken."""
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return []
    q = lambda e, tag: (e.findtext(f'{{{ATOM}}}{tag}') or '').strip()
    return [{'id': q(e, 'id'), 'title': q(e, 'title'), 'updated': q(e, 'updated'), 'summary': q(e, 'summary')}
            for e in root.findall(f'{{{ATOM}}}entry') if q(e, 'id')]


def render(entries):
    ET.register_namespace('', ATOM)
    feed = ET.Element(f'{{{ATOM}}}feed', {'xml:lang': 'de'})
    sub = lambda parent, tag, text=None, **attrs: _sub(parent, tag, text, attrs)
    sub(feed, 'id', SITE)
    sub(feed, 'title', 'Virenradar Österreich – neue Daten')
    sub(feed, 'subtitle', 'Atemwegsviren in Österreich: Abwasser, Sentinel und Spitalsaufnahmen, je Woche.')
    sub(feed, 'link', href=SITE)
    sub(feed, 'link', rel='self', type='application/atom+xml', href=FEED_URL)
    sub(feed, 'updated', entries[0]['updated'] if entries else '1970-01-01T00:00:00Z')
    author = sub(feed, 'author')
    sub(author, 'name', 'virenradar.at')
    for e in entries:
        entry = sub(feed, 'entry')
        sub(entry, 'id', e['id'])
        sub(entry, 'title', e['title'])
        sub(entry, 'link', href=SITE)
        sub(entry, 'updated', e['updated'])
        sub(entry, 'summary', e['summary'])
    ET.indent(feed)
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(feed, encoding='unicode') + '\n'


def _sub(parent, tag, text, attrs):
    el = ET.SubElement(parent, f'{{{ATOM}}}{tag}', attrs)
    if text is not None:
        el.text = text
    return el


def build_feed(data_dir, now=None):
    """Add an entry for a new data state and rewrite feed.xml. Returns the new
    entry's title, or None when nothing changed."""
    data_dir = Path(data_dir)
    path = data_dir / FEED_FILE
    entries = read_entries(path)
    weeks = newest_weeks(data_dir)
    if not weeks:
        return None
    entry_id = 'tag:virenradar.at,2026:stand/' + '/'.join(f'{k}-{week_key(d)}' for k, d in sorted(weeks.items()))
    if any(e['id'] == entry_id for e in entries):
        new = None
    else:
        # Title names the sources whose week moved since the newest entry
        prev = entries[0]['id'] if entries else ''
        moved = [k for k, d in weeks.items() if f'{k}-{week_key(d)}' not in prev] or list(weeks)
        title = 'Neue Daten: ' + ' · '.join(f'{k} {kw(weeks[k])}' for k in moved)
        stand = 'Datenstand: ' + ' · '.join(f'{k} {kw(d)}' for k, d in weeks.items()) + '.'
        facts = glance_facts(data_dir, weeks.get('Abwasser'))
        sentences = (facts['sentinel'] and sentinel_sentence(facts['sentinel'], long=True),
                     facts['sari'] and sari_sentence(facts['sari'], long=True))
        summary = ' '.join(s for s in (week_summary(data_dir), *sentences, stand, SOURCES_TEXT) if s)
        stamp = (now or dt.datetime.now(dt.timezone.utc)).strftime('%Y-%m-%dT%H:%M:%SZ')
        entries.insert(0, {'id': entry_id, 'title': title, 'updated': stamp, 'summary': summary})
        new = title
    text = render(entries[:MAX_ENTRIES])
    if not path.exists() or path.read_text(encoding='utf-8') != text:
        path.write_text(text, encoding='utf-8')
    return new


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--data-dir', required=True, type=Path, help='checkout of the data branch')
    a = ap.parse_args()
    title = build_feed(a.data_dir)
    print(f'Feed: new entry "{title}"' if title else 'Feed: no new data week, unchanged')


if __name__ == '__main__':
    main()
