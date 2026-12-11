#!/usr/bin/env python3
"""Share preview image (Open Graph) and Instagram image for virenradar.at, written to the data branch by the data job.

og.png is a 1200x630 PNG that messengers show next to a shared link: the page
title, the page's Wochensatz, a map of Austria with the 4-week trend of
SARS-CoV-2 (the map's default virus) at every AGES plant, the Datenstand and
the sources. ig.jpg is the same content as a 1080x1350 (4:5) JPEG for the
Instagram post (tools/post_social.py), with the sentence and map set larger,
and ig_story.jpg the same again as a 1080x1920 (9:16) Instagram story.
The sentence and the trend come from build_feed / verify_map, so the images say
exactly what the page and the feed say. Nothing in them depends on the run date:
a fetch without new data produces the same bytes and leaves the files untouched.

Usage: python3 tools/build_og_image.py --data-dir <checkout of the data branch>
       (writes og.png, ig.jpg and ig_story.jpg)
"""

import argparse
import io
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from build_feed import kw, newest_weeks, week_summary
from verify_map import monday, plant_series, trend

OG_FILE = 'og.png'
IG_FILE = 'ig.jpg'
IG_STORY_FILE = 'ig_story.jpg'
GEO_DIR = Path(__file__).resolve().parent.parent / 'geo'
W, H = 1200, 630
IG_W, IG_H = 1080, 1350  # 4:5, the tallest ratio Instagram accepts for a feed image
# 9:16, Instagram's story format. The app lays its header over the top 250 px. On
# current phones the reply bar sits below the 9:16 frame; on shorter screens it covers
# about the bottom 220 px, so all of the story stays between those two edges.
STORY_W, STORY_H = 1080, 1920
STORY_STAND_PX, STORY_SOURCES_PX = 24, 22  # read on a phone held at arm's length
STORY_SAFE = (250, 1700)  # clear of the app's header (top) and reply bar (bottom)
STORY_MAP_H = 560
SCALE = 2  # drawn at twice the size, then downsampled: smooth edges without per-shape antialiasing
MAP_VIRUS = ('sarscov2', 'SARS-CoV-2')

# Light theme of the page: CHART_INK, MAP_PALETTE.light, --accent
INK, MUTED, ACCENT = '#2c3e50', '#666666', '#3498db'
SURFACE, LAND = '#ffffff', '#ecebe8'
TREND = {'down': '#1a9a8a', 'stable': '#8a8984', 'up': '#ef8f66', 'strong': '#b31b25',
         'low': '#8a8984', 'none': '#b9b8b3'}
RING = ('low', 'none')  # drawn hollow, as the legend dots on the page
LEGEND = [('down', 'sinkt'), ('stable', 'stabil'), ('up', 'steigt'), ('strong', 'steigt stark'),
          ('low', 'niedrig'), ('none', 'keine Daten')]
SOURCES = ('Quellen: AGES (Abwasser), MedUni Wien (Sentinel), Dachverband der SV-Träger '
           '(SARI, CC BY 4.0) · Karte: Statistik Austria (CC BY 4.0), EEA')
NO_SENTENCE = 'Abwasser: derzeit keine aktuellen Daten.'

# DejaVu (fonts-dejavu-core, ensured by fetch-data.yml). No fallback: Pillow's
# bundled font has no umlauts and would publish "Kl?ranlagen"; better no new image.
FONT_DIRS = [Path('/usr/share/fonts/truetype/dejavu')]


def load_fonts(dirs=FONT_DIRS):
    """(regular, bold) font factories by pixel size at the drawing scale."""
    for d in dirs:
        reg, bold = Path(d) / 'DejaVuSans.ttf', Path(d) / 'DejaVuSans-Bold.ttf'
        if reg.exists() and bold.exists():
            return (lambda s: ImageFont.truetype(str(reg), s * SCALE),
                    lambda s: ImageFont.truetype(str(bold), s * SCALE))
    raise FileNotFoundError(f'DejaVuSans.ttf and DejaVuSans-Bold.ttf not found in {[str(d) for d in dirs]}')


