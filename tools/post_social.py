#!/usr/bin/env python3
"""Post texts for a new data state (social.json on the data branch) and the Bluesky and Instagram posts and story.

Runs after the data push. Composes, from the newest feed entry, the same
Wochensatz as feed.xml and og.png (build_feed.week_summary) and a Sentinel and
a SARI sentence with the glance card's numbers (build_feed.sentinel_facts,
sari_facts), one post text per platform plus the image's alt text, and writes
them to social.json. With the secrets BLUESKY_HANDLE and BLUESKY_APP_PASSWORD
it also posts the newest entry to Bluesky (og.png); with INSTAGRAM_ACCESS_TOKEN
and INSTAGRAM_USER_ID to Instagram (ig.jpg, fetched by Meta from the
commit-pinned raw URL of the data branch, `--data-rev`) and, with the same
secrets, an Instagram story (ig_story.jpg, no caption). Each platform keeps its
own state in `posted`, so one never reposts because of the other. A post goes
out only when the Abwasser week moves (`post_id`): one post per Abwasser week,
so a Sentinel- or SARI-only entry changes the stored texts but posts nothing.
While the newest feed entry's Abwasser week differs from the data's (the feed
skips a run whose og.png failed, or AGES withdrew a week), nothing is written
or posted.
Nothing in social.json depends on the run time, so a run without a new entry
leaves the file byte for byte unchanged.

Instagram goes through the Instagram API with Unified Login on graph.facebook.com
with a system-user access token that does not expire; an invalid, expired or
revoked token shows as its own warning. `--platform` runs one platform only:
the workflow posts each in its own step and pushes social.json after each, so
a later platform can never touch the state of an earlier one.

`text.x` and `x_thread` (reply texts for a thread under it, with the Sentinel
and SARI sentences text.x had no room for) are kept for a job outside this
repository; nothing here posts to X.

A fresh carousel (build_carousel, carousel/ on the data branch) is listed in
social.json as `images` (X/Bluesky) and `images_instagram`, with an alt text
per slide; carousel_sets checks it in isolation, so a broken set only means
the single image. The repository variable SOCIAL_CAROUSEL (a comma list of
bluesky, instagram, story) lets a platform post its set instead of the single image;
--probe-instagram-carousel creates the Instagram containers without publishing.
The story video (carousel/story.mp4, made once per Abwasser week) is listed as
`video_instagram_story` when it was made for this week; with `story` in the
switch the story posts it instead of ig_story.jpg. --probe-instagram-story-video
creates a story video container from each host without publishing.

Usage: python3 tools/post_social.py --data-dir <checkout of the data branch> [--data-rev <sha>]
       [--dry-run] [--post-current] [--platform <name>] [--push-state]
       python3 tools/post_social.py --data-dir <...> --data-rev <sha> --probe-instagram-carousel
       python3 tools/post_social.py --data-dir <...> --data-rev <sha> --probe-instagram-story-video
"""

import argparse
import datetime as dt
import hashlib
import http.client
import json
import os
import re
import struct
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from build_feed import (FEED_FILE, glance_facts, kw, newest_weeks, read_entries, sari_sentence, sentinel_sentence,
                        week_key, week_summary)

SOCIAL_FILE = 'social.json'
OG_FILE = 'og.png'
SITE_URL = 'https://virenradar.at/'
LINK_BLUESKY = 'virenradar.at'          # shown text; the link facet carries SITE_URL
LINK_X = 'https://virenradar.at'        # X counts any URL as 23
CREDITS = ('Quellen: AGES, MedUni Wien, Dachverband der SV-Träger',
           'Quellen: AGES, MedUni Wien, DVSV')
X_HASHTAGS = '#SARSCoV2 #Österreich'  # once per X post: head if it fits, else last reply, else none
THREAD_CREDITS = {'sentinel': 'MedUni Wien', 'sari': 'DVSV'}  # credit per sentence in an X reply
BLUESKY_LIMIT = 300                     # graphemes (app.bsky.feed.post)
BLUESKY_BYTES = 3000
X_LIMIT = 280                           # weighted characters
X_URL_LENGTH = 23
# twitter-text v3: code points in these ranges weigh 1, all others 2
X_LIGHT_RANGES = ((0, 4351), (8192, 8205), (8208, 8223), (8242, 8247))
# Looser than twitter-text: assumes no bare domain in the text and the link as its last token
URL_RE = re.compile(r'https?://\S+')
ALT_LIMIT = 1000                        # X's alt text limit; Bluesky allows more
MAX_IMAGE_BYTES = 1_000_000             # Bluesky's documented blob limit for images
PNG_MAGIC = b'\x89PNG\r\n\x1a\n'
MAX_AGE = dt.timedelta(hours=72)
TIMEOUT = 30
PDS = 'https://bsky.social'
TID_CHARS = '234567abcdefghijklmnopqrstuvwxyz'  # atproto's base32-sortable alphabet
ABWASSER_RE = re.compile(r'Abwasser-(\d{4}-W\d{2})')
POST_ID_PREFIX = 'tag:virenradar.at,2026:post/Abwasser-'
TEXTS = ('bluesky', 'x', 'instagram')   # post texts in social.json
# Platforms posted to, in this order; the story is a platform of its own (posted.instagram_story)
PLATFORMS = {'bluesky': 'Bluesky', 'instagram': 'Instagram', 'instagram_story': 'Instagram story'}
TOKEN_INVALID_RE = re.compile(r'-190(-|$)')  # Graph OAuthException code 190: token invalid, expired or revoked
# Graph error codes for a temporary condition or rate limit (Graph API error handling docs);
# the carousel probe never reads them as a refusal
GRAPH_TRANSIENT_CODES = {1, 2, 4, 17, 32, 341, 613}
# Graph (code, error_subcode) pairs Meta lists as a definitive refusal of the media (Instagram Graph
# API error codes): 36000/2207004 image too large, 36003/2207009 aspect ratio not supported. Only these
# count as `refused` (error_class); every other Graph error, the temporary ones Meta also sends as
# HTTP 400 (-1/2207001, 24/2207008, 9007/2207027) included, is `unknown`.
IG_REFUSED = {(36000, 2207004), (36003, 2207009)}
XRPC_STEPS = ('createSession', 'listRecords', 'getRecord', 'uploadBlob', 'createRecord')  # Bluesky's calls
# getRecord's answer for a key without a record: HTTP 400 with this token (the lexicon's error
# name; the exact answer is unverified, see CLAUDE.md). Any other failure of the check fails closed.
RECORD_NOT_FOUND = 'RecordNotFound'
# Code 10 (a generic permission error) on creating a story container; one unofficial report
# ties it to Creator accounts ("not an Instagram Business"), see CLAUDE.md
STORY_REFUSED_RE = re.compile(r'createContainer: HTTP \d+ OAuthException-10(-|$)')
# Warning titles: no commas, which end a title in a workflow command
STORY_REFUSED_TITLE = ('Instagram story refused (code 10) – possibly a Creator account; '
                       'check CLAUDE.md before changing the account type')
STORY_CHECK_TITLE = 'Instagram story /stories check refused – story cannot post until resolved; see CLAUDE.md'
FEED_WEEK_TITLE = 'Feed and data weeks differ'
FUTURE_WEEK_TITLE = 'Abwasser week in the future – nothing posted; see CLAUDE.md'
STATE_TITLE = 'social.json damaged – nothing posted until repaired; see CLAUDE.md'
# Graph 200/5258005: Meta blocked the whole app until the owner confirms the developer account
IG_BLOCKED_TITLE = 'Instagram app blocked by Meta (200-5258005) – see CLAUDE.md'
# The container of an earlier attempt neither published nor known not to be
IG_UNRESOLVED_TITLE = 'Instagram outcome unresolved – nothing posted until settled; see CLAUDE.md'
COMMIT_RE = re.compile(r'[0-9a-f]{40}')  # a data commit, the only --data-rev the story video takes
IG_STORY_UNRESOLVED_TITLE = 'Instagram story outcome unresolved – nothing posted until settled; see CLAUDE.md'
# A story video reached media_publish with an unknown outcome and is no longer posted this run
STORY_HELD_TITLE = 'Instagram story video outcome unknown – not switching to the image; see CLAUDE.md'

# Instagram API with Unified Login: Facebook Graph, system-user token, no Facebook Page.
# Pinned version: an unversioned call uses the app's default version. A version expires
# about two years after its successor's release; calls to it are then forwarded to the
# oldest available one, so raise this in time (Graph API changelog).
IG_FILE = 'ig.jpg'
IG_STORY_FILE = 'ig_story.jpg'
IG_IMAGES = {'instagram': IG_FILE, 'instagram_story': IG_STORY_FILE}  # image per Instagram platform
CAROUSEL_KEYS = {'xb': 'images', 'ig': 'images_instagram'}  # social.json key per carousel set
CAROUSEL_SWITCH = 'SOCIAL_CAROUSEL'     # env: comma list of the platforms that post their carousel set
IG_STORY_VIDEO_KEY = 'video_instagram_story'  # social.json key of the story video
# social.json key of the set (or video) a platform posts
CAROUSEL_SETS = {'bluesky': 'images', 'instagram': 'images_instagram', 'instagram_story': IG_STORY_VIDEO_KEY}
CAROUSEL_OFF = {'off', 'none'}          # SOCIAL_CAROUSEL keywords: no carousel on any platform
CAROUSEL_ALIASES = {'story': 'instagram_story'}  # SOCIAL_CAROUSEL names that stand for a platform
IG_GRAPH = 'https://graph.facebook.com/v27.0'
IG_USER_ID_RE = re.compile(r'[0-9]{5,25}')  # goes into URL paths: ASCII digits only
IG_CAPTION_LIMIT = 2200                 # characters
IG_MAX_HASHTAGS = 5                     # Instagram's newer per-post cap; the API reference still says 30
IG_MAX_IMAGE_BYTES = 8_000_000
IG_MAX_VIDEO_BYTES = 4_000_000          # build_carousel.STORY_MAX_BYTES (Meta allows 100 MB)
IG_HASHTAGS = '#Abwassermonitoring #SARSCoV2 #Influenza #RSV #Österreich'
IG_CREDITS = ('Quellen: AGES (Abwasser), MedUni Wien (Sentinel), '
              'Dachverband der Sozialversicherungsträger (SARI)')
