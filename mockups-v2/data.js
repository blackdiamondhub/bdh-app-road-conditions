// Road Conditions 0.2 mockup data. Design material, not product code.
// Route geometry (routes.js) is real: OSRM car routes between the section boundary towns, fetched
// 2026-12-06 and simplified. DriveBC camera positions and images are real (fetched 2026-12-05/06).
// WSDOT camera positions are approximate. Events, pass reports, waits and section times are plausible
// fakes, chosen to show each state. Section minutes are realistic free-flow times; the raw OSRM demo
// profile ran 10-25% slower than real driving on these roads (see the spec on issue #5).
window.MOCK = {
  hubs: {
    sp: { name: 'Black Diamond Lodge', units: 'metric', zone: 'UTC-7', offset: 0, clock: '1:42 PM' },
    mi: { name: 'Slivinski Hub', units: 'imperial', zone: 'PST', offset: -60, clock: '12:42 PM' },
  },
  // asOf / stale times are minutes after midnight, Sun Peaks time (UTC-7). The page shifts them per hub.
  trips: {
    sumas: {
      name: ['Sun Peaks', 'Sumas border'], dirs: ['To US border', 'To Sun Peaks'],
      attribution: 'Roads, cameras and weather: DriveBC (Open Government Licence – British Columbia) · Border waits: CBP, CBSA · Routes: OSRM, © OpenStreetMap contributors · Place names: GeoNames (CC BY 4.0)',
      asOf: 13*60+40,
      border: { name: 'Sumas / Abbotsford-Huntingdon', at: [49.00433, -122.26511], src: ['CBP', 'CBSA'],
                wait: { fwd: 10, rev: 5 }, into: { fwd: 'into the US', rev: 'into Canada' } },
      pass: { sec: 's4', name: 'Coquihalla Summit', elev: 1230, at: [49.5948, -121.0819], cam: 686 },
      secs: [
        { id: 's1', road: 'Sun Peaks Rd', min: 35 },
        { id: 's2', road: 'Hwy 5', min: 20 },
        { id: 's3', road: 'Hwy 5 Coquihalla', min: 55, station: { name: 'Desmond Hill', air: -4, road: -3, surface: 'Moist' } },
        { id: 's4', road: 'Hwy 5 Coquihalla', min: 70 },
        { id: 's5', road: 'Hwy 1', min: 55 },
        { id: 's6', road: 'Hwy 11', min: 10 },
      ],
      cams: [ // [id, name, lat, lon]
        [608, 'Halston Ave', 50.70963, -120.32977], [1058, 'Hwy 97D junction', 50.48663, -120.54211],
        [1144, 'Comstock', 50.01972, -120.82043], [657, 'Mine Creek', 49.68641, -121.01376],
        [798, 'Coquihalla Lakes', 49.61476, -121.04725], [686, 'Coquihalla Summit', 49.59477, -121.0819],
        [380, 'Zopkios', 49.59562, -121.11606], [734, 'Great Bear Snowshed', 49.59637, -121.15983],
        [675, 'Box Canyon', 49.57559, -121.17985], [667, 'Portia', 49.50842, -121.19894],
        [231, 'Hunter Creek', 49.35437, -121.57997], [899, 'Herrling Island', 49.25367, -121.68136],
        [559, 'Evans Rd', 49.14356, -121.97779], [1096, 'Vedder Canal', 49.11829, -122.10247],
        [204, 'McCallum Rd', 49.03425, -122.29311], [846, 'Clayburn Rd', 49.08195, -122.28535],
        [260, 'Farmer Rd', 49.00948, -122.26524],
      ],
      states: {
        open: {
          s4: { pass: { air: 1, road: 2, surface: 'Wet', fc: [['Today', 'Mainly cloudy. Fog patches lifting near noon.'], ['Tonight', 'Mainly cloudy. Wind up to 15 km/h.']] } },
          s5: { ev: [['info', 'Tonight 8:00 PM – 5:00 AM: line painting near Sumas Way', null, [49.0622, -122.2457]]] },
        },
        caution: {
          s4: { status: 'caution',
                ev: [['caution', 'Slippery sections for 24 km, starting at Coquihalla Lakes', null, [49.6150, -121.0480]],
                     ['caution', 'Single-lane alternating traffic near Box Canyon. Expect delays up to 15 minutes', 15, [49.5756, -121.1800]]],
                pass: { air: -3, road: -2, surface: 'Snow', fc: [['Today', 'Flurries. Snow level near the valley bottom.'], ['Tonight', 'Cloudy. Fog patches developing.']] } },
          s5: { ev: [['info', 'Tonight 8:00 PM – 5:00 AM: line painting near Sumas Way', null, [49.0622, -122.2457]]] },
        },
        closed: {
          s3: { status: 'caution', ev: [['caution', 'Slippery sections for 21 km, starting 26 km before Merritt', null, [50.3300, -120.7200]]] },
          s4: { status: 'closed',
                ev: [['closed', 'Closed both ways between Coquihalla Lakes and Zopkios: vehicle incident. Next update 3:00 PM', null, [49.6050, -121.0650]],
                     ['caution', 'Slippery sections near Portia', null, [49.5084, -121.1989]]],
                pass: { air: -1, road: 0, surface: 'Snow', fc: [['Today', 'Snow, 5 to 10 cm.'], ['Tonight', 'Flurries ending overnight.']] } },
          s5: { ev: [['info', 'Tonight 8:00 PM – 5:00 AM: line painting near Sumas Way', null, [49.0622, -122.2457]]] },
        },
        stale: { _stale: 12*60+55,
          s4: { pass: { air: 1, road: 2, surface: 'Wet', fc: [['Today', 'Mainly cloudy.']] } },
          s5: { ev: [['info', 'Tonight 8:00 PM – 5:00 AM: line painting near Sumas Way', null, [49.0622, -122.2457]]] },
        },
      },
    },
    pullman: {
      name: ['Mercer Island', 'Pullman'], dirs: ['To Pullman', 'To Mercer Island'],
      attribution: 'Roads, cameras and passes: WSDOT · Routes: OSRM, © OpenStreetMap contributors · Place names: GeoNames (CC BY 4.0)',
      asOf: 13*60+38,
      border: null,
      pass: { sec: 'p2', name: 'Snoqualmie Pass', elev: 921, at: [47.4245, -121.4130], cam: 'wa_090VC05200', wsdot: true },
      secs: [
        { id: 'p1', road: 'I-90', min: 30 },
        { id: 'p2', road: 'I-90', min: 55 },
        { id: 'p3', road: 'I-90', min: 50, station: { name: 'Ryegrass', air: 1 } },
        { id: 'p4', road: 'SR 26', min: 40 },
        { id: 'p5', road: 'SR 26', min: 85, station: { name: 'Washtucna', air: 3 } },
        { id: 'p6', road: 'US 195', min: 20 },
      ],
      cams: [
        ['wa_mi', 'E Mercer Way', 47.5885, -122.2065], ['wa_iss', 'Issaquah', 47.5440, -122.0390],
        ['wa_nb', 'North Bend', 47.4850, -121.7600], ['wa_090VC05130', 'Franklin Falls', 47.4245, -121.4380],
        ['wa_090VC05200', 'Snoqualmie Summit', 47.4240, -121.4130], ['wa_090VC05347', 'East Summit', 47.4130, -121.3900],
        ['wa_hyakhill', 'Hyak Hill', 47.3980, -121.3700], ['wa_cle', 'Cle Elum', 47.1900, -120.9200],
        ['wa_elk', 'Elk Heights', 47.1050, -120.7200], ['wa_ell', 'Ellensburg', 46.9900, -120.5500],
        ['wa_rye', 'Ryegrass Summit', 46.9440, -120.1500], ['wa_van', 'Vantage', 46.9420, -119.9850],
        ['wa_wash', 'Washtucna', 46.7540, -118.3100], ['wa_colfax', 'Colfax', 46.8800, -117.3650],
      ],
      states: {
        open: {
          p1: { ev: [['info', 'Tonight 10:00 PM – 5:00 AM: up to 3 lanes closed, I-405 to 150th Ave SE', null, [47.5790, -122.1700]]] },
          p2: { pass: { air: 2.8, surface: 'Bare and dry', weather: 'Overcast', restr: { fwd: [0, 'No restrictions'], rev: [0, 'No restrictions'] } } },
        },
        caution: {
          p1: { ev: [['info', 'Tonight 10:00 PM – 5:00 AM: up to 3 lanes closed, I-405 to 150th Ave SE', null, [47.5790, -122.1700]]] },
          p2: { status: 'caution',
                ev: [['caution', 'Traction tires advised over Snoqualmie Pass, eastbound', null, null]],
                pass: { air: -0.6, surface: 'Compact snow', weather: 'Light snow', restr: { fwd: [1, 'Traction tires advised'], rev: [0, 'No restrictions'] } } },
        },
        closed: {
          p2: { status: 'closed',
                ev: [['closed', 'Closed eastbound at the summit: spin-outs. Next update 2:30 PM', null, null]],
                pass: { air: -2.2, surface: 'Compact snow and ice', weather: 'Heavy snow', restr: { fwd: [2, 'Closed at the summit'], rev: [1, 'Chains required, except all-wheel drive'] } } },
        },
        stale: { _stale: 12*60+5,
          p2: { pass: { air: 2.8, surface: 'Bare and dry', weather: 'Overcast', restr: { fwd: [0, 'No restrictions'], rev: [0, 'No restrictions'] } } },
        },
      },
    },
  },
};

// Camera facing (from the feeds: DriveBC orientation, WSDOT direction) and image state for the preview mockup.
// age = minutes since the image was taken; none = the image fails to load ("Image unavailable").
MOCK.camDir = { 608: 'S', 1058: 'S', 1144: 'S', 798: 'S', 686: 'S', 380: 'S', 734: 'S', 675: 'S', 667: 'S',
  899: 'W', 559: 'W', 1096: 'W', 204: 'W', 846: 'S', 260: 'S',
  wa_mi: 'E', wa_iss: 'E', wa_nb: 'E', wa_090VC05130: 'E', wa_090VC05200: 'W', wa_090VC05347: 'E', wa_hyakhill: 'W',
  wa_cle: 'E', wa_elk: 'E', wa_ell: 'W', wa_rye: 'E', wa_van: 'W', wa_wash: 'S', wa_colfax: 'N' };
MOCK.trips.sumas.camState = { 734: { none: true }, 675: { none: true }, 380: { age: 38 } };
MOCK.trips.pullman.camState = { wa_090VC05347: { none: true }, wa_hyakhill: { age: 24 } };