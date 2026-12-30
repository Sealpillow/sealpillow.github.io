"""Photograph each project for the cards on the Work page.

Reads the `projects` list in myportfolio/index.html, opens each page in headless
Microsoft Edge and saves myportfolio/covers/<same name as the page>.webp.

Usage (from anywhere):
    python myportfolio/tools/make_covers.py                  # only projects without a cover
    python myportfolio/tools/make_covers.py --force          # all of them again
    python myportfolio/tools/make_covers.py metro-med        # just these

Needs: Python 3.9+, Playwright and Pillow (pip install playwright pillow), and Edge.
"""

import argparse
import asyncio
import functools
import http.server
import io
import re
import threading
from pathlib import Path

from PIL import Image
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parent.parent      # myportfolio/
COVERS = ROOT / 'covers'
VIEW = {'width': 1280, 'height': 800}
SIZE = (800, 500)
AT_ONCE = 4

# Pages whose first screen isn't their best: how far to scroll, or how long to let the video play
POSES = {
    'material-story': {'scroll': 1700},
    'design-philosophy': {'scroll': 2800},
    'design-philosophy-demi': {'scroll': 2250},
    'design-philosophy-novo': {'scroll': 2200},
    'design-philosophy-jatte': {'scroll': 2200},
    'design-philosophy-mirelle': {'scroll': 2200},
    'design-philosophy-horseprint': {'scroll': 950},
    'design-philosophy-danielle-turnlock': {'scroll': 950},
    'versatility-in-one-v1': {'scroll': 950},
    'versatility-in-one-v2': {'scroll': 3500},
    'versality-in-one-v4': {'scroll': 2800},
    'gifts-for-her': {'scroll': 1700},
    'gifts-for-him': {'scroll': 1700},
    'future-in-hand': {'scroll': 3000},
    'pedro-20-years-on': {'scroll': 2200},
}

# True once every picture and video on screen has something to show
READY = '''() => [...document.querySelectorAll('img, video')].every((el) => {
    const box = el.getBoundingClientRect();
    if (!box.width || box.bottom < 0 || box.top > innerHeight) return true;
    return el.tagName === 'IMG' ? el.complete && el.naturalWidth > 0 : el.readyState > 2;
})'''


class Handler(http.server.SimpleHTTPRequestHandler):
    """Serves the folder, including the byte ranges that video needs."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        path = Path(self.translate_path(self.path))
        wanted = re.match(r'bytes=(\d+)-(\d*)', self.headers.get('Range') or '')
        try:
            if not wanted or not path.is_file():
                return super().do_GET()
            total = path.stat().st_size
            first, last = int(wanted[1]), min(int(wanted[2] or total - 1), total - 1)
            self.send_response(206)
            self.send_header('Content-Type', self.guess_type(str(path)))
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Content-Range', f'bytes {first}-{last}/{total}')
            self.send_header('Content-Length', str(last - first + 1))
            self.end_headers()
            with open(path, 'rb') as file:
                file.seek(first)
                self.wfile.write(file.read(last - first + 1))
        except ConnectionError:
            pass                                    # the page closed before the file finished


async def photograph(browser, base, name):
    pose = POSES.get(name, {})
    page = await browser.new_page(viewport=VIEW)
    try:
        await page.goto(f'{base}/editorials/{name}.html', wait_until='domcontentloaded', timeout=20000)
        try:
            await page.wait_for_load_state('load', timeout=8000)
        except Exception:
            pass                                    # a long video; the page is usually drawn already
        for step in range(1, 6) if pose.get('scroll') else []:      # in steps, so scroll effects run
            await page.evaluate('y => window.scrollTo(0, y)', pose['scroll'] * step / 5)
            await page.wait_for_timeout(150)
        for _ in range(2):                          # twice: pictures that load late push the page down
            try:
                await page.wait_for_function(READY, timeout=10000)
            except Exception:
                print(f'{name}  still loading, taken as it is', flush=True)
            await page.evaluate('y => window.scrollTo(0, y)', pose.get('scroll', 0))
            await page.wait_for_timeout(pose.get('wait', 1200))
        shot = Image.open(io.BytesIO(await page.screenshot(timeout=15000))).convert('RGB')
        if max(high - low for low, high in shot.getextrema()) < 40:
            raise ValueError('the picture came out blank, so the old cover was kept')
        out = COVERS / f'{name}.webp'
        shot.resize(SIZE, Image.LANCZOS).save(out, 'WEBP', quality=74, method=6)
        print(f'{name}  {out.stat().st_size // 1024} KB', flush=True)
    except Exception as error:
        print(f'{name}  FAILED: {str(error).splitlines()[0]}', flush=True)
    finally:
        await page.close()


async def main():
    args = argparse.ArgumentParser()
    args.add_argument('names', nargs='*')
    args.add_argument('--force', action='store_true')
    args = args.parse_args()

    names = re.findall(r'file: "editorials/([^"]+)\.html"', (ROOT / 'index.html').read_text(encoding='utf-8'))
    COVERS.mkdir(exist_ok=True)
    if args.names:
        names = [name for name in names if name in args.names]
    elif not args.force:
        names = [name for name in names if not (COVERS / f'{name}.webp').exists()]

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Handler, directory=str(ROOT)))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'

    async with async_playwright() as p:
        browser = await p.chromium.launch(channel='msedge')
        limit = asyncio.Semaphore(AT_ONCE)

        async def one(name):
            async with limit:
                await photograph(browser, base, name)

        await asyncio.gather(*map(one, names))
        await browser.close()


if __name__ == '__main__':
    asyncio.run(main())