IG_POLL = (6, 10)                       # container status: tries, seconds apart
IG_IMAGE_TRIES = (3, 20)                # image URL check: tries, seconds apart
IG_CAROUSEL_BUDGET = 240                # seconds for the carousel's URL checks, containers and polls
# What the Graph API takes for a carousel, from the probe (run 50177707362, 2026-12-17): "Probe result:
# IG_CHILD_ALT = True, IG_CHILDREN = 'array'; child status checks [1, 1, 1, 1], parent 2; nothing published"
IG_CHILD_ALT = True                     # alt_text on each child container
IG_CHILDREN = 'array'                   # the parent's `children` as a JSON array ('comma': a comma string)
IG_STORY_VIDEO_BUDGET = 300             # seconds for the story video's URL check, container and polls
IG_STORY_PROBE_BUDGET = 480             # seconds for the story video probe on both hosts
CONTAINER_ID_RE = re.compile(r'\w{1,64}', re.ASCII)  # a stored container id goes into a URL path
STATE_PUSH_TIMEOUT = 60                 # seconds for committing and pushing the write-ahead state
PROBE_CAPTION = 'virenradar.at: Test eines Karussells, wird nicht veröffentlicht.'
JPEG_MAGIC = b'\xff\xd8\xff'
# Pinned to the data commit: the branch URL is cached for five minutes and
# could hand Meta last week's image right after the push
IG_IMAGE_URL = 'https://raw.githubusercontent.com/{repo}/{rev}/{file}'
DEFAULT_REPO = 'pasrom/wastewater'
# Where Meta fetches the story video, both pinned to the data commit, and the content types each
# serves it with: raw.githubusercontent.com answers application/octet-stream (with nosniff),
# jsDelivr video/mp4. Meta's docs name no content type; IG_VIDEO_HOST is the host the probe
# (--probe-instagram-story-video) found accepted. Not probed yet: raw, its first choice.
IG_VIDEO_URLS = {'raw': IG_IMAGE_URL, 'jsdelivr': 'https://cdn.jsdelivr.net/gh/{repo}@{rev}/{file}'}
IG_VIDEO_TYPES = {'raw': ('application/octet-stream', 'video/mp4'), 'jsdelivr': ('video/mp4',)}
IG_VIDEO_HOST = 'raw'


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


def fits_instagram(text):
    return len(text) <= IG_CAPTION_LIMIT and text.count('#') <= IG_MAX_HASHTAGS


def normalise(text):
    """NFC with whitespace collapsed: a platform may normalise a stored text,
    which must not defeat the duplicate check."""
    return ' '.join(unicodedata.normalize('NFC', text or '').split())


def same_text(a, b):
    """Equal after normalise()."""
    return bool(a) and normalise(a) == normalise(b)


def head_of(text):
    """The first paragraph of a post text, its Wochensatz, after normalise()."""
    return normalise(text.split('\n\n')[0])


def same_post(remote, text, heads=()):
    """Whether a stored post is this week's: the same text, or one that starts
    with the same Wochensatz (the first paragraph) or with one in `heads`, the
    Wochensätze of this week's earlier attempts (kept in the state). The
    Sentinel and SARI sentences after it can change between a post whose
    answer got lost and the retry, and so can the Wochensatz itself (revised
    Abwasser data); the Wochensatz names its Abwasser week, so another week's
    post never matches. A revised Wochensatz after a lost state push loses the
    stored heads too; Bluesky's record key (week_rkey) and Instagram's pushed
    write-ahead cover that."""
    if same_text(remote, text):
        return True
    remote = normalise(remote)
    return any(h and remote.startswith(h + ' ') for h in (head_of(text), *heads))


# ---------- composition ----------

def candidates(summary, stand, sentinel=None, sari=None, link=LINK_BLUESKY):
    """Post texts from longest to shortest, one ladder for Bluesky and X (`link`).
    The Wochensatz comes first and no sentence is ever cut: first the Sentinel
    sentence loses its 'am häufigsten' tail, then the SARI sentence goes (its
    week is the oldest), then the Sentinel one; the Datenstand line only stands
    where no sentence does, since its SARI week would differ from the
    sentence's final week."""
    sari_text = sari and sari_sentence(sari)
    blocks = []
    if sentinel:
        short = sentinel_sentence(sentinel, tail=False)
        blocks = [(sentinel_sentence(sentinel), sari_text), (short, sari_text), (short,)]
    elif sari:
        blocks = [(sari_text,)]
    texts = ['\n'.join(filter(None, b)) for b in blocks]
    texts = [f'{summary}\n\n{t}\n\n{CREDITS[1]}\n{link}' for t in texts] + [
        f'{summary}\n\n{stand}\n{CREDITS[0]}\n{link}',
        f'{summary}\n\n{CREDITS[0]}\n{link}',
        f'{summary}\n\n{CREDITS[1]}\n{link}']
    return list(dict.fromkeys(texts))  # without a tail or SARI, some rungs coincide


def pick(texts, fits):
    """(1-based candidate number, text) of the first text that fits, else (None, None)."""
    return next(((n, t) for n, t in enumerate(texts, 1) if fits(t)), (None, None))


def x_thread(x, sentinel=None, sari=None):
    """Reply texts for a thread under text.x: the Sentinel and SARI sentences
    x has no room for, whole and in the ladder's wording (Sentinel with its 'am
    häufigsten' tail), with their own credit and no link; [] when x kept every
    sentence. A tail dropped alone makes no reply: the sentence itself is there."""
    if not x:
        return []
    lines = x.split('\n')
    missing = []
    if sentinel and not {sentinel_sentence(sentinel), sentinel_sentence(sentinel, tail=False)} & set(lines):
        missing.append(('sentinel', sentinel_sentence(sentinel)))
    if sari and sari_sentence(sari) not in lines:
        missing.append(('sari', sari_sentence(sari)))
    if not missing:
        return []
    names = [THREAD_CREDITS[k] for k, _ in missing]
    body = '\n'.join(t for _, t in missing)
    credit = ('Quellen: ' if len(names) > 1 else 'Quelle: ') + ', '.join(names)
    for text in (f'{body}\n\n{credit}', body):
        if fits_x(text):
            return [text]
    print(f'::warning title=X thread too long::{x_length(body)}/{X_LIMIT} weighted without credit; no thread')
    return []


def x_hashtags(x, thread):
    """text.x and x_thread with X_HASHTAGS added once: on its own line before
    the link in x when that still fits, else as the last reply's last paragraph
    when that fits, else nowhere. The rung and the thread are chosen before, so
    the hashtags never push a sentence into the thread."""
    if not x or '\n' not in x:
        return x, thread
    body, link = x.rsplit('\n', 1)
    tagged = f'{body}\n{X_HASHTAGS}\n{link}'
    if fits_x(tagged):
        return tagged, thread
    if thread and fits_x(reply := f'{thread[-1]}\n\n{X_HASHTAGS}'):
        return x, thread[:-1] + [reply]
    return x, thread


def compose_texts(summary, weeks, sentinel=None, sari=None):
    """Post texts and alt text for a Wochensatz, the newest week per source and
    the glance card's Sentinel and SARI facts (build_feed; None leaves a sentence out)."""
    stand = 'Datenstand: ' + ' · '.join(f'{k} {kw(d)}' for k, d in weeks.items())
    n_b, bluesky = pick(candidates(summary, stand, sentinel, sari), fits_bluesky)
    n_x, x = pick(candidates(summary, stand, sentinel, sari, LINK_X), fits_x)
    x, thread = x_hashtags(x, x_thread(x, sentinel, sari))
    alt = (f'Grafik von virenradar.at. {summary} Karte von Österreich: SARS-CoV-2-Trend im '
           'Abwasser je Kläranlage als farbige Punkte (sinkt, stabil, steigt, steigt stark, niedrig, '
           f'keine Daten). {stand}. Quellen: AGES (Abwasser), MedUni Wien (Sentinel), Dachverband '
           'der Sozialversicherungsträger (SARI, CC BY 4.0).')
    # Links in captions are not clickable, hence the pointer to the profile
    ending = f'{IG_CREDITS}\n\nAlle Kurven und Karten auf virenradar.at (Link im Profil)\n\n{IG_HASHTAGS}'
    sentences = [t for t in (sentinel and sentinel_sentence(sentinel, long=True),
                             sari and sari_sentence(sari, long=True)) if t]
    # The image shows the Datenstand, so a caption with a sentence leaves it out
    captions = [f'{summary}\n\n' + '\n'.join(sentences) + f'\n\n{ending}'] if sentences else []
    captions.append(f'{summary}\n\n{stand}\n{ending}')
    n_i, instagram = pick(captions, fits_instagram)
    picked = dict(zip(TEXTS, ((n_b, bluesky), (n_x, x), (n_i, instagram))))
    return {'text': {k: t for k, (_, t) in picked.items() if t},
            'candidate': {k: n for k, (n, _) in picked.items()}, 'alt': alt,
            'x_thread': thread}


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


def carousel_sets(data_dir, summary, facts):
    """{'images': [...], 'images_instagram': [...]} for the usable carousel sets
    (build_carousel), each a list of four {path, sha256, bytes, width, height,
    alt}; {} for a set that is missing, not fresh or off its manifest in any
    way. Everything carousel-related happens in here, isolated: any error
    gives a warning with the exception type only and {}, so the single image
    and the texts never depend on it. build_carousel is imported here, not at
    the top, and only its standard-library part runs."""
    try:
        import build_carousel as bc
        data = bc.slide_data(data_dir)
        if data is None:
            return {}
        folder = Path(data_dir) / bc.CAROUSEL_DIR
        manifest = bc.fresh_manifest(folder, bc.fingerprint(data))
        if not manifest:
            print('Carousel: no set for this data state, single image')
            return {}
        alts = bc.alt_texts(data, summary, facts['sentinel'], facts['sari'])
        if len(alts) != bc.SLIDES or any(not a or len(a) > ALT_LIMIT for a in alts):
            raise ValueError('alt text missing or too long')
        out = {}
        for name, key in CAROUSEL_KEYS.items():
            if bc.set_problems(folder, manifest, name):
                print(f'Carousel: {name} set unusable, single image')
                continue
            files = [f for f in manifest['files'] if f['path'] in bc.set_paths(name)]
            out[key] = [{k: f[k] for k in ('path', 'sha256', 'bytes', 'width', 'height')} | {'alt': alt}
                        for f, alt in zip(files, alts)]
        return out
    except Exception as e:  # noqa: BLE001 - the carousel must never cost the post
        print(f'::warning title=Carousel unavailable::{type(e).__name__}')
        return {}


def story_video(data_dir, week):
    """{'video_instagram_story': {path, sha256, bytes, width, height, duration}} when
    carousel/story.mp4 was made for this Abwasser week, verifies, and was made from the
    ig set fresh for this data (build_carousel's usable_story), else {}. Isolated like
    carousel_sets: any error is a warning with the exception type only and {}, the
    image story."""
    try:
        import build_carousel as bc
        story = bc.usable_story(data_dir, week)
        if not story:
            print('Story video: none for this Abwasser week, image story')
            return {}
        return {IG_STORY_VIDEO_KEY: dict(story['file'])}
    except Exception as e:  # noqa: BLE001 - the video must never cost the post
        print(f'::warning title=Story video unavailable::{type(e).__name__}')
        return {}


def carousel_switch(env):
    """The platforms SOCIAL_CAROUSEL names (of CAROUSEL_SETS, `story` for the
    story video; case and spaces ignored); unset or empty: none. `off` or
    `none` anywhere in the list turns every carousel off: a manual run's
    `carousel: off` sets it, since an empty value in a workflow expression
    would fall through to the variable."""
    names = {p.strip().lower() for p in env.get(CAROUSEL_SWITCH, '').split(',')}
    # Only the alias names an aliased platform: `instagram_story` itself enables nothing
    names = {CAROUSEL_ALIASES.get(n, n) for n in names if n not in CAROUSEL_ALIASES.values()}
    return set() if names & CAROUSEL_OFF else names & set(CAROUSEL_SETS)


