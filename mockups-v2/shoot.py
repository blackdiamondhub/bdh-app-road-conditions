import re
# Shoots the Road Conditions 0.2 mockup. Run in mcr.microsoft.com/playwright/python:v1.49.0-noble
# with the mockup folder mounted at /m:  pip install playwright==1.49.0 && python /m/shoot.py
import functools, http.server, os, threading, time
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "shots")
os.makedirs(OUT, exist_ok=True)
H = functools.partial(http.server.SimpleHTTPRequestHandler, directory=ROOT)
class Q(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass
H = functools.partial(Q, directory=ROOT)
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 8765), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()

WALL, PHONE = (1920, 1080), (390, 844)
SHOTS = [  # name, size, query, full_page
    ("wall-day-open", WALL, "trip=sumas&state=open", False),
    ("wall-day-caution", WALL, "trip=sumas&state=caution", False),
    ("wall-day-caution-selected", WALL, "trip=sumas&state=caution&sel=s4", False),
    ("wall-day-closed", WALL, "trip=sumas&state=closed", False),
    ("wall-day-closed-selected", WALL, "trip=sumas&state=closed&sel=s4", False),
    ("wall-day-stale", WALL, "trip=sumas&state=stale", False),
    ("wall-day-to-sunpeaks", WALL, "trip=sumas&state=open&dir=rev&sel=border", False),
    ("wall-night-caution-selected", WALL, "trip=sumas&state=caution&sel=s4&theme=night", False),
    ("wall-night-closed", WALL, "trip=sumas&state=closed&theme=night", False),
    ("wall-day-pullman", WALL, "trip=pullman&state=caution", False),
    ("wall-day-pullman-selected", WALL, "trip=pullman&state=caution&sel=p2", False),
    ("wall-day-one-trip", WALL, "trip=sumas&state=open&one=1", False),
    ("wall-day-viewer", WALL, "trip=sumas&state=caution&sel=s4&cam=686", False),
    ("desk1280-caution-selected", (1280, 800), "trip=sumas&state=caution&sel=s4", False),
    ("desk1440-caution-selected", (1440, 900), "trip=sumas&state=caution&sel=s4", False),
    ("desk1680-pullman-selected", (1680, 1050), "trip=pullman&state=caution&sel=p2", False),
    ("phone-open", PHONE, "trip=sumas&state=open", True),
    ("phone-caution-selected", PHONE, "trip=sumas&state=caution&sel=s4", True),
    ("phone-closed-night", PHONE, "trip=sumas&state=closed&theme=night", True),
    ("phone-pullman-selected", PHONE, "trip=pullman&state=caution&sel=p2", True),
    ("phone-viewer", PHONE, "trip=sumas&state=caution&sel=s4&cam=686", False),
    ("wall-day-preview", WALL, "trip=sumas&state=caution&sel=s4&prev=657", False),
    ("wall-day-preview-cluster", WALL, "trip=sumas&state=caution&sel=s4&prev=686", False),
    ("wall-night-preview-cluster", WALL, "trip=sumas&state=caution&sel=s4&prev=686&theme=night", False),
    ("wall-day-preview-pullman", WALL, "trip=pullman&state=caution&sel=p2&prev=wa_090VC05200", False),
    ("wall-day-preview-unavailable", WALL, "trip=sumas&state=caution&sel=s4&prev=675", False),
    ("desk1440-preview", (1440, 900), "trip=sumas&state=caution&sel=s4&prev=657", False),
    ("phone-preview", PHONE, "trip=pullman&state=caution&sel=p2&prev=wa_nb", False),
    ("phone-preview-cluster", PHONE, "trip=sumas&state=caution&sel=s4&prev=686", False),
    ("phone-viewer-unavailable", PHONE, "trip=sumas&state=caution&sel=s4&cam=734", False),
]

with sync_playwright() as p:
    b = p.chromium.launch()
    only = os.environ.get('ONLY')
    for name, (w, h), q, full in SHOTS:
        if only and not re.search(only, name):
            continue
        pg = b.new_page(viewport={"width": w, "height": h})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(f"http://127.0.0.1:8765/index.html?{q}&shot=1", wait_until="load")
        pg.wait_for_function("window.__mockReady === true", timeout=15000)
        t0 = time.time()
        while time.time() - t0 < 25:
            n = pg.evaluate("document.querySelectorAll('.leaflet-tile:not(.leaflet-tile-loaded)').length")
            if n == 0:
                break
            time.sleep(0.4)
        if full:
            pg.evaluate('window.scrollTo(0, 0)')
        time.sleep(1.2)
        pg.screenshot(path=os.path.join(OUT, name + ".png"), full_page=full)
        print(name, "errors:" if errs else "ok", "; ".join(errs), pg.evaluate("JSON.stringify(window.__camGroups||null)"))
        pg.close()
    b.close()
srv.shutdown()
