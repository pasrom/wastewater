#!/usr/bin/env python3
"""Post texts for a new data state (social.json on the data branch) and the Bluesky post.

Runs after the data push. Composes, from the newest feed entry and the same
Wochensatz as feed.xml and og.png (build_feed.week_summary), one post text per
platform plus the image's alt text, and writes them to social.json. With the
secrets BLUESKY_HANDLE and BLUESKY_APP_PASSWORD it also posts the newest entry
to Bluesky. A post goes out only when the Abwasser week moves (`post_id`): the
sentence describes wastewater only, so a Sentinel- or SARI-only entry would
repeat it. Nothing in social.json depends on the run time,
so a run without a new entry leaves the file byte for byte unchanged.

`text.x` is kept for use outside this repository; nothing here posts to X.

Usage: python3 tools/post_social.py --data-dir <checkout of the data branch> [--dry-run] [--post-current]
"""

import argparse
import datetime as dt
import hashlib
import http.client
import json
import os
import re
import struct
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from build_feed import FEED_FILE, kw, newest_weeks, read_entries, week_summary

SOCIAL_FILE = 'social.json'
OG_FILE = 'og.png'
SITE_URL = 'https://virenradar.at/'
LINK_BLUESKY = 'virenradar.at'          # shown text; the link facet carries SITE_URL
LINK_X = 'https://virenradar.at'        # X counts any URL as 23
CREDITS = ('Quellen: AGES, MedUni Wien, Dachverband der SV-Träger',
           'Quellen: AGES, MedUni Wien, DVSV')
BLUESKY_LIMIT = 300                     # graphemes (app.bsky.feed.post)
BLUESKY_BYTES = 3000
X_LIMIT = 280                           # weighted characters
X_URL_LENGTH = 23
# twitter-text v3: code points in these ranges weigh 1, all others 2
X_LIGHT_RANGES = ((0, 4351), (8192, 8205), (8208, 8223), (8242, 8247))
URL_RE = re.compile(r'https?://\S+')
ALT_LIMIT = 1000                        # X's alt text limit; Bluesky allows more
MAX_IMAGE_BYTES = 1_000_000             # Bluesky's documented blob limit for images
PNG_MAGIC = b'\x89PNG\r\n\x1a\n'
MAX_AGE = dt.timedelta(hours=72)
TIMEOUT = 30
PDS = 'https://bsky.social'
ABWASSER_RE = re.compile(r'Abwasser-(\d{4}-W\d{2})')
POST_ID_PREFIX = 'tag:virenradar.at,2026:post/Abwasser-'


# ---------- lengths ----------

def bluesky_length(text):
    """Code points after NFC: never fewer than graphemes, so a safe upper bound."""
    return len(unicodedata.normalize('NFC', text))


def x_length(text):
    """X's weighted length: NFC, every URL 23, light ranges 1, everything else 2."""
    text = unicodedata.normalize('NFC', text)
    urls = len(URL_RE.findall(text))
    rest = URL_RE.sub('', text)
    return urls * X_URL_LENGTH + sum(
        1 if any(lo <= ord(c) <= hi for lo, hi in X_LIGHT_RANGES) else 2 for c in rest)


def fits_bluesky(text):
    return bluesky_length(text) <= BLUESKY_LIMIT and len(text.encode('utf-8')) <= BLUESKY_BYTES


def fits_x(text):
    return x_length(text) <= X_LIMIT


# ---------- composition ----------

def candidates(summary, stand, link):
    """Texts from longest to shortest; the sentence itself is never cut."""
    return [f'{summary}\n\n{stand}\n{CREDITS[0]}\n{link}',
            f'{summary}\n\n{CREDITS[0]}\n{link}',
            f'{summary}\n\n{CREDITS[1]}\n{link}']


def pick(texts, fits):
    """(1-based candidate number, text) of the first text that fits, else (None, None)."""
    return next(((n, t) for n, t in enumerate(texts, 1) if fits(t)), (None, None))