def carousel_files(data_dir, listed, check, count=4, what='Carousel: set'):
    """[(bytes, listing)] of a listed set's `count` files when each matches its
    listed sha256 and bytes and passes `check` (type and byte limit); None,
    with a log line, for anything else, so the post takes the single image."""
    try:
        if not isinstance(listed, list) or len(listed) != count:
            raise ValueError(f'not {count} files')
        files = []
        for f in listed:
            blob = (Path(data_dir) / f['path']).read_bytes()
            if len(blob) != f['bytes'] or hashlib.sha256(blob).hexdigest() != f['sha256']:
                raise ValueError('file differs from its listing')
            check(blob)
            files.append((blob, f))
        return files
    except (OSError, ValueError, KeyError, TypeError, PostError) as e:
        print(f'{what} unusable ({type(e).__name__}), single image')
        return None


def video_file(data_dir, listed):
    """(bytes, listing) of the listed story video as carousel_files checks a set; None
    for anything else, and the story takes ig_story.jpg."""
    files = carousel_files(data_dir, [listed], check_mp4, 1, 'Story video')
    return files and files[0]


def jpeg_info(jpeg, path):
    """Path, SHA-256 and size of an Instagram image; check_jpeg checks it is a JPEG."""
    return {'path': path, 'sha256': hashlib.sha256(jpeg).hexdigest(), 'bytes': len(jpeg)}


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


POST_ID_RE = re.compile(re.escape(POST_ID_PREFIX) + r'([0-9]{4})-W([0-9]{2})')
FUTURE_WEEK = dt.timedelta(days=14)     # a post id whose week starts later than this after the run is refused


def week_monday(post_id):
    """Monday of a post id's Abwasser week; None for anything that is not a
    canonical post id (POST_ID_PREFIX + YYYY-Www, a valid ISO week)."""
    m = POST_ID_RE.fullmatch(post_id) if isinstance(post_id, str) else None
    try:
        return dt.date.fromisocalendar(int(m[1]), int(m[2]), 1) if m else None
    except ValueError:
        return None


def week_rkey(post_id):
    """The Bluesky record key of a post id: a TID (atproto: 53 bits of
    microseconds since the epoch and a 10-bit clock id, 13 characters of
    TID_CHARS) for Monday 00:00 UTC of its Abwasser week, clock id 0. It
    depends on the post id alone, and a repository holds one record per key,
    so a week can never get a second post, whatever got lost in between."""
    year, week = map(int, abwasser_week(post_id).split('-W'))
    monday = dt.datetime.combine(dt.date.fromisocalendar(year, week, 1), dt.time(), dt.timezone.utc)
    value = int(monday.timestamp()) * 1_000_000 << 10
    return ''.join(TID_CHARS[(value >> 5 * i) & 31] for i in reversed(range(13)))


def parse_time(stamp):
    return dt.datetime.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=dt.timezone.utc)


HISTORY = 12  # post ids a platform keeps in `history`


def posted_ids(state):
    """The post ids a platform has posted, oldest first, at most HISTORY: its
    `history` (carried from post id to post id) and its current id when posted.
    So a state of the shape before `history` seeds it with its own id."""
    if not state:
        return []
    ids = list(state.get('history') or [])
    if state.get('status') == 'posted' and state.get('id') not in ids:
        ids.append(state['id'])
    return ids[-HISTORY:]


def history(state):
    """`history` for the state that follows `state` on a platform: posted_ids(state), if any."""
    ids = posted_ids(state)
    return {'history': ids} if ids else {}


def decide(posted, entry, configured, post_current, now):
    """What to do on one platform: 'not-configured', 'baseline', 'done', 'backwards', 'skipped-old' or 'post'.

    `posted` is that platform's entry in social.json's `posted`, `entry` the
    post target ({id, updated}). The first run with credentials
    records it without posting; a failed post is retried while it is younger
    than 72 hours; --post-current forces it unless it was already posted.
    A post id the platform has posted (posted_ids) is done, also when it
    returns after a later week (AGES withdrew that one) with a fresh feed entry;
    a week older than the newest the platform has handled (posted or its
    current state) is 'backwards' and never posted, also under --post-current."""
    if not configured:
        return 'not-configured'
    ids = posted_ids(posted)
    if entry['id'] in ids:
        return 'done'
    handled = [w for w in map(abwasser_week, ids + [posted['id']] if posted else ids) if w]
    if handled and abwasser_week(entry['id']) < max(handled):
        return 'backwards'
    same = bool(posted) and posted.get('id') == entry['id']
    status = posted.get('status') if posted else None
    if post_current:
        return 'post'
    if same and status != 'failed':
        return 'done'
    if not posted:
        return 'baseline'
    if now - parse_time(entry['updated']) > MAX_AGE:
        return 'skipped-old'
    return 'post'


# ---------- HTTP ----------

PUBLISH_STEPS = ('createRecord', 'mediaPublish')  # the calls that publish a post


class PostError(Exception):
    """A failed call: step, HTTP status ('-' without an answer) and a short
    error token. `uncertain` is true at a call that publishes unless
    error_class() calls the failure `refused`: only a listed refusal is known
    to have published nothing; a timeout, a network error, a 5xx, a 2xx answer
    without an id and every other error may have posted anyway.

    `title` is the Graph error's sanitised `error_user_title`, kept out of the
    text; only the carousel probe logs it. `code`, `subcode` (ints or None) and
    `transient` are the Graph error's `code`, `error_subcode` and
    `is_transient`, for error_class() and the carousel probe."""

    def __init__(self, step, status, error, title='', code=None, subcode=None, transient=False):
        super().__init__(f'{step}: HTTP {status} {error}')
        self.step, self.status, self.error, self.title = step, status, error, title
        self.code, self.subcode, self.transient = code, subcode, transient
        self.uncertain = step in PUBLISH_STEPS and error_class(self) != 'refused'


def error_class(e):
    """What a failure means for the next call: 'token' (Graph code 190),
    'blocked' (Graph 200/5258005, Meta blocked the app), 'refused' (known to be
    definitive: on Graph an HTTP 400, not `is_transient`, with a (code,
    subcode) in IG_REFUSED; on Bluesky an HTTP 400 with an error token, but
    never at createRecord, whose taken record key may answer the same) or
    'unknown' (everything else: no answer, a 5xx, a 429, a missing or string
    code, any other Graph code, a deadline, an exception that is no PostError).
    Only `refused` may lead to another variant of the same post."""
    if not isinstance(e, PostError):
        return 'unknown'
    if e.step in XRPC_STEPS:
        # createRecord carries the week's record key (week_rkey), and a key already taken may be
        # answered with HTTP 400 as well (its token unverified): a createRecord failure is never
        # known to be a refusal, the next run's getRecord settles it
        return 'refused' if e.status == 400 and e.error and e.step != 'createRecord' else 'unknown'
    if e.code == 190:
        return 'token'
    if (e.code, e.subcode) == (200, 5258005):
        return 'blocked'
    if e.status == 400 and not e.transient and (e.code, e.subcode) in IG_REFUSED:
        return 'refused'
    return 'unknown'


def published_id(step, answer, key):
    """`key` of a call's answer that publishes; a 2xx answer without it is an
    uncertain PostError, since the post may exist."""
    value = answer.get(key) if isinstance(answer, dict) else None
    if not value:
        raise PostError(step, '2xx', f'answer without {key}')
    return value


def error_token(answer):
    """The loggable part of an error answer: XRPC's `error` string, or for the
    Graph API's error object only type, code and subcode (OAuthException-190-463),
    never its message."""
    error = answer.get('error') if isinstance(answer, dict) else ''
    if isinstance(error, dict):
        error = '-'.join(str(error[k]) for k in ('type', 'code', 'error_subcode') if error.get(k) is not None)
    return re.sub(r'[^\w.-]', '', str(error or ''))[:64]


def graph_fields(answer):
    """The Graph error's `code` and `error_subcode` (ints, else None) and
    `is_transient` (True only when true); for error_class() and the carousel probe."""
    error = answer.get('error') if isinstance(answer, dict) else None
    error = error if isinstance(error, dict) else {}
    code, subcode = (v if isinstance(v, int) and not isinstance(v, bool) else None
                     for v in (error.get('code'), error.get('error_subcode')))
    return code, subcode, error.get('is_transient') is True


# Letters, spaces and ' ( ) -, with . and , only before a space or at the end: no digit, URL,
# address, id or workflow command
TITLE_RE = re.compile(r"(?:[^\W\d_]|['() -]|[.,](?= |$))+")


def error_title(answer):
    """The Graph error's `error_user_title` (a short fixed text from Meta),
    whitespace collapsed, only when it is plain text: TITLE_RE, every word at
    most 20 characters, the whole at most 120; else ''. Never its message or
    error_user_msg."""
    error = answer.get('error') if isinstance(answer, dict) else None
    title = error.get('error_user_title') if isinstance(error, dict) else None
    title = ' '.join(title.split()) if isinstance(title, str) else ''
    if len(title) > 120 or not TITLE_RE.fullmatch(title) or any(len(w) > 20 for w in title.split()):
        return ''
    return title


def request(step, method, url, *, body=None, data=None, content_type=None, token=None, raw=False, timeout=TIMEOUT):
    """One HTTP call; returns the JSON answer, or with `raw` the status, content
    type and body bytes. On failure raises PostError with only the HTTP status
    and a short error token, never URLs, headers or bodies."""
    headers = {}
    if body is not None:
        data, content_type = json.dumps(body).encode('utf-8'), 'application/json'
    if content_type:
        headers['Content-Type'] = content_type
    if token:
        headers['Authorization'] = f'Bearer {token}'
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if raw:
                return {'status': resp.status, 'content_type': resp.headers.get('Content-Type', ''),
                        'body': resp.read()}
            return json.loads(resp.read() or b'{}')
    except urllib.error.HTTPError as e:
        try:
            answer = json.loads(e.read())
            error, title, fields = error_token(answer), error_title(answer), graph_fields(answer)
        except (ValueError, OSError, http.client.HTTPException):
            error, title, fields = '', '', (None, None, False)
        # Only a short token from the server reaches the log (and the probe's title)
        raise PostError(step, e.code, error, title, *fields) from None
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
        raise PostError(step, '-', type(e).__name__) from None


def answer_list(step, answer, key):
    """The list under `key` in a duplicate check's answer, its items dicts. An
    answer without it raises, so the check fails closed on a malformed answer
    as on a failed call."""
    items = answer.get(key) if isinstance(answer, dict) else None
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise PostError(step, '-', f'answer without {key}')
    return items


# ---------- Bluesky ----------

def check_png(png):
    if not png.startswith(PNG_MAGIC):
        raise PostError('image', '-', 'not a PNG')
    if len(png) > MAX_IMAGE_BYTES:
        raise PostError('image', '-', f'{len(png)} bytes > {MAX_IMAGE_BYTES}')


