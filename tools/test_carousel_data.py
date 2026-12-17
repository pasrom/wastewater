#!/usr/bin/env python3
"""Unit checks for the carousel files: build_carousel.py's slide data, manifest,
--check and --promote, the slide template against index.html, the Instagram
carousel probe and fetch-data.yml's carousel steps.

Kept out of test_post_social.py on purpose: that one gates every post (fetch-data.yml,
"Check post texts"), and a carousel, template or workflow change must never hold
back the single-image post. So test_post_social.py never imports build_carousel;
the checks that the carousel cannot touch a post live here too.

Standard library only, no network; smoke-test.yml runs it after each deploy.
Locally: python3 tools/test_carousel_data.py
"""

import contextlib
import datetime as dt
import io
import json
import re
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import build_carousel as bc
import build_feed as bf
import post_social as ps
from test_post_social import (DATA_REV, ENV, ENV_IG, IG_ID, IG_TOKEN, NBSP, REAL_WEEKS, SARI_WORST, SENT_WORST,
                              TESTDATA, TODAY, WORST, FakeXrpc, FlowBase, fixture_dir, tiny_png)


def tiny_jpeg(width=1080, height=1350, salt=b''):
    """SOI, an APP0 and a baseline SOF0 with the given size; enough for image_info."""
    app0 = b'\xff\xe0' + struct.pack('>H', 16) + b'JFIF\0' + b'\1\1\0\0\1\0\1\0\0'
    sof0 = b'\xff\xc0' + struct.pack('>HBHHB', 17, 8, height, width, 3) + b'\1\x11\0\2\x11\1\3\x11\1'
    return b'\xff\xd8' + app0 + sof0 + b'\xff\xd9' + salt


def fake_set(folder, data, skip=()):
    """Eight distinct header-only images and their manifest for `data`, as --render writes them."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for name, (ext, width, height, _) in bc.SETS.items():
        for path in bc.set_paths(name):
            salt = path.encode()
            blob = tiny_png(width, height) + salt if ext == 'png' else tiny_jpeg(width, height, salt)
            if path not in skip:
                (folder / Path(path).name).write_bytes(blob)
            files.append(bc.file_entry(path, blob))
    manifest = {'version': 1, 'fingerprint': bc.fingerprint(data), 'files': files}
    (folder / bc.MANIFEST).write_text(json.dumps(manifest), encoding='utf-8')
    return manifest


class DataCopy(unittest.TestCase):
    """A writable copy of testdata (ages, sentinel, sari) per test."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / 'data'
        shutil.copytree(TESTDATA, self.dir)

    def edit(self, rel, change):
        path = self.dir / rel
        data = json.loads(path.read_text(encoding='utf-8'))
        change(data)
        path.write_text(json.dumps(data), encoding='utf-8')


FACTS = {'sentinel': bf.sentinel_facts(TESTDATA, dt.date(2026, 12, 7)), 'sari': bf.sari_facts(TESTDATA, dt.date(2026, 12, 7))}
ALTS = [
    f'Grafik von virenradar.at. Wochenüberblick. {TODAY} Sentinel KW 50: SARS-CoV-2 15,7{NBSP}%, Influenza 17,0{NBSP}%, '
    f'RSV 0,6{NBSP}% positiv. SARI-Aufnahmen KW 48/2026 (letzte vollständige Woche): SARS-CoV-2 183, Influenza 93, '
    'RSV 5. Karte von Österreich, SARS-CoV-2-Trend je Kläranlage: 12 steigt, 8 steigt stark.',
    'Grafik von virenradar.at. Viruslast im Abwasser, Österreich, 6 Monate bis KW 50/2026, je Virus eigene Skala: '
    f'SARS-CoV-2 573, Influenza 38, RSV 0 Mio. Genkopien pro Einwohner:in. {TODAY} Quelle: AGES.',
    f'Grafik von virenradar.at. Sentinel KW 50/2026: Anteil positiver Proben SARS-CoV-2 15,7{NBSP}%, Influenza '
    f'17,0{NBSP}%, RSV 0,6{NBSP}% bei 159 Einsendungen; Verlauf KW 39 bis KW 50. Quelle: MedUni Wien.',
    'Grafik von virenradar.at. SARI-Spitalsaufnahmen je Woche, KW 39 bis KW 50/2026. KW 48, letzte vollständige '
    'Woche: SARS-CoV-2 183, Influenza 93, RSV 5; KW 49 und KW 50 vorläufig. Quelle: Dachverband der '
    'Sozialversicherungsträger (CC BY 4.0).',
]