def compose_texts(summary, weeks):
    """Post texts and alt text for a Wochensatz and the newest week per source."""
    stand = 'Datenstand: ' + ' · '.join(f'{k} {kw(d)}' for k, d in weeks.items())
    n_b, bluesky = pick(candidates(summary, stand, LINK_BLUESKY), fits_bluesky)
    n_x, x = pick(candidates(summary, stand, LINK_X), fits_x)
    alt = (f'Vorschaubild von virenradar.at. {summary} Karte von Österreich: SARS-CoV-2-Trend im '
           'Abwasser je Kläranlage als farbige Punkte (sinkt, stabil, steigt, steigt stark, niedrig, '
           f'keine Daten). {stand}. Quellen: AGES (Abwasser), MedUni Wien (Sentinel), Dachverband '
           'der Sozialversicherungsträger (SARI, CC BY 4.0).')
    text = {k: v for k, v in (('bluesky', bluesky), ('x', x)) if v}
    return {'text': text, 'candidate': {'bluesky': n_b, 'x': n_x}, 'alt': alt}


def link_facet(text):
    """Link facet over the last 'virenradar.at', in UTF-8 byte offsets."""
    i = text.rindex(LINK_BLUESKY)
    start = len(text[:i].encode('utf-8'))
    return {'index': {'byteStart': start, 'byteEnd': start + len(LINK_BLUESKY.encode('utf-8'))},
            'features': [{'$type': 'app.bsky.richtext.facet#link', 'uri': SITE_URL}]}


def png_info(png):
    """Size, SHA-256 and IHDR dimensions of PNG bytes; ValueError if not a PNG."""
    if png[:8] != PNG_MAGIC or png[12:16] != b'IHDR':
        raise ValueError('not a PNG')
    width, height = struct.unpack('>II', png[16:24])
    return {'path': OG_FILE, 'sha256': hashlib.sha256(png).hexdigest(), 'bytes': len(png),
            'width': width, 'height': height}


# ---------- decision ----------

def abwasser_week(entry_id):
    """'2026-W50' from a feed entry id, or None."""
    m = ABWASSER_RE.search(entry_id)
    return m.group(1) if m else None


def post_target(entries):
    """The post id and its time for the newest Abwasser week: the id changes only
    when the Abwasser week moves, the time is the oldest feed entry with that
    week, so a later Sentinel/SARI-only entry neither reposts nor extends the
    72-hour window. None when the newest entry has no Abwasser week."""
    week = abwasser_week(entries[0]['id'])
    if not week:
        return None
    updated = entries[0]['updated']
    for e in entries[1:]:
        if abwasser_week(e['id']) != week:
            break
        updated = e['updated']
    return {'id': POST_ID_PREFIX + week, 'updated': updated}


def parse_time(stamp):
    return dt.datetime.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=dt.timezone.utc)


def decide(posted, entry, configured, post_current, now):
    """What to do for Bluesky: 'not-configured', 'baseline', 'done', 'skipped-old' or 'post'.

    `entry` is the post target ({id, updated}). The first run with credentials
    records it without posting; a failed post is retried while it is younger
    than 72 hours; --post-current forces it unless it was already posted."""
    if not configured:
        return 'not-configured'
    same = bool(posted) and posted.get('id') == entry['id']
    status = posted.get('status') if posted else None
    if same and status == 'posted':
        return 'done'
    if post_current:
        return 'post'
    if same and status != 'failed':
        return 'done'
    if not posted:
        return 'baseline'
    if now - parse_time(entry['updated']) > MAX_AGE:
        return 'skipped-old'
    return 'post'


# ---------- Bluesky ----------

class PostError(Exception):
    def __init__(self, step, status, error):
        super().__init__(f'{step}: HTTP {status} {error}')
        self.step, self.status, self.error = step, status, error


