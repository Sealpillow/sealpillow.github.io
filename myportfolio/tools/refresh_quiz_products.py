"""Refresh the products, prices and discounts inside the colour quizzes.

Reads the PEDRO Singapore shop pages, then rewrites the product list in
quiz-colour-consultation.html and quiz-colour-magazine.html, both in
myportfolio/editorials/. The shop is read once for both, and nothing else in the
pages changes. A page that has been deleted is skipped. It reports what is new, gone, repriced, and on or off sale. It also picks
up PEDRO's photos of someone wearing each product, where there is one.

Usage (from anywhere):
    python myportfolio/tools/refresh_quiz_products.py            # update the quizzes
    python myportfolio/tools/refresh_quiz_products.py --dry-run  # only report

Takes a few minutes: the shop asks for 5 seconds between requests.
If a page fails, or the range shrinks by more than 30%, nothing is saved.

Needs: Python 3.9+, plus Pillow and numpy (pip install pillow numpy) to read the
real colour of new products from their photos. Without them a new product uses the
usual colour for its name.
"""

import argparse
import datetime
import html
import io
import json
import os
import re
import sys
import time
import urllib.request
from collections import Counter
from pathlib import Path

PAGES = [Path(__file__).resolve().parent.parent / 'editorials' / f for f in ('quiz-colour-consultation.html', 'quiz-colour-magazine.html')]
SHOP = 'https://www.pedroshoes.com/sg/'
IMAGES = 'https://www.pedroshoes.com/dw/image/v2/BCWJ_PRD/on/demandware.static/-/Sites-pd-products/default/'
DELAY = 5            # seconds between requests, from the shop's robots.txt
MIN_KEEP = .7        # refuse to save if fewer than this share of products remain

# The sections that together hold the whole range. Sale items appear ONLY in the
# two exclusivedeal sections, never in the normal ones.
SECTIONS = ['women/shoes', 'women/bags', 'women/accessories', 'men/shoes', 'men/bags', 'men/accessories',
            'exclusivedeal/women', 'exclusivedeal/men']
NEW_IN = ['new/new-in/women-new-arrivals', 'new/new-in/men-new-arrivals']

# Shop category -> quiz category (see CAT in the quiz). Most specific first.
CATEGORIES = [
    ('women/shoes/boots', 'wBoots'), ('shoes/ballerinas', 'wBallet'), ('women/shoes/sneakers', 'wSneak'),
    ('women/shoes/pump-mules', 'wPumps'), ('women/shoes/sandal', 'wSand'), ('women/shoes/heels', 'wHeels'),
    ('women/shoes/loafers-flats', 'wFlats'),
    ('women/bags/backpacks', 'wBack'), ('women/bags/mini-bags', 'wMini'), ('women/bags/top-handle-totes', 'wTote'),
    ('women/bags/crossbody-shoulder-bags', 'wShoulder'),
    ('women/accessories/belts', 'wBelt'), ('women/accessories/card-holders', 'wCard'), ('women/accessories/wallets', 'wWallet'),
    ('women/accessories/pouches', 'wPouch'), ('women/accessories/lifestyle', 'wLife'),
    ('men/shoes/boots', 'mBoots'), ('men/shoes/driving-shoes', 'mDrive'), ('men/shoes/lace-ups', 'mLace'),
    ('men/shoes/sneakers', 'mSneak'), ('men/shoes/sandals', 'mSand'), ('men/shoes/loafers-buckles', 'mLoaf'),
    ('men/bags/backpacks', 'mBack'), ('men/bags/belt-bag-pouches', 'mBum'), ('men/bags/business-bags', 'mBiz'),
    ('men/bags/tote-travel-bags', 'mTote'), ('men/bags/crossbody-shoulder-bags', 'mSling'),
    ('men/accessories/belts', 'mBelt'), ('men/accessories/card-holders', 'mCard'), ('men/accessories/wallets', 'mWallet'),
    ('men/accessories/travel-accessories', 'mTravel'), ('men/accessories/pouches', 'mPouch'), ('men/accessories/others', 'mLife'),
]
# Sale items carry no category, so they are filed by name. First match wins.
BY_NAME = {
    'w1': [(r'sneaker', 'wSneak'), (r'\bboots?\b', 'wBoots'), (r'ballerina', 'wBallet'),
           (r'heel.*(sandal|slide)|(sandal|slide).*heel', 'wSand wHeels'), (r'sandal|slide|slipper|thong', 'wSand'),
           (r'pump|slingback|heel.*mule', 'wPumps wHeels'), (r'heel', 'wHeels'), (r'', 'wFlats')],
    'w2': [(r'backpack', 'wBack'), (r'\b(mini|micro)\b|clutch|pouch', 'wMini'), (r'tote|bowling|handbag|top.handle', 'wTote'), (r'', 'wShoulder')],
    'w4': [(r'\bbelt\b', 'wBelt'), (r'card ?holder', 'wCard'), (r'wallet|passport', 'wWallet'), (r'pouch|case|wristlet|\b(mini|micro)$', 'wPouch'), (r'', 'wLife')],
    'm1': [(r'sneaker', 'mSneak'), (r'\bboots?\b', 'mBoots'), (r'sandal|slide|thong', 'mSand'), (r'driving|boat', 'mDrive'),
           (r'derby|oxford|brogue|lace', 'mLace'), (r'', 'mLoaf')],
    'm2': [(r'backpack', 'mBack'), (r'brief|business|laptop|document|messenger', 'mBiz'), (r'tote|duffel|weekend', 'mTote'),
           (r'belt bag|bum|pouch|clutch', 'mBum'), (r'', 'mSling')],
    'm4': [(r'\bbelt\b', 'mBelt'), (r'card ?holder', 'mCard'), (r'wallet', 'mWallet'), (r'travel|passport', 'mTravel'), (r'pouch', 'mPouch'), (r'', 'mLife')],
}
# A close-up of the lining that is numbered like a model photo.
NOT_WORN = re.compile(r'PM2-16320053-IM-10\.jpg')
# Things the quiz should not recommend.
SKIP = re.compile(r'coaster|insole|shoe tree|polish|\bbrush|gift card|\bsocks?\b|\blaces?$|shoe care|heel grip', re.I)

