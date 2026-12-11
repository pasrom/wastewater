#!/usr/bin/env python3
"""Unit checks for post_social.py: lengths, facet byte offsets, state decisions,
the Bluesky post flow against a fake request helper, and an idempotent social.json.

Standard library only, no network: python3 tools/test_post_social.py
"""

import contextlib
import datetime as dt
import io
import http.client
import json
import struct
import tempfile
import unittest
import urllib.error
import zlib
from pathlib import Path
from unittest import mock

import post_social as ps
from build_feed import render

WEEKS = {'Abwasser': dt.date(2026, 12, 7), 'Sentinel': dt.date(2026, 11, 30), 'SARI': dt.date(2026, 11, 30)}
TODAY = ('Abwasser KW 50/2026: SARS-CoV-2 steigt (20 von 20 Kläranlagen steigend), '
         'Influenza und RSV niedrig.')
# All three viruses with a plant count and differing weeks: 211 characters
WORST = ('Abwasser: SARS-CoV-2 steigt stark (18 von 20 Kläranlagen steigend, KW 50/2026), '
         'Influenza steigt stark (11 von 20 Kläranlagen steigend, KW 49/2026), '
         'RSV steigt stark (14 von 20 Kläranlagen steigend, KW 48/2026).')
ENTRY_ID = 'tag:virenradar.at,2026:stand/Abwasser-2026-W50/SARI-2026-W49/Sentinel-2026-W49'
POST_ID = 'tag:virenradar.at,2026:post/Abwasser-2026-W50'
UPDATED = '2026-12-11T11:44:47Z'
NOW = dt.datetime(2026, 12, 11, 12, 17, tzinfo=dt.timezone.utc)
PASSWORD = 'abcd-efgh-ijkl-mnop'
JWT = 'eyJ-secret-access-jwt'
ENV = {'BLUESKY_HANDLE': 'example.bsky.social', 'BLUESKY_APP_PASSWORD': PASSWORD}


def tiny_png(width=1200, height=630):
    """A valid PNG header plus IHDR; enough for png_info and the upload."""
    ihdr = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    chunk = struct.pack('>I', len(ihdr)) + b'IHDR' + ihdr + struct.pack('>I', zlib.crc32(b'IHDR' + ihdr))
    return ps.PNG_MAGIC + chunk


class FakeXrpc:
    """Stands in for post_social.request; records the steps called."""

    def __init__(self, fail_at=None, existing_text=None, crash_at=None):
        self.fail_at, self.existing_text, self.crash_at = fail_at, existing_text, crash_at
        self.calls, self.records = [], []

    def __call__(self, step, method, url, *, body=None, data=None, content_type=None, token=None):
        self.calls.append(step)
        if step == self.crash_at:
            raise RuntimeError('boom')
        if step == self.fail_at:
            raise ps.PostError(step, 500, 'InternalServerError')
        if step == 'createSession':
            assert body == {'identifier': ENV['BLUESKY_HANDLE'], 'password': PASSWORD}
            return {'accessJwt': JWT, 'refreshJwt': 'r', 'handle': body['identifier'], 'did': 'did:plc:test'}
        assert token == JWT
        if step == 'listRecords':
            recs = [{'uri': 'at://did:plc:test/app.bsky.feed.post/old', 'value': {'text': self.existing_text}}]
            return {'records': recs if self.existing_text else []}
        if step == 'uploadBlob':
            assert content_type == 'image/png' and data.startswith(ps.PNG_MAGIC)
            return {'blob': {'$type': 'blob', 'ref': {'$link': 'bafk'}, 'mimeType': 'image/png', 'size': len(data)}}
        if step == 'createRecord':
            self.records.append(body['record'])
            return {'uri': 'at://did:plc:test/app.bsky.feed.post/new', 'cid': 'bafy'}
        raise AssertionError(step)