def request(step, method, url, *, body=None, data=None, content_type=None, token=None):
    """One XRPC call; returns the JSON answer. On failure raises PostError with
    only the HTTP status and the JSON `error` field, never headers or bodies."""
    headers = {}
    if body is not None:
        data, content_type = json.dumps(body).encode('utf-8'), 'application/json'
    if content_type:
        headers['Content-Type'] = content_type
    if token:
        headers['Authorization'] = f'Bearer {token}'
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read() or b'{}')
    except urllib.error.HTTPError as e:
        try:
            answer = json.loads(e.read())
            error = answer.get('error') if isinstance(answer, dict) else ''
        except (ValueError, OSError, http.client.HTTPException):
            error = ''
        # Only a short token from the server reaches the log
        raise PostError(step, e.code, re.sub(r'[^\w.-]', '', str(error or ''))[:64]) from None
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
        raise PostError(step, '-', type(e).__name__) from None


def post_bluesky(handle, password, text, alt, png, image, now, call=request):
    """Post text with og.png and a link facet; returns the record's at:// URI."""
    if len(png) > MAX_IMAGE_BYTES:
        raise PostError('image', '-', f'{len(png)} bytes > {MAX_IMAGE_BYTES}')
    xrpc = f'{PDS}/xrpc/'
    session = call('createSession', 'POST', xrpc + 'com.atproto.server.createSession',
                   body={'identifier': handle, 'password': password})
    token, did = session['accessJwt'], session['did']
    # Backstop for a post whose answer or state push got lost: the same text
    # among the newest records counts as posted
    try:
        recent = call('listRecords', 'GET', xrpc + 'com.atproto.repo.listRecords?'
                      + urllib.parse.urlencode({'repo': did, 'collection': 'app.bsky.feed.post', 'limit': 10}),
                      token=token)
        for rec in recent.get('records') or []:
            if (rec.get('value') or {}).get('text') == text and rec.get('uri'):
                return rec['uri']
    except PostError as e:
        print(f'Bluesky: duplicate check failed ({e}), posting anyway')
    blob = call('uploadBlob', 'POST', xrpc + 'com.atproto.repo.uploadBlob',
                data=png, content_type='image/png', token=token)['blob']
    record = {
        '$type': 'app.bsky.feed.post',
        'text': text,
        'createdAt': now.strftime('%Y-%m-%dT%H:%M:%S.000Z'),
        'langs': ['de'],
        'facets': [link_facet(text)],
        'embed': {'$type': 'app.bsky.embed.images',
                  'images': [{'alt': alt, 'image': blob,
                              'aspectRatio': {'width': image['width'], 'height': image['height']}}]},
    }
    created = call('createRecord', 'POST', xrpc + 'com.atproto.repo.createRecord',
                   body={'repo': did, 'collection': 'app.bsky.feed.post', 'record': record}, token=token)
    return created['uri']


# ---------- main ----------

def summary_line(line):
    path = os.environ.get('GITHUB_STEP_SUMMARY')
    if path:
        with open(path, 'a', encoding='utf-8') as f:
            f.write(line + '\n')


