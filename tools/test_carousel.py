#!/usr/bin/env python3
"""Render checks for the weekly carousel (tools/build_carousel.py).

Renders the slides of synthetic edge cases built from tools/testdata (always
there, so the checks always run: the 211-character Wochensatz, a falling week, mixed sample weeks, all
six map classes, four- and five-digit numbers, zeros everywhere, a year
change) through Chromium and the layout gate: any page error, console warning
or error, missing Inter weight, text outside its margin, card or crop band
fails. Every image must have its exact size and stay under its byte limit;
--render must write a set that --check accepts. With --data-dir, today's data
of a checkout of the data branch is rendered too (skipped when no carousel is
possible there).

Needs Playwright with Chromium and Pillow (requirements-smoke.txt and
requirements.txt), and the network for ECharts from jsDelivr:
  uv run --with playwright --with pillow python tools/test_carousel.py [--data-dir <data checkout>] [--out DIR]
--out keeps every rendered image (<case>-<slide>.png) for a look by eye.
"""

import argparse
import copy
import sys
import tempfile
import unittest
from pathlib import Path

import build_carousel as bc
from build_feed import LABELS

TESTDATA = Path(__file__).resolve().parent / 'testdata'
DATA_DIR = None
OUT = None
NBSP = ' '


def worst(d):
    """All three viruses rising strongly with plant counts, each in its own week: 211 characters."""
    weeks = ('KW 50/2026', 'KW 49/2026', 'KW 48/2026')
    counts = (18, 11, 14)
    names = ('SARS-CoV-2', 'Influenza', 'RSV')
    d['parts'] = [(f'{n} steigt stark', f'{c} von 20 Kläranlagen steigend, {w}') for n, c, w in zip(names, counts, weeks)]
    d['partsShort'] = [(f'{n} steigt stark', w) for n, w in zip(names, weeks)]
    for item, c, w in zip(d['ww']['items'], counts, weeks):
        item.update(cls='strong', label='steigt stark', count=[c, 20], week=w)
    d['ww']['weekRange'] = 'KW 48–50'


def falling(d):
    d['parts'] = [('SARS-CoV-2 sinkt', '17 von 20 Kläranlagen sinkend'), ('Influenza niedrig', None),
                  ('RSV sinkt', '5 von 20 Kläranlagen sinkend')]
    d['partsShort'] = [(head, None) for head, _ in d['parts']]
    for item, (cls, count) in zip(d['ww']['items'], (('down', [17, 20]), ('low', None), ('down', [5, 20]))):
        item.update(cls=cls, label=LABELS[cls], count=count)


def mixed_weeks(d):
    d['parts'] = [('SARS-CoV-2 steigt', '20 von 20 Kläranlagen steigend, KW 50/2026'),
                  ('Influenza niedrig', 'KW 50/2026'), ('RSV niedrig', 'KW 49/2026')]
    d['partsShort'] = [('SARS-CoV-2 steigt', 'KW 50/2026'), ('Influenza niedrig', 'KW 50/2026'),
                       ('RSV niedrig', 'KW 49/2026')]
    d['ww']['items'][2]['week'] = 'KW 49/2026'
    d['ww']['weekRange'] = 'KW 49–50'


def six_classes(d):
    classes = list(LABELS)
    for i, dot in enumerate(d['map']['dots']):
        dot['cls'] = classes[i % len(classes)]


def big_numbers(d):
    """Four- and five-digit values in every slot that shows a number."""
    for item in d['ww']['items']:
        item['value'] = '12.345'
    for key, series in d['ww']['series'].items():
        d['ww']['series'][key] = [[x, 12345.0 * (i + 1) / len(series)] for i, (x, _) in enumerate(series)]
    s = d['sentinel']
    s['eins'] = 12345
    for f in s['facts']:
        f.update(n=4321, pct=f'35,0{NBSP}%', share=0.35)
    s['line'] = f'SARS-CoV-2 35,0{NBSP}%, Influenza 35,0{NBSP}%, RSV 35,0{NBSP}% positiv'
    r = d['sari']
    for key in r['series']:
        r['series'][key] = [1000 + 150 * i for i in range(len(r['weeks']))]
    for f in r['facts']:
        f.update(n=2350, text='2.350')
    r['line'] = 'SARS-CoV-2 2.350, Influenza 2.350, RSV 2.350'