class Lengths(unittest.TestCase):
    def test_today_uses_full_text(self):
        c = ps.compose_texts(TODAY, WEEKS)
        self.assertEqual(c['candidate'], {'bluesky': 1, 'x': 1})
        self.assertEqual(ps.bluesky_length(c['text']['bluesky']), 240)
        self.assertEqual(ps.x_length(c['text']['x']), 250)

    def test_worst_case_drops_lines_never_cuts(self):
        self.assertEqual(len(WORST), 211)
        c = ps.compose_texts(WORST, WEEKS)
        self.assertEqual(c['candidate'], {'bluesky': 2, 'x': 3})
        self.assertEqual(ps.bluesky_length(c['text']['bluesky']), 280)
        self.assertEqual(ps.x_length(c['text']['x']), 269)
        for t in c['text'].values():
            self.assertTrue(t.startswith(WORST))

    def test_nothing_fits(self):
        c = ps.compose_texts('x' * 400, WEEKS)
        self.assertEqual(c['text'], {})
        self.assertEqual(c['candidate'], {'bluesky': None, 'x': None})

    def test_x_length(self):
        self.assertEqual(ps.x_length('a' * 257 + ' https://virenradar.at'), 281)
        self.assertEqual(ps.x_length('…'), 2)
        for ch in ('·', 'ä', '–'):
            self.assertEqual(ps.x_length(ch), 1, ch)
        self.assertEqual(ps.x_length('ä'), 1)  # NFD ä

    def test_x_text_has_one_link_only(self):
        x = ps.compose_texts(TODAY, WEEKS)['text']['x']
        self.assertEqual(x.count('virenradar.at'), 1)

    def test_alt_text(self):
        alt = ps.compose_texts(TODAY, WEEKS)['alt']
        self.assertIn(TODAY, alt)
        self.assertLessEqual(len(alt), ps.ALT_LIMIT)


class Facet(unittest.TestCase):
    def test_byte_offsets(self):
        text = ps.compose_texts(TODAY, WEEKS)['text']['bluesky']
        idx = ps.link_facet(text)['index']
        self.assertEqual((idx['byteStart'], idx['byteEnd']), (231, 244))
        self.assertEqual(text.encode('utf-8')[idx['byteStart']:idx['byteEnd']], b'virenradar.at')
        self.assertNotEqual(idx['byteStart'], text.rindex('virenradar.at'))


class Png(unittest.TestCase):
    def test_ihdr(self):
        info = ps.png_info(tiny_png())
        self.assertEqual((info['width'], info['height']), (1200, 630))

    def test_not_png(self):
        with self.assertRaises(ValueError):
            ps.png_info(b'GIF89a' + b'\0' * 30)


class Decide(unittest.TestCase):
    def test_table(self):
        entry = {'id': 'B', 'updated': UPDATED}
        old = {'id': 'B', 'updated': '2026-12-01T00:00:00Z'}
        cases = [  # posted, target, configured, post_current, expected
            (None, entry, False, False, 'not-configured'),
            (None, entry, False, True, 'not-configured'),
            (None, entry, True, False, 'baseline'),
            (None, entry, True, True, 'post'),
            ({'id': 'B', 'status': 'posted'}, entry, True, False, 'done'),
            ({'id': 'B', 'status': 'posted'}, entry, True, True, 'done'),
            ({'id': 'B', 'status': 'baseline'}, entry, True, False, 'done'),
            ({'id': 'B', 'status': 'baseline'}, entry, True, True, 'post'),
            ({'id': 'B', 'status': 'skipped-old'}, old, True, False, 'done'),
            ({'id': 'B', 'status': 'failed'}, entry, True, False, 'post'),
            ({'id': 'B', 'status': 'failed'}, old, True, False, 'skipped-old'),
            ({'id': 'A', 'status': 'posted'}, entry, True, False, 'post'),
            ({'id': 'A', 'status': 'posted'}, old, True, False, 'skipped-old'),
            ({'id': 'A', 'status': 'posted'}, old, True, True, 'post'),
        ]
        for posted, e, configured, current, expected in cases:
            with self.subTest(posted=posted, entry=e['updated'], configured=configured, current=current):
                self.assertEqual(ps.decide(posted, e, configured, current, NOW), expected)

    def test_post_target_follows_abwasser_week_only(self):
        entries = [
            {'id': 'tag:virenradar.at,2026:stand/Abwasser-2026-W50/SARI-2026-W50/Sentinel-2026-W49', 'updated': 'T3'},
            {'id': ENTRY_ID, 'updated': 'T2'},
            {'id': 'tag:virenradar.at,2026:stand/Abwasser-2026-W49/SARI-2026-W48/Sentinel-2026-W49', 'updated': 'T1'},
        ]
        self.assertEqual(ps.post_target(entries), {'id': POST_ID, 'updated': 'T2'})
        self.assertEqual(ps.post_target(entries[2:]), {'id': POST_ID.replace('W50', 'W49'), 'updated': 'T1'})
        self.assertIsNone(ps.post_target([{'id': 'tag:virenradar.at,2026:stand/SARI-2026-W49', 'updated': 'T'}]))


