#!/usr/bin/env python3
"""Unit checks for the carousel files: build_carousel.py's slide data, manifest,
--check and --promote, the story video's MP4 check, manifest and promotion, the
slide template against index.html, the Instagram carousel and story video probes
and fetch-data.yml's carousel steps.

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
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import build_carousel as bc
import build_feed as bf
import post_social as ps
from test_post_social import (DATA_REV, ENV, ENV_IG, IG_ID, IG_POSTED, IG_TOKEN, LIVE_SOCIAL, NBSP, POST_ID,
                              REAL_WEEKS, SARI_WORST, SENT_WORST, TESTDATA, TODAY, WORST, FakeGraph, FakeXrpc,
                              FlowBase, fixture_dir, graph_error, tiny_png)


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


def box(kind, payload):
    return struct.pack('>I', 8 + len(payload)) + kind + payload


def tiny_mp4(width=1080, height=1920, duration=16.52, codecs=(b'avc1', b'mp4a'), salt=b'',
             order=('ftyp', 'moov', 'mdat'), edts=False, version=0):
    """ftyp, moov (mvhd and one track per codec: tkhd, an optional edit list, stsd) and mdat:
    the boxes mp4_info reads, nothing else."""
    scale = 1000
    mvhd = (box(b'mvhd', b'\1\0\0\0' + b'\0' * 16 + struct.pack('>IQ', scale, round(duration * scale)) + b'\0' * 80)
            if version else box(b'mvhd', b'\0' * 12 + struct.pack('>II', scale, round(duration * scale)) + b'\0' * 80))

    def trak(codec, video):
        tkhd = box(b'tkhd', b'\0' * 76 + struct.pack('>II', width << 16 if video else 0, height << 16 if video else 0))
        stsd = box(b'stsd', b'\0' * 4 + struct.pack('>I', 1) + box(codec, b'\0' * 8))
        return box(b'trak', tkhd + (box(b'edts', box(b'elst', b'\0' * 8)) if edts else b'')
                   + box(b'mdia', box(b'minf', box(b'stbl', stsd))))
    parts = {'ftyp': box(b'ftyp', b'isom\0\0\2\0isomiso2avc1mp41'),
             'moov': box(b'moov', mvhd + b''.join(trak(c, n == 0) for n, c in enumerate(codecs))),
             'mdat': box(b'mdat', b'\0' * 64 + salt)}
    return b''.join(parts[k] for k in order)


def fake_story(folder, week, salt=b''):
    """A story video and its manifest for `week`, as --render-story writes them, made from
    the ig set of folder's carousel.json when there is one."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    blob = tiny_mp4(salt=salt)
    (folder / 'story.mp4').write_bytes(blob)
    carousel = bc.read_manifest(folder)
    sources = ([f['sha256'] for f in carousel['files'] if f['path'] in bc.set_paths('ig')] if carousel
               else ['0' * 64] * 4)
    story = bc.story_manifest(week, sources, blob)
    (folder / bc.STORY_MANIFEST).write_text(json.dumps(story), encoding='utf-8')
    return story


WEEK = '2026-W50'  # the Abwasser week of tools/testdata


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
            # No story video yet: stale on its own line, whatever the carousel
            self.assertEqual(out.getvalue().splitlines(), [want, 'story_stale=true'])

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
                self.assertEqual(out.getvalue().splitlines()[0], 'stale=true', out.getvalue())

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


class StoryVideoFile(unittest.TestCase):
    """mp4_info and story_entry on hand-built MP4 boxes."""

    def test_reads_the_boxes(self):
        for version in (0, 1):
            self.assertEqual(bc.mp4_info(tiny_mp4(version=version)),
                             {'width': 1080, 'height': 1920, 'duration': 16.52, 'codecs': ['avc1', 'mp4a']})
        entry = bc.story_entry(tiny_mp4())
        self.assertEqual({k: entry[k] for k in ('path', 'width', 'height', 'duration')},
                         {'path': bc.STORY_FILE, 'width': 1080, 'height': 1920, 'duration': 16.52})

    def test_refuses_what_meta_refuses_or_the_story_is_not(self):
        cases = {'moov after mdat': tiny_mp4(order=('ftyp', 'mdat', 'moov')),
                 'no ftyp first': tiny_mp4(order=('moov', 'ftyp', 'mdat')),
                 'no mdat': tiny_mp4(order=('ftyp', 'moov')),
                 'edit list': tiny_mp4(edts=True),
                 'truncated': tiny_mp4()[:-20],
                 'cut in a box header': tiny_mp4()[:4],
                 'not an MP4': b'\xff\xd8\xff\xe0' + b'\0' * 40}
        for name, blob in cases.items():
            with self.subTest(name), self.assertRaises(ValueError):
                bc.mp4_info(blob)
        for name, blob in {'landscape': tiny_mp4(1920, 1080), 'no audio': tiny_mp4(codecs=(b'avc1',)),
                           'HEVC': tiny_mp4(codecs=(b'hvc1', b'mp4a')), 'too short': tiny_mp4(duration=12.0),
                           'too long': tiny_mp4(duration=17.0),
                           'too large': tiny_mp4(salt=b'\0' * bc.STORY_MAX_BYTES)}.items():
            with self.subTest(name), self.assertRaises(ValueError):
                bc.story_entry(blob)