class SlideData(DataCopy):
    """build_carousel.slide_data on real data, and None for every incomplete input."""

    def test_real_data(self):
        d = bc.slide_data(self.dir)
        self.assertEqual(d['parts'], [('SARS-CoV-2 steigt', '20 von 20 Kläranlagen steigend'),
                                      ('Influenza und RSV niedrig', None)])
        self.assertEqual(bf.join_parts(d['partsShort']), REAL_WEEKS['today'][2])
        self.assertEqual(d['ww']['weekRange'], 'KW 50')
        self.assertEqual(d['coverStand'], ['Abwasser KW 50 · Sentinel KW 50 · SARI KW 48 · 2026',
                                           'SARI KW 49–50 vorläufig'])
        self.assertEqual([(i['label'], i['count'], i['value']) for i in d['ww']['items']],
                         [('steigt', [20, 20], '573'), ('niedrig', None, '38'), ('niedrig', None, '0')])
        self.assertEqual([f['pct'] for f in d['sentinel']['facts']], [f'15,7{NBSP}%', f'17,0{NBSP}%', f'0,6{NBSP}%'])
        self.assertEqual(d['sentinel']['line'], f'SARS-CoV-2 15,7{NBSP}%, Influenza 17,0{NBSP}%, RSV 0,6{NBSP}% positiv')
        self.assertEqual((d['sari']['final'], d['sari']['weeks'][9], d['sari']['line']),
                         (9, 'KW 48', 'SARS-CoV-2 183, Influenza 93, RSV 5'))
        self.assertEqual([len(d['sentinel']['weeks']), len(d['sari']['weeks'])], [12, 12])
        self.assertEqual(sorted(dot['cls'] for dot in d['map']['dots']), ['strong'] * 8 + ['up'] * 12)
        # The chart reaches back half a year
        self.assertLessEqual(d['ww']['series']['rsv'][0][0], '2026-06-15')

    def test_mixed_weeks_keep_their_week(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture_dir(tmp, rsv='2026-11-30')
            shutil.copytree(Path(tmp) / 'ages', self.dir / 'ages', dirs_exist_ok=True)
        d = bc.slide_data(self.dir)
        self.assertEqual(bf.join_parts(d['partsShort']), REAL_WEEKS['mixed weeks'][2])
        self.assertEqual([i['week'] for i in d['ww']['items']], ['KW 50/2026', 'KW 50/2026', 'KW 49/2026'])
        self.assertEqual(d['ww']['weekRange'], 'KW 49–50')

    def test_zero_submissions(self):
        self.edit('sentinel/barchart.json', lambda b: b['einsendungen'].update({b['weeks'][-1]: 0}))
        self.assertIsNone(bc.slide_data(self.dir))

    def test_malformed_counts(self):
        cases = {'sentinel/barchart.json': lambda b: b['data'][b['weeks'][-4]].update({'RSV': 'NaN'}),
                 'sari/patient.json': lambda d: d['data'][-8].update({'COVID': -1})}
        for rel, change in cases.items():
            with self.subTest(rel):
                self.setUp()
                self.edit(rel, change)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertIsNone(bc.slide_data(self.dir))
                self.assertIn('::warning title=Carousel left out::ValueError', out.getvalue())

    def recent_only(self, rel, since):
        def change(data):
            for t in data['data']:
                keep = [i for i, x in enumerate(t['x']) if x >= since]
                for k in ('x', 'y', 'text'):
                    t[k] = [t[k][i] for i in keep]
        self.edit(rel, change)

    def test_missing_chart_history(self):
        self.recent_only('ages/influenza.json', '2026-10-01')
        self.assertIsNone(bc.slide_data(self.dir))

    def test_chart_history_spans_the_half_year(self):
        """'6 Monate' on the chart: the samples span at least WW_MIN_WEEKS of the 26-week window
        (the window starts 2026-06-08); three months, the old half-window rule's limit, is not enough."""
        for since, ok in (('2026-09-07', False), ('2026-07-13', False), ('2026-07-06', True)):
            with self.subTest(since):
                self.setUp()
                self.recent_only('ages/rsv.json', since)
                d = bc.slide_data(self.dir)
                self.assertEqual(d is not None, ok)
                if ok:
                    self.assertEqual(d['ww']['series']['rsv'][0][0], since)

    def test_missing_inputs(self):
        for rel in ('ages/rsv.json', 'sentinel/barchart.json', 'sari/patient.json'):
            with self.subTest(rel):
                self.setUp()
                (self.dir / rel).unlink()
                self.assertIsNone(bc.slide_data(self.dir))

    def test_no_plant_with_a_trend(self):
        self.edit('ages/sarscov2.json', lambda d: d.update(data=[t for t in d['data'] if t['name'] == 'Österreich']))
        self.assertIsNone(bc.slide_data(self.dir))

    def test_plant_without_map_position(self):
        """A renamed plant (geo/ not rebuilt) would show as 'keine Daten' next to a Wochensatz counting it."""
        for renamed in (1, 20):
            with self.subTest(renamed=renamed):
                self.setUp()

                def rename(d):
                    plants = [t for t in d['data'] if t['name'] != 'Österreich']
                    for t in plants[:renamed]:
                        t['name'] += ' (neu)'
                self.edit('ages/sarscov2.json', rename)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertIsNone(bc.slide_data(self.dir))
                self.assertIn('::warning title=Carousel left out::a plant with a trend has no map position', out.getvalue())

    def test_map_counts_match_the_plant_trends(self):
        classes = bf.plant_classes(self.dir)[0]
        dots = [dot['cls'] for dot in bc.slide_data(self.dir)['map']['dots']]
        self.assertEqual(sorted(c for c in dots if c != 'none'), sorted(c for c in classes.values() if c != 'none'))

    def test_sari_stand_from_the_charted_series(self):
        """krankenanstalt.json a week ahead of patient.json: slide 4 names the newest charted week."""
        (self.dir / 'sari' / 'krankenanstalt.json').write_text(
            json.dumps({'data': [{'date': '2026-12-14', 'BEV_ZAHL': 1}]}), encoding='utf-8')
        self.assertEqual(bf.newest_weeks(self.dir)['SARI'], dt.date(2026, 12, 14))
        d = bc.slide_data(self.dir)
        self.assertEqual((d['stand']['SARI'], d['sari']['days'][-1]), ('KW 50/2026', '2026-12-07'))

    def test_panel_value_is_the_chart_label(self):
        """One formatted value for the panel, the alt text and the chart's end label: 38,499 is 38
        everywhere (the series keeps 38.5, which the chart would round to 39)."""
        def last(d):
            t = next(t for t in d['data'] if t['name'] == 'Österreich')
            t['y'][-1] = 38.499
        self.edit('ages/influenza.json', last)
        d = bc.slide_data(self.dir)
        self.assertEqual((d['ww']['items'][1]['value'], d['ww']['series']['influenza'][-1][1]), ('38', 38.5))
        template = bc.TEMPLATE.read_text(encoding='utf-8')
        self.assertNotIn('fmtDe(last[1])', template)
        self.assertIn('label: valueText[box.dataset.key]', template)

    def test_sentinel_lagging(self):
        """A Sentinel week too old for the post's sentence is too old for the slide."""
        def old(b):
            b['weeks'] = b['weeks'][:-4]
        self.edit('sentinel/barchart.json', old)
        self.assertIsNone(bc.slide_data(self.dir))

    def test_cover_stand_across_the_year(self):
        weeks = {'Abwasser': dt.date(2027, 1, 4), 'Sentinel': dt.date(2026, 12, 28), 'SARI': dt.date(2027, 1, 4)}
        sari = {'weeks': ['KW 51', 'KW 52', 'KW 53', 'KW 01'], 'days': ['2026-12-14', '2026-12-21', '2026-12-28',
                                                                       '2027-01-04'], 'final': 1}
        self.assertEqual(bc.cover_stand(weeks, sari), ['Abwasser KW 01/2027 · Sentinel KW 53/2026 · SARI KW 52/2026',
                                                       'SARI KW 53–01 vorläufig'])


class CarouselFiles(DataCopy):
    """--check, --promote and the manifest: anything not matching is stale and unusable."""

    def setUp(self):
        super().setUp()
        self.data = bc.slide_data(self.dir)
        self.rendered = Path(self.tmp.name) / 'rendered'
        fake_set(self.rendered, self.data)

    def stale(self):
        return bc.is_stale(self.dir)

    def promote(self):
        bc.promote(self.dir, self.rendered)

    def test_check_prints_stale(self):
        for promoted, want in ((False, 'stale=true'), (True, 'stale=false')):
            if promoted:
                self.promote()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(bc.main(['--data-dir', str(self.dir), '--check']), 0)
            self.assertEqual(out.getvalue().strip(), want)

    def test_fresh_after_promotion(self):
        self.assertTrue(self.stale())
        self.promote()
        self.assertFalse(self.stale())
        self.assertEqual(sorted(p.name for p in (self.dir / 'carousel').iterdir()),
                         sorted([bc.MANIFEST] + [Path(p).name for n in bc.SETS for p in bc.set_paths(n)]))

    def test_stale_cases(self):
        def truncate():
            path = self.dir / 'carousel' / 'xb-3.png'
            path.write_bytes(path.read_bytes()[:-5])

        changed = {}
        for name in ('LOGO', 'TEMPLATE', 'FONT'):
            changed[name] = Path(self.tmp.name) / getattr(bc, name).name
            changed[name].write_bytes(getattr(bc, name).read_bytes() + b'\n')
        carousel = self.dir / 'carousel'
        cases = {
            'truncated file': lambda stack: truncate(),
            'missing file': lambda stack: (carousel / 'ig-2.jpg').unlink(),
            'missing manifest': lambda stack: (carousel / bc.MANIFEST).unlink(),
            'manifest not JSON': lambda stack: (carousel / bc.MANIFEST).write_text('{', encoding='utf-8'),
            'changed favicon': lambda stack: stack.enter_context(mock.patch.object(bc, 'LOGO', changed['LOGO'])),
            'changed template': lambda stack: stack.enter_context(
                mock.patch.object(bc, 'TEMPLATE', changed['TEMPLATE'])),
            'changed font': lambda stack: stack.enter_context(mock.patch.object(bc, 'FONT', changed['FONT'])),
            'extra manifest entry': lambda stack: self.manifest(lambda m: m['files'].append('junk')),
            'entry without path': lambda stack: self.manifest(lambda m: m['files'][2].pop('path')),
            'renderer version': lambda stack: stack.enter_context(
                mock.patch.object(bc, 'RENDERER_VERSION', bc.RENDERER_VERSION + 1)),
            'new data': lambda stack: self.edit('sentinel/barchart.json',
                                                lambda b: b['einsendungen'].update({b['weeks'][-1]: 160})),
            'PNG cut after IHDR': lambda stack: (carousel / 'xb-3.png').write_bytes(
                (carousel / 'xb-3.png').read_bytes()[:20]),
            'JPEG cut in its header': lambda stack: (carousel / 'ig-3.jpg').write_bytes(
                (carousel / 'ig-3.jpg').read_bytes()[:12]),
            'sha256 a list': lambda stack: self.manifest(lambda m: m['files'][1].update(sha256=[])),
            'width a string': lambda stack: self.manifest(lambda m: m['files'][5].update(width='1200')),
            'bytes a bool': lambda stack: self.manifest(lambda m: m['files'][6].update(bytes=True)),
        }
        for name, change in cases.items():
            with self.subTest(name), contextlib.ExitStack() as stack:
                shutil.rmtree(self.dir / 'carousel', ignore_errors=True)
                shutil.copy(TESTDATA / 'sentinel' / 'barchart.json', self.dir / 'sentinel' / 'barchart.json')
                self.promote()
                self.assertFalse(self.stale())
                change(stack)
                self.assertTrue(self.stale())
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(bc.main(['--data-dir', str(self.dir), '--check']), 0)
                self.assertTrue(out.getvalue().strip().endswith('stale=true'), out.getvalue())

    def test_interrupted_promotion_is_unusable(self):
        self.promote()
        real, calls = bc.write_file, []

        def two_then_kill(path, blob):
            if len(calls) == 2:
                raise KeyboardInterrupt
            calls.append(path)
            real(path, blob)

        new = Path(self.tmp.name) / 'new'
        fake_set(new, self.data)
        with mock.patch.object(bc, 'write_file', two_then_kill), self.assertRaises(KeyboardInterrupt):
            bc.promote(self.dir, new)
        self.assertFalse((self.dir / 'carousel' / bc.MANIFEST).exists())
        self.assertEqual(list((self.dir / 'carousel').glob('*.tmp')), [])
        self.assertTrue(self.stale())
        self.promote()
        self.assertFalse(self.stale())

    def test_promote_refuses_a_bad_set(self):
        def manifest(change):
            m = json.loads((self.rendered / bc.MANIFEST).read_text(encoding='utf-8'))
            change(m)
            (self.rendered / bc.MANIFEST).write_text(json.dumps(m), encoding='utf-8')

        def same_file(m):
            shutil.copy(self.rendered / 'xb-1.png', self.rendered / 'xb-2.png')
            m['files'][5] = {**m['files'][4], 'path': 'carousel/xb-2.png'}

        def wrong_size(m):
            blob = tiny_png(1200, 1199) + b'x'
            (self.rendered / 'xb-4.png').write_bytes(blob)
            m['files'][7] = bc.file_entry('carousel/xb-4.png', blob)

        cases = {
            'three entries': lambda m: m['files'].pop(3),
            'five entries': lambda m: m['files'].insert(4, m['files'][3]),
            'wrong order': lambda m: m['files'].__setitem__(slice(0, 2), m['files'][1::-1]),
            'wrong hash': lambda m: m['files'][6].update(sha256='0' * 64),
            'same file twice': same_file,
            'wrong size': wrong_size,
            'other fingerprint': lambda m: m.update(fingerprint='0' * 64),
        }
        for name, change in cases.items():
            with self.subTest(name):
                fake_set(self.rendered, self.data)
                manifest(change)
                self.assertTrue(bc.problems(self.rendered, bc.fingerprint(self.data)))
                with self.assertRaises(bc.RenderError):
                    self.promote()
                self.assertFalse((self.dir / 'carousel').exists())

    def manifest(self, change):
        path = self.dir / 'carousel' / bc.MANIFEST
        m = json.loads(path.read_text(encoding='utf-8'))
        change(m)
        path.write_text(json.dumps(m), encoding='utf-8')

    def test_byte_limit(self):
        self.promote()
        self.assertEqual(bc.problems(self.dir / 'carousel', bc.fingerprint(self.data)), [])
        size = (self.dir / 'carousel' / 'xb-2.png').stat().st_size
        with mock.patch.dict(bc.SETS, xb=(*bc.SETS['xb'][:3], size - 1)):
            found = bc.set_problems(self.dir / 'carousel', bc.read_manifest(self.dir / 'carousel'), 'xb')
            self.assertIn(f"carousel/xb-2.png: 1200x1200, {size} bytes, not this set's png", found)
            self.assertEqual(bc.set_problems(self.dir / 'carousel', bc.read_manifest(self.dir / 'carousel'), 'ig'), [])
            self.assertTrue(self.stale())

    def test_no_carousel_possible_is_not_stale(self):
        (self.dir / 'sari' / 'patient.json').unlink()
        self.assertFalse(self.stale())
        with self.assertRaises(bc.RenderError):
            self.promote()


class CarouselSets(DataCopy):
    """post_social.carousel_sets: a set is listed only when every check passes; anything else is no set."""

    def setUp(self):
        super().setUp()
        self.data = bc.slide_data(self.dir)
        fake_set(self.dir / 'carousel', self.data)

    def sets(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            got = ps.carousel_sets(self.dir, TODAY, FACTS)
        return got, out.getvalue()

    def manifest(self, change):
        path = self.dir / 'carousel' / bc.MANIFEST
        m = json.loads(path.read_text(encoding='utf-8'))
        change(m)
        path.write_text(json.dumps(m), encoding='utf-8')

    def test_fresh(self):
        got, _ = self.sets()
        self.assertEqual(list(got), ['images', 'images_instagram'])
        self.assertEqual([f['path'] for f in got['images']], bc.set_paths('xb'))
        self.assertEqual([f['path'] for f in got['images_instagram']], bc.set_paths('ig'))
        self.assertEqual([f['alt'] for f in got['images']], ALTS)
        self.assertEqual([f['alt'] for f in got['images_instagram']], ALTS)
        self.assertEqual(set(got['images'][0]), {'path', 'sha256', 'bytes', 'width', 'height', 'alt'})
        self.assertEqual((got['images'][0]['width'], got['images_instagram'][0]['height']), (1200, 1350))

    def test_alt_texts_worst_case(self):
        data = json.loads(json.dumps(self.data))
        data['map']['dots'] = [{**d, 'cls': cls} for d, cls in zip(data['map']['dots'], list(bf.LABELS) * 4)]
        for item in data['ww']['items']:
            item['value'] = '12.345'
        alts = bc.alt_texts(data, WORST, SENT_WORST, SARI_WORST)
        self.assertTrue(all(a.startswith('Grafik von virenradar.at. ') for a in alts))
        self.assertLessEqual(max(map(len, alts)), ps.ALT_LIMIT)
        self.assertIn('Kläranlage: 4 sinkt, 4 stabil, 3 steigt, 3 steigt stark, 3 niedrig, 3 keine Daten.', alts[0])

    def test_one_broken_set_keeps_the_other(self):
        (self.dir / 'carousel' / 'xb-2.png').unlink()
        got, out = self.sets()
        self.assertEqual(list(got), ['images_instagram'])
        self.assertIn('Carousel: xb set unusable, single image', out)

    def test_unusable(self):
        def write(name, blob):
            return lambda: (self.dir / 'carousel' / name).write_bytes(blob)

        def duplicate(m):
            shutil.copy(self.dir / 'carousel' / 'xb-1.png', self.dir / 'carousel' / 'xb-2.png')
            m['files'][5] = {**m['files'][4], 'path': 'carousel/xb-2.png'}

        cases = {
            'missing file': lambda: (self.dir / 'carousel' / 'xb-4.png').unlink(),
            'wrong hash': write('xb-1.png', tiny_png(1200, 1200) + b'other'),
            'wrong fingerprint': lambda: self.manifest(lambda m: m.update(fingerprint='0' * 64)),
            'three entries': lambda: self.manifest(lambda m: m['files'].pop(6)),
            'five entries': lambda: self.manifest(lambda m: m['files'].insert(6, m['files'][6])),
            'wrong order': lambda: self.manifest(lambda m: m['files'].__setitem__(slice(4, 6), m['files'][5:3:-1])),
            'duplicate file': lambda: self.manifest(duplicate),
            'manifest not JSON': write(bc.MANIFEST, b'{"version": 1,'),
            'manifest a list': write(bc.MANIFEST, b'[]'),
            # --check calls each of these stale too (CarouselFiles), so the next run renders again
            'extra entry': lambda: self.manifest(lambda m: m['files'].append({'note': 'junk'})),
            'entry not a dict': lambda: self.manifest(lambda m: m['files'].append(7)),
            # Malformed, not a crash: the other set stays usable and --check calls it stale
            'sha256 a list': lambda: self.manifest(lambda m: m['files'][5].update(sha256=[])),
            'PNG cut after IHDR': write('xb-3.png', tiny_png(1200, 1200)[:20]),
        }
        for name, change in cases.items():
            with self.subTest(name):
                fake_set(self.dir / 'carousel', self.data)
                change()
                got, out = self.sets()
                self.assertNotIn('images', got)
                self.assertNotIn('::warning', out)
                if name not in ('missing file', 'wrong hash', 'duplicate file', 'sha256 a list', 'PNG cut after IHDR'):
                    self.assertNotIn('images_instagram', got)
                self.assertTrue(bc.is_stale(self.dir))

    def test_alt_too_long_or_import_failing(self):
        with mock.patch.object(ps, 'ALT_LIMIT', 100):
            got, out = self.sets()
        self.assertEqual((got, out.strip()), ({}, '::warning title=Carousel unavailable::ValueError'))
        with mock.patch.dict(sys.modules, {'build_carousel': None}):
            got, out = self.sets()
        self.assertEqual((got, out.strip()), ({}, '::warning title=Carousel unavailable::ModuleNotFoundError'))
        with mock.patch.object(bc, 'slide_data', side_effect=RuntimeError('secret')):
            got, out = self.sets()
        self.assertEqual((got, out.strip()), ({}, '::warning title=Carousel unavailable::RuntimeError'))


class CarouselFlow(FlowBase):
    """run() on real data with a fresh carousel: social.json lists both sets, posts stay single-image."""

    def setUp(self):
        super().setUp()
        shutil.copytree(TESTDATA, self.dir, dirs_exist_ok=True)
        self.facts = FACTS
        fake_set(self.dir / 'carousel', bc.slide_data(self.dir))

    def test_listed_and_idempotent(self):
        self.run_step(env={})
        s = self.social()
        self.assertTrue(all(f['alt'].startswith('Grafik von virenradar.at. ') for f in s['images']))
        self.assertEqual([f['path'] for f in s['images_instagram']], bc.set_paths('ig'))
        self.assertEqual(list(s)[:9], ['id', 'updated', 'post_id', 'post_updated', 'image', 'image_instagram',
                                       'image_instagram_story', 'images', 'images_instagram'])
        first = (self.dir / 'social.json').read_bytes()
        self.run_step(env={})
        self.assertEqual((self.dir / 'social.json').read_bytes(), first)

    def test_posts_stay_single_image(self):
        self.run_step(env={})
        self.set_posted({'id': 'tag:virenradar.at,2026:post/Abwasser-2026-W49', 'status': 'posted'})
        fake = FakeXrpc()
        self.run_step(fake=fake)
        self.assertEqual(fake.calls, ['createSession', 'listRecords', 'uploadBlob', 'createRecord'])
        self.assertEqual(len(fake.records[0]['embed']['images']), 1)
        self.assertEqual(self.social()['posted']['bluesky']['status'], 'posted')

    def test_broken_set_leaves_the_rest(self):
        (self.dir / 'carousel' / bc.MANIFEST).write_text('{', encoding='utf-8')
        self.run_step(env={})
        s = self.social()
        self.assertNotIn('images', s)
        self.assertNotIn('images_instagram', s)
        self.assertEqual(s['image']['path'], 'og.png')

    def test_dry_run_lists_the_images(self):
        out = self.run_step(env={}, dry_run=True)
        self.assertIn('carousel/xb-1.png: ', out)
        self.assertIn(f'/{ps.ALT_LIMIT}): Grafik von virenradar.at. SARI-Spitalsaufnahmen je Woche', out)
        self.assertFalse((self.dir / 'social.json').exists())


class CarouselInStep(unittest.TestCase):
    """The slide template against index.html and post_social."""
    PAGE = Path(__file__).resolve().parent.parent / 'index.html'

    def test_echarts_url_and_sri(self):
        tag = re.compile(r'<script src="(https://cdn\.jsdelivr\.net/npm/echarts@[^"]+)"\s+integrity="([^"]+)"')
        page = tag.findall(self.PAGE.read_text(encoding='utf-8'))
        template = bc.TEMPLATE.read_text(encoding='utf-8')
        self.assertEqual(len(page), 1)
        self.assertEqual(tag.findall(template), page)
        # No other request leaves the page: the font, the logo and the data are embedded
        self.assertEqual(re.findall(r'https?://[^\s"\'<>)]+', template), [page[0][0]])

    def test_colours(self):
        page, template = self.PAGE.read_text(encoding='utf-8'), bc.TEMPLATE.read_text(encoding='utf-8')
        const = lambda text, name: re.search(rf'const {name} = (\{{.*?\}});', text, re.S).group(1)  # noqa: E731
        pairs = lambda text: dict(re.findall(r"'?([\w-]+)'?: '(#[0-9a-fA-F]{6})'", text))  # noqa: E731
        virus, meduni, trend = (pairs(const(template, n)) for n in ('VIRUS', 'MEDUNI', 'TREND'))
        sari, sentinel = pairs(const(page, 'SARI_COLORS')), pairs(const(page, 'SENTINEL_COLORS'))
        palette = re.search(r'light: \{.*?trend: (\{.*?\})', const(page, 'MAP_PALETTE'), re.S).group(1)
        self.assertEqual(virus, {'sarscov2': sari['COVID'], 'influenza': sari['INFLUENZA'], 'rsv': sari['RSV']})
        self.assertEqual(meduni, {'sarscov2': sentinel['Covid-19'], 'influenza': sentinel['Inf_A'],
                                  'rsv': sentinel['RSV']})
        self.assertEqual(trend, pairs(palette))

    def test_byte_limits(self):
        self.assertEqual(bc.SETS['xb'][3], ps.MAX_IMAGE_BYTES)
        self.assertEqual(bc.SETS['ig'][3], ps.IG_MAX_IMAGE_BYTES)

    def test_page_html_embeds_everything(self):
        html = bc.page_html({'x': '</script>'})
        self.assertNotIn('/*DATA*/', html)
        self.assertIn('<\\/script>', html)
        self.assertIn("src:url(data:font/woff2;base64,", html)


class WorkflowSteps(unittest.TestCase):
    """fetch-data.yml's carousel steps, read as text."""
    WORKFLOW = Path(__file__).resolve().parent.parent / '.github' / 'workflows' / 'fetch-data.yml'

    def steps(self):
        """{name: step text} in file order (each step from its '- name:' line to the next)."""
        text = self.WORKFLOW.read_text(encoding='utf-8')
        parts = re.split(r'\n      - name: ', text)[1:]
        return {part.split('\n', 1)[0].strip(): part for part in parts}

    def test_instagram_steps_pin_the_data_commit(self):
        """Meta fetches the images at the data commit pushed above, which carries the carousel too."""
        steps = self.steps()
        for name in ('Post new data state (Instagram)', 'Post new data state (Instagram story)'):
            self.assertIn('--data-rev "${{ steps.push.outputs.sha }}"', steps[name], name)
            self.assertIn('timeout-minutes: 10', steps[name], name)

    def test_render_between_fetch_and_data_commit(self):
        """Renders the carousel before the data commit, optional and on main only."""
        steps = self.steps()
        names = list(steps)
        render = names.index('Render carousel')
        self.assertEqual(names[render - 1], 'Fetch all data')
        self.assertEqual(names[render + 1], 'Commit and push data')
        step = steps['Render carousel']
        for line in ('continue-on-error: true', "if: (success() || failure()) && github.ref == 'refs/heads/main'",
                     'working-directory: main/tools', 'timeout-minutes: 8'):
            self.assertIn(f'\n        {line}\n', step)
        # Renders into the runner's temp dir and promotes; it never commits or pushes itself,
        # so a failed render cannot leave a commit for a later push to carry
        self.assertIn('--render --out "$RUNNER_TEMP/carousel"', step)
        self.assertIn('--promote "$RUNNER_TEMP/carousel"', step)
        self.assertNotIn('git ', step)
        self.assertIn('--only-shell chromium', step)
        self.assertIn('pip install --require-hashes -r requirements-smoke.txt', step)

    def test_probe_step(self):
        """The carousel probe runs only on request, after the data push, and never posts."""
        text = self.WORKFLOW.read_text(encoding='utf-8')
        self.assertIn('      probe_instagram_carousel:\n        description:', text)
        steps = self.steps()
        names = list(steps)
        self.assertGreater(names.index('Probe Instagram carousel'), names.index('Commit and push data'))
        step = steps['Probe Instagram carousel']
        self.assertIn("if: (success() || failure()) && inputs.probe_instagram_carousel && "
                      "steps.push.outcome == 'success' && github.ref == 'refs/heads/main'", step)
        self.assertIn('continue-on-error: true', step)
        self.assertIn('--probe-instagram-carousel --data-rev "${{ steps.push.outputs.sha }}"', step)
        self.assertNotIn('--platform', step)
        self.assertNotIn('git ', step)


class FakeProbe:
    """Graph API for the carousel probe: serves the data copy's files at DATA_REV, numbers
    the containers, and fails the test outright on anything that would publish."""

    def __init__(self, data_dir, refuse=(), statuses=('FINISHED',), fail_at=None, error='OAuthException-2', cost=1):
        self.dir, self.refuse, self.statuses = Path(data_dir), set(refuse), statuses
        self.fail_at, self.error, self.cost = fail_at, error, cost  # cost: seconds each call takes
        self.calls, self.bodies, self.sleeps, self.timeouts, self.now = [], [], [], [], 0.0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    def __call__(self, step, method, url, *, body=None, token=None, raw=False, timeout=None, **kw):
        assert step != 'mediaPublish' and 'media_publish' not in url, 'the probe must never publish'
        assert 0 < timeout <= ps.TIMEOUT
        self.calls.append(step)
        self.timeouts.append(timeout)
        self.now += self.cost
        if step == self.fail_at:
            raise ps.PostError(step, 400, self.error)
        if step == 'imageUrl':
            prefix = ps.IG_IMAGE_URL.format(repo=ps.DEFAULT_REPO, rev=DATA_REV, file='')
            assert url.startswith(prefix) and token is None and raw, url
            return {'status': 200, 'content_type': 'image/jpeg', 'body': (self.dir / url[len(prefix):]).read_bytes()}
        assert token == IG_TOKEN
        if step == 'createContainer':
            assert (method, url) == ('POST', f'https://graph.facebook.com/v27.0/{IG_ID}/media')
            self.bodies.append(body)
            parent = body.get('media_type') == 'CAROUSEL'
            if ('child_alt' in self.refuse and 'alt_text' in body) or (parent and (
                    ('array' in self.refuse and isinstance(body['children'], list))
                    or ('comma' in self.refuse and isinstance(body['children'], str)))):
                raise ps.PostError(step, 400, 'OAuthException-100')
            return {'id': f'c{len(self.bodies)}'}
        if step == 'containerStatus':
            assert method == 'GET' and url.endswith('?fields=status_code')
            n = self.calls.count('containerStatus')
            return {'status_code': self.statuses[min(n, len(self.statuses)) - 1]}
        raise AssertionError(step)


class InstagramProbe(DataCopy):
    """--probe-instagram-carousel: containers only, never media_publish, no file written."""

    def setUp(self):
        super().setUp()
        fake_set(self.dir / 'carousel', bc.slide_data(self.dir))

    def probe(self, fake, env=ENV_IG):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.dict('os.environ', {}, clear=True):
            code = ps.probe(self.dir, DATA_REV, env=env, call=fake, sleep=fake.sleep, clock=fake.clock)
        self.assertNotIn(IG_TOKEN, out.getvalue())
        self.assertFalse((self.dir / 'social.json').exists())
        self.assertNotIn('mediaPublish', fake.calls)
        return code, out.getvalue()

    def test_children_with_alt_and_parent_as_array(self):
        fake = FakeProbe(self.dir)
        code, out = self.probe(fake)
        self.assertEqual(code, 0)
        self.assertEqual(fake.calls, ['imageUrl'] * 4 + ['createContainer'] * 4 + ['containerStatus'] * 4
                         + ['createContainer', 'containerStatus'])
        children, parent = fake.bodies[:4], fake.bodies[4]
        self.assertEqual([c['image_url'] for c in children],
                         [ps.IG_IMAGE_URL.format(repo=ps.DEFAULT_REPO, rev=DATA_REV, file=p) for p in bc.set_paths('ig')])
        self.assertEqual([c['alt_text'] for c in children], ALTS)
        self.assertTrue(all(c['is_carousel_item'] is True for c in children))
        self.assertEqual(parent, {'media_type': 'CAROUSEL', 'children': ['c1', 'c2', 'c3', 'c4'],
                                  'caption': ps.PROBE_CAPTION})
        self.assertIn("Probe result: IG_CHILD_ALT = True, IG_CHILDREN = 'array'; child status checks [1, 1, 1, 1], "
                      'parent 1; nothing published', out)

    def test_alt_refused_then_without(self):
        fake = FakeProbe(self.dir, refuse={'child_alt'})
        code, out = self.probe(fake)
        self.assertEqual(code, 0)
        self.assertEqual(fake.calls.count('createContainer'), 6)
        self.assertNotIn('alt_text', fake.bodies[-2])
        self.assertIn('Probe: child with alt_text refused (createContainer: HTTP 400 OAuthException-100)', out)
        self.assertIn("IG_CHILD_ALT = False, IG_CHILDREN = 'array'", out)

    def test_array_refused_then_comma(self):
        fake = FakeProbe(self.dir, refuse={'array'})
        code, out = self.probe(fake)
        self.assertEqual((code, fake.bodies[-1]['children']), (0, 'c1,c2,c3,c4'))
        self.assertIn("IG_CHILDREN = 'comma'", out)

    def test_both_forms_refused(self):
        code, out = self.probe(FakeProbe(self.dir, refuse={'array', 'comma'}))
        self.assertEqual(code, 0)
        self.assertIn('the Instagram carousel commit does not merge', out)

    def test_slow_processing_is_counted(self):
        fake = FakeProbe(self.dir, statuses=('IN_PROGRESS', 'IN_PROGRESS', 'FINISHED'))
        code, out = self.probe(fake)
        self.assertEqual(code, 0)
        self.assertIn('child status checks [3, 1, 1, 1], parent 1', out)

    def test_inconclusive(self):
        cases = {'token': (FakeProbe(self.dir, fail_at='createContainer', error='OAuthException-190'),
                           'title=Instagram token invalid or expired or revoked'),
                 'url check': (FakeProbe(self.dir, fail_at='imageUrl'), 'imageUrl: HTTP 400'),
                 'parent error': (FakeProbe(self.dir, statuses=('FINISHED',) * 4 + ('ERROR',)),
                                  'containerStatus: HTTP - ERROR'),
                 'deadline': (FakeProbe(self.dir, statuses=('IN_PROGRESS',)), 'deadline')}
        for name, (fake, want) in cases.items():
            with self.subTest(name):
                code, out = self.probe(fake)
                self.assertEqual(code, 1)
                self.assertIn(want, out)
                self.assertNotIn('Probe result', out)
                self.assertLessEqual(sum(fake.sleeps), ps.IG_CAROUSEL_BUDGET)

    def test_deadline_cuts_calls(self):
        """Slow calls: the last one before the budget gets only the time left, the next is never made."""
        fake = FakeProbe(self.dir, cost=75)
        code, out = self.probe(fake)
        self.assertEqual(code, 1)
        self.assertEqual(fake.calls, ['imageUrl'] * 4)
        self.assertEqual(fake.timeouts, [ps.TIMEOUT] * 3 + [15])
        self.assertIn('imageUrl: HTTP - deadline', out)

    def test_answer_after_the_deadline_is_inconclusive(self):
        """Every call checked after it returns too: at 18 s a call the parent's status
        arrives at 252 s, past the 240 s budget, so the result is not reported."""
        fake = FakeProbe(self.dir, cost=18)
        code, out = self.probe(fake)
        self.assertEqual(len(fake.calls) * fake.cost, 252)
        self.assertEqual(fake.calls[-1], 'containerStatus')
        self.assertEqual(code, 1)
        self.assertIn('containerStatus: HTTP - deadline', out)
        self.assertNotIn('Probe result', out)
        # One second less a call: the same calls end at 238 s, within the budget
        fake = FakeProbe(self.dir, cost=17)
        self.assertEqual(self.probe(fake)[0], 0)
        self.assertEqual(len(fake.calls) * fake.cost, 238)

    def test_deadline_cuts_pauses(self):
        """Slow processing: the last pause is cut to the time left, then the probe stops."""
        fake = FakeProbe(self.dir, statuses=('IN_PROGRESS',), cost=2)
        code, out = self.probe(fake)
        self.assertEqual(code, 1)
        self.assertEqual(sum(fake.sleeps) + fake.cost * len(fake.calls), ps.IG_CAROUSEL_BUDGET)
        self.assertLess(fake.sleeps[-1], ps.IG_POLL[1])
        self.assertIn('deadline', out)

    def test_nothing_to_probe(self):
        fake = FakeProbe(self.dir)
        self.assertEqual(self.probe(fake, env=ENV)[0], 1)
        (self.dir / 'carousel' / bc.MANIFEST).unlink()
        self.assertEqual(self.probe(fake)[0], 1)
        self.assertEqual(fake.calls, [])

    def test_cli_runs_the_probe_only(self):
        with mock.patch.object(ps, 'probe', return_value=0) as probe, mock.patch.object(ps, 'run') as run:
            self.assertEqual(ps.main(['--data-dir', str(self.dir), '--data-rev', DATA_REV,
                                      '--probe-instagram-carousel']), 0)
        probe.assert_called_once_with(self.dir, DATA_REV)
        run.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)
