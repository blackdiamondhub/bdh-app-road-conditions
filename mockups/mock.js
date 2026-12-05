/* Road Conditions mockup renderer. Design material, not product code. */
(function () {
  const P = Object.fromEntries(new URLSearchParams(location.search));
  const M = window.MOCK, CH = window.CHARGERS;
  const hubKey = P.hub || 'sp', hub = M.hubs[hubKey];
  const tripKey = P.trip || 'sumas', trip = M.trips[tripKey];
  const multi = (P.trips || (hubKey === 'mi' ? '2' : '1')) === '2';
  const state = P.state || 'caution';
  const dir = P.dir || (tripKey === 'sumas' ? (hubKey === 'mi' ? 'rev' : 'fwd') : 'fwd');
  const nocode = P.nocode === '1' && trip.needsCode;
  const imperial = hub.units === 'imperial';
  if (P.theme === 'night') document.body.classList.add('theme-night');
  document.getElementById('hbClock').textContent = hub.clock;

  // ---- formatting ----
  const T = m => { m = ((m + hub.offset) % 1440 + 1440) % 1440; const h = Math.floor(m / 60), mm = m % 60;
    return `${h % 12 || 12}:${String(mm).padStart(2, '0')} ${h < 12 ? 'AM' : 'PM'}`; };
  const deg = c => c == null ? '–' : (imperial ? Math.round(c * 9 / 5 + 32) + '°F' : Math.round(c) + '°C').replace('-', '−');
  const dist = km => imperial ? `${Math.max(1, Math.round(km * 0.621))} mi` : `${Math.round(km)} km`;
  const off = km => km < 0.25 ? 'On the route' : imperial ? `${(km * 0.621).toFixed(1)} mi off route` : `${km.toFixed(1)} km off route`;
  const elev = m => imperial ? `${Math.round(m * 3.281).toLocaleString('en-US')} ft` : `${m.toLocaleString('en-US')} m`;
  const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  // "@900" in text -> a time in the hub zone.
  const fill = s => s.replace(/@(\d+)/g, (_, m) => T(+m));

  // ---- icons (inline SVG; the runtime's Font Awesome beta3 lacks several names) ----
  const I = {
    open: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10" fill="none" stroke="currentColor" stroke-width="2.4"/><path d="m7.5 12.5 3 3 6-6.5" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    caution: '<svg viewBox="0 0 24 24"><path d="M12 3 2.5 20h19z" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linejoin="round"/><path d="M12 10v4.5M12 17.3v.2" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"/></svg>',
    closed: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10" fill="none" stroke="currentColor" stroke-width="2.4"/><path d="M6.5 12h11" stroke="currentColor" stroke-width="3" stroke-linecap="round"/></svg>',
    unknown: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10" fill="none" stroke="currentColor" stroke-width="2.4"/><path d="M9.3 9.3a2.8 2.8 0 1 1 3.8 2.6c-.8.3-1.1.9-1.1 1.6v.6M12 17.3v.2" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/></svg>',
    nodata: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10" fill="none" stroke="currentColor" stroke-width="2.4" stroke-dasharray="3 3"/></svg>',
    info: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10" fill="none" stroke="currentColor" stroke-width="2.2"/><path d="M12 11v6M12 7.5v.2" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"/></svg>',
    clock: '<svg viewBox="0 0 24 24" role="img" aria-label="Not updated recently"><circle cx="12" cy="12" r="9.5" fill="none" stroke="currentColor" stroke-width="2.4"/><path d="M12 7v5.5l3.5 2" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/></svg>',
    bolt: '<svg viewBox="0 0 24 24"><path d="M13 2 4.5 13.5H11L10 22l9-12h-6.5z" fill="currentColor"/></svg>',
    mtn: '<svg viewBox="0 0 24 24"><path d="m2 20 7-12 4 6 3-4 6 10z" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linejoin="round"/></svg>',
    flag: '<svg viewBox="0 0 24 24"><path d="M5 21V4M5 4h12l-2.5 4L17 12H5" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/></svg>',
    zoom: '<svg viewBox="0 0 24 24"><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/></svg>',
    x: '<svg viewBox="0 0 24 24"><path d="m6 6 12 12M18 6 6 18" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"/></svg>',
    prev: '<svg viewBox="0 0 24 24"><path d="m15 5-7 7 7 7" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    next: '<svg viewBox="0 0 24 24"><path d="m9 5 7 7-7 7" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    arrow: '<svg viewBox="0 0 24 24"><path d="M4 12h15m-6-6 6 6-6 6" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  };
  const WORD = { open: 'Open', caution: 'Caution', closed: 'Closed', nodata: 'No data' };

  // ---- banner text ----
  const B = {
    sumas: {
      fwd: { clear: ['open', 'Open', 'No closures or warnings from Sun Peaks to the US border.'],
             caution: ['caution', 'Caution', 'Slippery sections on the Coquihalla, Kamloops to Hope. Flurries possible at the summit.'],
             closed: ['closed', 'Closed', 'Coquihalla closed both ways near the summit: vehicle incident. Next update @900.'],
             stale: ['unknown', 'Not updating', 'Road reports haven’t updated since @700. Check DriveBC.ca before you leave.'] },
      rev: { clear: ['open', 'Open', 'No closures or warnings from the US border to Sun Peaks.'],
             caution: ['caution', 'Caution', 'Slippery sections on the Coquihalla, Hope to Kamloops. Flurries possible at the summit.'],
             closed: ['closed', 'Closed', 'Coquihalla closed both ways near the summit: vehicle incident. Next update @900.'],
             stale: ['unknown', 'Not updating', 'Road reports haven’t updated since @700. Check DriveBC.ca before you leave.'] },
    },
    pullman: {
      fwd: { clear: ['open', 'Open', 'No closures or warnings from Mercer Island to Pullman. No restrictions on Snoqualmie Pass.'],
             caution: ['caution', 'Caution', 'Snoqualmie Pass eastbound: traction tires advised.'],
             closed: ['closed', 'Closed', 'I-90 eastbound closed at Snoqualmie Pass: spin-outs. Next update @870.'],
             stale: ['unknown', 'Not updating', 'Washington road reports haven’t updated since @620. Check wsdot.com before you leave.'] },
      rev: { clear: ['open', 'Open', 'No closures or warnings from Pullman to Mercer Island. No restrictions on Snoqualmie Pass.'],
             caution: ['open', 'Open', 'No closures or warnings westbound. Eastbound over Snoqualmie Pass: traction tires advised.'],
             closed: ['caution', 'Caution', 'Snoqualmie Pass westbound: chains required, except all-wheel drive.'],
             stale: ['unknown', 'Not updating', 'Washington road reports haven’t updated since @620. Check wsdot.com before you leave.'] },
    },
  };
  const asof = state === 'stale' ? (tripKey === 'sumas' ? 700 : 620) : (tripKey === 'sumas' ? 788 : 786);

  // ---- segments in travel order ----
  const data = trip.segs;
  const chargersFor = i => {
    // Sites flagged atEnd sit in the town where data-order section i ends. Going the other way,
    // they belong to section i+1, which now ends in that town.
    const own = (CH[data[i].id] || []).filter(c => !(dir === 'rev' && c[5] && i + 1 < data.length));
    const moved = dir === 'rev' && i > 0 ? (CH[data[i - 1].id] || []).filter(c => c[5]) : [];
    return (dir === 'rev' ? [...moved, ...own].reverse() : [...own, ...moved]).filter(c => c[3] !== 'PLAN');
  };
  let segs = data.map((s, i) => ({ ...s, chargers: chargersFor(i) }));
  if (dir === 'rev') segs = segs.reverse().map(s => ({ ...s, from: s.to, to: s.from }));
  segs.forEach(s => {
    const list = [...((s.ev || {}).all || []), ...((s.ev || {})[state] || [])].map(e => {
      const mine = !e[2] || e[2] === dir;
      return { kind: mine ? e[0] : 'other', text: e[1] };
    });
    s.events = nocode ? [] : list.sort((a, b) => rank(b.kind) - rank(a.kind));
    s.status = nocode ? 'nodata' : s.events.some(e => e.kind === 'closed') ? 'closed' : s.events.some(e => e.kind === 'caution') ? 'caution' : 'open';
  });
  function rank(k) { return { closed: 4, caution: 3, info: 2, other: 1 }[k] || 0; }
  const allCams = [];
  segs.forEach(s => (nocode ? [] : s.cams).forEach(c => allCams.push({ seg: s, id: c[0], name: c[1], dir: c[2], elev: c[3] })));
  const camTime = () => state === 'stale' ? (tripKey === 'sumas' ? 700 : 620) : (tripKey === 'sumas' ? 787 : 788);
  const camStale = id => state === 'stale' || (state !== 'stale' && id === 798 && state === 'caution');

  // ---- render ----
  const app = document.getElementById('app');
  const toLbl = dir === 'fwd' ? trip.b : trip.a;
  const fromLbl = dir === 'fwd' ? trip.a : trip.b;

  let h = '<div class="rc-bar">';
  if (multi) {
    h += '<div class="trips"><span class="lbl-sm">Trip</span><div class="seg-ctl" role="group" aria-label="Trip">';
    for (const [k, t] of Object.entries(M.trips)) h += `<button type="button" aria-pressed="${k === tripKey}">${esc(t.name)}</button>`;
    h += '</div></div>';
  } else {
    const total = data.reduce((a, s) => a + s.km, 0);
    h += `<div class="rc-trip-name">${esc(trip.name)}<small>${dist(total)} · ${data.length} sections</small></div>`;
  }
  h += `<div class="dir"><div class="seg-ctl" role="group" aria-label="Direction">
    <button type="button" aria-pressed="${dir === 'fwd'}">${I.arrow}To ${esc(trip.b)}</button>
    <button type="button" aria-pressed="${dir === 'rev'}">${I.arrow}To ${esc(trip.a)}</button></div></div></div>`;

  // Banner
  let bn = nocode ? ['unknown', 'No road data', 'Road reports, cameras and pass conditions for Washington aren’t set up on this hub.']
                  : B[tripKey][dir][state];
  h += `<section class="rc-banner ${bn[0]}" aria-live="polite"><div class="ic">${I[bn[0]]}</div>
    <div><div class="w">${bn[1]}</div><div class="r">${esc(fill(bn[2]))}</div>
    ${nocode ? '<div class="admin">An admin can add a WSDOT access code in Settings → Apps → Road Conditions.</div>' : ''}</div>
    <div class="asof">${nocode ? '' : (state === 'stale' ? 'Last report' : 'As of') + ` <b>${T(asof)}</b>`}</div></section>`;

  // Route
  h += '<div class="rc-main"><div class="rc-route" aria-label="Route sections in driving order">';
  const lc = s => s.charAt(0).toLowerCase() + s.slice(1);
  const stopRow = () => {
    const b = trip.border, w = b[dir][state];
    return `<div class="stop">${I.flag}<span><b>${dir === 'fwd' ? 'US border' : 'Canada border'}</b> · ${esc(b.name)}</span>
      ${w.stale ? `<span style="margin-left:auto;display:inline-flex;gap:6px;align-items:center;color:#e8eef5"><span style="width:20px;height:20px">${I.clock}</span>Not updating · last report ${T(w.t)}</span>`
        : `<span style="margin-left:auto">${w.wait ? w.wait + ' min' : 'No wait'} ${esc(lc(b[dir].into))}</span>`}</div>`;
  };
  if (trip.border && dir === 'rev') h += stopRow();
  for (const s of segs) {
    const expanded = P.open === s.id;
    h += `<article class="seg ${s.status}${expanded ? ' expanded' : ''}"><div class="rail"></div><div class="what">
      <div class="t"><span class="chip ${s.status}">${I[s.status]}${WORD[s.status]}</span><b>${esc(s.road)}</b>
      <span>${esc(s.from)} → ${esc(s.to)}</span><span class="km">${dist(s.km)}</span></div>`;
    if (s.status === 'nodata') {
      h += `<div class="ev none">${I.nodata}<span>No data for this section</span></div>`;
    } else if (!s.events.length) {
      h += `<div class="ev none">${I.open}<span>No closures, warnings or roadwork</span></div>`;
    } else {
      const shown = expanded ? s.events : s.events.slice(0, 1);
      for (const e of shown) h += `<div class="ev ${e.kind === 'other' ? 'info' : e.kind}">${I[e.kind === 'other' ? 'info' : e.kind]}<span>${e.kind === 'other' ? '<span class="other">Other direction:</span> ' : ''}${esc(fill(e.text))}</span></div>`;
      if (!expanded && s.events.length > 1) h += `<div class="more">+${s.events.length - 1} more</div>`;
    }
    h += '</div><div class="facts">';
    if (s.status !== 'nodata') {
      if (s.station) {
        const st = s.station;
        h += `<div class="st">${state === 'stale' ? `<span style="display:inline-block;width:16px;height:16px;vertical-align:-2px;color:#e8eef5">${I.clock}</span> ` : ''}<b>${deg(st.air)}</b> air · <b>${deg(st.road)}</b> road<small>${esc(st.name)} station · ${esc(st.surface)}</small></div>`;
      } else if (s.surface) {
        h += `<div class="st"><b>${esc(s.surface)}</b><small>WSDOT road report</small></div>`;
      } else if (s.pass && trip.pass.wsdot) {
        const pp = trip.pass[state];
        h += `<div class="st"><b>${deg(pp.air)}</b> at the pass<small>${esc(pp.surface)}</small></div>`;
      } else {
        h += '<div class="st"><small>No weather station</small></div>';
      }
    }
    const open = s.chargers.filter(c => c[3] === 'OPEN' && !(c[6] || []).includes(state));
    const tc = s.chargers.filter(c => (c[6] || []).includes(state));
    if (open.length || tc.length) {
      const kw = Math.max(...open.map(c => c[2]), 0);
      h += `<div class="chg-sum">${I.bolt}<span>${open.length} Supercharger${open.length === 1 ? '' : 's'}${kw ? ` · up to ${kw} kW` : ''}${tc.length ? ` · <span class="x">${tc.length} closed</span>` : ''}</span></div>`;
    } else {
      h += `<div class="chg-sum">${I.bolt}<span>No Superchargers</span></div>`;
    }
    h += '</div>';
    // cameras
    const cams = s.status === 'nodata' ? [] : s.cams;
    if (s.status === 'nodata') h += `<div class="nocam">${trip.providers} not set up</div>`;
    else if (!cams.length) h += '<div class="nocam">No cameras on this section</div>';
    else {
      const phone = matchMedia('(max-width: 600px)').matches;
      const vis = phone || cams.length <= 2 ? cams : cams.slice(0, 2);
      h += '<div class="thumbs">';
      for (const c of vis) h += `<button type="button" class="thumb" aria-label="Enlarge ${esc(c[1])} camera"><img src="cams/${c[0]}.jpg" alt="">
        ${camStale(c[0]) ? `<span class="stale">${I.clock}${T(state === 'stale' ? camTime() : 712)}</span>` : ''}<span class="n">${esc(c[1])}</span></button>`;
      if (vis.length < cams.length) h += `<button type="button" class="thumbs-more" aria-label="${cams.length - vis.length} more cameras">+${cams.length - vis.length}</button>`;
      h += '</div>';
    }
    // expanded: chargers + sources
    h += '<div class="exp"><div class="chg"><h4>' + I.bolt + 'Tesla Superchargers on this section</h4>';
    if (!s.chargers.length) h += '<div class="chg-none">None within 3 km of the route.</div>';
    for (const c of s.chargers) {
      const isTc = (c[6] || []).includes(state);
      const st = c[3] === 'CONSTRUCTION' ? ['soon', I.info, 'Being built'] : isTc ? ['tc', I.caution, 'Temporarily closed'] : ['ok', I.open, 'Open'];
      h += `<div class="chg-row"><span class="nm">${esc(c[0])}</span><span class="spec">${c[1]} stalls · ${c[2]} kW</span>
        <span class="off">${off(c[4])}</span><span class="stt ${st[0]}">${st[1]}${st[2]}</span></div>`;
    }
    h += `<div class="src">Chargers: supercharge.info, checked daily. No live stall information.</div></div></div>`;
    h += '</article>';
  }
  if (trip.border && dir === 'fwd') h += stopRow();
  h += '</div>';

  // Side cards
  h += '<aside class="rc-side">';
  const pass = trip.pass;
  if (nocode) {
    h += `<section class="card"><h2>${I.mtn}Mountain pass</h2><div class="pass-name">${esc(pass.name)}</div>
      <p class="empty">No pass report. Washington conditions need a WSDOT access code; an admin can add it in Settings → Apps → Road Conditions.</p>
      <p class="empty">Check wsdot.com/travel before you cross the pass.</p></section>`;
  } else {
    const ps = pass[state];
    h += `<section class="card"><h2>${I.mtn}Mountain pass<span class="elev">${elev(pass.elev)}</span></h2>
      <div class="pass-name">${esc(pass.name)}</div>
      <button type="button" class="pass-img" aria-label="Enlarge ${esc(pass.name)} camera"><img src="cams/${pass.cam}.jpg" alt=""><span class="zoom">${I.zoom}</span></button>`;
    if (pass.wsdot) {
      const mine = ps.restr[dir], other = ps.restr[dir === 'fwd' ? 'rev' : 'fwd'];
      const dw = dir === 'fwd' ? ['Eastbound', 'Westbound'] : ['Westbound', 'Eastbound'];
      h += `<div class="restr"><div><span class="d">${dw[0]} <em>· your way</em></span><span class="mine lv${mine[0]}">${esc(mine[1])}</span></div>
        <div><span class="d">${dw[1]}</span><span class="lv${other[0]}">${esc(other[1])}</span></div></div>
        <div class="nums"><div class="num"><div class="v">${deg(ps.air)}</div><div class="l">Air</div></div>
        <div class="num"><div class="v txt">${esc(ps.surface)}</div><div class="l">Road</div></div></div>
        <div class="fc"><b>Weather</b>${esc(ps.weather)}</div>
        <div class="upd${ps.stale ? ' stale' : ''}">${ps.stale ? I.clock + 'Not updated since ' : 'WSDOT · '}${T(ps.t)}</div>`;
    } else {
      h += `<div class="nums"><div class="num"><div class="v">${deg(ps.air)}</div><div class="l">Air</div></div>
        <div class="num"><div class="v">${deg(ps.road)}</div><div class="l">Road</div></div>
        <div class="num"><div class="v txt">${esc(ps.surface)}</div><div class="l">Surface</div></div></div>`;
      for (const f of ps.fc) h += `<div class="fc"><b>${esc(f[0])}</b>${esc(f[1])}</div>`;
      h += `<div class="upd${ps.stale ? ' stale' : ''}">${ps.stale ? I.clock + 'Not updated since ' : 'Summit station · '}${T(ps.t)}</div>`;
    }
    h += '</section>';
  }
  if (trip.border) {
    const b = trip.border[dir], w = b[state];
    h += `<section class="card"><h2>${I.flag}Border wait</h2>
      ${w.stale ? `<div class="wait stale"><div class="v">${I.clock}Not updating</div></div>
      <div class="last">Last report at ${T(w.t)}: ${w.wait ? w.wait + ' min' : 'no wait'} ${esc(lc(b.into))}</div>`
      : `<div class="wait"><div class="v">${w.wait ? w.wait + '<small>min</small>' : 'No wait'}</div><div class="into">${esc(b.into)}</div></div>`}
      <div class="bc-sub">${esc(trip.border.name)} · ${esc(w.lanes)}</div>
      <div class="upd">${b.src}${w.stale ? '' : ' · ' + T(w.t)}</div></section>`;
  }
  h += '</aside></div>';
  const srcs = trip.providers === 'DriveBC'
    ? 'Roads, cameras and weather: DriveBC (Open Government Licence – British Columbia) · Border waits: CBP, CBSA'
    : 'Roads, cameras and passes: WSDOT';
  h += `<footer class="foot"><span>${srcs} · Superchargers: supercharge.info</span><span>Times are ${hub.zone}.</span></footer>`;
  app.insertAdjacentHTML('beforeend', h);

  // ---- camera viewer ----
  if (P.cam) {
    const i = Math.max(0, allCams.findIndex(c => String(c.id) === P.cam));
    const c = allCams[i], inSeg = allCams.filter(x => x.seg === c.seg), k = inSeg.indexOf(c);
    const pv = allCams[i - 1], nx = allCams[i + 1];
    const look = { N: 'north', S: 'south', E: 'east', W: 'west', NE: 'northeast', NW: 'northwest', SE: 'southeast', SW: 'southwest' }[c.dir];
    const stale = camStale(c.id);
    const v = document.getElementById('viewer');
    v.innerHTML = `<div class="vw-head"><div class="tt">${esc(c.name)}<small>${esc(c.seg.road)} · ${esc(c.seg.from)} → ${esc(c.seg.to)} · looking ${look} · ${elev(c.elev)}</small></div>
        <button type="button" class="vw-close" aria-label="Close">${I.x}</button></div>
      <div class="vw-body">
        <div class="vw-nav">${pv ? `<span class="b">${I.prev}</span>${esc(pv.name)}` : ''}</div>
        <div class="vw-imgwrap"><img class="vw-img" src="cams/${c.id}.jpg" alt="${esc(c.name)} camera"></div>
        <div class="vw-nav">${nx ? `<span class="b">${I.next}</span>${esc(nx.name)}` : ''}</div></div>
      <div class="vw-pnav"><span>${I.prev}${pv ? esc(pv.name) : ''}</span><span>${nx ? esc(nx.name) : ''}${I.next}</span></div>
      <div class="vw-foot">${stale ? `<span class="stale">${I.clock}Not updating · image from ${T(state === 'stale' ? camTime() : 712)}</span>` : `<span>Image ${T(camTime())}</span>`}
        <span>${trip.providers}</span><span class="pos">Camera ${k + 1} of ${inSeg.length} on this section</span></div>`;
    v.hidden = false;
  }
})();
