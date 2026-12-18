# CLAUDE.md

## Project Overview
Austrian virus monitoring dashboard - displays wastewater virus load (AGES), Sentinel virus detections (MedUni Wien), and SARI hospital admissions.

## Tech Stack
- Pure HTML/CSS/JavaScript (no build tools); all JavaScript is inline in `index.html`
- Apache ECharts 5.5.0 from jsDelivr, pinned with an SRI hash
- Data is fetched by a GitHub Action (`.github/workflows/fetch-data.yml`) into the `data` branch and read by the page from raw.githubusercontent.com

## File Structure
```
├── index.html          # Page, all chart code inline
├── style.css           # Styling (responsive, light/dark)
├── sw.js               # Service worker: network first, cache only as offline fallback (one fixed cache name)
├── manifest.webmanifest  # Home-screen install (name, icons, colours)
├── icons/              # PWA icons (192, 512, maskable 512, apple-touch-icon), rendered from favicon.svg
├── archive/
│   └── sarscov2_bundeslaender.json  # Bundesland curves of the former national programme (AGES archive, to 11/2025)
├── geo/
│   ├── bundeslaender.json  # Bundesländer boundaries for the map (CC BY 4.0)
│   └── plants.json         # AGES plant sites, catchments and load (EEA UWWTD)
├── tools/
│   ├── fetch_all_data.py   # Data pipeline run by fetch-data.yml
│   ├── extract_virus_data.py  # Sentinel SVG decoding
│   ├── build_geo.py        # Rebuilds geo/ from its pinned public sources
│   ├── build_archive.py    # Rebuilds archive/ from AGES's archive export (pinned by SHA-256)
│   ├── verify_map.py       # Independent cross-check of the map numbers
│   ├── verify_signal.py    # Independent cross-check of the combined signal
│   ├── build_feed.py       # Atom feed of new data weeks (feed.xml on data), called by fetch_all_data.py
│   ├── build_og_image.py   # Share preview image og.png, Instagram image ig.jpg and story ig_story.jpg (on data, Pillow + DejaVu), called by fetch_all_data.py
│   ├── build_carousel.py   # Weekly four-slide carousel (carousel/ on data): slide data and --check (stdlib), --render (Playwright + Pillow), --promote; story video once per Abwasser week: --render-story (imageio-ffmpeg), --promote-story
│   ├── social/
│   │   ├── carousel.html   # Slide template (ECharts from the pinned jsDelivr URL, data, logo and font embedded by build_carousel.py)
│   │   └── fonts/          # InterVariable.woff2 (Inter 4.1, rsms/inter release) and its LICENSE.txt (SIL OFL 1.1)
│   ├── post_social.py      # Post texts for a new data state (social.json on data), the Bluesky and Instagram posts and the Instagram story (--platform), run by fetch-data.yml
│   ├── test_post_social.py # Unit checks: Wochensatz on real data, Sentinel/SARI sentences, lengths and ladder, X thread, facet byte offsets, state decisions, all three post flows (run before posting; never imports build_carousel, checked in a fresh interpreter)
│   ├── test_carousel_data.py # Unit checks of the carousel files, the slide template, the post flow with a carousel present, the story video's MP4 check, manifest and promotion, the Instagram carousel and story video probes and the carousel workflow steps (stdlib); kept out of the posting gate (test_post_social.py never imports build_carousel), run by smoke-test.yml
│   ├── testdata/           # Trimmed real data for the unit checks (ages/*.json: data branch of 2026-12-15, samples from 2025-08)
│   ├── test_carousel.py    # Carousel render checks: today's data and edge cases through Chromium and the layout gate, and a real story video encode (Playwright + Pillow + imageio-ffmpeg), run by smoke-test.yml
│   └── smoke_test.py       # Headless check of the live page (requirements-smoke.txt), run by smoke-test.yml
└── .github/
    ├── dependabot.yml      # Weekly grouped updates: SHA-pinned actions, tools/requirements*.txt (uv); not ECharts
    └── workflows/
        ├── deploy.yml      # GitHub Pages deployment on push to main
        ├── fetch-data.yml  # Data fetch every six hours (commits only new data), carousel render when stale, posts, repository size warning
        └── smoke-test.yml  # After each successful deploy (and on demand): tools/smoke_test.py against the live page, then tools/test_carousel.py
```

## Data Sources
The page never calls the upstream sources. `tools/fetch_all_data.py` (run by
`fetch-data.yml`) fetches them and commits the files to the `data` branch; the page
loads `${DATA_BASE}/<path>` with `DATA_BASE` = `https://raw.githubusercontent.com/pasrom/wastewater/data`.

| Data | Path on `data` | Upstream |
|------|----------------|----------|
| Wastewater | `ages/{sarscov2,influenza,rsv}.json` | AGES `abwasser.ages.at/de/cache/plotly/*_development.json` |
| SARS-CoV-2 variants | `ages/varianten.json` (reduced by `fetch_ages_variants`) | AGES `cache/plotly/sarscov2_clades_streamgraph.json` and `sarscov2_clades_barplot.json` |
| SARI hospital | `sari/krankenanstalt.json` | Sozialversicherung open-data CSV |
| SARI demographics | `sari/patient.json` | Sozialversicherung open-data CSV |
| Sentinel bar chart and heatmap | `sentinel/barchart.json` (exact counts; the page draws both charts from it) | MedUni Wien SVG, decoded |
| (not used by the page) | `sentinel/heatmap.json` | MedUni heatmap SVG, colour-decoded steps; still fetched by the pipeline |
| Map boundaries, plant sites | `geo/*.json` on `main` (same origin) | see `tools/build_geo.py` |
| Bundesland curves 2021–11/2025 (former programme) | `archive/sarscov2_bundeslaender.json` on `main` (same origin, static) | AGES archive `archive/json/abwassermonitoring_at_public_verlauf1.json`, see `tools/build_archive.py` |
| Atom feed ("Feed (Atom)" in the follow line under Lage auf einen Blick and in the footer line "Neue Wochen", `<link rel="alternate">`) | `feed.xml` | written by `tools/build_feed.py` from the files above |
| Share preview (`og:image`, `twitter:card` in `<head>`) | `og.png` | written by `tools/build_og_image.py` from the files above and `geo/` |
| Instagram image | `ig.jpg` | written by `tools/build_og_image.py`, same content as `og.png` in 1080×1350 |
| Instagram story | `ig_story.jpg` | written by `tools/build_og_image.py`, same content as `ig.jpg` in 1080×1920, plus a "virenradar.at" URL bar |
| Carousel (four slides; Instagram set and X/Bluesky set) | `carousel/ig-{1..4}.jpg`, `carousel/xb-{1..4}.png`, `carousel/carousel.json` | rendered by `tools/build_carousel.py` in fetch-data.yml's "Render carousel" step from the files above, only when stale |
| Instagram story video (the four ig slides, 9:16) | `carousel/story.mp4`, `carousel/story.json` | encoded by `tools/build_carousel.py` in the same step from the fresh ig set, once per Abwasser week |
| Post texts and post state | `social.json` | written by `tools/post_social.py` from `feed.xml`, `og.png`, `ig.jpg`, `ig_story.jpg` and the files above |

`feed.xml` gets one entry per data state (newest week of Abwasser, Sentinel and SARI): the entry
id is built from those weeks, so a fetch without a new week leaves the file unchanged; the text is
the page's Wochensatz recomputed in Python with `verify_map.trend` (`virus_weeks`, `week_groups` and
`group_parts` in build_feed; keep them in step with `weekSummary` in index.html; `group_parts(short=True)`
gives the same groups without plant counts, for headlines), the long Sentinel and SARI sentences of the post (see `social.json`
below), Datenstand and source attribution; at most 20 entries. Entries already in the feed are
read back unchanged, so a changed text never rewrites or re-adds an old entry.
raw.githubusercontent serves it as `text/plain`; feed readers parse it, browsers show the XML.

`og.png` (1200×630, served as `image/png`) shows the title, the same Wochensatz (`week_summary` from
build_feed), the SARS-CoV-2 trend per plant on a map of Austria (`verify_map.trend`, colours of
`MAP_PALETTE.light`), the Datenstand and the sources. It depends only on the data, never on the run
date, so it is rewritten only when its bytes change. It needs DejaVu for umlauts (`fetch-data.yml`
installs fonts-dejavu-core if missing) and deliberately has no fallback font: Pillow's bundled one
has no umlauts. Messengers cache previews per URL, so a shared link may show an older image.
`ig.jpg` (1080×1350, 4:5 JPEG, quality 90, 4:4:4) is the same content for the Instagram post,
the sentence and the map set larger; the profile grid shows posts at 3:4, cutting about 34 px off
each side, which the 64 px margin absorbs. fetch_all_data.py builds it in its own block after og.png:
if it fails, the stale file is deleted, so the Instagram post waits instead of showing last week.
`ig_story.jpg` (1080×1920, 9:16, same JPEG settings) is the same content again for the Instagram
story, built in the same way in its own try (a failure deletes only that file). The story app lays
its header over the top 250 px; on current phones the reply bar sits below the 9:16 frame, on shorter
screens it covers about the bottom 220 px. So the content block, the sources included (CC BY
attribution), is measured once and drawn vertically centred between y=250 and y=1700
(`STORY_SAFE`); the small address line of the other layouts is left out, since the header would fade
it. The API cannot add a link sticker, so a bar with "virenradar.at" stands in for it. Check a layout
change by eye against those two edges, also with the longest Wochensatz (211 characters, all three
viruses with a count and their own week).