def zeros(d):
    for item in d['ww']['items']:
        item.update(cls='low', label='niedrig', count=None, value='0')
    for key in d['ww']['series']:
        d['ww']['series'][key] = [[x, 0.0] for x, _ in d['ww']['series'][key]]
    d['parts'] = d['partsShort'] = [('SARS-CoV-2, Influenza und RSV niedrig', None)]
    s = d['sentinel']
    for key in s['series']:
        s['series'][key] = [0.0] * len(s['weeks'])
    for f in s['facts']:
        f.update(n=0, pct=f'0{NBSP}%', share=0.0)
    s['line'] = f'SARS-CoV-2 0{NBSP}%, Influenza 0{NBSP}%, RSV 0{NBSP}% positiv'
    r = d['sari']
    for key in r['series']:
        r['series'][key] = [0] * len(r['weeks'])
    for f in r['facts']:
        f.update(n=0, text='0')
    r['line'] = 'SARS-CoV-2 0, Influenza 0, RSV 0'


def year_change(d):
    """Sentinel and SARI weeks across KW 53/2026 into 2027; each Datenstand week with its year."""
    labels = [f'KW {w:02d}' for w in range(43, 54)] + ['KW 01']
    d['sentinel'].update(weeks=labels, week='KW 01/2027', weekShort='KW 01')
    d['sari'].update(weeks=labels, week='KW 52/2026', weekShort='KW 52', final=9)
    d['ww'].update(week='KW 01/2027', weekShort='KW 01', weekRange='KW 01')
    d['stand'] = {'Abwasser': 'KW 01/2027', 'Sentinel': 'KW 01/2027', 'SARI': 'KW 01/2027'}
    d['coverStand'] = ['Abwasser KW 01/2027 · Sentinel KW 01/2027 · SARI KW 52/2026', 'SARI KW 53–01 vorläufig']


CASES = {'worst': worst, 'falling': falling, 'mixed-weeks': mixed_weeks, 'six-classes': six_classes,
         'big-numbers': big_numbers, 'zeros': zeros, 'year-change': year_change}


class RenderChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = bc.slide_data(TESTDATA)
        assert cls.base is not None, 'tools/testdata must allow a carousel'

    def check(self, name, data):
        """Render data; every image at its size and under its limit (the gate raises on anything else)."""
        shots = bc.screenshots(bc.page_html(data))
        self.assertEqual(sorted(shots), sorted(f'{s}-{n}' for s in bc.SETS for n in range(1, bc.SLIDES + 1)))
        for slide, png in shots.items():
            kind, width, height, limit = bc.SETS[slide.split('-')[0]]
            blob = bc.encode(png, slide.split('-')[0])
            self.assertEqual(bc.image_info(blob), (kind, width, height), slide)
            self.assertLessEqual(len(blob), limit, slide)
            if OUT:
                (OUT / f'{name}-{slide}.png').write_bytes(png)

    def test_today(self):
        data = DATA_DIR and bc.slide_data(DATA_DIR)
        if not data:
            self.skipTest('no --data-dir, or no carousel possible for it')
        self.check('today', data)

    def test_testdata(self):
        self.check('testdata', self.base)

    def test_edge_cases(self):
        for name, change in CASES.items():
            with self.subTest(name):
                data = copy.deepcopy(self.base)
                change(data)
                self.check(name, data)

    def test_render_writes_a_fresh_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = bc.render(TESTDATA, tmp)
            self.assertEqual(bc.problems(tmp, bc.fingerprint(self.base)), [])
            self.assertEqual([f['path'] for f in manifest['files']], bc.set_paths('ig') + bc.set_paths('xb'))

    def test_gate_catches_overflow(self):
        """The gate is live: a headline no fitting can save fails the render."""
        data = copy.deepcopy(self.base)
        data['parts'] = [('SARS-CoV-2 ' + 'sehr ' * 60 + 'lang', None)]
        with self.assertRaises(bc.RenderError):
            bc.screenshots(bc.page_html(data))


def main():
    global DATA_DIR, OUT
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--data-dir', type=Path, help="checkout of the data branch, to render today's data too")
    ap.add_argument('--out', type=Path, help='keep the rendered images here')
    a, rest = ap.parse_known_args()
    DATA_DIR, OUT = a.data_dir, a.out
    if OUT:
        OUT.mkdir(parents=True, exist_ok=True)
    unittest.main(argv=[sys.argv[0], *rest], verbosity=2)


if __name__ == '__main__':
    main()
