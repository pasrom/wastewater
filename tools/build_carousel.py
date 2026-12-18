#!/usr/bin/env python3
"""Weekly carousel of the social posts: four slides as Instagram JPEGs and X/Bluesky PNGs on the data branch.

carousel/ig-1.jpg … ig-4.jpg (1080x1350, 4:5) and carousel/xb-1.png … xb-4.png
(1200x1200) show the week in four slides: overview with the map, Abwasser,
Sentinel, SARI. carousel/carousel.json lists them with their SHA-256, size and
dimensions, plus the fingerprint they were rendered from.

slide_data() collects every number from build_feed (the Wochensatz groups,
the glance card's Sentinel and SARI facts, the map's trend classes), so the
slides say what the page, the feed and the post texts say. It returns None,
and the post keeps its single image, unless every input is complete: Sentinel
and SARI facts, Einsendungen in the newest Sentinel week, finite counts in
every charted week, a wastewater series per virus that spans at least
WW_MIN_WEEKS of the chart's WW_WEEKS, and at least one plant with a trend class
on the map, every such plant having a map position.

The slides are tools/social/carousel.html with the data, the logo and Inter
embedded, rendered by Chromium (Playwright) at a fixed viewport, locale and
time zone; ECharts loads from the same pinned jsDelivr URL as index.html.
Rendered bytes differ between Chromium builds, so the set is rendered only when
its fingerprint changes: sha256 over the slide data, the template, the font,
the logo and RENDERER_VERSION.

  --check            prints stale=true when a carousel is possible and the
                     files on the data branch do not match it (fingerprint,
                     manifest, hashes, sizes, dimensions), else stale=false
  --render --out D   renders the eight images and their manifest into D
                     (needs Playwright with Chromium, and Pillow); any layout
                     warning, console message or page error fails it
  --promote D        verifies D against the current data and replaces the
                     data branch's carousel/ (manifest removed first, written
                     last: an interrupted promotion leaves an unusable set)

The Instagram story video carousel/story.mp4 (1080x1920, about 16.5 s) is the
four Instagram slides padded to 9:16 inside the story's safe zone, encoded by
ffmpeg (imageio-ffmpeg) from the fresh ig set. carousel/story.json records the
Abwasser week it was made for: the story posts once per Abwasser week, so a
Sentinel- or SARI-only data state never renders or commits it again.

  --check            also prints story_stale=true when a carousel is possible
                     and story.json does not hold a verified video for the
                     current Abwasser week and recipe
  --render-story --out D   encodes the video from the data branch's fresh ig
                     set into D (story.mp4, then story.json)
  --promote-story D  verifies D against the current Abwasser week and moves it
                     into carousel/ (story.json removed first, written last)

Usage: python3 tools/build_carousel.py --data-dir <checkout of the data branch> --check
"""

import argparse
import base64
import datetime as dt
import hashlib
import io
import json
import math
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from build_feed import (LABELS, SARI_COLUMNS, SENTINEL_ROWS, VIRUSES, count, fmt_de, group_parts, kw,
                        map_geometry, map_projection, newest_weeks, plant_classes, sari_facts, sari_sentence,
                        sari_weeks, sentinel_facts, sentinel_monday, sentinel_sentence, sentinel_share,
                        virus_weeks, week_groups, week_key)
from verify_map import monday

TOOLS = Path(__file__).resolve().parent
TEMPLATE = TOOLS / 'social' / 'carousel.html'
FONT = TOOLS / 'social' / 'fonts' / 'InterVariable.woff2'
LOGO = TOOLS.parent / 'favicon.svg'
# Part of the fingerprint: raise it to render every set again on purpose (a change in how the page
# is turned into files). A Playwright or Chromium bump alone needs none: a stored set stays valid.
RENDERER_VERSION = 1
CAROUSEL_DIR = 'carousel'
MANIFEST = 'carousel.json'
# Per set: file type, pixel size and byte limit (post_social's MAX_IMAGE_BYTES, Bluesky's
# blob limit, and IG_MAX_IMAGE_BYTES; test_carousel_data.py keeps them equal)
SETS = {'ig': ('jpg', 1080, 1350, 8_000_000), 'xb': ('png', 1200, 1200, 1_000_000)}
SLIDES = 4
WW_WEEKS, SENTINEL_WEEKS, SARI_WEEKS = 26, 12, 12
# The Abwasser chart says '6 Monate': each virus's samples in the window must span this many weeks
WW_MIN_WEEKS = 22
PNG_MAGIC = b'\x89PNG\r\n\x1a\n'
JPEG_MAGIC = b'\xff\xd8\xff'
VIEWPORT = {'width': 1300, 'height': 1500}
RENDER_TIMEOUT_MS = 90_000