FINISHES = set('Suede Patent Box Tumble Fabric Nylon Satin Canvas Raffia Weave Metallic Fur Mesh Nubuck Denim Embossed '
               'Textured Velvet Knit Shearling Croc Leather Rubber Saffiano Burnish Pony Wrinkled'.split())
SAME_COLOUR = {'DK.BRW': 'Dark Brown', 'DK.TAU': 'Dark Taupe', 'Mocha Taupe': 'Taupe', 'Multi Red': 'Multi'}
SIZES = {'XXS', 'XS', 'S', 'M', 'L', 'XL', 'XXL'}

_last = 0.0


def get(url):
    """One polite request, retried once."""
    global _last
    for attempt in (1, 2):
        time.sleep(max(0, _last + DELAY - time.time()))
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (compatible; quiz-product-refresh)'})
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except OSError as e:
            if attempt == 2:
                raise SystemExit(f'Stopped, nothing saved. Could not read {url}: {e}')
        finally:
            _last = time.time()


def split_colour(raw):
    """'Dark_Brown_Suede-M' -> ('Dark Brown', 'Suede', 'M')"""
    raw = raw or ''
    m = re.search(r'-(XXS|XS|S|M|L|XL|XXL|R|Compact|Long|\d+)$', raw)
    size = m.group(1) if m else ''
    words = [w for w in (raw[:m.start()] if m else raw).split('_') if w]
    base = ' '.join(b for b in (re.sub(r'\d+$', '', w) for w in words if w not in FINISHES) if b)
    return SAME_COLOUR.get(base, base), ' '.join(w for w in words if w in FINISHES), size if size in SIZES else ''


def money(text):
    return float(text.replace(',', ''))


def worn_photo(tile):
    """The photo of someone wearing this product, or '' if the shop has none.

    PEDRO numbers its photos, and number 10 is the one being worn. The exception is
    a plain set that jumps from 1-3 to 10-14, so a 13 without a 4 means no model.
    """
    photos = re.findall(r'<img src="[^"]*?/default/([^"?]+)', tile.partition('product-tile-carousel')[2])
    if any(p.endswith('-13.jpg') for p in photos) and not any(p.endswith('-4.jpg') for p in photos):
        return ''
    return next((p for p in photos if p.endswith('-10.jpg') and not NOT_WORN.search(p)), '')


