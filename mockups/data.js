// Mockup sample data. DriveBC/Open511/CBP/CBSA values are real, fetched 2026-12-05 ~1:05 PM Sun Peaks time
// (12:05 PM PST). Clear and closed states, the WSDOT pass report and the Pullman-trip events are invented.
// Times are minutes after midnight in Sun Peaks time (UTC-7); the page converts to the hub zone.
// Superchargers: real sites from supercharge.info (allSites, fetched 2026-12-05). Distances off route are
// estimates. Sites marked tempClosedIn are INVENTED closures to show the state (none are closed today).
// Status: OPEN | CLOSED_TEMP | CONSTRUCTION (PLAN sites are not shown).
window.CHARGERS = {
  // [name, stalls, kW, status, km off route, atEnd, invented temp-closure states]
  // atEnd: the site sits in the town where this section ends (data order = southbound / eastbound).
  // In the reverse direction the page moves it to the next section, the one that now ends there.
  s1: [],
  s2: [['Kamloops · Powwow Trail', 8, 250, 'OPEN', 0.8, true], ['Kamloops · Trans-Canada Hwy', 6, 150, 'OPEN', 0.3, true],
       ['Kamloops · Notre Dame Dr', 12, 250, 'OPEN', 1.4, true]],
  s3: [['Merritt · Crawford Ave', 16, 325, 'OPEN', 0.5, true], ['Merritt · Airport Rd', 8, 250, 'OPEN', 0.6, true],
       ['Merritt · De Wolf Way', 8, 250, 'OPEN', 1.1, true, ['caution', 'closed', 'stale']],
       ['Merritt · Hwy 5A/97C', 32, 500, 'CONSTRUCTION', 2.0, true]],
  s4: [['Hope · Klassen Rd', 24, 250, 'OPEN', 0.6, true], ['Hope · Old Hope Princeton Way', 16, 325, 'OPEN', 1.1, true],
       ['Hope · Fraser Ave', 10, 150, 'OPEN', 1.8, true]],
  s5: [['Chilliwack · Luckakuck Way', 12, 250, 'OPEN', 0.5], ['Abbotsford · Whatcom Rd', 20, 250, 'OPEN', 0.4]],
  s6: [['Abbotsford · Delair Rd', 12, 325, 'OPEN', 0.6]],
  p1: [['Issaquah · NW Gilman Blvd', 16, 325, 'OPEN', 0.4], ['North Bend · S Fork Ave SW', 24, 325, 'OPEN', 0.3, true],
       ['North Bend · SE North Bend Way', 8, 250, 'OPEN', 0.6, true]],
  p2: [['Cle Elum · WA-970', 12, 150, 'OPEN', 0.4, true], ['Cle Elum · W Davis St', 8, 250, 'OPEN', 0.8, true, ['caution', 'closed', 'stale']]],
  p3: [['Ellensburg · Canyon Rd', 12, 250, 'OPEN', 0.2], ['Ellensburg · S Water St', 16, 325, 'OPEN', 1.6],
       ['Ellensburg · Canyon Rd (older site)', 5, 120, 'OPEN', 0.3]],
  p4: [], p5: [], p6: [],
};// Which charger order the page uses: sites at a section boundary belong to the section that ENDS there
// in the travel direction (so southbound, Merritt is listed before the Coquihalla, not after).