`social.json` is written after the data push by `tools/post_social.py` (standard library only):
the newest feed entry id, the post id (`post_id`, one per Abwasser week, and `post_updated`, the
time of the oldest feed entry with that week), the post text per platform (`text.bluesky` at most
300 graphemes, `text.x` at most 280 weighted characters: twitter-text v3 after NFC, the link
`https://virenradar.at` counted as 23), `x_thread`, the alt text,
og.png's size and SHA-256 (`image`), ig.jpg's (`image_instagram`), ig_story.jpg's
(`image_instagram_story`), the carousel sets when usable (`images`: xb-1…4, `images_instagram`:
ig-1…4; see Carousel below), the story video when made for this Abwasser week
(`video_instagram_story`; see Story video below), the Instagram caption
(`text.instagram`, at most 2200 characters and 5 hashtags; "Link im Profil", since caption links
are not clickable) and `posted.bluesky` / `posted.instagram` / `posted.instagram_story`. The text
starts with `week_summary` from build_feed, as in the feed and the image, followed by a Sentinel and
a SARI sentence with the glance card's numbers (`sentinel_facts`/`sentinel_sentence`,
`sari_facts`/`sari_sentence` in build_feed): the share of the Einsendungen per virus in the newest
Sentinel week ("0 %" where the card says "keine Nachweise"; no overall share, since a sample can
carry several viruses), plus (always on Instagram, on Bluesky and X when it fits) the most frequent
of the nine heatmap rows under a readable name (two tied rows are both named; with three or more tied, or
no detection at all, the tail is left out); and the SARI admissions per virus in the newest final
week ("SARI-Aufnahmen KW 47: …"; no total, a case can carry several diagnoses). A sentence is left
out when its week lags the Abwasser week by more than `MAX_LAG_WEEKS` (Sentinel 3, SARI 5), when
SARI has fewer than three weeks (never a provisional week), when its file is missing, or, with a
warning, when the file is readable but its content is malformed (a count that is not a finite
non-negative number, a missing key); a file that is not JSON at all fails earlier in the job, as
before. One ladder for Bluesky and X, first that fits the platform's limit: both sentences with
the "am häufigsten" tail, both without it, Sentinel only, each with the short credit (`Quellen: AGES, MedUni Wien, DVSV`);
then as before without sentences: Datenstand and long credit, long credit, short credit. On X
every rung weighs 10 more (the link counts 23, `virenradar.at` on Bluesky 13), so X is tighter: the
longest Wochensatz (211) leaves it only the short credit at 269, and a Wochensatz above 222
characters leaves `text.x` out, with a warning. `x_thread` (X only, left out when empty) lists
reply texts for a thread under `text.x`: the Sentinel and SARI sentences `text.x` lost against the
top rung, whole and in the ladder's wording (Sentinel with its "am häufigsten" tail), with their own
credit (`Quelle: DVSV`, `Quelle: MedUni Wien` or `Quellen: MedUni Wien, DVSV`) and no link, each at
most 280 weighted (measured max 234, 257 with the hashtags; one reply holds both); a tail dropped
alone makes no reply; `text.x` is unchanged by it; Bluesky and Instagram have no thread. The
hashtags `X_HASHTAGS` (`#SARSCoV2 #Österreich`, 22 weighted in `text.x`, 23 in a reply) are added once, after
the rung and the thread are chosen so they never push a sentence into the thread: on their own line
before the link in `text.x` when that still fits 280, else as the last paragraph of the last reply
when that fits, else nowhere. `text.x` and `x_thread` are
written for a posting job outside this repository; nothing here posts to X. The
Datenstand line never stands next to a sentence (its SARI week is a provisional one). The Instagram
caption carries both long sentences and no Datenstand. Nothing is ever cut. The same step posts to
Bluesky (createSession, uploadBlob, createRecord with an image embed and a link facet in UTF-8 byte
offsets) when the secrets `BLUESKY_HANDLE` and `BLUESKY_APP_PASSWORD` exist; without them it only
writes the texts. Every Bluesky post gets the record key `week_rkey(post_id)` in `createRecord`: a
TID (atproto: 53 bits of microseconds, a 10-bit clock id, 13 base32-sortable characters) for Monday
00:00 UTC of its Abwasser week with clock id 0, so the key depends on the post id alone and a
repository holds one record per key: even with the state lost a week cannot get a second record.
Unverified: whether the PDS refuses or replaces a record under a key already taken (either way no
second post), and how the AppView treats a key whose time lies days before `createdAt`. Since a
taken key may be answered with HTTP 400 and an error token, no `createRecord` failure counts as
`refused`: each is "outcome unknown". Before uploading, two duplicate checks: `listRecords` (the
newest 10 posts, in key order: unverified), by text, Wochensatz or a `uri` ending in `/` + this
week's key; then `getRecord` on this week's key (`week_record`), which is exact where ten newer
records (replies, posts by hand) hide the week's record from the list. A record found there counts
as posted. Only HTTP 400 with the token `RecordNotFound` (`RECORD_NOT_FOUND`) means "no record";
that shape is the lexicon's error name and unverified against the live PDS until the first post
with it: if the PDS answers a missing record otherwise (a 404, another token), every run fails at
`getRecord` and nothing posts, so adjust `week_record` then. Both checks
fail closed on every attempt: a failed check (also an answer without `records`, a matching
record without `uri`, any other `getRecord` failure) is a failed post, retried next run, since posting
anyway after a lost `createRecord` answer would post the week twice. So a `listRecords` or `getRecord` outage
delays the post (within the 72 hours below). Once per `post_id`, so only when the Abwasser week moves: one post per Abwasser
week, so a Sentinel- or SARI-only entry rewrites the stored texts but posts nothing, and a post
already made is never redone for a changed sentence (`decide` returns `done` before any text is
looked at). A post that landed but was recorded as `failed` is recognised by the backstops
(`same_post`) by its exact text or by its first paragraph, the Wochensatz, which names the Abwasser
week: a Sentinel or SARI sentence that changed before the retry does not let it go out twice. Right
before the call that publishes (`createRecord`, `media_publish`) the state is saved as `failed` with
the attempted Wochensatz (normalised) appended to `heads`; a later failure for the same post id
keeps them (also a missing image, and `skipped-old` after 72 hours, so a later `post_current`
still finds the post), a success drops them, and the backstops match every stored head
too, so a Wochensatz that itself changed before the retry (revised Abwasser data) is still
recognised. A revised Wochensatz after a lost state push loses the heads too: on Bluesky the record
key still matches, on Instagram the write-ahead is pushed before publishing and settled by its
container (below).
The story keeps no heads (its backstop goes by time). A failure at `createRecord` or `media_publish`
whose outcome is unknown (`PostError.uncertain`: anything `error_class` does not call `refused`)
adds "outcome unknown" to its warning; it is only logged, the heads and the next run's backstop
settle it. `error_class` sorts a failure into `token` (Graph code 190), `blocked` (Graph
200/5258005), `refused` and `unknown`. Only `refused` is known to be definitive: on Bluesky an
HTTP 400 with an error token, except at `createRecord` (above), on Graph an HTTP 400, not `is_transient`, whose (code, subcode) is in
`IG_REFUSED` (36000/2207004 image too large, 36003/2207009 aspect ratio, from Meta's error code
list). Everything else is `unknown`: no answer, a 5xx, a 429, a missing or string code, and every
other Graph code, since Meta also sends temporary errors as HTTP 400 (-1/2207001, 24/2207008,
9007/2207027). Add a pair to `IG_REFUSED` only from Meta's list and only for a refusal that no
retry can change. The first run
with secrets records the current post id without posting (dispatch input `post_current` overrides,
also for an old one, but never posts one twice); a post id older than 72 hours is skipped; a failed
post is recorded as `failed` and retried by the next
run within those 72 hours, and never fails the job (warning annotation and job summary).
Each platform keeps `history`, its last 12 posted post ids (`posted_ids`: carried from post id to
post id; a state without it counts its own id when posted). A post id in it is `done`, also on a
`post_current` dispatch: when AGES withdraws a week, the earlier week comes back with a fresh feed
entry (a new 72 hours) and perhaps a revised Wochensatz the backstops miss. A post id whose Abwasser
week is older than the newest the platform has handled (posted, or its current state) is `backwards`:
warning "… not posted – Abwasser week went back", state unchanged, never posted. A social.json that
is unreadable or malformed (`state_problem`: per platform a canonical post id
`tag:virenradar.at,2026:post/Abwasser-YYYY-Www` with a valid ISO week, a known status, a string list
`heads`, a `history` of canonical post ids, a bool `fallback`, `attempted` only as `"video"`, and a `pending` that is a container
id whenever the key is there) never reads as empty: warning "social.json damaged", nothing written or posted on any
platform, dry run included, until it is repaired by hand on the data branch. A missing file is the
first run (every platform baselines). A post id whose week starts more than 14 days after the run
date (`FUTURE_WEEK`, a bad date upstream) is refused before anything is written ("Abwasser week in
the future"): once recorded it would rank above every later week and block them all as
`backwards`. Should such an id reach the state anyway, remove it by hand from each platform's `id`
and `history` on the data branch (set the entry to the last real week, or delete it to baseline).
A `pending` stored under another post id than this run's is settled before the Instagram feed
post (`PUBLISHED` records that week as posted, `EXPIRED` drops it, anything else holds the post).
`tools/test_post_social.py` runs first in the same job; if it fails, nothing is written or posted.
fetch_all_data.py builds og.png before the feed and adds a feed entry only when the image
succeeded, so a new text never pairs with last week's image. The texts, though, come from the
current data: so post_social.py writes and posts nothing while the newest feed entry's Abwasser week
differs from the data's newest one (warning "Feed and data weeks differ"; also when the feed is
ahead, after AGES withdrew a week; a dry run then shows no texts), or a retry or a `post_current`
dispatch would post one week's text under another week's `post_id`; the next run whose image
succeeds adds the entry and posts. `python3 tools/post_social.py --data-dir
<data checkout> --dry-run` prints what would be posted without any network call.