def post_bluesky(handle, password, text, alt, png, image, now, call=request, heads=(), attempt=lambda: None,
                 rkey=None, carousel=None, flag=lambda: None):
    """Post text with og.png and a link facet; returns {'uri': the record's at:// URI}.
    `heads` go to the duplicate check (same_post); `attempt` records the
    attempt in the state right before the call that publishes; `rkey` is the
    record key (week_rkey), which the duplicate check matches too.

    With `carousel` ([(bytes, listing)], carousel_files) the record carries
    the four images instead, with their own alt texts, and the result
    `variant: carousel`. A refused upload (error_class) calls `flag` (the
    state's `fallback`, saved) and posts the single image in the same run;
    any other failure fails, and the next run tries the carousel again. A
    createRecord failure is never a refusal (error_class: a taken key may
    answer the same), so it never flags; the next run's getRecord settles it."""
    check_png(png)
    xrpc = f'{PDS}/xrpc/'
    session = call('createSession', 'POST', xrpc + 'com.atproto.server.createSession',
                   body={'identifier': handle, 'password': password})
    token, did = session['accessJwt'], session['did']
    # Backstop for a post whose answer or state push got lost: the same text, the
    # same Wochensatz or this week's record key among the newest records counts
    # as posted, and so does a record under that key (week_record: exact, where ten
    # newer records hide it from the list). Both fail closed: a failed check raises
    # and the next run retries, since posting anyway after a lost createRecord answer
    # would be a second post.
    recent = call('listRecords', 'GET', xrpc + 'com.atproto.repo.listRecords?'
                  + urllib.parse.urlencode({'repo': did, 'collection': 'app.bsky.feed.post', 'limit': 10}),
                  token=token)
    for rec in answer_list('listRecords', recent, 'records'):
        uri = rec.get('uri')
        if same_post((rec.get('value') or {}).get('text'), text, heads) or (
                rkey and isinstance(uri, str) and uri.endswith('/' + rkey)):
            if not uri:
                raise PostError('listRecords', '-', 'record without uri')
            return {'uri': uri}
    if rkey:
        existing = week_record(call, xrpc, token, did, rkey)
        if existing:
            return {'uri': existing}

    def upload(blob):
        return call('uploadBlob', 'POST', xrpc + 'com.atproto.repo.uploadBlob',
                    data=blob, content_type='image/png', token=token)['blob']

    def embed(blob, alt, width, height):
        return {'alt': alt, 'image': blob, 'aspectRatio': {'width': width, 'height': height}}

    images = None
    if carousel:
        try:
            images = [embed(upload(blob), f['alt'], f['width'], f['height']) for blob, f in carousel]
        except PostError as e:
            if error_class(e) != 'refused':
                raise
            flag()
            print(f'Bluesky: carousel upload refused ({e}), single image')
    images = images or [embed(upload(png), alt, image['width'], image['height'])]
    record = {
        '$type': 'app.bsky.feed.post',
        'text': text,
        'createdAt': now.strftime('%Y-%m-%dT%H:%M:%S.000Z'),
        'langs': ['de'],
        'facets': [link_facet(text)],
        'embed': {'$type': 'app.bsky.embed.images', 'images': images},
    }
    attempt()
    created = call('createRecord', 'POST', xrpc + 'com.atproto.repo.createRecord',
                   body={'repo': did, 'collection': 'app.bsky.feed.post', 'record': record,
                         **({'rkey': rkey} if rkey else {})}, token=token)
    return {'uri': published_id('createRecord', created, 'uri'), **({'variant': 'carousel'} if len(images) > 1 else {})}


def week_record(call, xrpc, token, did, rkey):
    """The uri of the record under this week's key, None when there is none.
    Exact where listRecords (the newest ten) can miss the week's record. It
    fails closed: only getRecord's answer for a missing record (HTTP 400
    RecordNotFound) means none; any other failure, or a record without uri,
    raises, and the next run checks again."""
    try:
        found = call('getRecord', 'GET', xrpc + 'com.atproto.repo.getRecord?' + urllib.parse.urlencode(
            {'repo': did, 'collection': 'app.bsky.feed.post', 'rkey': rkey}), token=token)
    except PostError as e:
        if e.status == 400 and e.error == RECORD_NOT_FOUND:
            return None
        raise
    uri = found.get('uri') if isinstance(found, dict) else None
    if not isinstance(uri, str) or not uri:
        raise PostError('getRecord', '-', 'record without uri')
    return uri


# ---------- Instagram ----------

def check_jpeg(jpeg):
    if not jpeg.startswith(JPEG_MAGIC):
        raise PostError('image', '-', 'not a JPEG')
    if len(jpeg) > IG_MAX_IMAGE_BYTES:
        raise PostError('image', '-', f'{len(jpeg)} bytes > {IG_MAX_IMAGE_BYTES}')


def check_mp4(blob):
    if blob[4:8] != b'ftyp':
        raise PostError('video', '-', 'not an MP4')
    if len(blob) > IG_MAX_VIDEO_BYTES:
        raise PostError('video', '-', f'{len(blob)} bytes > {IG_MAX_VIDEO_BYTES}')


def post_instagram(token, ig_id, caption, alt, jpeg, image_url, call=request, sleep=time.sleep, heads=(),
                   attempt=lambda container: None, pending=None, carousel=None, file_url=None, flag=lambda: None,
                   clock=time.monotonic, expired=lambda: None):
    """Publish ig.jpg (fetched by Meta from image_url) with caption and alt text
    on the Instagram professional account ig_id; returns {'media_id', 'uri'}
    where uri is the permalink, '' if unknown. The token goes in the
    Authorization header, never into a URL. `heads` as for post_bluesky;
    `attempt(container)` records the container about to be published;
    `pending` is the container an earlier attempt recorded (pending_published);
    `expired()` drops it from the state once it is known never to have published.

    With `carousel` ([(bytes, listing)], carousel_files; Meta fetches each
    from file_url(path)) it publishes the four slides as one carousel instead,
    and the result carries `variant: carousel`. Before the write-ahead, a file
    that fails its URL check means the single image in the same run, and a
    refused container (error_class) calls `flag` (saved) and does the same; a
    refused media_publish calls it and fails, so the next run posts the single
    image. Anything else fails the run, and the next one tries the carousel again."""
    check_jpeg(jpeg)
    # Backstop for a post whose answer or state push got lost: the same caption,
    # or the same Wochensatz, among the newest media counts as posted. As on Bluesky
    # this fails closed: a failed check raises, and the next run retries, since an
    # Instagram duplicate cannot be deleted through this API.
    # Observed (not documented): the edge lists the newest media first, so its first page is enough
    recent = call('recentMedia', 'GET', f'{IG_GRAPH}/{ig_id}/media?fields=id,caption,permalink', token=token)
    for m in answer_list('recentMedia', recent, 'data'):
        if same_post(m.get('caption'), caption, heads):
            if not m.get('id'):
                raise PostError('recentMedia', '-', 'media without id')
            return {'media_id': m['id'], 'uri': m.get('permalink') or '', 'existing': True}
    if pending:
        if pending_published(token, pending, call):
            return {'container': pending, 'uri': '', 'existing': True}
        expired()  # settled: a later failure must not leave it to be checked again
    if carousel:
        posted = variant_post('Instagram', 'carousel', 'single image', flag,
                              lambda: carousel_container(token, ig_id, caption, carousel, file_url, call, sleep, clock),
                              lambda parent: publish(token, ig_id, parent, call, attempt))
        if posted:
            return posted
    check_image_url(image_url, jpeg, IG_FILE, call, sleep)
    return publish_container(token, ig_id, {'image_url': image_url, 'caption': caption, 'alt_text': alt},
                             call, sleep, attempt)


def variant_post(label, variant, fallback, flag, build, publish_it):
    """Post a richer variant (the carousel, the story video): build() its container,
    publish_it(container) it; the result carries `variant`. None when the single
    image should follow in the same run: a file whose URL check failed within the
    budget, or a refused container (error_class), which calls `flag` (the state's
    `fallback`, saved) first. A refused publish calls it too and fails, so the next
    run takes the single image; anything else fails, and the next run tries the
    variant again."""
    try:
        container = build()
    except PostError as e:
        if e.step in ('imageUrl', 'videoUrl') and e.error != 'deadline':
            print(f'{label}: {variant} URL check failed ({e}), {fallback}')
            return None
        if error_class(e) != 'refused':
            raise
        flag()
        print(f'{label}: {variant} refused ({e}), {fallback}')
        return None
    try:
        return {**publish_it(container), 'variant': variant}
    except PostError as e:
        if error_class(e) == 'refused':
            flag()
        raise


def pending_published(token, container, call=request):
    """Whether the container an earlier attempt was about to publish went out:
    True for PUBLISHED, False for EXPIRED (never published, per Meta's
    container reference: 24 hours after creation). A stored container may have
    reached media_publish with an unknown outcome (a stored attempt known not to
    have reached it drops `pending`), so FINISHED is open too: such a publish
    may still complete at Meta. FINISHED, any other status, a failed call or a
    stored id that is not one raises, so nothing is posted while it is open."""
    if not isinstance(container, str) or not CONTAINER_ID_RE.fullmatch(container):
        raise PostError('pendingStatus', '-', 'stored container id unreadable')
    status = container_status(token, container, 'pendingStatus', call)
    if status == 'PUBLISHED':
        return True
    if status == 'EXPIRED':
        return False
    raise PostError('pendingStatus', '-', re.sub(r'\W', '', str(status))[:32] or 'no status')


def container_status(token, container, step, call=request):
    """A container's `status_code`, None when the answer carries none."""
    answer = call(step, 'GET', f'{IG_GRAPH}/{container}?fields=status_code', token=token)
    return answer.get('status_code') if isinstance(answer, dict) else None


def post_instagram_story(token, ig_id, jpeg, image_url, since, call=request, sleep=time.sleep, video=None,
                         video_url=None, flag=lambda: None, clock=time.monotonic, mark=None, held=False,
                         pending=None, expired=lambda: None):
    """Publish ig_story.jpg as a story (no caption, alt text or sticker: the API
    supports none of them on stories); returns {'media_id', 'uri'}.

    With `video` ((bytes, listing), video_file; Meta fetches it from video_url)
    it publishes the story video instead, with `variant: video`, by the
    carousel's rules (variant_post): a failed URL check or a refused container
    means the image story in the same run, anything else (a container ERROR
    too) a failed run. `mark()` records and pushes right before media_publish
    that a video went that far (`attempted`); a failed push raises, so nothing
    is published; a video without `mark` raises ValueError before any call.

    `pending` is the video container an earlier attempt pushed with its mark: right
    after the /stories check it is settled as the feed post's (pending_published):
    PUBLISHED counts as posted, EXPIRED calls `expired()` and goes on, anything else
    fails (pendingStatus) with nothing published.

    `held` (such a mark, whatever `fallback` says): an earlier video publish may have
    landed unseen by the backstop, so no image story follows: the video is
    retried when given, and a run without it, or whose video would give way to
    the image, fails (storyVideo). `fallback` is flagged only by a refusal before any
    video media_publish of the post id, so never once `mark()` ran: a refused publish
    fails, and the next run retries the video."""
    if video and mark is None:
        raise ValueError('a story video needs its write-ahead (mark)')
    try:
        return story(token, ig_id, jpeg, image_url, since, call, sleep, video, video_url, flag, clock, mark, held,
                     pending, expired)
    except PostError as e:
        if video or held:
            e.video = True  # handle(): an app block on a video run gets IG_BLOCKED_TITLE, /stories included
        raise


