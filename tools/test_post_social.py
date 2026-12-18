#!/usr/bin/env python3
"""Unit checks for post_social.py and the post sentences of build_feed.py
(also in the feed entry): number format, the Sentinel and SARI facts and
sentences against the glance card's rules, lengths and the candidate ladder,
facet byte offsets, the X thread, state decisions, the Bluesky, Instagram and Instagram
story flows (carousel and story video included) against fake request helpers, the live social.json state (every
platform already posted) never reposting, and an idempotent social.json.

Standard library only, no network: python3 tools/test_post_social.py
"""

import contextlib
import datetime as dt
import hashlib
import io
import http.client
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
import urllib.error
import urllib.parse
import zlib
from pathlib import Path
from unittest import mock

import build_feed as bf
import post_social as ps
from build_feed import render

WEEKS = {'Abwasser': dt.date(2026, 12, 7), 'Sentinel': dt.date(2026, 11, 30), 'SARI': dt.date(2026, 11, 30)}
TODAY = ('Abwasser KW 50/2026: SARS-CoV-2 steigt (20 von 20 Kläranlagen steigend), '
         'Influenza und RSV niedrig.')
# All three viruses with a plant count and differing weeks: 211 characters
WORST = ('Abwasser: SARS-CoV-2 steigt stark (18 von 20 Kläranlagen steigend, KW 50/2026), '
         'Influenza steigt stark (11 von 20 Kläranlagen steigend, KW 49/2026), '
         'RSV steigt stark (14 von 20 Kläranlagen steigend, KW 48/2026).')
# Wochensatz of two viruses with a plant count: 142 characters
TWO = ('Abwasser KW 50/2026: SARS-CoV-2 steigt (20 von 20 Kläranlagen steigend), '
       'Influenza steigt stark (11 von 20 Kläranlagen steigend), RSV niedrig.')
SHORT = 'Abwasser KW 50/2026: SARS-CoV-2, Influenza und RSV stabil.'
# TODAY after a revision of the Abwasser data, the same week
REVISED = TODAY.replace('niedrig', 'stabil')
NBSP = '\u00a0'


def sentinel(counts, eins=156.0):
    """Sentinel facts for KW 49/2026: detections per row, every other row 0."""
    return {'week': dt.date(2026, 11, 30), 'eins': eins,
            'counts': {**dict.fromkeys(bf.SENTINEL_ROWS, 0.0), **counts}}


# The glance card on 2026-12-11: Sentinel KW 49 (21, 21 and 0 of 156; Rhino 26), SARI KW 47
SENT = sentinel({'SARS-CoV-2': 21, 'Influenza': 21, 'Metapneumovirus': 1, 'Rhinoviren': 26, 'Adenoviren': 4,
                 'Parainfluenza': 7, 'andere Coronaviren': 7})
SARI = {'week': dt.date(2026, 11, 16), 'counts': {'SARS-CoV-2': 109, 'Influenza': 61, 'RSV': 1}}
# Longest realistic sentences: three 13,5 % shares, a two-name tail, 4-digit counts
SENT_WORST = sentinel({'SARS-CoV-2': 21, 'Influenza': 21, 'RSV': 21, 'Metapneumovirus': 22, 'andere Coronaviren': 22})
SARI_WORST = {'week': dt.date(2026, 11, 16), 'counts': {'SARS-CoV-2': 1234, 'Influenza': 1234, 'RSV': 1234}}
SENT_SHORT = f'Sentinel KW 49: SARS-CoV-2 13,5{NBSP}%, Influenza 13,5{NBSP}%, RSV 0{NBSP}% positiv.'
SENT_TAIL = SENT_SHORT[:-1] + f'; am häufigsten Rhinoviren (16,7{NBSP}%).'
SENT_LONG = (f'Sentinel KW 49/2026: SARS-CoV-2 13,5{NBSP}%, Influenza 13,5{NBSP}%, RSV 0{NBSP}% der Proben positiv; '
             f'am häufigsten Rhinoviren (16,7{NBSP}%).')
SARI_SHORT = 'SARI-Aufnahmen KW 47: SARS-CoV-2 109, Influenza 61, RSV 1.'
SARI_LONG = 'SARI-Aufnahmen KW 47/2026 (letzte vollständige Woche): SARS-CoV-2 109, Influenza 61, RSV 1.'
ENTRY_ID = 'tag:virenradar.at,2026:stand/Abwasser-2026-W50/SARI-2026-W49/Sentinel-2026-W49'
POST_ID = 'tag:virenradar.at,2026:post/Abwasser-2026-W50'
UPDATED = '2026-12-11T11:44:47Z'
NOW = dt.datetime(2026, 12, 11, 12, 17, tzinfo=dt.timezone.utc)
PASSWORD = 'abcd-efgh-ijkl-mnop'
JWT = 'eyJ-secret-access-jwt'
ENV = {'BLUESKY_HANDLE': 'example.bsky.social', 'BLUESKY_APP_PASSWORD': PASSWORD}
IG_TOKEN = 'EAAsecret-system-user-token'
IG_ID = '17841400000000001'
ENV_IG = {**ENV, 'INSTAGRAM_ACCESS_TOKEN': IG_TOKEN, 'INSTAGRAM_USER_ID': IG_ID}
TINY_JPEG = ps.JPEG_MAGIC + b'\xe0' + b'\0' * 29
TINY_STORY = ps.JPEG_MAGIC + b'\xe0' + b'\1' * 29
TINY_MP4 = b'\0\0\0\x18ftypisom' + b'\0' * 12 + b'\0\0\0\x08mdat'
VIDEO_PATH = 'carousel/story.mp4'
DATA_REV = '0123456789abcdef0123456789abcdef01234567'
IG_POSTED = {'id': POST_ID, 'status': 'posted', 'media_id': 'm-new', 'uri': 'https://www.instagram.com/p/new/'}
# The write-ahead state right before createRecord or mediaPublish, kept by a failure there
ATTEMPTED = {'id': POST_ID, 'status': 'failed', 'heads': [TODAY]}
# On Instagram the write-ahead also names the container about to be published
IG_ATTEMPTED = {**ATTEMPTED, 'pending': 'c1'}
# social.json on the data branch after the first real Bluesky and Instagram posts (2026-12-11)
LIVE_SOCIAL = {
    'id': ENTRY_ID, 'updated': UPDATED, 'post_id': POST_ID, 'post_updated': UPDATED,
    'image': {'path': 'og.png', 'sha256': '8ff67284aaddc42e8d3f1706455c9e30b8eb8e144bb063e933bcd135632ce2d5',
              'bytes': 176952, 'width': 1200, 'height': 630},
    'image_instagram': {'path': 'ig.jpg', 'sha256': '80423d73d8a587a9c061c3a72892c352a29ee1c549b18cf28ef437d07aa98639',
                        'bytes': 169661},
    'alt': ('Grafik von virenradar.at. Abwasser KW 50/2026: SARS-CoV-2 steigt (20 von 20 Kläranlagen '
            'steigend), Influenza und RSV niedrig. Karte von Österreich: ...'),
    'text': {'bluesky': 'Abwasser KW 50/2026: ...', 'x': 'Abwasser KW 50/2026: ...',
             'instagram': 'Abwasser KW 50/2026: ...'},
    'posted': {'bluesky': {'id': POST_ID, 'status': 'posted',
                           'uri': 'at://did:plc:se3ohwt72lnewg2kyou42nz5/app.bsky.feed.post/3n4fmps4y222j'},
               'instagram': {'id': POST_ID, 'status': 'posted', 'media_id': '17950841247363099',
                             'uri': 'https://www.instagram.com/p/Dg0G9SUjUBO/'}},
}
# The same after the first story (2026-12-11): every platform has posted KW 50
LIVE_STORY = {'id': POST_ID, 'status': 'posted', 'media_id': '18121541534050560',
              'uri': 'https://www.instagram.com/stories/virenradar.at/4049915400111814618'}
LIVE_SOCIAL_ALL = {**LIVE_SOCIAL, 'posted': {**LIVE_SOCIAL['posted'], 'instagram_story': LIVE_STORY}}


def tiny_png(width=1200, height=630):
    """A valid PNG header plus IHDR; enough for png_info and the upload."""
    ihdr = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    chunk = struct.pack('>I', len(ihdr)) + b'IHDR' + ihdr + struct.pack('>I', zlib.crc32(b'IHDR' + ihdr))
    return ps.PNG_MAGIC + chunk


class FakeXrpc:
    """Stands in for post_social.request; records the steps called."""

    def __init__(self, fail_at=None, existing_text=None, crash_at=None, lose_at=None, script=None):
        self.fail_at, self.existing_text, self.crash_at = fail_at, existing_text, crash_at
        self.lose_at = lose_at  # the step succeeds, but its answer is lost (a timeout)
        self.script = script or {}  # (step, n-th call of it from 1): the exception it raises
        self.calls, self.records, self.rkeys, self.uploads = [], [], [], []
        self.rkeys_checked = []
        self.stored = {}  # rkey: uri of a record already in the repository (getRecord finds it)
        self.get_error = self.create_error = None  # raised by getRecord / createRecord
        self.get_answer = None  # getRecord's answer instead of the stored record

    def __call__(self, step, method, url, *, body=None, data=None, content_type=None, token=None):
        self.calls.append(step)
        if (step, self.calls.count(step)) in self.script:
            raise self.script[step, self.calls.count(step)]
        if step == self.crash_at:
            raise RuntimeError('boom')
        if step == self.fail_at:
            raise ps.PostError(step, 500, 'InternalServerError')
        if step == 'createSession':
            assert body == {'identifier': ENV['BLUESKY_HANDLE'], 'password': PASSWORD}
            return {'accessJwt': JWT, 'refreshJwt': 'r', 'handle': body['identifier'], 'did': 'did:plc:test'}
        assert token == JWT
        if step == 'listRecords':
            if hasattr(self, 'list_answer'):
                return self.list_answer
            recs = [{'uri': 'at://did:plc:test/app.bsky.feed.post/old', 'value': {'text': self.existing_text}}]
            return {'records': recs if self.existing_text else []}
        if step == 'getRecord':
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            assert set(query) == {'repo', 'collection', 'rkey'}, query
            assert (query['repo'], query['collection']) == (['did:plc:test'], ['app.bsky.feed.post']), query
            self.rkeys_checked.append(query['rkey'][0])
            if self.get_error:
                raise self.get_error
            if self.get_answer is not None:
                return self.get_answer
            if query['rkey'][0] in self.stored:
                return {'uri': self.stored[query['rkey'][0]], 'cid': 'bafy', 'value': {}}
            raise ps.PostError(step, 400, 'RecordNotFound')
        if step == 'uploadBlob':
            assert content_type == 'image/png' and data.startswith(ps.PNG_MAGIC)
            self.uploads.append(data)
            return {'blob': {'$type': 'blob', 'ref': {'$link': f'bafk{len(self.uploads)}'}, 'mimeType': 'image/png',
                             'size': len(data)}}
        if step == 'createRecord':
            assert set(body) == {'repo', 'collection', 'record', 'rkey'}, body
            self.records.append(body['record'])
            self.rkeys.append(body['rkey'])
            if self.create_error:
                raise self.create_error
            if step == self.lose_at:
                raise ps.PostError(step, '-', 'TimeoutError')
            return {'uri': 'at://did:plc:test/app.bsky.feed.post/new', 'cid': 'bafy'}
        raise AssertionError(step)


class FakeGraph:
    """Stands in for post_social.request on Instagram's steps; every other
    step goes to the FakeXrpc, so one run can use both platforms."""

    STEPS = {'recentMedia', 'recentStories', 'imageUrl', 'videoUrl', 'createContainer', 'containerStatus',
             'mediaPublish', 'permalink', 'pendingStatus'}
    # Path and query per step on graph.facebook.com/v27.0 (Unified Login)
    PATHS = {'recentMedia': ('GET', f'/{IG_ID}/media?fields=id,caption,permalink'),
             'recentStories': ('GET', f'/{IG_ID}/stories?fields=id,timestamp,permalink'),
             'createContainer': ('POST', f'/{IG_ID}/media'),
             'containerStatus': ('GET', '/c1?fields=status_code'),
             'pendingStatus': ('GET', '/c1?fields=status_code'),  # the container of the write-ahead
             'mediaPublish': ('POST', f'/{IG_ID}/media_publish'),
             'permalink': ('GET', '/m-new?fields=permalink')}

    def __init__(self, xrpc=None, fail_at=None, crash_at=None, kill_at=None, error='OAuthException-2',
                 statuses=('FINISHED',), existing_caption=None, served=TINY_JPEG, existing_story=None,
                 served_story=TINY_STORY, lose_at=None, pending_status='FINISHED', files=None, script=None,
                 served_video=TINY_MP4, video_type='application/octet-stream', rev=DATA_REV):
        self.xrpc = xrpc or FakeXrpc()
        self.fail_at, self.crash_at, self.kill_at, self.error = fail_at, crash_at, kill_at, error
        self.lose_at = lose_at  # the step succeeds, but its answer is lost (a timeout)
        self.statuses, self.existing_caption = list(statuses), existing_caption
        self.pending_status = pending_status  # the answer about the container of an earlier attempt
        self.files = files or {}  # carousel files served at the data commit, by path
        self.script = script or {}  # (step, n-th call of it from 1): the exception it raises
        self.timeouts = []
        self.existing_story = existing_story  # timestamp of a story already on the account
        self.story_id = 's-old'
        # One answer per image URL try; the last one repeats
        self.served = list(served) if isinstance(served, list) else [served]
        self.served_story = served_story
        self.served_video, self.video_type = served_video, video_type  # the story video as raw serves it
        self.rev = rev  # the data commit (or branch) the URLs are pinned to
        self.calls, self.containers, self.sleeps = [], [], []

    def sleep(self, seconds):
        self.sleeps.append(seconds)

    def clock(self):
        """A fake clock: one second per call, plus the pauses; no test waits on real time."""
        return float(len(self.calls) + sum(self.sleeps))

    def __call__(self, step, method, url, *, body=None, data=None, content_type=None, token=None, raw=False,
                 timeout=None):
        if step not in self.STEPS:
            return self.xrpc(step, method, url, body=body, data=data, content_type=content_type, token=token)
        self.calls.append(step)
        self.timeouts.append(timeout)
        if (step, self.calls.count(step)) in self.script:
            raise self.script[step, self.calls.count(step)]
        assert IG_TOKEN not in url  # the token travels in the Authorization header only
        if step == self.kill_at:
            raise KeyboardInterrupt  # stands in for the runner killing the step
        if step == self.crash_at:
            raise RuntimeError('boom')
        if step == self.fail_at:
            if isinstance(self.error, ps.PostError):
                raise self.error
            # The Graph error's code and subcode as request() keeps them: OAuthException-200-5258005
            codes = [int(c) for c in self.error.split('-')[1:3]]
            raise ps.PostError(step, 400, self.error, '', *codes)
        if step == 'videoUrl':
            assert method == 'GET' and token is None and raw
            assert url in (u.format(repo=ps.DEFAULT_REPO, rev=self.rev, file=VIDEO_PATH)
                           for u in ps.IG_VIDEO_URLS.values()), url
            return {'status': 200, 'content_type': self.video_type, 'body': self.served_video}
        if step == 'imageUrl':
            assert method == 'GET' and token is None and raw
            if url == ps.IG_IMAGE_URL.format(repo=ps.DEFAULT_REPO, rev=self.rev, file='ig_story.jpg'):
                return {'status': 200, 'content_type': 'image/jpeg', 'body': self.served_story}
            prefix = ps.IG_IMAGE_URL.format(repo=ps.DEFAULT_REPO, rev=self.rev, file='')
            if url[len(prefix):] in self.files:
                return {'status': 200, 'content_type': 'image/jpeg', 'body': self.files[url[len(prefix):]]}
            assert url == ps.IG_IMAGE_URL.format(repo=ps.DEFAULT_REPO, rev=self.rev, file='ig.jpg'), url
            body = self.served.pop(0) if len(self.served) > 1 else self.served[0]
            return {'status': 200, 'content_type': 'image/jpeg', 'body': body}
        path = self.PATHS[step][1]
        if step == 'containerStatus' and re.fullmatch(r'.*/k\d\?fields=status_code', url):
            path = url[url.rindex('/'):]  # a carousel child
        assert token == IG_TOKEN and (method, url) == (self.PATHS[step][0], 'https://graph.facebook.com/v27.0' + path), url
        if step == 'recentMedia':
            if hasattr(self, 'media_answer'):
                return self.media_answer
            old = [{'id': 'm-old', 'caption': self.existing_caption, 'permalink': 'https://www.instagram.com/p/old/'}]
            return {'data': old if self.existing_caption else []}
        if step == 'recentStories':
            if hasattr(self, 'stories_answer'):
                return self.stories_answer
            old = [{'id': self.story_id, 'timestamp': self.existing_story,
                    'permalink': 'https://www.instagram.com/stories/old/'}]
            return {'data': old if self.existing_story else []}
        if step == 'createContainer':
            self.containers.append(body)
            if body.get('is_carousel_item'):
                # A carousel child; the parent then gets c1 like a single image
                assert set(body) == {'image_url', 'is_carousel_item', 'alt_text'}, body
                return {'id': f"k{sum(bool(c.get('is_carousel_item')) for c in self.containers)}"}
            if body.get('media_type') == 'CAROUSEL':
                assert set(body) == {'media_type', 'caption', 'children'}, body
                assert body['children'] == ['k1', 'k2', 'k3', 'k4'], body
                return {'id': 'c1'}
            # A feed post, or a story: image (or video) and media type only
            assert set(body) in ({'image_url', 'caption', 'alt_text'}, {'image_url', 'media_type'},
                                 {'video_url', 'media_type'}), body
            return {'id': 'c1'}
        if step == 'containerStatus':
            return {'status_code': self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]}
        if step == 'pendingStatus':
            return self.pending_status if isinstance(self.pending_status, dict) else {'status_code': self.pending_status}
        if step == 'mediaPublish':
            assert body == {'creation_id': 'c1'}
            if step == self.lose_at:
                raise ps.PostError(step, '-', 'TimeoutError')
            return {'id': 'm-new'}
        if step == 'permalink':
            return {'permalink': 'https://www.instagram.com/p/new/'}
        raise AssertionError(step)


class IdSwap:
    """A FakeGraph whose createContainer answers `new` as the id; calls about it are
    forwarded as about c1, and the creation_id each media_publish sent is kept."""

    def __init__(self, fake, new):
        self.fake, self.new, self.sent = fake, new, []

    def __getattr__(self, name):
        return getattr(self.fake, name)

    def __call__(self, step, method, url, **kw):
        if step == 'mediaPublish':
            self.sent.append(kw['body']['creation_id'])
            kw = {**kw, 'body': {**kw['body'], 'creation_id': 'c1'}}
        url = url.replace(f'/{self.new}?', '/c1?')
        answer = self.fake(step, method, url, **kw)
        return {**answer, 'id': self.new} if step == 'createContainer' else answer


IG_FLOW = ['recentMedia', 'imageUrl', 'createContainer', 'containerStatus', 'mediaPublish', 'permalink']
STORY_FLOW = ['recentStories'] + IG_FLOW[1:]


class Lengths(unittest.TestCase):
    def test_today_uses_full_text(self):
        c = ps.compose_texts(TODAY, WEEKS)
        self.assertEqual(c['candidate'], {'bluesky': 1, 'x': 1, 'instagram': 1})
        self.assertEqual(ps.bluesky_length(c['text']['bluesky']), 240)
        self.assertEqual(ps.x_length(c['text']['x']), 272)  # 250 plus the hashtag line

    def test_worst_case_drops_lines_never_cuts(self):
        self.assertEqual(len(WORST), 211)
        c = ps.compose_texts(WORST, WEEKS)
        self.assertEqual(c['candidate'], {'bluesky': 2, 'x': 3, 'instagram': 1})
        self.assertEqual(ps.bluesky_length(c['text']['bluesky']), 280)
        self.assertEqual(ps.x_length(c['text']['x']), 269)
        for t in c['text'].values():
            self.assertTrue(t.startswith(WORST))

    def test_nothing_fits(self):
        c = ps.compose_texts('x' * 400, WEEKS)
        self.assertEqual(set(c['text']), {'instagram'})
        self.assertEqual(c['candidate'], {'bluesky': None, 'x': None, 'instagram': 1})
        c = ps.compose_texts('x' * 2200, WEEKS)
        self.assertEqual(c['text'], {})

    def test_x_length(self):
        self.assertEqual(ps.x_length('a' * 257 + ' https://virenradar.at'), 281)
        for ch in ('ä', 'a\u0308', '·', '%', '\n', NBSP, '–'):  # 'a\u0308': NFD ä
            self.assertEqual(ps.x_length(ch), 1, repr(ch))
        for ch in ('\u2212', '…', '€'):
            self.assertEqual(ps.x_length(ch), 2, repr(ch))
        self.assertEqual(ps.x_length('https://virenradar.at'), 23)
        self.assertEqual(ps.x_length('ab https://virenradar.at\nhttp://example.org/x'), 46 + 4)

    def test_x_text_has_one_link_only(self):
        for sent, sari in ((None, None), (SENT, SARI)):
            x = ps.compose_texts(TODAY, WEEKS, sent, sari)['text']['x']
            self.assertEqual(x.count('virenradar.at'), 1)
            self.assertTrue(x.endswith('\n' + ps.LINK_X))

    def test_x_limit_boundary(self):
        # The last rung (Wochensatz, short credit, link) weighs the Wochensatz plus 58
        last = ps.candidates('', '', link=ps.LINK_X)[-1]
        self.assertEqual(ps.x_length(last), 58)
        fits = 'a' * (ps.X_LIMIT - 58)
        self.assertEqual(len(fits), 222)
        c = ps.compose_texts(fits, WEEKS, SENT, SARI)
        self.assertEqual(ps.x_length(c['text']['x']), ps.X_LIMIT)
        self.assertEqual(c['candidate']['x'], 6)
        c = ps.compose_texts(fits + 'a', WEEKS, SENT, SARI)
        self.assertIsNone(c['candidate']['x'])
        self.assertNotIn('x', c['text'])
        self.assertIn('bluesky', c['text'])

    def test_instagram_caption(self):
        for summary in (TODAY, WORST):
            cap = ps.compose_texts(summary, WEEKS)['text']['instagram']
            self.assertTrue(cap.startswith(summary + '\n\nDatenstand: Abwasser KW 50/2026'))
            self.assertIn('Link im Profil', cap)
            self.assertTrue(cap.endswith(ps.IG_HASHTAGS))
            self.assertLessEqual(len(cap), ps.IG_CAPTION_LIMIT)
            self.assertLessEqual(cap.count('#'), ps.IG_MAX_HASHTAGS)
        self.assertEqual(ps.IG_MAX_HASHTAGS, 5)
        self.assertTrue(ps.fits_instagram('#a ' * 5))
        self.assertFalse(ps.fits_instagram('#a ' * 6))

    def test_same_post(self):
        text = f'{TODAY}\n\n{SENT_SHORT}\n\nQuellen'
        self.assertTrue(ps.same_post(text, text))
        self.assertTrue(ps.same_post(f'{TODAY}\n\nDatenstand: alt\nQuellen', text))
        self.assertTrue(ps.same_post(unicodedata.normalize('NFD', TODAY) + ' x', text))
        self.assertFalse(ps.same_post(TODAY.replace('KW 50', 'KW 49') + '\n\nx', text))
        self.assertFalse(ps.same_post(TODAY[:-1] + ', mehr.\n\nx', text))  # a longer Wochensatz
        self.assertFalse(ps.same_post(None, text))
        self.assertFalse(ps.same_post('', '\n\nx'))

    def test_same_text(self):
        self.assertTrue(ps.same_text('Kla\u0308ranlagen  steigend\n\nx ', 'Kläranlagen steigend x'))
        self.assertFalse(ps.same_text('', ''))
        self.assertFalse(ps.same_text(None, 'a'))
        self.assertFalse(ps.same_text('a b', 'ab'))

    def test_alt_text(self):
        alt = ps.compose_texts(TODAY, WEEKS)['alt']
        self.assertTrue(alt.startswith('Grafik von virenradar.at. '))
        self.assertIn(TODAY, alt)
        self.assertLessEqual(len(alt), ps.ALT_LIMIT)


class Numbers(unittest.TestCase):
    def test_fmt_de_rounds_like_the_page(self):
        self.assertEqual(bf.fmt_de(1 / 80 * 100), '1,3')  # f'{1.25:.1f}' gives '1.2'
        self.assertEqual(bf.fmt_de(21 / 156 * 100), '13,5')
        self.assertEqual(bf.fmt_de(13.4615), '13,5')
        self.assertEqual(bf.fmt_de(1.005, 2), '1,01')  # shortest decimal 1.005, as Intl; the binary value is below
        self.assertEqual(bf.fmt_de(2.675, 2), '2,68')
        self.assertEqual(bf.fmt_de(1141, 0), '1.141')
        self.assertEqual(bf.fmt_de(1234567.891, 2), '1.234.567,89')
        self.assertEqual(bf.fmt_de(-2.25), '\u22122,3')
        self.assertEqual(bf.fmt_pct(0.05), f'0,1{NBSP}%')