class StoryVideo(DataCopy):
    """story.json: fresh only for the current Abwasser week and recipe, never re-rendered for a
    Sentinel- or SARI-only change; --check, --render-story and --promote-story."""

    def setUp(self):
        super().setUp()
        self.data = bc.slide_data(self.dir)
        fake_set(self.dir / 'carousel', self.data)
        self.rendered = Path(self.tmp.name) / 'story'
        fake_story(self.rendered, WEEK)

    def check(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(bc.main(['--data-dir', str(self.dir), '--check']), 0)
        return out.getvalue().splitlines()

    def cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = bc.main(['--data-dir', str(self.dir), *args])
        return code, out.getvalue()

    def test_week(self):
        self.assertEqual(bc.story_week(self.dir), WEEK)

    def test_fresh_after_promotion(self):
        self.assertEqual(self.check(), ['stale=false', 'story_stale=true'])
        self.assertEqual(self.cli('--promote-story', str(self.rendered)),
                         (0, f"Promoted the story video to {self.dir / bc.STORY_FILE}\n"))
        self.assertEqual(self.check(), ['stale=false', 'story_stale=false'])
        # The carousel's promotion leaves the video alone
        new = Path(self.tmp.name) / 'new'
        fake_set(new, self.data)
        bc.promote(self.dir, new)
        self.assertEqual(self.check(), ['stale=false', 'story_stale=false'])

    def test_sentinel_or_sari_only_change_keeps_the_video(self):
        bc.promote_story(self.dir, self.rendered)
        self.edit('sentinel/barchart.json', lambda b: b['einsendungen'].update({b['weeks'][-1]: 160}))
        self.assertEqual(self.check(), ['stale=true', 'story_stale=false'])

    def test_stale_cases(self):
        story = self.dir / 'carousel'
        cases = {
            'new Abwasser week': lambda stack: stack.enter_context(
                mock.patch.object(bc, 'story_week', return_value='2026-W51')),
            'missing video': lambda stack: (story / 'story.mp4').unlink(),
            'changed video': lambda stack: (story / 'story.mp4').write_bytes(tiny_mp4(salt=b'x')),
            'missing manifest': lambda stack: (story / bc.STORY_MANIFEST).unlink(),
            'manifest not JSON': lambda stack: (story / bc.STORY_MANIFEST).write_text('{', encoding='utf-8'),
            'manifest a list': lambda stack: (story / bc.STORY_MANIFEST).write_text('[]', encoding='utf-8'),
            'file entry not an object': lambda stack: self.story_manifest(lambda m: m.update(file='story.mp4')),
            'week edited': lambda stack: self.story_manifest(lambda m: m.update(week='2026-W51')),
            'story version': lambda stack: stack.enter_context(
                mock.patch.object(bc, 'STORY_VERSION', bc.STORY_VERSION + 1)),
            'recipe': lambda stack: stack.enter_context(
                mock.patch.object(bc, 'STORY_ENCODE', [*bc.STORY_ENCODE, '-x'])),
        }
        for name, change in cases.items():
            with self.subTest(name), contextlib.ExitStack() as stack:
                bc.promote_story(self.dir, self.rendered)
                self.assertEqual(self.check()[1], 'story_stale=false')
                change(stack)
                self.assertEqual(self.check()[1], 'story_stale=true')
        # No carousel possible: nothing to make a video from, so nothing is stale
        self.edit('sentinel/barchart.json', lambda b: b['einsendungen'].update({b['weeks'][-1]: 0}))
        self.assertEqual(self.check(), ['stale=false', 'story_stale=false'])

    def story_manifest(self, change):
        path = self.dir / 'carousel' / bc.STORY_MANIFEST
        m = json.loads(path.read_text(encoding='utf-8'))
        change(m)
        path.write_text(json.dumps(m), encoding='utf-8')

    def test_interrupted_promotion_is_unusable(self):
        bc.promote_story(self.dir, self.rendered)
        fake_story(self.rendered, WEEK, salt=b'new')
        real = bc.write_file

        def kill_at_manifest(path, blob):
            if path.name == bc.STORY_MANIFEST:
                raise KeyboardInterrupt
            real(path, blob)

        with mock.patch.object(bc, 'write_file', kill_at_manifest), self.assertRaises(KeyboardInterrupt):
            bc.promote_story(self.dir, self.rendered)
        self.assertFalse((self.dir / 'carousel' / bc.STORY_MANIFEST).exists())
        self.assertEqual(self.check()[1], 'story_stale=true')
        bc.promote_story(self.dir, self.rendered)
        self.assertEqual(self.check()[1], 'story_stale=false')

    def test_promote_refuses_another_week_or_a_bad_video(self):
        for change in (lambda: fake_story(self.rendered, '2026-W49'),
                       lambda: (self.rendered / 'story.mp4').write_bytes(tiny_mp4(edts=True))):
            with self.subTest(change=change):
                fake_story(self.rendered, WEEK)
                change()
                code, out = self.cli('--promote-story', str(self.rendered))
                self.assertEqual(code, 1)
                self.assertIn('::warning title=Story video not rendered::rendered story video: not a verified video '
                              f'for {WEEK}', out)
                self.assertFalse((self.dir / 'carousel' / 'story.mp4').exists())

    def ffmpeg(self, blob=None, code=0, stderr=b''):
        """subprocess.run standing in for ffmpeg: writes blob (tiny_mp4 by default) to its output."""
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            if blob is not False:
                Path(cmd[-1]).write_bytes(tiny_mp4() if blob is None else blob)
            return subprocess.CompletedProcess(cmd, code, b'', stderr)
        return calls, mock.patch.object(bc.subprocess, 'run', side_effect=run)

    def test_render_from_the_fresh_ig_set(self):
        calls, patch = self.ffmpeg()
        out = Path(self.tmp.name) / 'out'
        with patch, mock.patch.object(bc, 'ffmpeg_exe', return_value='/opt/ffmpeg'):
            code, log = self.cli('--render-story', '--out', str(out))
        self.assertEqual(code, 0, log)
        self.assertIn('carousel/story.mp4: 1080x1920, 16.52 s, ', log)
        cmd = calls[0]
        self.assertEqual(cmd[0], '/opt/ffmpeg')
        inputs = [cmd[i + 1] for i, a in enumerate(cmd) if a == '-i']
        self.assertEqual(inputs[:4], [str(self.dir / 'carousel' / Path(p).name) for p in bc.set_paths('ig')])
        self.assertIn('anullsrc', inputs[4])
        story = json.loads((out / bc.STORY_MANIFEST).read_text(encoding='utf-8'))
        ig = json.loads((self.dir / 'carousel' / bc.MANIFEST).read_text(encoding='utf-8'))['files'][:4]
        self.assertEqual(story['sources'], [f['sha256'] for f in ig])
        self.assertEqual(story['week'], WEEK)
        self.assertIsNotNone(bc.fresh_story(out, WEEK))
        self.assertEqual(self.cli('--promote-story', str(out))[0], 0)
        self.assertEqual(self.check(), ['stale=false', 'story_stale=false'])

    def test_render_fails_cleanly(self):
        out = str(Path(self.tmp.name) / 'out')
        cases = {'ffmpeg error': ((None, 1, b'frame=1\nUnknown encoder libx264\n'),
                                  'ffmpeg exit 1: Unknown encoder libx264'),
                 'off the spec': ((tiny_mp4(edts=True),), 'carousel/story.mp4: edit list'),
                 'no output': ((False,), 'carousel/story.mp4: '),
                 'stale ig set': ((), 'no fresh Instagram set to make the story video from')}
        for name, (args, want) in cases.items():
            with self.subTest(name), mock.patch.object(bc, 'ffmpeg_exe', return_value='ffmpeg'):
                calls, patch = self.ffmpeg(*args)
                if name == 'stale ig set':
                    (self.dir / 'carousel' / 'ig-2.jpg').write_bytes(tiny_jpeg(salt=b'other'))
                with patch:
                    code, log = self.cli('--render-story', '--out', out)
                self.assertEqual(code, 1)
                self.assertIn(f'::warning title=Story video not rendered::{want}', log)
        with mock.patch.object(bc.subprocess, 'run', side_effect=subprocess.TimeoutExpired('ffmpeg', 1)), \
                mock.patch.object(bc, 'ffmpeg_exe', return_value='ffmpeg'):
            fake_set(self.dir / 'carousel', self.data)
            self.assertIn('ffmpeg: TimeoutExpired', self.cli('--render-story', '--out', out)[1])
        self.assertEqual(self.cli('--promote-story', out)[0], 1)

    def test_recipe(self):
        args = bc.story_args(['a.jpg', 'b.jpg', 'c.jpg', 'd.jpg'], 'out.mp4')
        graph = args[args.index('-filter_complex') + 1]
        self.assertEqual(graph.count('pad=1080:1920:0:300:0xf5f4f0'), 4)
        self.assertEqual(re.findall(r'offset=([\d.]+)', graph), ['4.0', '8.0', '12.0'])
        for flag in ('-use_editlist 0', '-movflags +faststart', '-bf 0', '-pix_fmt yuv420p', '-c:a aac', '-ac 1'):
            self.assertIn(flag, ' '.join(args))
        self.assertEqual(args[-3:], ['-t', '16.5', 'out.mp4'])
        self.assertEqual(bc.STORY_DURATION, 16.5)
        self.assertNotEqual(bc.story_fingerprint(WEEK), bc.story_fingerprint('2026-W51'))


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
    """run() on real data with a fresh carousel: social.json lists both sets; a platform posts
    its set only when SOCIAL_CAROUSEL names it."""

    real_carousel = True  # FlowBase patches carousel_sets away for the posting gate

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

    def test_posts_single_image_unless_switched_on(self):
        for switch, uploads in (('', 1), ('instagram', 1), ('bluesky', 4), (' instagram , bluesky', 4)):
            with self.subTest(switch=switch):
                self.run_step(env={})
                self.set_posted({'id': 'tag:virenradar.at,2026:post/Abwasser-2026-W49', 'status': 'posted'})
                fake = FakeXrpc()
                self.run_step(env={**ENV, 'SOCIAL_CAROUSEL': switch}, fake=fake)
                self.assertEqual(fake.calls, ['createSession', 'listRecords', 'getRecord'] + ['uploadBlob'] * uploads
                                 + ['createRecord'])
                images = fake.records[0]['embed']['images']
                posted = self.social()['posted']['bluesky']
                self.assertEqual(posted['status'], 'posted')
                if uploads == 1:
                    self.assertEqual(images[0]['aspectRatio'], {'width': 1200, 'height': 630})
                    self.assertNotIn('variant', posted)
                    continue
                listed = self.social()['images']
                self.assertEqual(fake.uploads, [(self.dir / f['path']).read_bytes() for f in listed])
                self.assertEqual([i['alt'] for i in images], [f['alt'] for f in listed])
                self.assertTrue(all(i['aspectRatio'] == {'width': 1200, 'height': 1200} for i in images))
                self.assertEqual(posted['variant'], 'carousel')

    def test_instagram_posts_the_real_set_when_switched_on(self):
        self.run_step(env={})
        self.set_posted({'id': 'tag:virenradar.at,2026:post/Abwasser-2026-W49', 'status': 'posted'}, 'instagram')
        listed = self.social()['images_instagram']
        fake = FakeGraph(files={f['path']: (self.dir / f['path']).read_bytes() for f in listed})
        self.run_step(env={**ENV_IG, 'SOCIAL_CAROUSEL': 'bluesky,instagram'}, fake=fake, platforms=('instagram',))
        self.assertEqual(fake.calls.count('createContainer'), 5)
        self.assertEqual([c['alt_text'] for c in fake.containers[:4]], [f['alt'] for f in listed])
        self.assertEqual(self.social()['posted']['instagram']['variant'], 'carousel')

    def test_broken_set_leaves_the_rest(self):
        (self.dir / 'carousel' / bc.MANIFEST).write_text('{', encoding='utf-8')
        self.run_step(env={})
        s = self.social()
        self.assertNotIn('images', s)
        self.assertNotIn('images_instagram', s)
        self.assertEqual(s['image']['path'], 'og.png')

    def test_story_video_listed_for_its_week_only(self):
        listed = fake_story(self.dir / 'carousel', WEEK)['file']
        self.run_step(env={})
        self.assertEqual(self.social()[ps.IG_STORY_VIDEO_KEY], listed)
        self.assertEqual(list(self.social())[9], ps.IG_STORY_VIDEO_KEY)
        first = (self.dir / 'social.json').read_bytes()
        self.run_step(env={})
        self.assertEqual((self.dir / 'social.json').read_bytes(), first)
        # Made for another week, changed on disk or unreadable: not listed, the rest stays
        for change in (lambda: fake_story(self.dir / 'carousel', '2026-W49'),
                       lambda: (self.dir / 'carousel' / 'story.mp4').write_bytes(tiny_mp4(salt=b'x')),
                       lambda: (self.dir / 'carousel' / bc.STORY_MANIFEST).write_text('[]', encoding='utf-8')):
            with self.subTest(change=change):
                fake_story(self.dir / 'carousel', WEEK)
                change()
                out = self.run_step(env={})
                s = self.social()
                self.assertNotIn(ps.IG_STORY_VIDEO_KEY, s)
                self.assertEqual(len(s['images_instagram']), 4)
                self.assertIn('Story video: none for this Abwasser week, image story', out)
        # Made from an ig set that is no longer this data's (revised since, or re-rendered):
        # not listed, so a superseded video is never posted
        story = fake_story(self.dir / 'carousel', WEEK)
        story['sources'][1] = '1' * 64  # made from another ig set than the fresh one
        (self.dir / 'carousel' / bc.STORY_MANIFEST).write_text(json.dumps(story), encoding='utf-8')
        self.assertIsNotNone(bc.fresh_story(self.dir / 'carousel', WEEK))
        self.run_step(env={})
        self.assertNotIn(ps.IG_STORY_VIDEO_KEY, self.social())
        fake_story(self.dir / 'carousel', WEEK)
        barchart = self.dir / 'sentinel' / 'barchart.json'
        b = json.loads(barchart.read_text(encoding='utf-8'))
        b['einsendungen'][b['weeks'][-1]] = 160  # a Sentinel revision: the ig set is stale now
        barchart.write_text(json.dumps(b), encoding='utf-8')
        self.run_step(env={})
        self.assertNotIn(ps.IG_STORY_VIDEO_KEY, self.social())
        shutil.copy(TESTDATA / 'sentinel' / 'barchart.json', barchart)
        with mock.patch.object(bc, 'fresh_story', side_effect=RuntimeError('boom')):
            out = self.run_step(env={})
        self.assertIn('::warning title=Story video unavailable::RuntimeError', out)
        self.assertEqual(len(self.social()['images']), 4)

    def test_story_posts_the_real_video_when_switched_on(self):
        fake_story(self.dir / 'carousel', WEEK)
        self.run_step(env={})
        self.set_posted(LIVE_SOCIAL['posted']['instagram'], 'instagram')
        self.set_posted({'id': POST_ID, 'status': 'failed'}, 'instagram_story')
        fake = FakeGraph(served_video=(self.dir / 'carousel' / 'story.mp4').read_bytes())
        self.run_step(env={**ENV_IG, 'SOCIAL_CAROUSEL': 'story'}, fake=fake, platforms=('instagram_story',))
        self.assertEqual(fake.containers, [{'media_type': 'STORIES', 'video_url': ps.IG_IMAGE_URL.format(
            repo=ps.DEFAULT_REPO, rev=DATA_REV, file=bc.STORY_FILE)}])
        self.assertEqual(self.social()['posted']['instagram_story'], {**IG_POSTED, 'variant': 'video'})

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
        self.assertEqual(bc.STORY_MAX_BYTES, ps.IG_MAX_VIDEO_BYTES)
        self.assertEqual(bc.STORY_FILE, 'carousel/story.mp4')

    def test_story_frame(self):
        """The ig slide sits centred in the story's safe zone (build_og_image needs Pillow, so read as text)
        on the slide's own background colour, so the padding cannot be seen."""
        og = (Path(__file__).resolve().parent / 'build_og_image.py').read_text(encoding='utf-8')
        top, bottom = map(int, re.search(r'^STORY_SAFE = \((\d+), (\d+)\)', og, re.M).groups())
        height = bc.SETS['ig'][2]
        self.assertEqual(bc.STORY_TOP, top + (bottom - top - height) // 2)
        self.assertLessEqual(bc.STORY_TOP + height, bottom)
        bg = re.search(r'--bg: #([0-9a-f]{6})', bc.TEMPLATE.read_text(encoding='utf-8')).group(1)
        self.assertEqual(bc.STORY_BG, bg)
        self.assertEqual((bc.STORY_SIZE[0], bc.SETS['ig'][1]), (1080, 1080))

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
        # The feed post: the carousel's budget and a single image after it; the story: the video's
        # budget and an image story after it
        for name, minutes in (('Post new data state (Instagram)', 15), ('Post new data state (Instagram story)', 18)):
            self.assertIn('--data-rev "${{ steps.push.outputs.sha }}"', steps[name], name)
            self.assertIn(f'\n        timeout-minutes: {minutes}\n', steps[name], name)

    def test_state_push_on_the_instagram_steps_only(self):
        """The feed post and the story (its video) push their write-ahead themselves (GITHUB_TOKEN,
        --push-state); no other step does."""
        steps = self.steps()
        for name in ('Post new data state (Instagram)', 'Post new data state (Instagram story)'):
            self.assertIn('\n          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}\n', steps[name], name)
            self.assertIn('--data-rev "${{ steps.push.outputs.sha }}" --push-state\n', steps[name], name)
        for name in ('Post new data state (Bluesky)', 'Probe Instagram carousel', 'Probe Instagram story video'):
            self.assertNotIn('GITHUB_TOKEN', steps[name], name)
            self.assertNotIn('--push-state', steps[name], name)
        # A failed post never fails the job, so the later steps still push their state
        for name in ('Post new data state (Bluesky)', 'Post new data state (Instagram)',
                     'Post new data state (Instagram story)'):
            self.assertIn('\n        continue-on-error: true\n', steps[name], name)

    POST_STEPS = {'bluesky': ('Post new data state (Bluesky)', 'Commit and push post state (Bluesky)'),
                  'instagram': ('Post new data state (Instagram)', 'Commit and push post state (Instagram)'),
                  'instagram_story': ('Post new data state (Instagram story)',
                                      'Commit and push post state (Instagram story)')}
    CAROUSEL_ENV = ("${{ (inputs.carousel == 'off' || inputs.carousel == 'bluesky' || inputs.carousel == 'instagram'"
                    " || inputs.carousel == 'story') && inputs.carousel"
                    " || inputs.carousel == 'both' && 'bluesky,instagram'"
                    " || inputs.carousel == 'all' && 'bluesky,instagram,story' || vars.SOCIAL_CAROUSEL }}")

    @staticmethod
    def evaluate(expr, inputs, variables=None, outcome='success', failed=False):
        """A GitHub expression as Python: `&&`/`||` return an operand as Python's and/or do,
        a missing input or variable is null (None), '' and null are falsy. Enough for the
        operators these steps use (==, !, &&, ||, success(), failure())."""
        expr = expr.strip()
        if expr.startswith('${{'):
            expr = expr[3:-2]
        py = (expr.replace('&&', ' and ').replace('||', ' or ').replace('!inputs', ' not inputs')
              .replace('steps.social-test.outcome', 'outcome').replace('success()', '(not failed)')
              .replace('failure()', 'failed'))
        py = re.sub(r'inputs\.(\w+)', r"inputs.get('\1')", py)
        py = re.sub(r'vars\.(\w+)', r"variables.get('\1')", py)
        return eval(py, {'__builtins__': {}},  # noqa: S307 - the expression is this repository's workflow text
                    {'inputs': inputs, 'variables': variables or {}, 'outcome': outcome, 'failed': failed})

    def inputs(self):
        """{name: block} of workflow_dispatch's inputs."""
        text = self.WORKFLOW.read_text(encoding='utf-8')
        block = text.split('    inputs:\n', 1)[1].split('\npermissions:', 1)[0]
        parts = re.split(r'\n      (?=\w+:\n)', '\n' + block)[1:]
        return {part.split(':', 1)[0]: part for part in parts}

    def test_manual_inputs(self):
        """Two choice inputs next to the three booleans, each defaulting to what a scheduled run does."""
        inputs = self.inputs()
        self.assertEqual(list(inputs), ['post_current', 'probe_instagram_carousel', 'probe_instagram_story_video',
                                        'carousel', 'platforms'])
        for name in ('post_current', 'probe_instagram_carousel', 'probe_instagram_story_video'):
            self.assertIn('\n        type: boolean\n        default: false', inputs[name], name)
        # 'off' quoted: YAML 1.1 readers take a bare off for false
        self.assertIn("\n        type: choice\n        options: [switch, 'off', bluesky, instagram, story, both, all]\n"
                      "        default: switch", inputs['carousel'])
        self.assertIn('\n        type: choice\n        options: [all, bluesky, instagram, instagram_story]\n'
                      '        default: all', inputs['platforms'])

    def test_carousel_switch(self):
        """SOCIAL_CAROUSEL reaches the post steps that can post a carousel: the repository variable
        on a scheduled run and with carousel=switch, the run's choice otherwise."""
        steps = self.steps()
        for name in ('Post new data state (Bluesky)', 'Post new data state (Instagram)',
                     'Post new data state (Instagram story)'):
            self.assertIn(f'\n          SOCIAL_CAROUSEL: {self.CAROUSEL_ENV}\n', steps[name], name)
        everything = set(ps.CAROUSEL_SETS)
        for variable in (None, '', 'bluesky', 'bluesky,instagram', 'story', 'bluesky,instagram,story'):
            variables = {} if variable is None else {'SOCIAL_CAROUSEL': variable}
            on_variable = ps.carousel_switch({} if variable is None else {ps.CAROUSEL_SWITCH: variable})
            for inputs, want in (({}, on_variable), ({'carousel': 'switch'}, on_variable),
                                 ({'carousel': 'off'}, set()), ({'carousel': 'bluesky'}, {'bluesky'}),
                                 ({'carousel': 'instagram'}, {'instagram'}),
                                 ({'carousel': 'story'}, {'instagram_story'}),
                                 ({'carousel': 'both'}, {'bluesky', 'instagram'}), ({'carousel': 'all'}, everything)):
                with self.subTest(variable=variable, inputs=inputs):
                    value = self.evaluate(self.CAROUSEL_ENV, inputs, variables)
                    # A scheduled run sees exactly the variable; an unset one stays empty
                    if inputs.get('carousel', 'switch') == 'switch':
                        self.assertEqual(value or '', variable or '')
                    self.assertEqual(ps.carousel_switch({ps.CAROUSEL_SWITCH: value or ''}), want)

    def test_platform_guards(self):
        """Each post step and its push run only for their platform, and never on a probe dispatch
        (a probe must not publish an eligible week); the existing guards stay."""
        steps = self.steps()
        base = "(success() || failure()) && steps.social-test.outcome == 'success'"
        probes = ('probe_instagram_carousel', 'probe_instagram_story_video')
        for platform, names in self.POST_STEPS.items():
            for name in names:
                guard = re.search(r'\n        if: (.*)\n', steps[name]).group(1)
                self.assertEqual(guard, f"{base} && (!inputs.platforms || inputs.platforms == 'all' "
                                        f"|| inputs.platforms == '{platform}') && !inputs.probe_instagram_carousel "
                                        '&& !inputs.probe_instagram_story_video', name)
                for inputs in ({}, {'platforms': 'all'}, *({'platforms': p} for p in self.POST_STEPS),
                               *({probe: True} for probe in probes), {probe: False for probe in probes},
                               {'platforms': platform, 'post_current': True, probes[1]: True}):
                    with self.subTest(name=name, inputs=inputs):
                        want = inputs.get('platforms', 'all') in ('all', platform) and not any(
                            inputs.get(probe) for probe in probes)
                        self.assertIs(bool(self.evaluate(guard, inputs)), want)
                        self.assertIs(bool(self.evaluate(guard, inputs, failed=True)), want)
                        self.assertFalse(self.evaluate(guard, inputs, outcome='failure'))
        # Fetch, data commit, the tests of the texts, the probes and the size check ignore both inputs;
        # the render step reads the switch only to decide on the story video
        for name, step in steps.items():
            if not any(name in names for names in self.POST_STEPS.values()):
                self.assertNotIn('inputs.platforms', step, name)
                if name != 'Render carousel':
                    self.assertNotIn('inputs.carousel', step, name)

    def test_render_between_fetch_and_data_commit(self):
        """Renders the carousel before the data commit, optional and on main only."""
        steps = self.steps()
        names = list(steps)
        render = names.index('Render carousel')
        self.assertEqual(names[render - 1], 'Fetch all data')
        self.assertEqual(names[render + 1], 'Commit and push data')
        step = steps['Render carousel']
        for line in ('continue-on-error: true', "if: (success() || failure()) && github.ref == 'refs/heads/main'",
                     'working-directory: main/tools', 'timeout-minutes: 10'):
            self.assertIn(f'\n        {line}\n', step)
        # Each part only when --check calls it stale; the story video after the carousel is promoted,
        # so it is made from the fresh ig set, and the story's own failure never costs the carousel
        # The video only when it can be used: the story switch or its probe
        self.assertIn(f'\n          SOCIAL_CAROUSEL: {self.CAROUSEL_ENV}\n', step)
        self.assertIn("\n          PROBE_STORY_VIDEO: ${{ inputs.probe_instagram_story_video && 'true' || '' }}\n", step)
        order = ['if grep -qx story_stale=true <<<"$check" && { [ -n "$PROBE_STORY_VIDEO" ] || python -c',
                 'story=true', 'grep -qx stale=true <<<"$check" || [ "$story" = true ] || exit 0',
                 'pip install --require-hashes -r requirements-smoke.txt', 'if grep -qx stale=true <<<"$check"; then',
                 '--promote "$RUNNER_TEMP/carousel"', 'fi', 'if [ "$story" = true ]; then',
                 '--render-story --out "$RUNNER_TEMP/story"', '--promote-story "$RUNNER_TEMP/story"', 'fi']
        at = -1
        for line in order:
            at = step.index(line, at + 1)  # ValueError when missing or out of order
        # Renders into the runner's temp dir and promotes; it never commits or pushes itself,
        # so a failed render cannot leave a commit for a later push to carry
        self.assertIn('--render --out "$RUNNER_TEMP/carousel"', step)
        self.assertIn('--promote "$RUNNER_TEMP/carousel"', step)
        self.assertNotIn('git ', step)
        self.assertIn('--only-shell chromium', step)
        self.assertIn('pip install --require-hashes -r requirements-smoke.txt', step)

    def test_story_render_follows_the_switch(self):
        """The render step's whole script, run by bash as the runner does (-eo pipefail) with
        python and pip stubbed (the switch test itself runs for real): the carousel renders
        when stale, the story video only when story_stale and the switch names the story or
        the story probe is requested, and nothing is installed when neither renders."""
        step = self.steps()['Render carousel']
        script = textwrap.dedent(step.split('        run: |\n', 1)[1])
        stubs = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, stubs)
        log = stubs / 'log'
        (stubs / 'python').write_text(
            '#!/bin/bash\n'
            'if [ "$1" = -c ]; then exec "$REAL_PYTHON" "$@"; fi\n'
            'echo "python $*" >> "$LOG"\n'
            'if [ "$2 $3 $4" = "--data-dir ../../data --check" ]; then printf \'%s\\n\' "$CHECK"; fi\n')
        (stubs / 'pip').write_text('#!/bin/bash\necho "pip $*" >> "$LOG"\n')
        for f in ('python', 'pip'):
            (stubs / f).chmod(0o755)
        for stale in (False, True):
            for story_stale in (False, True):
                for switch, named in (('', False), ('bluesky,instagram', False), ('story', True), (' Story ', True),
                                      ('bluesky,instagram,story', True), ('story,off', False),
                                      ('instagram_story', False)):
                    for probe in ('', 'true'):
                        with self.subTest(stale=stale, story_stale=story_stale, switch=switch, probe=probe):
                            log.write_text('')
                            check = f'stale={str(stale).lower()}\nstory_stale={str(story_stale).lower()}'
                            done = subprocess.run(
                                ['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', script],
                                cwd=Path(__file__).parent, timeout=60, capture_output=True, text=True,
                                env={**os.environ, 'PATH': f'{stubs}:{os.environ["PATH"]}', 'LOG': str(log),
                                     'REAL_PYTHON': sys.executable, 'CHECK': check, 'RUNNER_TEMP': '/rt',
                                     'SOCIAL_CAROUSEL': switch, 'PROBE_STORY_VIDEO': probe})
                            self.assertEqual(done.returncode, 0, done.stderr)
                            story = story_stale and (named or bool(probe))
                            want = ['python build_carousel.py --data-dir ../../data --check']
                            if stale or story:
                                want.append('pip install --require-hashes -r requirements-smoke.txt')
                            if stale:
                                want += ['python -m playwright install --with-deps --only-shell chromium',
                                         'python build_carousel.py --data-dir ../../data --render --out /rt/carousel',
                                         'python build_carousel.py --data-dir ../../data --promote /rt/carousel']
                            if story:
                                want += ['python build_carousel.py --data-dir ../../data --render-story --out /rt/story',
                                         'python build_carousel.py --data-dir ../../data --promote-story /rt/story']
                            self.assertEqual(log.read_text().splitlines(), want)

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

    def test_story_probe_step(self):
        """The story video probe runs only on request, after the data push and the carousel probe."""
        steps = self.steps()
        names = list(steps)
        self.assertEqual(names.index('Probe Instagram story video'), names.index('Probe Instagram carousel') + 1)
        step = steps['Probe Instagram story video']
        self.assertIn("if: (success() || failure()) && inputs.probe_instagram_story_video && "
                      "steps.push.outcome == 'success' && github.ref == 'refs/heads/main'", step)
        self.assertIn('\n        continue-on-error: true\n', step)
        self.assertIn('\n        timeout-minutes: 10\n', step)
        self.assertGreater(10 * 60, ps.IG_STORY_PROBE_BUDGET + 60)
        self.assertIn('--probe-instagram-story-video --data-rev "${{ steps.push.outputs.sha }}"', step)
        self.assertNotIn('--platform', step)
        self.assertNotIn('git ', step)


def graph_refusal(step, error, status=400):
    """The PostError request() raises for an HTTP `status` answer with this Graph error object."""
    return graph_error(step, status, **error)


class FakeProbe:
    """Graph API for the carousel probe: serves the data copy's files at DATA_REV, numbers
    the containers, and fails the test outright on anything that would publish. A refused
    child or parent gets the Graph error object `refusal` through request(); `script` maps
    the n-th createContainer call (from 1) to its own (HTTP status, Graph error object), and
    `costs` the n-th call of all to its own duration."""

    def __init__(self, data_dir, refuse=(), statuses=('FINISHED',), fail_at=None, error=None, cost=1,
                 refusal=None, script=None, costs=None):
        self.dir, self.refuse, self.statuses = Path(data_dir), set(refuse), statuses
        self.fail_at, self.cost = fail_at, cost  # cost: seconds each call takes
        self.error = error or {'type': 'OAuthException', 'code': 2}
        self.refusal = refusal or {'type': 'OAuthException', 'code': 100}
        self.script, self.costs = script or {}, costs or {}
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
        self.now += self.costs.get(len(self.calls), self.cost)
        if step == self.fail_at:
            raise graph_refusal(step, self.error)
        if step == 'imageUrl':
            prefix = ps.IG_IMAGE_URL.format(repo=ps.DEFAULT_REPO, rev=DATA_REV, file='')
            assert url.startswith(prefix) and token is None and raw, url
            return {'status': 200, 'content_type': 'image/jpeg', 'body': (self.dir / url[len(prefix):]).read_bytes()}
        assert token == IG_TOKEN
        if step == 'createContainer':
            assert (method, url) == ('POST', f'https://graph.facebook.com/v27.0/{IG_ID}/media')
            self.bodies.append(body)
            if len(self.bodies) in self.script:
                status, error = self.script[len(self.bodies)]
                raise graph_refusal(step, error, status)
            parent = body.get('media_type') == 'CAROUSEL'
            if ('child_alt' in self.refuse and 'alt_text' in body) or ('child' in self.refuse and not parent) or (
                    parent and (('array' in self.refuse and isinstance(body['children'], list))
                                or ('comma' in self.refuse and isinstance(body['children'], str)))):
                raise graph_refusal(step, self.refusal)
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
        """Exit code and log; the job summary goes to self.summary."""
        out, summary = io.StringIO(), self.dir.parent / 'summary.md'
        summary.write_text('')
        with contextlib.redirect_stdout(out), mock.patch.dict('os.environ', {'GITHUB_STEP_SUMMARY': str(summary)},
                                                              clear=True):
            code = ps.probe(self.dir, DATA_REV, env=env, call=fake, sleep=fake.sleep, clock=fake.clock)
        self.summary = summary.read_text()
        self.assertNotIn(IG_TOKEN, out.getvalue() + self.summary)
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

    def test_any_child_refusal_retries_without_alt(self):
        """A definitive refusal other than code 100 gets the retry too, with Meta's
        error_user_title on one line and its texts for the user never logged."""
        refusal = {'type': 'OAuthException', 'code': 200, 'error_subcode': 2207050, 'fbtrace_id': 'TRACE',
                   'message': 'SECRET-MESSAGE', 'error_user_msg': 'SECRET-USER-MSG',
                   'error_user_title': '  Cannot create,\n\tcarousel  '}
        fake = FakeProbe(self.dir, refuse={'child_alt'}, refusal=refusal)
        code, out = self.probe(fake)
        self.assertEqual(code, 0)
        self.assertEqual(fake.calls.count('createContainer'), 6)
        self.assertNotIn('alt_text', fake.bodies[1])
        title = 'Cannot create, carousel'
        self.assertIn(f'Probe: child with alt_text refused (createContainer: HTTP 400 '
                      f'OAuthException-200-2207050 "{title}")\n', out)
        self.assertIn("Probe result: IG_CHILD_ALT = False, IG_CHILDREN = 'array'", out)
        for secret in ('SECRET', 'TRACE', 'graph.facebook.com'):
            self.assertNotIn(secret, out)

    def test_children_refused_with_and_without_alt(self):
        fake = FakeProbe(self.dir, refuse={'child'}, refusal={'type': 'OAuthException', 'code': 10})
        code, out = self.probe(fake)
        self.assertEqual(code, 1)
        self.assertEqual(fake.calls, ['imageUrl'] * 4 + ['createContainer'] * 2)
        self.assertIn('Probe: child with alt_text refused (createContainer: HTTP 400 OAuthException-10)', out)
        self.assertIn('Probe: child without alt_text refused (createContainer: HTTP 400 OAuthException-10)', out)
        self.assertTrue(out.endswith('::warning title=Instagram carousel children refused::Probe result: children '
                                     'refused with and without alt_text – this account or app may not be allowed '
                                     'to create carousels\n'), out)
        self.assertEqual(self.summary, 'Probe result: children refused with and without alt_text – this account or '
                                       'app may not be allowed to create carousels\n')

    def test_app_block_is_not_retried(self):
        """200/5258005 blocks the whole app (Meta's developer account check), so it is no
        finding about carousels: no retry, its own warning, inconclusive."""
        for status in (400, 403):
            with self.subTest(status=status):
                fake = FakeProbe(self.dir, script={1: (status, {'type': 'OAuthException', 'code': 200,
                                                                'error_subcode': 5258005})})
                code, out = self.probe(fake)
                self.assertEqual((code, fake.calls.count('createContainer')), (1, 1))
                self.assertIn(f'::warning title={ps.IG_BLOCKED_TITLE}::createContainer: HTTP {status} '
                              'OAuthException-200-5258005\n', out)
                self.assertNotIn('Probe result', out)
                self.assertNotIn('refused', out)

    def test_definitive_refusals_only(self):
        """Only a 400 or 403 that is no token, transient or rate-limit error retries the
        first child or counts as refused; anything else leaves the probe inconclusive."""
        definitive = (400, {'type': 'OAuthException', 'code': 10})
        cases = {'429': (429, {'type': 'OAuthException', 'code': 4}),
                 '5xx': (500, {'type': 'OAuthException', 'code': 200}),
                 'code 2': (400, {'type': 'OAuthException', 'code': 2}),
                 'code 613': (400, {'type': 'OAuthException', 'code': 613}),
                 'is_transient': (400, {'type': 'OAuthException', 'code': 200, 'is_transient': True}),
                 'no token': (400, {})}
        for name, answer in cases.items():
            for script, creates in (({1: answer}, 1), ({1: definitive, 2: answer}, 2)):
                with self.subTest(name, retry=creates == 2):
                    fake = FakeProbe(self.dir, script=script)
                    code, out = self.probe(fake)
                    self.assertEqual((code, fake.calls.count('createContainer')), (1, creates))
                    self.assertIn('::warning title=Instagram carousel probe inconclusive::createContainer: HTTP '
                                  f'{answer[0]}', out)
                    self.assertNotIn('Probe result', out)
                    self.assertNotIn('without alt_text refused', out)
                    self.assertTrue(self.summary.startswith('Instagram carousel probe: inconclusive (createContainer: '
                                                            f'HTTP {answer[0]}'), self.summary)
        # A 403 with code 10 is definitive: retried, and refused both ways is the finding
        fake = FakeProbe(self.dir, script={1: (403, {'type': 'OAuthException', 'code': 10})} | {2: definitive})
        self.assertEqual(self.probe(fake)[0], 1)
        self.assertIn('children refused with and without alt_text', self.summary)
        # Mixed: refused with alt_text, the retry and the other children accepted
        fake = FakeProbe(self.dir, script={1: definitive})
        code, out = self.probe(fake)
        self.assertEqual((code, fake.calls.count('createContainer')), (0, 6))
        self.assertTrue(all('alt_text' not in b for b in fake.bodies[1:5]))
        self.assertEqual(self.summary, "Probe result: IG_CHILD_ALT = False, IG_CHILDREN = 'array'; child status "
                                       'checks [1, 1, 1, 1], parent 1; nothing published\n')

    def test_refusal_past_the_deadline_is_inconclusive(self):
        """A refusal that ends past the budget is the deadline, never a finding: the retry
        refused at 246 s, and the first child refused at 245 s (no retry)."""
        definitive = (400, {'type': 'OAuthException', 'code': 10})
        for costs, creates in (({6: 241}, 2), ({5: 241}, 1)):
            with self.subTest(costs=costs):
                fake = FakeProbe(self.dir, script={1: definitive, 2: definitive}, costs=costs)
                code, out = self.probe(fake)
                self.assertGreater(fake.now, ps.IG_CAROUSEL_BUDGET)
                self.assertEqual((code, fake.calls.count('createContainer')), (1, creates))
                self.assertIn('::warning title=Instagram carousel probe inconclusive::createContainer: HTTP - '
                              'deadline\n', out)
                self.assertNotIn('Probe result', out)
                self.assertNotIn('without alt_text refused', out)
                self.assertEqual(self.summary, 'Instagram carousel probe: inconclusive (createContainer: HTTP - '
                                               'deadline)\n')
        # The parent refused in both forms, the second answer past the budget: no finding either
        fake = FakeProbe(self.dir, refuse={'array', 'comma'}, costs={14: 241 - 13})
        code, out = self.probe(fake)
        self.assertEqual(code, 1)
        self.assertNotIn('does not merge', out)
        self.assertIn('deadline', self.summary)

    def test_token_error_by_structured_code(self):
        """{"code": 190} without a type is the token error; a subcode 190 under another code is not."""
        fake = FakeProbe(self.dir, refuse={'child'}, refusal={'code': 190})
        code, out = self.probe(fake)
        self.assertEqual((code, fake.calls.count('createContainer')), (1, 1))
        self.assertIn('::warning title=Instagram token invalid or expired or revoked – generate a new one::'
                      'createContainer: HTTP 400 190\n', out)
        fake = FakeProbe(self.dir, refuse={'child'}, refusal={'type': 'OAuthException', 'code': 200,
                                                               'error_subcode': 190})
        code, out = self.probe(fake)
        self.assertEqual((code, fake.calls.count('createContainer')), (1, 2))
        self.assertNotIn('token invalid', out)
        self.assertIn('children refused with and without alt_text', self.summary)
        e = graph_refusal('x', {'type': 'OAuthException', 'code': 200, 'error_subcode': 190, 'is_transient': False})
        self.assertEqual((e.code, e.subcode, e.transient), (200, 190, False))
        e = graph_refusal('x', {'code': '190', 'error_subcode': True, 'is_transient': 'yes'})
        self.assertEqual((e.code, e.subcode, e.transient), (None, None, False))

    def test_missing_or_string_code_is_inconclusive(self):
        """A Graph error whose code is missing or not an int is never definitive and never the
        token error: no retry, no finding, the generic warning."""
        cases = {'"190"': {'type': 'OAuthException', 'code': '190'},
                 '"2"': {'type': 'OAuthException', 'code': '2'},
                 'true': {'type': 'OAuthException', 'code': True},
                 'subcode 190 only': {'type': 'OAuthException', 'error_subcode': 190},
                 'type only': {'type': 'OAuthException'}}
        for name, error in cases.items():
            with self.subTest(name):
                fake = FakeProbe(self.dir, refuse={'child'}, refusal=error)
                code, out = self.probe(fake)
                self.assertEqual((code, fake.calls.count('createContainer')), (1, 1))
                self.assertIn('::warning title=Instagram carousel probe inconclusive::createContainer: HTTP 400', out)
                self.assertNotIn('token invalid', out)
                self.assertNotIn('Probe result', out)
        # The parent too: a string code 100 leaves the form open
        fake = FakeProbe(self.dir, refuse={'array'}, refusal={'type': 'OAuthException', 'code': '100'})
        code, out = self.probe(fake)
        self.assertEqual((code, fake.calls.count('createContainer')), (1, 5))
        self.assertNotIn('Probe result', out)

    def test_hostile_titles(self):
        """Only plain text reaches the log as a title; anything that could be a workflow
        command, a URL, an id or a secret drops the title whole."""
        cases = {'Bad\nrequest\r\n::warning::x': '',
                 'Bad\nrequest': 'Bad request',
                 '  Invalid\t parameter ': 'Invalid parameter',
                 'Ungültiger Parameter': 'Ungültiger Parameter',
                 "Ungültige Größe (Bild) - bitte kleiner, d'accord.": "Ungültige Größe (Bild) - bitte kleiner, d'accord.",
                 'Fehler ##[warning]injected': '',
                 '##[error]x': '',
                 'a :: b': '',
                 'see https://example.com/x': '',
                 'see www.example.com': '',
                 'see example.com': '',
                 'mail me@example.com': '',
                 'Account 17841400000000 blocked': '',
                 'id 1784-1400-0000-0000-1': '',
                 'Error 100': '',
                 'Token EAAGm0PX4ZCpsBA blocked': '',
                 f'Token {IG_TOKEN}': '',
                 'Bad\x00request': '',
                 'x' * 21: '',
                 'x' * 20: 'x' * 20,
                 '': ''}
        for title, want in cases.items():
            with self.subTest(title):
                self.assertEqual(ps.error_title({'error': {'error_user_title': title}}), want)
        self.assertEqual(ps.error_title({'error': {'error_user_title': 'ab ' * 40}}), ('ab ' * 40).strip())
        self.assertEqual(ps.error_title({'error': {'error_user_title': 'ab ' * 41}}), '')
        self.assertEqual(ps.error_title({'error': {'error_user_title': 5}}), '')
        fake = FakeProbe(self.dir, refuse={'child'}, refusal={'type': 'OAuthException', 'code': 200,
                                                               'error_user_title': 'x\n##[warning]evil::y'})
        code, out = self.probe(fake)
        self.assertNotIn('##[', out)
        self.assertNotIn('evil', out)
        self.assertEqual(out.count('::'), 2)  # the result warning's own command only

    def test_token_error_is_not_retried(self):
        fake = FakeProbe(self.dir, refuse={'child'},
                         refusal={'type': 'OAuthException', 'code': 190, 'error_user_title': 'Session expired'})
        code, out = self.probe(fake)
        self.assertEqual(code, 1)
        self.assertEqual(fake.calls.count('createContainer'), 1)
        self.assertIn('::warning title=Instagram token invalid or expired or revoked – generate a new one::'
                      'createContainer: HTTP 400 OAuthException-190 "Session expired"', out)

    def test_array_refused_then_comma(self):
        fake = FakeProbe(self.dir, refuse={'array'})
        code, out = self.probe(fake)
        self.assertEqual((code, fake.bodies[-1]['children']), (0, 'c1,c2,c3,c4'))
        self.assertIn("IG_CHILDREN = 'comma'", out)

    def test_both_forms_refused(self):
        code, out = self.probe(FakeProbe(self.dir, refuse={'array', 'comma'}))
        self.assertEqual(code, 0)
        self.assertIn('the Instagram carousel commit does not merge', out)

    def test_transient_parent_refusal_is_inconclusive(self):
        """HTTP 400 with code 100 but is_transient: no finding, in either form."""
        transient = {'type': 'OAuthException', 'code': 100, 'is_transient': True}
        fake = FakeProbe(self.dir, refuse={'array', 'comma'}, refusal=transient)
        code, out = self.probe(fake)
        self.assertEqual((code, fake.calls.count('createContainer')), (1, 5))
        self.assertIn('::warning title=Instagram carousel probe inconclusive::', out)
        self.assertNotIn('Probe result', out)
        # Only the comma form transient: the array refusal is logged, then inconclusive
        fake = FakeProbe(self.dir, script={5: (400, {'type': 'OAuthException', 'code': 100}), 6: (400, transient)})
        code, out = self.probe(fake)
        self.assertEqual((code, fake.calls.count('createContainer')), (1, 6))
        self.assertIn('parent with children as array refused', out)
        self.assertNotIn('does not merge', out)

    def test_slow_processing_is_counted(self):
        fake = FakeProbe(self.dir, statuses=('IN_PROGRESS', 'IN_PROGRESS', 'FINISHED'))
        code, out = self.probe(fake)
        self.assertEqual(code, 0)
        self.assertIn('child status checks [3, 1, 1, 1], parent 1', out)

    def test_inconclusive(self):
        cases = {'token': (FakeProbe(self.dir, fail_at='createContainer', error={'type': 'OAuthException',
                                                                                  'code': 190}),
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



class FakeStoryProbe:
    """Graph API for the story video probe: serves the data copy's video on both hosts (each
    with its own content type), answers each STORIES container by `outcome` per host ('refused'
    with the Graph error `refusal`, 'error' with status ERROR, else `statuses` in turn), and
    fails the test outright on anything that would publish."""

    URLS = {host: url.format(repo=ps.DEFAULT_REPO, rev=DATA_REV, file=bc.STORY_FILE)
            for host, url in ps.IG_VIDEO_URLS.items()}
    TYPES = {'raw': 'application/octet-stream', 'jsdelivr': 'video/mp4'}

    def __init__(self, data_dir, outcome=None, statuses=('IN_PROGRESS', 'FINISHED'), fail_at=None, error=None,
                 refusal=None, cost=1):
        self.dir, self.outcome, self.statuses, self.cost = Path(data_dir), outcome or {}, statuses, cost
        self.fail_at, self.error = fail_at, error or {'type': 'OAuthException', 'code': 2}
        self.refusal = refusal or {'type': 'OAuthException', 'code': 352, 'error_subcode': 2207026}
        self.calls, self.bodies, self.now, self.host, self.polls = [], [], 0.0, None, 0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def __call__(self, step, method, url, *, body=None, token=None, raw=False, timeout=None, **kw):
        assert step != 'mediaPublish' and 'media_publish' not in url, 'the probe must never publish'
        assert 0 < timeout <= ps.TIMEOUT
        self.calls.append(step)
        self.now += self.cost
        if step == self.fail_at:
            raise graph_refusal(step, self.error)
        if step == 'videoUrl':
            host = next(h for h, u in self.URLS.items() if u == url)
            assert token is None and raw
            return {'status': 200, 'content_type': self.TYPES[host], 'body': (self.dir / bc.STORY_FILE).read_bytes()}
        assert token == IG_TOKEN
        if step == 'createContainer':
            assert (method, url) == ('POST', f'https://graph.facebook.com/v27.0/{IG_ID}/media')
            assert body['media_type'] == 'STORIES' and set(body) == {'media_type', 'video_url'}, body
            self.bodies.append(body)
            self.host = next(h for h, u in self.URLS.items() if u == body['video_url'])
            self.polls = 0
            if self.outcome.get(self.host) == 'refused':
                raise graph_refusal(step, self.refusal)
            return {'id': f'v{len(self.bodies)}'}
        if step == 'containerStatus':
            assert url == f'https://graph.facebook.com/v27.0/v{len(self.bodies)}?fields=status_code', url
            self.polls += 1
            if self.outcome.get(self.host) == 'error':
                return {'status_code': 'ERROR'}
            return {'status_code': self.statuses[min(self.polls, len(self.statuses)) - 1]}
        raise AssertionError(step)


class StoryVideoProbe(DataCopy):
    """--probe-instagram-story-video: raw first, then jsDelivr; containers only, never media_publish."""

    def setUp(self):
        super().setUp()
        fake_set(self.dir / 'carousel', bc.slide_data(self.dir))
        fake_story(self.dir / 'carousel', WEEK)

    def probe(self, fake, env=ENV_IG):
        out, summary = io.StringIO(), self.dir.parent / 'summary.md'
        summary.write_text('')
        with contextlib.redirect_stdout(out), mock.patch.dict('os.environ', {'GITHUB_STEP_SUMMARY': str(summary)},
                                                              clear=True):
            code = ps.probe_story(self.dir, DATA_REV, env=env, call=fake, sleep=fake.sleep, clock=fake.clock)
        self.summary = summary.read_text()
        self.assertNotIn(IG_TOKEN, out.getvalue() + self.summary)
        self.assertFalse((self.dir / 'social.json').exists())
        return code, out.getvalue()

    def test_raw_accepted(self):
        fake = FakeStoryProbe(self.dir)
        code, out = self.probe(fake)
        self.assertEqual(code, 0)
        self.assertEqual(fake.calls, ['videoUrl', 'createContainer', 'containerStatus', 'containerStatus'])
        self.assertEqual(fake.bodies, [{'media_type': 'STORIES', 'video_url': FakeStoryProbe.URLS['raw']}])
        line = ("Probe result: IG_VIDEO_HOST = 'raw'; container FINISHED after 2 status checks (13 s); "
                'nothing published')
        self.assertIn(line, out)
        self.assertIn(line, self.summary)

    def test_raw_refused_then_jsdelivr(self):
        fake = FakeStoryProbe(self.dir, outcome={'raw': 'refused'})
        code, out = self.probe(fake)
        self.assertEqual(code, 0)
        self.assertEqual([b['video_url'] for b in fake.bodies], list(FakeStoryProbe.URLS.values()))
        self.assertIn('Probe: story video from raw refused (createContainer: HTTP 400 OAuthException-352-2207026)', out)
        self.assertIn("Probe result: IG_VIDEO_HOST = 'jsdelivr'; container FINISHED after 2 status checks", out)

    def test_container_error_is_inconclusive(self):
        """An ERROR may be the file or a passing fault, not the host: no jsDelivr, rerun."""
        fake = FakeStoryProbe(self.dir, outcome={'raw': 'error'})
        code, out = self.probe(fake)
        self.assertEqual(code, 1)
        self.assertEqual(len(fake.bodies), 1)
        self.assertIn('::warning title=Instagram story video probe inconclusive::containerStatus: HTTP - ERROR', out)

    def test_refused_on_both_hosts(self):
        fake = FakeStoryProbe(self.dir, outcome={'raw': 'refused', 'jsdelivr': 'refused'})
        code, out = self.probe(fake)
        self.assertEqual(code, 1)
        self.assertIn('::warning title=Instagram story video refused::Probe result: story video refused from raw and '
                      'jsdelivr', out)

    def test_inconclusive(self):
        cases = {'token': ('createContainer', {'type': 'OAuthException', 'code': 190}, 'Instagram token invalid'),
                 'app block': ('createContainer', {'type': 'OAuthException', 'code': 200, 'error_subcode': 5258005},
                               ps.IG_BLOCKED_TITLE),
                 'transient': ('createContainer', {'type': 'OAuthException', 'code': 2},
                               'Instagram story video probe inconclusive'),
                 'transient flag': ('createContainer', {'type': 'OAuthException', 'code': 352, 'is_transient': True},
                                    'Instagram story video probe inconclusive'),
                 'URL check': ('videoUrl', {'type': 'OAuthException', 'code': 1},
                               'Instagram story video probe inconclusive')}
        for name, (step, error, title) in cases.items():
            with self.subTest(name):
                fake = FakeStoryProbe(self.dir, fail_at=step, error=error)
                code, out = self.probe(fake)
                self.assertEqual(code, 1)
                self.assertIn(f'::warning title={title}', out)
                self.assertEqual(fake.calls.count('videoUrl'), 1 if step == 'createContainer' else 3)
                self.assertIn('inconclusive', self.summary)

    def test_deadline(self):
        fake = FakeStoryProbe(self.dir, statuses=('IN_PROGRESS',))
        code, out = self.probe(fake)
        self.assertEqual(code, 1)
        self.assertIn('containerStatus: HTTP - deadline', out)
        self.assertLessEqual(fake.now, ps.IG_STORY_PROBE_BUDGET + ps.TIMEOUT)
        self.assertEqual(len(fake.bodies), 1)  # slow processing is no refusal: jsDelivr is not tried

    def test_nothing_to_probe(self):
        fake = FakeStoryProbe(self.dir)
        self.assertEqual(self.probe(fake, env=ENV)[0], 1)
        fake_story(self.dir / 'carousel', '2026-W49')
        code, out = self.probe(fake)
        self.assertEqual(code, 1)
        self.assertIn('Probe: no story video for this Abwasser week; nothing done', out)
        self.assertEqual(fake.calls, [])

    def test_cli_runs_the_probe_only(self):
        with mock.patch.object(ps, 'probe_story', return_value=0) as probe, mock.patch.object(ps, 'run') as run:
            self.assertEqual(ps.main(['--data-dir', str(self.dir), '--data-rev', DATA_REV,
                                      '--probe-instagram-story-video']), 0)
        probe.assert_called_once_with(self.dir, DATA_REV)
        run.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)