def story(token, ig_id, jpeg, image_url, since, call, sleep, video, video_url, flag, clock, mark, held, pending,
          expired):
    """post_instagram_story's flow."""
    check_jpeg(jpeg)
    # Backstop as for the feed post, failing closed too. A story has no caption
    # and Meta re-encodes the image, so the only mark is the time: any story
    # since the week's first feed entry counts as this week's (one without an
    # id fails closed too). The edge lists only the last 24 hours, and a story
    # posted by hand also counts.
    recent = call('recentStories', 'GET', f'{IG_GRAPH}/{ig_id}/stories?fields=id,timestamp,permalink', token=token)
    since = parse_time(since)
    for m in answer_list('recentStories', recent, 'data'):
        try:
            stamp = dt.datetime.strptime(m.get('timestamp') or '', '%Y-%m-%dT%H:%M:%S%z')
        except ValueError:
            raise PostError('recentStories', '-', 'unreadable timestamp') from None
        if stamp >= since:
            if not m.get('id'):
                raise PostError('recentStories', '-', 'story without id')
            return {'media_id': m['id'], 'uri': m.get('permalink') or '', 'existing': True}
    # The listing covers only 24 hours of a 72-hour retry window: the pushed container settles it
    if pending:
        if pending_published(token, pending, call):
            return {'container': pending, 'uri': '', 'existing': True}
        expired()  # never published: dropped, so a later failure does not check it again
    publishing = []
    if video:
        posted = variant_post('Instagram story', 'video', 'image story',
                              # Only before any video media_publish of this post id: once one was
                              # attempted, a refusal says nothing about whether that one landed
                              lambda: None if publishing or held else flag(),
                              lambda: video_container(token, ig_id, video, video_url, call, sleep, clock),
                              lambda container: publish(token, ig_id, container, call,
                                                        lambda c: (publishing.append(1), mark(c))))
        if posted:
            return posted
    if held:
        raise PostError('storyVideo', '-', 'earlier publish outcome unknown')
    check_image_url(image_url, jpeg, IG_STORY_FILE, call, sleep)
    return publish_container(token, ig_id, {'image_url': image_url, 'media_type': 'STORIES'}, call, sleep)


def budgeted(deadline, call, sleep, strict=False):
    """(timed, pause) for calls and pauses within one Deadline: a call's timeout and a
    pause never run past it, and a spent budget raises before the next. `strict` (the
    probes): a call that ends past the budget, with an answer or an error, is the
    deadline too."""
    def timed(step, method, url, **kw):
        try:
            answer = call(step, method, url, timeout=min(TIMEOUT, deadline.left(step)), **kw)
        except Exception:
            if strict:
                deadline.left(step)
            raise
        if strict:
            deadline.left(step)
        return answer

    def pause(step, seconds):
        sleep(min(seconds, deadline.left(step)))
    return timed, pause


def create_container(token, ig_id, body, call):
    return published_id('createContainer', call('createContainer', 'POST', f'{IG_GRAPH}/{ig_id}/media',
                                                token=token, body=body), 'id')


def poll_container(token, container, call, pause):
    """Status checks until FINISHED, IG_POLL[1] seconds apart; how many it took.
    ERROR or EXPIRED raise (unknown: error_class never calls them refused)."""
    n = 0
    while True:
        n += 1
        status = container_status(token, container, 'containerStatus', call)
        if status == 'FINISHED':
            return n
        if status in ('ERROR', 'EXPIRED'):
            raise PostError('containerStatus', '-', status)
        pause('containerStatus', IG_POLL[1])


def checked_url(deadline, url, blob, name, timed, pause, step='imageUrl', types=('image/jpeg',)):
    """check_image_url within a budget. A check failing at or after the budget's end (a
    timeout cut short by it) is the deadline, never the file's fault: no fallback."""
    try:
        check_image_url(url, blob, name, timed, lambda s: pause(step, s), step, types)
    except PostError:
        deadline.left(step)
        raise


def video_container(token, ig_id, video, url, call=request, sleep=time.sleep, clock=time.monotonic):
    """The story video's container, processed and ready to publish: the byte-for-byte
    URL check at the data commit (IG_VIDEO_HOST's content types), the STORIES container
    with video_url, polled until FINISHED; all within IG_STORY_VIDEO_BUDGET, as the
    carousel's."""
    deadline = Deadline(IG_STORY_VIDEO_BUDGET, clock)
    timed, pause = budgeted(deadline, call, sleep)
    blob, listing = video
    checked_url(deadline, url, blob, listing['path'], timed, pause, 'videoUrl', IG_VIDEO_TYPES[IG_VIDEO_HOST])
    container = create_container(token, ig_id, {'media_type': 'STORIES', 'video_url': url}, timed)
    poll_container(token, container, timed, pause)
    # A FINISHED that arrives past the budget is the deadline too (unknown, no fallback)
    deadline.left('containerStatus')
    return container


def carousel_container(token, ig_id, caption, files, file_url, call=request, sleep=time.sleep, clock=time.monotonic):
    """The carousel's parent container, processed and ready to publish: per
    file the byte-for-byte URL check at the data commit, four child containers
    (alt_text per IG_CHILD_ALT), each polled until FINISHED, then the parent
    (`children` per IG_CHILDREN) with the caption, polled too. All within one
    IG_CAROUSEL_BUDGET: a call's timeout never runs past it, and a spent budget
    raises PostError(step, '-', 'deadline') before the next call or pause; an
    error a call raises keeps its class (error_class), also past the budget,
    except a failed URL check, which is the deadline once the budget is spent."""
    deadline = Deadline(IG_CAROUSEL_BUDGET, clock)
    timed, pause = budgeted(deadline, call, sleep)
    for blob, f in files:
        checked_url(deadline, file_url(f['path']), blob, f['path'], timed, pause)
    children = [create_container(token, ig_id, {'image_url': file_url(f['path']), 'is_carousel_item': True,
                                                **({'alt_text': f['alt']} if IG_CHILD_ALT else {})}, timed)
                for _, f in files]
    for child in children:
        poll_container(token, child, timed, pause)
    parent = create_container(token, ig_id, {'media_type': 'CAROUSEL', 'caption': caption,
                                             'children': children if IG_CHILDREN == 'array' else ','.join(children)},
                              timed)
    poll_container(token, parent, timed, pause)
    return parent


def publish_container(token, ig_id, body, call=request, sleep=time.sleep, attempt=lambda container: None):
    """Create a media container from body, wait until Meta has processed it and
    publish it (publish); returns {'media_id', 'uri'}."""
    container = call('createContainer', 'POST', f'{IG_GRAPH}/{ig_id}/media', token=token, body=body)['id']
    tries, pause = IG_POLL
    for i in range(tries):
        status = call('containerStatus', 'GET', f'{IG_GRAPH}/{container}?fields=status_code',
                      token=token).get('status_code')
        if status == 'FINISHED':
            break
        if status in ('ERROR', 'EXPIRED'):
            raise PostError('containerStatus', '-', status)
        if i < tries - 1:
            sleep(pause)
    else:
        raise PostError('containerStatus', '-', f'not finished after {tries} checks')
    return publish(token, ig_id, container, call, attempt)


def container_id(container):
    """A container id as the write-ahead may store it: what state_problem accepts as
    `pending` (CONTAINER_ID_RE), a JSON number as its decimal string; anything else
    raises, so a pending the next run would reject as damaged is never written."""
    if isinstance(container, int) and not isinstance(container, bool):
        container = str(container)
    if isinstance(container, str) and CONTAINER_ID_RE.fullmatch(container):
        return container
    raise PostError('createContainer', '-', 'container id unreadable')


def publish(token, ig_id, container, call=request, attempt=lambda container: None):
    """Publish a processed container (`attempt(container)` right before; its id checked
    first by container_id) and look up its permalink; returns {'media_id', 'uri'}."""
    container = container_id(container)
    attempt(container)
    media_id = published_id('mediaPublish', call('mediaPublish', 'POST', f'{IG_GRAPH}/{ig_id}/media_publish',
                                                  token=token, body={'creation_id': container}), 'id')
    # Published: from here on nothing may turn this into a failure, or the next
    # run would post the week a second time
    try:
        uri = call('permalink', 'GET', f'{IG_GRAPH}/{media_id}?fields=permalink', token=token).get('permalink') or ''
    except Exception:  # noqa: BLE001
        uri = ''
    return {'media_id': media_id, 'uri': uri}


def check_image_url(image_url, jpeg, name, call=request, sleep=time.sleep, step='imageUrl', types=('image/jpeg',)):
    """Meta fetches the image (or video) itself; make sure the URL already serves
    this week's file with one of `types`, or the post would show another image (or
    fail inside Meta). A few tries, since a fresh commit may take a moment to be
    served."""
    tries, pause = IG_IMAGE_TRIES
    for i in range(tries):
        try:
            got = call(step, 'GET', image_url, raw=True)
            if not got['content_type'].startswith(types):
                raise PostError(step, got['status'], re.sub(r'[^\w./-]', '', got['content_type'])[:64])
            if got['body'] != jpeg:
                raise PostError(step, got['status'], f'content differs from {name}')
            return
        except PostError:
            if i == tries - 1:
                raise
            sleep(pause)


# ---------- Instagram carousel probe ----------

class Deadline:
    """One time budget for a sequence of calls and pauses: left() before and after
    each call, and a call's timeout never runs past it. The clock is injectable."""

    def __init__(self, seconds, clock=time.monotonic):
        self.clock, self.end = clock, clock() + seconds

    def left(self, step):
        """Seconds left; PostError at `step` once the budget is spent."""
        left = self.end - self.clock()
        if left <= 0:
            raise PostError(step, '-', 'deadline')
        return left


def probe_instagram_carousel(token, ig_id, images, data_dir, image_url, call=request, sleep=time.sleep,
                             clock=time.monotonic):
    """Find out how the Graph API takes a carousel without publishing one: the
    four children (with alt_text, else without), their processing, the parent
    with `children` as an array (else as a comma string) and its processing.
    Never calls media_publish and writes no file; unpublished containers expire
    at Meta. Returns the findings as {'child_alt', 'children', 'child_polls',
    'parent_polls'}, with child_alt None and nothing else when the first child
    is definitively refused (`refused`) with and without alt_text; a PostError
    for anything that leaves them open, any call ending past the budget
    included."""
    # Strict: a call that ends past the budget, with an answer or an error, is never a finding
    timed, pause = budgeted(Deadline(IG_CAROUSEL_BUDGET, clock), call, sleep, strict=True)

    def refused_100(e):
        return probe_refused(e) and e.status == 400 and e.code == 100

    def poll(container):
        return poll_container(token, container, timed, pause)

    for f in images:
        jpeg = (Path(data_dir) / f['path']).read_bytes()
        check_jpeg(jpeg)
        check_image_url(image_url(f['path']), jpeg, f['path'], timed, lambda s: pause('imageUrl', s))
    print(f'Probe: imageUrl ok ({len(images)} files at the data commit)')

    found, children = {'child_alt': True}, []
    for f in images:
        body = {'image_url': image_url(f['path']), 'is_carousel_item': True}
        try:
            created = timed('createContainer', 'POST', f'{IG_GRAPH}/{ig_id}/media', token=token,
                            body={**body, 'alt_text': f['alt']} if found['child_alt'] else body)
        except PostError as e:
            # Any definitive refusal of the first child gets one try without alt_text
            if not (children == [] and found['child_alt'] and probe_refused(e)):
                raise
            print(f'Probe: child with alt_text refused ({with_title(e)})')
            found['child_alt'] = False
            try:
                created = timed('createContainer', 'POST', f'{IG_GRAPH}/{ig_id}/media', token=token, body=body)
            except PostError as e:
                if not probe_refused(e):
                    raise
                print(f'Probe: child without alt_text refused ({with_title(e)})')
                return {'child_alt': None}
        children.append(published_id('createContainer', created, 'id'))
    print(f"Probe: {len(children)} children created {'with' if found['child_alt'] else 'without'} alt_text")
    found['child_polls'] = [poll(c) for c in children]
    print(f"Probe: children FINISHED after {found['child_polls']} status checks")

    parent = None
    for form, value in (('array', children), ('comma', ','.join(children))):
        try:
            parent = timed('createContainer', 'POST', f'{IG_GRAPH}/{ig_id}/media', token=token,
                           body={'media_type': 'CAROUSEL', 'children': value, 'caption': PROBE_CAPTION})
        except PostError as e:
            if not refused_100(e):
                raise
            print(f'Probe: parent with children as {form} refused ({with_title(e)})')
            continue
        found['children'] = form
        break
    if parent is None:
        found['children'] = None
        return found
    found['parent_polls'] = poll(published_id('createContainer', parent, 'id'))
    print(f"Probe: parent (children as {found['children']}) FINISHED after {found['parent_polls']} status checks")
    return found