class SentinelFacts(unittest.TestCase):
    """sentinel_facts and sentinel_sentence: the glance card's Sentinel column."""

    def facts(self, week_counts, eins=156, abwasser=dt.date(2026, 12, 7), weeks=('KW48/2026', 'KW49/2026')):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'sentinel').mkdir()
            bar = {'weeks': list(weeks), 'data': {w: week_counts for w in weeks},
                   'einsendungen': {w: eins for w in weeks}}
            (Path(tmp) / 'sentinel' / 'barchart.json').write_text(json.dumps(bar))
            return bf.sentinel_facts(Path(tmp), abwasser)

    def test_today(self):
        f = self.facts({'Adeno': 4.0, 'Corona': 7.0, 'Covid-19': 21.0, 'Entero': 0, 'Inf_A': 19.0, 'Inf_B': 2.0,
                        'Inf_C': 0, 'Metapneumo_V': 1.0, 'ParaInfluenza': 7.0, 'RSV': 0, 'Rhino': 26.0})
        self.assertEqual(f, SENT)
        self.assertEqual(bf.sentinel_sentence(f), SENT_TAIL)
        self.assertEqual(bf.sentinel_sentence(f, tail=False), SENT_SHORT)
        self.assertEqual(bf.sentinel_sentence(f, long=True), SENT_LONG)

    def test_influenza_sums_a_b_c(self):
        f = self.facts({'Inf_A': 1, 'Inf_B': 2, 'Inf_C': 3})
        self.assertEqual(f['counts']['Influenza'], 6)
        self.assertIn(f'Influenza 3,8{NBSP}%', bf.sentinel_sentence(f))

    def test_tail(self):
        cases = [  # counts, expected end of the short sentence
            ({'SARS-CoV-2': 30, 'Rhinoviren': 26}, 'positiv; am häufigsten SARS-CoV-2.'),
            ({'Influenza': 30, 'RSV': 30}, 'positiv; am häufigsten Influenza und RSV.'),
            ({'Adenoviren': 26, 'Rhinoviren': 26, 'SARS-CoV-2': 3},
             f'positiv; am häufigsten Rhinoviren und Adenoviren (je 16,7{NBSP}%).'),
            ({'SARS-CoV-2': 26, 'Rhinoviren': 26},
             f'positiv; am häufigsten SARS-CoV-2 und Rhinoviren (je 16,7{NBSP}%).'),
            ({'Adenoviren': 26, 'Rhinoviren': 26, 'Parainfluenza': 26}, 'positiv.'),
            ({}, 'positiv.'),
        ]
        for counts, end in cases:
            with self.subTest(counts=counts):
                text = bf.sentinel_sentence(sentinel(counts))
                self.assertTrue(text.endswith(end), text)
        self.assertEqual(bf.sentinel_sentence(sentinel({})),
                         f'Sentinel KW 49: SARS-CoV-2 0{NBSP}%, Influenza 0{NBSP}%, RSV 0{NBSP}% positiv.')

    def test_no_einsendungen(self):
        f = self.facts({'Covid-19': 0}, eins=0)
        for kw in ({}, {'long': True}, {'tail': False}):
            self.assertEqual(bf.sentinel_sentence(f, **kw).replace('/2026', ''), 'Sentinel KW 49: keine Einsendungen.')

    def test_coinfections_stay_per_virus(self):
        # Ten samples, each with SARS-CoV-2 and Influenza: 100 % each, never a summed 200 %
        text = bf.sentinel_sentence(self.facts({'Covid-19': 10, 'Inf_A': 10}, eins=10))
        self.assertIn(f'SARS-CoV-2 100,0{NBSP}%, Influenza 100,0{NBSP}%, RSV 0{NBSP}%', text)
        self.assertNotIn('200', text)

    def test_bad_counts_raise(self):
        for counts, eins in (({'Covid-19': float('nan')}, 156), ({'Rhino': -1}, 156), ({'Covid-19': 1}, float('inf')),
                             ({'Covid-19': 1}, -3), ({'RSV': 'viele'}, 156)):
            with self.subTest(counts=counts, eins=eins), self.assertRaises(ValueError):
                self.facts(counts, eins=eins)

    def test_stale_or_missing(self):
        self.assertIsNotNone(self.facts({}, abwasser=dt.date(2026, 12, 21)))  # three weeks behind
        self.assertIsNone(self.facts({}, abwasser=dt.date(2026, 12, 28)))     # four
        self.assertIsNone(self.facts({}, weeks=()))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(bf.sentinel_facts(Path(tmp), dt.date(2026, 12, 7)))


class SariFacts(unittest.TestCase):
    """sari_facts and sari_sentence: the glance card's SARI column."""

    def facts(self, rows, abwasser=dt.date(2026, 12, 7)):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'sari').mkdir()
            (Path(tmp) / 'sari' / 'patient.json').write_text(json.dumps({'data': rows}))
            return bf.sari_facts(Path(tmp), abwasser)

    @staticmethod
    def rows(day, covid, flu=0, rsv=0, aufnahmen=999, bev=6203):
        """Two Wohnorte and both stations; `covid` etc. land on the first row only."""
        return [{'date': day, 'WOHNORT': w, 'STATION': st, 'COVID': covid if (w, st) == ('W', 'I') else 1,
                 'INFLUENZA': flu, 'RSV': rsv, 'AUFNAHMEN': aufnahmen, 'BEV_ZAHL': bev}
                for w in ('W', 'T') for st in ('I', 'N')]

    def weeks(self, *counts, start=dt.date(2026, 11, 2)):
        return [r for i, n in enumerate(counts) for r in self.rows((start + dt.timedelta(7 * i)).isoformat(), n)]

    def test_final_week_is_third_newest(self):
        # The two provisional weeks are never used, however large
        f = self.facts(self.weeks(5, 10, 100, 900, 800))
        self.assertEqual(f['week'], dt.date(2026, 11, 16))
        # 100 on one row plus 1 on each of the other three: summed over Wohnorte and stations
        self.assertEqual(f['counts'], {'SARS-CoV-2': 103, 'Influenza': 0, 'RSV': 0})

    def test_today(self):
        rows = self.weeks(0, 500, 500, start=dt.date(2026, 11, 16))
        for r in rows[:4]:
            r.update(COVID=0)
        rows[0].update(COVID=109, INFLUENZA=61, RSV=1)
        f = self.facts(rows)
        self.assertEqual(f, SARI)
        self.assertEqual(bf.sari_sentence(f), SARI_SHORT)
        self.assertEqual(bf.sari_sentence(f, long=True), SARI_LONG)

    def test_aufnahmen_ignored_and_grouping(self):
        f = self.facts(self.weeks(1231, 0, 0))
        self.assertEqual(f['counts']['SARS-CoV-2'], 1234)
        self.assertNotIn('999', bf.sari_sentence(f))
        self.assertIn('SARS-CoV-2 1.234,', bf.sari_sentence(f))

    def test_weeks_without_population_do_not_count(self):
        rows = self.weeks(7, 0, 0) + self.rows('2026-11-23', 50, bev=None)
        self.assertEqual(self.facts(rows)['week'], dt.date(2026, 11, 2))

    def test_bad_counts_raise(self):
        for value in (-1, float('inf'), float('nan')):
            rows = self.weeks(1, 2, 3)
            rows[5]['INFLUENZA'] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.facts(rows)

    def test_too_few_stale_or_missing(self):
        self.assertIsNone(self.facts(self.weeks(1, 2)))
        self.assertIsNotNone(self.facts(self.weeks(1, 2, 3), abwasser=dt.date(2026, 12, 7)))   # five weeks behind
        self.assertIsNone(self.facts(self.weeks(1, 2, 3), abwasser=dt.date(2026, 12, 14)))     # six
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(bf.sari_facts(Path(tmp), dt.date(2026, 12, 7)))


class PageInStep(unittest.TestCase):
    """build_feed's Sentinel rows, SARI columns and provisional weeks against index.html."""
    PAGE = Path(__file__).resolve().parent.parent / 'index.html'
    # MedUni's row keys on the page -> the readable names in the post
    NAMES = {'Covid19': 'SARS-CoV-2', 'Influenza': 'Influenza', 'Entero': 'Enteroviren', 'MPV': 'Metapneumovirus',
             'RSV': 'RSV', 'RH': 'Rhinoviren', 'AD': 'Adenoviren', 'Para': 'Parainfluenza', 'Corona': 'andere Coronaviren'}

    def const(self, name):
        m = re.search(rf'const {name} = (.*?);\n', self.PAGE.read_text(encoding='utf-8'), re.S)
        self.assertIsNotNone(m, name)
        return m.group(1)

    def test_sentinel_rows(self):
        rows = re.findall(r'(\w+): \[([^\]]*)\]', self.const('SENTINEL_HEATMAP_ROWS'))
        page = [(self.NAMES[k], tuple(re.findall(r"'([^']+)'", v))) for k, v in rows]
        self.assertEqual(page, list(bf.SENTINEL_ROWS.items()))

    def test_sari(self):
        self.assertEqual(int(self.const('SARI_PROVISIONAL_WEEKS')), bf.SARI_PROVISIONAL_WEEKS)
        page = dict(re.findall(r"(\w+): '(\w+)'", self.const('MAP_SARI_COLUMN')))
        self.assertEqual({bf.VIRUSES[k]: v for k, v in page.items()}, bf.SARI_COLUMNS)


class Ladder(unittest.TestCase):
    STAND = 'Datenstand: Abwasser KW 50/2026 · Sentinel KW 49/2026 · SARI KW 49/2026'

    def pick(self, summary, sent=SENT, sari=SARI):
        c = ps.compose_texts(summary, WEEKS, sent, sari)
        return c['candidate']['bluesky'], ps.bluesky_length(c['text']['bluesky'])

    def pick_x(self, summary, sent=SENT, sari=SARI):
        c = ps.compose_texts(summary, WEEKS, sent, sari)
        return c['candidate']['x'], ps.x_length(c['text']['x'])

    def test_today(self):
        self.assertEqual(self.pick(TODAY), (2, 277))
        self.assertEqual(ps.compose_texts(TODAY, WEEKS, SENT, SARI)['text']['bluesky'],
                         f'{TODAY}\n\n{SENT_SHORT}\n{SARI_SHORT}\n\nQuellen: AGES, MedUni Wien, DVSV\nvirenradar.at')

    def test_rungs(self):
        self.assertEqual(len(SENT_TAIL), 104)
        self.assertEqual([len(bf.sentinel_sentence(SENT_WORST)), len(bf.sentinel_sentence(SENT_WORST, tail=False)),
                          len(bf.sari_sentence(SARI_WORST))], [138, 72, 67])
        self.assertEqual((len(SHORT), len(TWO)), (58, 142))
        cases = [  # summary, sentinel, sari, (rung, graphemes)
            (SHORT, SENT, SARI, (1, 271)), (SHORT, SENT_WORST, SARI_WORST, (2, 248)),
            (TODAY, SENT_WORST, SARI_WORST, (2, 289)),
            (TWO, SENT, SARI, (3, 261)), (TWO, SENT_WORST, SARI_WORST, (3, 264)),
            (WORST, SENT, SARI, (5, 280)), (WORST, SENT_WORST, SARI_WORST, (5, 280)),
        ]
        for summary, sent, sari, expected in cases:
            with self.subTest(summary=len(summary), worst=sent is SENT_WORST):
                self.assertEqual(self.pick(summary, sent, sari), expected)

    def test_x_rungs(self):
        # The link weighs 23 instead of 13: X takes a lower rung wherever the Bluesky one weighs over 270.
        # The rung is chosen without hashtags; where they fit, the weight is the rung's plus 22
        cases = [  # summary, sentinel, sari, (rung, weight)
            (SHORT, SENT, SARI, (2, 268)), (SHORT, SENT_WORST, SARI_WORST, (2, 280)),
            (TODAY, SENT, SARI, (3, 250)), (TODAY, SENT_WORST, SARI_WORST, (3, 253)),
            (TWO, SENT, SARI, (3, 271)), (TWO, SENT_WORST, SARI_WORST, (3, 274)),
            (WORST, SENT, SARI, (6, 269)), (WORST, SENT_WORST, SARI_WORST, (6, 269)),
        ]
        for summary, sent, sari, expected in cases:
            with self.subTest(summary=len(summary), worst=sent is SENT_WORST):
                self.assertEqual(self.pick_x(summary, sent, sari), expected)
        self.assertEqual(ps.compose_texts(TODAY, WEEKS, SENT, SARI)['text']['x'],
                         f'{TODAY}\n\n{SENT_SHORT}\n\nQuellen: AGES, MedUni Wien, DVSV\n'
                         f'{ps.X_HASHTAGS}\nhttps://virenradar.at')

    def test_x_is_bluesky_plus_ten(self):
        for summary in (SHORT, TODAY, TWO, WORST):
            for sent, sari in ((SENT, SARI), (SENT_WORST, SARI_WORST), (None, SARI), (SENT, None), (None, None)):
                bluesky = ps.candidates(summary, self.STAND, sent, sari)
                x = ps.candidates(summary, self.STAND, sent, sari, ps.LINK_X)
                with self.subTest(summary=len(summary), sent=bool(sent), sari=bool(sari)):
                    self.assertEqual(len(x), len(bluesky))
                    self.assertEqual([ps.x_length(t) for t in x], [ps.bluesky_length(t) + 10 for t in bluesky])

    def test_whole_sentences_and_no_datenstand_next_to_one(self):
        for summary in (SHORT, TODAY, TWO, WORST):
            for sent, sari in ((SENT, SARI), (SENT_WORST, SARI_WORST), (None, SARI), (SENT, None)):
                whole = [bf.sentinel_sentence(sent), bf.sentinel_sentence(sent, tail=False)] if sent else []
                whole += [bf.sari_sentence(sari)] if sari else []
                for link in (ps.LINK_BLUESKY, ps.LINK_X):
                    for text in ps.candidates(summary, self.STAND, sent, sari, link):
                        with self.subTest(summary=len(summary), text=text):
                            self.assertTrue(text.startswith(summary + '\n\n'))
                            lines = text.split('\n')
                            said = [line for line in lines if line.startswith(('Sentinel', 'SARI'))]
                            self.assertTrue(all(line in whole for line in said))
                            self.assertFalse(said and 'Datenstand' in text)
                            self.assertTrue(text.endswith('\n' + link))

    def test_without_facts_unchanged(self):
        texts = ps.candidates(TODAY, self.STAND)
        self.assertEqual(texts, [f'{TODAY}\n\n{self.STAND}\n{ps.CREDITS[0]}\nvirenradar.at',
                                 f'{TODAY}\n\n{ps.CREDITS[0]}\nvirenradar.at',
                                 f'{TODAY}\n\n{ps.CREDITS[1]}\nvirenradar.at'])
        self.assertEqual(self.pick(TODAY, None, None), (1, 240))

    def test_one_source_only(self):
        self.assertEqual(ps.candidates(TODAY, self.STAND, None, SARI)[0],
                         f'{TODAY}\n\n{SARI_SHORT}\n\n{ps.CREDITS[1]}\nvirenradar.at')
        self.assertEqual(ps.candidates(TODAY, self.STAND, SENT, None)[:2],
                         [f'{TODAY}\n\n{SENT_TAIL}\n\n{ps.CREDITS[1]}\nvirenradar.at',
                          f'{TODAY}\n\n{SENT_SHORT}\n\n{ps.CREDITS[1]}\nvirenradar.at'])
        self.assertEqual(len(ps.candidates(TODAY, self.STAND, SENT, None)), 5)

    def test_instagram_caption_with_sentences(self):
        for summary, sent, sari, length in ((TODAY, SENT, SARI, 531), (WORST, SENT_WORST, SARI_WORST, 686)):
            cap = ps.compose_texts(summary, WEEKS, sent, sari)['text']['instagram']
            self.assertEqual(len(cap), length)
            self.assertTrue(cap.startswith(f'{summary}\n\n{bf.sentinel_sentence(sent, long=True)}\n'
                                           f'{bf.sari_sentence(sari, long=True)}\n\n{ps.IG_CREDITS}\n\n'))
            self.assertNotIn('Datenstand', cap)
            self.assertTrue(cap.endswith(ps.IG_HASHTAGS))
            self.assertEqual(cap.count('#'), ps.IG_MAX_HASHTAGS)
        cap = ps.compose_texts(TODAY, WEEKS, None, SARI)['text']['instagram']
        self.assertIn(f'\n\n{SARI_LONG}\n\n', cap)

    def test_alt_text_unchanged_by_sentences(self):
        self.assertEqual(ps.compose_texts(TODAY, WEEKS, SENT, SARI)['alt'], ps.compose_texts(TODAY, WEEKS)['alt'])


class XHashtags(unittest.TestCase):
    """X_HASHTAGS: once per X post, in text.x if it fits, else in the last reply, else nowhere."""
    FIXTURES = [(summary, sent, sari) for summary in (SHORT, TODAY, TWO, WORST)
                for sent, sari in ((SENT, SARI), (SENT_WORST, SARI_WORST), (None, SARI), (SENT, None), (None, None))]

    def test_head_when_they_fit(self):
        self.assertEqual(len(ps.X_HASHTAGS), 21)
        c = ps.compose_texts(TODAY, WEEKS, SENT, SARI)
        self.assertEqual(c['text']['x'], f'{TODAY}\n\n{SENT_SHORT}\n\nQuellen: AGES, MedUni Wien, DVSV\n'
                                         '#SARSCoV2 #Österreich\nhttps://virenradar.at')
        self.assertEqual(c['x_thread'], [f'{SARI_SHORT}\n\nQuelle: DVSV'])
        # The head's exact boundary: 258 + 22 = 280
        c = ps.compose_texts(SHORT, WEEKS, SENT_WORST, SARI_WORST)
        self.assertEqual(ps.x_length(c['text']['x']), ps.X_LIMIT)
        self.assertIn('\n' + ps.X_HASHTAGS + '\n', c['text']['x'])

    def test_reply_when_head_too_full(self):
        c = ps.compose_texts(TWO, WEEKS, SENT, SARI)  # rung 3 weighs 271: no room for 22 more
        self.assertNotIn('#', c['text']['x'])
        self.assertEqual(c['x_thread'], [f'{SARI_SHORT}\n\nQuelle: DVSV\n\n{ps.X_HASHTAGS}'])

    def test_absent_when_neither_fits(self):
        c = ps.compose_texts(WORST, WEEKS)  # 269 weighted, no sentence, so no thread
        self.assertEqual(c['x_thread'], [])
        self.assertNotIn('#', c['text']['x'])
        x = 'a' * 250 + '\n' + ps.LINK_X  # 274
        self.assertEqual(ps.x_hashtags(x, ['b' * 258]), (x, ['b' * 258]))  # 258 + 23 > 280
        self.assertEqual(ps.x_hashtags(x, ['c', 'b' * 257]), (x, ['c', 'b' * 257 + '\n\n' + ps.X_HASHTAGS]))
        self.assertEqual(ps.x_hashtags(None, ['b']), (None, ['b']))

    def test_at_most_once_link_last_and_all_fit(self):
        for summary, sent, sari in self.FIXTURES:
            c = ps.compose_texts(summary, WEEKS, sent, sari)
            texts = [c['text']['x']] + c['x_thread']
            with self.subTest(summary=len(summary), sent=bool(sent), sari=bool(sari)):
                self.assertLessEqual(sum(t.count(ps.X_HASHTAGS) for t in texts), 1)
                self.assertIn(sum(t.count('#') for t in texts), (0, 2))
                self.assertTrue(c['text']['x'].endswith('\n' + ps.LINK_X))
                self.assertTrue(all(ps.fits_x(t) for t in texts))

    def test_rung_and_thread_as_without_hashtags(self):
        stand = 'Datenstand: ' + ' · '.join(f'{k} {ps.kw(d)}' for k, d in WEEKS.items())
        for summary, sent, sari in self.FIXTURES:
            c = ps.compose_texts(summary, WEEKS, sent, sari)
            n, plain = ps.pick(ps.candidates(summary, stand, sent, sari, ps.LINK_X), ps.fits_x)
            with self.subTest(summary=len(summary), sent=bool(sent), sari=bool(sari)):
                self.assertEqual(c['candidate']['x'], n)
                self.assertEqual(c['text']['x'].replace(ps.X_HASHTAGS + '\n', ''), plain)
                self.assertEqual([t.replace('\n\n' + ps.X_HASHTAGS, '') for t in c['x_thread']],
                                 ps.x_thread(plain, sent, sari))
                # x_thread ignores the hashtag line in the head
                self.assertEqual(ps.x_thread(c['text']['x'], sent, sari), ps.x_thread(plain, sent, sari))


class XThread(unittest.TestCase):
    """x_thread: the sentences text.x lost, as one reply with its own credit."""

    def thread(self, summary, sent=SENT, sari=SARI):
        return ps.compose_texts(summary, WEEKS, sent, sari)['x_thread']

    def test_follow_up_per_fixture(self):
        # Where text.x has no room for the hashtags, the reply carries them (+23)
        cases = [  # summary, sentinel, sari, weights
            (TODAY, SENT, SARI, [72]), (TODAY, SENT_WORST, SARI_WORST, [81]),
            (TWO, SENT, SARI, [95]), (TWO, SENT_WORST, SARI_WORST, [104]),
            (WORST, SENT, SARI, [214]), (WORST, SENT_WORST, SARI_WORST, [257]),
            (WORST, SENT, None, [148]), (WORST, None, SARI, [95]),
            (SHORT, SENT, SARI, []), (SHORT, SENT_WORST, SARI_WORST, []),
            (TWO, SENT, None, []),
        ]
        for summary, sent, sari, weights in cases:
            with self.subTest(summary=len(summary), sent=sent and sent is SENT_WORST, sari=bool(sari)):
                self.assertEqual([ps.x_length(t) for t in self.thread(summary, sent, sari)], weights)
        self.assertEqual(self.thread(TODAY), [f'{SARI_SHORT}\n\nQuelle: DVSV'])
        self.assertEqual(self.thread(WORST),
                         [f'{SENT_TAIL}\n{SARI_SHORT}\n\nQuellen: MedUni Wien, DVSV\n\n{ps.X_HASHTAGS}'])

    def test_every_sentence_exactly_once(self):
        for summary in (SHORT, TODAY, TWO, WORST):
            for sent, sari in ((SENT, SARI), (SENT_WORST, SARI_WORST), (None, SARI), (SENT, None)):
                c = ps.compose_texts(summary, WEEKS, sent, sari)
                lines = c['text']['x'].split('\n') + [line for t in c['x_thread'] for line in t.split('\n')]
                with self.subTest(summary=len(summary), sent=bool(sent), sari=bool(sari)):
                    if sent:
                        forms = (bf.sentinel_sentence(sent), bf.sentinel_sentence(sent, tail=False))
                        self.assertEqual(sum(line in forms for line in lines), 1)
                    if sari:
                        self.assertEqual(lines.count(bf.sari_sentence(sari)), 1)
                    said = [line for line in lines if line.startswith(('Sentinel', 'SARI'))]
                    self.assertEqual(len(said), bool(sent) + bool(sari))
                    if c['x_thread']:
                        self.assertNotIn('Datenstand', c['text']['x'])

    def test_each_fits_and_has_no_link(self):
        for summary in (SHORT, TODAY, TWO, WORST):
            for sent, sari in ((SENT, SARI), (SENT_WORST, SARI_WORST), (None, SARI), (SENT, None)):
                for text in self.thread(summary, sent, sari):
                    with self.subTest(summary=len(summary), text=text):
                        self.assertLessEqual(ps.x_length(text), ps.X_LIMIT)
                        self.assertNotIn('virenradar.at', text)
                        self.assertNotIn('Datenstand', text)

    def test_tail_only_loss_makes_no_thread(self):
        x = ps.compose_texts(SHORT, WEEKS, SENT_WORST, SARI_WORST)['text']['x']
        self.assertIn(bf.sentinel_sentence(SENT_WORST, tail=False), x.split('\n'))
        self.assertNotIn(bf.sentinel_sentence(SENT_WORST), x)
        self.assertEqual(ps.x_thread(x, SENT_WORST, SARI_WORST), [])

    def test_one_source_only(self):
        self.assertEqual(self.thread(WORST, SENT, None), [f'{SENT_TAIL}\n\nQuelle: MedUni Wien\n\n{ps.X_HASHTAGS}'])
        self.assertEqual(self.thread(WORST, None, SARI), [f'{SARI_SHORT}\n\nQuelle: DVSV\n\n{ps.X_HASHTAGS}'])
        self.assertEqual(self.thread(WORST, None, None), [])

    def test_no_text_x_no_thread(self):
        c = ps.compose_texts('a' * 223, WEEKS, SENT, SARI)
        self.assertNotIn('x', c['text'])
        self.assertEqual(c['x_thread'], [])

    def test_too_long_follow_up_drops_credit_then_warns(self):
        out = io.StringIO()
        with mock.patch.object(ps, 'sari_sentence', return_value='S' * 275), contextlib.redirect_stdout(out):
            self.assertEqual(ps.x_thread('head', None, SARI), ['S' * 275])
        self.assertEqual(out.getvalue(), '')
        with mock.patch.object(ps, 'sari_sentence', return_value='S' * 281), contextlib.redirect_stdout(out):
            self.assertEqual(ps.x_thread('head', None, SARI), [])
        self.assertIn('::warning title=X thread too long::281/280', out.getvalue())
        title = out.getvalue().split('::warning title=', 1)[1].split('::', 1)[0]
        self.assertNotIn(',', title)