class Request(unittest.TestCase):
    def http_error(self, body):
        err = urllib.error.HTTPError('https://bsky.social/x', 400, 'Bad', {}, io.BytesIO(body))
        with mock.patch('urllib.request.urlopen', side_effect=err), self.assertRaises(ps.PostError) as cm:
            ps.request('createSession', 'POST', 'https://bsky.social/x', body={})
        return cm.exception

    def test_error_field_sanitised(self):
        self.assertEqual(self.http_error(b'{"error": "Auth <b>Required</b>\\n::x"}').error, 'AuthbRequiredbx')

    def test_non_dict_error_body(self):
        self.assertEqual(self.http_error(b'["not", "a", "dict"]').error, '')
        self.assertEqual(self.http_error(b'<html>').error, '')

    def test_http_exception(self):
        with mock.patch('urllib.request.urlopen', side_effect=http.client.IncompleteRead(b'')), \
                self.assertRaises(ps.PostError) as cm:
            ps.request('uploadBlob', 'POST', 'https://bsky.social/x', data=b'')
        self.assertEqual((cm.exception.status, cm.exception.error), ('-', 'IncompleteRead'))


class Flow(unittest.TestCase):
    """run() end to end on a temporary data dir, with week_summary/newest_weeks patched."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / 'og.png').write_bytes(tiny_png())
        self.write_feed([{'id': ENTRY_ID, 'title': 't', 'updated': UPDATED, 'summary': 's'}])
        patches = [mock.patch.object(ps, 'week_summary', return_value=TODAY),
                   mock.patch.object(ps, 'newest_weeks', return_value=WEEKS)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def write_feed(self, entries):
        (self.dir / 'feed.xml').write_text(render(entries), encoding='utf-8')

    def run_step(self, env=ENV, post_current=False, fake=None, dry_run=False, now=NOW):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.dict('os.environ', {}, clear=True):
            code = ps.run(self.dir, dry_run=dry_run, post_current=post_current, env=env, now=now,
                          call=fake or FakeXrpc())
        self.assertEqual(code, 0)
        return out.getvalue()

    def social(self):
        return json.loads((self.dir / 'social.json').read_text(encoding='utf-8'))

    def set_posted(self, value):
        s = self.social()
        s['posted'] = {'bluesky': value}
        (self.dir / 'social.json').write_text(json.dumps(s), encoding='utf-8')

    def test_not_configured_writes_texts_only(self):
        self.run_step(env={})
        s = self.social()
        self.assertEqual((s['id'], s['post_id'], s['post_updated']), (ENTRY_ID, POST_ID, UPDATED))
        self.assertEqual(set(s['text']), {'bluesky', 'x'})
        self.assertNotIn('posted', s)

    def test_first_run_is_baseline(self):
        fake = FakeXrpc()
        self.run_step(fake=fake)
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.social()['posted']['bluesky'], {'id': POST_ID, 'status': 'baseline'})

    def test_success_writes_posted_and_hides_secrets(self):
        fake = FakeXrpc()
        out = self.run_step(post_current=True, fake=fake)
        self.assertEqual(fake.calls, ['createSession', 'listRecords', 'uploadBlob', 'createRecord'])
        self.assertEqual(self.social()['posted']['bluesky'],
                         {'id': POST_ID, 'status': 'posted', 'uri': 'at://did:plc:test/app.bsky.feed.post/new'})
        rec = fake.records[0]
        self.assertEqual(rec['langs'], ['de'])
        self.assertEqual(rec['facets'][0]['index'], {'byteStart': 231, 'byteEnd': 244})
        self.assertEqual(rec['embed']['images'][0]['aspectRatio'], {'width': 1200, 'height': 630})
        self.assertTrue(rec['embed']['images'][0]['alt'])
        self.assertNotIn(PASSWORD, out)
        self.assertNotIn(JWT, out)
        # A second run does nothing more
        fake2 = FakeXrpc()
        self.run_step(post_current=True, fake=fake2)
        self.assertEqual(fake2.calls, [])

    def test_upload_failure_records_failed_and_retries(self):
        self.run_step(env={})
        self.set_posted({'id': POST_ID.replace('W50', 'W49'), 'status': 'posted', 'uri': 'at://x'})
        out = self.run_step(fake=FakeXrpc(fail_at='uploadBlob'))
        self.assertIn('::warning title=Bluesky post failed::uploadBlob: HTTP 500 InternalServerError', out)
        self.assertEqual(self.social()['posted']['bluesky'], {'id': POST_ID, 'status': 'failed'})
        self.assertNotIn(PASSWORD, out)
        self.assertNotIn(JWT, out)
        fake = FakeXrpc()
        self.run_step(fake=fake)
        self.assertEqual(fake.calls[-1], 'createRecord')
        self.assertEqual(self.social()['posted']['bluesky']['status'], 'posted')

    def test_failed_first_enable_retries_instead_of_baseline(self):
        self.run_step(post_current=True, fake=FakeXrpc(fail_at='createSession'))
        self.assertEqual(self.social()['posted']['bluesky'], {'id': POST_ID, 'status': 'failed'})
        fake = FakeXrpc()
        self.run_step(fake=fake)
        self.assertEqual(fake.calls[-1], 'createRecord')
        # Past 72 hours a failed entry is given up instead
        self.set_posted({'id': POST_ID, 'status': 'failed'})
        fake = FakeXrpc()
        self.run_step(fake=fake, now=NOW + dt.timedelta(hours=73))
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.social()['posted']['bluesky']['status'], 'skipped-old')

    def test_unexpected_error_still_writes_texts(self):
        out = self.run_step(post_current=True, fake=FakeXrpc(crash_at='createRecord'))
        self.assertIn('::warning title=Bluesky post failed::RuntimeError', out)
        self.assertNotIn('boom', out)
        s = self.social()
        self.assertEqual(set(s['text']), {'bluesky', 'x'})
        self.assertEqual(s['posted']['bluesky'], {'id': POST_ID, 'status': 'failed'})

    def test_sentinel_or_sari_only_entry_does_not_repost(self):
        self.run_step(post_current=True)
        newer = 'tag:virenradar.at,2026:stand/Abwasser-2026-W50/SARI-2026-W50/Sentinel-2026-W50'
        self.write_feed([{'id': newer, 'title': 't', 'updated': '2026-12-15T06:17:00Z', 'summary': 's'},
                         {'id': ENTRY_ID, 'title': 't', 'updated': UPDATED, 'summary': 's'}])
        fake = FakeXrpc()
        self.run_step(fake=fake)
        self.assertEqual(fake.calls, [])
        s = self.social()
        self.assertEqual((s['id'], s['post_id'], s['post_updated']), (newer, POST_ID, UPDATED))
        # A new Abwasser week posts again
        week51 = 'tag:virenradar.at,2026:stand/Abwasser-2026-W51/SARI-2026-W50/Sentinel-2026-W50'
        self.write_feed([{'id': week51, 'title': 't', 'updated': '2026-12-18T12:17:00Z', 'summary': 's'}])
        fake = FakeXrpc()
        self.run_step(fake=fake, now=dt.datetime(2026, 12, 18, 13, tzinfo=dt.timezone.utc))
        self.assertEqual(fake.calls[-1], 'createRecord')
        self.assertEqual(self.social()['posted']['bluesky']['id'], POST_ID.replace('W50', 'W51'))

    def test_list_records_hit_skips_create(self):
        text = ps.compose_texts(TODAY, WEEKS)['text']['bluesky']
        fake = FakeXrpc(existing_text=text)
        self.run_step(post_current=True, fake=fake)
        self.assertEqual(fake.calls, ['createSession', 'listRecords'])
        self.assertEqual(self.social()['posted']['bluesky']['uri'], 'at://did:plc:test/app.bsky.feed.post/old')

    def test_list_records_failure_still_posts(self):
        fake = FakeXrpc(fail_at='listRecords')
        self.run_step(post_current=True, fake=fake)
        self.assertEqual(fake.calls[-1], 'createRecord')
        self.assertEqual(self.social()['posted']['bluesky']['status'], 'posted')

    def test_idempotent_file(self):
        self.run_step(env={})
        first = (self.dir / 'social.json').read_bytes()
        out = self.run_step(env={})
        self.assertEqual((self.dir / 'social.json').read_bytes(), first)
        self.assertIn('unchanged', out)

    def test_dry_run_writes_nothing_and_calls_nothing(self):
        fake = FakeXrpc()
        out = self.run_step(post_current=True, fake=fake, dry_run=True)
        self.assertEqual(fake.calls, [])
        self.assertFalse((self.dir / 'social.json').exists())
        self.assertIn('Bluesky:  post', out)
        self.assertNotIn(PASSWORD, out)


if __name__ == '__main__':
    unittest.main(verbosity=2)
