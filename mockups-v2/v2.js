// Road Conditions 0.2 interactive mockup. Design material, not product code.
(function () {
  'use strict';
  const Q = new URLSearchParams(location.search);
  const P = {
    trip: Q.get('trip') || 'sumas', state: Q.get('state') || 'caution', dir: Q.get('dir') || 'fwd',
    theme: Q.get('theme') || 'day', one: Q.get('one') === '1', shot: Q.get('shot') === '1',
  };
  P.hub = Q.get('hub') || (P.trip === 'pullman' ? 'mi' : 'sp');
  let SEL = Q.get('sel') || null;
  if (P.theme === 'night') document.body.classList.add('theme-night');
  if (P.shot) document.body.classList.add('shot');

  const HUB = MOCK.hubs[P.hub], TRIP = MOCK.trips[P.trip], ST = TRIP.states[P.state] || {};
  const IMP = HUB.units === 'imperial', REV = P.dir === 'rev', STALE = !!ST._stale;
  const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

  // ── units and times (the hub supplies both) ──
  const dist = km => IMP ? `${Math.round(km * 0.621371)} mi` : `${Math.round(km)} km`;
  const elev = m => IMP ? `${Math.round(m * 3.28084).toLocaleString('en-US')} ft` : `${m.toLocaleString('en-US')} m`;
  const temp = c => { const v = IMP ? Math.round(c * 9 / 5 + 32) : Math.round(c); return `${v < 0 ? '−' + Math.abs(v) : v}°${IMP ? 'F' : 'C'}`; };
  const clock = m => { m = (m + HUB.offset + 1440) % 1440; const h = Math.floor(m / 60), mm = m % 60;
    return `${(h % 12) || 12}:${String(mm).padStart(2, '0')} ${h < 12 ? 'AM' : 'PM'}`; };
  const dur = (m, round) => { if (round) m = Math.round(m / 5) * 5; const h = Math.floor(m / 60), r = m % 60;
    return h ? (r ? `${h} h ${String(r).padStart(2, '0')} min` : `${h} h`) : `${r} min`; };
  const durShort = m => { const h = Math.floor(m / 60), r = m % 60; return h ? (r ? `${h} h ${r} min` : `${h} h`) : `${r} min`; };
  document.getElementById('hb-clock').textContent = HUB.clock;

  // ── glyphs ──
  const S = (p, w = 2.4) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="${w}" stroke-linecap="round" stroke-linejoin="round">${p}</svg>`;
  const G = {
    open: S('<circle cx="12" cy="12" r="9"/><path d="M8 12.5l2.8 2.8L16.5 9.5"/>'),
    caution: S('<path d="M12 3.5L2.5 20h19z"/><path d="M12 10v4.5"/><path d="M12 17.3v.2"/>'),
    closed: S('<circle cx="12" cy="12" r="9"/><path d="M7 12h10"/>', 3),
    unknown: S('<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>'),
    info: S('<circle cx="12" cy="12" r="9"/><path d="M12 11v5"/><path d="M12 8v.2"/>'),
    cam: S('<rect x="3" y="7" width="13" height="10" rx="2"/><path d="M16 11l5-3v8l-5-3"/>'),
    chev: S('<path d="M6 9l6 6 6-6"/>'),
    pass: S('<path d="M2.5 19l6.5-11 4 6 2.5-3.5L21.5 19z"/>'),
    flag: S('<path d="M5 21V4"/><path d="M5 4h12l-2.5 4L17 12H5"/>'),
    route: S('<path d="M6 19c3 0 3-6 6-6s3-6 6-6"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="7" r="2"/>'),
    map: S('<path d="M9 4L3 6v14l6-2 6 2 6-2V4l-6 2z"/><path d="M9 4v14M15 6v14"/>'),
    x: S('<path d="M6 6l12 12M18 6L6 18"/>', 2.6),
    l: S('<path d="M15 5l-7 7 7 7"/>', 2.6), r: S('<path d="M9 5l7 7-7 7"/>', 2.6),
    therm: S('<path d="M10 14V5a2 2 0 0 1 4 0v9a4 4 0 1 1-4 0z"/>'),
    expand: S('<path d="M14 4h6v6M10 20H4v-6M20 4l-7 7M4 20l7-7"/>', 2.6),
    arrow: S('<path d="M4 12h15M13 6l6 6-6 6"/>'),
  };
  // Status lines: colour + pattern (colour-blind cue) + a dark casing so they read on any tile.
  const LINE = {
    open: { color: '#22a05a', weight: 7, dash: null, cap: 'round' },
    caution: { color: '#e08a1e', weight: 7, dash: '18 10', cap: 'butt' },
    closed: { color: '#e04545', weight: 8, dash: '2 11', cap: 'round' },
    unknown: { color: '#8a9bb0', weight: 5, dash: '1 9', cap: 'round' },
  };
  const WORD = { open: 'Open', caution: 'Caution', closed: 'Closed', unknown: 'Unknown', nodata: 'No data' };

  // ── model: sections in travel order ──
  const legs = ROUTES[P.trip];
  let secs = TRIP.secs.map((s, i) => {
    const L = legs[i], o = ST[s.id] || {};
    const status = STALE ? 'unknown' : (o.status || 'open');
    const evs = (o.ev || []).map(e => ({ kind: e[0], text: e[1], delay: e[2], at: e[3] }));
    const delay = STALE ? 0 : evs.reduce((a, e) => a + (e.delay || 0), 0);
    return { ...s, from: L.from, to: L.to, km: L.km, line: L.line.slice(), status, evs, delay, pass: o.pass || null, cams: [] };
  });
  // Cameras: assign each to its nearest section (the app does this from the route geometry).
  const d2 = (a, b) => (a[0] - b[0]) ** 2 + ((a[1] - b[1]) * Math.cos(a[0] * Math.PI / 180)) ** 2;
  TRIP.cams.forEach(c => {
    let best = null, bd = 1e9;
    secs.forEach(s => s.line.forEach(p => { const d = d2(p, [c[2], c[3]]); if (d < bd) { bd = d; best = s; } }));
    best.cams.push({ id: String(c[0]), name: c[1], at: [c[2], c[3]], t: 0 });
  });
  secs.forEach(s => s.cams.forEach((c, i) => { c.t = i; }));
  if (TRIP.pass) { const ps = secs.find(s => s.id === TRIP.pass.sec); ps.passInfo = TRIP.pass;
    ps.cams.sort((a, b) => (b.id === String(TRIP.pass.cam)) - (a.id === String(TRIP.pass.cam))); }
  if (REV) { secs = secs.reverse().map(s => ({ ...s, from: s.to, to: s.from, line: s.line.slice().reverse(), cams: s.cams.slice().reverse() }));
    if (TRIP.pass) { const ps = secs.find(s => s.id === TRIP.pass.sec);
      ps.cams.sort((a, b) => (b.id === String(TRIP.pass.cam)) - (a.id === String(TRIP.pass.cam))); } }
  const BORDER = TRIP.border ? { ...TRIP.border, wait: TRIP.border.wait[P.dir], into: TRIP.border.into[P.dir] } : null;
  const asOf = STALE ? ST._stale : TRIP.asOf;

  const rank = { open: 0, unknown: 1, caution: 2, closed: 3 };
  const worst = secs.reduce((w, s) => rank[s.status] > rank[w.status] ? s : w, secs[0]);
  const overall = STALE ? 'unknown' : worst.status;
  const driveMin = secs.reduce((a, s) => a + s.min, 0), delayMin = secs.reduce((a, s) => a + s.delay, 0);
  const borderMin = BORDER ? BORDER.wait : 0;

  // ── banner text ──
  function firstEv(s, kinds) { return s.evs.find(e => kinds.includes(e.kind)); }
  function bannerReason() {
    if (overall === 'unknown') return `Road reports haven't updated since ${clock(asOf)}. Conditions may have changed.`;
    if (overall === 'open') return 'No closures or warnings on your route.';
    const s = worst, e = firstEv(s, [s.status]);
    const where = `${s.road}, ${s.from} → ${s.to}`;
    if (s.status === 'closed') { const c = e.text.split('. Next')[0]; return `${where}: ${c.charAt(0).toLowerCase() + c.slice(1)}.`; }
    const more = secs.filter(x => x.status === 'caution').length - 1;
    const t = e ? e.text.split('. ')[0] : 'Check conditions';
    return `${where}: ${t.charAt(0).toLowerCase() + t.slice(1)}.${more > 0 ? ` +${more} more` : ''}`;
  }
  function estimate() {
    if (overall === 'closed') return `<div class="est"><div class="l">Estimate</div><div class="v">No estimate</div>
      <div class="b">The route is closed</div><div class="n">Shown again when it reopens</div></div>`;
    const tot = driveMin + delayMin + borderMin;
    const parts = [`${durShort(driveMin)} drive`];
    if (borderMin) parts.push(`${borderMin} min border`);
    if (delayMin) parts.push(`<span class="d">${delayMin} min delays</span>`);
    const note = STALE ? 'Road reports not updating' : 'Typical driving, no live traffic';
    return `<div class="est"><div class="l">Estimate</div><div class="v">About ${dur(tot, true)}</div>
      <div class="b">${parts.join(' + ')}</div><div class="n">${note}</div></div>`;
  }

  // ── rendering ──
  const app = document.getElementById('app');
  const tripsHtml = P.one ? `<div class="rc-trip-name">${TRIP.name.join(' – ')}</div>` :
    `<div class="seg-ctl trips" role="group" aria-label="Trip">${['sumas', 'pullman'].map(t =>
      `<button type="button" data-trip="${t}" aria-pressed="${t === P.trip}">${G.route}${t === 'sumas' ? 'Sumas border' : 'Pullman'}</button>`).join('')}</div>`;
  const dirHtml = `<div class="seg-ctl dir" role="group" aria-label="Direction">${TRIP.dirs.map((d, i) =>
    `<button type="button" data-dir="${i ? 'rev' : 'fwd'}" aria-pressed="${(i === 1) === REV}">${d}</button>`).join('')}</div>`;
  app.insertAdjacentHTML('beforeend', `
    <div class="rc-bar">${tripsHtml}${dirHtml}</div>
    <section class="rc-banner ${overall}" aria-live="polite">
      <div class="ic">${G[overall]}</div>
      <div><div class="w">${overall === 'open' ? 'Open all the way' : WORD[overall]}</div>
        <div class="r">${esc(bannerReason())}</div>
        <div class="asof">As of ${clock(asOf)} · ${REV ? TRIP.name[1] : TRIP.name[0]} → ${REV ? TRIP.name[0] : TRIP.name[1]}</div></div>
      ${estimate()}
    </section>
    <div class="rc-main">
      <div class="rc-list" id="list" aria-label="Route sections"></div>
      <div class="rc-mapc" id="mapc"><div id="map" role="region" aria-label="Route map"></div>
        <button class="mbtn" id="whole" hidden>${G.route}Whole route</button>
        <div class="legend" aria-hidden="true">
          ${['open', 'caution', 'closed', 'unknown'].map(k => `<span>${lineSwatch(k)}${WORD[k]}</span>`).join('')}
        </div>
      </div>
    </div>`);

  function lineSwatch(k) {
    const st = LINE[k];
    return `<svg viewBox="0 0 34 10"><line x1="2" y1="5" x2="32" y2="5" stroke="#0b0f16" stroke-width="9" stroke-linecap="round"/>
      <line x1="2" y1="5" x2="32" y2="5" stroke="${st.color}" stroke-width="${Math.min(st.weight, 6)}" stroke-linecap="${st.cap}" stroke-dasharray="${st.dash ? st.dash.replace(/(\d+)/g, n => Math.round(n * .55)) : ''}"/></svg>`;
  }

  function keyLine(s) {
    if (s.status === 'unknown') return `<div class="k">${G.unknown}<span>No report since ${clock(asOf)}</span></div>`;
    const e = firstEv(s, ['closed']) || firstEv(s, ['caution']);
    if (e) return `<div class="k ${e.kind}">${G[e.kind]}<span>${esc(e.text)}</span></div>`;
    if (s.passInfo && s.pass) return '';
    const i = firstEv(s, ['info']);
    if (i) return `<div class="k">${G.info}<span>${esc(i.text)}</span></div>`;
    return `<div class="k">${G.open}<span>No warnings</span></div>`;
  }
  function passLine(s) {
    if (!s.passInfo || !s.pass) return '';
    const p = s.pass, pi = s.passInfo;
    let t = `${pi.name} ${elev(pi.elev)} · ${p.road != null ? 'road ' + temp(p.road) : temp(p.air)} · ${p.surface}`;
    if (p.restr) { const mine = p.restr[REV ? 'rev' : 'fwd']; t += ` · ${REV ? 'Westbound' : 'Eastbound'}: ${mine[1]}`; }
    return `<div class="k pass">${G.pass}<span>${esc(t)}${STALE ? ` (as of ${clock(asOf - 10)})` : ''}</span></div>`;
  }
  function timeCell(s) {
    if (s.status === 'closed') return `<div class="tm">${dist(s.km)}<span class="no">No time while closed</span></div>`;
    return `<div class="tm">${dist(s.km)} · <b>${durShort(s.min)}</b>${s.delay ? `<span class="dl">+${s.delay} min delay</span>` : ''}</div>`;
  }
  function passBlock(s) {
    if (!s.passInfo || !s.pass) return '';
    const p = s.pass, pi = s.passInfo, rep = clock(asOf - 10);
    const nums = [[temp(p.air), 'Air']];
    if (p.road != null) nums.push([temp(p.road), 'Road']);
    nums.push([p.surface, 'Surface', 1]);
    if (p.weather) nums.push([p.weather, 'Weather', 1]);
    let restr = '';
    if (p.restr) {
      const mine = REV ? 'rev' : 'fwd', other = REV ? 'fwd' : 'rev', nm = { fwd: 'Eastbound', rev: 'Westbound' };
      restr = `<div class="restr"><div class="d">${nm[mine]} <em>(your way)</em></div><div class="mine lv${p.restr[mine][0]}">${p.restr[mine][1]}</div>
        <div class="d">${nm[other]}</div><div class="lv${p.restr[other][0]}">${p.restr[other][1]}</div></div>`;
    }
    const fc = (p.fc || []).map(f => `<div class="fc"><b>${f[0]}</b>${esc(f[1])}</div>`).join('');
    return `<div class="pass"><h3>${G.pass}${pi.name}<span class="el">${elev(pi.elev)}</span>
        <span class="rp">${pi.wsdot ? 'WSDOT' : 'DriveBC'} report ${rep}</span></h3>
      <div class="nums">${nums.map(n => `<div class="num"><div class="v${n[2] ? ' txt' : ''}">${esc(n[0])}</div><div class="l">${n[1]}</div></div>`).join('')}</div>
      ${restr}${fc}</div>`;
  }
  // ── camera images: one frame + fallback used by the strip, the map preview and the viewer ──
  const CS = TRIP.camState || {}, NOW = TRIP.asOf + 2;
  const DIRW = { N: 'north', S: 'south', E: 'east', W: 'west' };
  const camAge = c => (CS[c.id] && CS[c.id].age) || 1 + (c.id.length + c.t) % 3;
  const camOld = c => camAge(c) > 10; // rule 34: show the image time once it is over 10 minutes old
  const camDirTxt = c => MOCK.camDir[c.id] ? `Looking ${DIRW[MOCK.camDir[c.id]]}` : '';
  const ageTxt = c => { const a = camAge(c); return camOld(c) ? `${a} min ago · ${clock(NOW - a)}` : (a <= 1 ? 'Just now' : `${a} min ago`); };
  // A failing image gets the same "Image unavailable" frame everywhere (the 0.1 rc-noimg fallback).
  const camSrc = c => CS[c.id] && CS[c.id].none ? `cams/_unavailable_${c.id}.jpg` : `cams/${c.id}.jpg`;
  const frame = (c, cls = '') => `<span class="cframe ${cls}"><img src="${camSrc(c)}" alt=""></span>`;
  document.addEventListener('error', e => { const t = e.target; if (t.tagName === 'IMG' && t.parentNode.classList.contains('cframe')) t.parentNode.classList.add('noimg'); }, true);

  function strip(s) {
    if (!s.cams.length) return `<div class="ev none">${G.cam}No cameras on this section</div>`;
    const show = s.cams.slice(0, 4), more = s.cams.length - show.length;
    return `<div class="strip">${show.map(c => `<button class="thumb" data-sec="${s.id}" data-cam="${c.id}" aria-label="${esc(c.name)} camera, enlarge">
        ${frame(c)}<span class="n">${esc(c.name)}</span></button>`).join('')}
      ${more > 0 ? `<button class="thumb more" data-sec="${s.id}" data-cam="${s.cams[4].id}">+${more}<small>more</small></button>` : ''}</div>`;
  }
  function row(s) {
    const evs = s.status === 'unknown' ? `<div class="ev none">${G.unknown}No current report. Last update ${clock(asOf)}.</div>` :
      (s.evs.length ? s.evs.map(e => `<div class="ev ${e.kind}">${G[e.kind]}<span>${esc(e.text)}</span></div>`).join('')
        : `<div class="ev none">${G.open}No closures, warnings or roadwork</div>`);
    const stn = s.station ? `<div class="stn">${G.therm}${s.station.name} weather station: air ${temp(s.station.air)}${s.station.road != null ? `, road ${temp(s.station.road)}` : ''}${s.station.surface ? `, ${s.station.surface.toLowerCase()}` : ''}</div>` : '';
    return `<article class="seg ${s.status}" id="row-${s.id}" data-sec="${s.id}">
      <button class="seg-h" type="button" aria-expanded="false" data-sec="${s.id}">
        <span class="chip ${s.status} h-chip">${G[s.status]}${WORD[s.status]}</span>
        <span class="t"><b>${esc(s.from)} → ${esc(s.to)}</b><span class="rd">${esc(s.road)}</span>${s.passInfo ? '<span class="pbadge">PASS</span>' : ''}</span>
        ${timeCell(s)}
        ${keyLine(s)}${passLine(s)}
        <span class="side"><span class="chev">${G.chev}</span>${s.cams.length ? `<span class="camn">${G.cam}${s.cams.length}</span>` : ''}</span>
      </button>
      <div class="seg-x">${evs}${stn}${passBlock(s)}${strip(s)}
        <div class="x-acts"><button type="button" data-showmap="1">${G.map}Show on map</button></div></div>
    </article>`;
  }
  function borderRow() {
    if (!BORDER) return '';
    const w = STALE ? `<b>${BORDER.wait} min</b>last known, ${clock(asOf)}` : `<b>${BORDER.wait} min</b>wait ${BORDER.into}`;
    return `<article class="seg border" id="row-border" data-sec="border"><button class="seg-h stop" type="button" data-sec="border" style="display:flex">
      <span class="fl">${G.flag}</span><span class="t"><b>Border: ${esc(BORDER.name)}</b><br><span class="rd">${BORDER.src.join(' / ')} wait times</span></span>
      <span class="wt">${w}</span></button></article>`;
  }
  const list = document.getElementById('list');
  list.innerHTML = (REV ? borderRow() : '') + secs.map(row).join('') + (REV ? '' : borderRow()) +
    `<div class="rc-foot">${esc(TRIP.attribution)}</div>`;

  // ── map ──
  const map = L.map('map', { zoomControl: true, attributionControl: true, zoomSnap: 0.25 });
  map.attributionControl.setPrefix(false);
  const tiles = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 19, attribution: '© OpenStreetMap' }).addTo(map);
  tiles.on('load', () => { window.__tilesReady = (window.__tilesReady || 0) + 1; });
  const mapc = document.getElementById('mapc');

  const layers = {}; let DECL = [];
  const allBounds = L.latLngBounds([]);
  secs.forEach(s => {
    const st = LINE[s.status];
    const halo = L.polyline(s.line, { color: getComputedStyle(document.body).getPropertyValue('--sel').trim() || '#fff', weight: 22, opacity: 0, interactive: false }).addTo(map);
    const casing = L.polyline(s.line, { color: '#0b0f16', weight: st.weight + 5, opacity: .9, lineCap: 'round', interactive: false }).addTo(map);
    const line = L.polyline(s.line, { color: st.color, weight: st.weight, dashArray: st.dash, lineCap: st.cap, opacity: 1 }).addTo(map);
    const hit = L.polyline(s.line, { color: '#000', weight: 34, opacity: 0 }).addTo(map); // ≥48 px finger target along the line
    hit.on('click', () => { if (!tapGuard()) select(s.id, 'map'); });
    layers[s.id] = { halo, casing, line, hit, markers: [], cams: [] };
    allBounds.extend(line.getBounds());
  });
  const icon = (cls, inner, lab, left) => L.divIcon({ className: '', iconSize: [48, 48], iconAnchor: [24, 24],
    html: `<div class="mk ${cls}"><i>${inner}</i>${lab ? `<span class="mlab${left ? ' left' : ''}">${lab}</span>` : ''}</div>` });
  // Boundary towns: shared vocabulary with the list.
  const towns = [secs[0].from, ...secs.map(s => s.to)], tpts = [secs[0].line[0], ...secs.map(s => s.line[s.line.length - 1])];
  towns.forEach((t, i) => {
    const end = i === 0 || i === towns.length - 1;
    if (BORDER && ((REV && i === 0) || (!REV && i === towns.length - 1))) return; // the border marker labels this end
    const m = L.marker(tpts[i], { interactive: false, keyboard: false, icon: L.divIcon({ className: '', iconSize: [18, 18], iconAnchor: [9, 9],
      html: `<div class="mdot${end ? ' end' : ''}"></div><span class="mlab ${end ? 'end' : 'mid'}" style="position:absolute;left:24px;top:-3px">${esc(t)}</span>` }) }).addTo(map);
    DECL.push({ m, pri: end ? 4 : 5 });
  });
  // Status markers: one glyph per non-Open section, at its event (or the midpoint).
  const allUnknown = secs.every(s => s.status === 'unknown');
  secs.forEach(s => {
    if (s.status === 'open' || (s.status === 'unknown' && allUnknown)) return;
    const evs = s.evs.filter(e => e.at && (e.kind === 'closed' || e.kind === 'caution'));
    if (!evs.length && s.evs.some(e => !e.at && e.kind === s.status)) return; // carried by the pass marker
    const pts = evs.length ? evs.map(e => [e.kind, e.at]) : [[s.status, s.line[Math.floor(s.line.length / 2)]]];
    pts.forEach(([k, at]) => {
      const m = L.marker(at, { icon: icon(k, G[k]), zIndexOffset: k === 'closed' ? 900 : 800, title: `${WORD[k]}: ${s.from} → ${s.to}` }).addTo(map);
      m.on('click', () => { if (!tapGuard()) select(s.id, 'map'); });
      layers[s.id].markers.push(m); DECL.push({ m, pri: k === 'closed' ? 0 : 1 });
    });
  });
  if (TRIP.pass) {
    const pi = TRIP.pass, s = secs.find(x => x.id === pi.sec);
    // A restriction reported for the pass itself rides on the pass marker (tinted, with the status glyph) instead of a second marker.
    const onPass = s.evs.find(e => !e.at && (e.kind === 'caution' || e.kind === 'closed'));
    const cls = onPass ? `pass st-${onPass.kind}` : 'pass';
    const m = L.marker(pi.at, { icon: icon(cls, G.pass + (onPass ? `<b class="badge">${G[onPass.kind]}</b>` : ''), `${pi.name}<small>${elev(pi.elev)}</small>`, true),
      zIndexOffset: onPass ? 850 : 500 }).addTo(map);
    m.on('click', () => { if (!tapGuard()) select(s.id, 'map'); });
    layers[s.id].markers.push(m); DECL.push({ m, pri: onPass ? (onPass.kind === 'closed' ? 0 : 1) : 3 });
  }
  if (BORDER) {
    const m = L.marker(BORDER.at, { icon: icon('border', G.flag, `Border<small>${STALE ? `${BORDER.wait} min at ${clock(asOf)}` : BORDER.wait + ' min wait'}</small>`), zIndexOffset: 600 }).addTo(map);
    m.on('click', () => { if (!tapGuard()) select('border', 'map'); }); DECL.push({ m, pri: 2 });
  }
  // Cameras: drawn for the selected section only, grouped when they'd overlap ("4" bubble opens the viewer on the first).
  const camLayer = L.layerGroup().addTo(map);
  function drawCams() {
    camLayer.clearLayers(); DECL = DECL.filter(d => d.pri !== 3.5);
    const s = secs.find(x => x.id === SEL); if (!s) return;
    const groups = [];
    s.cams.forEach(c => {
      const p = map.latLngToContainerPoint(c.at);
      const g = groups.find(g => g.p.distanceTo(p) < 44);
      g ? g.cams.push(c) : groups.push({ p, at: c.at, cams: [c] });
    });
    window.__camGroups = groups.map(g => g.cams.map(c => c.id));
    groups.forEach(g => {
      const n = g.cams.length;
      const m = L.marker(g.at, { icon: icon('cam', G.cam + (n > 1 ? `<b class="cnt">${n}</b>` : '')), zIndexOffset: 300,
        title: g.cams.map(c => c.name).join(', ') }).addTo(camLayer);
      m.on('click', () => {
        if (PREV && PREV.m === m) { closePreview(); return; } // tapping the open marker again closes it
        openPreview(s, g.cams, m);
      });
      m._camIds = g.cams.map(c => c.id);
      DECL.push({ m, pri: 3.5, at: g.at });
    });
  }
  // Declutter: markers and labels never overlap. Icons are placed first, in priority order
  // (closure > caution > border > pass > cameras > end towns > other towns), then labels in the same order;
  // whatever would overlap yields until you zoom in.
  function declutter() {
    const kept = [], over = r => kept.some(k => r.left < k.right + 4 && r.right > k.left - 4 && r.top < k.bottom + 4 && r.bottom > k.top - 4);
    const live = DECL.filter(d => d.m.getElement() && map.hasLayer(d.m)).sort((a, b) => a.pri - b.pri);
    live.forEach(d => {
      const el = d.m.getElement(); el.style.visibility = '';
      const lab = el.querySelector('.mlab'); if (lab) lab.style.visibility = '';
      const ic = el.querySelector('i, .mdot'); let r = ic.getBoundingClientRect();
      if (d.pri === 3.5 && over(r)) { // a camera next to a busier marker steps aside rather than vanishing
        const base = map.latLngToContainerPoint(d.at);
        for (const [dx, dy] of [[46, 0], [-46, 0], [0, 46], [0, -46], [40, 40], [-40, -40]]) {
          d.m.setLatLng(map.containerPointToLatLng(base.add([dx, dy]))); r = ic.getBoundingClientRect();
          if (!over(r)) break;
        }
      }
      if (over(r)) { el.style.visibility = 'hidden'; d.hidden = true; } else { kept.push(r); d.hidden = false; }
    });
    live.forEach(d => {
      const lab = d.m.getElement().querySelector('.mlab'); if (!lab || d.hidden) return;
      const r = lab.getBoundingClientRect();
      if (over(r)) lab.style.visibility = 'hidden'; else kept.push(r);
    });
  }
  map.on('zoomstart', () => closePreview()); // a cluster may split on zoom, so its preview goes
  map.on('zoomend', () => { drawCams(); setTimeout(declutter, 0); });
  map.on('moveend', () => setTimeout(declutter, 0));
  map.on('click', () => closePreview());

  // ── camera preview: tap a camera marker → a card at the marker (wall/desktop) or a bottom sheet (phone).
  // Tap the image (or a cluster thumbnail) → the full-screen viewer. Tap the map, another marker or × → close.
  // While a preview is open, the first tap elsewhere on the map only closes it (it doesn't also change the selection).
  let PREV = null;
  const sheet = document.getElementById('sheet');
  const PHONE = () => innerWidth <= 600;
  function tapGuard() { if (!PREV) return false; closePreview(); return true; }
  function previewHtml(s, cams) {
    const x = `<button type="button" class="pv-x" data-pv="x" aria-label="Close preview">${G.x}</button>`;
    if (cams.length === 1) {
      const c = cams[0], dir = camDirTxt(c);
      return `<div class="pv one"><div class="pv-h"><div class="tt">${esc(c.name)}<small>${dir ? dir + ' · ' : ''}${esc(s.road)}</small></div>${x}</div>
        <button type="button" class="pv-img" data-pv="open" data-sec="${s.id}" data-cam="${c.id}" aria-label="${esc(c.name)} camera, full screen">
          ${frame(c, 'big')}<span class="pv-zoom">${G.expand}</span></button>
        <div class="pv-f">${CS[c.id] && CS[c.id].none ? '<span class="age">No picture right now</span>' : `<span class="age${camOld(c) ? ' old' : ''}">${G.unknown}${ageTxt(c)}</span>`}<span class="hint">${CS[c.id] && CS[c.id].none ? "Tap for the cameras nearby" : "Tap the picture for full screen"}</span></div></div>`;
    }
    const cap = PHONE() ? 4 : 6, show = cams.slice(0, cams.length > cap ? cap - 1 : cap), more = cams.length - show.length; // the last cell becomes "+N more"
    return `<div class="pv many"><div class="pv-h"><div class="tt">${cams.length} cameras here<small>${esc(s.road)} · tap one for full screen</small></div>${x}</div>
      <div class="pv-grid">${show.map(c => `<button type="button" class="pv-th" data-pv="open" data-sec="${s.id}" data-cam="${c.id}" aria-label="${esc(c.name)} camera, full screen">
        ${frame(c)}<span class="n">${esc(c.name)}</span>${camOld(c) ? `<span class="oldb">${G.unknown}${camAge(c)} min</span>` : ''}</button>`).join('')}
      ${more > 0 ? `<button type="button" class="pv-th more" data-pv="open" data-sec="${s.id}" data-cam="${cams[show.length].id}">+${more}<small>more</small></button>` : ''}</div></div>`;
  }
  function openPreview(s, cams, m) {
    closePreview();
    const html = previewHtml(s, cams);
    m.getElement().firstChild.classList.add('on');
    if (PHONE()) {
      sheet.innerHTML = html; sheet.hidden = false; document.body.classList.add('sheet-open');
      window.scrollTo(0, mapc.getBoundingClientRect().top + scrollY - 72); // keep the whole map visible above the sheet
      PREV = { m, sheet: true };
    } else {
      const pop = L.popup({ closeButton: false, closeOnClick: false, autoPan: true, autoPanPaddingTopLeft: [72, 72], autoPanPaddingBottomRight: [24, 60], maxWidth: 440, minWidth: 0,
        className: 'rc-pop', offset: [0, -20] }).setLatLng(m.getLatLng()).setContent(html).openOn(map);
      L.DomEvent.disableClickPropagation(pop.getElement()); pop.getElement().addEventListener('click', onPreviewTap);
      PREV = { m, pop };
    }
  }
  function closePreview() {
    if (!PREV) return;
    const el = PREV.m.getElement(); if (el) el.firstChild.classList.remove('on');
    if (PREV.pop) map.closePopup(PREV.pop); else { sheet.hidden = true; sheet.innerHTML = ''; document.body.classList.remove('sheet-open'); }
    PREV = null;
  }
  function onPreviewTap(e) {
    const b = e.target.closest('[data-pv]'); if (!b) return;
    if (b.dataset.pv === 'x') { closePreview(); return; }
    const sid = b.dataset.sec, cid = b.dataset.cam; closePreview(); openViewer(sid, cid);
  }
  sheet.addEventListener('click', onPreviewTap);

  const fitAll = () => map.fitBounds(allBounds, { padding: innerWidth <= 600 ? [24, 24] : [56, 56], animate: false });
  fitAll(); setTimeout(declutter, 0);
  const whole = document.getElementById('whole');
  whole.addEventListener('click', () => { closePreview(); select(null, 'map'); });

  // ── linking: one selection, tap toggles, list ↔ map ──
  function select(id, from) {
    closePreview();
    SEL = (id && SEL === id) ? null : id;
    list.classList.toggle('has-sel', !!SEL);
    list.querySelectorAll('.seg').forEach(r => {
      const on = r.dataset.sec === SEL; r.classList.toggle('sel', on);
      const b = r.querySelector('.seg-h'); if (b) b.setAttribute('aria-expanded', on);
    });
    secs.forEach(s => {
      const Ly = layers[s.id], on = s.id === SEL, dim = SEL && !on;
      Ly.halo.setStyle({ opacity: on ? .95 : 0 });
      Ly.line.setStyle({ opacity: dim ? .35 : 1 }); Ly.casing.setStyle({ opacity: dim ? .35 : .9 });
      Ly.markers.forEach(m => m.getElement() && m.getElement().firstChild.classList.toggle('sel-dim', !!dim));
      if (on) { Ly.halo.bringToFront(); Ly.casing.bringToFront(); Ly.line.bringToFront(); Ly.hit.bringToFront(); }
    });
    whole.hidden = !SEL;
    if (!SEL) fitAll();
    else if (SEL === 'border') map.setView(BORDER.at, 13, { animate: false });
    else map.fitBounds(layers[SEL].line.getBounds(), { padding: innerWidth <= 600 ? [30, 30] : [70, 70], maxZoom: 12, animate: false });
    if (SEL && from === 'map') {
      const r = document.getElementById('row-' + SEL);
      if (innerWidth <= 900) r.scrollIntoView({ block: 'start' }); else r.scrollIntoView({ block: 'nearest' });
    } else if (SEL && from === 'list') {
      const r = document.getElementById('row-' + SEL); r.scrollIntoView({ block: 'nearest' });
    }
    drawCams(); setTimeout(declutter, 0);
    const u = new URL(location.href); SEL ? u.searchParams.set('sel', SEL) : u.searchParams.delete('sel'); history.replaceState(null, '', u);
  }
  list.addEventListener('click', e => {
    const th = e.target.closest('.thumb'); if (th) { openViewer(th.dataset.sec, th.dataset.cam); return; }
    if (e.target.closest('[data-showmap]')) { mapc.scrollIntoView({ block: 'start' }); return; }
    const h = e.target.closest('.seg-h'); if (h) select(h.dataset.sec, 'list');
  });

  // ── camera viewer ──
  const vw = document.getElementById('viewer');
  let vSec = null, vIdx = 0;
  function openViewer(sid, cid) {
    vSec = secs.find(s => s.id === sid); vIdx = Math.max(0, vSec.cams.findIndex(c => c.id === String(cid)));
    drawViewer(); vw.hidden = false;
  }
  function drawViewer() {
    const c = vSec.cams[vIdx], n = vSec.cams.length;
    vw.innerHTML = `<div class="vw-head"><div class="tt">${esc(c.name)}<small>${esc(vSec.road)} · ${esc(vSec.from)} → ${esc(vSec.to)}</small></div>
        <button class="vw-btn" data-v="x" aria-label="Close">${G.x}</button></div>
      <div class="vw-body"><button class="vw-btn" data-v="p" aria-label="Previous camera">${G.l}</button>
        ${frame(c, 'big')}
        <button class="vw-btn" data-v="n" aria-label="Next camera">${G.r}</button></div>
      <div class="vw-foot">${CS[c.id] && CS[c.id].none ? '<span class="age">No picture right now</span>' : `<span class="age${camOld(c) ? ' old' : ''}">${G.unknown}${ageTxt(c)}</span>`}<span class="pos">${vIdx + 1} of ${n} on this section</span>
        <span class="nav"><button class="vw-btn" data-v="p" aria-label="Previous camera">${G.l}</button><button class="vw-btn" data-v="n" aria-label="Next camera">${G.r}</button></span></div>`;
  }
  vw.addEventListener('click', e => {
    const b = e.target.closest('[data-v]'); if (!b) return;
    const n = vSec.cams.length;
    if (b.dataset.v === 'x') { vw.hidden = true; return; }
    vIdx = (vIdx + (b.dataset.v === 'n' ? 1 : n - 1)) % n; drawViewer();
  });

  // ── trip / direction (reload with params in the mockup) ──
  app.querySelectorAll('[data-trip],[data-dir]').forEach(b => b.addEventListener('click', () => {
    const u = new URL(location.href);
    if (b.dataset.trip) { u.searchParams.set('trip', b.dataset.trip); u.searchParams.delete('hub'); u.searchParams.delete('sel'); }
    if (b.dataset.dir) u.searchParams.set('dir', b.dataset.dir);
    location.href = u.toString();
  }));

  // ── mockup control panel ──
  const opt = (k, vals) => `<label>${k}<select data-k="${k}">${vals.map(v => `<option${(k === 'hub' ? P.hub : P[k]) === v ? ' selected' : ''}>${v}</option>`).join('')}</select></label>`;
  document.getElementById('mockctl').innerHTML = `<details><summary>Mockup controls</summary>
    ${opt('trip', ['sumas', 'pullman'])}${opt('state', ['open', 'caution', 'closed', 'stale'])}${opt('dir', ['fwd', 'rev'])}
    ${opt('hub', ['sp', 'mi'])}${opt('theme', ['day', 'night'])}
    <label>one trip only<input type="checkbox" data-k="one"${P.one ? ' checked' : ''}></label></details>`;
  document.getElementById('mockctl').addEventListener('change', e => {
    const k = e.target.dataset.k, u = new URL(location.href);
    u.searchParams.set(k, e.target.type === 'checkbox' ? (e.target.checked ? '1' : '0') : e.target.value);
    location.href = u.toString();
  });

  if (SEL) { const s = SEL; SEL = null; select(s, 'map'); }
  if (Q.get('cam')) { const s = secs.find(x => x.cams.some(c => c.id === Q.get('cam'))); if (s) openViewer(s.id, Q.get('cam')); }
  if (Q.get('prev')) { const id = Q.get('prev'); const m = camLayer.getLayers().find(l => l._camIds.includes(id));
    if (m) m.fire('click'); }
  window.__mockReady = true;
})();