class Feed(unittest.TestCase):
    """build_feed: a new entry carries the long sentences; old entries stay as they are."""

    def test_entry_text_and_old_entries(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(bf, 'newest_weeks', return_value=WEEKS), \
                mock.patch.object(bf, 'week_summary', return_value=TODAY), \
                mock.patch.object(bf, 'glance_facts', return_value={'sentinel': SENT, 'sari': SARI}):
            path = Path(tmp) / 'feed.xml'
            old = {'id': 'tag:virenradar.at,2026:stand/Abwasser-2026-W49/SARI-2026-W48/Sentinel-2026-W48',
                   'title': 'Neue Daten: Abwasser KW 49/2026', 'updated': '2026-12-04T11:00:00Z',
                   'summary': 'Abwasser KW 49/2026: alt. Datenstand: alt.'}
            path.write_text(render([old]), encoding='utf-8')
            self.assertEqual(bf.build_feed(tmp, now=NOW), 'Neue Daten: Abwasser KW 50/2026 · Sentinel KW 49/2026 · '
                                                          'SARI KW 49/2026')
            new, kept = bf.read_entries(path)
            self.assertEqual(kept, old)
            self.assertTrue(new['summary'].startswith(f'{TODAY} {SENT_LONG} {SARI_LONG} Datenstand: '))
            # A run with other sentences but the same weeks changes nothing
            before = path.read_bytes()
            with mock.patch.object(bf, 'glance_facts', return_value={'sentinel': None, 'sari': None}):
                self.assertIsNone(bf.build_feed(tmp, now=NOW + dt.timedelta(days=1)))
            self.assertEqual(path.read_bytes(), before)


TESTDATA = Path(__file__).resolve().parent / 'testdata'


def fixture_dir(tmp, last=None, **per_virus):
    """A copy of testdata/ages in `tmp` with every sample after `last` (or after
    the date given per virus) removed; a virus given as None is left out."""
    (Path(tmp) / 'ages').mkdir(parents=True, exist_ok=True)
    for key in bf.VIRUSES:
        day = per_virus.get(key, last)
        if key in per_virus and day is None:
            continue
        data = json.loads((TESTDATA / 'ages' / f'{key}.json').read_text(encoding='utf-8'))
        for t in data['data'] if day else ():
            keep = [i for i, x in enumerate(t['x']) if x[:10] <= day]
            for k in ('x', 'y', 'text'):
                t[k] = [t[k][i] for i in keep]
        (Path(tmp) / 'ages' / f'{key}.json').write_text(json.dumps(data), encoding='utf-8')
    return Path(tmp)


# The Wochensatz on real data (testdata/ages: the data branch of 2026-12-15, samples
# from 2025-08 on, one trace per name, hover text cut to its limit marker), cut at
# other weeks: (cut, Wochensatz, short form). The Wochensätze were recorded from
# week_summary before it was split into week_groups.
REAL_WEEKS = {
    'today': ({}, TODAY, 'SARS-CoV-2 steigt, Influenza und RSV niedrig'),
    'strong': ({'last': '2026-11-30'}, 'Abwasser KW 49/2026: SARS-CoV-2 steigt stark (20 von 20 Kläranlagen steigend), '
                                       'Influenza und RSV niedrig.',
               'SARS-CoV-2 steigt stark, Influenza und RSV niedrig'),
    'falling': ({'last': '2026-11-02'}, 'Abwasser KW 45/2026: SARS-CoV-2 sinkt (9 von 20 Kläranlagen sinkend), '
                                        'Influenza und RSV niedrig.',
                'SARS-CoV-2 sinkt, Influenza und RSV niedrig'),
    'two falling': ({'last': '2026-03-16'}, 'Abwasser KW 12/2026: SARS-CoV-2 sinkt (17 von 20 Kläranlagen sinkend), '
                                            'Influenza niedrig, RSV sinkt (5 von 20 Kläranlagen sinkend).',
                    'SARS-CoV-2 sinkt, Influenza niedrig, RSV sinkt'),
    'stable': ({'last': '2026-10-12'}, 'Abwasser KW 42/2026: SARS-CoV-2 stabil, Influenza und RSV niedrig.',
               'SARS-CoV-2 stabil, Influenza und RSV niedrig'),
    'mixed weeks': ({'rsv': '2026-11-30'}, 'Abwasser: SARS-CoV-2 steigt (20 von 20 Kläranlagen steigend, KW 50/2026), '
                                           'Influenza niedrig (KW 50/2026), RSV niedrig (KW 49/2026).',
                    'SARS-CoV-2 steigt (KW 50/2026), Influenza niedrig (KW 50/2026), RSV niedrig (KW 49/2026)'),
    'mixed weeks grouped': ({'influenza': '2026-11-30', 'rsv': '2026-11-30'},
                            'Abwasser: SARS-CoV-2 steigt (20 von 20 Kläranlagen steigend, KW 50/2026), '
                            'Influenza und RSV niedrig (KW 49/2026).',
                            'SARS-CoV-2 steigt (KW 50/2026), Influenza und RSV niedrig (KW 49/2026)'),
    'missing virus': ({'influenza': None}, 'Abwasser KW 50/2026: SARS-CoV-2 steigt (20 von 20 Kläranlagen steigend), '
                                           'RSV niedrig.',
                      'SARS-CoV-2 steigt, RSV niedrig'),
}


def short_form(data_dir):
    """The headline form of the Wochensatz: its groups without plant counts (group_parts(short=True))."""
    return bf.join_parts(bf.group_parts(bf.week_groups(bf.virus_weeks(data_dir)), short=True))


class WochensatzOnRealData(unittest.TestCase):
    """week_summary and its short form on real files; the other tests patch them."""

    def test_recorded_sentences(self):
        for name, (cut, long, short) in REAL_WEEKS.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                self.assertEqual(bf.week_summary(fixture_dir(tmp, **cut)), long)
                self.assertEqual(short_form(fixture_dir(tmp, **cut)), short)

    def test_no_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(bf.week_summary(Path(tmp)))

    def test_malformed_plant_date_of_a_low_virus(self):
        """Plant trends are only computed for a rising or falling virus: a broken
        date in an Influenza plant trace leaves the Wochensatz as it was."""
        with tempfile.TemporaryDirectory() as tmp:
            path = fixture_dir(tmp) / 'ages' / 'influenza.json'
            data = json.loads(path.read_text(encoding='utf-8'))
            plant = next(t for t in data['data'] if t['name'] != 'Österreich')
            plant['x'][-1] = '2026-13-45'
            path.write_text(json.dumps(data), encoding='utf-8')
            self.assertEqual(bf.week_summary(Path(tmp)), TODAY)

    def test_worst_case_groups(self):
        """The 211-character Wochensatz (all three counted, three weeks) from its groups."""
        groups = [{'names': [name], 'label': 'steigt stark', 'count': (n, 20, 'steigend'), 'week': week,
                   'shared': False}
                  for name, n, week in (('SARS-CoV-2', 18, dt.date(2026, 12, 7)), ('Influenza', 11, dt.date(2026, 11, 30)),
                                        ('RSV', 14, dt.date(2026, 11, 23)))]
        self.assertEqual(f'Abwasser: {bf.join_parts(bf.group_parts(groups))}.', WORST)
        self.assertEqual(len(WORST), 211)
        self.assertEqual(bf.join_parts(bf.group_parts(groups, short=True)),
                         'SARS-CoV-2 steigt stark (KW 50/2026), Influenza steigt stark (KW 49/2026), '
                         'RSV steigt stark (KW 48/2026)')

    def test_count_without_plants_has_no_clause(self):
        groups = bf.week_groups([{'name': 'SARS-CoV-2', 'week': dt.date(2026, 12, 7), 'label': 'steigt',
                                  'count': (0, 0, 'steigend')},
                                 {'name': 'RSV', 'week': dt.date(2026, 12, 7), 'label': 'steigt', 'count': None}])
        self.assertEqual(bf.group_parts(groups), [('SARS-CoV-2 steigt', None), ('RSV steigt', None)])


class Facet(unittest.TestCase):
    def test_byte_offsets(self):
        for facts, offsets in (((), (231, 244)), ((SENT, SARI), (268, 281))):
            text = ps.compose_texts(TODAY, WEEKS, *facts)['text']['bluesky']
            idx = ps.link_facet(text)['index']
            self.assertEqual((idx['byteStart'], idx['byteEnd']), offsets)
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
            # A post id in the platform's history is done, also when the state moved on
            ({'id': 'C', 'status': 'failed', 'history': ['B']}, entry, True, False, 'done'),
            ({'id': 'C', 'status': 'posted', 'history': ['A', 'B']}, entry, True, True, 'done'),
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

    def test_graph_error_object(self):
        body = (b'{"error": {"message": "Error validating access token: Session has expired",'
                b' "type": "OAuthException", "code": 190, "error_subcode": 463, "fbtrace_id": "A1"}}')
        err = self.http_error(body)
        self.assertEqual(err.error, 'OAuthException-190-463')
        self.assertNotIn('expired', str(err))
        self.assertEqual(self.http_error(b'{"error": {"type": "OAuthException", "code": 190}}').error,
                         'OAuthException-190')

    def test_raw_answer(self):
        resp = mock.MagicMock()
        resp.__enter__.return_value = resp
        resp.status, resp.headers, resp.read.return_value = 200, {'Content-Type': 'image/jpeg'}, b'\xff\xd8\xff'
        with mock.patch('urllib.request.urlopen', return_value=resp):
            got = ps.request('imageUrl', 'GET', 'https://example.org/ig.jpg', raw=True)
        self.assertEqual(got, {'status': 200, 'content_type': 'image/jpeg', 'body': b'\xff\xd8\xff'})

    def test_http_exception(self):
        with mock.patch('urllib.request.urlopen', side_effect=http.client.IncompleteRead(b'')), \
                self.assertRaises(ps.PostError) as cm:
            ps.request('uploadBlob', 'POST', 'https://bsky.social/x', data=b'')
        self.assertEqual((cm.exception.status, cm.exception.error), ('-', 'IncompleteRead'))


class Uncertain(unittest.TestCase):
    """PostError.uncertain: whether a failed publishing call may have posted anyway."""

    def failure(self, step, side_effect):
        with mock.patch('urllib.request.urlopen', side_effect=side_effect), self.assertRaises(ps.PostError) as cm:
            ps.request(step, 'POST', 'https://bsky.social/x', body={})
        return cm.exception

    def http_error(self, code, body=b'{"error": "InvalidRequest"}'):
        return urllib.error.HTTPError('https://bsky.social/x', code, 'x', {}, io.BytesIO(body))

    def test_timeout(self):
        for step in ps.PUBLISH_STEPS:
            self.assertTrue(self.failure(step, TimeoutError('timed out')).uncertain)

    def test_network_error(self):
        self.assertTrue(self.failure('createRecord', urllib.error.URLError('reset')).uncertain)
        self.assertTrue(self.failure('mediaPublish', http.client.RemoteDisconnected('gone')).uncertain)

    def test_server_error(self):
        self.assertTrue(self.failure('createRecord', self.http_error(503)).uncertain)
        self.assertTrue(self.failure('mediaPublish', self.http_error(500, b'{}')).uncertain)

    def test_answer_without_id(self):
        def call(step, *a, **kw):
            if step == 'getRecord':
                raise ps.PostError(step, 400, 'RecordNotFound')
            return {'createSession': {'accessJwt': JWT, 'did': 'did:plc:test'}, 'listRecords': {'records': []},
                    'uploadBlob': {'blob': {}}, 'createRecord': {'cid': 'bafy'}}[step]
        with self.assertRaises(ps.PostError) as cm:
            ps.post_bluesky('h', 'p', 'x virenradar.at', 'alt', tiny_png(), {'width': 1, 'height': 1}, NOW, call,
                            rkey='3n3zzo4rk2222')
        self.assertEqual(str(cm.exception), 'createRecord: HTTP 2xx answer without uri')
        self.assertTrue(cm.exception.uncertain)

        def ig_call(step, *a, **kw):
            return {'createContainer': {'id': 'c1'}, 'containerStatus': {'status_code': 'FINISHED'},
                    'mediaPublish': []}[step]
        with self.assertRaises(ps.PostError) as cm:
            ps.publish_container(IG_TOKEN, IG_ID, {}, ig_call, lambda s: None)
        self.assertEqual(str(cm.exception), 'mediaPublish: HTTP 2xx answer without id')
        self.assertTrue(cm.exception.uncertain)

    def test_refusal(self):
        # Graph: only a listed (code, subcode). Bluesky's createRecord never: a taken record key
        # may answer HTTP 400 with an error token too
        self.assertTrue(self.failure('createRecord', self.http_error(400)).uncertain)
        too_large = b'{"error": {"type": "OAuthException", "code": 36000, "error_subcode": 2207004}}'
        self.assertFalse(self.failure('mediaPublish', self.http_error(400, too_large)).uncertain)
        # A 4xx without an error token is not known to be a refusal, nor another 4xx
        self.assertTrue(self.failure('createRecord', self.http_error(400, b'<html>')).uncertain)
        self.assertTrue(self.failure('createRecord', self.http_error(401)).uncertain)
        # A Graph error outside IG_REFUSED, also a temporary one Meta sends as HTTP 400
        for body in (b'{"error": "InvalidRequest"}',
                     b'{"error": {"type": "OAuthException", "code": -1, "error_subcode": 2207001}}',
                     b'{"error": {"type": "OAuthException", "code": 100}}'):
            self.assertTrue(self.failure('mediaPublish', self.http_error(400, body)).uncertain, body)

    def test_other_steps_never_uncertain(self):
        for step in ('createSession', 'listRecords', 'uploadBlob', 'createContainer', 'containerStatus'):
            self.assertFalse(self.failure(step, TimeoutError('timed out')).uncertain)
            self.assertFalse(self.failure(step, self.http_error(503)).uncertain)

    def test_only_logged(self):
        with mock.patch.dict('os.environ', {}, clear=True):  # no job summary
            too_large = graph_error('mediaPublish', 400, type='OAuthException', code=36000, error_subcode=2207004)
            for err, unknown in ((ps.PostError('createRecord', '-', 'TimeoutError'), True),
                                 (ps.PostError('createRecord', 400, 'InvalidRequest'), True),
                                 (too_large, False)):
                posted, out = {}, io.StringIO()
                with contextlib.redirect_stdout(out):
                    ps.handle('bluesky', 'post', {'id': POST_ID}, posted, lambda: None, mock.Mock(side_effect=err))
                self.assertEqual(posted['bluesky'], {'id': POST_ID, 'status': 'failed'})
                self.assertEqual('outcome unknown' in out.getvalue(), unknown)


def graph_error(step, status, **error):
    """The PostError request() raises for an HTTP `status` answer with this Graph error object."""
    body = io.BytesIO(json.dumps({'error': error}).encode())
    with mock.patch('urllib.request.urlopen',
                    side_effect=urllib.error.HTTPError('https://graph.facebook.com/', status, 'Error', {}, body)):
        try:
            ps.request(step, 'POST', 'https://graph.facebook.com/')
        except ps.PostError as e:
            return e
    raise AssertionError('no PostError')


class ErrorClass(unittest.TestCase):
    """error_class: only a listed refusal is `refused`; the rest of the Graph errors stay `unknown`."""

    def test_graph(self):
        cases = {  # (status, error object): class
            (400, (('code', 36000), ('error_subcode', 2207004))): 'refused',
            (400, (('code', 36003), ('error_subcode', 2207009))): 'refused',
            # Meta's temporary errors sent as HTTP 400
            (400, (('code', -1), ('error_subcode', 2207001))): 'unknown',
            (400, (('code', 24), ('error_subcode', 2207008))): 'unknown',
            (400, (('code', 9007), ('error_subcode', 2207027))): 'unknown',
            # A listed pair that is transient, comes as another status or without its subcode
            (400, (('code', 36000), ('error_subcode', 2207004), ('is_transient', True))): 'unknown',
            (500, (('code', 36000), ('error_subcode', 2207004))): 'unknown',
            (400, (('code', 36001),)): 'unknown',
            (400, (('code', 36000),)): 'unknown',
            (400, (('code', '36000'), ('error_subcode', 2207004))): 'unknown',
            (400, (('error_subcode', 2207004),)): 'unknown',
            (400, ()): 'unknown',
            (400, (('code', 190), ('error_subcode', 463))): 'token',
            (400, (('code', 200), ('error_subcode', 5258005))): 'blocked',
            (403, (('code', 200), ('error_subcode', 5258005))): 'blocked',
            (400, (('code', 200),)): 'unknown',
        }
        for (status, error), want in cases.items():
            with self.subTest(status=status, error=error):
                e = graph_error('createContainer', status, type='OAuthException', **dict(error))
                self.assertEqual(ps.error_class(e), want)
                self.assertEqual(ps.PostError('mediaPublish', e.status, e.error, '', e.code, e.subcode,
                                              e.transient).uncertain, want != 'refused')

    def test_bluesky_and_others(self):
        self.assertEqual(ps.error_class(ps.PostError('uploadBlob', 400, 'InvalidRequest')), 'refused')
        self.assertEqual(ps.error_class(ps.PostError('uploadBlob', 400, '')), 'unknown')
        # createRecord carries the week's record key; a taken key may answer HTTP 400 too
        self.assertEqual(ps.error_class(ps.PostError('createRecord', 400, 'InvalidRequest')), 'unknown')
        self.assertEqual(ps.error_class(ps.PostError('uploadBlob', 413, 'PayloadTooLarge')), 'unknown')
        self.assertEqual(ps.error_class(ps.PostError('uploadBlob', '-', 'TimeoutError')), 'unknown')
        self.assertEqual(ps.error_class(ps.PostError('createContainer', '-', 'deadline')), 'unknown')
        self.assertEqual(ps.error_class(RuntimeError('x')), 'unknown')


class FlowBase(unittest.TestCase):
    """run() end to end on a temporary data dir, with week_summary, newest_weeks
    and the Sentinel and SARI facts patched (self.facts['sentinel'|'sari']).
    carousel_sets and story_video are patched too (self.carousel, self.video,
    {} unless a test lists a set or a video), so this file, the posting gate,
    never imports build_carousel;
    test_carousel_data.py's CarouselFlow sets real_carousel for the real one."""

    real_carousel = False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / 'og.png').write_bytes(tiny_png())
        (self.dir / 'ig.jpg').write_bytes(TINY_JPEG)
        (self.dir / 'ig_story.jpg').write_bytes(TINY_STORY)
        self.write_feed([{'id': ENTRY_ID, 'title': 't', 'updated': UPDATED, 'summary': 's'}])
        self.facts = {'sentinel': SENT, 'sari': SARI}
        # The data's newest weeks; a test that writes a feed entry for another
        # Abwasser week sets them to match, as fetch_all_data.py does
        self.weeks = WEEKS
        self.assertEqual(ps.abwasser_week(ENTRY_ID), bf.week_key(WEEKS['Abwasser']))
        patches = [mock.patch.object(ps, 'week_summary', return_value=TODAY),
                   mock.patch.object(ps, 'newest_weeks', side_effect=lambda d: self.weeks),
                   mock.patch.object(bf, 'sentinel_facts', side_effect=lambda d, a: self.load('sentinel', a)),
                   mock.patch.object(bf, 'sari_facts', side_effect=lambda d, a: self.load('sari', a))]
        self.carousel, self.video = {}, {}
        if not self.real_carousel:
            patches += [mock.patch.object(ps, 'carousel_sets', side_effect=lambda d, s, f: dict(self.carousel)),
                        mock.patch.object(ps, 'story_video', side_effect=lambda d, w: dict(self.video))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def load(self, name, abwasser):
        self.assertEqual(abwasser, self.weeks['Abwasser'])
        fact = self.facts[name]
        if isinstance(fact, Exception):
            raise fact
        return fact

    def write_feed(self, entries):
        (self.dir / 'feed.xml').write_text(render(entries), encoding='utf-8')

    def run_step(self, env=ENV, post_current=False, fake=None, dry_run=False, now=NOW, platforms=tuple(ps.PLATFORMS),
                 push=lambda: None, data_rev=DATA_REV):
        """Run the step; returns stdout plus the job summary it wrote. `push` stands in for
        push_state and succeeds by default; None is a run without --push-state."""
        out, summary = io.StringIO(), self.dir / 'summary.md'
        summary.write_text('', encoding='utf-8')
        fake = fake or FakeXrpc()
        with contextlib.redirect_stdout(out), \
                mock.patch.dict('os.environ', {'GITHUB_STEP_SUMMARY': str(summary)}, clear=True):
            code = ps.run(self.dir, dry_run=dry_run, post_current=post_current, env=env, now=now,
                          call=fake, data_rev=data_rev, sleep=getattr(fake, 'sleep', lambda s: None),
                          platforms=platforms, push=push, clock=getattr(fake, 'clock', time.monotonic))
        self.assertEqual(code, 0)
        return out.getvalue() + summary.read_text(encoding='utf-8')

    def social(self):
        return json.loads((self.dir / 'social.json').read_text(encoding='utf-8'))

    def list_set(self, key='images'):
        """Four distinct files of a carousel set in the data dir, listed as carousel_sets lists them."""
        name, make, size = {'images': ('xb-{}.png', tiny_png, (1200, 1200)),
                            'images_instagram': ('ig-{}.jpg', lambda w, h: TINY_JPEG, (1080, 1350))}[key]
        (self.dir / 'carousel').mkdir(exist_ok=True)
        listed = []
        for n in range(1, 5):
            path = 'carousel/' + name.format(n)
            blob = make(*size) + path.encode()
            (self.dir / path).write_bytes(blob)
            listed.append({'path': path, 'sha256': hashlib.sha256(blob).hexdigest(), 'bytes': len(blob),
                           'width': size[0], 'height': size[1], 'alt': f'Grafik von virenradar.at. Folie {n}.'})
        self.carousel[key] = listed
        return listed

    def set_posted(self, value, platform='bluesky'):
        s = self.social()
        s.setdefault('posted', {})[platform] = value
        (self.dir / 'social.json').write_text(json.dumps(s), encoding='utf-8')


class Flow(FlowBase):
    def test_not_configured_writes_texts_only(self):
        self.run_step(env={})
        s = self.social()
        self.assertEqual((s['id'], s['post_id'], s['post_updated']), (ENTRY_ID, POST_ID, UPDATED))
        self.assertEqual(set(s['text']), {'bluesky', 'x', 'instagram'})
        self.assertNotIn('posted', s)

    def test_x_too_long_warns_and_writes_the_rest(self):
        with mock.patch.object(ps, 'week_summary', return_value='a' * 223):
            out = self.run_step(env={})
        self.assertIn('::warning title=Post text too long::x: no candidate fits the limit', out)
        self.assertNotIn('too long::bluesky', out)
        self.assertNotIn('too long::instagram', out)
        s = self.social()
        self.assertEqual(set(s['text']), {'bluesky', 'instagram'})
        self.assertNotIn('posted', s)
        self.assertNotIn('x_thread', s)

    def test_thread_written_to_social_json(self):
        self.run_step(env={})
        self.assertEqual(self.social()['x_thread'], [f'{SARI_SHORT}\n\nQuelle: DVSV'])

    def test_no_thread_key_when_nothing_dropped(self):
        self.run_step(env={})
        self.facts['sari'] = None
        self.run_step(env={})
        s = self.social()
        self.assertIn(SENT_TAIL, s['text']['x'])
        self.assertNotIn('x_thread', s)

    def test_first_run_is_baseline(self):
        fake = FakeXrpc()
        self.run_step(fake=fake)
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.social()['posted']['bluesky'], {'id': POST_ID, 'status': 'baseline'})

    def test_success_writes_posted_and_hides_secrets(self):
        fake = FakeXrpc()
        out = self.run_step(post_current=True, fake=fake)
        self.assertEqual(fake.calls, ['createSession', 'listRecords', 'getRecord', 'uploadBlob', 'createRecord'])
        self.assertEqual(self.social()['posted']['bluesky'],
                         {'id': POST_ID, 'status': 'posted', 'uri': 'at://did:plc:test/app.bsky.feed.post/new'})
        rec = fake.records[0]
        self.assertEqual(rec['langs'], ['de'])
        self.assertEqual(rec['text'], ps.compose_texts(TODAY, WEEKS, SENT, SARI)['text']['bluesky'])
        self.assertIn(SENT_SHORT, rec['text'])
        self.assertEqual(rec['facets'][0]['index'], {'byteStart': 268, 'byteEnd': 281})
        self.assertEqual(rec['embed']['images'][0]['aspectRatio'], {'width': 1200, 'height': 630})
        self.assertEqual(fake.rkeys, [ps.week_rkey(POST_ID)])
        self.assertEqual(fake.rkeys_checked, [ps.week_rkey(POST_ID)])  # getRecord: RecordNotFound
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
        # The posted week goes into `history`, seeded from a state without one
        self.assertEqual(self.social()['posted']['bluesky'],
                         {'id': POST_ID, 'status': 'failed', 'history': [POST_ID.replace('W50', 'W49')]})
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
        self.assertEqual(set(s['text']), {'bluesky', 'x', 'instagram'})
        self.assertEqual(s['posted']['bluesky'], ATTEMPTED)

    def test_sentinel_or_sari_only_entry_does_not_repost(self):
        self.run_step(post_current=True)
        newer = 'tag:virenradar.at,2026:stand/Abwasser-2026-W50/SARI-2026-W50/Sentinel-2026-W50'
        self.write_feed([{'id': newer, 'title': 't', 'updated': '2026-12-15T06:17:00Z', 'summary': 's'},
                         {'id': ENTRY_ID, 'title': 't', 'updated': UPDATED, 'summary': 's'}])
        # The new week changes the sentences, and with them the stored texts, but posts nothing
        self.facts = {'sentinel': {**SENT, 'week': dt.date(2026, 12, 7)},
                      'sari': {**SARI, 'week': dt.date(2026, 11, 23)}}
        fake = FakeXrpc()
        self.run_step(fake=fake, post_current=True)
        self.assertEqual(fake.calls, [])
        s = self.social()
        self.assertIn('Sentinel KW 50:', s['text']['bluesky'])
        self.assertEqual((s['id'], s['post_id'], s['post_updated']), (newer, POST_ID, UPDATED))
        # A new Abwasser week posts again
        week51 = 'tag:virenradar.at,2026:stand/Abwasser-2026-W51/SARI-2026-W50/Sentinel-2026-W50'
        self.write_feed([{'id': week51, 'title': 't', 'updated': '2026-12-18T12:17:00Z', 'summary': 's'}])
        self.weeks = {**WEEKS, 'Abwasser': dt.date(2026, 12, 14)}
        fake = FakeXrpc()
        self.run_step(fake=fake, now=dt.datetime(2026, 12, 18, 13, tzinfo=dt.timezone.utc))
        self.assertEqual(fake.calls[-1], 'createRecord')
        self.assertEqual(self.social()['posted']['bluesky']['id'], POST_ID.replace('W50', 'W51'))

    def test_broken_source_leaves_its_sentence_out(self):
        self.facts['sari'] = ValueError('broken patient.json')
        fake = FakeXrpc()
        out = self.run_step(post_current=True, fake=fake)
        self.assertIn('::warning title=Sentence left out::sari: ValueError', out)
        self.assertNotIn('broken', out)
        text = fake.records[0]['text']
        self.assertIn(SENT_TAIL, text)
        self.assertNotIn('SARI', text)
        self.assertEqual(self.social()['posted']['bluesky']['status'], 'posted')

    def test_no_facts_gives_the_old_texts(self):
        self.facts = {'sentinel': None, 'sari': None}
        self.run_step(env={})
        self.assertEqual(self.social()['text'], ps.compose_texts(TODAY, WEEKS)['text'])
        self.assertIn('Datenstand', self.social()['text']['bluesky'])

    def test_retry_after_sentinel_moved_posts_once_with_new_text(self):
        self.run_step(post_current=True, fake=FakeXrpc(fail_at='uploadBlob'))
        self.assertEqual(self.social()['posted']['bluesky'], {'id': POST_ID, 'status': 'failed'})
        old = self.social()['text']['bluesky']
        self.facts['sentinel'] = {**SENT, 'week': dt.date(2026, 12, 7)}
        fake = FakeXrpc()
        self.run_step(fake=fake)
        self.assertEqual(fake.calls.count('createRecord'), 1)
        self.assertIn('Sentinel KW 50:', fake.records[0]['text'])
        self.assertNotEqual(fake.records[0]['text'], old)
        fake = FakeXrpc()
        self.run_step(fake=fake, post_current=True)
        self.assertEqual(fake.calls, [])
        # A post that landed but was recorded as failed, with the sentences of
        # before: the same Wochensatz still marks it as this week's
        self.set_posted({'id': POST_ID, 'status': 'failed'})
        fake = FakeXrpc(existing_text=old)
        self.run_step(fake=fake)
        self.assertEqual(fake.calls, ['createSession', 'listRecords'])
        self.assertEqual(self.social()['posted']['bluesky'],
                         {'id': POST_ID, 'status': 'posted', 'uri': 'at://did:plc:test/app.bsky.feed.post/old'})
        # Not covered: a Wochensatz that changed before the retry when the
        # state with its heads was lost too (here: a failed state without heads)
        self.set_posted({'id': POST_ID, 'status': 'failed'})
        fake = FakeXrpc(existing_text=old.replace('niedrig', 'stabil'))
        self.run_step(fake=fake)
        self.assertEqual(fake.calls[-1], 'createRecord')

    def test_feed_behind_data_posts_nothing(self):
        # og.png failed in the run that brought W51, so the feed still ends at W50
        self.weeks = {**WEEKS, 'Abwasser': dt.date(2026, 12, 14)}
        for state, current in (({'id': POST_ID, 'status': 'failed'}, False),
                               ({'id': POST_ID.replace('W50', 'W49'), 'status': 'posted'}, False),
                               ({'id': POST_ID, 'status': 'baseline'}, True)):
            with self.subTest(state=state, current=current):
                (self.dir / 'social.json').write_text(json.dumps({'posted': {p: state for p in ps.PLATFORMS}}),
                                                      encoding='utf-8')
                before = (self.dir / 'social.json').read_bytes()
                fake = FakeGraph()
                out = self.run_step(env=ENV_IG, post_current=current, fake=fake)
                self.assertEqual((fake.calls, fake.xrpc.calls), ([], []))
                self.assertEqual((self.dir / 'social.json').read_bytes(), before)
                self.assertIn(f'::warning title={ps.FEED_WEEK_TITLE}::feed Abwasser 2026-W50 '
                              'but data Abwasser 2026-W51; nothing written or posted', out)
        self.assertNotIn(',', ps.FEED_WEEK_TITLE)
        # A dry run says why it shows nothing
        out = self.run_step(env=ENV_IG, fake=fake, dry_run=True)
        self.assertIn('Dry run: no texts shown', out)
        self.assertNotIn('---- text', out)
        # AGES withdrew a week: the feed is ahead of the data
        self.weeks = {**WEEKS, 'Abwasser': dt.date(2026, 11, 30)}
        fake = FakeGraph()
        out = self.run_step(env=ENV_IG, post_current=True, fake=fake)
        self.assertEqual((fake.calls, fake.xrpc.calls), ([], []))
        self.assertEqual((self.dir / 'social.json').read_bytes(), before)
        self.assertIn('feed Abwasser 2026-W50 but data Abwasser 2026-W49', out)
        self.weeks = {**WEEKS, 'Abwasser': dt.date(2026, 12, 14)}
        # Once the feed has the W51 entry, the week is posted
        week51 = 'tag:virenradar.at,2026:stand/Abwasser-2026-W51/SARI-2026-W49/Sentinel-2026-W49'
        self.write_feed([{'id': week51, 'title': 't', 'updated': '2026-12-11T12:00:00Z', 'summary': 's'}])
        fake = FakeXrpc()
        self.run_step(fake=fake, platforms=('bluesky',))
        self.assertEqual(fake.calls[-1], 'createRecord')
        self.assertEqual(self.social()['posted']['bluesky']['id'], POST_ID.replace('W50', 'W51'))

    def test_malformed_list_records_fails_closed(self):
        for answer, reason in (({}, 'answer without records'), ({'records': None}, 'answer without records'),
                               ({'records': [{'value': {'text': TODAY + '\n\nx'}}]}, 'record without uri')):
            with self.subTest(answer=answer):
                fake = FakeXrpc()
                fake.list_answer = answer
                out = self.run_step(post_current=True, fake=fake)
                self.assertEqual(fake.calls, ['createSession', 'listRecords'])
                self.assertIn(f'::warning title=Bluesky post failed::listRecords: HTTP - {reason}', out)
                self.assertEqual(self.social()['posted']['bluesky'], {'id': POST_ID, 'status': 'failed'})

    def test_lost_answer_then_revised_wochensatz_is_counted(self):
        fake = FakeXrpc(lose_at='createRecord')
        out = self.run_step(post_current=True, fake=fake)
        self.assertIn('::warning title=Bluesky post failed::createRecord: HTTP - TimeoutError', out)
        self.assertEqual(self.social()['posted']['bluesky'], ATTEMPTED)
        landed = fake.records[0]['text']
        with mock.patch.object(ps, 'week_summary', return_value=REVISED):
            # Failures before and at createRecord keep the heads; a second attempt adds its own
            self.run_step(fake=FakeXrpc(fail_at='listRecords', existing_text=landed))
            self.assertEqual(self.social()['posted']['bluesky'], ATTEMPTED)
            self.run_step(fake=FakeXrpc(fail_at='createRecord'))
            self.assertEqual(self.social()['posted']['bluesky']['heads'], [TODAY, REVISED])
            fake = FakeXrpc(existing_text=landed)
            self.run_step(fake=fake)
        self.assertEqual(fake.calls, ['createSession', 'listRecords'])
        self.assertEqual(self.social()['posted']['bluesky'],
                         {'id': POST_ID, 'status': 'posted', 'uri': 'at://did:plc:test/app.bsky.feed.post/old'})

    def test_heads_survive_skipped_old(self):
        # post_current, createRecord's answer lost; past 72 hours the week is given up;
        # the Wochensatz is revised; a second post_current must find the landed post
        fake = FakeXrpc(lose_at='createRecord')
        self.run_step(post_current=True, fake=fake)
        landed = fake.records[0]['text']
        later = NOW + dt.timedelta(hours=73)
        self.run_step(fake=FakeXrpc(), now=later)
        self.assertEqual(self.social()['posted']['bluesky'], {'id': POST_ID, 'status': 'skipped-old', 'heads': [TODAY]})
        with mock.patch.object(ps, 'week_summary', return_value=REVISED):
            fake = FakeXrpc(existing_text=landed)
            self.run_step(post_current=True, fake=fake, now=later)
        self.assertEqual(fake.calls, ['createSession', 'listRecords'])
        self.assertEqual(self.social()['posted']['bluesky'],
                         {'id': POST_ID, 'status': 'posted', 'uri': 'at://did:plc:test/app.bsky.feed.post/old'})

    def test_head_of_normalises(self):
        text = f'Abwasser{NBSP}KW 50/2026:  SARS-CoV-2 \nsteigt.\n\nSentinel …'
        self.assertEqual(ps.head_of(text), 'Abwasser KW 50/2026: SARS-CoV-2 steigt.')
        remote = 'Abwasser KW 50/2026: SARS-CoV-2 steigt.\n\nanders'
        self.assertTrue(ps.same_post(remote, 'x\n\ny', [ps.head_of(text)]))
        self.assertTrue(ps.same_post(text, remote))  # the remote side is normalised too

    def test_heads_of_another_week_are_ignored(self):
        last_week = TODAY.replace('KW 50', 'KW 49')
        self.run_step(env={})
        self.set_posted({'id': POST_ID.replace('W50', 'W49'), 'status': 'failed', 'heads': [last_week]})
        fake = FakeXrpc(existing_text=f'{last_week}\n\nQuellen: …')
        self.run_step(fake=fake)
        self.assertEqual(fake.calls[-1], 'createRecord')
        self.assertEqual(ps.stored_heads({'id': 'A', 'heads': ['h']}, 'B'), [])
        self.assertEqual(ps.failed_state({'id': 'A', 'heads': ['h']}, 'B', 'g'), {'id': 'B', 'status': 'failed',
                                                                                  'heads': ['g']})
        self.assertEqual(ps.failed_state({'id': 'B', 'heads': ['h']}, 'B', 'h'), {'id': 'B', 'status': 'failed',
                                                                                  'heads': ['h']})

    def test_week_rkey(self):
        # Monday 2026-12-07 00:00 UTC, clock id 0; the atproto TID syntax
        self.assertEqual(ps.week_rkey(POST_ID), '3n3zzo4rk2222')
        keys = [ps.week_rkey(POST_ID.replace('2026-W50', w)) for w in ('2026-W49', '2026-W50', '2026-W53', '2027-W01')]
        self.assertEqual(keys, sorted(set(keys)))
        for key in keys:
            self.assertRegex(key, r'^[234567abcdefghij][234567abcdefghijklmnopqrstuvwxyz]{12}$')
        # Every entry id of the same Abwasser week gives the same key
        self.assertEqual(ps.week_rkey(ENTRY_ID), ps.week_rkey(POST_ID))

    def test_record_key_counts_as_posted(self):
        # A record under this week's key, whatever its text, is this week's post
        fake = FakeXrpc()
        fake.list_answer = {'records': [{'uri': f'at://did:plc:test/app.bsky.feed.post/{ps.week_rkey(POST_ID)}',
                                         'value': {'text': 'anders'}},
                                        {'uri': 'at://did:plc:test/app.bsky.feed.post/3n3igfokc2222',
                                         'value': {'text': 'last week'}}]}
        self.run_step(post_current=True, fake=fake)
        self.assertEqual(fake.calls, ['createSession', 'listRecords'])
        self.assertEqual(self.social()['posted']['bluesky']['uri'],
                         f'at://did:plc:test/app.bsky.feed.post/{ps.week_rkey(POST_ID)}')
        # Last week's key alone does not count
        fake = FakeXrpc()
        fake.list_answer = {'records': [{'uri': 'at://did:plc:test/app.bsky.feed.post/3n3igfokc2222',
                                         'value': {'text': 'last week'}}]}
        self.set_posted({'id': POST_ID, 'status': 'failed'})
        self.run_step(fake=fake)
        self.assertEqual(fake.calls[-1], 'createRecord')

    def test_get_record_finds_the_week(self):
        # Ten newer records hide the week's post from listRecords; getRecord on its key finds it
        uri = f'at://did:plc:test/app.bsky.feed.post/{ps.week_rkey(POST_ID)}'
        fake = FakeXrpc()
        fake.list_answer = {'records': [{'uri': f'at://did:plc:test/app.bsky.feed.post/newer{i}',
                                         'value': {'text': 'reply'}} for i in range(10)]}
        fake.stored = {ps.week_rkey(POST_ID): uri}
        self.run_step(env={})
        self.set_posted({'id': POST_ID, 'status': 'failed'})
        out = self.run_step(fake=fake)
        self.assertEqual(fake.calls, ['createSession', 'listRecords', 'getRecord'])
        self.assertEqual(fake.rkeys_checked, [ps.week_rkey(POST_ID)])
        self.assertEqual(self.social()['posted']['bluesky'], {'id': POST_ID, 'status': 'posted', 'uri': uri})
        self.assertNotIn('warning', out)

    def test_get_record_failure_fails_closed(self):
        # Only HTTP 400 RecordNotFound means "no record"; anything else posts nothing and is retried
        for err, answer in ((ps.PostError('getRecord', 500, 'InternalServerError'), None),
                            (ps.PostError('getRecord', 400, 'InvalidRequest'), None),
                            (ps.PostError('getRecord', 404, 'RecordNotFound'), None),
                            (ps.PostError('getRecord', '-', 'TimeoutError'), None),
                            (None, {'cid': 'bafy'}), (None, [])):
            with self.subTest(err=err, answer=answer):
                (self.dir / 'social.json').unlink(missing_ok=True)
                fake = FakeXrpc()
                fake.get_error, fake.get_answer = err, answer
                out = self.run_step(post_current=True, fake=fake)
                self.assertEqual(fake.calls, ['createSession', 'listRecords', 'getRecord'])
                self.assertIn('::warning title=Bluesky post failed::getRecord: ', out)
                self.assertNotIn('outcome unknown', out)
                self.assertEqual(self.social()['posted']['bluesky'], {'id': POST_ID, 'status': 'failed'})
                fake = FakeXrpc()
                self.run_step(fake=fake)
                self.assertEqual(fake.calls[-1], 'createRecord')
                self.assertEqual(self.social()['posted']['bluesky']['status'], 'posted')

    def test_taken_key_is_outcome_unknown(self):
        # createRecord refused with HTTP 400 (as a taken key may be): not a refusal, outcome
        # unknown, heads kept; the next run's getRecord finds the record and posts nothing
        fake = FakeXrpc()
        fake.create_error = ps.PostError('createRecord', 400, 'InvalidRequest')
        out = self.run_step(post_current=True, fake=fake)
        self.assertIn('outcome unknown', out)
        state = self.social()['posted']['bluesky']
        self.assertEqual((state['status'], state['heads']), ('failed', [ps.normalise(TODAY)]))
        uri = f'at://did:plc:test/app.bsky.feed.post/{fake.rkeys[0]}'
        fake = FakeXrpc()
        fake.stored = {ps.week_rkey(POST_ID): uri}
        self.run_step(fake=fake)
        self.assertEqual(fake.calls, ['createSession', 'listRecords', 'getRecord'])
        self.assertEqual(self.social()['posted']['bluesky'], {'id': POST_ID, 'status': 'posted', 'uri': uri})

    def test_lost_push_then_revised_wochensatz_posts_nothing(self):
        # createRecord landed, its answer and the state push got lost (no heads on the data
        # branch), then AGES revised the Wochensatz: the record key still finds the post
        fake = FakeXrpc(lose_at='createRecord')
        self.run_step(post_current=True, fake=fake)
        landed = {'uri': f'at://did:plc:test/app.bsky.feed.post/{fake.rkeys[0]}', 'value': fake.records[0]}
        (self.dir / 'social.json').unlink()
        with mock.patch.object(ps, 'week_summary', return_value=REVISED):
            fake = FakeXrpc()
            fake.list_answer = {'records': [landed]}
            self.run_step(post_current=True, fake=fake)
        self.assertEqual(fake.calls, ['createSession', 'listRecords'])
        self.assertEqual(self.social()['posted']['bluesky'], {'id': POST_ID, 'status': 'posted', 'uri': landed['uri']})

    def test_list_records_hit_skips_create(self):
        text = ps.compose_texts(TODAY, WEEKS, SENT, SARI)['text']['bluesky']
        fake = FakeXrpc(existing_text=text)
        self.run_step(post_current=True, fake=fake)
        self.assertEqual(fake.calls, ['createSession', 'listRecords'])
        self.assertEqual(self.social()['posted']['bluesky']['uri'], 'at://did:plc:test/app.bsky.feed.post/old')

    def test_list_records_failure_fails_closed(self):
        # On the first attempt too: a lost state push leaves no failed record behind
        for state in (None, {'id': POST_ID, 'status': 'failed'}):
            with self.subTest(state=state):
                (self.dir / 'social.json').unlink(missing_ok=True)
                if state:
                    self.run_step(env={})
                    self.set_posted(state)
                fake = FakeXrpc(fail_at='listRecords')
                out = self.run_step(post_current=True, fake=fake)
                self.assertEqual(fake.calls, ['createSession', 'listRecords'])
                self.assertIn('::warning title=Bluesky post failed::listRecords: HTTP 500 InternalServerError', out)
                self.assertEqual(self.social()['posted']['bluesky'], {'id': POST_ID, 'status': 'failed'})
                # The next run posts once
                fake = FakeXrpc()
                self.run_step(fake=fake)
                self.assertEqual(fake.calls, ['createSession', 'listRecords', 'getRecord', 'uploadBlob', 'createRecord'])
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