def probe_refused(e):
    """For the probes, a definitive refusal: HTTP 400 or 403 with an int Graph `code`
    that is not the token error (190), not the app block (200/5258005) nor a transient
    or rate-limit code, and not `is_transient`. A missing or non-int code, 429, a 5xx
    and those leave a probe inconclusive."""
    return (e.status in (400, 403) and e.code is not None and not e.transient
            and error_class(e) not in ('token', 'blocked') and e.code not in GRAPH_TRANSIENT_CODES)


def probe_instagram_story_video(token, ig_id, video, data_dir, video_url, call=request, sleep=time.sleep,
                                clock=time.monotonic):
    """Find out which host Meta takes the story video from, without publishing: per
    host of IG_VIDEO_URLS in order (raw first) the byte-for-byte URL check, a
    STORIES container with video_url and its status checks until FINISHED. A
    definitive refusal of the container (probe_refused) moves on to the next
    host; a container ERROR is inconclusive, since it may be the file. Never calls media_publish and writes no file. Returns
    {'host', 'polls', 'seconds'}, host None when every host was refused; a
    PostError for anything that leaves it open (token, block, transient, URL check,
    any call ending past IG_STORY_PROBE_BUDGET)."""
    timed, pause = budgeted(Deadline(IG_STORY_PROBE_BUDGET, clock), call, sleep, strict=True)
    blob = (Path(data_dir) / video['path']).read_bytes()
    check_mp4(blob)
    for host in IG_VIDEO_URLS:
        url = video_url(host)
        check_image_url(url, blob, video['path'], timed, lambda s: pause('videoUrl', s), 'videoUrl',
                        IG_VIDEO_TYPES[host])
        print(f'Probe: videoUrl ok on {host}')
        start = clock()
        try:
            container = create_container(token, ig_id, {'media_type': 'STORIES', 'video_url': url}, timed)
        except PostError as e:
            # Only a definitive refusal says this host will not do; a container ERROR (or
            # anything else) may be the file or a passing fault: inconclusive, rerun
            if not probe_refused(e):
                raise
            print(f'Probe: story video from {host} refused ({with_title(e)})')
            continue
        polls = poll_container(token, container, timed, pause)
        return {'host': host, 'polls': polls, 'seconds': round(clock() - start)}
    return {'host': None}


def with_title(e):
    """A PostError's text with Meta's error_user_title, if any; for the probe's log only."""
    return f'{e} "{e.title}"' if e.title else str(e)


def probe(data_dir, data_rev, env=None, call=request, sleep=time.sleep, clock=time.monotonic):
    """--probe-instagram-carousel: the probe on this data state's Instagram set at
    data_rev, its findings as the stage 2 constants. Returns 0 when conclusive,
    1 when not (no set, no secrets, token, URL check, transient error, deadline)
    and when the children are definitively refused with and without alt_text."""
    env = os.environ if env is None else env
    token, ig_id = probe_credentials(env, data_rev)
    if not token:
        return 1
    data_dir = Path(data_dir)
    summary = week_summary(data_dir)
    weeks = newest_weeks(data_dir)
    images = summary and carousel_sets(data_dir, summary, glance_facts(data_dir, weeks.get('Abwasser'))).get(
        'images_instagram')
    if not images:
        print('Probe: no usable Instagram carousel set in this data state; nothing done')
        return 1
    repo = env.get('GITHUB_REPOSITORY') or DEFAULT_REPO
    try:
        found = probe_instagram_carousel(token, ig_id, images, data_dir,
                                         lambda path: IG_IMAGE_URL.format(repo=repo, rev=data_rev, file=path),
                                         call, sleep, clock)
    except Exception as e:  # noqa: BLE001 - only step names and error tokens reach the log
        return probe_inconclusive(e, 'Instagram carousel probe')
    if found['child_alt'] is None:
        line = ('Probe result: children refused with and without alt_text – this account or app may not be '
                'allowed to create carousels')
        print(f'::warning title=Instagram carousel children refused::{line}')
        summary_line(line)
        return 1
    if found['children'] is None:
        line = (f"Probe result: IG_CHILD_ALT = {found['child_alt']}; parent refused with children as array and as "
                'comma string – the Instagram carousel commit does not merge')
    else:
        line = (f"Probe result: IG_CHILD_ALT = {found['child_alt']}, IG_CHILDREN = '{found['children']}'; "
                f"child status checks {found['child_polls']}, parent {found['parent_polls']}; nothing published")
    print(line)
    summary_line(line)
    return 0


def probe_credentials(env, data_rev):
    """(token, account id) for a probe, ('', '') with a log line when one is missing."""
    token, ig_id = env.get('INSTAGRAM_ACCESS_TOKEN', ''), env.get('INSTAGRAM_USER_ID', '').strip()
    if not token or not IG_USER_ID_RE.fullmatch(ig_id) or not data_rev:
        print('Probe: needs INSTAGRAM_ACCESS_TOKEN, a numeric INSTAGRAM_USER_ID and --data-rev; nothing done')
        return '', ''
    return token, ig_id


def probe_inconclusive(e, name):
    """Warning and job summary for a probe that ended open; returns 1."""
    reason = reason_of(e)
    # The token error by its int Graph `code` 190: a bare {"code": 190} counts, a subcode 190 or a code "190" not
    title = {'token': 'Instagram token invalid or expired or revoked – generate a new one',
             'blocked': IG_BLOCKED_TITLE}.get(error_class(e), f'{name} inconclusive')
    print(f'::warning title={title}::{with_title(e) if isinstance(e, PostError) else reason}')
    summary_line(f'{name}: inconclusive ({reason})')
    return 1


def probe_story(data_dir, data_rev, env=None, call=request, sleep=time.sleep, clock=time.monotonic):
    """--probe-instagram-story-video: the probe on this Abwasser week's listed story
    video at data_rev, its finding as IG_VIDEO_HOST. Returns 0 when a host took it,
    1 when not (no video, no secrets, inconclusive, refused on every host)."""
    env = os.environ if env is None else env
    token, ig_id = probe_credentials(env, data_rev)
    if not token:
        return 1
    weeks = newest_weeks(Path(data_dir))
    video = 'Abwasser' in weeks and story_video(data_dir, week_key(weeks['Abwasser'])).get(IG_STORY_VIDEO_KEY)
    if not video:
        print('Probe: no story video for this Abwasser week; nothing done')
        return 1
    repo = env.get('GITHUB_REPOSITORY') or DEFAULT_REPO
    try:
        found = probe_instagram_story_video(
            token, ig_id, video, data_dir,
            lambda host: IG_VIDEO_URLS[host].format(repo=repo, rev=data_rev, file=video['path']), call, sleep, clock)
    except Exception as e:  # noqa: BLE001 - only step names and error tokens reach the log
        return probe_inconclusive(e, 'Instagram story video probe')
    if found['host'] is None:
        line = (f"Probe result: story video refused from {' and '.join(IG_VIDEO_URLS)} – "
                'keep story out of SOCIAL_CAROUSEL; see CLAUDE.md')
        print(f'::warning title=Instagram story video refused::{line}')
        summary_line(line)
        return 1
    line = (f"Probe result: IG_VIDEO_HOST = '{found['host']}'; container FINISHED after {found['polls']} status "
            f"checks ({found['seconds']} s); nothing published")
    print(line)
    summary_line(line)
    return 0


# ---------- main ----------

def summary_line(line):
    """Append to the job summary; never fails the step."""
    path = os.environ.get('GITHUB_STEP_SUMMARY')
    if path:
        try:
            with open(path, 'a', encoding='utf-8') as f:
                f.write(line + '\n')
        except OSError:
            pass


def reason_of(exc):
    """What of an exception may reach the log: PostError's short text, else only the type."""
    return str(exc) if isinstance(exc, PostError) else type(exc).__name__


STATUSES = ('posted', 'failed', 'baseline', 'skipped-old')


def load_social(path):
    """social.json's content; {} when there is none (the first run). Raises
    ValueError when the file is unreadable or its `posted` malformed (state_problem):
    a damaged state must never read as an empty one, which would post again."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as e:
        raise ValueError(f'unreadable ({type(e).__name__})') from None
    problem = state_problem(data)
    if problem:
        raise ValueError(problem)
    return data


def state_problem(social):
    """What makes social.json's `posted` untrustworthy, None when nothing does:
    per platform a dict with a canonical post id (week_monday) and a known
    status, `heads` a list of strings, `history` a list of canonical post ids,
    `fallback` a bool, `attempted` 'video' and `pending`, when present at all, a container id
    (CONTAINER_ID_RE)."""
    if not isinstance(social, dict):
        return 'not an object'
    posted = social.get('posted', {})
    if not isinstance(posted, dict):
        return 'posted not an object'

    def strings(v):
        return isinstance(v, list) and all(isinstance(i, str) for i in v)

    for platform, state in posted.items():
        name = re.sub(r'\W', '', str(platform))[:32]
        if not isinstance(state, dict):
            return f'posted.{name} not an object'
        if not week_monday(state.get('id')) or state.get('status') not in STATUSES:
            return f'posted.{name}: id or status'
        if 'heads' in state and not strings(state['heads']):
            return f'posted.{name}: heads'
        if 'history' in state and not (isinstance(state['history'], list)
                                       and all(week_monday(i) for i in state['history'])):
            return f'posted.{name}: history'
        if 'fallback' in state and not isinstance(state['fallback'], bool):
            return f'posted.{name}: fallback'
        if state.get('attempted', 'video') != 'video':
            return f'posted.{name}: attempted'
        pending = state.get('pending', '0')
        if not (isinstance(pending, str) and CONTAINER_ID_RE.fullmatch(pending)):
            return f'posted.{name}: pending'
    return None


def ruler(title):
    return f'---- {title} ' + '-' * max(4, 60 - len(title))


def print_dry_run(social, composed, decisions, image_urls, video_url):
    print(f"Entry:    {social['id']}")
    print(f"Updated:  {social['updated']}")
    print(f"Post id:  {social['post_id']} (since {social['post_updated']})")
    for platform, d in decisions.items():
        print(f'{PLATFORMS[platform] + ":":<9} {d}')
    for platform in TEXTS:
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
        elif platform == 'x':
            print(f'Length:   {x_length(text)}/{X_LIMIT} weighted (URL counted as {X_URL_LENGTH})')
            for i, reply in enumerate(social.get('x_thread') or [], 1):
                print(ruler(f'x_thread[{i}]'))
                print(reply)
                print(ruler('end'))
                print(f'Length:   {x_length(reply)}/{X_LIMIT} weighted')
        else:
            print(f"Length:   {len(text)}/{IG_CAPTION_LIMIT} characters, "
                  f"{text.count('#')}/{IG_MAX_HASHTAGS} hashtags")
    print(ruler('alt'))
    print(social['alt'])
    print(f"Length:   {len(social['alt'])}/{ALT_LIMIT}")
    img = social['image']
    print(ruler('image'))
    print(f"{img['path']}: {img['bytes']} bytes, {img['width']}×{img['height']}, sha256 {img['sha256']}")
    for platform, name in IG_IMAGES.items():
        ig = social.get('image_' + platform)
        print(f"{ig['path']}: {ig['bytes']} bytes, sha256 {ig['sha256']}" if ig else f'{name}: missing')
    for key in CAROUSEL_KEYS.values():
        for f in social.get(key) or []:
            print(f"{f['path']}: {f['bytes']} bytes, {f['width']}×{f['height']}, sha256 {f['sha256']}")
            print(f"  alt ({len(f['alt'])}/{ALT_LIMIT}): {f['alt']}")
        if key not in social:
            print(f'{key}: none (single image)')
    video = social.get(IG_STORY_VIDEO_KEY)
    print(f"{video['path']}: {video['bytes']} bytes, {video['width']}×{video['height']}, {video['duration']} s, "
          f"sha256 {video['sha256']}" if video else f'{IG_STORY_VIDEO_KEY}: none (image story)')
    for platform in IG_IMAGES:
        if platform in decisions:
            print(f'{PLATFORMS[platform]} image URL: {image_urls[platform]}')
    if video_url and 'instagram_story' in decisions:
        print(f'Instagram story video URL: {video_url}')


CARRIED = ('heads', 'fallback', 'pending', 'attempted')  # kept from attempt to attempt of one post id; `posted` drops them


def carried(state, post_id):
    """The keys of CARRIED in a platform's state, for this post id only: the
    Wochensätze of earlier attempts (`heads`), the carousel's refusal
    (`fallback`), the Instagram container about to be published (`pending`) and
    the story video that reached media_publish (`attempted`)."""
    if not state or state.get('id') != post_id:
        return {}
    return {k: state[k] for k in CARRIED if state.get(k)}


def stored_heads(state, post_id):
    """The Wochensätze of earlier attempts in a platform's state, for this post id only."""
    return list(carried(state, post_id).get('heads') or [])