def load_social(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def ruler(title):
    return f'---- {title} ' + '-' * max(4, 60 - len(title))


def print_dry_run(social, composed, decision):
    print(f"Entry:    {social['id']}")
    print(f"Updated:  {social['updated']}")
    print(f"Post id:  {social['post_id']} (since {social['post_updated']})")
    print(f'Bluesky:  {decision}')
    for platform in ('bluesky', 'x'):
        text = social['text'].get(platform)
        print(ruler(f"text.{platform} (candidate {composed['candidate'][platform]})"))
        if not text:
            print('(no candidate fits; this platform would be skipped)')
            continue
        print(text)
        print(ruler('end'))
        if platform == 'bluesky':
            facet = link_facet(text)['index']
            print(f'Length:   {bluesky_length(text)}/{BLUESKY_LIMIT} graphemes, '
                  f"{len(text.encode('utf-8'))}/{BLUESKY_BYTES} bytes")
            sel = text.encode('utf-8')[facet['byteStart']:facet['byteEnd']].decode('utf-8')
            print(f"Facet:    bytes {facet['byteStart']}–{facet['byteEnd']} -> {sel!r} -> {SITE_URL}")
        else:
            print(f'Length:   {x_length(text)}/{X_LIMIT} weighted (URL counted as {X_URL_LENGTH})')
    print(ruler('alt'))
    print(social['alt'])
    print(f"Length:   {len(social['alt'])}/{ALT_LIMIT}")
    img = social['image']
    print(ruler('image'))
    print(f"{img['path']}: {img['bytes']} bytes, {img['width']}×{img['height']}, sha256 {img['sha256']}")


def run(data_dir, dry_run=False, post_current=False, env=None, now=None, call=request):
    """The whole step; returns 0 unless the script itself is broken."""
    env = os.environ if env is None else env
    now = now or dt.datetime.now(dt.timezone.utc)
    data_dir = Path(data_dir)
    entries = read_entries(data_dir / FEED_FILE)
    og = data_dir / OG_FILE
    if not entries:
        print('Social: no feed entry, nothing to do')
        return 0
    if not og.exists():
        print('Social: og.png missing, nothing to do')
        return 0
    summary = week_summary(data_dir)
    if not summary:
        print('Social: no Wochensatz, nothing to do')
        return 0
    target = post_target(entries)
    if not target:
        print('Social: newest entry has no Abwasser week, nothing to do')
        return 0
    entry = entries[0]
    png = og.read_bytes()
    composed = compose_texts(summary, newest_weeks(data_dir))
    path = data_dir / SOCIAL_FILE
    old = load_social(path)
    posted = dict(old.get('posted') or {})
    social = {'id': entry['id'], 'updated': entry['updated'],
              'post_id': target['id'], 'post_updated': target['updated'], 'image': png_info(png),
              'alt': composed['alt'], 'text': composed['text']}
    for platform in ('bluesky', 'x'):
        if platform not in composed['text']:
            print(f'::warning title=Post text too long::{platform}: no candidate fits the limit')

    handle, password = env.get('BLUESKY_HANDLE', ''), env.get('BLUESKY_APP_PASSWORD', '')
    decision = decide(posted.get('bluesky'), target, bool(handle and password), post_current, now)
    if decision == 'post' and 'bluesky' not in composed['text']:
        decision = 'no-text'
    if dry_run:
        social['posted'] = posted
        print_dry_run(social, composed, decision)
        return 0

    if decision == 'not-configured':
        print('Bluesky: not configured')
    elif decision == 'done':
        print(f"Bluesky: entry already handled ({posted['bluesky'].get('status')})")
    elif decision in ('baseline', 'skipped-old'):
        posted['bluesky'] = {'id': target['id'], 'status': decision}
        print(f'Bluesky: {decision}, nothing posted')
    elif decision == 'no-text':
        print('Bluesky: no text fits, nothing posted')
    else:
        try:
            uri = post_bluesky(handle, password, composed['text']['bluesky'], composed['alt'],
                               png, social['image'], now, call)
        except Exception as e:  # noqa: BLE001 - a failed post must never lose the texts
            reason = str(e) if isinstance(e, PostError) else type(e).__name__
            # Recorded, so the next run retries this entry (within 72 hours) instead of baselining
            posted['bluesky'] = {'id': target['id'], 'status': 'failed'}
            print(f'::warning title=Bluesky post failed::{reason}')
            summary_line(f'Bluesky: post failed, retried next run ({reason})')
        else:
            posted['bluesky'] = {'id': target['id'], 'status': 'posted', 'uri': uri}
            print(f'Bluesky: posted {uri}')
            summary_line(f'Bluesky: posted {uri}')

    if posted:
        social['posted'] = posted
    text = json.dumps(social, ensure_ascii=False, indent=2) + '\n'
    if not path.exists() or path.read_text(encoding='utf-8') != text:
        path.write_text(text, encoding='utf-8')
        print(f'Social: {SOCIAL_FILE} written')
    else:
        print(f'Social: {SOCIAL_FILE} unchanged')
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--data-dir', required=True, type=Path, help='checkout of the data branch')
    ap.add_argument('--dry-run', action='store_true', help='print what would be posted; no network, no file write')
    ap.add_argument('--post-current', action='store_true',
                    help='post the current Abwasser week even on the first run or when it is older than 72 hours')
    a = ap.parse_args(argv)
    return run(a.data_dir, a.dry_run, a.post_current)


if __name__ == '__main__':
    sys.exit(main())