class BlueskyCarousel(FlowBase):
    """Bluesky with SOCIAL_CAROUSEL=bluesky and a listed xb set; each test retries a failed week."""

    ENV_ON = {**ENV, 'SOCIAL_CAROUSEL': 'bluesky'}
    CAROUSEL = ['createSession', 'listRecords', 'getRecord'] + ['uploadBlob'] * 4 + ['createRecord']
    SINGLE = ['createSession', 'listRecords', 'getRecord', 'uploadBlob', 'createRecord']

    def setUp(self):
        super().setUp()
        self.listed = self.list_set()
        self.run_step(env={})
        self.set_posted({'id': POST_ID, 'status': 'failed'})

    def step(self, fake, env=ENV_ON, **kw):
        return self.run_step(env=env, fake=fake, platforms=('bluesky',), **kw)

    def refused(self, step):
        return ps.PostError(step, 400, 'InvalidRequest')

    def test_four_images(self):
        fake = FakeXrpc()
        out = self.step(fake)
        self.assertEqual(fake.calls, self.CAROUSEL)
        self.assertEqual(fake.uploads, [(self.dir / f['path']).read_bytes() for f in self.listed])
        images = fake.records[0]['embed']['images']
        self.assertEqual([i['image']['ref']['$link'] for i in images], ['bafk1', 'bafk2', 'bafk3', 'bafk4'])
        self.assertEqual([i['alt'] for i in images], [f['alt'] for f in self.listed])
        self.assertEqual(images[0]['aspectRatio'], {'width': 1200, 'height': 1200})
        self.assertEqual(fake.rkeys, [ps.week_rkey(POST_ID)])
        self.assertEqual(fake.records[0]['text'], self.social()['text']['bluesky'])
        self.assertEqual(self.social()['posted']['bluesky'], {'id': POST_ID, 'status': 'posted', 'variant': 'carousel',
                                                              'uri': 'at://did:plc:test/app.bsky.feed.post/new'})
        self.assertNotIn('::warning', out)

    def test_single_image_without_switch_set_or_matching_files(self):
        def corrupt():
            (self.dir / self.listed[2]['path']).write_bytes(tiny_png(1200, 1200) + b'other')

        def same_size():
            path = self.dir / self.listed[0]['path']
            blob = path.read_bytes()
            path.write_bytes(blob[:-1] + bytes([blob[-1] ^ 1]))  # still a PNG of the listed size

        def too_large():
            blob = ps.PNG_MAGIC + b'\0' * ps.MAX_IMAGE_BYTES
            (self.dir / self.listed[1]['path']).write_bytes(blob)
            self.listed[1].update(bytes=len(blob), sha256=hashlib.sha256(blob).hexdigest())

        cases = {'switch off': (ENV, None), 'switch names instagram': ({**ENV, 'SOCIAL_CAROUSEL': 'instagram'}, None),
                 'no set listed': (self.ENV_ON, lambda: self.carousel.clear()),
                 'missing file': (self.ENV_ON, lambda: (self.dir / self.listed[3]['path']).unlink()),
                 'hash differs': (self.ENV_ON, corrupt), 'same size other bytes': (self.ENV_ON, same_size),
                 'over 1 MB': (self.ENV_ON, too_large),
                 'three listed': (self.ENV_ON, lambda: self.listed.pop())}
        for name, (env, change) in cases.items():
            with self.subTest(name):
                self.listed = self.list_set()
                self.set_posted({'id': POST_ID, 'status': 'failed'})
                if change:
                    change()
                fake = FakeXrpc()
                self.step(fake, env=env)
                self.assertEqual(fake.calls, self.SINGLE)
                self.assertEqual(fake.uploads, [(self.dir / 'og.png').read_bytes()])
                self.assertEqual(self.social()['posted']['bluesky'],
                                 {'id': POST_ID, 'status': 'posted', 'uri': 'at://did:plc:test/app.bsky.feed.post/new'})

    def test_refused_upload_posts_the_single_image_at_once(self):
        fake = FakeXrpc(script={('uploadBlob', 3): self.refused('uploadBlob')})
        out = self.step(fake)
        self.assertEqual(fake.calls, self.CAROUSEL)
        self.assertEqual(fake.uploads[-1], (self.dir / 'og.png').read_bytes())
        self.assertEqual(len(fake.records[0]['embed']['images']), 1)
        self.assertIn('Bluesky: carousel upload refused (uploadBlob: HTTP 400 InvalidRequest), single image', out)
        self.assertEqual(self.social()['posted']['bluesky']['status'], 'posted')
        self.assertNotIn('variant', self.social()['posted']['bluesky'])
        # The flag is saved before the single image is tried: a crash there keeps it
        self.set_posted({'id': POST_ID, 'status': 'failed'})
        self.step(FakeXrpc(script={('uploadBlob', 1): self.refused('uploadBlob'),
                                   ('uploadBlob', 2): RuntimeError('boom')}))
        self.assertEqual(self.social()['posted']['bluesky'], {'id': POST_ID, 'status': 'failed', 'fallback': True})
        # Saved at once: a step killed at the next call keeps it
        self.set_posted({'id': POST_ID, 'status': 'failed'})
        with self.assertRaises(KeyboardInterrupt):
            self.step(FakeXrpc(script={('uploadBlob', 1): self.refused('uploadBlob'),
                                       ('uploadBlob', 2): KeyboardInterrupt()}))
        self.assertEqual(self.social()['posted']['bluesky'], {'id': POST_ID, 'status': 'failed', 'fallback': True})
        fake = FakeXrpc()
        self.step(fake)
        self.assertEqual(fake.calls, self.SINGLE)

    def test_unknown_upload_failure_tries_the_carousel_again(self):
        for error in (ps.PostError('uploadBlob', 500, 'InternalServerError'), ps.PostError('uploadBlob', '-', 'x'),
                      ps.PostError('uploadBlob', 400, ''), ps.PostError('uploadBlob', 413, 'PayloadTooLarge')):
            with self.subTest(error=str(error)):
                self.set_posted({'id': POST_ID, 'status': 'failed'})
                fake = FakeXrpc(script={('uploadBlob', 2): error})
                out = self.step(fake)
                self.assertEqual(fake.calls[-1], 'uploadBlob')
                self.assertIn(f'::warning title=Bluesky post failed::{error}', out)
                self.assertEqual(self.social()['posted']['bluesky'], {'id': POST_ID, 'status': 'failed'})
                fake = FakeXrpc()
                self.step(fake)
                self.assertEqual(fake.calls, self.CAROUSEL)

    def test_create_record_400_is_outcome_unknown(self):
        # A taken record key may be answered with HTTP 400 and a token: no refusal, no fallback;
        # the next run's getRecord settles it, or tries the carousel again
        fake = FakeXrpc(script={('createRecord', 1): self.refused('createRecord')})
        out = self.step(fake)
        self.assertEqual(fake.calls, self.CAROUSEL)
        self.assertIn('outcome unknown', out)
        self.assertEqual(self.social()['posted']['bluesky'], ATTEMPTED)
        fake = FakeXrpc()
        fake.stored = {ps.week_rkey(POST_ID): 'at://did:plc:test/app.bsky.feed.post/landed'}
        self.step(fake)
        self.assertEqual(fake.calls, ['createSession', 'listRecords', 'getRecord'])
        self.assertEqual(self.social()['posted']['bluesky'], {'id': POST_ID, 'status': 'posted',
                                                              'uri': 'at://did:plc:test/app.bsky.feed.post/landed'})
        self.set_posted(ATTEMPTED)
        fake = FakeXrpc()
        self.step(fake)
        self.assertEqual(fake.calls, self.CAROUSEL)

    def test_unknown_create_record_failure_is_settled_by_the_backstop(self):
        fake = FakeXrpc(lose_at='createRecord')
        out = self.step(fake)
        self.assertIn('outcome unknown', out)
        self.assertEqual(self.social()['posted']['bluesky'], ATTEMPTED)
        landed = {'uri': f'at://did:plc:test/app.bsky.feed.post/{fake.rkeys[0]}', 'value': fake.records[0]}
        # Even the switch turned off and a revised Wochensatz post nothing more
        with mock.patch.object(ps, 'week_summary', return_value=REVISED):
            fake = FakeXrpc()
            fake.list_answer = {'records': [landed]}
            self.step(fake, env=ENV)
        self.assertEqual(fake.calls, ['createSession', 'listRecords'])
        self.assertEqual(self.social()['posted']['bluesky'], {'id': POST_ID, 'status': 'posted', 'uri': landed['uri']})

    def test_flag_goes_with_a_new_week(self):
        self.set_posted({'id': POST_ID.replace('W50', 'W49'), 'status': 'posted', 'fallback': True})
        fake = FakeXrpc()
        self.step(fake)
        self.assertEqual(fake.calls, self.CAROUSEL)

    def test_switch_ignores_case_and_spaces(self):
        for value, want in (('bluesky', {'bluesky'}), ('Bluesky', {'bluesky'}),
                            (' BLUESKY ,\tInstagram\n', {'bluesky', 'instagram'}), (' Story ', {'instagram_story'}),
                            ('bluesky,instagram,story', None), ('instagram_story', set()),
                            ('', set()), (' , ', set()), ('blue sky', set()), ('x,bluesky', {'bluesky'}),
                            ('stories', set()), ('off', set()), ('OFF', set()), (' None ', set()),
                            ('bluesky,off', set()),
                            ('instagram, none', set()), ('story,off', set()), ('offline,bluesky', {'bluesky'})):
            with self.subTest(value=value):
                want = set(ps.CAROUSEL_SETS) if want is None else want
                self.assertEqual(ps.carousel_switch({ps.CAROUSEL_SWITCH: value}), want)
        self.assertEqual(ps.carousel_switch({}), set())
        fake = FakeXrpc()
        self.step(fake, env={**ENV, 'SOCIAL_CAROUSEL': ' Bluesky '})
        self.assertEqual(fake.calls, self.CAROUSEL)

    def test_dry_run_names_the_variant(self):
        fake = FakeXrpc()
        out = self.step(fake, dry_run=True)
        self.assertIn('Bluesky variant: carousel', out)
        self.set_posted({'id': POST_ID, 'status': 'failed', 'fallback': True})
        out = self.step(fake, dry_run=True)
        self.assertIn('Bluesky variant: single image', out)
        self.assertEqual(fake.calls, [])