def failed_state(state, post_id, head=None, **changes):
    """A platform's state after a failed or attempted post: `failed`, keeping
    what carried() keeps for the same post id, plus `head` if new; `changes`
    sets keys of CARRIED, None removes one."""
    out = carried(state, post_id)
    heads = out.get('heads') or []
    if head and head not in heads:
        out['heads'] = heads + [head]
    out.update(changes)
    return {'id': post_id, 'status': 'failed', **{k: v for k, v in out.items() if v is not None}, **history(state)}


def handle(platform, decision, target, posted, save, post):
    """Carry out one platform's decision. The new state goes into `posted` and is
    saved before anything is printed, so a step killed afterwards keeps it."""
    label = PLATFORMS[platform]
    if decision == 'not-configured':
        print(f'{label}: not configured')
    elif decision == 'done':
        print(f"{label}: entry already handled ({posted[platform].get('status')})")
    elif decision in ('baseline', 'skipped-old'):
        # A week given up after 72 hours keeps its heads and pending container: a
        # later post_current dispatch still finds a post that landed under a since
        # revised Wochensatz
        posted[platform] = {'id': target['id'], 'status': decision, **carried(posted.get(platform), target['id']),
                            **history(posted.get(platform))}
        save()
        print(f'{label}: {decision}, nothing posted')
    elif decision == 'backwards':
        # AGES withdrew a week, or the feed went back: never a second post of a week
        newest = max(filter(None, map(abwasser_week, posted_ids(posted[platform]) + [posted[platform]['id']])))
        print(f"::warning title={label} not posted – Abwasser week went back::{abwasser_week(target['id'])} is "
              f'older than {newest} already handled here; nothing posted')
        summary_line(f"{label}: {abwasser_week(target['id'])} older than {newest}, nothing posted")
    elif decision == 'no-text':
        print(f'{label}: no text fits, nothing posted')
    elif decision == 'no-push':
        # The write-ahead must reach the data branch before media_publish (push_state)
        print(f'::warning title={label} not posted::no --push-state; the attempt must be on the data branch '
              'before publishing')
        summary_line(f'{label}: not posted, no --push-state')
    elif decision == 'no-image':
        # Recorded as failed, so a later run with the image retries instead of baselining
        posted[platform] = failed_state(posted.get(platform), target['id'])
        save()
        print(f'::warning title={label} post failed::{IG_IMAGES[platform]} missing')
        summary_line(f'{label}: {IG_IMAGES[platform]} missing, retried next run')
    else:
        try:
            result = post()
        except Exception as e:  # noqa: BLE001 - a failed post must never lose the texts
            reason = reason_of(e)
            # Recorded, so the next run retries this entry (within 72 hours) instead of baselining. A
            # refused media_publish (not `uncertain`) published nothing: its container is no longer pending
            refused = isinstance(e, PostError) and e.step == 'mediaPublish' and not e.uncertain
            posted[platform] = failed_state(posted.get(platform), target['id'],
                                            **({'pending': None} if refused else {}))
            save()
            title = f'{label} post failed'
            # The feed post by its int Graph code 190 (error_class: a bare {"code": 190} counts, a
            # subcode 190 does not); the story keeps its text match
            if error_class(e) == 'token' if platform == 'instagram' else TOKEN_INVALID_RE.search(reason):
                title = f'{label} token invalid or expired or revoked – generate a new one'
            elif error_class(e) == 'blocked' and (platform == 'instagram' or getattr(e, 'video', False)):
                title = IG_BLOCKED_TITLE
            elif platform == 'instagram' and reason.startswith('pendingStatus:'):
                title = IG_UNRESOLVED_TITLE
            elif platform == 'instagram_story' and reason.startswith('pendingStatus:'):
                title = IG_STORY_UNRESOLVED_TITLE
            elif platform == 'instagram_story' and reason.startswith('storyVideo:'):
                title = STORY_HELD_TITLE
            elif platform == 'instagram_story' and STORY_REFUSED_RE.match(reason):
                title = STORY_REFUSED_TITLE
            elif platform == 'instagram_story' and reason.startswith('recentStories:'):
                title = STORY_CHECK_TITLE
            # Only logged: the write-ahead heads and the backstop of the next run settle it
            if getattr(e, 'uncertain', False):
                reason += ' – outcome unknown; the next run checks for the post first'
            print(f'::warning title={title}::{reason}')
            summary_line(f'{label}: post failed, retried next run ({reason})')
            return
        # A backstop hit is recorded as posted too, but said as what it is
        existing = result.pop('existing', False)
        posted[platform] = {'id': target['id'], 'status': 'posted', **result, **history(posted.get(platform))}
        save()
        noun = 'story' if platform == 'instagram_story' else 'post'
        line = (f"{label}: existing {noun} counted as this week's {result['uri']}" if existing
                else f"{label}: posted {result['uri']}")
        print(line)
        summary_line(line)


def push_state(data_dir, env, run=subprocess.run, clock=time.monotonic):
    """Commit social.json in the data checkout and push it to the data branch,
    all within STATE_PUSH_TIMEOUT: the Instagram write-ahead must be on the
    branch before media_publish, or a lost later push would leave no trace of
    the attempt. Raises PostError('statePush') on any failure; git's output is
    never shown, since the push URL carries the token."""
    token = env.get('GITHUB_TOKEN', '')
    if not token:
        raise PostError('statePush', '-', 'no GITHUB_TOKEN')
    remote = f"https://x-access-token:{token}@github.com/{env.get('GITHUB_REPOSITORY') or DEFAULT_REPO}.git"
    end = clock() + STATE_PUSH_TIMEOUT

    def git(*args, ok=(0,)):
        left = end - clock()
        if left <= 0:
            raise PostError('statePush', '-', 'deadline')
        try:
            done = run(['git', '-C', str(data_dir), '-c', 'user.name=github-actions',
                        '-c', 'user.email=github-actions@github.com', *args],
                       capture_output=True, timeout=left, env={**os.environ, 'GIT_TERMINAL_PROMPT': '0'})
        except (subprocess.SubprocessError, OSError) as e:
            raise PostError('statePush', '-', f'git {args[0]} {type(e).__name__}') from None
        if done.returncode not in ok:
            raise PostError('statePush', '-', f'git {args[0]} exit {done.returncode}')
        return done.returncode

    git('add', SOCIAL_FILE)
    # Commit only social.json, and only when it changed: metadata.json may still be staged
    if git('diff', '--staged', '--quiet', '--', SOCIAL_FILE, ok=(0, 1)):
        git('commit', '--quiet', '-m', 'chore: record Instagram attempt', '--', SOCIAL_FILE)
    # HEAD, not the branch name: in a detached checkout `data` would push the old branch tip
    git('push', '--quiet', remote, 'HEAD:data')


def write_if_changed(path, text):
    """Write atomically when the content changed; returns True when written."""
    if path.exists() and path.read_text(encoding='utf-8') == text:
        return False
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(text, encoding='utf-8')
    os.replace(tmp, path)
    return True