Instagram (Instagram API with Unified Login: `graph.facebook.com`, pinned to `v27.0` in `IG_GRAPH`,
token in the `Authorization: Bearer` header, JSON bodies; no Facebook Page needed, a business
portfolio is) posts when the secrets `INSTAGRAM_ACCESS_TOKEN` (system-user access token, expiry
"Never") and `INSTAGRAM_USER_ID` (the numeric Instagram professional account id, not secret but
kept next to the token) both exist; a token without a valid id gives a warning and no post. Same
`decide()` rules and its own `posted.instagram`, so enabling it or a `post_current` dispatch never
reposts to Bluesky. `fetch-data.yml` runs `post_social.py --platform bluesky`, then
`--platform instagram`, then `--platform instagram_story` as three separate steps, each followed by
its own push of social.json: each writes the shared texts, each changes only its own entries in
`posted`, and the state is saved right after each change (before any log line), so a later step's
hang, timeout or cancel cannot touch the state an earlier one already pushed. Feed post flow: duplicate check `GET /<id>/media?fields=id,caption,permalink` (newest
first; caption compared after NFC and whitespace collapse, or by its first paragraph as above; like Bluesky's it fails closed: a failed
check, an answer without `data` or a matching item without `id` is a failed post, retried next run), a token-less GET of the image URL that must return this
run's ig.jpg byte for byte (3 tries, 20 s apart), `POST /<id>/media` with `image_url`, `caption` and
`alt_text`, `GET /<container>?fields=status_code` (6 × 10 s), the write-ahead, `POST
/<id>/media_publish`, then `GET /<media>?fields=permalink` (best effort: a failure there still
counts as posted). A missing ig.jpg counts as a failed post, so the week is retried rather than
baselined.

Instagram write-ahead and `pending`. Right before `media_publish` the feed post saves its state as
`failed` with the heads and `pending`, the id of the container about to be published, and with
`--push-state` (set in fetch-data.yml, with `GITHUB_TOKEN`, on this step and the story's) commits social.json
("chore: record Instagram attempt") and pushes it to the data branch itself (`push_state`: `HEAD:data`, so also from a detached
checkout, 60 s, git's output never shown, since the push URL carries the token). A failed push raises before
`media_publish`: a failed post, nothing published, and `pending` is dropped again. A real run without
`--push-state` never publishes the feed post (warning "Instagram not posted", state unchanged); a dry
run needs none. So an attempt is always on the branch before it
can land, even when the push step after the post step is lost. The next run, after the caption
backstop and before anything else (also on a `post_current` dispatch), reads `GET
/<pending>?fields=status_code` (step `pendingStatus`): `PUBLISHED` records the week as posted
("existing post", no permalink, `container` in the state); `EXPIRED` (24 hours after creation) means
never published (Meta's container reference), and the post goes on. `FINISHED` stays open: the stored
attempt may have reached `media_publish` with an unknown outcome, and such a publish may still complete
(a listed refusal at `media_publish` or a failed push drops `pending`, so a stored one is never known
not to have reached it). It and any other status, a failed call or an
unreadable stored id is a failed post with the warning "Instagram outcome unresolved", and nothing
is posted while it stays so. Unverified: that a published container keeps answering `PUBLISHED`
and never turns `EXPIRED`; check once with the container id from the write-ahead commit, also a
day later. A `pending` settled `EXPIRED` is dropped from the state at once, so a later failure in
the same run never leaves it to be checked again. Manual exit for a `pending` that stays
unresolved: look at the account; if the week is there, set `posted.instagram` to `{"id": <post id>,
"status": "posted"}` on the data branch. Remove the `pending` key only after confirming on
Instagram that no post of the week exists and at least 24 hours after the attempt (the container
has expired); never while a delayed publish is still possible. If the post id is then older than
72 hours, the next run records `skipped-old`, so posting the week needs a `post_current` dispatch. `heads`, `pending`, the
carousel's `fallback` and the story's `attempted` stay with the state while the post id is the same (`carried`: a further
failure, a missing image, `skipped-old`) and go with `posted` or a new post id. Meta fetches the image
itself, from `raw.githubusercontent.com/<repo>/<data commit>/ig.jpg` (`--data-rev`, the commit the
data step pushed): the branch URL is cached for five minutes and could serve last week's image right
after the push. If Meta ever refuses that host (error 9004), `IG_IMAGE_URL` can point to jsDelivr's
`gh/<repo>@<sha>`. The token does not expire, so there is no refresh; Graph error code 190 (the int
`code`, `error_class`; a subcode 190 is not) gives the warning "Instagram token invalid or expired or revoked" (no comma: the runner cuts
warning titles at the first comma): generate a new token and run `gh secret set
INSTAGRAM_ACCESS_TOKEN`. Code 100, 10 or 200 at `recentMedia` (the first call): check
`INSTAGRAM_USER_ID` and that the account is still assigned to the app. `OAuthException-200-5258005`
(any step, the probe too) is an app block, not a refusal: on 2026-12-17 Meta blocked every call of
the app until the owner confirmed the developer account (developers.facebook.com/apps showed a
checkpoint "confirm your profile on Meta for Developers"); the token stayed valid and calls worked
again minutes after the confirmation. The feed post and the probe give it the warning "Instagram app
blocked by Meta (200-5258005)" and make no further call; the story keeps its own titles (its
`recentStories` check title, else "Instagram story post failed"). Graph errors reach the log
only as type, code and subcode, never the message. Two signatures would mean the request format
is wrong rather than the token, since the docs show Bearer header and JSON body only in shared
examples: `OAuthException-2500` or `-190` already at `recentMedia` with a fresh token (header not
accepted), `OAuthException-100` at `createContainer` (JSON body not parsed). The fallback would be
a form-encoded POST with `access_token` in the body; GETs would then need the token as query
parameter, which request() keeps out of logs but which is a URL. Not built; decide when seen.
A Graph API version expires about two years after its successor's release; calls to it are then
forwarded to the oldest available version, so raise `IG_GRAPH` in time (Graph API changelog).

Instagram story (`--platform instagram_story`, its own state `posted.instagram_story`, its own
step and push after the feed post's, the same two secrets and `decide()` rules; it neither waits for
nor touches the feed post, and enabling it baselines the current week like any platform). The API
sets no caption, alt text or sticker on a story, so it posts the image alone. Flow: backstop
`GET /<id>/stories?fields=id,timestamp,permalink` (step `recentStories`): a story has no caption and
Meta re-encodes the image, so any story with `timestamp` at or after `post_updated` counts as this
week's and is recorded as posted (the log says "existing story counted as this week's", as the feed
post's caption backstop says "existing post"); it fails closed like the feed check (a failed call,
an answer without a `data` list, an unreadable timestamp or such a story without an id is a failed post,
the image story included). The edge lists only the
last 24 hours, so a state lost for more than a day but less than 72 hours would post again, after
the first story has expired; and a story the owner posts by hand after `post_updated` suppresses
that week's automated one. Then the
same image URL check (`ig_story.jpg`), `POST /<id>/media` with `image_url` and
`media_type=STORIES` only, status poll, `media_publish` and best-effort permalink as for the feed
post (`publish_container`). With `story` in `SOCIAL_CAROUSEL` it posts the story video instead
(see Story video posts below).

Story errors. `OAuthException-10` at `createContainer` in the story step gets its own warning
"Instagram story refused (code 10)". Code 10 is a generic permission error; the reading that it
means a Creator account comes from one unofficial report ("The user is not an Instagram Business",
fixed there by switching to Business) and is unverified. Before switching virenradar.at from
Creator to Business (Instagram app: Settings > Account type and tools), weigh that the switch may
affect `INSTAGRAM_USER_ID`, the tester assignment of the app and with them the live feed post;
afterwards re-run `me/assigned_instagram_accounts`, check the id, and watch the next feed post. The
same code at `recentMedia` keeps the meaning above. Any other error at `recentStories` (code 190
keeps the token warning) gets the warning
"Instagram story /stories check refused": the docs list only Facebook Login permissions for that
edge, so it may be refused on Unified Login. Since the check fails closed, the story then cannot
post at all until that is resolved, either by dropping the backstop (and accepting the duplicate
risk) or by dropping the story. Open as of 2026-12-11: the docs settle neither question (the feed
post works with this Creator account); the first `post_current` dispatch after the deploy is the
probe for both `/stories` and story publishing, and a refusal records only `failed` for the story.
A first scheduled run after the deploy that already brings a new Abwasser week baselines the story
(first enable) while Bluesky and the feed post go out; a `post_current` dispatch then posts the
missing story.
The alt text (Bluesky and the feed post; the story has none) starts "Grafik von virenradar.at.";
no duplicate check or decision looks at it.

Instagram carousel probe (`--probe-instagram-carousel`, workflow_dispatch input
`probe_instagram_carousel`; its own step after the data push and the post steps, main only,
`continue-on-error`, 6 min). Before a carousel is ever posted it learns what the Graph API accepts,
on this data state's `images_instagram` set at the pushed data commit (`--data-rev`): the same image
URL check per file, four children `POST /<id>/media` with `image_url`, `is_carousel_item: true` and
`alt_text` (on a definitive refusal of the first child: once again without `alt_text`. Definitive
means HTTP 400 or 403 with an int Graph `code` (a missing or string code is inconclusive), decided
on that `code` and `is_transient`, which request() keeps on PostError with `error_subcode`: not code 190, not a
transient or rate-limit code (`GRAPH_TRANSIENT_CODES`: 1, 2, 4, 17, 32, 341, 613), not
`is_transient`, and not the app block 200/5258005, which the first live run on 2026-12-17 got for
a child with `alt_text`: it ends the probe with its own warning), status polls per
child, the parent with `media_type: CAROUSEL`, `children` as a JSON array (on a definitive HTTP 400 with code
100, not transient: as a comma string) and a fixed caption that says it is a test, and its status poll. It stops there: it never
calls `media_publish` (a test asserts it) and writes no file; Meta lets unpublished containers
expire. Everything shares one 240 s budget (`IG_CAROUSEL_BUDGET`, a call's timeout never runs past
it). The log has only step names and error tokens, plus in the probe alone Meta's
`error_user_title` of a Graph error (quoted, whitespace collapsed; only when the whole title is
letters, spaces and `' ( ) -`, with `.` and `,` only before a space or at the end, no digit, every
word at most 20 characters and the whole at most 120, else dropped whole, so no workflow command,
URL, id or token reaches the log; never `message` or `error_user_msg`), ending in "Probe result: IG_CHILD_ALT = …,
IG_CHILDREN = '…'; child status checks […], parent …" (exit 0); both parent forms refused means the
Instagram carousel commit does not merge (Bluesky may); the first child refused with and without
`alt_text` ends in "Probe result: children refused with and without alt_text – this account or app
may not be allowed to create carousels" (warning, exit 1; only when both refusals are definitive);
a token error (int code 190, also without `type`; a subcode 190 or a code "190" is not), a 429, a 5xx, a transient
code, a failed URL check, a container `ERROR` or the deadline is inconclusive (exit 1: fix and
rerun). Any call that ends past the budget, with an answer or an error, is the deadline, never a
finding. Locally:
`INSTAGRAM_ACCESS_TOKEN=… INSTAGRAM_USER_ID=… python tools/post_social.py --data-dir <data checkout>
--data-rev <data sha> --probe-instagram-carousel`. The live probe of 2026-12-17 (after the app
block above was lifted) gave "IG_CHILD_ALT = True, IG_CHILDREN = 'array'; child status checks [1,
1, 1, 1], parent 2"; `IG_CHILD_ALT` and `IG_CHILDREN` in post_social.py hold that, and the carousel
post uses them. Probe again before changing either.