class InstagramFlow(FlowBase):
    """Instagram next to Bluesky. Each test starts with this week already
    posted to Bluesky, as on the data branch."""

    def setUp(self):
        super().setUp()
        self.run_step(env={})
        self.set_posted({'id': POST_ID, 'status': 'posted', 'uri': 'at://did:plc:test/app.bsky.feed.post/new'})

    def ig_step(self, fake, **kw):
        return self.run_step(env=ENV_IG, fake=fake, platforms=('instagram',), **kw)

    def assert_no_bluesky(self, fake):
        self.assertEqual(fake.xrpc.calls, [])
        self.assertEqual(self.social()['posted']['bluesky']['status'], 'posted')

    def test_success_posts_only_to_instagram_and_hides_token(self):
        fake = FakeGraph()
        out = self.run_step(env=ENV_IG, post_current=True, fake=fake)
        self.assert_no_bluesky(fake)
        self.assertEqual(fake.calls, IG_FLOW + STORY_FLOW)
        self.assertEqual(self.social()['posted']['instagram'], IG_POSTED)
        self.assertEqual(self.social()['posted']['instagram_story'], IG_POSTED)
        self.assertEqual(fake.containers[1]['media_type'], 'STORIES')
        body = fake.containers[0]
        self.assertEqual(body['image_url'], f'https://raw.githubusercontent.com/pasrom/wastewater/{DATA_REV}/ig.jpg')
        self.assertEqual(body['caption'], ps.compose_texts(TODAY, WEEKS, SENT, SARI)['text']['instagram'])
        self.assertIn(SENT_LONG, body['caption'])
        self.assertEqual(body['alt_text'], ps.compose_texts(TODAY, WEEKS)['alt'])
        self.assertIn('Instagram: posted https://www.instagram.com/p/new/', out)
        raw = (self.dir / 'social.json').read_text(encoding='utf-8')
        for secret in (IG_TOKEN, PASSWORD, JWT):
            self.assertNotIn(secret, out)
            self.assertNotIn(secret, raw)
        self.assertEqual(self.social()['image_instagram']['path'], 'ig.jpg')
        # A second run does nothing more and leaves the file byte for byte unchanged
        first = (self.dir / 'social.json').read_bytes()
        fake2 = FakeGraph()
        out = self.run_step(env=ENV_IG, post_current=True, fake=fake2)
        self.assertEqual((fake2.calls, fake2.xrpc.calls), ([], []))
        self.assertEqual((self.dir / 'social.json').read_bytes(), first)
        self.assertIn('unchanged', out)
        self.assertNotIn('::warning', out)

    def test_first_enable_is_baseline(self):
        fake = FakeGraph()
        self.ig_step(fake)
        self.assertEqual(fake.calls, [])
        self.assert_no_bluesky(fake)
        self.assertEqual(self.social()['posted']['instagram'], {'id': POST_ID, 'status': 'baseline'})

    def test_container_error_fails_and_retries(self):
        out = self.ig_step(FakeGraph(statuses=('IN_PROGRESS', 'ERROR')), post_current=True)
        self.assertIn('::warning title=Instagram post failed::containerStatus: HTTP - ERROR', out)
        self.assertEqual(self.social()['posted']['instagram'], {'id': POST_ID, 'status': 'failed'})
        fake = FakeGraph()
        self.ig_step(fake)
        self.assert_no_bluesky(fake)
        self.assertEqual(fake.calls, IG_FLOW)
        self.assertEqual(self.social()['posted']['instagram'], IG_POSTED)

    def test_poll_timeout_fails(self):
        fake = FakeGraph(statuses=('IN_PROGRESS',))
        self.ig_step(fake, post_current=True)
        self.assertEqual(fake.calls.count('containerStatus'), ps.IG_POLL[0])
        self.assertEqual(fake.sleeps, [ps.IG_POLL[1]] * (ps.IG_POLL[0] - 1))
        self.assertNotIn('mediaPublish', fake.calls)
        self.assertEqual(self.social()['posted']['instagram']['status'], 'failed')

    def test_publish_failure_fails(self):
        fake = FakeGraph(fail_at='mediaPublish')
        self.ig_step(fake, post_current=True)
        self.assertEqual(fake.calls[-1], 'mediaPublish')
        self.assertEqual(self.social()['posted']['instagram'], IG_ATTEMPTED)

    def test_permalink_failure_still_posted(self):
        for kind in ('fail_at', 'crash_at'):
            with self.subTest(kind=kind):
                self.set_posted({'id': POST_ID, 'status': 'baseline'}, 'instagram')
                self.ig_step(FakeGraph(**{kind: 'permalink'}), post_current=True)
                self.assertEqual(self.social()['posted']['instagram'],
                                 {'id': POST_ID, 'status': 'posted', 'media_id': 'm-new', 'uri': ''})

    def test_duplicate_caption_skips_create(self):
        cap = ps.compose_texts(TODAY, WEEKS, SENT, SARI)['text']['instagram']
        # Stored with other whitespace and decomposed umlauts: still the same post
        stored = unicodedata.normalize('NFD', cap).replace('\n\n', '\n') + ' '
        fake = FakeGraph(existing_caption=stored)
        out = self.ig_step(fake, post_current=True)
        self.assertEqual(fake.calls, ['recentMedia'])
        self.assertEqual(self.social()['posted']['instagram'],
                         {'id': POST_ID, 'status': 'posted', 'media_id': 'm-old', 'uri': 'https://www.instagram.com/p/old/'})
        self.assertIn("Instagram: existing post counted as this week's https://www.instagram.com/p/old/", out)
        self.assertNotIn('Instagram: posted', out)

    def test_duplicate_with_older_sentences_skips_create(self):
        # Posted with last week's Sentinel sentence, recorded as failed, retried after the update
        old = ps.compose_texts(TODAY, WEEKS, SENT, SARI)['text']['instagram']
        self.set_posted({'id': POST_ID, 'status': 'failed'}, 'instagram')
        self.facts['sentinel'] = {**SENT, 'week': dt.date(2026, 12, 7)}
        fake = FakeGraph(existing_caption=old)
        self.ig_step(fake)
        self.assertEqual(fake.calls, ['recentMedia'])
        self.assertEqual(self.social()['posted']['instagram']['media_id'], 'm-old')
        self.assertIn('Sentinel KW 50/2026', self.social()['text']['instagram'])
        # A changed Wochensatz is not recognised without its stored head (see test_lost_answer_*)
        self.set_posted({'id': POST_ID, 'status': 'failed'}, 'instagram')
        fake = FakeGraph(existing_caption=old.replace('niedrig', 'stabil'))
        self.ig_step(fake)
        self.assertEqual(fake.calls, IG_FLOW)

    def test_malformed_duplicate_check_fails_closed(self):
        for answer, reason in (({}, 'answer without data'), ({'data': 'x'}, 'answer without data'),
                               ({'data': [{'caption': TODAY + '\n\nx'}]}, 'media without id')):
            with self.subTest(answer=answer):
                fake = FakeGraph()
                fake.media_answer = answer
                out = self.ig_step(fake, post_current=True)
                self.assertEqual(fake.calls, ['recentMedia'])
                self.assertIn(f'::warning title=Instagram post failed::recentMedia: HTTP - {reason}', out)
                self.assertEqual(self.social()['posted']['instagram'], {'id': POST_ID, 'status': 'failed'})

    def test_lost_answer_then_revised_wochensatz_is_counted(self):
        fake = FakeGraph(lose_at='mediaPublish')
        self.ig_step(fake, post_current=True)
        self.assertEqual(self.social()['posted']['instagram'], IG_ATTEMPTED)
        landed = fake.containers[0]['caption']
        with mock.patch.object(ps, 'week_summary', return_value=REVISED):
            self.ig_step(FakeGraph(fail_at='recentMedia', existing_caption=landed))
            self.assertEqual(self.social()['posted']['instagram'], IG_ATTEMPTED)
            fake = FakeGraph(existing_caption=landed)
            self.ig_step(fake)
        self.assertEqual(fake.calls, ['recentMedia'])
        self.assertEqual(self.social()['posted']['instagram'],
                         {'id': POST_ID, 'status': 'posted', 'media_id': 'm-old', 'uri': 'https://www.instagram.com/p/old/'})

    def test_failed_duplicate_check_fails_closed(self):
        fake = FakeGraph(fail_at='recentMedia')
        out = self.ig_step(fake, post_current=True)
        self.assertNotIn('createContainer', fake.calls)
        self.assertIn('::warning title=Instagram post failed::recentMedia: HTTP 400', out)
        self.assertEqual(self.social()['posted']['instagram']['status'], 'failed')

    def test_image_url_retried_then_ok(self):
        fake = FakeGraph(served=[TINY_JPEG + b'last week', TINY_JPEG + b'last week', TINY_JPEG])
        self.ig_step(fake, post_current=True)
        self.assertEqual(fake.calls.count('imageUrl'), 3)
        self.assertEqual(fake.sleeps[:2], [ps.IG_IMAGE_TRIES[1]] * 2)
        self.assertEqual(self.social()['posted']['instagram'], IG_POSTED)

    def test_image_url_mismatch_creates_no_container(self):
        fake = FakeGraph(served=TINY_JPEG + b'last week')
        out = self.ig_step(fake, post_current=True)
        self.assertEqual(fake.calls, ['recentMedia'] + ['imageUrl'] * ps.IG_IMAGE_TRIES[0])
        self.assertIn('imageUrl: HTTP 200 content differs from ig.jpg', out)
        self.assertEqual(self.social()['posted']['instagram']['status'], 'failed')

    def test_not_a_jpeg_fails_without_post_calls(self):
        (self.dir / 'ig.jpg').write_bytes(tiny_png())
        fake = FakeGraph()
        self.ig_step(fake, post_current=True)
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.social()['posted']['instagram']['status'], 'failed')

    def test_invalid_token_has_its_own_warning(self):
        fake = FakeGraph(fail_at='recentMedia', error='OAuthException-190-460')
        out = self.ig_step(fake, post_current=True)
        self.assertIn('::warning title=Instagram token invalid or expired or revoked – generate a new one::recentMedia: '
                      'HTTP 400 OAuthException-190-460', out)
        self.assertEqual(self.social()['posted']['instagram']['status'], 'failed')
        # Code 190 only, not a code that merely contains 190
        out = self.ig_step(FakeGraph(fail_at='recentMedia', error='OAuthException-1901'))
        self.assertIn('::warning title=Instagram post failed::', out)
        # By the int code (error_class): a bare {"code": 190} counts, code 100 with subcode 190 does not
        for error, title in ((ps.PostError('recentMedia', 400, '', '', 190), 'Instagram token invalid'),
                             (ps.PostError('recentMedia', 400, 'OAuthException-100-190', '', 100, 190),
                              'Instagram post failed::')):
            with self.subTest(error=str(error)):
                fake = FakeGraph(fail_at='recentMedia', error=error)
                out = self.ig_step(fake)
                self.assertEqual(fake.calls, ['recentMedia'])
                self.assertIn(f'::warning title={title}', out)

    def test_app_block_has_its_own_warning(self):
        for step in ('recentMedia', 'createContainer', 'mediaPublish'):
            with self.subTest(step=step):
                fake = FakeGraph(fail_at=step, error='OAuthException-200-5258005')
                out = self.ig_step(fake, post_current=True)
                self.assertEqual(fake.calls[-1], step)
                self.assertIn(f'::warning title={ps.IG_BLOCKED_TITLE}::{step}: HTTP 400 OAuthException-200-5258005',
                              out)
                self.assertEqual(self.social()['posted']['instagram']['status'], 'failed')
        # Another subcode under code 200 is a plain failure
        out = self.ig_step(FakeGraph(fail_at='recentMedia', error='OAuthException-200-2207050'))
        self.assertIn('::warning title=Instagram post failed::', out)

    def test_user_id_required(self):
        for user_id in ('', '1784/../me', 'abc', '\u0661\u0667\u0668\u0664\u0661\u0664'):  # last: Arabic-Indic digits
            for platform in ('instagram', 'instagram_story'):
                with self.subTest(user_id=user_id, platform=platform):
                    fake = FakeGraph()
                    out = self.run_step(env={**ENV_IG, 'INSTAGRAM_USER_ID': user_id}, fake=fake, post_current=True,
                                        platforms=(platform,))
                    self.assertIn('::warning title=Instagram not configured::INSTAGRAM_USER_ID', out)
                    self.assertIn(f'{ps.PLATFORMS[platform]}: not configured', out)
                    self.assertEqual(fake.calls, [])
                    self.assertNotIn(platform, self.social()['posted'])
        # Without a token the missing id is no news
        self.assertNotIn('::warning', self.run_step(env=ENV, fake=FakeGraph(), platforms=('instagram',)))

    def test_missing_image_keeps_heads(self):
        # An attempt whose answer got lost, then a run without ig.jpg: heads and pending stay
        self.set_posted({**IG_ATTEMPTED, 'fallback': True}, 'instagram')
        (self.dir / 'ig.jpg').unlink()
        self.ig_step(FakeGraph())
        self.assertEqual(self.social()['posted']['instagram'], {**IG_ATTEMPTED, 'fallback': True})

    def test_pending_container_settles_the_attempt(self):
        """The container an earlier attempt was about to publish is checked before anything
        else is posted, also on a post_current dispatch: PUBLISHED counts as posted,
        EXPIRED as never published, anything else holds the post: FINISHED too, since a
        media_publish whose outcome is unknown may still complete."""
        for current in (False, True):
            for status, calls in (('PUBLISHED', []), ('EXPIRED', IG_FLOW[1:])):
                with self.subTest(status=status, current=current):
                    self.set_posted(IG_ATTEMPTED, 'instagram')
                    fake = FakeGraph(pending_status=status)
                    out = self.ig_step(fake, post_current=current)
                    self.assertEqual(fake.calls, ['recentMedia', 'pendingStatus'] + calls)
                    self.assertNotIn('::warning', out)
                    if status == 'PUBLISHED':
                        self.assertEqual(self.social()['posted']['instagram'],
                                         {'id': POST_ID, 'status': 'posted', 'container': 'c1', 'uri': ''})
                        self.assertIn("Instagram: existing post counted as this week's", out)
                    else:
                        self.assertEqual(self.social()['posted']['instagram'], IG_POSTED)
            for answer in ('FINISHED', 'IN_PROGRESS', 'ERROR', None, {}, {'status_code': ['x']}, 'IN::PRO\nGRESS'):
                with self.subTest(answer=answer, current=current):
                    self.set_posted(IG_ATTEMPTED, 'instagram')
                    fake = FakeGraph(pending_status=answer)
                    out = self.ig_step(fake, post_current=current)
                    self.assertEqual(fake.calls, ['recentMedia', 'pendingStatus'])
                    self.assertIn(f'::warning title={ps.IG_UNRESOLVED_TITLE}::pendingStatus: HTTP - ', out)
                    self.assertEqual(out.count('::'), 2)
                    self.assertEqual(self.social()['posted']['instagram'], IG_ATTEMPTED)
        # A failed check holds the post too; a token error keeps its own warning
        for error, title in (('OAuthException-2', ps.IG_UNRESOLVED_TITLE),
                             ('OAuthException-190-460', 'Instagram token invalid or expired or revoked')):
            self.set_posted(IG_ATTEMPTED, 'instagram')
            fake = FakeGraph(fail_at='pendingStatus', error=error)
            out = self.ig_step(fake)
            self.assertEqual(fake.calls, ['recentMedia', 'pendingStatus'])
            self.assertIn(f'::warning title={title}', out)
            self.assertEqual(self.social()['posted']['instagram'], IG_ATTEMPTED)
        # A stored id that could leave the URL path is never sent: the state is damaged (StateGuard)
        self.set_posted({**IG_ATTEMPTED, 'pending': '../me'}, 'instagram')
        fake = FakeGraph()
        out = self.ig_step(fake)
        self.assertEqual(fake.calls, [])
        self.assertIn(f'::warning title={ps.STATE_TITLE}::posted.instagram: pending', out)
        with self.assertRaises(ps.PostError):
            ps.pending_published(IG_TOKEN, '../me', fake)
        # The caption backstop still comes first
        self.set_posted(IG_ATTEMPTED, 'instagram')
        fake = FakeGraph(existing_caption=ps.compose_texts(TODAY, WEEKS, SENT, SARI)['text']['instagram'],
                         pending_status='IN_PROGRESS')
        self.ig_step(fake)
        self.assertEqual(fake.calls, ['recentMedia'])

    def test_write_ahead_stores_only_a_valid_container_id(self):
        """A numeric id is stored and published as its decimal string; an id state_problem would
        reject fails the post before the write-ahead, so no damaged pending is ever written."""
        pushed = []
        fake = IdSwap(FakeGraph(), 17890000000000001)
        self.ig_step(fake, post_current=True, push=lambda: pushed.append(self.social()['posted']['instagram']))
        self.assertEqual(pushed[0]['pending'], '17890000000000001')
        self.assertEqual(fake.sent, ['17890000000000001'])
        self.assertEqual(self.social()['posted']['instagram'], IG_POSTED)
        for bad in ('a/b', 'x' * 65, True, 1.5, {'id': 'c1'}):
            with self.subTest(bad=bad):
                self.set_posted({'id': POST_ID, 'status': 'failed'}, 'instagram')
                push = mock.Mock()
                fake = IdSwap(FakeGraph(), bad)
                out = self.ig_step(fake, push=push)
                push.assert_not_called()
                self.assertNotIn('mediaPublish', fake.calls)
                self.assertIn('createContainer: HTTP - container id unreadable', out)
                self.assertEqual(self.social()['posted']['instagram'], {'id': POST_ID, 'status': 'failed'})
                self.assertIsNone(ps.state_problem(self.social()))

    def test_write_ahead_pushed_before_publishing(self):
        pushed = []
        fake = FakeGraph()
        self.ig_step(fake, post_current=True, push=lambda: pushed.append((list(fake.calls),
                                                                           self.social()['posted']['instagram'])))
        self.assertEqual(pushed, [(IG_FLOW[:4], IG_ATTEMPTED)])
        self.assertEqual(self.social()['posted']['instagram'], IG_POSTED)
        # A failed push publishes nothing and drops its container: media_publish was never called
        fake = FakeGraph()
        self.set_posted({'id': POST_ID, 'status': 'failed'}, 'instagram')
        out = self.ig_step(fake, push=mock.Mock(side_effect=ps.PostError('statePush', '-', 'git push exit 128')))
        self.assertEqual(fake.calls, IG_FLOW[:4])
        self.assertIn('::warning title=Instagram post failed::statePush: HTTP - git push exit 128', out)
        self.assertNotIn('outcome unknown', out)
        self.assertEqual(self.social()['posted']['instagram'], ATTEMPTED)
        fake = FakeGraph()
        self.ig_step(fake)
        self.assertEqual(fake.calls, IG_FLOW)
        self.assertEqual(self.social()['posted']['instagram'], IG_POSTED)
        # Bluesky and the story never push
        self.set_posted({'id': POST_ID, 'status': 'failed'})
        push = mock.Mock()
        self.run_step(env=ENV_IG, fake=FakeGraph(), platforms=('bluesky', 'instagram_story'), push=push,
                      post_current=True)
        push.assert_not_called()
        self.assertEqual(self.social()['posted']['bluesky']['status'], 'posted')

    def test_lost_push_then_revised_wochensatz_posts_nothing(self):
        """mediaPublish went through, its answer and the later state push got lost; only the
        pushed write-ahead is on the data branch. AGES revises the Wochensatz, and the media
        edge does not list the post (as may be for a carousel): the container settles it."""
        fake = FakeGraph(lose_at='mediaPublish')
        self.ig_step(fake, post_current=True, push=lambda: None)
        self.assertEqual(self.social()['posted']['instagram'], IG_ATTEMPTED)
        with mock.patch.object(ps, 'week_summary', return_value=REVISED):
            fake = FakeGraph(pending_status='PUBLISHED')
            self.ig_step(fake)
        self.assertEqual(fake.calls, ['recentMedia', 'pendingStatus'])
        self.assertEqual(self.social()['posted']['instagram']['status'], 'posted')

    def test_uncertain_publish_stays_open_until_published_or_expired(self):
        """mediaPublish timed out: the container answers FINISHED, but the publish may still
        complete at Meta, so the post waits (also on post_current) until PUBLISHED or EXPIRED."""
        self.ig_step(FakeGraph(lose_at='mediaPublish'), post_current=True)
        self.assertEqual(self.social()['posted']['instagram'], IG_ATTEMPTED)
        for current in (False, True):
            fake = FakeGraph(pending_status='FINISHED')
            out = self.ig_step(fake, post_current=current)
            self.assertEqual(fake.calls, ['recentMedia', 'pendingStatus'])
            self.assertIn(f'::warning title={ps.IG_UNRESOLVED_TITLE}::pendingStatus: HTTP - FINISHED', out)
            self.assertEqual(self.social()['posted']['instagram'], IG_ATTEMPTED)
        fake = FakeGraph(pending_status='EXPIRED')
        self.ig_step(fake)
        self.assertEqual(fake.calls, ['recentMedia', 'pendingStatus'] + IG_FLOW[1:])
        self.assertEqual(self.social()['posted']['instagram'], IG_POSTED)

    def test_expired_container_is_dropped_at_once(self):
        # Settled EXPIRED, then a later step fails: the old container is not checked again
        self.set_posted(IG_ATTEMPTED, 'instagram')
        self.ig_step(FakeGraph(pending_status='EXPIRED', fail_at='createContainer'))
        self.assertEqual(self.social()['posted']['instagram'], ATTEMPTED)
        fake = FakeGraph(fail_at='pendingStatus')
        self.ig_step(fake)
        self.assertEqual(fake.calls, IG_FLOW)
        self.assertEqual(self.social()['posted']['instagram'], IG_POSTED)

    def test_refused_publish_drops_its_container(self):
        # A listed refusal at mediaPublish published nothing: no container to wait for
        self.ig_step(FakeGraph(fail_at='mediaPublish', error='OAuthException-36003-2207009'), post_current=True)
        self.assertEqual(self.social()['posted']['instagram'], ATTEMPTED)
        fake = FakeGraph()
        self.ig_step(fake)
        self.assertEqual(fake.calls, IG_FLOW)
        # An unlisted error at mediaPublish keeps it
        self.set_posted({'id': POST_ID, 'status': 'failed'}, 'instagram')
        self.ig_step(FakeGraph(fail_at='mediaPublish', error='OAuthException-9007-2207027'))
        self.assertEqual(self.social()['posted']['instagram'], IG_ATTEMPTED)

    def test_no_post_without_push_state(self):
        """A real run without --push-state never publishes the feed post: its write-ahead
        would not be on the data branch. The state stays as it was; Bluesky and the story post."""
        self.set_posted({'id': POST_ID, 'status': 'failed'})
        fake = FakeGraph()
        out = self.run_step(env=ENV_IG, fake=fake, post_current=True, push=None)
        self.assertEqual(fake.calls, STORY_FLOW)
        self.assertEqual(fake.xrpc.calls[-1], 'createRecord')
        self.assertIn('::warning title=Instagram not posted::no --push-state', out)
        self.assertNotIn('instagram', self.social()['posted'])
        self.assertEqual(self.social()['posted']['instagram_story'], IG_POSTED)
        # A dry run needs none
        out = self.run_step(env=ENV_IG, fake=FakeGraph(), post_current=True, push=None, dry_run=True)
        self.assertIn('Instagram: post', out)

    def test_carried_keys(self):
        # Kept through a second failure, skipped-old and a missing image; gone with posted
        # and with a new post id
        state = {**IG_ATTEMPTED, 'fallback': True}
        self.set_posted(state, 'instagram')
        self.ig_step(FakeGraph(fail_at='pendingStatus'))
        self.assertEqual(self.social()['posted']['instagram'], state)
        self.ig_step(FakeGraph(), now=NOW + dt.timedelta(hours=73))
        self.assertEqual(self.social()['posted']['instagram'], {**state, 'status': 'skipped-old'})
        self.assertEqual(ps.carried(state, POST_ID.replace('W50', 'W51')), {})
        self.assertEqual(ps.failed_state(state, POST_ID.replace('W50', 'W51'), 'h'),
                         {'id': POST_ID.replace('W50', 'W51'), 'status': 'failed', 'heads': ['h']})
        self.assertEqual(ps.failed_state(state, POST_ID, pending=None, fallback=None), ATTEMPTED)
        self.assertEqual(ps.failed_state(state, POST_ID, TODAY, pending='c2'), {**state, 'pending': 'c2'})
        self.set_posted(IG_ATTEMPTED, 'instagram')
        self.ig_step(FakeGraph(pending_status='EXPIRED'))
        self.assertEqual(self.social()['posted']['instagram'], IG_POSTED)

    def test_missing_image_leaves_bluesky_alone(self):
        (self.dir / 'ig.jpg').unlink()
        (self.dir / 'social.json').unlink()
        fake = FakeGraph()
        out = self.run_step(env=ENV_IG, post_current=True, fake=fake)
        self.assertEqual(fake.calls, STORY_FLOW)  # the story has its own image
        self.assertEqual(fake.xrpc.calls[-1], 'createRecord')
        s = self.social()
        self.assertEqual(s['posted']['bluesky']['status'], 'posted')
        self.assertEqual(s['posted']['instagram'], {'id': POST_ID, 'status': 'failed'})
        self.assertEqual(s['posted']['instagram_story'], IG_POSTED)
        self.assertNotIn('image_instagram', s)
        self.assertEqual(s['image_instagram_story']['path'], 'ig_story.jpg')
        self.assertIn('::warning title=Instagram post failed::ig.jpg missing', out)
        # Once the image is there, the week is still posted
        (self.dir / 'ig.jpg').write_bytes(TINY_JPEG)
        self.ig_step(FakeGraph())
        self.assertEqual(self.social()['posted']['instagram'], IG_POSTED)

    def test_instagram_crash_keeps_bluesky_result(self):
        (self.dir / 'social.json').unlink()
        fake = FakeGraph(crash_at='createContainer')
        out = self.run_step(env=ENV_IG, post_current=True, fake=fake)
        self.assertIn('::warning title=Instagram post failed::RuntimeError', out)
        s = self.social()
        self.assertEqual(s['posted']['bluesky']['status'], 'posted')
        self.assertEqual(s['posted']['instagram'], {'id': POST_ID, 'status': 'failed'})

    def test_killed_instagram_step_keeps_bluesky_state(self):
        (self.dir / 'social.json').unlink()
        bsky = FakeXrpc()
        self.run_step(env=ENV_IG, post_current=True, fake=FakeGraph(xrpc=bsky), platforms=('bluesky',))
        self.assertEqual(bsky.calls[-1], 'createRecord')
        pushed = self.social()['posted']
        # Killed before mediaPublish: no Instagram state; at it: the write-ahead state
        for step, state in (('containerStatus', {}), ('mediaPublish', {'instagram': IG_ATTEMPTED})):
            with self.subTest(step=step), self.assertRaises(KeyboardInterrupt):
                self.ig_step(FakeGraph(kill_at=step), post_current=True)
            s = self.social()
            self.assertEqual(s['posted'], {**pushed, **state})
            self.assertEqual(set(s['text']), {'bluesky', 'x', 'instagram'})
        self.assertFalse((self.dir / 'social.json.tmp').exists())

    def test_each_platform_leaves_the_other_alone(self):
        before = self.social()['posted']['bluesky']
        fake = FakeGraph()
        self.ig_step(fake, post_current=True)
        self.assertEqual(fake.xrpc.calls, [])
        self.assertEqual(self.social()['posted']['bluesky'], before)
        ig_state = {'instagram': self.social()['posted']['instagram']}
        self.set_posted({'id': POST_ID, 'status': 'failed'})
        fake = FakeGraph()
        self.run_step(env=ENV_IG, fake=fake, platforms=('bluesky',))
        self.assertEqual(fake.calls, [])
        self.assertEqual(fake.xrpc.calls[-1], 'createRecord')
        self.assertEqual({k: self.social()['posted'][k] for k in ig_state}, ig_state)

    def test_state_saved_before_printing(self):
        # A step killed while printing (or with an unwritable summary) keeps its state
        with mock.patch.object(ps, 'summary_line', side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.ig_step(FakeGraph(), post_current=True)
        self.assertEqual(self.social()['posted']['instagram'], IG_POSTED)

    def test_unwritable_summary_is_ignored(self):
        with mock.patch.dict('os.environ', {'GITHUB_STEP_SUMMARY': str(self.dir)}):
            ps.summary_line('x')  # a directory: OSError, swallowed

    def test_dry_run_calls_nothing(self):
        fake = FakeGraph()
        before = (self.dir / 'social.json').read_bytes()
        out = self.run_step(env=ENV_IG, post_current=True, fake=fake, dry_run=True)
        self.assertEqual((fake.calls, fake.xrpc.calls), ([], []))
        self.assertEqual((self.dir / 'social.json').read_bytes(), before)
        self.assertIn('Bluesky:  done', out)
        self.assertIn('Instagram: post', out)
        self.assertIn('Instagram story: post', out)
        self.assertIn(f'Instagram image URL: https://raw.githubusercontent.com/pasrom/wastewater/{DATA_REV}/ig.jpg',
                      out)
        self.assertIn('Instagram story image URL: '
                      f'https://raw.githubusercontent.com/pasrom/wastewater/{DATA_REV}/ig_story.jpg', out)
        self.assertNotIn(IG_TOKEN, out)
        out = self.run_step(env=ENV_IG, fake=fake, dry_run=True, platforms=('bluesky',))
        self.assertNotIn('Instagram', out.split('---- text')[0])


class StateGuard(FlowBase):
    """A week posted once stays posted (history), the Abwasser week never goes
    back on a platform, and a damaged social.json posts nothing."""

    W51 = POST_ID.replace('W50', 'W51')
    ENTRY_51 = 'tag:virenradar.at,2026:stand/Abwasser-2026-W51/SARI-2026-W50/Sentinel-2026-W50'
    ENTRY_50B = 'tag:virenradar.at,2026:stand/Abwasser-2026-W50/SARI-2026-W51/Sentinel-2026-W51'
    WEEKS_51 = {**WEEKS, 'Abwasser': dt.date(2026, 12, 14)}

    def write_social(self, content):
        raw = content if isinstance(content, str) else json.dumps(content)
        (self.dir / 'social.json').write_text(raw, encoding='utf-8')
        return (self.dir / 'social.json').read_bytes()

    def test_returning_week_posts_once(self):
        """W50 posted (today's state shape, no history), W51 posted, then AGES withdraws W51:
        W50 comes back with a fresh feed entry and a revised Wochensatz. No platform posts it
        again, also on a post_current dispatch, whatever the caption backstop finds."""
        self.run_step(env={})
        self.write_social({**self.social(), 'posted': LIVE_SOCIAL_ALL['posted']})
        self.write_feed([{'id': self.ENTRY_51, 'title': 't', 'updated': '2026-12-18T12:00:00Z', 'summary': 's'},
                         {'id': ENTRY_ID, 'title': 't', 'updated': UPDATED, 'summary': 's'}])
        self.weeks = self.WEEKS_51
        fake = FakeGraph()
        self.run_step(env=ENV_IG, fake=fake, now=dt.datetime(2026, 12, 18, 13, tzinfo=dt.timezone.utc))
        self.assertEqual(fake.calls, IG_FLOW + STORY_FLOW)
        self.assertEqual(fake.xrpc.calls[-1], 'createRecord')
        for platform in ps.PLATFORMS:
            state = self.social()['posted'][platform]
            self.assertEqual((state['id'], state['status'], state['history']), (self.W51, 'posted', [POST_ID]))
        before = self.social()['posted']
        self.write_feed([{'id': self.ENTRY_50B, 'title': 't', 'updated': '2026-12-19T12:00:00Z', 'summary': 's'},
                         {'id': self.ENTRY_51, 'title': 't', 'updated': '2026-12-18T12:00:00Z', 'summary': 's'},
                         {'id': ENTRY_ID, 'title': 't', 'updated': UPDATED, 'summary': 's'}])
        self.weeks = WEEKS
        for current in (False, True):
            with self.subTest(current=current), mock.patch.object(ps, 'week_summary', return_value=REVISED):
                fake = FakeGraph()
                out = self.run_step(env=ENV_IG, fake=fake, post_current=current,
                                    now=dt.datetime(2026, 12, 19, 13, tzinfo=dt.timezone.utc))
                self.assertEqual((fake.calls, fake.xrpc.calls), ([], []))
                self.assertEqual(self.social()['posted'], before)
                self.assertEqual(self.social()['post_id'], POST_ID)
                self.assertEqual(out.count('entry already handled'), 3)

    def test_week_going_back_never_posts(self):
        """A post id older than the newest the platform has handled is refused with a warning,
        also on post_current and when the newer week only failed."""
        self.run_step(env={})
        for state in ({'id': self.W51, 'status': 'posted', 'uri': 'u'}, {'id': self.W51, 'status': 'failed'},
                      {'id': self.W51, 'status': 'failed', 'history': [POST_ID.replace('W50', 'W49')]}):
            for current in (False, True):
                with self.subTest(state=state, current=current):
                    self.write_social({**self.social(), 'posted': {p: state for p in ps.PLATFORMS}})
                    fake = FakeGraph()
                    out = self.run_step(env=ENV_IG, fake=fake, post_current=current)
                    self.assertEqual((fake.calls, fake.xrpc.calls), ([], []))
                    self.assertEqual(self.social()['posted'], {p: state for p in ps.PLATFORMS})
                    self.assertIn('::warning title=Bluesky not posted – Abwasser week went back::2026-W50 is older '
                                  'than 2026-W51 already handled here; nothing posted', out)
                    self.assertEqual(out.count('Abwasser week went back::'), 3)

    def test_week_far_ahead_is_refused(self):
        """A post id whose week starts more than 14 days after the run would, once recorded,
        block every later week: nothing is written or posted."""
        self.run_step(env={})
        before = self.write_social({**self.social(), 'posted': LIVE_SOCIAL_ALL['posted']})
        for week in ('2099-W10', '2026-W53'):
            with self.subTest(week=week):
                self.write_feed([{'id': f'tag:virenradar.at,2026:stand/Abwasser-{week}/SARI-2026-W49', 'title': 't',
                                  'updated': UPDATED, 'summary': 's'}])
                fake = FakeGraph()
                out = self.run_step(env=ENV_IG, fake=fake, post_current=True)
                self.assertEqual((fake.calls, fake.xrpc.calls), ([], []))
                self.assertEqual((self.dir / 'social.json').read_bytes(), before)
                self.assertIn(f'::warning title={ps.FUTURE_WEEK_TITLE}::{week} starts more than 14 days after '
                              '2026-12-11; nothing written or posted', out)
        self.assertNotIn(',', ps.FUTURE_WEEK_TITLE)
        self.assertEqual(ps.week_monday(POST_ID.replace('W50', 'W52')), dt.date(2026, 12, 21))

    def test_pending_of_another_week_is_settled_first(self):
        """A pending container is checked whatever post id its state names: PUBLISHED records
        that week as posted, EXPIRED drops it, anything else holds this week's post."""
        self.run_step(env={})
        w49 = POST_ID.replace('W50', 'W49')
        for status, calls, want in (
                ('PUBLISHED', ['pendingStatus'] + IG_FLOW, {**IG_POSTED, 'history': [w49]}),
                ('EXPIRED', ['pendingStatus'] + IG_FLOW, IG_POSTED),
                ('FINISHED', ['pendingStatus'], {**IG_ATTEMPTED, 'id': w49})):
            with self.subTest(status=status):
                self.set_posted({**IG_ATTEMPTED, 'id': w49}, 'instagram')
                fake = FakeGraph(pending_status=status)
                out = self.run_step(env=ENV_IG, fake=fake, platforms=('instagram',))
                self.assertEqual(fake.calls, calls)
                self.assertEqual(self.social()['posted']['instagram'], want)
                if status == 'FINISHED':
                    self.assertIn(f'::warning title={ps.IG_UNRESOLVED_TITLE}::pendingStatus: HTTP - FINISHED (2026-W49)',
                                  out)

    def test_history_is_capped_and_carried(self):
        ids = [POST_ID.replace('W50', f'W{w}') for w in range(30, 50)]
        state = {'id': ids[-1], 'status': 'posted', 'history': ids[:-1]}
        self.assertEqual(ps.posted_ids(state), ids[-ps.HISTORY:])
        self.assertEqual(ps.failed_state(state, POST_ID)['history'], ids[-ps.HISTORY:])
        self.assertEqual(ps.posted_ids({'id': POST_ID, 'status': 'failed', 'history': ids[:2]}), ids[:2])
        self.assertEqual(ps.posted_ids(LIVE_SOCIAL['posted']['bluesky']), [POST_ID])
        self.assertEqual(ps.posted_ids(None), [])

    def test_damaged_state_posts_nothing(self):
        """An unreadable or malformed social.json never reads as empty: every platform
        stays untouched and the file unchanged, also on post_current and in a dry run."""
        self.run_step(env={})
        good = self.social()
        ok = {'id': POST_ID, 'status': 'failed'}
        damaged = ['{', '', '[]', {**good, 'posted': []}, {**good, 'posted': None},
                   {**good, 'posted': {'bluesky': 'posted'}}, {**good, 'posted': {'bluesky': {'id': POST_ID}}},
                   {**good, 'posted': {'bluesky': {'id': 5, 'status': 'posted'}}},
                   {**good, 'posted': {'bluesky': {**ok, 'status': 'done'}}},
                   {**good, 'posted': {'bluesky': {**ok, 'heads': TODAY}}},
                   {**good, 'posted': {'bluesky': {**ok, 'history': [1]}}},
                   {**good, 'posted': {'bluesky': {**ok, 'fallback': 'yes'}}}]
        damaged += [{**good, 'posted': {'instagram': {**ok, 'pending': v}}} for v in ('', None, 5, '../me', ['c1'])]
        # Only canonical post ids, current and in history: an empty id must not skip the pending check
        damaged += [{**good, 'posted': {'instagram': {**IG_ATTEMPTED, 'id': v}}}
                    for v in ('', 'x', POST_ID + ' ', POST_ID.replace('W50', 'W54'), POST_ID.replace('W50', 'W5'),
                              POST_ID.replace('2026:post', '2025:post'))]
        damaged += [{**good, 'posted': {'bluesky': {**ok, 'history': [v]}}}
                    for v in ('', 'A', POST_ID.replace('W50', 'W00'))]
        for content in damaged:
            for current, dry in ((False, False), (True, False), (True, True)):
                with self.subTest(content=content, current=current, dry=dry):
                    before = self.write_social(content)
                    fake = FakeGraph()
                    out = self.run_step(env=ENV_IG, fake=fake, post_current=current, dry_run=dry)
                    self.assertEqual((fake.calls, fake.xrpc.calls), ([], []))
                    self.assertEqual((self.dir / 'social.json').read_bytes(), before)
                    self.assertIn(f'::warning title={ps.STATE_TITLE}::', out)
                    self.assertIn('nothing written or posted', out)
        self.assertNotIn(',', ps.STATE_TITLE)
        # A missing file is the first run: every platform baselines
        (self.dir / 'social.json').unlink()
        fake = FakeGraph()
        self.run_step(env=ENV_IG, fake=fake)
        self.assertEqual((fake.calls, fake.xrpc.calls), ([], []))
        self.assertEqual({p: s['status'] for p, s in self.social()['posted'].items()},
                         dict.fromkeys(ps.PLATFORMS, 'baseline'))


class PushState(unittest.TestCase):
    """push_state: git add, commit only social.json when it changed, push; within the time
    limit, git's output never shown, the token only in the push URL."""

    ENV = {'GITHUB_TOKEN': 'ghs_secret-token', 'GITHUB_REPOSITORY': 'owner/repo'}

    def push(self, codes=None, env=ENV, side_effect=None, clock=None):
        calls = []

        def run(argv, capture_output, timeout, env):
            assert capture_output and 0 < timeout <= ps.STATE_PUSH_TIMEOUT and env['GIT_TERMINAL_PROMPT'] == '0'
            calls.append(argv[7:])
            if side_effect and argv[7] == side_effect[0]:
                raise side_effect[1]
            return mock.Mock(returncode=(codes or {}).get(argv[7], 0), stdout=b'ghs_secret-token', stderr=b'x')
        ps.push_state('/data', env, run, clock or iter(range(0, 1000, 5)).__next__)
        return calls

    def test_commands(self):
        calls = self.push(codes={'diff': 1})
        self.assertEqual(calls, [['add', 'social.json'], ['diff', '--staged', '--quiet', '--', 'social.json'],
                                 ['commit', '--quiet', '-m', 'chore: record Instagram attempt', '--', 'social.json'],
                                 ['push', '--quiet', 'https://x-access-token:ghs_secret-token@github.com/owner/repo.git',
                                  'HEAD:data']])
        # Nothing changed: no commit, still a push
        self.assertEqual([c[0] for c in self.push(codes={'diff': 0})], ['add', 'diff', 'push'])

    def test_real_git_detached_checkout(self):
        # A detached data checkout: the new commit still reaches the remote's data branch
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            env = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_COUNT': '1',
                   'GIT_CONFIG_KEY_0': f'url.{(tmp / "remote.git").as_uri()}.insteadOf',
                   'GIT_CONFIG_VALUE_0': 'https://x-access-token:ghs_secret-token@github.com/owner/repo.git'}

            def git(*args, cwd=tmp):
                return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *args], cwd=cwd,
                                      check=True, capture_output=True, text=True,
                                      env={**os.environ, **env}).stdout.strip()
            git('init', '--quiet', '--bare', 'remote.git')
            git('init', '--quiet', '-b', 'data', 'data')
            data = tmp / 'data'
            (data / 'social.json').write_text('{}\n', encoding='utf-8')
            git('add', 'social.json', cwd=data)
            git('commit', '--quiet', '-m', 'first', cwd=data)
            git('push', '--quiet', str(tmp / 'remote.git'), 'data', cwd=data)
            git('checkout', '--quiet', '--detach', cwd=data)
            (data / 'social.json').write_text('{"posted": {}}\n', encoding='utf-8')
            with mock.patch.dict('os.environ', env):
                ps.push_state(data, self.ENV)
            self.assertEqual(git('rev-parse', 'data', cwd=tmp / 'remote.git'), git('rev-parse', 'HEAD', cwd=data))
            self.assertEqual(git('show', 'data:social.json', cwd=tmp / 'remote.git'), '{"posted": {}}')

    def test_failures(self):
        cases = {'no token': (dict(env={}), 'statePush: HTTP - no GITHUB_TOKEN'),
                 'push refused': (dict(codes={'diff': 1, 'push': 128}), 'statePush: HTTP - git push exit 128'),
                 'diff broken': (dict(codes={'diff': 2}), 'statePush: HTTP - git diff exit 2'),
                 'timeout': (dict(codes={'diff': 1}, side_effect=('push', ps.subprocess.TimeoutExpired(
                     ['git', 'push', 'https://x-access-token:ghs_secret-token@x'], 5))),
                             'statePush: HTTP - git push TimeoutExpired'),
                 'no git': (dict(side_effect=('add', FileNotFoundError('git'))),
                            'statePush: HTTP - git add FileNotFoundError'),
                 'deadline': (dict(clock=iter([0, 30, 61]).__next__), 'statePush: HTTP - deadline')}
        for name, (kw, want) in cases.items():
            with self.subTest(name), self.assertRaises(ps.PostError) as cm:
                self.push(**kw)
            self.assertEqual(str(cm.exception), want)
            self.assertIsNone(cm.exception.__cause__)

    def test_cli_flag(self):
        with mock.patch.object(ps, 'run', return_value=0) as run, mock.patch.object(ps, 'push_state') as push:
            ps.main(['--data-dir', 'd', '--platform', 'instagram', '--push-state'])
            run.call_args.kwargs['push']()
            push.assert_called_once()
            ps.main(['--data-dir', 'd', '--platform', 'instagram'])
            self.assertIsNone(run.call_args.kwargs['push'])
            ps.main(['--data-dir', 'd', '--push-state', '--dry-run'])
            self.assertIsNone(run.call_args.kwargs['push'])