# The Instagram story video. Part of its fingerprint with the recipe (story_args): raise it to
# encode the current week's video again on purpose
STORY_VERSION = 1
STORY_FILE = f'{CAROUSEL_DIR}/story.mp4'
STORY_MANIFEST = 'story.json'
STORY_SIZE = (1080, 1920)
STORY_HOLD, STORY_FADE, STORY_FPS = 4.0, 0.5, 30  # seconds per slide, crossfade, frames per second
STORY_DURATION = SLIDES * STORY_HOLD + STORY_FADE
# The ig slide (1350 px high) centred in build_og_image.STORY_SAFE (250-1700), on the template's
# --bg, so the padding is invisible (test_carousel_data.py keeps both in step)
STORY_TOP, STORY_BG = 300, 'f5f4f0'
# post_social's IG_MAX_VIDEO_BYTES: a runaway encode fails the render instead of bloating the branch
STORY_MAX_BYTES = 4_000_000
STORY_CODECS = ['avc1', 'mp4a']  # H.264 and AAC sample entries
STORY_TIMEOUT = 180  # seconds for ffmpeg
# Meta's story video spec: H.264, 4:2:0, closed GOP, no edit list, moov before mdat; a silent
# AAC track (mono, 48 kHz), since the docs do not say whether audio is required. Bit-exact
# flags and one thread: the same ffmpeg build gives the same bytes
STORY_ENCODE = ('-c:v libx264 -profile:v high -level 4.0 -preset slow -crf 26 -g 120 -bf 0 -pix_fmt yuv420p '
                f'-r {STORY_FPS} -color_range tv -colorspace bt709 -color_primaries bt709 -color_trc bt709 '
                '-c:a aac -b:a 32k -ac 1 -movflags +faststart -use_editlist 0 -map_metadata -1 '
                '-fflags +bitexact -flags:v +bitexact -flags:a +bitexact -threads 1').split()


def set_paths(name):
    """['carousel/ig-1.jpg', …] for one set, in slide order."""
    ext = SETS[name][0]
    return [f'{CAROUSEL_DIR}/{name}-{n}.{ext}' for n in range(1, SLIDES + 1)]


# ---------- slide data ----------

def wastewater(data_dir):
    """(virus_weeks items, per virus the panel's numbers, per virus its half-year
    Österreich series), or None unless all three viruses have that history."""
    items = virus_weeks(data_dir)
    if [i['key'] for i in items] != list(VIRUSES):
        return None
    out, series = [], {}
    for it in items:
        start = it['week'] - dt.timedelta(weeks=WW_WEEKS)
        window = sorted(((x[:10], y) for x, y, _ in it['series'] if monday(x) >= start), key=lambda s: s[0])
        # Half a year on the chart: the samples must span at least WW_MIN_WEEKS of it, since
        # the chart stretches whatever it gets across its width
        if len(window) < 2 or not all(math.isfinite(y) and y >= 0 for _, y in window) \
                or monday(window[-1][0]) - monday(window[0][0]) < dt.timedelta(weeks=WW_MIN_WEEKS):
            return None
        series[it['key']] = [[x, round(y, 2)] for x, y in window]
        count_ = it['count'] if it['count'] and it['count'][1] else None
        # The panel's number, also its label on the chart: formatted once, so both always agree
        out.append({'key': it['key'], 'name': it['name'], 'cls': it['cls'], 'label': it['label'],
                    'count': count_ and list(count_[:2]), 'week': kw(it['week']), 'value': fmt_de(window[-1][1], 0)})
    return items, out, series


def austria_map(classes):
    """Länder outlines as one SVG path and the plant dots, 1000 units wide, or
    None when a plant with a trend has no map position (renamed in the data,
    geo/ not rebuilt) or none has a trend: the map and its counts would
    contradict the Wochensatz."""
    rings, plants = map_geometry()
    placed = {p['name'] for p in plants}
    if any(c != 'none' and n not in placed for n, c in classes.items()):
        print('::warning title=Carousel left out::a plant with a trend has no map position (rebuild geo/)')
        return None
    if all(c == 'none' for c in classes.values()):
        return None
    proj = map_projection(rings, (0, 0, 1000, None))
    pt = lambda lon, lat: tuple(round(v, 1) for v in proj(lon, lat))  # noqa: E731
    path = ''.join('M' + 'L'.join('{},{}'.format(*pt(*p)) for p in r) + 'Z' for r in rings)
    height = max(pt(*p)[1] for r in rings for p in r)
    dots = [dict(zip(('x', 'y'), pt(p['lon'], p['lat'])), cls=classes.get(p['name'], 'none')) for p in plants]
    return {'w': 1000, 'h': height, 'path': path, 'dots': dots}


def sentinel_slide(data_dir, abwasser):
    """Positivity per week (last SENTINEL_WEEKS) and the glance numbers. None
    without facts or Einsendungen in the newest week; ValueError on a bad count."""
    facts = sentinel_facts(data_dir, abwasser)
    if not facts or facts['eins'] <= 0:
        return None
    bar = json.loads((data_dir / 'sentinel' / 'barchart.json').read_text())
    weeks = bar['weeks'][-SENTINEL_WEEKS:]
    series = {key: [] for key in VIRUSES}
    for w in weeks:
        sent = count(bar['einsendungen'].get(w))
        found = bar['data'].get(w) or {}
        for key, name in VIRUSES.items():
            n = sum(count(found.get(v)) for v in SENTINEL_ROWS[name])
            series[key].append(round(n / sent * 100, 2) if sent else None)
    eins = facts['eins']
    return {'weeks': [kw(sentinel_monday(w), False) for w in weeks], 'series': series,
            'facts': [{'key': key, 'name': name, 'n': int(facts['counts'][name]),
                       'pct': sentinel_share(facts['counts'][name], eins), 'share': facts['counts'][name] / eins}
                      for key, name in VIRUSES.items()],
            'line': sentinel_sentence(facts, tail=False).split(': ', 1)[1].rstrip('.'),
            'eins': int(eins), 'week': kw(facts['week']), 'weekShort': kw(facts['week'], False)}