def wrap(draw, text, font, width):
    """Greedy line breaks at spaces; 'KW 47/2026' stays on one line."""
    lines, line = [], ''
    # split(' ') rather than split(): the no-break space after KW must survive
    for word in text.replace('KW ', 'KW\u00a0').split(' '):
        trial = f'{line} {word}'.strip()
        if line and draw.textlength(trial, font=font) > width:
            lines.append(line)
            line = word
        else:
            line = trial
    return lines + ([line] if line else [])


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


def draw_map(draw, box, classes, dot=9):
    """Länder outlines and one dot per plant (radius `dot`), equirectangular with
    the longitude scaled by cos(47.5°) so Austria keeps its familiar shape."""
    geo = json.loads((GEO_DIR / 'bundeslaender.json').read_text(encoding='utf-8'))
    plants = json.loads((GEO_DIR / 'plants.json').read_text(encoding='utf-8'))['plants']
    kx = 0.6756
    rings = []
    for f in geo['features']:
        polys = f['geometry']['coordinates'] if f['geometry']['type'] == 'MultiPolygon' else [f['geometry']['coordinates']]
        rings += [ring for poly in polys for ring in poly]
    xs = [lon * kx for r in rings for lon, _ in r]
    ys = [lat for r in rings for _, lat in r]
    x0, y0, x1, y1 = box
    s = min((x1 - x0) / (max(xs) - min(xs)), (y1 - y0) / (max(ys) - min(ys)))
    ox = x0 + ((x1 - x0) - (max(xs) - min(xs)) * s) / 2
    oy = y0 + ((y1 - y0) - (max(ys) - min(ys)) * s) / 2
    proj = lambda lon, lat: (ox + (lon * kx - min(xs)) * s, oy + (max(ys) - lat) * s)
    for r in rings:
        draw.polygon([proj(*p) for p in r], fill=LAND)
    for r in rings:
        draw.line([proj(*p) for p in r] + [proj(*r[0])], fill=SURFACE, width=2 * SCALE)
    rad = dot * SCALE
    for p in sorted(plants, key=lambda p: -p['load']):
        cls = classes.get(p['name'], 'none')
        x, y = proj(p['lon'], p['lat'])
        if cls in RING:
            draw.ellipse((x - rad, y - rad, x + rad, y + rad), fill=SURFACE, outline=TREND[cls], width=3 * SCALE)
        else:
            draw.ellipse((x - rad, y - rad, x + rad, y + rad), fill=TREND[cls], outline=SURFACE, width=2 * SCALE)


def fit_sentence(draw, sentence, reg, sizes, width, band):
    """(font, line step, lines) at the largest size whose lines fit the band height:
    a longer sentence (viruses with different weeks) is set smaller instead of
    pushing the map down."""
    for size in sizes:
        f, step = reg(size), round(size * 1.4) * SCALE
        lines = wrap(draw, sentence, f, width)
        if len(lines) * step <= band:
            break
    return f, step, lines


def map_heading(data_dir):
    """Trend class per plant and the two heading lines over the legend."""
    classes, week = plant_classes(data_dir)
    return classes, (f'Abwasser-Trend {MAP_VIRUS[1]}',
                     'je Kläranlage' + (f', {kw(monday(week))}' if week else ''))