class Slow:
    """A FakeGraph whose calls each take `cost` seconds of a fake clock; pauses advance it too."""

    def __init__(self, fake, cost):
        self.fake, self.cost, self.now = fake, cost, 0.0
        self.xrpc, self.calls = fake.xrpc, fake.calls

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def __call__(self, *a, **kw):
        self.now += self.cost
        return self.fake(*a, **kw)


class InstagramCarousel(FlowBase):
    """The feed post with SOCIAL_CAROUSEL=instagram and a listed ig set; each test retries a failed week."""

    ENV_ON = {**ENV_IG, 'SOCIAL_CAROUSEL': 'instagram'}
    BUILD = ['imageUrl'] * 4 + ['createContainer'] * 4 + ['containerStatus'] * 4 + ['createContainer', 'containerStatus']
    CAROUSEL = ['recentMedia'] + BUILD + ['mediaPublish', 'permalink']
    TOO_LARGE = ps.PostError('createContainer', 400, 'OAuthException-36000-2207004', '', 36000, 2207004)

    def setUp(self):
        super().setUp()
        self.listed = self.list_set('images_instagram')
        self.run_step(env={})
        self.set_posted({'id': POST_ID, 'status': 'failed'}, 'instagram')

    def fake(self, **kw):
        return FakeGraph(files={f['path']: (self.dir / f['path']).read_bytes() for f in self.listed}, **kw)

    def step(self, fake, env=ENV_ON, **kw):
        return self.run_step(env=env, fake=fake, platforms=('instagram',), **kw)

    def state(self):
        return self.social()['posted']['instagram']

    def test_carousel(self):
        pushed = []
        fake = self.fake()
        out = self.step(fake, push=lambda: pushed.append((list(fake.calls), self.state())))
        self.assertEqual(fake.calls, self.CAROUSEL)
        children, parent = fake.containers[:4], fake.containers[4]
        self.assertEqual([c['image_url'] for c in children],
                         [ps.IG_IMAGE_URL.format(repo=ps.DEFAULT_REPO, rev=DATA_REV, file=f['path']) for f in self.listed])
        self.assertEqual([c['alt_text'] for c in children], [f['alt'] for f in self.listed])
        self.assertEqual(parent, {'media_type': 'CAROUSEL', 'children': ['k1', 'k2', 'k3', 'k4'],
                                  'caption': self.social()['text']['instagram']})
        # The write-ahead names the parent and reaches the branch before media_publish
        self.assertEqual(pushed, [(self.CAROUSEL[:-2], IG_ATTEMPTED)])
        self.assertEqual(self.state(), {**IG_POSTED, 'variant': 'carousel'})
        self.assertTrue(all(0 < t <= ps.TIMEOUT for t in fake.timeouts[1:15]))
        self.assertIn('Instagram: posted https://www.instagram.com/p/new/', out)
        self.assertNotIn('::warning', out)

    def test_single_image_without_switch_set_or_matching_files(self):
        def corrupt():
            (self.dir / self.listed[2]['path']).write_bytes(TINY_JPEG + b'other')

        cases = {'switch off': (ENV_IG, None), 'switch names bluesky': ({**ENV_IG, 'SOCIAL_CAROUSEL': 'bluesky'}, None),
                 'manual run off': ({**ENV_IG, 'SOCIAL_CAROUSEL': 'off'}, None),
                 'no set listed': (self.ENV_ON, lambda: self.carousel.clear()),
                 'missing file': (self.ENV_ON, lambda: (self.dir / self.listed[3]['path']).unlink()),
                 'hash differs': (self.ENV_ON, corrupt),
                 'flagged': (self.ENV_ON, lambda: self.set_posted({'id': POST_ID, 'status': 'failed', 'fallback': True},
                                                                   'instagram'))}
        for name, (env, change) in cases.items():
            with self.subTest(name):
                self.listed = self.list_set('images_instagram')
                self.set_posted({'id': POST_ID, 'status': 'failed'}, 'instagram')
                if change:
                    change()
                fake = self.fake() if name != 'missing file' else FakeGraph()
                self.step(fake, env=env)
                self.assertEqual(fake.calls, IG_FLOW)
                self.assertEqual(self.state(), IG_POSTED)

    def test_manual_off_keeps_every_guard(self):
        """A manual run's `carousel: off` (SOCIAL_CAROUSEL=off) is the escape from a carousel that
        keeps failing `unknown`: the week's failed or flagged state takes the single image, while a
        pending container that may have published still holds the post, as without the switch."""
        env = {**ENV_IG, 'SOCIAL_CAROUSEL': 'off'}
        for state in ({'id': POST_ID, 'status': 'failed'}, {'id': POST_ID, 'status': 'failed', 'fallback': True}):
            with self.subTest(state=state):
                self.set_posted(state, 'instagram')
                fake = self.fake()
                self.step(fake, env=env)
                self.assertEqual(fake.calls, IG_FLOW)
                self.assertEqual(self.state(), IG_POSTED)
        self.set_posted(IG_ATTEMPTED, 'instagram')
        fake = self.fake(pending_status='FINISHED')
        out = self.step(fake, env=env)
        self.assertEqual(fake.calls, ['recentMedia', 'pendingStatus'])
        self.assertEqual(self.state(), IG_ATTEMPTED)
        self.assertIn(f'::warning title={ps.IG_UNRESOLVED_TITLE}::', out)

    def test_url_check_failure_posts_the_single_image_at_once(self):
        fake = self.fake()
        fake.files[self.listed[1]['path']] = TINY_JPEG + b'last week'
        out = self.step(fake)
        self.assertEqual(fake.calls, ['recentMedia'] + ['imageUrl'] * (1 + ps.IG_IMAGE_TRIES[0]) + IG_FLOW[1:])
        self.assertIn('Instagram: carousel URL check failed (imageUrl: HTTP 200 content differs from '
                      'carousel/ig-2.jpg), single image', out)
        self.assertEqual(self.state(), IG_POSTED)
        # No flag: when the single image then fails too, the next run tries the carousel again
        self.set_posted({'id': POST_ID, 'status': 'failed'}, 'instagram')
        fake = self.fake(script={('createContainer', 1): ps.PostError('createContainer', 503, 'x')})
        fake.files[self.listed[1]['path']] = TINY_JPEG + b'last week'
        self.step(fake)
        self.assertEqual(self.state(), {'id': POST_ID, 'status': 'failed'})
        fake = self.fake()
        self.step(fake)
        self.assertEqual(fake.calls, self.CAROUSEL)

    def test_refused_container_posts_the_single_image_at_once(self):
        for n, error in ((2, self.TOO_LARGE),
                         (5, ps.PostError('createContainer', 400, 'x', '', 36003, 2207009))):
            with self.subTest(n=n):
                self.set_posted({'id': POST_ID, 'status': 'failed'}, 'instagram')
                fake = self.fake(script={('createContainer', n): error})
                out = self.step(fake)
                build = self.BUILD[:4 + n] if n < 5 else self.BUILD[:-1]
                self.assertEqual(fake.calls, ['recentMedia'] + build + IG_FLOW[1:])
                self.assertIn(f'Instagram: carousel refused ({error}), single image', out)
                self.assertEqual(self.state(), IG_POSTED)
        # The flag is saved before the single image is tried: a crash there keeps it
        self.set_posted({'id': POST_ID, 'status': 'failed'}, 'instagram')
        fake = self.fake(script={('createContainer', 1): self.TOO_LARGE, ('createContainer', 2): RuntimeError('boom')})
        self.step(fake)
        self.assertEqual(self.state(), {'id': POST_ID, 'status': 'failed', 'fallback': True})
        # Saved at once: a step killed right after the refusal (the single image's URL check) keeps it
        self.set_posted({'id': POST_ID, 'status': 'failed'}, 'instagram')
        fake = self.fake(script={('createContainer', 1): self.TOO_LARGE, ('imageUrl', 5): KeyboardInterrupt()})
        with self.assertRaises(KeyboardInterrupt):
            self.step(fake)
        self.assertEqual(self.state(), {'id': POST_ID, 'status': 'failed', 'fallback': True})
        fake = self.fake()
        self.step(fake)
        self.assertEqual(fake.calls, IG_FLOW)

    def test_unknown_failure_tries_the_carousel_again(self):
        def graph(code, subcode=None, status=400, transient=False):
            return ps.PostError('createContainer', status, 'x', '', code, subcode, transient)
        cases = {'5xx': {('createContainer', 3): graph(None, status=500)},
                 'temporary -1/2207001': {('createContainer', 1): graph(-1, 2207001)},
                 'temporary 9007/2207027': {('createContainer', 5): graph(9007, 2207027)},
                 'listed but transient': {('createContainer', 1): graph(36000, 2207004, transient=True)},
                 'string code': {('createContainer', 1): graph(None)},
                 'no answer': {('containerStatus', 2): ps.PostError('containerStatus', '-', 'TimeoutError')}}
        for name, script in cases.items():
            with self.subTest(name):
                self.set_posted({'id': POST_ID, 'status': 'failed'}, 'instagram')
                fake = self.fake(script=script)
                out = self.step(fake)
                self.assertNotIn('mediaPublish', fake.calls)
                self.assertNotIn('single image', out)
                self.assertIn('::warning title=Instagram post failed::', out)
                self.assertEqual(self.state(), {'id': POST_ID, 'status': 'failed'})
                fake = self.fake()
                self.step(fake)
                self.assertEqual(fake.calls, self.CAROUSEL)
        # A container that errors is not known to be a refusal either
        self.set_posted({'id': POST_ID, 'status': 'failed'}, 'instagram')
        fake = self.fake(statuses=('FINISHED', 'ERROR'))
        self.step(fake)
        self.assertEqual(fake.calls[-1], 'containerStatus')
        self.assertEqual(self.state(), {'id': POST_ID, 'status': 'failed'})

    def test_token_and_app_block_stop_at_once(self):
        for error, title in (('OAuthException-200-5258005', ps.IG_BLOCKED_TITLE),
                             ('OAuthException-190-460', 'Instagram token invalid or expired or revoked')):
            for step in ('createContainer', 'containerStatus', 'mediaPublish'):
                with self.subTest(error=error, step=step):
                    self.set_posted({'id': POST_ID, 'status': 'failed'}, 'instagram')
                    fake = self.fake(fail_at=step, error=error)
                    out = self.step(fake)
                    self.assertEqual(fake.calls[-1], step)
                    self.assertEqual(fake.calls.count(step), 1)
                    self.assertIn(f'::warning title={title}', out)
                    self.assertNotIn('fallback', self.state())

    def test_refused_publish_posts_the_single_image_next_run(self):
        fake = self.fake(script={('mediaPublish', 1): ps.PostError('mediaPublish', 400, 'x', '', 36003, 2207009)})
        out = self.step(fake)
        self.assertEqual(fake.calls, self.CAROUSEL[:-1])
        self.assertNotIn('outcome unknown', out)
        self.assertEqual(self.state(), {**ATTEMPTED, 'fallback': True})
        fake = self.fake()
        self.step(fake)
        self.assertEqual(fake.calls, IG_FLOW)
        self.assertEqual(self.state(), IG_POSTED)

    def test_unknown_publish_keeps_pending(self):
        fake = self.fake(lose_at='mediaPublish')
        out = self.step(fake)
        self.assertIn('outcome unknown', out)
        self.assertEqual(self.state(), IG_ATTEMPTED)
        # The media edge may not list a carousel, and the Wochensatz may have been revised:
        # the container settles it, with the switch on or off
        for env in (self.ENV_ON, ENV_IG):
            with self.subTest(env=env), mock.patch.object(ps, 'week_summary', return_value=REVISED):
                self.set_posted(IG_ATTEMPTED, 'instagram')
                fake = self.fake(pending_status='PUBLISHED')
                self.step(fake, env=env, post_current=True)
                self.assertEqual(fake.calls, ['recentMedia', 'pendingStatus'])
                self.assertEqual(self.state()['status'], 'posted')
        # Never published: the carousel goes on
        self.set_posted(IG_ATTEMPTED, 'instagram')
        fake = self.fake(pending_status='EXPIRED')
        self.step(fake)
        self.assertEqual(fake.calls, ['recentMedia', 'pendingStatus'] + self.CAROUSEL[1:])

    def test_deadline(self):
        # Slow processing: the budget runs out while polling; unknown, no flag
        fake = Slow(self.fake(statuses=('IN_PROGRESS',)), 1)
        out = self.step(fake)
        self.assertIn('::warning title=Instagram post failed::containerStatus: HTTP - deadline', out)
        self.assertLessEqual(fake.now, ps.IG_CAROUSEL_BUDGET + ps.TIMEOUT)
        self.assertNotIn('mediaPublish', fake.calls)
        self.assertEqual(self.state(), {'id': POST_ID, 'status': 'failed'})
        # An error that ends past the budget keeps its class: 190, 5258005 and a 5xx stay
        # what they are (no fallback), a listed refusal stays a refusal
        for error, want in ((ps.PostError('createContainer', 400, 'OAuthException-190', '', 190), 'token invalid'),
                            (ps.PostError('createContainer', 400, 'OAuthException-200-5258005', '', 200, 5258005),
                             ps.IG_BLOCKED_TITLE),
                            (ps.PostError('createContainer', 503, 'x'), 'Instagram post failed::createContainer: HTTP 503'),
                            (self.TOO_LARGE, 'Instagram: carousel refused')):
            with self.subTest(error=str(error)):
                self.set_posted({'id': POST_ID, 'status': 'failed'}, 'instagram')
                fake = Slow(self.fake(script={('createContainer', 1): error}), 50)
                out = self.step(fake)
                self.assertGreater(fake.now, ps.IG_CAROUSEL_BUDGET)
                self.assertIn(want, out)
                self.assertNotIn('deadline', out)
                # The refusal: the single image in the same run; the others: failed, no flag
                self.assertEqual(self.state(), IG_POSTED if error is self.TOO_LARGE
                                 else {'id': POST_ID, 'status': 'failed'})

    def test_budget_spent_in_url_checks(self):
        # Each call takes 110 s: the budget (from 110 s to 350 s) ends in the URL checks. Each
        # call's timeout is what is left of it, at most TIMEOUT; a spent budget is a failed run
        # (the carousel next time), never the single image, and sets no flag
        fake = Slow(self.fake(), 110)
        out = self.step(fake)
        self.assertEqual(fake.calls, ['recentMedia'] + ['imageUrl'] * 3)
        self.assertEqual(fake.fake.timeouts[1:], [ps.TIMEOUT, ps.TIMEOUT, 20])
        self.assertIn('::warning title=Instagram post failed::imageUrl: HTTP - deadline', out)
        self.assertNotIn('single image', out)
        self.assertEqual(self.state(), {'id': POST_ID, 'status': 'failed'})

    def test_url_check_failing_at_the_budget_is_the_deadline(self):
        # Each call takes 70 s: the third try's timeout ends past the budget (310 s). That is the
        # deadline, not a file failing its check, so no single image; the same failure within the
        # budget is the file's, and the single image goes out
        timeout = ps.PostError('imageUrl', '-', 'TimeoutError')
        fake = Slow(self.fake(script={('imageUrl', n): timeout for n in (1, 2, 3)}), 70)
        out = self.step(fake)
        self.assertEqual(fake.calls, ['recentMedia'] + ['imageUrl'] * 3)
        self.assertGreater(fake.now, 70 + ps.IG_CAROUSEL_BUDGET)
        self.assertIn('::warning title=Instagram post failed::imageUrl: HTTP - deadline', out)
        self.assertNotIn('single image', out)
        self.assertEqual(self.state(), {'id': POST_ID, 'status': 'failed'})
        fake = Slow(self.fake(script={('imageUrl', n): timeout for n in (1, 2, 3)}), 1)
        out = self.step(fake)
        self.assertIn('carousel URL check failed (imageUrl: HTTP - TimeoutError), single image', out)
        self.assertEqual(self.state(), IG_POSTED)

    def test_dry_run_names_the_variant(self):
        fake = self.fake()
        out = self.step(fake, dry_run=True)
        self.assertIn('Instagram variant: carousel', out)
        self.assertEqual(fake.calls, [])