def sari_slide(data_dir, abwasser):
    """Admissions per virus and week (last SARI_WEEKS weeks with a population,
    sari/patient.json as the glance card), the final week and the facts."""
    facts = sari_facts(data_dir, abwasser)
    if not facts:
        return None
    weeks, sums = sari_weeks(data_dir)
    days = weeks[-SARI_WEEKS:]
    final = days.index(facts['week'].isoformat())
    keys = {name: key for key, name in VIRUSES.items()}
    return {'weeks': [kw(dt.date.fromisoformat(d), False) for d in days],
            'days': days,
            'series': {keys[name]: [int(sums[d][name]) for d in days] for name in SARI_COLUMNS},
            'final': final, 'line': sari_sentence(facts).split(': ', 1)[1].rstrip('.'),
            'week': kw(facts['week']), 'weekShort': kw(facts['week'], False),
            'facts': [{'key': keys[name], 'name': name, 'n': int(n), 'text': fmt_de(n, 0)}
                      for name, n in facts['counts'].items()]}


def cover_stand(weeks, sari):
    """The cover's two Datenstand lines: the newest week per source with SARI's
    final week, one shared year said once ('Abwasser KW 50 · Sentinel KW 50 ·
    SARI KW 48 · 2026'), and SARI's provisional weeks ('SARI KW 49–50 vorläufig')."""
    days = {**weeks, 'SARI': dt.date.fromisoformat(sari['days'][sari['final']])}
    years = {d.isocalendar()[0] for d in days.values()}
    if len(years) == 1:
        first = ' · '.join(f'{k} {kw(d, False)}' for k, d in days.items()) + f' · {years.pop()}'
    else:
        first = ' · '.join(f'{k} {kw(d)}' for k, d in days.items())
    prov = sari['weeks'][sari['final'] + 1:]
    second = f"SARI {prov[0]}{'–' + prov[-1][3:] if len(prov) > 1 else ''} vorläufig"
    return [first, second]


def slide_data(data_dir):
    """Everything the four slides show, or None when an input is missing or
    incomplete (the post then keeps its single image)."""
    data_dir = Path(data_dir)
    try:
        weeks = newest_weeks(data_dir)
        ww = wastewater(data_dir)
        if not ww or 'Abwasser' not in weeks:
            return None
        items, ww_items, series = ww
        groups = week_groups(items)
        sentinel = sentinel_slide(data_dir, weeks['Abwasser'])
        sari = sari_slide(data_dir, weeks['Abwasser'])
        dots = austria_map(plant_classes(data_dir)[0])
        if not sentinel or not sari or not dots:
            return None
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        # A readable file with unexpected content costs the carousel, never the post
        print(f'::warning title=Carousel left out::{type(e).__name__}')
        return None
    week = weeks['Abwasser']
    first, last = min(i['week'] for i in items), max(i['week'] for i in items)
    week_range = kw(last, False) if first == last else f'{kw(first, False)}–{kw(last, False)[3:]}'
    return {
        'parts': group_parts(groups), 'partsShort': group_parts(groups, short=True),
        # SARI: the newest week of the charted patient.json series, not newest_weeks' (which
        # also reads krankenanstalt.json and can be a week ahead of it)
        'stand': {**{k: kw(d) for k, d in weeks.items()}, 'SARI': kw(dt.date.fromisoformat(sari['days'][-1]))},
        'coverStand': cover_stand(weeks, sari),
        'ww': {'items': ww_items, 'series': series, 'week': kw(week), 'weekShort': kw(week, False),
               'weekRange': week_range},
        'map': dots,
        'sentinel': sentinel, 'sari': sari,
    }


def alt_texts(data, summary, sentinel, sari):
    """The four slides' alt texts (the same for both sets) from slide_data, the
    Wochensatz and the glance card's Sentinel and SARI facts, each starting
    'Grafik von virenradar.at.' like the single image's."""
    ww, sen, sar = data['ww'], data['sentinel'], data['sari']
    found = [d['cls'] for d in data['map']['dots']]
    legend = ', '.join(f'{found.count(cls)} {label}' for cls, label in LABELS.items() if cls in found)
    values = ', '.join(f"{i['name']} {i['value']}" for i in ww['items'])
    shares = ', '.join(f"{f['name']} {f['pct']}" for f in sen['facts'])
    admissions = ', '.join(f"{f['name']} {f['text']}" for f in sar['facts'])
    prov = sar['weeks'][sar['final'] + 1:]
    head = 'Grafik von virenradar.at.'
    return [
        f'{head} Wochenüberblick. {summary} {sentinel_sentence(sentinel, tail=False)} '
        f'{sari_sentence(sari, long=True)} Karte von Österreich, SARS-CoV-2-Trend je Kläranlage: {legend}.',
        f"{head} Viruslast im Abwasser, Österreich, 6 Monate bis {ww['week']}, je Virus eigene Skala: {values} "
        f'Mio. Genkopien pro Einwohner:in. {summary} Quelle: AGES.',
        f"{head} Sentinel {sen['week']}: Anteil positiver Proben {shares} bei {fmt_de(sen['eins'], 0)} "
        f"Einsendungen; Verlauf {sen['weeks'][0]} bis {sen['weekShort']}. Quelle: MedUni Wien.",
        f"{head} SARI-Spitalsaufnahmen je Woche, {sar['weeks'][0]} bis {kw(dt.date.fromisoformat(sar['days'][-1]))}. "
        f"{sar['weekShort']}, letzte vollständige Woche: {admissions}; {' und '.join(prov)} vorläufig. "
        'Quelle: Dachverband der Sozialversicherungsträger (CC BY 4.0).',
    ]