def read_section(section):
    page = get(f'{SHOP}{section}?start=0&sz=600').decode('utf-8', 'replace')
    declared = re.search(r'(\d+)\s+Product\(s\)', page)
    items = {}
    for tile in re.split(r'(?=<div class="js-product-tile-wrapper)', page)[1:]:
        ga = re.search(r'data-ga="([^"]+)"', tile)
        now = re.search(r'itemprop="price"\s+content="([\d.,]+)"', tile)
        if not ga or not now:
            continue
        d = json.loads(html.unescape(ga.group(1)))
        # shown prices include GST; the ones in data-ga do not
        price = money(now.group(1))
        was = re.search(r'strike-through\s+list\s*">.*?S?\$\s*([\d.,]+)', tile, re.S)
        was = money(was.group(1)) if was else 0
        items[d['item_id']] = dict(
            id=d['item_id'], path=d['item_url'].split('/sg/', 1)[1][:-len('.html')], name=d['item_name'].strip(), raw=d.get('item_variant'),
            price=price, was=was if was > price else 0, img=(d.get('item_image_url') or '').split('?')[0],
            worn=worn_photo(tile), section=section)
    if not declared or int(declared.group(1)) != len(items):
        raise SystemExit(f'Stopped, nothing saved. {section} says {declared and declared.group(1)} products but {len(items)} could be read. '
                         'The shop may have changed its page.')
    print(f'  {section}: {len(items)}', flush=True)
    return items


def by_name(item):
    sale = item['section'].startswith('exclusivedeal')
    dept = item['section'].split('/')[1][0] if sale else item['section'][0]
    if sale:
        digit = item['id'][2:3]
        kind = digit if digit in '12' else '4'
    else:
        kind = {'shoes': '1', 'bags': '2'}.get(item['section'].split('/')[1], '4')
    if item['id'][2:3] == '3':                      # PM3 / PW3 are belts
        return dept + 'Belt'
    return next(code for pattern, code in BY_NAME[dept + kind] if re.search(pattern, item['name'], re.I))


def to_lab(rgb):
    import numpy as np
    c = np.asarray(rgb, float) / 255
    c = np.where(c > .04045, ((c + .055) / 1.055) ** 2.4, c / 12.92)
    x = c @ np.array([[.4124, .2126, .0193], [.3576, .7152, .1192], [.1805, .0722, .9505]]) / np.array([.9505, 1, 1.089])
    f = np.where(x > .008856, np.cbrt(x), 7.787 * x + 16 / 116)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], -1)


def measure_colour(photo, named=None):
    """The product's own colour, read from its photo (the bytes of a small jpg).

    One colour name covers many shades at PEDRO, so each product is measured. `named`
    is the usual colour for its name: it steers the pick away from soles, trims and shadows.
    """
    try:
        import numpy as np
        from PIL import Image
    except ImportError:
        return ''
    try:
        a = np.asarray(Image.open(io.BytesIO(photo)).convert('RGB')).astype(float)
    except OSError:                                                    # not a readable picture
        return ''
    lab = to_lab(a)
    away = np.sqrt(((lab - to_lab(np.median(np.concatenate([a[:6].reshape(-1, 3), a[:, :6].reshape(-1, 3)]), 0))) ** 2).sum(-1))
    px = a[away > 7]
    if len(px) < 150:
        px = a[away > 3]
    if len(px) < 80:
        return ''
    k = Image.fromarray(px.astype('uint8').reshape(1, -1, 3)).quantize(8, kmeans=3)
    pal = np.array(k.getpalette()[:24]).reshape(-1, 3)
    share = np.bincount(np.asarray(k).ravel(), minlength=8)[:len(pal)] / len(px)
    pl, squash = to_lab(pal), np.array([.3, 1, 1])                     # shading changes lightness more than hue
    near = lambda i, d: np.sqrt(((pl - pl[i]) ** 2 * squash).sum(-1)) < d
    group = np.array([share[near(i, 9)].sum() for i in range(len(pal))])
    if named:
        off = np.sqrt(((pl - to_lab([int(named[n:n + 2], 16) for n in (1, 3, 5)])) ** 2 * np.array([.5, 1, 1])).sum(-1))
        cost = off - 22 * np.minimum(group, .6)
        cost[group < .08] = 999
        best = int(cost.argmin())
    else:
        best = int(group.argmax())
    lit = px[near(best, 9)[np.asarray(k).ravel()]]                     # the well-lit part, which is what the eye reads
    light = to_lab(lit)[:, 0]
    low, high = np.percentile(light, [55, 90])
    return '#%02x%02x%02x' % tuple(int(v) for v in lit[(light >= low) & (light <= high)].mean(0))


def block(name, text, page='the quiz'):
    m = re.search(rf'^const {name} = (.*?);$', text, re.S | re.M)
    if not m:
        raise SystemExit(f'Stopped, nothing saved. Could not find "const {name}" in {page}.')
    return m