class InstagramStoryFlow(FlowBase):
    """The story as its own platform. Each test starts with this week already
    posted to Bluesky and Instagram, as on the data branch."""

    def setUp(self):
        super().setUp()
        self.run_step(env={})
        self.set_posted(LIVE_SOCIAL['posted']['bluesky'])
        self.set_posted(LIVE_SOCIAL['posted']['instagram'], 'instagram')

    def story_step(self, fake, **kw):
        return self.run_step(env=ENV_IG, fake=fake, platforms=('instagram_story',), **kw)

    def assert_others_untouched(self, fake):
        self.assertEqual(fake.xrpc.calls, [])
        self.assertEqual({k: self.social()['posted'][k] for k in ('bluesky', 'instagram')},
                         {k: LIVE_SOCIAL['posted'][k] for k in ('bluesky', 'instagram')})

    def test_success_posts_story_only(self):
        fake = FakeGraph()
        out = self.story_step(fake, post_current=True)
        self.assertEqual(fake.calls, STORY_FLOW)
        self.assert_others_untouched(fake)
        self.assertEqual(fake.containers, [{
            'image_url': f'https://raw.githubusercontent.com/pasrom/wastewater/{DATA_REV}/ig_story.jpg',
            'media_type': 'STORIES'}])
        self.assertEqual(self.social()['posted']['instagram_story'], IG_POSTED)
        self.assertEqual(self.social()['image_instagram_story'],
                         {'path': 'ig_story.jpg', 'sha256': ps.hashlib.sha256(TINY_STORY).hexdigest(),
                          'bytes': len(TINY_STORY)})
        self.assertIn('Instagram story: posted https://www.instagram.com/p/new/', out)
        self.assertNotIn(IG_TOKEN, out)
        self.assertNotIn(IG_TOKEN, (self.dir / 'social.json').read_text(encoding='utf-8'))
        # A second run does nothing more
        fake2 = FakeGraph()
        out = self.story_step(fake2, post_current=True)
        self.assertEqual(fake2.calls, [])
        self.assertIn('Instagram story: entry already handled (posted)', out)

    def test_first_enable_is_baseline(self):
        fake = FakeGraph()
        self.story_step(fake)
        self.assertEqual(fake.calls, [])
        self.assert_others_untouched(fake)
        self.assertEqual(self.social()['posted']['instagram_story'], {'id': POST_ID, 'status': 'baseline'})

    def test_story_since_post_updated_skips_create(self):
        # Graph's own format (+0000), the same second as post_updated and later
        for stamp in ('2026-12-11T11:44:47+0000', '2026-12-11T12:05:00+0000', '2026-12-11T13:05:00+01:00'):
            with self.subTest(stamp=stamp):
                self.set_posted({'id': POST_ID, 'status': 'baseline'}, 'instagram_story')
                fake = FakeGraph(existing_story=stamp)
                out = self.story_step(fake, post_current=True)
                self.assertEqual(fake.calls, ['recentStories'])
                self.assertIn("Instagram story: existing story counted as this week's "
                              'https://www.instagram.com/stories/old/', out)
                self.assertNotIn('Instagram story: posted', out)
                self.assertEqual(self.social()['posted']['instagram_story'],
                                 {'id': POST_ID, 'status': 'posted', 'media_id': 's-old',
                                  'uri': 'https://www.instagram.com/stories/old/'})
                self.assert_others_untouched(fake)

    def test_story_before_post_updated_still_posts(self):
        fake = FakeGraph(existing_story='2026-12-11T11:44:46+0000')
        self.story_step(fake, post_current=True)
        self.assertEqual(fake.calls, STORY_FLOW)
        self.assertEqual(self.social()['posted']['instagram_story'], IG_POSTED)

    def test_failed_or_unreadable_story_check_fails_closed(self):
        no_id = FakeGraph(existing_story='2026-12-11T12:05:00+0000')
        no_id.story_id = ''

        def stories_answer(answer):
            # A 200 without a list (also an empty body) never reads as "no story yet"
            fake = FakeGraph()
            fake.stories_answer = answer
            return fake
        for fake, reason in ((FakeGraph(fail_at='recentStories'), 'recentStories: HTTP 400 OAuthException-2'),
                             (FakeGraph(fail_at='recentStories', error='OAuthException-10'),
                              'recentStories: HTTP 400 OAuthException-10'),
                             (FakeGraph(existing_story='11.12.2026 12:00'), 'recentStories: HTTP - unreadable timestamp'),
                             (no_id, 'recentStories: HTTP - story without id'),
                             (stories_answer({}), 'recentStories: HTTP - answer without data'),
                             (stories_answer({'data': None}), 'recentStories: HTTP - answer without data')):
            with self.subTest(reason=reason):
                out = self.story_step(fake, post_current=True)
                self.assertEqual(fake.calls, ['recentStories'])
                self.assertIn(f'::warning title={ps.STORY_CHECK_TITLE}::{reason}', out)
                self.assertNotIn(',', ps.STORY_CHECK_TITLE)
                self.assertEqual(self.social()['posted']['instagram_story'], {'id': POST_ID, 'status': 'failed'})
                self.assert_others_untouched(fake)

    def test_missing_story_image_fails_and_retries(self):
        (self.dir / 'ig_story.jpg').unlink()
        fake = FakeGraph()
        out = self.run_step(env=ENV_IG, post_current=True, fake=fake)
        self.assertEqual(fake.calls, [])
        self.assert_others_untouched(fake)
        s = self.social()
        self.assertEqual(s['posted']['instagram_story'], {'id': POST_ID, 'status': 'failed'})
        self.assertNotIn('image_instagram_story', s)
        self.assertEqual(s['image_instagram']['path'], 'ig.jpg')
        self.assertIn('::warning title=Instagram story post failed::ig_story.jpg missing', out)
        (self.dir / 'ig_story.jpg').write_bytes(TINY_STORY)
        fake = FakeGraph()
        self.story_step(fake)
        self.assertEqual(fake.calls, STORY_FLOW)
        self.assertEqual(self.social()['posted']['instagram_story'], IG_POSTED)

    def test_container_poll_and_publish_failures_retry(self):
        for fake in (FakeGraph(statuses=('IN_PROGRESS', 'ERROR')), FakeGraph(statuses=('IN_PROGRESS',)),
                     FakeGraph(fail_at='mediaPublish'), FakeGraph(crash_at='createContainer')):
            with self.subTest(calls=fake.statuses, fail=fake.fail_at, crash=fake.crash_at):
                self.set_posted({'id': POST_ID, 'status': 'baseline'}, 'instagram_story')
                out = self.story_step(fake, post_current=True)
                self.assertIn('::warning title=Instagram story post failed::', out)
                self.assertEqual(self.social()['posted']['instagram_story'], {'id': POST_ID, 'status': 'failed'})
                self.assert_others_untouched(fake)
                retry = FakeGraph()
                self.story_step(retry)
                self.assertEqual(retry.calls, STORY_FLOW)
                self.assertEqual(self.social()['posted']['instagram_story'], IG_POSTED)

    def test_image_url_mismatch_creates_no_container(self):
        fake = FakeGraph(served_story=TINY_JPEG)
        out = self.story_step(fake, post_current=True)
        self.assertEqual(fake.calls, ['recentStories'] + ['imageUrl'] * ps.IG_IMAGE_TRIES[0])
        self.assertIn('imageUrl: HTTP 200 content differs from ig_story.jpg', out)
        self.assertEqual(self.social()['posted']['instagram_story']['status'], 'failed')

    def test_creator_account_refusal_has_its_own_warning(self):
        out = self.story_step(FakeGraph(fail_at='createContainer', error='OAuthException-10'), post_current=True)
        self.assertIn(f'::warning title={ps.STORY_REFUSED_TITLE}::createContainer: HTTP 400 OAuthException-10', out)
        self.assertNotIn(',', ps.STORY_REFUSED_TITLE)
        self.assertEqual(self.social()['posted']['instagram_story']['status'], 'failed')
        # Another code, or a later step, is an ordinary failure
        for fail_at, error in (('createContainer', 'OAuthException-100'), ('mediaPublish', 'OAuthException-10')):
            with self.subTest(fail_at=fail_at, error=error):
                out = self.story_step(FakeGraph(fail_at=fail_at, error=error))
                self.assertIn('::warning title=Instagram story post failed::', out)
        # The feed post keeps its meaning for code 10
        out = self.run_step(env=ENV_IG, fake=FakeGraph(fail_at='createContainer', error='OAuthException-10'),
                            post_current=True, platforms=('instagram',))
        self.assertIn('Instagram: entry already handled (posted)', out)

    def test_app_block_keeps_the_story_titles(self):
        # The story's warnings stay as they were: its own check title, else the plain failure
        blocked = 'OAuthException-200-5258005'
        for fail_at, title in (('recentStories', ps.STORY_CHECK_TITLE), ('createContainer', 'Instagram story post failed')):
            with self.subTest(fail_at=fail_at):
                out = self.story_step(FakeGraph(fail_at=fail_at, error=blocked), post_current=True)
                self.assertIn(f'::warning title={title}::{fail_at}: HTTP 400 {blocked}', out)
                self.assertNotIn(ps.IG_BLOCKED_TITLE, out)

    def test_skipped_after_72_hours(self):
        self.set_posted({'id': POST_ID.replace('W50', 'W49'), 'status': 'posted'}, 'instagram_story')
        fake = FakeGraph()
        self.story_step(fake, now=NOW + dt.timedelta(hours=73))
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.social()['posted']['instagram_story'],
                         {'id': POST_ID, 'status': 'skipped-old', 'history': [POST_ID.replace('W50', 'W49')]})

    def test_permalink_failure_still_posted(self):
        for kind in ('fail_at', 'crash_at'):
            with self.subTest(kind=kind):
                self.set_posted({'id': POST_ID, 'status': 'baseline'}, 'instagram_story')
                self.story_step(FakeGraph(**{kind: 'permalink'}), post_current=True)
                self.assertEqual(self.social()['posted']['instagram_story'],
                                 {'id': POST_ID, 'status': 'posted', 'media_id': 'm-new', 'uri': ''})

    def test_killed_story_step_keeps_other_states(self):
        pushed = self.social()['posted']
        for step in ('recentStories', 'containerStatus', 'mediaPublish'):
            with self.subTest(step=step), self.assertRaises(KeyboardInterrupt):
                self.story_step(FakeGraph(kill_at=step), post_current=True)
            self.assertEqual(self.social()['posted'], pushed)
        self.assertFalse((self.dir / 'social.json.tmp').exists())