def draw_legend(draw, x0, y0, font, cols, col_w, row_h):
    """The six trend classes as dots with labels, `cols` per row."""
    rad = 8 * SCALE
    for i, (cls, label) in enumerate(LEGEND):
        x = x0 + (i % cols) * col_w
        yy = y0 + (i // cols) * row_h
        cy = yy + row_h * 13 // 32
        if cls in RING:
            draw.ellipse((x, cy - rad, x + 2 * rad, cy + rad), fill=SURFACE, outline=TREND[cls], width=3 * SCALE)
        else:
            draw.ellipse((x, cy - rad, x + 2 * rad, cy + rad), fill=TREND[cls])
        draw.text((x + 2 * rad + 10 * SCALE, yy), label, font=font, fill=MUTED)


def datenstand(data_dir, sep=': '):
    """['Abwasser: KW 50/2026', ...]: the newest week per source."""
    return [f'{k}{sep}{kw(day)}' for k, day in newest_weeks(Path(data_dir)).items()]


def render(data_dir, fonts=None):
    """The preview image as PNG bytes."""
    reg, bold = fonts or load_fonts()
    img = Image.new('RGB', (W * SCALE, H * SCALE), SURFACE)
    d = ImageDraw.Draw(img)
    S = lambda v: v * SCALE
    pad = S(56)

    d.text((pad, S(44)), 'virenradar.at', font=bold(24), fill=ACCENT)
    d.text((pad, S(78)), 'Atemwegsviren in Österreich', font=bold(48), fill=INK)

    # The sentence gets the band from y=156 to 270
    sentence = week_summary(Path(data_dir)) or NO_SENTENCE
    f, step, lines = fit_sentence(d, sentence, reg, (30, 26, 23, 20), S(W) - 2 * pad, S(114))
    y = S(156)
    for line in lines:
        d.text((pad, y), line, font=f, fill=INK)
        y += step

    classes, heading = map_heading(data_dir)
    map_top = S(270)
    draw_map(d, (pad, map_top, S(660), S(560)), classes)

    # Legend and Datenstand to the right of the map
    lx, ly = S(720), map_top + S(6)
    d.text((lx, ly), heading[0], font=bold(22), fill=INK)
    ly += S(30)
    d.text((lx, ly), heading[1], font=reg(20), fill=MUTED)
    ly += S(36)
    draw_legend(d, lx, ly, reg(21), 2, S(210), S(32))
    ly += 3 * S(32) + S(10)
    stand = datenstand(data_dir)
    if stand:
        f = reg(20)
        d.text((lx, ly), 'Datenstand', font=bold(20), fill=INK)
        ly += S(28)
        for line in stand:
            d.text((lx, ly), line, font=f, fill=MUTED)
            ly += S(26)

    d.text((pad, S(H - 44)), SOURCES, font=reg(16), fill=MUTED)

    img = img.resize((W, H), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format='PNG', optimize=True)
    return buf.getvalue()


def render_instagram(data_dir, fonts=None):
    """The Instagram image as JPEG bytes: og.png's content in portrait, the
    sentence and the map large. The profile grid shows posts at 3:4, which cuts
    about 34 px off each side of a 4:5 image; the 64 px margin keeps all of it
    visible there."""
    reg, bold = fonts or load_fonts()
    img = Image.new('RGB', (IG_W * SCALE, IG_H * SCALE), SURFACE)
    d = ImageDraw.Draw(img)
    S = lambda v: v * SCALE
    pad = S(64)
    width = S(IG_W) - 2 * pad

    d.text((pad, S(64)), 'virenradar.at', font=bold(30), fill=ACCENT)
    d.text((pad, S(108)), 'Atemwegsviren in Österreich', font=bold(52), fill=INK)

    sentence = week_summary(Path(data_dir)) or NO_SENTENCE
    f, step, lines = fit_sentence(d, sentence, reg, (48, 44, 40, 36, 32, 28), width, S(270))
    y = S(200)
    for line in lines:
        d.text((pad, y), line, font=f, fill=INK)
        y += step

    classes, heading = map_heading(data_dir)
    d.text((pad, S(500)), heading[0], font=bold(28), fill=INK)
    d.text((pad, S(540)), heading[1], font=reg(24), fill=MUTED)
    draw_map(d, (pad, S(590), S(IG_W) - pad, S(1070)), classes, dot=12)
    draw_legend(d, pad, S(1090), reg(24), 3, width // 3, S(40))

    stand = datenstand(data_dir, ' ')
    y = S(1190)
    if stand:
        f = reg(22)
        for line in wrap(d, 'Datenstand: ' + ' · '.join(stand), f, width):
            d.text((pad, y), line, font=f, fill=INK)
            y += S(30)
    y = max(y + S(16), S(1262))
    f = reg(18)
    for line in [ln for part in SOURCES.split(' · ') for ln in wrap(d, part, f, width)]:
        d.text((pad, y), line, font=f, fill=MUTED)
        y += S(26)

    return to_jpeg(img, IG_W, IG_H)


def to_jpeg(img, width, height):
    """The image drawn at SCALE, downsampled to width x height, as JPEG bytes."""
    img = img.resize((width, height), Image.LANCZOS)
    buf = io.BytesIO()
    # 4:4:4 keeps coloured text edges clean; Pillow writes no EXIF unless asked
    img.save(buf, format='JPEG', quality=90, subsampling=0, optimize=True)
    return buf.getvalue()


def render_story(data_dir, fonts=None):
    """The Instagram story as JPEG bytes: ig.jpg's content in 9:16, centred between
    y=STORY_SAFE[0] and y=STORY_SAFE[1], clear of the app's header and reply bar. The
    API cannot add a link sticker, so a bar with the address stands in for it; the
    small address line of the other layouts is left out, since the header would fade it."""
    reg, bold = fonts or load_fonts()
    S = lambda v: v * SCALE
    pad = S(64)
    width = S(STORY_W) - 2 * pad
    sentence = week_summary(Path(data_dir)) or NO_SENTENCE
    classes, heading = map_heading(data_dir)
    stand = datenstand(data_dir, ' ')

    def draw(d, top):
        """Draw the block from y=top (scaled px) and return its bottom edge."""
        y = top
        d.text((pad, y), 'Atemwegsviren in Österreich', font=bold(52), fill=INK)
        f, step, lines = fit_sentence(d, sentence, reg, (56, 52, 48, 44, 40, 36, 32), width, S(330))
        y += S(86)
        for line in lines:
            d.text((pad, y), line, font=f, fill=INK)
            y += step
        y += S(28)
        d.text((pad, y), heading[0], font=bold(28), fill=INK)
        d.text((pad, y + S(40)), heading[1], font=reg(24), fill=MUTED)
        y += S(90)
        draw_map(d, (pad, y, S(STORY_W) - pad, y + S(STORY_MAP_H)), classes, dot=12)
        y += S(STORY_MAP_H + 15)
        draw_legend(d, pad, y, reg(24), 3, width // 3, S(40))
        y += S(95)
        if stand:
            f = reg(STORY_STAND_PX)
            for line in wrap(d, 'Datenstand: ' + ' · '.join(stand), f, width):
                d.text((pad, y), line, font=f, fill=INK)
                y += S(32)
        y += S(12)
        d.rounded_rectangle((pad, y, S(STORY_W) - pad, y + S(80)), radius=S(40), fill=ACCENT)
        d.text((S(STORY_W) // 2, y + S(40)), 'virenradar.at', font=bold(48), fill=SURFACE, anchor='mm')
        y += S(94)
        f = reg(STORY_SOURCES_PX)
        for line in [ln for part in SOURCES.split(' · ') for ln in wrap(d, part, f, width)]:
            d.text((pad, y), line, font=f, fill=MUTED)
            y += S(round(STORY_SOURCES_PX * 1.4))
        return y

    # Measure on a scratch canvas, then draw once, centred in the safe zone
    scratch = Image.new('RGB', (S(STORY_W), S(STORY_H)), SURFACE)
    height = draw(ImageDraw.Draw(scratch), 0)
    top = S(STORY_SAFE[0]) + max(0, (S(STORY_SAFE[1] - STORY_SAFE[0]) - height) // 2)
    img = Image.new('RGB', (S(STORY_W), S(STORY_H)), SURFACE)
    draw(ImageDraw.Draw(img), top)
    return to_jpeg(img, STORY_W, STORY_H)


def write_if_changed(path, content):
    """Write bytes only when they differ. Returns True when written."""
    if path.exists() and path.read_bytes() == content:
        return False
    path.write_bytes(content)
    return True


def build_og_image(data_dir, fonts=None):
    """Write og.png when its content changed. Returns True when it was written."""
    return write_if_changed(Path(data_dir) / OG_FILE, render(data_dir, fonts))


def build_ig_image(data_dir, fonts=None):
    """Write ig.jpg when its content changed. Returns True when it was written."""
    return write_if_changed(Path(data_dir) / IG_FILE, render_instagram(data_dir, fonts))


def build_story_image(data_dir, fonts=None):
    """Write ig_story.jpg when its content changed. Returns True when it was written."""
    return write_if_changed(Path(data_dir) / IG_STORY_FILE, render_story(data_dir, fonts))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--data-dir', required=True, type=Path, help='checkout of the data branch')
    a = ap.parse_args()
    fonts = load_fonts()
    print('Preview image: written' if build_og_image(a.data_dir, fonts) else 'Preview image: unchanged')
    print('Instagram image: written' if build_ig_image(a.data_dir, fonts) else 'Instagram image: unchanged')
    print('Instagram story: written' if build_story_image(a.data_dir, fonts) else 'Instagram story: unchanged')


if __name__ == '__main__':
    main()