def main():
    ap = argparse.ArgumentParser(description='Refresh products, prices and discounts in the colour quiz.')
    ap.add_argument('--dry-run', action='store_true', help='report the changes without saving them')
    dry = ap.parse_args().dry_run

    texts = {p: p.read_text(encoding='utf-8') for p in PAGES if p.exists()}
    if not texts:
        raise SystemExit('Stopped. No quiz page found in ' + str(PAGES[0].parent))
    for p, t in texts.items():       # check every page before the slow part
        for name in ('HEX', 'RAW', 'TAKEN'):
            block(name, t, p.name)
    text = next(iter(texts.values()))
    hexes, old = json.loads(block('HEX', text).group(1)), json.loads(block('RAW', text).group(1))
    before = {(r[0], r[4]): r for r in old}

    print('Reading the shop')
    items, both = {}, {}
    for s in SECTIONS:
        for i, item in read_section(s).items():
            items.setdefault(i, item)
            both.setdefault(i, set()).add(s)
    fresh = set().union(*(read_section(s) for s in NEW_IN))
    items = {i: x for i, x in items.items() if not SKIP.search(x['name']) and re.match(r'P[WMU]\d', i)}
    for x in items.values():
        x['colour'], x['finish'], x['size'] = split_colour(x['raw'])

    # Known products keep their category. New full-price ones are looked up in the shop's own categories.
    unknown = [x for x in items.values() if (x['path'], x['size']) not in before]
    codes = {}
    need = {s for x in unknown for s in both[x['id']] if not s.startswith('exclusivedeal')}
    if need:
        print('Looking up categories for new products')
        for cat, code in CATEGORIES:
            parent = 'women/shoes' if cat == 'shoes/ballerinas' else cat.rsplit('/', 1)[0]
            if parent in need:
                for i in read_section(cat):
                    codes.setdefault(i, []).append(code)

    rows, measured = [], 0
    for i, x in items.items():
        known = before.get((x['path'], x['size']))
        cats = known[6] if known else ' '.join(codes.get(i) or [by_name(x)])
        rows.append([x['path'], x['name'], x['colour'], x['finish'], x['size'], x['price'], cats,
                     x['img'].split('/default/', 1)[-1], int(i in fresh), x['was'], x['worn'],
                     known[11] if known and len(known) > 11 and known[7] == x['img'].split('/default/', 1)[-1] else None])
        if x['colour'] not in hexes and not x['colour'].startswith('Multi'):
            found = measure_colour(get(x['img'] + '?sw=208&sh=278'))
            if found:
                hexes[x['colour']] = found
                print(f'  new colour name "{x["colour"]}" read from {x["name"]} as {found}. Worth checking by eye.')
            else:
                print(f'  new colour name "{x["colour"]}" could not be read, so it is treated as mixed colours.')

    if len(rows) < len(old) * MIN_KEEP:
        raise SystemExit(f'Stopped, nothing saved. Only {len(rows)} products found, against {len(old)} before.')

    # New products and new photos: read the product's own colour. The rest keep theirs.
    for r in rows:
        if r[11] is None:
            r[11] = measure_colour(get(f'{IMAGES}{r[7]}?sw=208&sh=278'), hexes[r[2]]) if r[2] in hexes else ''
            measured += bool(r[11])

    after = {(r[0], r[4]): r for r in rows}
    was = lambda r: r[9] if len(r) > 9 else 0
    stay = [(before[k], after[k]) for k in after if k in before]
    print(f'\n{len(rows)} products (was {len(old)})')
    print(f'  new: {len(after.keys() - before.keys())}, gone: {len(before.keys() - after.keys())}')
    print(f'  price changed: {sum(a[5] != b[5] for a, b in stay)}')
    print(f'  on sale: {sum(bool(was(r)) for r in rows)}, sale ended: {sum(bool(was(a)) and not was(b) for a, b in stay)}')
    off = Counter(f'{round((1 - r[5] / r[9]) * 100)}% off' for r in rows if r[9])
    if off:
        print('  discounts: ' + ', '.join(f'{k} x{n}' for k, n in off.most_common()))
    print(f'  with a photo of it being worn: {sum(bool(r[10]) for r in rows)}')
    if measured:
        print(f'  colour read from the photo: {measured}')
    if dry:
        print('\nDry run, nothing saved.')
        return

    raw = '[\n' + ',\n'.join(json.dumps(r, ensure_ascii=False, separators=(',', ':')) for r in rows) + '\n]'
    print()
    for page, text in texts.items():
        for name, value in (('HEX', json.dumps(hexes)), ('RAW', raw), ('TAKEN', f"'{datetime.date.today().isoformat()}'")):
            m = block(name, text, page.name)
            text = text[:m.start(1)] + value + text[m.end(1):]
        tmp = page.with_suffix('.tmp')
        tmp.write_text(text, encoding='utf-8', newline='\n')
        os.replace(tmp, page)
        print(f'Saved {page.name}')


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    main()