def run(data_dir, dry_run=False, post_current=False, env=None, now=None, call=request,
        data_rev=None, sleep=time.sleep, platforms=tuple(PLATFORMS), push=None, clock=time.monotonic):
    """The whole step for the given platforms; returns 0 unless the script itself
    is broken. Every run writes the shared texts; of `posted` it changes only
    the entries of its own platforms. `push` (push_state with --push-state)
    takes the Instagram feed post's write-ahead to the data branch."""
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
    monday = week_monday(target['id'])
    if not monday or monday > now.date() + FUTURE_WEEK:
        # A week far ahead of the run date (a bad date upstream) would, once recorded, rank above
        # every later week and block them all as `backwards`
        print(f"::warning title={FUTURE_WEEK_TITLE}::{abwasser_week(target['id'])} starts more than "
              f'{FUTURE_WEEK.days} days after {now.date().isoformat()}; nothing written or posted')
        return 0
    entry = entries[0]
    # The feed skips a run's entry when og.png failed (or keeps a week AGES has
    # withdrawn), while the texts below come from the current data: a retry
    # would post one week's text under another week's post id. So nothing is
    # written or posted until feed and data name the same Abwasser week.
    weeks = newest_weeks(data_dir)
    feed_week = abwasser_week(entry['id'])
    data_week = week_key(weeks['Abwasser']) if 'Abwasser' in weeks else None
    if feed_week != data_week:
        print(f'::warning title={FEED_WEEK_TITLE}::feed Abwasser {feed_week} but data Abwasser {data_week}; '
              f'nothing written or posted')
        if dry_run:
            print('Dry run: no texts shown, since feed and data name different Abwasser weeks')
        return 0
    png = og.read_bytes()
    jpegs = {platform: (data_dir / name).read_bytes() if (data_dir / name).exists() else None
             for platform, name in IG_IMAGES.items()}
    facts = glance_facts(data_dir, weeks.get('Abwasser'))
    composed = compose_texts(summary, weeks, **facts)
    text = composed['text']
    path = data_dir / SOCIAL_FILE
    try:
        posted = dict(load_social(path).get('posted') or {})
    except ValueError as e:
        # Fail closed: read as empty, a damaged state would baseline or post every platform again
        print(f'::warning title={STATE_TITLE}::{e}; nothing written or posted')
        summary_line(f'Social: {SOCIAL_FILE} damaged ({e}), nothing written or posted')
        return 0
    social = {'id': entry['id'], 'updated': entry['updated'],
              'post_id': target['id'], 'post_updated': target['updated'], 'image': png_info(png)}
    for platform, name in IG_IMAGES.items():
        if jpegs[platform] is not None:
            social['image_' + platform] = jpeg_info(jpegs[platform], name)
    # Posted by the platforms SOCIAL_CAROUSEL names (carousel() below), listed for X either way
    social.update(carousel_sets(data_dir, summary, facts))
    social.update(story_video(data_dir, abwasser_week(target['id'])))
    social.update(alt=composed['alt'], text=text)
    if composed['x_thread']:  # social is rebuilt each run, so an old thread never lingers
        social['x_thread'] = composed['x_thread']
    for platform in TEXTS:
        if platform not in text:
            print(f'::warning title=Post text too long::{platform}: no candidate fits the limit')

    bsky_handle, password = env.get('BLUESKY_HANDLE', ''), env.get('BLUESKY_APP_PASSWORD', '')
    ig_token, ig_id = env.get('INSTAGRAM_ACCESS_TOKEN', ''), env.get('INSTAGRAM_USER_ID', '').strip()
    if set(IG_IMAGES) & set(platforms) and ig_token and not IG_USER_ID_RE.fullmatch(ig_id):
        print('::warning title=Instagram not configured::INSTAGRAM_USER_ID missing or not a numeric account id')
        ig_token = ''
    def ig_url(path, host='raw'):
        """The URL Meta fetches a data file from: pinned to the data commit."""
        return IG_VIDEO_URLS[host].format(repo=env.get('GITHUB_REPOSITORY') or DEFAULT_REPO, rev=data_rev or 'data',
                                          file=path)

    image_urls = {platform: ig_url(name) for platform, name in IG_IMAGES.items()}
    video = social.get(IG_STORY_VIDEO_KEY)
    video_url = video and ig_url(video['path'], IG_VIDEO_HOST)
    configured = {'bluesky': bool(bsky_handle and password), 'instagram': bool(ig_token),
                  'instagram_story': bool(ig_token)}
    decisions = {}
    for platform in platforms:
        d = decide(posted.get(platform), target, configured[platform], post_current, now)
        if d == 'post' and platform in TEXTS and platform not in text:
            d = 'no-text'
        if d == 'post' and platform in IG_IMAGES and jpegs[platform] is None:
            d = 'no-image'
        decisions[platform] = d
    switch = carousel_switch(env)

    def held(platform):
        """A story video reached media_publish for this post id (`attempted`): until settled
        by hand it outranks `fallback`, so the week never switches to the image story."""
        return platform == 'instagram_story' and carried(posted.get(platform), target['id']).get('attempted') == 'video'

    def carousel(platform):
        """The platform's set (the story: its video) as carousel_files gives it, when it posts
        it: the switch names it, this run lists it and no refusal has flagged this post id
        (a held story ignores the flag); else None."""
        key = CAROUSEL_SETS[platform]
        flagged = carried(posted.get(platform), target['id']).get('fallback') and not held(platform)
        if platform not in switch or key not in social or flagged:
            return None
        if platform == 'instagram_story':
            if not (data_rev and COMMIT_RE.fullmatch(data_rev)) and not dry_run:
                # A branch URL (or anything but a commit sha) is cached and mutable: Meta could fetch
                # another video
                print('Story video: --data-rev is no commit sha, image story')
                return None
            return video_file(data_dir, social[key])
        return carousel_files(data_dir, social[key], {'bluesky': check_png, 'instagram': check_jpeg}[platform])

    if dry_run:
        social['posted'] = posted
        print_dry_run(social, composed, decisions, image_urls, video_url)
        for platform in CAROUSEL_SETS:
            if platform in decisions:
                variant = 'video' if platform == 'instagram_story' else 'carousel'
                shown = (variant if carousel(platform)
                         else 'none, video outcome unknown' if held(platform) else 'single image')
                print(f'{PLATFORMS[platform]} variant: {shown}')
        return 0
    if decisions.get('instagram') == 'post' and push is None:
        decisions['instagram'] = 'no-push'  # never publish without the pushed write-ahead
    # The story video too has a pushed write-ahead (`attempted`); the image story needs none
    story_clip = carousel('instagram_story') if decisions.get('instagram_story') == 'post' else None
    if story_clip and push is None:
        decisions['instagram_story'] = 'no-push'

    written = False

    def save():
        nonlocal written
        out = {**social, 'posted': posted} if posted else social
        written = write_if_changed(path, json.dumps(out, ensure_ascii=False, indent=2) + '\n') or written

    def attempt(platform, push=None):
        """Write-ahead right before the call that publishes: `failed` with this
        text's Wochensatz added to the heads, so a retry after a lost answer
        still finds the post when the Wochensatz has been revised meanwhile,
        and on Instagram the container as `pending`, settled by the next run
        (pending_published). `push` then takes it to the data branch; a failed
        push raises, so nothing is published without it."""
        def record(container=None):
            posted[platform] = failed_state(posted.get(platform), target['id'], head_of(text[platform]),
                                            **({'pending': container} if container else {}))
            save()
            if push:
                try:
                    push()
                except Exception:
                    # media_publish is never called after a failed push, so the container cannot go out
                    if container:
                        posted[platform] = failed_state(posted[platform], target['id'], pending=None)
                        save()
                    raise
        return record

    def flag(platform):
        """The carousel was refused: this post id takes the single image from now on (`fallback`)."""
        def record():
            posted[platform] = failed_state(posted.get(platform), target['id'], fallback=True, pending=None)
            save()
        return record

    save()  # the texts first, before any network call
    if 'bluesky' in decisions:
        handle('bluesky', decisions['bluesky'], target, posted, save,
               lambda: post_bluesky(bsky_handle, password, text['bluesky'], composed['alt'], png,
                                    social['image'], now, call, stored_heads(posted.get('bluesky'), target['id']),
                                    attempt('bluesky'), week_rkey(target['id']), carousel('bluesky'),
                                    flag('bluesky')))
    if 'instagram' in decisions:
        def instagram():
            kept = carried(posted.get('instagram'), target['id'])
            return post_instagram(ig_token, ig_id, text['instagram'], composed['alt'], jpegs['instagram'],
                                  image_urls['instagram'], call, sleep, kept.get('heads', []),
                                  attempt('instagram', push), kept.get('pending'), carousel('instagram'), ig_url,
                                  flag('instagram'), clock, expired)

        def expired():
            posted['instagram'] = failed_state(posted.get('instagram'), target['id'], pending=None)
            save()

        def settle_other():
            """A pending container of another post id is settled before this post: PUBLISHED
            records that post id as posted, EXPIRED drops it; anything else holds the post with
            the state unchanged. True when the post may go on."""
            state = posted.get('instagram') or {}
            if 'pending' not in state or state['id'] == target['id']:
                return True
            try:
                published = pending_published(ig_token, state['pending'], call)
            except Exception as e:  # noqa: BLE001 - nothing is posted while it is open
                print(f'::warning title={IG_UNRESOLVED_TITLE}::{reason_of(e)} ({abwasser_week(state["id"])})')
                summary_line(f'Instagram: outcome of {abwasser_week(state["id"])} unresolved, nothing posted')
                return False
            posted['instagram'] = ({'id': state['id'], 'status': 'posted', 'container': state['pending'],
                                    **history(state)} if published
                                   else failed_state(state, state['id'], pending=None))
            save()
            return True

        if decisions['instagram'] != 'post' or settle_other():
            handle('instagram', decisions['instagram'], target, posted, save, instagram)
    if 'instagram_story' in decisions:
        def mark(container):
            """The video's write-ahead: `attempted` and the container as `pending`, pushed before
            media_publish. A failed push restores the mark as it was and drops `pending` (no
            publish follows, so this attempt cannot land; an earlier pending was settled first)."""
            before = carried(posted.get('instagram_story'), target['id']).get('attempted')
            posted['instagram_story'] = failed_state(posted.get('instagram_story'), target['id'], attempted='video',
                                                     pending=container)
            save()
            try:
                push()
            except Exception:
                posted['instagram_story'] = failed_state(posted['instagram_story'], target['id'], attempted=before,
                                                         pending=None)
                save()
                raise

        def story_expired():
            posted['instagram_story'] = failed_state(posted.get('instagram_story'), target['id'], pending=None)
            save()

        def story_post():
            if held('instagram_story') and carried(posted['instagram_story'], target['id']).get('fallback'):
                # Never written by this code (fallback only before any attempt), so set by hand
                print('::warning title=Instagram story state has attempted and fallback::attempted wins until '
                      'settled by hand; see CLAUDE.md')
            return post_instagram_story(ig_token, ig_id, jpegs['instagram_story'], image_urls['instagram_story'],
                                        target['updated'], call, sleep, story_clip, video_url,
                                        flag('instagram_story'), clock, mark, held('instagram_story'),
                                        carried(posted.get('instagram_story'), target['id']).get('pending'),
                                        story_expired)
        handle('instagram_story', decisions['instagram_story'], target, posted, save, story_post)
    print(f'Social: {SOCIAL_FILE} written' if written else f'Social: {SOCIAL_FILE} unchanged')
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--data-dir', required=True, type=Path, help='checkout of the data branch')
    ap.add_argument('--dry-run', action='store_true', help='print what would be posted; no network, no file write')
    ap.add_argument('--post-current', action='store_true',
                    help='post the current Abwasser week even on the first run or when it is older than 72 hours '
                         '(a platform that already posted it is skipped)')
    ap.add_argument('--platform', choices=tuple(PLATFORMS),
                    help='post to this platform only (default: all); the shared texts are written either way')
    ap.add_argument('--probe-instagram-carousel', action='store_true',
                    help='create the Instagram carousel containers of this data state without publishing them, '
                         'to learn what the Graph API accepts; writes nothing (needs --data-rev)')
    ap.add_argument('--probe-instagram-story-video', action='store_true',
                    help='create a story container from the story video of this Abwasser week on each host, '
                         'without publishing, to learn which host Meta takes it from; writes nothing '
                         '(needs --data-rev)')
    ap.add_argument('--push-state', action='store_true',
                    help='commit and push social.json to the data branch before the Instagram feed post or '
                         'story video is published (needs GITHUB_TOKEN); the workflow sets it')
    ap.add_argument('--data-rev', help='commit of the data branch that holds ig.jpg and ig_story.jpg '
                                       '(default: the branch name, enough for a dry run)')
    a = ap.parse_args(argv)
    if a.probe_instagram_carousel:
        return probe(a.data_dir, a.data_rev)
    if a.probe_instagram_story_video:
        return probe_story(a.data_dir, a.data_rev)
    push = (lambda: push_state(a.data_dir, os.environ)) if a.push_state and not a.dry_run else None
    return run(a.data_dir, a.dry_run, a.post_current, data_rev=a.data_rev,
               platforms=(a.platform,) if a.platform else tuple(PLATFORMS), push=push)


if __name__ == '__main__':
    sys.exit(main())
