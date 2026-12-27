"""Screenshots and layout checks of the real app (SDK runtime) on builder.mi.

Run in mcr.microsoft.com/playwright/python:v1.49.0-noble with the app wheel, bdh-sdk[runtime]
and playwright==1.49.0 installed:

    python tools/shoot.py --out /shots [--only NAME ...]

Starts ``tools/serve.py`` for a Sun Peaks hub (metric, BC time) and a Mercer Island
hub (imperial, two trips), signs every request like the hub, and for each shot
checks: no sideways overflow, no clipped text (except ``[data-ellipsis]``),
every visible control at least 48x48, no page errors. Then sweeps 601-1920 px in
20 px steps (plus each breakpoint +-1) for the page and Settings. Prints one line
per shot and writes ``report.json`` next to the PNGs; exits 1 on any problem.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

from bdh_sdk.identity import signed_headers

HERE = Path(__file__).resolve().parent
PORTS = {"sp": 8811, "mi": 8812}
ADMIN = {"u": "1", "n": "admin", "staff": True}
WALL, PHONE = (1920, 1080), (390, 844)
DESKS = ((1680, 1000), (1440, 900), (1280, 800))
STATES = ("open", "caution", "closed", "unknown", "stale_border")
PAGE = "/road_conditions/"
SETTINGS = "/road_conditions/settings/"
BREAKS = (600, 601, 760, 761, 1100, 1101)


def shots():
    """(name, hub, size, path, control, full_page, admin, action)."""
    out = []
    for state in ("live", *STATES):
        out.append((f"wall-day-{state}", "sp", WALL, PAGE, {"variant": state, "night": False}, False, False, None))
        out.append((f"wall-night-{state}", "sp", WALL, PAGE, {"variant": state, "night": True}, False, False, None))
        for w, h in DESKS:
            out.append((f"desk{w}-{state}", "sp", (w, h), PAGE, {"variant": state, "night": False}, True, False, None))
        out.append((f"phone-{state}", "sp", PHONE, PAGE, {"variant": state, "night": False}, True, False, None))
    for size, tag in ((WALL, "wall-day"), (DESKS[1], "desk1440"), (PHONE, "phone")):
        out.append((f"{tag}-mi-no_wsdot", "mi", size, PAGE, {"variant": "no_wsdot", "night": False},
                    size != WALL, False, None))
        out.append((f"{tag}-mi-live", "mi", size, PAGE, {"variant": "live", "night": False},
                    size != WALL, False, None))
    out.append(("wall-day-caution-expanded", "sp", WALL, PAGE, {"variant": "caution", "night": False}, True,
                False, "expand"))
    out.append(("wall-day-live-camera", "sp", WALL, PAGE, {"variant": "live", "night": False}, False, False, "camera"))
    out.append(("phone-live-camera", "sp", PHONE, PAGE, {"variant": "live", "night": False}, False, False, "camera"))
    # (Sun Peaks: the harness's WSDOT code is fake, so Pullman has no cameras.)
    # A camera whose still fails (the proxy answers 404): tile and viewer read "Image unavailable".
    out.append(("wall-day-noimg", "sp", WALL, PAGE, {"variant": "live", "night": False}, False, False, "noimg"))
    out.append(("wall-day-noimg-viewer", "sp", WALL, PAGE, {"variant": "live", "night": False}, False, False,
                "noimg-viewer"))
    # The route map: a selected section, the camera preview (a bottom sheet on a phone), a group
    # card, the unavailable picture, and night mode.
    for size, tag in ((WALL, "wall"), *(((w, h), f"desk{w}") for w, h in DESKS), (PHONE, "phone")):
        for action in ("map-select", "map-preview", "map-cluster"):
            out.append((f"{tag}-{action}", "sp", size, PAGE, {"variant": "live", "night": False}, False, False, action))
    for size, tag in ((WALL, "wall"), (PHONE, "phone")):
        out.append((f"{tag}-night-map-preview", "sp", size, PAGE, {"variant": "live", "night": True}, False, False,
                    "map-preview"))
        out.append((f"{tag}-map-preview-noimg", "sp", size, PAGE, {"variant": "live", "night": False}, False, False,
                    "map-preview-noimg"))
    out.append(("wall-map-closed-select", "sp", WALL, PAGE, {"variant": "closed", "night": False}, False, False,
                "map-select"))
    out.append(("wall-mi-map-select", "mi", WALL, PAGE, {"variant": "live", "night": False}, False, False,
                "map-select"))
    # Sun Peaks ↔ Airdrie (trip 2): with the key, without one, and with the key turned down.
    for ab in ("key", "none", "rejected"):
        control = {"variant": "open", "night": False, **({} if ab == "key" else {"ab": ab})}
        for size, tag in ((WALL, "wall-day"), *(((w, h), f"desk{w}") for w, h in DESKS), (PHONE, "phone")):
            out.append((f"{tag}-ab-{ab}", "sp", size, PAGE + "?trip=2", control, size != WALL, False, None))
        out.append((f"wall-night-ab-{ab}", "sp", WALL, PAGE + "?trip=2", dict(control, night=True), False, False,
                    None))
        out.append((f"wall-day-ab-{ab}-admin", "sp", WALL, PAGE + "?trip=2", control, True, True, None))
    out.append(("wall-day-ab-key-expanded", "sp", WALL, PAGE + "?trip=2", {"variant": "open", "night": False}, True,
                False, "expand-ab"))
    # BC/AB border → Canmore open and scrolled to its bottom: station line, 511 Alberta road report,
    # "Details from 511 Alberta" with visibility and secondary conditions, a long station name.
    for name, size, night in (("wall-day", WALL, False), ("wall-night", WALL, True), ("phone", PHONE, False)):
        out.append((f"{name}-ab-border-canmore", "sp", size, PAGE + "?trip=2",
                    {"variant": "open", "night": night, "ab_detail": True}, False, False, "border-canmore"))
    out.append(("wall-day-ab-key-camera", "sp", WALL, PAGE + "?trip=2", {"variant": "open", "night": False}, False,
                False, "camera-ab"))
    # The 511 Alberta row of Settings → Data sources in every status, wide and narrow.
    for status in ("none", "none_notrip", "saved", "checking", "working", "rejected", "down", "ratelimited"):
        for size, tag in ((DESKS[1], "1440"), (PHONE, "phone")):
            control = {"variant": "open", "ab_status": "none" if status == "checking" else status}
            out.append((f"settings-ab-{status}-{tag}", "sp", size, SETTINGS + "#rcs-sources", control, True, True,
                        "checking" if status == "checking" else None))
    for hub in ("sp", "mi"):
        for size, tag in ((DESKS[1], "1440"), (PHONE, "phone")):
            out.append((f"settings-{tag}-{hub}", hub, size, SETTINGS, {"variant": "live"}, True, True, None))
            out.append((f"settings-{tag}-{hub}-new", hub, size, SETTINGS + "?trip=new", {"variant": "live"}, True,
                        True, None))
    return out


CHECK = """() => {
  const out = [], vw = document.documentElement.clientWidth;
  // Inside a sideways scroll strip that itself fits: reachable by swiping, not an overflow.
  const scrolled = e => { for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) {
    const o = getComputedStyle(p).overflowX;
    if (o === 'auto' || o === 'scroll') return p.getBoundingClientRect().right <= vw + 1; } return false; };
  // A form control whose <label> is a 48 px target (the hub's toggles) is big enough.
  const bigLabel = e => [...(e.labels || [])].some(l => { const b = l.getBoundingClientRect(); return b.height >= 47.5 && b.width >= 47.5; });
  if (document.documentElement.scrollWidth > vw + 1) out.push('page scrolls sideways ' + document.documentElement.scrollWidth);
  for (const e of document.querySelectorAll('body *')) {
    const r = e.getBoundingClientRect(), cs = getComputedStyle(e);
    if (!r.width || cs.visibility === 'hidden' || e.closest('[hidden]')) continue;
    // Inside the map, tiles, the line layer and labels run past its edge by design; the map clips
    // them. The map element itself is still checked like everything else.
    if (e.closest('.leaflet-container') && !e.matches('.leaflet-container')) {
      if (e.matches('a[href]') && !e.closest('.leaflet-control-attribution') && (r.height < 47.5 || r.width < 47.5))
        out.push('small map control ' + e.tagName.toLowerCase() + ' ' + Math.round(r.width) + 'x' + Math.round(r.height));
      continue;
    }
    if (r.width <= 1 || r.height <= 1) continue;  // screen-reader-only (visually-hidden, live regions)
    const id = e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + (typeof e.className === 'string' && e.className ? '.' + e.className.trim().split(/\\s+/).join('.') : '');
    if (r.right > vw + 1 && !scrolled(e)) out.push('overflow ' + id + ' ' + Math.round(r.right));
    if (!e.matches('.leaflet-container') && e.scrollWidth > e.clientWidth + 1 && e.clientWidth > 0 && cs.overflowX !== 'visible' && cs.overflowX !== 'auto'
        && cs.overflowX !== 'scroll' && !e.closest('[data-ellipsis]') && cs.textOverflow !== 'ellipsis')
      out.push('clip ' + id);
    if (e.matches('button, a[href], [role=button], select, input:not([type=hidden]), summary')
        && !e.matches('.visually-hidden, [tabindex="-1"]') && (r.height < 47.5 || r.width < 47.5) && !bigLabel(e))
      out.push('small ' + id + ' ' + Math.round(r.width) + 'x' + Math.round(r.height) + ' ' + (e.textContent || '').trim().slice(0, 30));
  }
  // A line's leading icon sits beside its text's first line, never alone on a row above it.
  for (const ln of document.querySelectorAll('.rc-ev, .rc-stn')) {
    const icon = ln.querySelector(':scope > svg'), text = ln.querySelector(':scope > span');
    if (!icon || !text || !ln.getBoundingClientRect().width) continue;
    if (icon.getBoundingClientRect().bottom <= text.getBoundingClientRect().top + 1)
      out.push('icon above its text ' + ln.className + ' ' + (text.textContent || '').trim().slice(0, 30));
  }
  return [...new Set(out)];
}"""


def write_control(hub, control):
    Path(f"/tmp/rc-{hub}.json").write_text(json.dumps(control))


async def signer(route):
    req = route.request
    u = urllib.parse.urlsplit(req.url)
    if u.hostname != "127.0.0.1":
        await route.continue_()
        return
    path = u.path + (f"?{u.query}" if u.query else "")
    ident = ADMIN if os.environ.get("RC_SHOOT_ADMIN") == "1" else None
    headers = dict(req.headers)
    headers.update(signed_headers("shoot", req.method, path, identity=ident))
    await route.continue_(headers=headers)


NOIMG = "wsdot:9592"
# The Referer each OSM tile request carried (the tile policy wants one); None = sent without.
TILE_REFERERS = {}


async def no_image(route):
    await route.fulfill(status=404, body="No image")


async def open_page(browser, hub, size, path, admin, action=None):
    os.environ["RC_SHOOT_ADMIN"] = "1" if admin else "0"
    ctx = await browser.new_context(viewport={"width": size[0], "height": size[1]}, device_scale_factor=1)
    await ctx.route("**/*", signer)

    page = await ctx.new_page()
    errors = []
    page.on("pageerror", lambda x: errors.append(str(x)))
    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
    page.on("dialog", lambda d: errors.append("native dialog: " + d.type))
    page.on("request", lambda r: "tile.openstreetmap.org" in r.url and TILE_REFERERS.__setitem__(
        r.headers.get("referer"), TILE_REFERERS.get(r.headers.get("referer"), 0) + 1))
    await page.goto(f"http://127.0.0.1:{PORTS[hub]}{path}")
    await page.wait_for_load_state("networkidle")
    if action and action.startswith("noimg"):
        # Fail the first visible camera (WSDOT 9592 when it is on the page): registered last, so it
        # wins over the signer; the page then shows what a proxy 404 looks like.
        global NOIMG
        ids = await page.eval_on_selector_all(".rc-thumb[data-cam]:not(.rc-extra)", "els => els.map(e => e.dataset.cam)")
        NOIMG = "wsdot:9592" if "wsdot:9592" in ids else ids[0]
        await ctx.route(f"**/cam/{NOIMG}*", no_image)
        await page.reload()
        await page.wait_for_load_state("networkidle")
        errors.clear()
    await page.wait_for_timeout(400)
    return ctx, page, errors


async def act(page, action):
    if action == "expand":
        await page.click(".rc-seg .rc-what >> nth=2")
    elif action == "expand-ab":
        await page.click(".rc-seg:has-text('Banff') .rc-what >> nth=0")
    elif action == "border-canmore":
        row = page.locator(".rc-seg[data-rc-row]", has_text="Canmore").filter(has_text="BC/AB border").first
        await row.locator(".rc-what").first.click()
        await page.wait_for_timeout(500)
        # Open every "Details" disclosure in the row, then bring the row's bottom into view.
        for d in await row.locator("details").all():
            await d.evaluate("e => { e.open = true; }")
        await row.evaluate("e => e.scrollIntoView({block: 'end'})")
        # The camera stills load lazily once the row is in view: wait for them (best effort).
        try:
            await page.wait_for_function(
                "r => [...document.querySelectorAll(`.rc-seg[data-rc-row='${r}'] .rc-thumb img`)]"
                ".every(i => i.complete && i.naturalWidth > 0)",
                arg=await row.get_attribute("data-rc-row"), timeout=8000)
        except Exception:  # noqa: BLE001 - a slow still is not a page problem
            pass
        await page.wait_for_timeout(500)
    elif action == "camera-ab":
        await page.click('.rc-seg:has(.rc-thumb[data-cam^="ab511:"]) .rc-what >> nth=0')
        await page.click('.rc-seg.rc-sel .rc-thumb[data-cam^="ab511:"] >> nth=0')
        await page.wait_for_timeout(1500)
    elif action == "checking":   # the key is being checked: hold the POST so "Checking…" stays
        async def hold(route):
            return None   # never answered: the request stays pending
        await page.route("**/settings/key/ab511", hold)
        await page.fill('.rcs-src[data-src="ab511"] .rcs-key', "a-developer-key-123")
        await page.click('.rcs-src[data-src="ab511"] .rcs-key-save')
        await page.wait_for_timeout(300)
    elif action == "camera":
        await page.click(".rc-seg:has(.rc-thumb[data-cam]) .rc-what >> nth=0")
        await page.click(".rc-seg.rc-sel .rc-thumb[data-cam] >> nth=0")
        await page.wait_for_timeout(1500)
    elif action == "noimg":
        await page.click(f'.rc-seg:has(.rc-thumb[data-cam="{NOIMG}"]) .rc-what')
        await page.wait_for_timeout(800)
    elif action == "noimg-viewer":
        await page.click(f'.rc-seg:has(.rc-thumb[data-cam="{NOIMG}"]) .rc-what')
        await page.click(f'.rc-thumb[data-cam="{NOIMG}"]')
        await page.wait_for_timeout(1500)
    elif action.startswith("map-"):
        await map_action(page, action)
    await page.wait_for_timeout(300)


ROW_WITH_CAMS = """n => { const r = [...document.querySelectorAll('.rc-seg[data-rc-row]')]
  .filter(r => r.querySelectorAll('.rc-thumb[data-cam]').length >= n);
  return r.length ? r[Math.floor(r.length / 2)].dataset.rcRow : null; }"""
MARKER = """many => { const m = document.getElementById('rc-map').getBoundingClientRect();
  const v = [...document.querySelectorAll('.rc-camw')].filter(e => e.style.visibility !== 'hidden'
    && (!many || e.querySelector('.rc-cnt'))).filter(e => { const r = e.getBoundingClientRect();
    return r.top > m.top + 60 && r.bottom < m.bottom - 20 && r.left > m.left + 20 && r.right < m.right - 20; });
  if (!v.length) return false; v[0].setAttribute('data-shoot', '1'); return true; }"""


async def map_action(page, action):
    await page.wait_for_function("!!(window.rcMap && document.querySelector('#rc-map .rc-hit'))")
    row = await page.evaluate(ROW_WITH_CAMS, 3 if action == "map-cluster" else 2)
    if action == "map-preview-noimg":
        await page.context.route("**/cam/**", no_image)
    await page.click(f'.rc-seg[data-rc-row="{row}"] .rc-what')
    await page.evaluate("document.getElementById('rc-mapc').scrollIntoView({block: 'start'})")
    await page.wait_for_timeout(700)
    if action in ("map-select",):
        return
    many = action == "map-cluster"
    found = False
    for z in ((11, 10, 9, 8, 7) if many else (13, 14, 15)):
        if not many:   # one camera on its own, in the middle
            await page.evaluate("""([r, z]) => { const s = JSON.parse(document.getElementById('rc-state').textContent)
                .secs.filter(x => String(x.row) === String(r))[0];
                window.rcMap.map.setView(s.cams[0].at, z, {animate: false}); }""", [row, z])
        else:
            await page.evaluate("z => window.rcMap.map.setZoom(z, {animate: false})", z)
        await page.wait_for_timeout(500)
        if await page.evaluate(MARKER, many):
            found = True
            break
    if not found:
        raise RuntimeError(f"{action}: no camera marker on the map")
    await page.click("[data-shoot='1']")
    await page.wait_for_timeout(1800)   # the card, its picture and the fade


async def run(out_dir, only):
    from playwright.async_api import async_playwright

    report = {"shots": {}, "sweep": {}}
    bad = 0
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        for name, hub, size, path, control, full, admin, action in shots():
            if only and name not in only:
                continue
            write_control(hub, control)
            ctx, page, errors = await open_page(browser, hub, size, path, admin, action)
            if action:
                try:
                    await act(page, action)
                except Exception as exc:  # noqa: BLE001 - one failed action is a problem, not the end of the run
                    errors.append(f"action {action} failed: {str(exc).splitlines()[0]}")
            problems = await page.evaluate(CHECK)
            if full:
                # The SDK shell scrolls inside <body> (html, body { height: 100% }), so Playwright's full-page
                # capture paints only the first viewport. Grow the viewport to the content instead.
                tall = await page.evaluate("Math.max(document.body.scrollHeight, document.documentElement.scrollHeight)")
                await page.set_viewport_size({"width": size[0], "height": max(size[1], tall)})
                await page.wait_for_timeout(300)
            await page.screenshot(path=str(out_dir / f"{name}.png"))
            if action and "noimg" in action:   # the 404 is the point of these shots
                errors = [e for e in errors if "404" not in e]
            problems += [f"error {e}" for e in errors]
            report["shots"][name] = problems
            bad += bool(problems)
            print(f"{name:34s} {'OK' if not problems else 'PROBLEMS'}", *("\n    " + x for x in problems[:20]))
            await ctx.close()
        if not only:
            widths = sorted(set(range(601, 1921, 20)) | {b + d for b in BREAKS for d in (-1, 0, 1)} | {1920})
            for label, hub, path, control, admin in (
                    ("page-open", "sp", PAGE, {"variant": "open", "night": False}, False),
                    ("page-closed", "sp", PAGE, {"variant": "closed", "night": False}, False),
                    ("page-mi-no_wsdot", "mi", PAGE, {"variant": "no_wsdot", "night": False}, False),
                    ("settings-sp", "sp", SETTINGS, {"variant": "live"}, True),
                    ("settings-mi-new", "mi", SETTINGS + "?trip=new", {"variant": "live"}, True)):
                write_control(hub, control)
                ctx, page, errors = await open_page(browser, hub, (1920, 1000), path, admin)
                fails = {}
                for w in widths:
                    if w < 601:
                        continue
                    await page.set_viewport_size({"width": w, "height": 1000})
                    await page.wait_for_timeout(60)
                    problems = [x for x in await page.evaluate(CHECK) if not x.startswith("small ")]
                    if problems:
                        fails[w] = problems[:5]
                report["sweep"][label] = {"widths": len([w for w in widths if w >= 601]), "failures": fails}
                bad += bool(fails)
                print(f"sweep {label:24s} {len(widths)} widths, {len(fails)} with problems",
                      *(f"\n    {w}: {v}" for w, v in list(fails.items())[:6]))
                await ctx.close()
        await browser.close()
    report["tile_referers"] = {str(k): v for k, v in TILE_REFERERS.items()}
    print("OSM tile requests by Referer:", report["tile_referers"])
    if not TILE_REFERERS or None in TILE_REFERERS:
        bad += 1
    (out_dir / "report.json").write_text(json.dumps(report, indent=1))
    return bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="shots")
    ap.add_argument("--only", nargs="*")
    args = ap.parse_args()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    procs = []
    for hub, port in PORTS.items():
        write_control(hub, {"variant": "live"})
        procs.append(subprocess.Popen([sys.executable, str(HERE / "serve.py"), "--hub", hub, "--port", str(port),
                                       "--control", f"/tmp/rc-{hub}.json"]))
    try:
        _wait_ready()
        # Give live mode its first poll of every feed .
        time.sleep(int(os.environ.get("RC_WARMUP", "60")))
        bad = asyncio.run(run(out_dir, args.only))
    finally:
        for proc in procs:
            proc.terminate()
    sys.exit(1 if bad else 0)


def _wait_ready():
    import urllib.request

    deadline = time.time() + 60
    for port in PORTS.values():
        while True:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/_bdh/health", timeout=2)
                break
            except Exception:  # noqa: BLE001 - not up yet
                if time.time() > deadline:
                    raise SystemExit(f"serve.py on {port} didn't start")
                time.sleep(1)


if __name__ == "__main__":
    main()