# ---------- fingerprint, manifest, verification ----------

def canonical(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def fingerprint(data):
    """sha256 over everything that shapes the images: the slide data, template,
    font, logo and RENDERER_VERSION (each part length-prefixed)."""
    h = hashlib.sha256()
    for part in (str(RENDERER_VERSION).encode(), canonical(data).encode('utf-8'),
                 TEMPLATE.read_bytes(), FONT.read_bytes(), LOGO.read_bytes()):
        h.update(len(part).to_bytes(8, 'big') + part)
    return h.hexdigest()


def image_info(blob):
    """('png' | 'jpg', width, height) from the file's own header; ValueError otherwise."""
    if blob[:8] == PNG_MAGIC and blob[12:16] == b'IHDR' and len(blob) >= 24:
        return ('png', *struct.unpack('>II', blob[16:24]))
    if blob[:3] == JPEG_MAGIC:
        i = 2
        while i + 9 <= len(blob):
            if blob[i] != 0xFF:
                break
            marker, length = blob[i + 1], struct.unpack('>H', blob[i + 2:i + 4])[0]
            # Start of frame (baseline, progressive, …), not DHT, JPG or DAC
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                height, width = struct.unpack('>HH', blob[i + 5:i + 9])
                return 'jpg', width, height
            i += 2 + length
    raise ValueError('not a PNG or JPEG with readable dimensions')


def file_entry(path, blob):
    """A manifest entry for blob; ValueError when it is no readable image."""
    _, width, height = image_info(blob)
    return {'path': path, 'sha256': hashlib.sha256(blob).hexdigest(), 'bytes': len(blob),
            'width': width, 'height': height}


def read_manifest(folder):
    """carousel.json in folder as a dict, or None when missing or unreadable."""
    try:
        manifest = json.loads((Path(folder) / MANIFEST).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return manifest if isinstance(manifest, dict) else None


def set_problems(folder, manifest, name):
    """What is wrong with one set (ig or xb) in folder against its manifest; []
    when usable: exactly the four paths in order, four distinct files, each
    matching its hash, size, type, dimensions and byte limit."""
    ext, width, height, limit = SETS[name]
    files = [f for f in (manifest or {}).get('files') or [] if isinstance(f, dict)
             and str(f.get('path', '')).startswith(f'{CAROUSEL_DIR}/{name}-')]
    if [f.get('path') for f in files] != set_paths(name):
        return [f'{name}: files are not {", ".join(set_paths(name))}']
    # Field types first: a hand-edited or damaged manifest is unusable (stale), never an exception
    if not all(isinstance(f.get('sha256'), str) and all(type(f.get(k)) is int for k in ('bytes', 'width', 'height'))
               for f in files):
        return [f'{name}: manifest entries malformed']
    problems = []
    for f in files:
        try:
            blob = (Path(folder) / Path(f['path']).name).read_bytes()
            got = file_entry(f['path'], blob)
        except (OSError, ValueError) as e:
            problems.append(f"{f['path']}: {type(e).__name__}")
            continue
        if got != {k: f.get(k) for k in got}:
            problems.append(f"{f['path']}: differs from the manifest")
        elif (Path(f['path']).suffix != f'.{ext}' or image_info(blob)[0] != ext
              or (got['width'], got['height']) != (width, height) or got['bytes'] > limit):
            problems.append(f"{f['path']}: {got['width']}x{got['height']}, {got['bytes']} bytes, not this set's {ext}")
    if len({f.get('sha256') for f in files}) != SLIDES:
        problems.append(f'{name}: two slides are the same file')
    return problems


def fresh_manifest(folder, fp):
    """The manifest in folder when it was written for fingerprint fp and lists
    exactly the eight files in order, else None. --check and post_social use
    the same rule, so a manifest the posts cannot use is always stale."""
    manifest = read_manifest(folder)
    if not manifest or manifest.get('version') != 1 or manifest.get('fingerprint') != fp:
        return None
    files = manifest.get('files')
    expected = [path for name in SETS for path in set_paths(name)]
    if not isinstance(files, list) or [f.get('path') if isinstance(f, dict) else None for f in files] != expected:
        return None
    return manifest


def problems(folder, fp):
    """Everything wrong with the carousel in folder for fingerprint fp; [] when fresh."""
    manifest = fresh_manifest(folder, fp)
    if manifest is None:
        return ['no valid manifest for this data and renderer']
    return [p for name in SETS for p in set_problems(folder, manifest, name)]


def is_stale(data_dir):
    """True when a carousel is possible and carousel/ does not hold it."""
    return check(data_dir)[0]


def check(data_dir):
    """(stale, story_stale): the carousel as is_stale; the story video when a carousel is
    possible and carousel/ holds no verified video for the current Abwasser week."""
    data = slide_data(data_dir)
    if data is None:
        return False, False
    folder = Path(data_dir) / CAROUSEL_DIR
    return bool(problems(folder, fingerprint(data))), fresh_story(folder, story_week(data_dir)) is None


# ---------- rendering ----------

# Layout gate, run in the page. Every image: text inside a 34 px margin (the
# Instagram 3:4 profile grid cuts that much left and right) and inside its card.
# X/Bluesky: headline, numbers and chart inside the centred 16:9 band (y 262.5–937.5),
# no line outside the card cut by a 16:9, 3:2 or 4:3 crop, the cover's map at
# least 440 px wide and at most 24 px below its caption, the cover rows fitting,
# every headline within its height (three lines on Instagram, two on X/Bluesky, at full size),
# the Instagram cover's map at least 220 px high.
CHECK = """() => [...document.querySelectorAll('.slide')].flatMap(s => {
    const r = s.getBoundingClientRect(), out = [], xb = s.classList.contains('xb');
    const box = e => { const b = e.getBoundingClientRect(); return [b.left - r.left, b.top - r.top, b.right - r.left, b.bottom - r.top].map(Math.round); };
    const say = e => (e.className.baseVal ?? e.className) || e.tagName;
    s.querySelectorAll('.top, .kicker, h1, .sub, .card, .foot, .stand, .credit, .end-label, .now-pill, .kpi > div, .k-name, .k-val, .k-note, .legend, .row, .card-note, .p-chart').forEach(e => {
        const [x0, y0, x1, y1] = box(e);
        if (x0 < 34 || x1 > r.width - 34 || y0 < 34 || y1 > r.height - 34)
            out.push(`${s.id}: ${say(e)} outside the margin (${x0},${y0},${x1},${y1})`);
        if (e.scrollWidth > e.clientWidth + 1 && !e.matches('.card, .foot, .top'))
            out.push(`${s.id}: ${say(e)} overflows its box: ${e.textContent.trim().slice(0, 40)}`);
    });
    const card = s.querySelector('.card').getBoundingClientRect();
    s.querySelectorAll('.card h1, .card .kpi > div, .card .end-label, .card .now-pill, .card .legend, .card .row, .card .k-name, .card .k-val, .card .k-note, .card .p-chart, .card .p-chart text, .card .chart-wrap, .card .cap, .card .map-box, .card .map-side').forEach(e => {
        const b = e.getBoundingClientRect();
        if (b.left < card.left + 16 || b.right > card.right - 16 || b.top < card.top + 16 || b.bottom > card.bottom - 16)
            out.push(`${s.id}: ${say(e)} leaves its card: ${e.textContent.trim().slice(0, 40)}`);
        const [, y0, , y1] = box(e);
        if (xb && (y0 < 262.5 || y1 > 937.5)) out.push(`${s.id}: ${say(e)} outside the 16:9 band (${y0}-${y1})`);
    });
    if (xb) for (const [name, h] of [['16:9', 675], ['3:2', 800], ['4:3', 900]]) {
        s.querySelectorAll('.top, .kicker, .sub, .stand, .credit').forEach(e => {
            const [, y0, , y1] = box(e);
            for (const edge of [(1200 - h) / 2, (1200 + h) / 2])
                if (y1 > y0 && y0 < edge && y1 > edge) out.push(`${s.id}: ${say(e)} is cut by the ${name} crop at y ${edge} (${y0}-${y1})`);
        });
    }
    if (xb && s.querySelector('.foot').getBoundingClientRect().top < card.bottom + 10) out.push(`${s.id}: foot touches the card`);
    const side = s.querySelector('.map-side');
    if (xb && side) {
        const cap = side.querySelector('.cap').getBoundingClientRect(), map = side.querySelector('svg').getBoundingClientRect();
        if (map.width < 440) out.push(`${s.id}: map only ${Math.round(map.width)} px wide`);
        if (map.top - cap.bottom > 24) out.push(`${s.id}: map ${Math.round(map.top - cap.bottom)} px below its caption`);
    }
    // The headline fitting (fitText) stops at its smallest size: anything longer squeezes the chart
    s.querySelectorAll('h1').forEach(h => {
        const height = h.getBoundingClientRect().height, budget = headlineBudget(xb ? 'xb' : 'ig');
        if (height > budget) out.push(`${s.id}: headline ${Math.round(height)} px high, more than ${Math.round(budget)}`);
    });
    // The Instagram cover's map must keep a readable size below the rows
    s.querySelectorAll('.ig .card > .map-box').forEach(e => {
        if (e.getBoundingClientRect().height < 220) out.push(`${s.id}: map only ${Math.round(e.getBoundingClientRect().height)} px high`);
    });
    s.querySelectorAll('.rows').forEach(e => {
        if (e.scrollHeight > e.clientHeight + 1) out.push(`${s.id}: cover rows overflow by ${e.scrollHeight - e.clientHeight} px`);
    });
    return out;
})"""


def page_html(data):
    """The template with Inter, the logo and the slide data embedded."""
    font = base64.b64encode(FONT.read_bytes()).decode('ascii')
    face = (f"@font-face{{font-family:'Inter';font-weight:100 900;font-style:normal;"
            f"src:url(data:font/woff2;base64,{font}) format('woff2')}}")
    logo = re.sub(r'\s+', ' ', LOGO.read_text(encoding='utf-8')).strip()
    payload = json.dumps(data, ensure_ascii=False).replace('</', '<\\/')
    html = TEMPLATE.read_text(encoding='utf-8')
    for mark, value in (('/*FONT_FACE*/', face), ('/*LOGO*/', logo), ('/*DATA*/null', payload)):
        if html.count(mark) != 1:
            raise ValueError(f'template must contain {mark} once')
        html = html.replace(mark, value)
    return html


class RenderError(Exception):
    pass


def screenshots(html):
    """{slide id: PNG bytes} for the eight slides; RenderError on any page error,
    console warning or error, or layout problem. Imports Playwright lazily."""
    from playwright.sync_api import sync_playwright
    messages = []
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
        page_file = Path(tmp) / 'carousel.html'
        page_file.write_text(html, encoding='utf-8')
        browser = p.chromium.launch()
        try:
            context = browser.new_context(viewport=VIEWPORT, device_scale_factor=1, locale='de-AT',
                                          timezone_id='UTC')
            page = context.new_page()
            page.on('pageerror', lambda e: messages.append(f'page error: {e}'))
            page.on('console', lambda m: messages.append(f'console {m.type}: {m.text}')
                    if m.type in ('error', 'warning') else None)
            page.goto(page_file.as_uri())
            page.wait_for_function('window.__ready === true || window.__error !== undefined',
                                   timeout=RENDER_TIMEOUT_MS)
            error = page.evaluate('window.__error')
            if error:
                raise RenderError(f'page: {error}')
            messages += page.evaluate(CHECK)
            if messages:
                raise RenderError('; '.join(messages))
            return {f'{name}-{n}': page.locator(f'#{name}-{n}').screenshot()
                    for name in SETS for n in range(1, SLIDES + 1)}
        finally:
            browser.close()


def encode(png, name):
    """A screenshot as the set's file: JPEG for Instagram (quality 90, 4:4:4, as
    ig.jpg), an optimised RGB PNG for X/Bluesky. Imports Pillow lazily."""
    from PIL import Image
    img = Image.open(io.BytesIO(png)).convert('RGB')
    buf = io.BytesIO()
    if SETS[name][0] == 'jpg':
        img.save(buf, format='JPEG', quality=90, subsampling=0, optimize=True)
    else:
        img.save(buf, format='PNG', optimize=True)
    return buf.getvalue()


def render(data_dir, out):
    """Render the current carousel into out (eight images, manifest last).
    Returns the manifest; raises when no carousel is possible or a check fails."""
    data = slide_data(data_dir)
    if data is None:
        raise RenderError('no carousel possible for this data')
    shots = screenshots(page_html(data))
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    files = []
    for name, (ext, width, height, limit) in SETS.items():
        for n, path in enumerate(set_paths(name), 1):
            blob = encode(shots[f'{name}-{n}'], name)
            entry = file_entry(path, blob)
            if (entry['width'], entry['height']) != (width, height) or entry['bytes'] > limit:
                raise RenderError(f"{path}: {entry['width']}x{entry['height']}, {entry['bytes']} bytes")
            (out / Path(path).name).write_bytes(blob)
            files.append(entry)
    manifest = {'version': 1, 'fingerprint': fingerprint(data), 'files': files}
    (out / MANIFEST).write_text(json.dumps(manifest, indent=1) + '\n', encoding='utf-8')
    return manifest


def write_file(path, blob):
    """Written in place, no temporary file that a kill could leave for `git add -A`:
    the manifest is gone until the last write, so a partial file is never used."""
    path.write_bytes(blob)


def promote(data_dir, src):
    """Verify the rendered set in src against the current data and move it into
    data_dir/carousel: the old manifest goes first and the new one comes last,
    so an interrupted promotion leaves a set without manifest (unusable, stale)."""
    data = slide_data(data_dir)
    if data is None:
        raise RenderError('no carousel possible for this data')
    fp = fingerprint(data)
    found = problems(src, fp)
    if found:
        raise RenderError('rendered set: ' + '; '.join(found))
    dst = Path(data_dir) / CAROUSEL_DIR
    dst.mkdir(exist_ok=True)
    (dst / MANIFEST).unlink(missing_ok=True)
    for name in SETS:
        for path in set_paths(name):
            write_file(dst / Path(path).name, (Path(src) / Path(path).name).read_bytes())
    write_file(dst / MANIFEST, (Path(src) / MANIFEST).read_bytes())
    found = problems(dst, fp)
    if found:
        raise RenderError('promoted set: ' + '; '.join(found))


# ---------- story video ----------

MP4_CONTAINERS = {b'moov', b'trak', b'mdia', b'minf', b'stbl'}


def mp4_boxes(blob, start=0, end=None):
    """(type, payload start, end) of each box in blob[start:end]; ValueError on a box
    that runs past its parent."""
    end = len(blob) if end is None else end
    while start < end:
        if start + 8 > end:
            raise ValueError('truncated box')
        size, kind = struct.unpack('>I4s', blob[start:start + 8])
        head = 8
        if size == 1:
            if start + 16 > end:
                raise ValueError('truncated box')
            size, head = struct.unpack('>Q', blob[start + 8:start + 16])[0], 16
        elif size == 0:
            size = end - start
        if size < head or start + size > end:
            raise ValueError(f'box {kind!r} runs past its parent')
        yield kind, start + head, start + size
        start += size


def mp4_info(blob):
    """{'width', 'height', 'duration', 'codecs'} of an MP4 from its own boxes; ValueError
    unless it starts with ftyp, has moov before mdat (Meta: moov at the front) and no edit
    list (an `edts` box, which Meta refuses). Width and height from the video track's
    tkhd, the duration from mvhd, the codecs from each track's sample description."""
    try:
        top = [kind for kind, _, _ in mp4_boxes(blob)]
        if not top or top[0] != b'ftyp':
            raise ValueError('not an MP4 (no ftyp first)')
        if b'moov' not in top or b'mdat' not in top or top.index(b'moov') > top.index(b'mdat'):
            raise ValueError('moov must come before mdat')
        info = {'width': None, 'height': None, 'duration': None, 'codecs': []}

        def walk(start, end):
            for kind, s, e in mp4_boxes(blob, start, end):
                if kind == b'edts':
                    raise ValueError('edit list')
                if kind in MP4_CONTAINERS:
                    walk(s, e)
                elif kind == b'mvhd':
                    scale, duration = (struct.unpack('>IQ', blob[s + 20:s + 32]) if blob[s] == 1
                                       else struct.unpack('>II', blob[s + 12:s + 20]))
                    info['duration'] = duration / scale
                elif kind == b'tkhd':
                    width, height = struct.unpack('>II', blob[e - 8:e])
                    if width:
                        info['width'], info['height'] = width >> 16, height >> 16
                elif kind == b'stsd':
                    info['codecs'].append(blob[s + 12:s + 16].decode('latin-1'))

        walk(*next((s, e) for kind, s, e in mp4_boxes(blob) if kind == b'moov'))
    except (struct.error, ZeroDivisionError) as e:
        raise ValueError(f'unreadable MP4 ({type(e).__name__})') from None
    if None in info.values():
        raise ValueError('no video track or duration')
    info['codecs'].sort()
    return info


def story_entry(blob):
    """The manifest entry of a story video; ValueError unless it is 1080x1920, H.264 with
    AAC, STORY_DURATION long (±0.2 s) and within STORY_MAX_BYTES."""
    info = mp4_info(blob)
    if (info['width'], info['height']) != STORY_SIZE or info['codecs'] != STORY_CODECS:
        raise ValueError(f"{info['width']}x{info['height']} {'/'.join(info['codecs'])}, not the story's")
    if abs(info['duration'] - STORY_DURATION) > 0.2 or len(blob) > STORY_MAX_BYTES:
        raise ValueError(f"{info['duration']:.2f} s, {len(blob)} bytes")
    return {'path': STORY_FILE, 'sha256': hashlib.sha256(blob).hexdigest(), 'bytes': len(blob),
            'width': info['width'], 'height': info['height'], 'duration': round(info['duration'], 3)}


def story_week(data_dir):
    """The current Abwasser week ('2026-W50', as in the post id), or None."""
    weeks = newest_weeks(Path(data_dir))
    return week_key(weeks['Abwasser']) if 'Abwasser' in weeks else None


def story_args(inputs, out):
    """ffmpeg's arguments for the story video from the four ig slides: each held STORY_HOLD
    seconds, padded to STORY_SIZE at STORY_TOP, a STORY_FADE crossfade between them, and a
    silent audio track."""
    width, height = SETS['ig'][1:3]
    frame = (f'scale={width}:{height}:out_range=tv:out_color_matrix=bt709,'
             f'pad={STORY_SIZE[0]}:{STORY_SIZE[1]}:0:{STORY_TOP}:0x{STORY_BG},format=yuv420p,setsar=1')
    graph, last = [f'[{n}]{frame}[s{n}]' for n in range(SLIDES)], 's0'
    for n in range(1, SLIDES):
        label = 'v' if n == SLIDES - 1 else f'x{n}'
        graph.append(f'[{last}][s{n}]xfade=transition=fade:duration={STORY_FADE}:offset={n * STORY_HOLD}[{label}]')
        last = label
    args = ['-v', 'error', '-y']
    for path in inputs:
        args += ['-loop', '1', '-framerate', str(STORY_FPS), '-t', str(STORY_HOLD + STORY_FADE), '-i', str(path)]
    return args + ['-f', 'lavfi', '-t', str(STORY_DURATION), '-i', 'anullsrc=channel_layout=mono:sample_rate=48000',
                   '-filter_complex', ';'.join(graph), '-map', '[v]', '-map', f'{SLIDES}:a', *STORY_ENCODE,
                   '-t', str(STORY_DURATION), str(out)]


def story_fingerprint(week):
    """sha256 over STORY_VERSION, the Abwasser week and the recipe (story_args without file names)."""
    recipe = story_args([f'ig-{n}.jpg' for n in range(1, SLIDES + 1)], 'story.mp4')
    return hashlib.sha256(canonical([STORY_VERSION, week, recipe]).encode('utf-8')).hexdigest()


def fresh_story(folder, week):
    """story.json in folder when it was made for this Abwasser week and recipe and its video
    verifies (hash, size, story_entry), else None. --check and post_social use the same rule."""
    try:
        story = json.loads((Path(folder) / STORY_MANIFEST).read_text(encoding='utf-8'))
        if (not week or story.get('version') != STORY_VERSION or story.get('week') != week
                or story.get('fingerprint') != story_fingerprint(week) or story['file'].get('path') != STORY_FILE):
            return None
        if story_entry((Path(folder) / Path(STORY_FILE).name).read_bytes()) != story['file']:
            return None
        return story
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def usable_story(data_dir, week):
    """story.json when its video is fresh for `week` (fresh_story) and was made from the
    ig set that is fresh for the current data, file for file (`sources`); else None. A
    video of the week's earlier slides (Sentinel, SARI or Abwasser revised since) is never
    posted: the story takes its image then, and nothing renders again before the next week."""
    story = fresh_story(Path(data_dir) / CAROUSEL_DIR, week)
    data = story and slide_data(data_dir)
    if not data:
        return None
    folder = Path(data_dir) / CAROUSEL_DIR
    manifest = fresh_manifest(folder, fingerprint(data))
    if manifest is None or set_problems(folder, manifest, 'ig'):
        return None
    ig = [f['sha256'] for f in manifest['files'] if f['path'] in set_paths('ig')]
    return story if story.get('sources') == ig else None


def story_manifest(week, sources, blob):
    """story.json for a video made for `week` from the ig files with SHA-256 `sources`."""
    return {'version': STORY_VERSION, 'fingerprint': story_fingerprint(week), 'week': week,
            'sources': sources, 'file': story_entry(blob)}


def ffmpeg_exe():
    """The pinned imageio-ffmpeg binary (requirements-smoke.txt), else ffmpeg on PATH."""
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError):
        exe = shutil.which('ffmpeg')
        if not exe:
            raise RenderError('no ffmpeg (pip install imageio-ffmpeg)') from None
        return exe


def render_story(data_dir, out):
    """Encode the story video from data_dir's fresh ig set into out (story.mp4, then
    story.json); returns the manifest. RenderError without a fresh ig set, on an ffmpeg
    failure (its last line, at most 200 characters) or a video off the spec."""
    data, week = slide_data(data_dir), story_week(data_dir)
    if data is None or week is None:
        raise RenderError('no carousel possible for this data')
    folder = Path(data_dir) / CAROUSEL_DIR
    manifest = fresh_manifest(folder, fingerprint(data))
    if manifest is None or set_problems(folder, manifest, 'ig'):
        raise RenderError('no fresh Instagram set to make the story video from')
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    video = out / Path(STORY_FILE).name
    inputs = [folder / Path(path).name for path in set_paths('ig')]
    try:
        done = subprocess.run([ffmpeg_exe(), *story_args(inputs, video)], capture_output=True, timeout=STORY_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as e:
        raise RenderError(f'ffmpeg: {type(e).__name__}') from None
    if done.returncode:
        last = (done.stderr.decode('utf-8', 'replace').strip().splitlines() or [''])[-1]
        raise RenderError(f'ffmpeg exit {done.returncode}: {last[:200]}')
    try:
        story = story_manifest(week, [f['sha256'] for f in manifest['files'] if f['path'] in set_paths('ig')],
                               video.read_bytes())
    except (OSError, ValueError) as e:
        raise RenderError(f'{STORY_FILE}: {e}') from None
    (out / STORY_MANIFEST).write_text(json.dumps(story, indent=1) + '\n', encoding='utf-8')
    return story


def promote_story(data_dir, src):
    """Verify the video in src against the current Abwasser week and move it into
    data_dir/carousel: story.json goes first and comes back last, so an interrupted
    promotion leaves a video without manifest (unusable, stale). The carousel's own
    files are never touched."""
    week = story_week(data_dir)
    if fresh_story(src, week) is None:
        raise RenderError(f'rendered story video: not a verified video for {week}')
    dst = Path(data_dir) / CAROUSEL_DIR
    dst.mkdir(exist_ok=True)
    (dst / STORY_MANIFEST).unlink(missing_ok=True)
    for name in (Path(STORY_FILE).name, STORY_MANIFEST):
        write_file(dst / name, (Path(src) / name).read_bytes())
    if fresh_story(dst, week) is None:
        raise RenderError('promoted story video does not verify')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--data-dir', required=True, type=Path, help='checkout of the data branch')
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check', action='store_true', help='print stale=true|false')
    mode.add_argument('--render', action='store_true', help='render into --out')
    mode.add_argument('--promote', type=Path, metavar='DIR', help='verify DIR and replace carousel/ with it')
    mode.add_argument('--render-story', action='store_true', help='encode the story video into --out')
    mode.add_argument('--promote-story', type=Path, metavar='DIR', help='verify DIR and move its video into carousel/')
    ap.add_argument('--out', type=Path, help='output directory for --render and --render-story')
    a = ap.parse_args(argv)
    if a.check:
        stale, story = check(a.data_dir)
        print(f'stale={str(stale).lower()}\nstory_stale={str(story).lower()}')
        return 0
    if (a.render or a.render_story) and not a.out:
        ap.error('--render and --render-story need --out')
    if a.render_story or a.promote_story:
        try:
            if a.render_story:
                f = render_story(a.data_dir, a.out)['file']
                print(f"{f['path']}: {f['width']}x{f['height']}, {f['duration']} s, {f['bytes']} bytes")
            else:
                promote_story(a.data_dir, a.promote_story)
                print(f'Promoted the story video to {a.data_dir / STORY_FILE}')
        except RenderError as e:
            print(f'::warning title=Story video not rendered::{e}')
            return 1
        return 0
    try:
        if a.render:
            start = time.monotonic()
            manifest = render(a.data_dir, a.out)
            for f in manifest['files']:
                print(f"{f['path']}: {f['width']}x{f['height']}, {f['bytes']} bytes")
            print(f'Rendered in {time.monotonic() - start:.1f} s')
        else:
            promote(a.data_dir, a.promote)
            print(f'Promoted to {a.data_dir / CAROUSEL_DIR}')
    except RenderError as e:
        print(f'::warning title=Carousel not rendered::{e}')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