class InstagramStoryVideo(FlowBase):
    """The story with SOCIAL_CAROUSEL=story and a listed video; each test retries a failed week,
    with Bluesky and the feed post already done."""

    ENV_ON = {**ENV_IG, 'SOCIAL_CAROUSEL': 'story'}
    VIDEO_FLOW = ['recentStories', 'videoUrl', 'createContainer', 'containerStatus', 'mediaPublish', 'permalink']
    RAW = ps.IG_IMAGE_URL.format(repo=ps.DEFAULT_REPO, rev=DATA_REV, file=VIDEO_PATH)
    REFUSED = ps.PostError('createContainer', 400, 'OAuthException-36000-2207004', '', 36000, 2207004)
    FAILED = {'id': POST_ID, 'status': 'failed'}
    # A video reached media_publish, outcome unknown: the pushed write-ahead with its container
    MARKED = {**FAILED, 'attempted': 'video', 'pending': 'c1'}
    HELD = {**FAILED, 'attempted': 'video'}  # the mark once its container is settled EXPIRED or refused

    def setUp(self):
        super().setUp()
        (self.dir / 'carousel').mkdir()
        self.reset()
        self.run_step(env={})
        self.set_posted(LIVE_SOCIAL['posted']['bluesky'])
        self.set_posted(LIVE_SOCIAL['posted']['instagram'], 'instagram')
        self.set_posted(self.FAILED, 'instagram_story')

    def reset(self):
        """The video in the data dir and listed as story_video lists it."""
        (self.dir / VIDEO_PATH).write_bytes(TINY_MP4)
        self.video[ps.IG_STORY_VIDEO_KEY] = {
            'path': VIDEO_PATH, 'sha256': hashlib.sha256(TINY_MP4).hexdigest(), 'bytes': len(TINY_MP4),
            'width': 1080, 'height': 1920, 'duration': 16.521}

    def step(self, fake, env=ENV_ON, **kw):
        return self.run_step(env=env, fake=fake, platforms=('instagram_story',), **kw)

    def state(self):
        return self.social()['posted']['instagram_story']

    def test_video(self):
        fake = FakeGraph()
        out = self.step(fake)
        self.assertEqual(fake.calls, self.VIDEO_FLOW)
        self.assertEqual(fake.containers, [{'media_type': 'STORIES', 'video_url': self.RAW}])
        self.assertEqual(self.state(), {**IG_POSTED, 'variant': 'video'})
        self.assertEqual(self.social()[ps.IG_STORY_VIDEO_KEY], self.video[ps.IG_STORY_VIDEO_KEY])
        self.assertTrue(all(0 < t <= ps.TIMEOUT for t in fake.timeouts[1:4]))
        self.assertIn('Instagram story: posted https://www.instagram.com/p/new/', out)
        self.assertNotIn('::warning', out)
        self.assertEqual(fake.xrpc.calls, [])

    def test_image_story_without_switch_listing_or_matching_file(self):
        cases = {'switch off': (ENV_IG, None),
                 'switch names the others': ({**ENV_IG, 'SOCIAL_CAROUSEL': 'bluesky,instagram'}, None),
                 'manual run off': ({**ENV_IG, 'SOCIAL_CAROUSEL': 'off'}, None),
                 'no video listed': (self.ENV_ON, lambda: self.video.clear()),
                 'missing file': (self.ENV_ON, lambda: (self.dir / VIDEO_PATH).unlink()),
                 'hash differs': (self.ENV_ON, lambda: (self.dir / VIDEO_PATH).write_bytes(TINY_MP4 + b'x')),
                 'flagged': (self.ENV_ON, lambda: self.set_posted({**self.FAILED, 'fallback': True},
                                                                   'instagram_story'))}
        for name, (env, change) in cases.items():
            with self.subTest(name):
                self.reset()
                self.set_posted(self.FAILED, 'instagram_story')
                if change:
                    change()
                fake = FakeGraph()
                self.step(fake, env=env)
                self.assertEqual(fake.calls, STORY_FLOW)
                self.assertEqual(self.state(), IG_POSTED)

    def test_url_check_failure_posts_the_image_story_at_once(self):
        for kw in ({'served_video': TINY_MP4 + b'last week'}, {'video_type': 'text/html'}):
            with self.subTest(kw=kw):
                self.set_posted(self.FAILED, 'instagram_story')
                fake = FakeGraph(**kw)
                out = self.step(fake)
                self.assertEqual(fake.calls, ['recentStories'] + ['videoUrl'] * ps.IG_IMAGE_TRIES[0] + STORY_FLOW[1:])
                self.assertIn('Instagram story: video URL check failed (videoUrl: HTTP 200 ', out)
                self.assertIn('), image story', out)
                self.assertEqual(self.state(), IG_POSTED)

    def test_jsdelivr_host(self):
        """With IG_VIDEO_HOST = 'jsdelivr' Meta gets the jsDelivr URL, which must serve video/mp4."""
        url = ps.IG_VIDEO_URLS['jsdelivr'].format(repo=ps.DEFAULT_REPO, rev=DATA_REV, file=VIDEO_PATH)
        self.assertEqual(url, f'https://cdn.jsdelivr.net/gh/pasrom/wastewater@{DATA_REV}/{VIDEO_PATH}')
        with mock.patch.object(ps, 'IG_VIDEO_HOST', 'jsdelivr'):
            fake = FakeGraph(video_type='video/mp4')
            out = self.step(fake, dry_run=True)
            self.assertIn(f'Instagram story video URL: {url}', out)
            self.step(fake)
            self.assertEqual(fake.containers, [{'media_type': 'STORIES', 'video_url': url}])
            self.assertEqual(self.state(), {**IG_POSTED, 'variant': 'video'})
            self.set_posted(self.FAILED, 'instagram_story')
            fake = FakeGraph()  # octet-stream, as raw serves it
            self.step(fake)
            self.assertEqual(fake.calls[:4], ['recentStories'] + ['videoUrl'] * 3)
            self.assertEqual(self.state(), IG_POSTED)

    def test_refused_container_posts_the_image_story_at_once(self):
        fake = FakeGraph(script={('createContainer', 1): self.REFUSED})
        out = self.step(fake)
        self.assertEqual(fake.calls, ['recentStories', 'videoUrl', 'createContainer'] + STORY_FLOW[1:])
        self.assertIn(f'Instagram story: video refused ({self.REFUSED}), image story', out)
        self.assertEqual(self.state(), IG_POSTED)
        # The flag is saved before the image story is tried: a crash there keeps it
        self.set_posted(self.FAILED, 'instagram_story')
        fake = FakeGraph(script={('createContainer', 1): self.REFUSED, ('imageUrl', 1): KeyboardInterrupt()})
        with self.assertRaises(KeyboardInterrupt):
            self.step(fake)
        self.assertEqual(self.state(), {**self.FAILED, 'fallback': True})
        fake = FakeGraph()
        self.step(fake)
        self.assertEqual(fake.calls, STORY_FLOW)
        self.assertEqual(self.state(), IG_POSTED)

    def test_unknown_failure_tries_the_video_again(self):
        """No fallback for anything not known to be definitive: a container ERROR (whatever its
        cause), an unlisted subcode such as 352/2207026 (unverified), a 5xx, a temporary 400, the
        Creator-account code 10, a lost answer."""
        def graph(code, subcode=None, status=400, transient=False):
            return ps.PostError('createContainer', status, f'OAuthException-{code}-{subcode}', '', code, subcode,
                                transient)
        cases = {'container ERROR': {'statuses': ('IN_PROGRESS', 'ERROR')},
                 'container EXPIRED': {'statuses': ('EXPIRED',)},
                 'unverified 352/2207026': {'script': {('createContainer', 1): graph(352, 2207026)}},
                 '5xx': {'script': {('createContainer', 1): graph(None, status=500)}},
                 'listed but transient': {'script': {('createContainer', 1): graph(36000, 2207004, transient=True)}},
                 'code 10': {'script': {('createContainer', 1): graph(10)}},
                 'no answer': {'script': {('containerStatus', 1):
                                          ps.PostError('containerStatus', '-', 'TimeoutError')}}}
        for name, kw in cases.items():
            with self.subTest(name):
                self.set_posted(self.FAILED, 'instagram_story')
                fake = FakeGraph(**kw)
                out = self.step(fake)
                self.assertNotIn('mediaPublish', fake.calls)
                self.assertNotIn('imageUrl', fake.calls)
                self.assertNotIn('image story', out)
                self.assertIn('::warning title=Instagram story ', out)
                self.assertEqual(self.state(), self.FAILED)
                fake = FakeGraph()
                self.step(fake)
                self.assertEqual(fake.calls, self.VIDEO_FLOW)

    def test_token_and_app_block_stop_at_once(self):
        for error, title in (('OAuthException-200-5258005', ps.IG_BLOCKED_TITLE),
                             ('OAuthException-190-460', 'Instagram story token invalid')):
            for step in ('createContainer', 'containerStatus', 'mediaPublish'):
                with self.subTest(error=error, step=step):
                    self.set_posted(self.FAILED, 'instagram_story')
                    fake = FakeGraph(fail_at=step, error=error)
                    out = self.step(fake)
                    self.assertIn(f'::warning title={title}', out)
                    self.assertEqual(fake.calls[-1], step)
                    self.assertEqual(fake.calls.count(step), 1)
                    self.assertEqual(self.state(), self.MARKED if step == 'mediaPublish' else self.FAILED)

    def test_app_block_at_the_stories_check(self):
        """On a video run the block gets its own title at /stories too; the image story keeps
        the check's title."""
        for env, title in ((self.ENV_ON, ps.IG_BLOCKED_TITLE), (ENV_IG, ps.STORY_CHECK_TITLE)):
            with self.subTest(env=env.get('SOCIAL_CAROUSEL')):
                self.set_posted(self.FAILED, 'instagram_story')
                fake = FakeGraph(fail_at='recentStories', error='OAuthException-200-5258005')
                out = self.step(fake, env=env)
                self.assertIn(f'::warning title={title}::', out)
                self.assertEqual(fake.calls, ['recentStories'])

    REFUSED_PUBLISH = ps.PostError('mediaPublish', 400, 'x', '', 36003, 2207009)

    def test_refused_publish_retries_the_video(self):
        """Once a video reached media_publish no refusal flags the week: the video is retried."""
        fake = FakeGraph(script={('mediaPublish', 1): self.REFUSED_PUBLISH})
        out = self.step(fake)
        self.assertEqual(fake.calls, self.VIDEO_FLOW[:-1])
        self.assertNotIn('outcome unknown', out)
        self.assertEqual(self.state(), self.HELD)  # refused: published nothing, no pending
        fake = FakeGraph()
        self.step(fake)
        self.assertEqual(fake.calls, self.VIDEO_FLOW)
        self.assertEqual(self.state(), {**IG_POSTED, 'variant': 'video'})

    def test_refused_retry_never_leads_to_the_image(self):
        """Run 1 publishes with a lost answer, run 2's retry is refused at media_publish: that proves
        only the retry failed, so run 3 must not post the image story, whatever it finds."""
        self.step(FakeGraph(lose_at='mediaPublish'))
        self.assertEqual(self.state(), self.MARKED)
        # A day later the first container has expired unpublished; the retry is refused
        fake = FakeGraph(pending_status='EXPIRED', script={('mediaPublish', 1): self.REFUSED_PUBLISH})
        self.step(fake)
        self.assertEqual(fake.calls, ['recentStories', 'pendingStatus'] + self.VIDEO_FLOW[1:-1])
        self.assertEqual(self.state(), self.HELD)
        for name, change, calls in (('video listed', None, ['recentStories', 'videoUrl', 'createContainer']),
                                    ('video unlisted', lambda: self.video.clear(), ['recentStories'])):
            with self.subTest(name):
                self.reset()
                self.set_posted(self.HELD, 'instagram_story')
                if change:
                    change()
                fake = FakeGraph(script={('createContainer', 1): self.REFUSED})
                out = self.step(fake)
                self.assertEqual(fake.calls, calls)
                self.assertIn(f'::warning title={ps.STORY_HELD_TITLE}::', out)
                self.assertEqual(self.state(), self.HELD)

    def test_write_ahead_stores_only_a_valid_container_id(self):
        pushed = []
        fake = IdSwap(FakeGraph(), 17890000000000001)
        self.run_step(env=self.ENV_ON, fake=fake, platforms=('instagram_story',),
                      push=lambda: pushed.append(self.state()))
        self.assertEqual(pushed, [{**self.MARKED, 'pending': '17890000000000001'}])
        self.assertEqual(fake.sent, ['17890000000000001'])
        for bad in ('a/b', True, 1.5):
            with self.subTest(bad=bad):
                self.set_posted(self.FAILED, 'instagram_story')
                push = mock.Mock()
                fake = IdSwap(FakeGraph(), bad)
                out = self.run_step(env=self.ENV_ON, fake=fake, platforms=('instagram_story',), push=push)
                push.assert_not_called()
                self.assertNotIn('mediaPublish', fake.calls)
                self.assertIn('createContainer: HTTP - container id unreadable', out)
                self.assertEqual(self.state(), self.FAILED)
                self.assertIsNone(ps.state_problem(self.social()))

    def test_write_ahead_is_pushed_before_publishing(self):
        fake = FakeGraph()
        pushed = []
        self.run_step(env=self.ENV_ON, fake=fake, platforms=('instagram_story',),
                      push=lambda: pushed.append((list(fake.calls), self.state())))
        self.assertEqual(pushed, [(self.VIDEO_FLOW[:4], self.MARKED)])
        self.assertEqual(self.state(), {**IG_POSTED, 'variant': 'video'})

    def test_failed_push_publishes_nothing(self):
        """A failed write-ahead push: no media_publish, no flag, the mark as it was before."""
        def fail():
            raise ps.PostError('statePush', '-', 'git push exit 1')
        for before in (self.FAILED, self.HELD):
            with self.subTest(before=before):
                self.set_posted(before, 'instagram_story')
                fake = FakeGraph()
                out = self.run_step(env=self.ENV_ON, fake=fake, platforms=('instagram_story',), push=fail)
                self.assertEqual(fake.calls, self.VIDEO_FLOW[:4])
                self.assertIn('::warning title=Instagram story post failed::statePush: ', out)
                self.assertEqual(self.state(), before)
        fake = FakeGraph()
        self.step(fake)
        self.assertEqual(fake.calls, self.VIDEO_FLOW)

    def test_video_needs_push_state(self):
        """A real run without --push-state posts no video and nothing else for the story; the image
        story needs no push, as before."""
        fake = FakeGraph()
        out = self.step(fake, push=None)
        self.assertEqual(fake.calls, [])
        self.assertIn('::warning title=Instagram story not posted::no --push-state', out)
        self.assertEqual(self.state(), self.FAILED)
        self.step(fake, env=ENV_IG, push=None)
        self.assertEqual(fake.calls, STORY_FLOW)
        self.assertEqual(self.state(), IG_POSTED)

    def test_unknown_publish_is_settled_by_the_backstop(self):
        fake = FakeGraph(lose_at='mediaPublish')
        out = self.step(fake)
        self.assertIn('outcome unknown', out)
        self.assertEqual(self.state(), self.MARKED)
        # The pushed `attempted` holds the image story; the next run's /stories check finds the
        # video by its time
        fake = FakeGraph(existing_story='2026-12-11T12:20:00+0000')
        self.step(fake)
        self.assertEqual(fake.calls, ['recentStories'])
        self.assertEqual(self.state()['status'], 'posted')
        self.assertNotIn('attempted', self.state())

    def test_pending_video_is_settled_first(self):
        """The /stories listing covers 24 hours of the 72: the pushed container settles a lost
        answer. PUBLISHED is posted, EXPIRED lets the video go again, anything else holds the week."""
        self.step(FakeGraph(lose_at='mediaPublish'))
        self.assertEqual(self.state(), self.MARKED)
        unresolved = f'::warning title={ps.IG_STORY_UNRESOLVED_TITLE}::pendingStatus: '
        for name, kw in (('FINISHED', {'pending_status': 'FINISHED'}), ('IN_PROGRESS', {'pending_status': 'IN_PROGRESS'}),
                         ('failed call', {'fail_at': 'pendingStatus'})):
            with self.subTest(name):
                fake = FakeGraph(**kw)
                out = self.step(fake)
                self.assertEqual(fake.calls, ['recentStories', 'pendingStatus'])
                self.assertIn(unresolved, out)
                self.assertEqual(self.state(), self.MARKED)
        # Even without the video (or with the switch off) the container is settled, never the image
        self.video.clear()
        fake = FakeGraph(pending_status='FINISHED')
        self.step(fake, env=ENV_IG)
        self.assertEqual(fake.calls, ['recentStories', 'pendingStatus'])
        self.reset()
        self.set_posted({**self.MARKED, 'pending': 'not a container'}, 'instagram_story')
        self.assertEqual(ps.state_problem(self.social()), 'posted.instagram_story: pending')
        self.set_posted(self.MARKED, 'instagram_story')
        fake = FakeGraph(pending_status='PUBLISHED')
        out = self.step(fake)
        self.assertEqual(fake.calls, ['recentStories', 'pendingStatus'])
        self.assertIn("Instagram story: existing story counted as this week's", out)
        self.assertEqual(self.state(), {'id': POST_ID, 'status': 'posted', 'container': 'c1', 'uri': ''})
        self.set_posted(self.MARKED, 'instagram_story')
        fake = FakeGraph(pending_status='EXPIRED')
        self.step(fake)
        self.assertEqual(fake.calls, ['recentStories', 'pendingStatus'] + self.VIDEO_FLOW[1:])
        self.assertEqual(self.state(), {**IG_POSTED, 'variant': 'video'})
        # EXPIRED with the video gone: the pending goes, the mark stays and holds the image
        self.set_posted(self.MARKED, 'instagram_story')
        self.video.clear()
        fake = FakeGraph(pending_status='EXPIRED')
        out = self.step(fake)
        self.assertEqual(fake.calls, ['recentStories', 'pendingStatus'])
        self.assertIn(f'::warning title={ps.STORY_HELD_TITLE}::', out)
        self.assertEqual(self.state(), self.HELD)

    def test_unknown_publish_never_switches_to_the_image(self):
        """With the mark and no fallback, a run whose video is gone (slides revised, switch off, no
        data commit) or would give way to the image (URL check, refused container) posts nothing."""
        cases = {'video unlisted': ({}, lambda: self.video.clear(), {}),
                 'switch off': ({}, None, {'env': ENV_IG}),
                 'no data commit': ({'rev': 'data'}, None, {'data_rev': None}),
                 'URL check failed': ({'video_type': 'text/html'}, None, {}),
                 'refused container': ({'script': {('createContainer', 1): self.REFUSED}}, None, {})}
        for name, (graph, change, kw) in cases.items():
            with self.subTest(name):
                self.reset()
                self.set_posted(self.HELD, 'instagram_story')
                if change:
                    change()
                fake = FakeGraph(**graph)
                out = self.step(fake, **kw)
                self.assertIn(f'::warning title={ps.STORY_HELD_TITLE}::storyVideo: ', out)
                self.assertNotIn('imageUrl', fake.calls)
                self.assertNotIn('mediaPublish', fake.calls)
                self.assertEqual(self.state(), self.HELD)
                if name == 'video unlisted':
                    self.assertEqual(fake.calls, ['recentStories'])
                    out = self.step(fake, dry_run=True)
                    self.assertIn('Instagram story variant: none, video outcome unknown', out)
        # `attempted` outranks a `fallback` (never written together, so set by hand): the video is
        # retried when usable, else nothing is posted; never the image
        both = {**self.HELD, 'fallback': True}
        self.reset()
        self.set_posted(both, 'instagram_story')
        fake = FakeGraph()
        out = self.step(fake, env=ENV_IG)
        self.assertEqual(fake.calls, ['recentStories'])
        self.assertIn('::warning title=Instagram story state has attempted and fallback::', out)
        self.assertIn(f'::warning title={ps.STORY_HELD_TITLE}::', out)
        self.assertEqual(self.state(), both)
        fake = FakeGraph()
        self.step(fake)
        self.assertEqual(fake.calls, self.VIDEO_FLOW)
        self.assertEqual(self.state(), {**IG_POSTED, 'variant': 'video'})

    def test_video_needs_its_write_ahead(self):
        """post_instagram_story never takes a video without a mark callback."""
        fake = FakeGraph()
        video = (TINY_MP4, self.video[ps.IG_STORY_VIDEO_KEY])
        with self.assertRaises(ValueError):
            ps.post_instagram_story(IG_TOKEN, IG_ID, TINY_JPEG, 'https://x/ig_story.jpg', NOW.isoformat(), fake,
                                    video=video, video_url=self.RAW)
        self.assertEqual(fake.calls, [])

    def test_new_post_id_drops_the_mark(self):
        other = POST_ID.replace('2026-W50', '2026-W51')
        self.assertEqual(ps.carried(self.MARKED, other), {})
        self.assertEqual(ps.failed_state(self.MARKED, other), {'id': other, 'status': 'failed'})
        self.assertEqual(ps.carried(self.MARKED, POST_ID), {'attempted': 'video', 'pending': 'c1'})
        self.assertIsNone(ps.state_problem({'posted': {'instagram_story': self.MARKED}}))
        self.assertEqual(ps.state_problem({'posted': {'instagram_story': {**self.FAILED, 'attempted': 'image'}}}),
                         'posted.instagram_story: attempted')

    def test_deadline(self):
        fake = Slow(FakeGraph(statuses=('IN_PROGRESS',)), 1)
        out = self.step(fake)
        self.assertIn('::warning title=Instagram story post failed::containerStatus: HTTP - deadline', out)
        self.assertLessEqual(fake.now, ps.IG_STORY_VIDEO_BUDGET + ps.TIMEOUT)
        # Bounded by the budget: polls 10 s apart
        self.assertLessEqual(fake.calls.count('containerStatus'), ps.IG_STORY_VIDEO_BUDGET // ps.IG_POLL[1] + 1)
        self.assertNotIn('mediaPublish', fake.calls)
        self.assertEqual(self.state(), self.FAILED)
        # A FINISHED that arrives only past the budget (each call 100 s: the budget runs from 100
        # to 400 s, the status answer lands at 400 s) is the deadline too, never published
        fake = Slow(FakeGraph(), 100)
        out = self.step(fake)
        self.assertEqual(fake.calls, self.VIDEO_FLOW[:4])
        self.assertIn('::warning title=Instagram story post failed::containerStatus: HTTP - deadline', out)
        self.assertEqual(self.state(), self.FAILED)
        # A URL check failing past the budget is the deadline, not the file's fault: no image story
        timeout = ps.PostError('videoUrl', '-', 'TimeoutError')
        fake = Slow(FakeGraph(script={('videoUrl', n): timeout for n in (1, 2, 3)}), 130)
        out = self.step(fake)
        self.assertIn('::warning title=Instagram story post failed::videoUrl: HTTP - deadline', out)
        self.assertNotIn('image story', out)
        self.assertEqual(self.state(), self.FAILED)

    def test_no_video_without_data_commit(self):
        """Without a commit sha as --data-rev the URL would be mutable and cached (a branch, a
        short sha, a tag): the image story, as before."""
        for rev in (None, 'data', DATA_REV[:12], DATA_REV.upper(), DATA_REV + '0'):
            with self.subTest(rev=rev):
                self.set_posted(self.FAILED, 'instagram_story')
                fake = FakeGraph(rev=rev or 'data')
                out = self.step(fake, data_rev=rev)
                self.assertIn('Story video: --data-rev is no commit sha, image story', out)
                self.assertEqual(fake.calls, STORY_FLOW)
                self.assertEqual(self.state(), IG_POSTED)

    def test_dry_run_names_the_variant(self):
        fake = FakeGraph()
        out = self.step(fake, dry_run=True)
        self.assertIn('Instagram story variant: video', out)
        self.assertIn(f'Instagram story video URL: {self.RAW}', out)
        self.assertIn(f'{VIDEO_PATH}: {len(TINY_MP4)} bytes, 1080×1920, 16.521 s, sha256 ', out)
        self.set_posted({**self.FAILED, 'fallback': True}, 'instagram_story')
        out = self.step(fake, dry_run=True)
        self.assertIn('Instagram story variant: single image', out)
        self.video.clear()
        out = self.step(fake, dry_run=True)
        self.assertIn('video_instagram_story: none (image story)', out)
        self.assertNotIn('Instagram story video URL', out)
        self.assertEqual(fake.calls, [])


class LiveState(FlowBase):
    """social.json as on the data branch after the first real Bluesky and
    Instagram posts: no path through run() may post that week again to either."""

    def setUp(self):
        super().setUp()
        (self.dir / 'social.json').write_text(json.dumps(LIVE_SOCIAL, ensure_ascii=False, indent=2), encoding='utf-8')

    def test_no_repost_in_any_path(self):
        cases = [  # env, post_current, dry_run, now
            (ENV, False, False, NOW), (ENV, True, False, NOW),
            (ENV_IG, False, False, NOW), (ENV_IG, True, False, NOW),
            (ENV_IG, True, False, NOW + dt.timedelta(hours=73)),
            (ENV_IG, False, False, NOW + dt.timedelta(hours=73)),
            (ENV_IG, True, True, NOW), ({}, True, False, NOW),
        ]
        for platforms in (tuple(ps.PLATFORMS), ('bluesky',), ('instagram',), ('instagram_story',)):
            for env, current, dry, now in cases:
                with self.subTest(platforms=platforms, instagram='INSTAGRAM_ACCESS_TOKEN' in env,
                                  current=current, dry=dry, now=now):
                    fake = FakeGraph()
                    self.run_step(env=env, post_current=current, fake=fake, dry_run=dry, now=now,
                                  platforms=platforms)
                    self.assertEqual(fake.xrpc.calls, [])
                    self.assertNotIn('recentMedia', fake.calls)
                    self.assertNotIn('caption', str(fake.containers))
                    s = self.social()
                    for platform in ('bluesky', 'instagram'):
                        self.assertEqual(s['posted'][platform], LIVE_SOCIAL['posted'][platform])
        # The changed alt text is not part of any duplicate check or decision
        self.assertNotEqual(self.social()['alt'], LIVE_SOCIAL['alt'])

    def test_enabling_story(self):
        # The scheduled run after the deploy: Bluesky and Instagram done, the story baselined
        fake = FakeGraph()
        for platform in ('bluesky', 'instagram'):
            out = self.run_step(env=ENV_IG, fake=fake, platforms=(platform,))
            self.assertIn(f'{ps.PLATFORMS[platform]}: entry already handled (posted)', out)
            self.assertEqual(self.social()['posted'], LIVE_SOCIAL['posted'])
        self.run_step(env=ENV_IG, fake=fake, platforms=('instagram_story',))
        self.assertEqual((fake.calls, fake.xrpc.calls), ([], []))
        s = self.social()
        self.assertEqual(s['posted'],
                         {**LIVE_SOCIAL['posted'], 'instagram_story': {'id': POST_ID, 'status': 'baseline'}})
        self.assertEqual(s['image_instagram_story']['path'], 'ig_story.jpg')
        # The post_current dispatch posts the story only, across all three steps
        fake = FakeGraph()
        for platform in ps.PLATFORMS:
            self.run_step(env=ENV_IG, post_current=True, fake=fake, platforms=(platform,))
        self.assertEqual(fake.xrpc.calls, [])
        self.assertEqual(fake.calls, STORY_FLOW)
        self.assertEqual(self.social()['posted'], {**LIVE_SOCIAL['posted'], 'instagram_story': IG_POSTED})
        # A second dispatch posts nothing and leaves social.json byte for byte unchanged
        first = (self.dir / 'social.json').read_bytes()
        fake = FakeGraph()
        for platform in ps.PLATFORMS:
            out = self.run_step(env=ENV_IG, post_current=True, fake=fake, platforms=(platform,))
            self.assertIn(f'{ps.PLATFORMS[platform]}: entry already handled (posted)', out)
        self.assertEqual((fake.calls, fake.xrpc.calls), ([], []))
        self.assertEqual((self.dir / 'social.json').read_bytes(), first)


class LiveStateAll(FlowBase):
    """social.json as on the data branch after W50 went out on all three
    platforms, with the texts of before this change (text.x, no sentences):
    the new texts, a moved Sentinel or SARI week, or a broken source must
    never post that week again anywhere."""

    def setUp(self):
        super().setUp()
        (self.dir / 'social.json').write_text(json.dumps(LIVE_SOCIAL_ALL, ensure_ascii=False, indent=2),
                                              encoding='utf-8')

    def test_no_repost_in_any_path(self):
        facts = [{'sentinel': SENT, 'sari': SARI}, {'sentinel': None, 'sari': None},
                 {'sentinel': {**SENT, 'week': dt.date(2026, 12, 7)}, 'sari': {**SARI, 'week': dt.date(2026, 11, 23)}},
                 {'sentinel': ValueError('x'), 'sari': KeyError('y')}]
        cases = [  # env, post_current, dry_run, now
            (ENV_IG, False, False, NOW), (ENV_IG, True, False, NOW),
            (ENV_IG, True, False, NOW + dt.timedelta(hours=73)), (ENV_IG, False, False, NOW + dt.timedelta(hours=73)),
            (ENV_IG, True, True, NOW), (ENV, True, False, NOW), ({}, True, False, NOW),
        ]
        for self.facts in facts:
            for platforms in (tuple(ps.PLATFORMS), ('bluesky',), ('instagram',), ('instagram_story',)):
                for env, current, dry, now in cases:
                    with self.subTest(facts=self.facts, platforms=platforms, current=current, dry=dry, now=now):
                        fake = FakeGraph()
                        self.run_step(env=env, post_current=current, fake=fake, dry_run=dry, now=now,
                                      platforms=platforms)
                        self.assertEqual((fake.calls, fake.xrpc.calls), ([], []))
                        self.assertEqual(self.social()['posted'], LIVE_SOCIAL_ALL['posted'])

    def test_first_run_rewrites_texts_only(self):
        fake = FakeGraph()
        for platform in ps.PLATFORMS:
            out = self.run_step(env=ENV_IG, fake=fake, platforms=(platform,))
            self.assertIn(f'{ps.PLATFORMS[platform]}: entry already handled (posted)', out)
        self.assertEqual((fake.calls, fake.xrpc.calls), ([], []))
        s = self.social()
        self.assertEqual(s['posted'], LIVE_SOCIAL_ALL['posted'])
        self.assertEqual(set(s['text']), {'bluesky', 'x', 'instagram'})
        self.assertIn(SENT_SHORT, s['text']['bluesky'])
        self.assertIn(SARI_LONG, s['text']['instagram'])
        first = (self.dir / 'social.json').read_bytes()
        self.run_step(env=ENV_IG, fake=fake)
        self.assertEqual((self.dir / 'social.json').read_bytes(), first)


class GateImports(unittest.TestCase):
    """The posting gate runs without build_carousel: in a fresh interpreter whose
    import of build_carousel fails, this whole file still passes and never asks for it."""

    CHILD = 'POST_SOCIAL_GATE_CHILD'

    def test_suite_never_imports_build_carousel(self):
        if os.environ.get(self.CHILD):
            self.skipTest('inside the guarded run')
        guard = (
            'import sys, unittest\n'
            'asked = []\n'
            'class Guard:\n'
            '    def find_spec(self, name, path=None, target=None):\n'
            '        if name.split(".")[0] == "build_carousel":\n'
            '            asked.append(name)\n'
            '            raise ImportError("build_carousel is not for the posting gate")\n'
            'sys.meta_path.insert(0, Guard())\n'
            'import test_post_social\n'
            'suite = unittest.defaultTestLoader.loadTestsFromModule(test_post_social)\n'
            'result = unittest.TextTestRunner(stream=open("/dev/null", "w")).run(suite)\n'
            'print(result.testsRun, len(result.failures), len(result.errors), asked)\n'
            'sys.exit(0 if result.wasSuccessful() and not asked and "build_carousel" not in sys.modules else 1)\n')
        done = subprocess.run([sys.executable, '-c', guard], cwd=Path(__file__).parent, capture_output=True,
                              text=True, env={**os.environ, self.CHILD: '1'}, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr[-2000:])


if __name__ == '__main__':
    unittest.main(verbosity=2)
