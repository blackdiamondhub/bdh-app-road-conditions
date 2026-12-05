import asyncio, json, sys
from playwright.async_api import async_playwright
B = "http://127.0.0.1:8765/"
W, P, D = (1920, 1080), (390, 844), (1440, 900)
S = [
 ("wall-day-clear", W, "index.html?hub=sp&trip=sumas&state=clear", False),
 ("wall-day-caution", W, "index.html?hub=sp&trip=sumas&state=caution", False),
 ("wall-day-closed", W, "index.html?hub=sp&trip=sumas&state=closed", False),
 ("wall-night-caution", W, "index.html?hub=sp&trip=sumas&state=caution&theme=night", False),
 ("wall-night-closed", W, "index.html?hub=sp&trip=sumas&state=closed&theme=night", False),
 ("wall-stale", W, "index.html?hub=sp&trip=sumas&state=stale", False),
 ("wall-camera", W, "index.html?hub=sp&trip=sumas&state=caution&cam=686", False),
 ("wall-expanded", W, "index.html?hub=sp&trip=sumas&state=caution&open=s4", True),
 ("wall-trips-pullman", W, "index.html?hub=mi&trips=2&trip=pullman&state=caution", False),
 ("wall-trips-pullman-clear", W, "index.html?hub=mi&trips=2&trip=pullman&state=clear", False),
 ("wall-trips-pullman-nocode", W, "index.html?hub=mi&trips=2&trip=pullman&state=clear&nocode=1", False),
 ("wall-trips-sumas-mi", W, "index.html?hub=mi&trips=2&trip=sumas&state=caution", False),
 ("phone-clear", P, "index.html?hub=sp&trip=sumas&state=clear", True),
 ("phone-caution", P, "index.html?hub=sp&trip=sumas&state=caution", True),
 ("phone-closed", P, "index.html?hub=sp&trip=sumas&state=closed", True),
 ("phone-closed-fold", P, "index.html?hub=sp&trip=sumas&state=closed", False),
 ("phone-camera", P, "index.html?hub=sp&trip=sumas&state=caution&cam=686", False),
 ("phone-trips-pullman", P, "index.html?hub=mi&trips=2&trip=pullman&state=caution", True),
 ("desk1440-caution", D, "index.html?hub=sp&trip=sumas&state=caution", True),
 ("desk1440-closed", D, "index.html?hub=sp&trip=sumas&state=closed", True),
 ("desk1280-caution", (1280, 800), "index.html?hub=sp&trip=sumas&state=caution", True),
 ("desk1680-caution", (1680, 1000), "index.html?hub=sp&trip=sumas&state=caution", True),
 ("settings-1440", D, "settings.html?view=edit&code=set", True),
 ("settings-1440-nocode", D, "settings.html?view=edit&code=missing", True),
 ("settings-1440-new", D, "settings.html?view=new&code=set", True),
 ("settings-phone", P, "settings.html?view=edit&code=missing", True),
]
CHK = """() => { const out=[]; const vw=document.documentElement.clientWidth;
 for (const e of document.querySelectorAll('body *')) { const r=e.getBoundingClientRect(); if(!r.width) continue;
  if (r.right>vw+1) out.push('overflow '+e.tagName+'.'+e.className+' '+Math.round(r.right));
  if (e.scrollWidth>e.clientWidth+2 && getComputedStyle(e).overflowX==='hidden' && e.clientWidth>0 && !/ellip/.test(getComputedStyle(e).textOverflow)) out.push('clip '+e.tagName+'.'+e.className);
  if (e.matches('button,a,[role=button],select,input') && getComputedStyle(e).visibility!=='hidden' && (r.height<47.5||r.width<47.5)) out.push('small '+e.tagName+'.'+e.className+' '+Math.round(r.width)+'x'+Math.round(r.height)+' '+(e.textContent||'').trim().slice(0,30)); }
 return {h: document.documentElement.scrollHeight, out: [...new Set(out)].slice(0,25)}; }"""
async def main():
    only = sys.argv[1:]
    async with async_playwright() as p:
        b = await p.chromium.launch()
        errs = {}
        for name, (w, h), url, full in S:
            if only and name not in only: continue
            pg = await b.new_page(viewport={"width": w, "height": h}, device_scale_factor=1)
            e = []; pg.on("pageerror", lambda x, e=e: e.append(str(x))); pg.on("console", lambda m, e=e: m.type == "error" and e.append(m.text))
            await pg.goto(B + url); await pg.wait_for_load_state("networkidle"); await pg.wait_for_timeout(300)
            await pg.screenshot(path=f"shots/{name}.png", full_page=full)
            r = await pg.evaluate(CHK)
            print(name, "scrollH", r["h"], "errors", e); [print("   ", o) for o in r["out"]]
            await pg.close()
        await b.close()
asyncio.run(main())