window.MOCK = {
  hubs: {
    sp: { name: 'Black Diamond Lodge', units: 'metric', offset: 0, zone: 'UTC-7', clock: '1:08 PM' },
    mi: { name: 'Slivinski Hub', units: 'imperial', offset: -60, zone: 'PST (UTC-8)', clock: '12:08 PM' },
  },
  trips: {
    sumas: {
      name: 'Sun Peaks – Sumas border', a: 'Sun Peaks', b: 'US border', aFull: 'Sun Peaks', bFull: 'Sumas border crossing',
      providers: 'DriveBC',
      border: {
        name: 'Sumas – Abbotsford-Huntingdon', at: 'end',
        fwd: { into: 'Into the US', src: 'CBP',
               clear:   { wait: 5, lanes: '2 lanes open · NEXUS 0 min', t: 13*60, stale: false },
               caution: { wait: 0, lanes: '1 lane open · NEXUS lanes closed', t: 9*60, stale: true },
               closed:  { wait: 0, lanes: '1 lane open · NEXUS lanes closed', t: 9*60, stale: true },
               stale:   { wait: 0, lanes: '1 lane open · NEXUS lanes closed', t: 9*60, stale: true } },
        rev: { into: 'Into Canada', src: 'CBSA',
               clear:   { wait: 5, lanes: 'Cars and travellers', t: 12*60+40, stale: false },
               caution: { wait: 5, lanes: 'Cars and travellers', t: 12*60+40, stale: false },
               closed:  { wait: 5, lanes: 'Cars and travellers', t: 12*60+40, stale: false },
               stale:   { wait: 5, lanes: 'Cars and travellers', t: 10*60+40, stale: true } },
      },
      pass: {
        seg: 's4', name: 'Coquihalla Summit', elev: 1230, cam: 686, src: 'DriveBC',
        clear:   { air: 1, road: 2, surface: 'Wet', fc: [['Today', 'Mainly cloudy'], ['Tonight', 'Mainly cloudy, fog patches']], t: 13*60 },
        caution: { air: 1, road: 2, surface: 'Wet', fc: [['Today', 'Mainly cloudy. 30% chance of flurries; snow level near the valley bottom'], ['Tonight', 'Mainly cloudy, fog patches']], t: 13*60 },
        closed:  { air: -1, road: 0, surface: 'Snow', fc: [['Today', 'Snow, 5 to 10 cm'], ['Tonight', 'Flurries ending overnight']], t: 13*60 },
        stale:   { air: 1, road: 2, surface: 'Wet', fc: [['Today', 'Mainly cloudy. 30% chance of flurries']], t: 11*60+40, stale: true },
      },
      segs: [
        { id: 's1', road: 'Sun Peaks Rd', from: 'Sun Peaks', to: 'Heffley Creek', km: 31, cams: [], station: null, ev: {} },
        { id: 's2', road: 'Hwy 5', from: 'Heffley Creek', to: 'Kamloops', km: 25,
          cams: [[608, 'Halston Ave', 'S', 372]], station: null, ev: {} },
        { id: 's3', road: 'Hwy 5 Coquihalla', from: 'Kamloops', to: 'Merritt', km: 87,
          cams: [[1058, 'Hwy 97D junction', 'S', 1330], [1144, 'Comstock', 'S', 990]],
          station: { name: 'Helmer Lake', air: -3, road: -2, surface: 'Dry', snow: 1.0 },
          ev: { caution: [['caution', 'Slippery sections, Helmer Rd to Merritt']],
                closed:  [['caution', 'Slippery sections, Helmer Rd to Merritt']],
                stale:   [['caution', 'Slippery sections, Helmer Rd to Merritt']] } },
        { id: 's4', road: 'Hwy 5 Coquihalla', from: 'Merritt', to: 'Hope', km: 115, pass: true,
          cams: [[657, 'Mine Creek', 'S', 1084], [798, 'Coquihalla Lakes', 'S', 1193], [686, 'Coquihalla Summit', 'S', 1230],
                 [380, 'Zopkios', 'S', 1210], [734, 'Great Bear Snowshed', 'S', 980], [675, 'Box Canyon', 'S', 849], [667, 'Portia', 'S', 635]],
          station: { name: 'Coquihalla Summit', air: 1, road: 2, surface: 'Wet', snow: 0 },
          ev: { caution: [['caution', 'Slippery sections, Coldwater Rd to Portia'], ['caution', 'Flurries possible at the summit this morning']],
                closed:  [['closed', 'Closed both ways, Coquihalla Lakes Rd to Zopkios: vehicle incident. Next update 3:00 PM'],
                          ['caution', 'Slippery sections, Coldwater Rd to Portia']],
                stale:   [['caution', 'Slippery sections, Coldwater Rd to Portia']] } },
        { id: 's5', road: 'Hwy 1', from: 'Hope', to: 'Abbotsford', km: 75,
          cams: [[231, 'Hunter Creek', 'W', 40], [899, 'Herrling Island', 'W', 48], [559, 'Evans Rd', 'W', 15], [1096, 'Vedder Canal Bridge', 'W', 7], [204, 'McCallum Rd', 'W', 59]],
          station: null,
          ev: { clear:   [['info', 'Tonight 8:00 PM – 5:00 AM: line painting near Sumas Way']],
                caution: [['info', 'Tonight 8:00 PM – 5:00 AM: line painting near Sumas Way']],
                closed:  [['info', 'Tonight 8:00 PM – 5:00 AM: line painting near Sumas Way']],
                stale:   [['info', 'Tonight 8:00 PM – 5:00 AM: line painting near Sumas Way']] } },
        { id: 's6', road: 'Hwy 11', from: 'Abbotsford', to: 'Sumas border', km: 9,
          cams: [[846, 'Clayburn Rd', 'S', 6], [260, 'Farmer Rd', 'S', 23], [170, 'Border crossing', 'S', 12]],
          station: null,
          ev: { clear: [['info', 'From Mon 7:00 AM: lane closures, McCallum Rd to Bateman Rd']],
                caution: [['info', 'From Mon 7:00 AM: lane closures, McCallum Rd to Bateman Rd']],
                closed: [['info', 'From Mon 7:00 AM: lane closures, McCallum Rd to Bateman Rd']],
                stale: [['info', 'From Mon 7:00 AM: lane closures, McCallum Rd to Bateman Rd']] } },
      ],
    },
    pullman: {
      // WSDOT data is real for the clear state (fetched 12:15 PM PST): Snoqualmie 37°F, bare and dry, overcast,
      // no restrictions either way. Caution, closed and stale pass reports are invented.
      name: 'Mercer Island – Pullman', a: 'Mercer Island', b: 'Pullman', aFull: 'Mercer Island, WA', bFull: 'Pullman, WA',
      providers: 'WSDOT', border: null, needsCode: true,
      pass: {
        seg: 'p2', name: 'Snoqualmie Pass', elev: 921, cam: 'wa_090VC05200', src: 'WSDOT', wsdot: true,
        clear:   { air: 2.78, surface: 'Bare and dry', weather: 'Overcast', restr: { fwd: [0, 'No restrictions'], rev: [0, 'No restrictions'] }, t: 13*60+6 },
        caution: { air: 0.56, surface: 'Bare and wet', weather: 'Light rain and snow', restr: { fwd: [1, 'Traction tires advised'], rev: [0, 'No restrictions'] }, t: 13*60+6 },
        closed:  { air: -2.2, surface: 'Compact snow and ice', weather: 'Heavy snow', restr: { fwd: [2, 'Closed at the summit: spin-outs'], rev: [1, 'Chains required, except all-wheel drive'] }, t: 13*60+6 },
        stale:   { air: 2.78, surface: 'Bare and dry', weather: 'Overcast', restr: { fwd: [0, 'No restrictions'], rev: [0, 'No restrictions'] }, t: 10*60+20, stale: true },
      },
      segs: [
        { id: 'p1', road: 'I-90', from: 'Mercer Island', to: 'North Bend', km: 47,
          cams: [['wa_mi', 'E Mercer Way', 'E', 30], ['wa_iss', 'Issaquah, Front St', 'E', 30], ['wa_nb', 'North Bend', 'E', 140]],
          station: null,
          ev: { all: [['info', 'Tonight 10:00 PM – 5:00 AM: up to 3 lanes closed, I-405 to 150th Pl SE', 'fwd'],
                      ['info', 'HOV lane closed, Lakemont Blvd to 17th Ave NW, until late 2027', 'fwd']] } },
        { id: 'p2', road: 'I-90', from: 'North Bend', to: 'Cle Elum', km: 82, pass: true,
          cams: [['wa_090VC05130', 'Franklin Falls', 'E', 800], ['wa_090VC05200', 'Snoqualmie Summit', 'E', 921],
                 ['wa_090VC05347', 'East of the summit', 'E', 900], ['wa_hyakhill', 'Hyak Hill', 'E', 870], ['wa_cle', 'Cle Elum', 'E', 580]],
          station: null,
          ev: { caution: [['caution', 'Traction tires advised over Snoqualmie Pass', 'fwd']],
                closed: [['closed', 'Closed at the summit: spin-outs. Next update 2:30 PM', 'fwd'],
                         ['caution', 'Chains required over the pass, except all-wheel drive', 'rev']] } },
        { id: 'p3', road: 'I-90', from: 'Cle Elum', to: 'Vantage', km: 75,
          cams: [['wa_elk', 'Elk Heights', 'E', 760], ['wa_ell', 'Ellensburg', 'E', 470], ['wa_rye', 'Ryegrass Summit', 'E', 740], ['wa_van', 'Vantage', 'E', 300]],
          station: null, ev: {} },
        { id: 'p4', road: 'SR 26', from: 'Vantage', to: 'Othello', km: 72, cams: [], station: null, ev: {} },
        { id: 'p5', road: 'SR 26', from: 'Othello', to: 'Colfax', km: 132, surface: 'Bare and wet',
          cams: [['wa_wash', 'Washtucna', 'E', 330]], station: null, ev: {} },
        { id: 'p6', road: 'US 195', from: 'Colfax', to: 'Pullman', km: 26, surface: 'Bare and dry to bare and wet',
          cams: [['wa_colfax', 'Colfax', 'S', 600]], station: null, ev: {} },
      ],
    },
  },
};