Meta setup (owner, by hand; labels as in Meta's English UI, which changes often):
1. The Meta app belongs to the business portfolio and has the use case "Manage messaging & content
   on Instagram". Adding the Instagram account to the portfolio under Business settings is not
   needed on this path.
2. App Dashboard, tab "API setup with Unified login": create or select a configuration with
   "System-user access token", expiry "Never", permissions `instagram_basic` and
   `instagram_content_publish`.
3. "Generate access tokens" > "Add account": this invites the Instagram professional account as
   Instagram Tester. Accept it in Instagram on the web: Settings > Website permissions > Apps and
   websites > Tester invites.
4. "Generate token" (shown only once). Check that the configuration preview or the Access Token
   Debugger shows "Expires: Never"; otherwise the token dies silently and there is no refresh.
5. The account id for `INSTAGRAM_USER_ID`:
   `GET https://graph.facebook.com/v27.0/me/assigned_instagram_accounts?fields=id,username`
   with that token, e.g. in the Graph API Explorer (with this token `/me` is the system user).
6. `gh secret set INSTAGRAM_ACCESS_TOKEN` (paste at the prompt) and `gh secret set
   INSTAGRAM_USER_ID`.
Alternative, unverified for this API: a system user under Business settings > Users > System
users, assigned the app and the Instagram account (Assign assets), with Generate new token,
expiry Never and the same two permissions. Whether an app in development mode may publish to an
account of its own portfolio without App Review is not settled by the docs: the first
`post_current` dispatch shows it.

Repository size: every data commit stays in the `data` branch's history, the images included
(about 340 MB a year with the carousel; the story video, once per Abwasser week, adds about 75 MB).
The last step of `fetch-data.yml` reads the size from the REST API (`gh api repos/<repo> --jq
.size`, in kB, updated with some delay) and above 1 048 576 kB (1 GB, GitHub's recommended limit)
gives the warning "Repository above 1 GB" (a failed API call gives "Repository size check failed"). It only warns (`continue-on-error`), never fails the run;
what to do then (e.g. squashing the `data` branch history) is decided when it shows.

Carousel (`tools/build_carousel.py`, `tools/social/carousel.html`). Four slides per data state, each in
two sets: `carousel/ig-1.jpg … ig-4.jpg` (1080×1350, JPEG as `ig.jpg`) and `carousel/xb-1.png … xb-4.png`
(1200×1200, for X and Bluesky), plus `carousel/carousel.json` (version, fingerprint, per file path,
SHA-256, bytes, width, height). Slides: 1 Wochenüberblick (one row per source, map of the SARS-CoV-2
trend per plant, Datenstand in two fixed lines: the newest week per source with SARI's final week, and
SARI's provisional weeks, "SARI KW 49–50 vorläufig"), 2 Abwasser (one panel per virus with its own
scale, half a year), 3 Sentinel (share of the Einsendungen, twelve weeks, MedUni's colours with the
virus name on every line and number), 4 SARI (admissions per week from `sari/patient.json` as the
glance card, final week highlighted, provisional weeks hatched). Headlines: the Wochensatz's groups
(`group_parts`; Instagram with the plant counts, X/Bluesky the short form). Every line is descriptive
("Rein beschreibend, keine medizinische Beratung."); credits as `SOURCES` in build_og_image.py.
`slide_data` takes every number from build_feed (`virus_weeks`, `week_groups`, `sentinel_facts`,
`sari_facts`, `sari_weeks`, `sentinel_share`; the map projection and `plant_classes` live there too)
and returns None, so the post keeps its single image, unless every input is complete: Sentinel and
SARI facts (same lag rules as the sentences), Einsendungen in the newest Sentinel week, finite counts
in every charted week, Abwasser samples per virus spanning at least 22 of the chart's 26 weeks
(`WW_MIN_WEEKS`), at least one plant with a trend, and every plant with a trend on the map (a plant
renamed in the data gives the warning "Carousel left out": rebuild `geo/`). Slide 4's Datenstand is
the newest week of the `patient.json` series it charts, which can trail the SARI week of the page.
Mixed Abwasser weeks render with a week per group (on the X/Bluesky cover the row names only the trends,
its tag the range of weeks, "Abwasser · KW 49–50"). The template uses Inter only (embedded, no
fallback; the page waits for every weight it sets and fails unless the face loaded), Chromium renders
it at a fixed viewport, `de-AT`, UTC, device scale 1, no animation. Bytes still differ between
Chromium builds, so the set is rendered only when its fingerprint changes: sha256 over the slide
data, template, font, `favicon.svg` and `RENDERER_VERSION` (raise it only to render every set again
on purpose; a Playwright or Chromium bump leaves stored sets valid and needs none). `--check` prints
`stale=true` when a carousel is possible and the files do not match: by the same rules post_social
uses (`fresh_manifest`: the current fingerprint and exactly the eight paths in order; each file's hash,
size, type, dimensions and byte limit), so a set the posts cannot use always gets rendered again. The
gate (`CHECK`) fails the render on any page error, console warning or error, text outside the 34 px
margin or its card, X/Bluesky content outside the centred 16:9 band or a line cut by a 16:9, 3:2 or
4:3 crop, an xb-1 map narrower than 440 px or more than 24 px below its caption, cover rows that
overflow (they shrink from 38 to 30 px first, breaking only after a comma or before a parenthesis,
then wrap anywhere; on X/Bluesky the SARI row's week sits on its own line), a headline taller than
three lines (Instagram) or two (X/Bluesky) at full size (it shrinks to 40/36 px first), or an Instagram
cover map under 220 px high (a Wochensatz longer than three lines gives way to its short form there).
Figures too wide for their column shrink together, the cover's Datenstand lines shrink to stay one
line each, chart margins grow with the numbers, and a chart whose values all stay under a floor
(Sentinel 6 %, SARI 15) gets that fixed scale. Limits: 1 MB per PNG (Bluesky), 8 MB per JPEG.
`--promote` re-verifies the rendered set, removes the old manifest first and writes the new one last,
all in place (no temporary files for `git add -A` to find), so an interrupted promotion leaves an
unusable, stale set. social.json lists a set (`images` for xb,
`images_instagram` for ig: per slide `path`, `sha256`, `bytes`, `width`, `height`, `alt`) only when
it is fresh and complete: manifest of the current fingerprint, exactly the four paths in order, four
distinct files each matching hash, size, type and dimensions, every alt text at most `ALT_LIMIT`.
`carousel_sets` in post_social.py does all of that, importing build_carousel lazily, inside one
`try`: any error is the warning "Carousel unavailable" (exception type only) and no set, so the
single image and the texts never depend on it. Posting a set: see "Carousel posts" below. Alt texts (`alt_texts`,
the same for both sets) start "Grafik von virenradar.at.": 1 the Wochensatz, the Sentinel sentence
without tail, the long SARI sentence and the map's counts per class; 2 the newest Viruslast per
virus and the Wochensatz; 3 the Sentinel shares, Einsendungen and weeks; 4 the SARI admissions of
the final week and the provisional weeks. fetch-data.yml runs it as "Render carousel"
between "Fetch all data" and "Commit and push data" (main only, `continue-on-error`, 10 min): `--check`,
and only when stale the hashed `requirements-smoke.txt` (Playwright, imageio-ffmpeg), the Chromium headless shell
(`--only-shell`, no browser cache), `--render` into `$RUNNER_TEMP` and `--promote`. The data commit
carries the set, so there is one push and one `--data-rev`; a failed render never blocks that commit,
and a set that is not fresh is never posted. A set the gate rejects stays stale, so every later run (every six hours)
installs Chromium and tries again until the data changes: about 1–2 minutes and one "Carousel not
rendered" warning per run; the posts are not affected. Keep in step: the template's ECharts URL and
SRI, `VIRUS`/`MEDUNI`/`TREND` with `SARI_COLORS`/`SENTINEL_COLORS`/`MAP_PALETTE.light.trend` in
index.html, and the byte limits with post_social.py (test_carousel_data.py checks all of them).
`tools/test_carousel.py` renders `tools/testdata` and synthetic edge cases built from it (the
211-character Wochensatz, a falling week, mixed sample weeks, all six map classes, four- and five-digit
numbers, zeros, a year change), so they always run, plus today's data with `--data-dir` (skipped when
no carousel is possible there), through the same gate; it checks sizes and byte limits and that
`--render` writes a set `--check` accepts. smoke-test.yml runs it after the page check against the
live data branch, after the standard-library `tools/test_carousel_data.py`; it needs jsDelivr, so a red run can also mean the CDN or an unusual week. A layout
change to the template belongs there too. Locally (`python -m playwright install --only-shell chromium` once):
`uv run --with playwright --with pillow python tools/test_carousel.py --data-dir <data checkout> --out <dir>`
(`--out` keeps every image for a look by eye), then `uv run --with playwright --with pillow python
tools/build_carousel.py --data-dir <data checkout> --render --out <dir>`, `--promote <dir>` and
`python3 tools/post_social.py --data-dir <data checkout> --dry-run`, which lists both sets.

Story video (`build_carousel.py`, `carousel/story.mp4` and `carousel/story.json` on data). The four
`ig` slides, each padded to 1080×1920 with the slides' own background `#f5f4f0` (`STORY_BG`) at
y = 300 (`STORY_TOP`: the 1350 px slide centred in `STORY_SAFE` of build_og_image, so the story
header and reply bar never cover it), held 4 s each with a 0.5 s crossfade (16.5 s), H.264 High
4:2:0 CRF 26, GOP 120, no B-frames, 30 fps, plus a silent AAC track (mono, 48 kHz; Meta's docs do not
say whether audio is required), `-movflags +faststart -use_editlist 0` (Meta: moov at the front, no
edit list) and bit-exact flags with one thread, so one ffmpeg build gives the same bytes (about
1.4 MB). No own 9:16 layout and no "virenradar.at" bar: every slide's top line names the site.
`story_args` is the recipe. ffmpeg comes from the hash-pinned `imageio-ffmpeg` wheel in
`requirements-smoke.txt` (Linux: ffmpeg 9.0.2 static with libx264 and xfade), else ffmpeg on PATH.
`story.json` holds version, fingerprint (sha256 over `STORY_VERSION`, the Abwasser week and the
recipe), `week` (`2026-W50`, the post id's week), `sources` (the four ig SHA-256 it was made from)
and `file` (path, sha256, bytes, width, height, duration). It is rendered once per Abwasser week (an
owner decision, keeps the data branch at about +75 MB a year): `fresh_story(folder, week)` holds
when the manifest names the current Abwasser week and recipe and the video verifies (hash, size,
`mp4_info`: ftyp first, moov before mdat, no `edts` box, 1080×1920, `avc1` and `mp4a`, 16.5 s ±0.2,
at most `STORY_MAX_BYTES` 4 MB); a Sentinel- or SARI-only data state re-renders the carousel but
never the video, so the story of a later state shows the week's first slides. `--check` prints a
second line `story_stale=true` when a carousel is possible and no fresh video exists (a missing,
changed or interrupted one gets rendered again; `--promote-story` removes `story.json` first and
writes it last). "Render carousel" (10 min) runs, after the carousel's own render and promotion,
`--render-story --out $RUNNER_TEMP/story` and `--promote-story` when `story_stale=true` and the
video can be used: the step gets `SOCIAL_CAROUSEL` as the post steps do, and `carousel_switch` must
name the story, or the dispatch asks for the story video probe (no encode, no 1.4 MB commit while
the switch is off; switched on later, the next run renders the week's video); the video is
made from the promoted ig set in `data/carousel` (no Chromium needed), and a stale ig set or an
ffmpeg failure is the warning "Story video not rendered" (ffmpeg's last line only), retried next run.
The carousel's promotion never touches the video. post_social lists it (`story_video`, isolated like
`carousel_sets`: any error is "Story video unavailable" and the image story) only when
`usable_story` holds for this run's post id: `fresh_story`, and the ig set fresh for the current data
has exactly the four hashes in `sources`. After a Sentinel, SARI or Abwasser revision within the week
the video shows superseded slides, so the story takes its image (nothing renders again before the
next week). test_carousel_data.py keeps `STORY_TOP`/`STORY_BG` in step
with `STORY_SAFE` and the template's `--bg`, and `STORY_MAX_BYTES` with `IG_MAX_VIDEO_BYTES`;
test_carousel.py encodes the testdata set for real (spec, same bytes twice, a frame per slide with
the padding at the background colour; skipped without ffmpeg). Locally: `uv run --with playwright
--with pillow --with imageio-ffmpeg python tools/build_carousel.py --data-dir <data checkout>
--render-story --out <dir>` after `--render`/`--promote`.

Carousel posts. The repository variable `SOCIAL_CAROUSEL` (`gh variable set SOCIAL_CAROUSEL --body
bluesky`, later `bluesky,instagram`; `gh variable delete SOCIAL_CAROUSEL` turns it off, an empty
`--body` would prompt) reaches the post steps as env: a comma list of `bluesky`, `instagram`,
`story` (the story video; see Story video posts; only this token, `instagram_story` enables
nothing) (case and spaces ignored; any other name is ignored too, so check the dry run).
Unset: every post is the single image, as before. A platform posts its set only when the variable
names it, this run's social.json lists the set (`images` for Bluesky, `images_instagram` for
Instagram), the state of this post id has no `fallback`, and each file in the data checkout (the
pushed data commit) matches its listed `sha256` and `bytes` and passes the platform's type and
byte check (`carousel_files`); a mismatch is the single image without a flag. `decide()`, the post
id, the 72 hours and the texts do not change; a carousel post is recorded with `variant:
"carousel"`. Only a `refused` failure (`error_class`, above) leads to the single image, never an
`unknown` one: that fails the run, and the next one tries the carousel again (no counter; if a
carousel keeps failing `unknown`, delete the variable, or dispatch with `carousel=off`; see Manual run). `fallback: true` in the state (kept by
`carried` for this post id) makes every later attempt of the week single-image. The single image
follows in the same run only before the carousel's write-ahead; after it only a `refused` publish
call sets the flag, for the next run, so a fallback never follows a publish that may have landed. A flag set after
hour 66 leaves no scheduled run inside the 72 hours: dispatch `post_current` (single image, the same
checks). `python3 tools/post_social.py --data-dir <data checkout> --dry-run` names the variant per
platform ("Bluesky variant: carousel").

Bluesky carousel: `createSession`, `listRecords` and `getRecord` (as above, the record key included), four
`uploadBlob` (`carousel/xb-1…4.png`, at most 1 MB each), the write-ahead, one `createRecord` with
the record key and four `app.bsky.embed.images` entries (each with its `alt` and the listed
`aspectRatio`). Four images is Bluesky's limit per post (unverified here). A refused `uploadBlob`
saves `fallback` first and posts the single image in the same run; any other failure is a failed
post, without a flag. That includes every `createRecord` failure, a 400 too, since a taken record
key may answer that way: the post is failed with its heads and "outcome unknown", the next run's
`getRecord` finds the record or tries the carousel again. Worst case 9 calls of 30 s
(with the single image after a refused upload), inside the step's 5 minutes.

Instagram carousel (feed post only; the story is unchanged). After `check_jpeg(ig.jpg)`, the
`recentMedia` backstop (once) and the `pending` check (both as above, so also with the switch off
and on a `post_current` dispatch), inside one `Deadline(IG_CAROUSEL_BUDGET)` of 240 s
(`carousel_container`): per file the byte-for-byte URL check of `carousel/ig-N.jpg` at the data
commit, four children `{image_url, is_carousel_item: true, alt_text}`, each polled until
`FINISHED`, the parent `{media_type: CAROUSEL, children: [ids], caption}` and its poll; then the
write-ahead (pushed, `pending` = the parent), `media_publish` of the parent only and the
best-effort permalink. A call's timeout never runs past the budget, and only a spent budget
before a call or pause is the `deadline`; an error a call raises keeps its class, also past the
budget, except a failed URL check: once the budget is spent it is the `deadline` (a timeout cut short
by the budget says nothing about the file), so it never leads to the single image. What happens on a failure:

| Failure | `fallback` | Then |
|---|---|---|
| `recentMedia`, `pendingStatus`, the state push | no | failed post |
| `blocked` or `token`, up to `media_publish` | no | failed post with its own warning, no further call |
| a carousel file (local hash and type, or its URL check within the budget) | no | single image in the same run |
| a `refused` child or parent container | yes, saved first | single image in the same run, no second `recentMedia` |
| any `unknown` before the write-ahead (5xx, temporary 400, container `ERROR`, deadline, also a budget spent during the URL checks) | no | failed; the carousel again next run |
| a `refused` `media_publish` | yes, `pending` dropped | failed; the single image next run |
| any other `media_publish` failure | no, `pending` kept | failed; the next run settles the container first |
| the permalink | – | posted, as for the single image |

Consequence of that rule (an owner decision, kept on purpose): an `unknown` carousel failure
withholds the single image too. While it repeats, say a child container that keeps answering
`ERROR` or processing slower than the budget every run, the week gets no Instagram post at all,
until the 72 hours are over or the owner removes `instagram` from `SOCIAL_CAROUSEL` (the next run,
or a `post_current` dispatch, then posts the single image). The same holds for Bluesky's
`unknown` failures. Watch the "Instagram post failed" warnings while the switch is on.

Worst case 30 + 30 + 240 s, a single image after a refusal (450 s) and the state push (60 s), so
the feed step has 15 minutes; the story keeps 10. Slow processing at Meta or a failed data push
is a failed run, not a single image. Unverified, checked at rollout: that the media edge lists a
carousel with its caption (`GET /v27.0/<id>/media?fields=id,caption,media_type&limit=3`; if it
does not, the caption backstop misses it and only `pending` and the heads protect the week), and
that a published container keeps answering `PUBLISHED`. A `media_publish` that completes at Meta
late is covered: a stored `pending` that answers `FINISHED` holds the post until `PUBLISHED` or
`EXPIRED`. Rollout (the owner decides): merge with the variable
unset, then `gh variable set SOCIAL_CAROUSEL --body bluesky` before AGES publishes and watch that
run and the post; a week later `--body bluesky,instagram` and check the media edge as above (if
the carousel is not listed with its caption: back to `bluesky`). Also by hand, right after the
first carousel post and again a day later: read the published parent's `GET
/v27.0/<parent id>?fields=status_code` (the id is `pending` in that run's "chore: record Instagram
attempt" commit on `data`); both must answer `PUBLISHED`. An `EXPIRED` there would
let the `pending` check take a landed carousel for unpublished and post the week again when the
caption backstop misses it: back to `bluesky` until that is understood. Rollback: `gh variable delete
SOCIAL_CAROUSEL`, or revert the carousel commits; the record key and the pushed write-ahead stay.

Story video posts (`--platform instagram_story` with `story` in `SOCIAL_CAROUSEL`; opt-in, unset
is the image story exactly as before). The story posts the video only when this run's social.json
lists `video_instagram_story`, the story's state of this post id has no `fallback`, and the file in
the data checkout matches its listed sha256 and bytes, starts with an `ftyp` box and is within
`IG_MAX_VIDEO_BYTES` (`video_file`); else the image story without a flag. A live run whose
`--data-rev` is not a full 40-hex commit sha (none, a branch, a short sha) never posts the video
(such a URL is cached or mutable): "Story video: --data-rev is no commit sha, image story". After `check_jpeg` and the
`recentStories` backstop (unchanged, so it also catches a landed video), inside one
`IG_STORY_VIDEO_BUDGET` of 300 s (`video_container`): the byte-for-byte URL check of
`carousel/story.mp4` at the data commit (step `videoUrl`, content type per host: `IG_VIDEO_TYPES`),
`POST /<id>/media` with `media_type: STORIES` and `video_url` only, status polls every 10 s until
`FINISHED` (a `FINISHED` that arrives past the budget is the deadline); then `media_publish` and the best-effort permalink (`publish`), recorded as `variant:
"video"`. The host is `IG_VIDEO_HOST` (`raw`: `raw.githubusercontent.com/<repo>/<sha>/…`, served as
`application/octet-stream` with `nosniff`; `jsdelivr`: `cdn.jsdelivr.net/gh/<repo>@<sha>/…`, served
as `video/mp4`, owner-approved fallback host), to be set from the probe below. No heads for the
story. The video's write-ahead is `attempted: "video"` plus `pending`, the container about to be
published: right before the video's `media_publish` both are saved and, with `--push-state` (the
story step sets it, with `GITHUB_TOKEN`), committed and pushed as for the feed post; a failed push
publishes nothing (failed post, `pending` dropped, `attempted` as it was, no flag), and a real run
that would post the video without `--push-state` posts nothing for the story ("Instagram story not
posted"); the image story needs no push. The next run settles `pending` right after the
`/stories` check and before anything else, as the feed post does (`pending_published`), since
`/stories` lists only 24 hours of the 72: `PUBLISHED` records the week as posted ("existing story",
`container` in the state), `EXPIRED` drops `pending` and goes on, and `FINISHED`, any other status
or a failed call is a failed post with the warning "Instagram story outcome unresolved", nothing
published (a stored id state_problem rejects is "social.json damaged" before that; `publish` checks
every container id by the same rule, a JSON number as its decimal string, before any write-ahead,
so none is ever written); this holds with the switch off or the video unlisted too. A refused
`media_publish` drops `pending`. `attempted`, `pending` and `fallback` are kept per post id
(`carried`) and dropped with `posted` or a new post id. `fallback` is set only by a refusal before
any video `media_publish` of the post id (a refused container); once `attempted` exists nothing sets
it, since a refused retry proves only that the retry failed; a state with both (only by hand) gets
a warning, and `attempted` wins. With `attempted` the week never switches to the image story (a
landed video both checks miss would get a second story): a run with the video usable retries it
(after an `EXPIRED`, a new container), every other run (video no longer listed, e.g. revised slides;
`story` out of the switch; no commit sha; a URL check or a refused container that would give way to
the image) fails with the warning "Instagram story video outcome unknown – not switching to the
image" and posts nothing. Manual exit, as for the feed post's `pending`: check the account; a story
shows only 24 hours, so look in the story archive. If the video story is there, set
`posted.instagram_story` to `{"id": <post id>, "status": "posted"}` on the data branch. Remove
`pending` only when sure no story of the week landed and at least 24 hours after the attempt;
remove `attempted` only when sure none landed (the next run tries the video, or the image without
the switch). Past 72 hours that run records `skipped-old`: dispatch `post_current`. Failures, by the carousel's rule (`variant_post`, shared
with the feed carousel):

| Failure | `fallback` | Then |
|---|---|---|
| `recentStories` | no | failed post, as before (an app block on a video run gets `IG_BLOCKED_TITLE`) |
| no video listed, or the file off its listing | no | image story in the same run |
| the video URL check within the budget (not served yet, other bytes or content type) | no | image story in the same run |
| `token` or `blocked`, up to `media_publish` | no | failed post with the token title or `IG_BLOCKED_TITLE` (the image story keeps its own titles), no further call |
| a `refused` create call (an `IG_REFUSED` pair), no `attempted` yet | yes, saved first | image story in the same run, no second `recentStories` |
| any `unknown` before `media_publish` (5xx, 429, temporary 400, code 10, container `ERROR` or `EXPIRED`, the deadline, also a budget spent during the URL check) | no | failed; the video again next run |
| a `refused` `media_publish` | no, `attempted` kept, `pending` dropped | failed; the video again next run, never the image story |
| a failed write-ahead push | no, `attempted` as before, `pending` dropped | failed, nothing published; the video again next run |
| any other `media_publish` failure | no, `attempted` and `pending` kept | failed; the next run's `/stories` check, then `pending`, settle it, never the image story |
| the permalink | – | posted |

A video subcode such as 352/2207026 ("unsupported video format", from memory of Meta's list) is
not in `IG_REFUSED` and so `unknown` (owner decision): add a pair only once it is verified on Meta's
list and cannot change on retry. So, as for the carousel, an `unknown` video failure withholds the
image story too until the 72 hours end, `story` leaves the variable, or a dispatch runs `-f
carousel=off -f platforms=instagram_story` (neither once `attempted` is set: see above). The step has 18 minutes (900 s at worst).

Story video probe (`--probe-instagram-story-video`, workflow_dispatch input
`probe_instagram_story_video`; its own step after the carousel probe, main only,
`continue-on-error`, 10 min). On this Abwasser week's listed video at the pushed data commit, per
host in order (`raw`, then `jsdelivr`): the URL check, a STORIES container with `video_url` and its
status checks until `FINISHED`, all in one 480 s budget (`IG_STORY_PROBE_BUDGET`, strict as the
carousel probe's). A definitive refusal of the container (`probe_refused`, the carousel probe's rule)
moves on to the next host; a container `ERROR` (it may be the file, not the host), token, block,
transient codes, 429, 5xx, a failed URL check and the deadline are inconclusive (exit 1: rerun). It never calls `media_publish` and writes no
file. The log ends in "Probe result: IG_VIDEO_HOST = 'raw'; container FINISHED after N status
checks (T s); nothing published" (set `IG_VIDEO_HOST` to it, and size `IG_STORY_VIDEO_BUDGET` at
about three times T), or the warning "Instagram story video refused" when both hosts refused it
(keep `story` out of the variable). Not probed yet. Unverified until then: whether Meta takes a video
from raw (octet-stream, nosniff); whether the silent AAC track is needed; processing time; that a
video story is listed by `/stories` with a `timestamp` (the backstop depends on it); whether a
Creator account may publish video stories; Meta's codes for a refused video. Not built, the exit if
both hosts fail: `upload_type=resumable` (bytes to `rupload.facebook.com`, no public URL).
Rollout (owner): merge with the variable unchanged (the video is encoded only when the switch names
`story` or the story probe is requested, so nothing is rendered or listed yet and the story stays the
image); dispatch `-f probe_instagram_story_video=true` and set `IG_VIDEO_HOST`; one
manual video story with `-f carousel=story -f platforms=instagram_story` for a week whose story is
not out yet; check it on the account (plays 16.5 s, nothing covered) and that `GET
/v27.0/<id>/stories?fields=id,media_type,timestamp` lists it; then add `story` to the variable.
Rollback: remove `story` from the variable.

Manual run. `fetch-data.yml`'s dispatch has, next to `post_current`, `probe_instagram_carousel` and
`probe_instagram_story_video`, two choices; a scheduled run has no inputs and behaves as their
defaults. `carousel`: `switch` (default, the variable `SOCIAL_CAROUSEL`), `off` (single image on
every platform and the image story; the step gets `SOCIAL_CAROUSEL=off`, a keyword `carousel_switch`
reads as none, like `none`, since an empty value would fall through to the variable), `bluesky`,
`instagram`, `story`, `both` (`bluesky,instagram`) or `all` (`bluesky,instagram,story`) (replace the
variable for this run; all three post steps get it). `platforms`: `all` (default), `bluesky`, `instagram` or `instagram_story`: only that platform's
post step and its push run; fetch, render, data commit, the post tests, the probes and the size check
always run. A dispatch with `probe_instagram_carousel` or `probe_instagram_story_video` runs no post
step and no state push at all (fetch, render and the data commit still run), so a probe can never
publish a week that happens to be due. Neither input bypasses anything: `decide()`, the 72 hours, the heads, the backstops, a
stored `pending` (settled first, so a container that may have published still holds the week) and
`history` apply as on a scheduled run; only `post_current` widens `decide()`, as before. Typical uses:
retry one platform (`gh workflow run fetch-data.yml -f platforms=bluesky`); get the week out past a
carousel that keeps failing `unknown` without touching the variable (`gh workflow run fetch-data.yml
-f carousel=off -f platforms=instagram`; a `fallback` or failed state of the week then takes the
single image); try a carousel once before setting the variable (`gh workflow run fetch-data.yml -f
carousel=bluesky -f platforms=bluesky`, add `-f post_current=true` for the baselined first week).

X posting job (outside this repository, private). It reads `social.json` and every image at the
commit that last changed `social.json`, never the branch URL (cached per file, so revisions could
mix); a fetch-data run adds up to four state-only commits. `images`, when present, are four `{path,
sha256, bytes, width, height, alt}` (`carousel/xb-N.png`, at most 1 MB each): verify each `sha256`
and attach them in order with their `alt`. No `images`, a hash mismatch or a refused upload: post
`image` (`og.png`, verified the same way) instead, and decide that before the create call, never
after it. Text `text.x`, replies `x_thread`; deduplicate on `post_id`. Store the attempt durably
before each create call, then the id of the head and of every reply as each lands; a retry goes on
after the last stored reply, and after an unknown outcome it reads the account's recent posts first.
It ignores `video_instagram_story`.

## Development
```bash
# Start local server
python3 -m http.server 8080

# Open in browser
open http://localhost:8080
```

## Deployment
Automatic via GitHub Actions on push to `main`. Live at: https://virenradar.at (custom domain; https://pasrom.github.io/wastewater/ redirects there)

After each successful deploy, `smoke-test.yml` waits until the new commit is served and runs
`tools/smoke_test.py` in Chromium and WebKit: text visible with a stalled chart CDN, every feed
loaded, no JavaScript errors, no sideways scroll at 390 px (also with every `<details>` opened),
nav controls on screen, an offline reload from the service worker's copy (Chromium), and the map
list against `verify_map.py` for the default week, the combined signal against `verify_signal.py`
for every week, each drawn tail starting on its solid line, its tooltip on screen at 390 px and its
synthetic edge cases (Chromium). At 1280 px it also saves the wastewater and the signal chart
and checks the PNG downloads' file names. A new
section that can fail on a phone belongs there too. Run it locally before pushing:
`uv run --with playwright python tools/smoke_test.py --url http://localhost:8080/ --data-dir <data checkout> --chrome`

Offline copy (`sw.js`): every request it handles (same origin, raw.githubusercontent.com, the
ECharts file on jsDelivr; never GoatCounter) goes to the network first, exactly as without a worker;
only a network request that fails twice (offline) is answered from the cache, an HTTP error passes
through. So an online reader never gets an older page than without it. The cache keeps one fixed
name (`virenradar-v1`) across deploys and `sw.js` is not stamped, so a deploy does not throw away
the offline copy; same-origin files are stored under their path without the query string
(`style.css?v=…`, shared links), so each keeps one entry. A changed `sw.js` takes over once no tab
uses the old one (no `skipWaiting`) and deletes caches of other names. An app opened from the home
screen reloads when it comes back online after more than six hours (no reload button there).
Cached answers carry `x-sw-cached-at`; `fetchData` turns that into the "Offline – angezeigt wird der
Stand vom …" note (`#offline-note`). On the first visit the page posts the URLs it used to the worker
(`keep-urls`), so offline works from the second open on. Do not switch any route to cache first.

## Code Style
- Comments in English
- UI text in German (Austrian dashboard)
- Use camelCase for function and variable names

## Commit Convention
Use [Conventional Commits](https://www.conventionalcommits.org/):

```
<type>(<scope>): <description>

[optional body]
```

### Types
| Type | Description |
|------|-------------|
| `feat` | New feature |
| `fix` | Bug fix |
| `docs` | Documentation only |
| `style` | Formatting, no code change |
| `refactor` | Code change without feat/fix |
| `perf` | Performance improvement |
| `test` | Adding tests |
| `chore` | Maintenance, dependencies |
| `ci` | CI/CD changes |

### Examples
```bash
feat(chart): add location selector dropdown
fix(data): refuse a truncated SARI export
docs: update README with deployment instructions
style(css): improve mobile responsiveness
chore(deps): update ECharts to 5.5.1
ci: add GitHub Actions workflow for deployment
```

## Sections in index.html
Each section has its own block in the inline script, headed `// ==================== N. Name`.
Every ECharts instance is listed in `CHART_REGISTRY` (in the boot block: `el`, `get`/`set` of its
module-level `let` variable, `render`, `dep`, and for a chart with a save button the image texts
`sources`, `controls`, `note`, `heading`, `footnote`, `stand`); theme switch, resize and the PNG
export read it, so a new chart needs an entry there. Renderers draw only through their module
variable and take colours from `themeMode()`; page DOM a renderer colours with the palette
(location swatches, map legend dots, map list, Österreich line) is wrapped in `if (!exportLight)`.
Every time chart takes its initial dataZoom window from `rangeZoom(labels, toDate)` (category axis)
or `timeZoom(series)` (time axis): shared control "Saison / 1 Jahr / Alles" in the sticky nav,
`timeRange`, clamped so at least 8 weeks of the chart's own data stay visible. A new time chart
should do the same and use `TIME_X_AXIS` (German month labels). Numbers in tooltips and labels go
through `fmtDe`/`compactNumber` (dot grouping, decimal comma, real minus sign).
9. Lage auf einen Blick (first card under Überblick) — `weekSummary` (Wochensatz over the table: AGES Österreich trend word per virus at its newest sample week; for a rising/falling virus "N von M Kläranlagen steigend/sinkend", counted over plants with a trend that week; viruses without a count sharing a word are grouped; one function so a feed or preview image can reuse the definition), `renderGlance` (newest week per virus: AGES Österreich trend as arrow + word (`TREND_CLASSES`, the same words as the map), Sentinel positivity, SARI admissions AT in the newest final week (keep `sentinel_facts`/`sari_facts` in tools/build_feed.py, which put these numbers into the weekly post, in step with `glanceSentinel`/`glanceSari`/`sariGlanceWeeks`); a week shared by all viruses goes to the column header, provisional weeks and "x von y" go to the `<details>` list, Mein Bundesland to its own line under the table), refreshed by every feed via `refreshGlance`; the Impfplan hint is calendar-based (Sep–Dec), never data-triggered. The follow line under the card's `<details>` (`.glance-follow`, "Jede neue Abwasser-Woche automatisch:") offers the weekly posts as plain links: Bluesky, Instagram and X with single-colour Simple Icons glyphs (CC0) inline as SVG, and "Feed (Atom)"; no embeds or widgets, so no third-party script. The footer repeats them in its line "Neue Wochen". "Wie lese ich das?" (`details.glance-guide`, static text in the card) says per source what it measures, its delay and what it cannot say; its facts come from the AGES dashboard (20 plants, weekly 24 h sample, about half the population), the MedUni Sentinel pages and the SARI dataset description on data.gv.at; recheck them when a source changes its programme. "Mein Bundesland" (`myRegion`, `setMyRegion`; its select `#my-region` sits in the sticky nav next to the time range): it sets the starting value of the linked SARI selects, adds the Land to the incidence selection (and on clearing removes it only if it added it), outlines it on the map (`geo.regions`) and adds its SARI line under the table. Shareable link (`SHARE_PARAMS`, `shareUrl`, `noteViewChange`): `?virus=&kw=YYYY-WW&zeitraum=saison|jahr|alles&bl=` sets map virus, map week, time range and Mein Bundesland for that visit without storing them; the URL is rewritten with `history.replaceState` only once a visit came from a link or the reader changed one of those controls; `kw` is omitted while the map shows its default week; the "Ansicht teilen" icon button (`#share-link`, sticky nav next to the theme toggle) opens the system share sheet on touch devices and copies elsewhere; the link carries the hash of the group in view (highlighted chip), none at the top. "Neu seit deinem letzten Besuch" (`noteVisit`, `#visit-news` under the Datenstand line): once every feed has settled, the newest ISO week per source (`freshness`) is compared with localStorage `lastSeenWeeks` (`{Abwasser, Sentinel, SARI: "YYYY-Www"}`, only on this device) and then stored; a hint names sources with a newer week, nothing on a first visit, with blocked storage or for a source unknown last time; a source that failed to load keeps its old week. ECharts loads at the end of the body; a tiny `<head>` script sets the theme before first paint, and the guard right after the CDN script marks every card when ECharts is missing
0. Map by Bundesland — `loadMapAssets`, `plantTrend` (AGES trend rule: OLS over a plant's last ≤4 samples within 5 calendar weeks, slope/mean; same thresholds as the AGES trend map, which only shows the current week and publishes no data file, so it was checked by reading its rendered markers: 60/60 plants on 2026-11-16; `tools/verify_map.py` reimplements it independently), `mapModel`, `renderMap`, `renderMapList`
1. Wastewater — `extractWastewaterTraces`, `renderWastewater`; SARS-CoV-2 marks the switch to AGES's monitoring (`programmeStartSeries`, 2025-11-17, as on AGES's chart). The location list also offers the nine Bundesland curves of the former programme (`loadWwArchive`, keys `bl:<SARI code>` via `isArchiveLoc`/`wwLabel`/`wwTrace`, so the Land Wien never collides with the plant Wien): SARS-CoV-2 only, dashed, ending November 2025, sharing the plants' 8 colour slots; thinned to Mondays and Thursdays on load so the axis tooltip still matches Österreich's samples; with one ticked, `wwZoom` opens the window at least a year before the switch, since "1 Jahr" and "Saison" start after the curves end. They are daily curves smoothed by AGES, in the same unit, but from 48 plants: checked against the current Österreich series they follow the same course at a level that drifts (median 0.82, quartiles 0.6–1.05), so they are shown next to the current data, never joined to it
1b. SARS-CoV-2 variants (`#varianten`, in the Abwasser group) — `loadVariants`, `renderVariants`: stacked weekly share per variant group (time axis, `timeZoom`; a null point after a week followed by a pause, so months without sequencing stay empty, and a lone week between two pauses gets a second point on its Sunday so it is drawn; legend limited to groups present in the selected window) and a bar chart of plants with each group in the newest week, single variants in the tooltip. The bar export has no date: `variant_week_date` in the pipeline names the week only when the bar groups match the groups of the trend's newest week, else the heading says "jüngste ausgewertete Woche". Colours are AGES's own (stored per group in the file), which reuse eight colours for 16 groups. The pipeline does not age this file: sequencing pauses for weeks at low signal
2. Combined signal — `calculateZScores` (per source the deviation of a week from the 26 calendar weeks before it, in population SDs; fewer than 8 weeks in that window or no variation gives no value, never 0, since a 0 would be averaged in as "normal"), `getSentinelWeekly` (positivity via `sentinelShare`, a week without record or Einsendungen left out; its SD is floored at one sample's share, so one detection moves the score by at most 1), `getSariWeekly` (admissions without the newest `SARI_PROVISIONAL_WEEKS`: across the data branch's history a first report is a median 47 % of the final count, after two weeks 86 %), `computeCombinedSignals` (inputs are parameters for the smoke test; per virus the mean over the sources with a value up to `endWeek`, the newest week all its sources have, with `sources` per week; after it a "vorläufig" tail from the non-SARI sources that have a score at `endWeek`, for as long as each of them keeps one (a source scored only later stays out, one that loses its score ends the tail at `tailEnd`), so its slope never compares different source sets; it is drawn level-shifted, the last full value carried forward by the tail's own changes (`shift` = full − tail at `endWeek`, `tailShown`), so it starts on the solid line instead of a vertical jump, and the tooltip also gives the unshifted value ("Sentinel allein …"; `axisTooltip` rows are blocks, so a value too wide for a phone drops below its own name); Gesamt and its drawn tail only where all three viruses have a value, the tail being the mean of the drawn virus tails), `renderCombinedSignal` (straight lines with a null at a gap, tails dashed under the same legend name, tooltip names the sources where not all count and shows a virus once at the join week, `#combined-note` and the saved image give "Mit SARI bis …, gestrichelt fortgeschrieben bis …" and, where Abwasser and Sentinel end in different weeks, how far each reaches, since the earlier one ends the line, also a source that stopped updating). The score measures change against the previous half year, not the level, and is routinely above +2 at the start of an autumn wave; the Lesart says so. Known limit: influenza and RSV wastewater were 0 for months, so their first non-zero weeks get no value (SD 0) and, once in the baseline, very large ones. `tools/verify_signal.py` reimplements it independently and the smoke test compares every value; keep both and the Lesart in step
2b. Season comparison — `seasonWeekly` (weekly values per source), `seasonSeries` (split into seasons KW 36–KW 35, null point at a missing week), `renderSeason`; not tied to the time-range control
3./4. Sentinel bar chart and heatmap — one card, one toggle (`sentinelMode`): Absolut, Positivrate (share of the Einsendungen) and Erregeranteil (share of all virus detections of the week, the figure MedUni quotes in its updates; higher, since samples without a finding do not count); `sentinelBase` gives the denominator; `renderSentinelBar`, `renderSentinelHeatmap`
5. SARI admissions — `renderSari`
6. SARI incidence — `incidenceWeekly` (cases, population, rate per week), `renderIncidence`
7./8. Demographics and age heatmap — `demoPopulation` (the only per-100k denominator), `renderDemographics`, `renderAgeHeatmap`

Layout: cards are grouped under `h2.group-heading` (Überblick = Lage auf einen Blick + map + combined signal + season comparison, Abwasser, Sentinel, Krankenhaus) with
card titles as `h3` (inside `.card-head`, the two `h4.sub-heading` inside `.sub-head`, each with its save button); the sticky `.section-nav` links to those ids (`#karte`, `#abwasser`, `#sentinel`,
`#spital`, `#alter`). Each chart and its `.loading-msg` sit in a `.chart-wrap`, so "Lade …" overlays
the reserved chart area; add `notice-msg`/`error-msg` to a status that stays visible after render, or it
covers the chart. The SARI Bundesland/Station selects are linked (`linkSelects`): a new SARI chart with
those filters joins `SARI_REGION_SELECTS`/`SARI_STATION_SELECTS`.

Bild speichern: every chart but the demographics timeline has an icon button `.chart-save`
(`data-chart` = its `CHART_REGISTRY` key) beside its heading, enabled once its listener exists; a
chart still loading, failed (`.failed`) or empty (no series but `__` overlays) is caught at the click
with a toast. `saveChartImage` → `renderLightCanvas` re-runs the chart's own renderer into a detached
light-theme instance (`exportLight` makes `themeMode()` return light; entries sharing a renderer,
the two variant charts, are swapped together) with `animation: false` (else bars are read at height
0), `progressive: 0` on every series (else a heatmap comes out part blank), no toolbox and scroll
legends turned plain, then `copyChartView` copies zoom, legend selection and visual-map range from
the on-page chart; `fitWrappedLegend` makes the image taller and moves the grid down when the plain
legend wrapped (it reads the undocumented `getViewOfComponentModel`, guarded, so check it on an
ECharts update), and `renderToCanvas` reads it at 2×. It re-renders rather than cloning `getOption()`, which carries the
dark theme's colours. `composeImage` adds on a white canvas the card title, the chart heading, a
line with the current choices and the notices the page shows under the chart (`controls`, `note`:
missing sources, SARI week not yet published), the map's caption (`legendCaption`: what areas and
circles stand for) and trend legend, the sources
(`SOURCE_CREDIT`, `MAP_CREDIT`, worded as `SOURCES` in `tools/build_og_image.py`; keep them in
step), "virenradar.at · Datenstand …" from `freshness` (variants: the trend's newest week, the bar
chart's dated week or none) and footnotes (provisional SARI weeks, the SARI Normal/Intensiv key). File name `virenradar-<key>-YYYY-MM-DD.png`. Touch devices with
`navigator.canShare({files})` get the share sheet (files only, built synchronously so it stays in the
click's user activation), others a download; feedback goes to the nav's `#share-status` toast.
