/* Road Conditions settings: place search, route preview, save/remove and the
 * WSDOT code. ES5; no native dialogs (results show in the page). */
(function () {
    'use strict';
    var root = document.getElementById('rcs');
    if (!root) return;
    var csrf = (root.querySelector('[name=csrfmiddlewaretoken]') || {}).value || '';
    var msg = document.getElementById('rcs-msg');

    function say(text, tone) {
        if (!text) { msg.hidden = true; return; }
        msg.textContent = text;
        msg.className = 'hst-note rcs-msg ' + (tone || 'bad');
        msg.hidden = false;
        msg.scrollIntoView({block: 'nearest'});
    }

    function post(url, body) {
        return fetch(url, {
            method: 'POST', credentials: 'same-origin',
            headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
            body: JSON.stringify(body)
        }).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (j) { j._status = r.status; return j; });
        });
    }

    // ── trip form ──
    var form = document.getElementById('rcs-form');
    if (form) {
        var data = document.getElementById('rcs-trip-data');
        var trip = data ? JSON.parse(data.textContent) : null;
        var st = {
            origin: trip ? trip.origin : null, dest: trip ? trip.dest : null, token: null, building: false,
            placesChanged: false
        };
        var nameEl = document.getElementById('rcs-name');
        var crossEl = document.getElementById('rcs-crossing');
        var firstEl = document.getElementById('rcs-first');
        var saveBtn = document.getElementById('rcs-save');
        var sumEl = document.getElementById('rcs-route-sum');
        var secsEl = document.getElementById('rcs-secs');
        var noteEl = document.getElementById('rcs-note');
        var typEl = document.getElementById('rcs-typical');
        var start = snapshot();

        function snapshot() {
            return JSON.stringify([nameEl.value.trim(), st.origin, st.dest, crossEl.value, firstEl.checked,
                typEl ? typEl.value.trim() : '']);
        }
        function refresh() {
            var dirty = snapshot() !== start;
            var ok = nameEl.value.trim() && st.origin && st.dest && !st.building &&
                (!st.placesChanged || st.token);
            saveBtn.disabled = !(dirty && ok);
        }

        function renderSecs(p) {
            secsEl.innerHTML = '';
            (p.sections || []).forEach(function (s) {
                var row = document.createElement('div');
                row.className = 'rcs-sec';
                [['rd', s.road], ['wh', s.what], ['km', s.dist], ['pv' + (s.no_data ? ' no' : ''), s.provider]]
                    .forEach(function (c) {
                        var span = document.createElement('span');
                        span.className = c[0];
                        span.textContent = c[1];
                        if (c[0].indexOf('pv') === 0 && s.no_key) {
                            var nk = document.createElement('small');
                            nk.className = 'nk';
                            nk.textContent = 'No key yet';
                            span.appendChild(nk);
                        }
                        row.appendChild(span);
                    });
                secsEl.appendChild(row);
            });
            noteEl.textContent = p.note || '';
            noteEl.className = 'rcs-note amb';
            noteEl.hidden = !p.note;
        }

        var previewSeq = 0;
        function preview() {
            st.token = null;
            st.placesChanged = true;
            if (!st.origin || !st.dest) { refresh(); return; }
            var seq = ++previewSeq;
            st.building = true;
            sumEl.className = '';
            sumEl.textContent = 'Finding the route…';
            secsEl.innerHTML = '';
            noteEl.hidden = true;
            refresh();
            post(root.dataset.preview, {
                trip_id: trip ? trip.id : null, revision: trip ? trip.revision : null,
                origin: st.origin, dest: st.dest, crossing: crossEl.value
            }).then(function (j) {
                if (seq !== previewSeq) return;
                st.building = false;
                if (j._status === 200 && j.token) {
                    st.token = j.token;
                    sumEl.textContent = j.summary;
                    renderSecs(j);
                } else {
                    sumEl.className = 'err';
                    sumEl.textContent = j.error || 'Couldn’t build the route. Try again.';
                }
                refresh();
            }, function () {
                if (seq !== previewSeq) return;
                st.building = false;
                sumEl.className = 'err';
                sumEl.textContent = 'Couldn’t reach the hub. Try again.';
                refresh();
            });
        }

        // place search
        Array.prototype.forEach.call(form.querySelectorAll('.rcs-place'), function (row) {
            var end = row.getAttribute('data-end');
            var input = row.querySelector('input');
            var list = row.querySelector('.rcs-sugg');
            var detail = row.querySelector('.rcs-detail');
            var timer = null, ctrl = null, items = [], active = -1;

            function close() { list.hidden = true; input.setAttribute('aria-expanded', 'false'); active = -1; }
            function choose(p) {
                st[end] = {label: p.label, lat: p.lat, lon: p.lon};
                input.value = p.label;
                detail.textContent = p.detail ? p.label + ', ' + p.detail : p.label;
                detail.className = 'rcs-detail okc';
                close();
                preview();
            }
            function mark() {
                Array.prototype.forEach.call(list.children, function (b, i) {
                    b.setAttribute('aria-selected', i === active ? 'true' : 'false');
                });
            }
            function show(places, error) {
                list.innerHTML = '';
                items = places || [];
                if (error || !items.length) {
                    var none = document.createElement('div');
                    none.className = 'none';
                    none.textContent = error || 'No places found.';
                    list.appendChild(none);
                }
                items.forEach(function (p, i) {
                    var b = document.createElement('button');
                    b.type = 'button';
                    b.setAttribute('role', 'option');
                    b.id = input.id + '-opt-' + i;
                    b.textContent = p.label;
                    if (p.detail) {
                        var sm = document.createElement('small');
                        sm.textContent = p.detail;
                        b.appendChild(sm);
                    }
                    b.addEventListener('mousedown', function (e) { e.preventDefault(); });
                    b.addEventListener('click', function () { choose(p); });
                    list.appendChild(b);
                });
                list.hidden = false;
                input.setAttribute('aria-expanded', 'true');
                active = -1;
            }
            input.addEventListener('input', function () {
                st[end] = null;
                detail.textContent = 'Pick a place from the list.';
                detail.className = 'rcs-detail';
                st.placesChanged = true;
                st.token = null;
                refresh();
                clearTimeout(timer);
                if (ctrl) { ctrl.abort(); ctrl = null; }
                var q = input.value.trim();
                if (q.length < 3) { close(); return; }
                timer = setTimeout(function () {
                    ctrl = window.AbortController ? new AbortController() : null;
                    fetch(root.dataset.search + '?q=' + encodeURIComponent(q),
                        {credentials: 'same-origin', signal: ctrl ? ctrl.signal : undefined})
                        .then(function (r) { return r.json().then(function (j) { j._status = r.status; return j; }); })
                        .then(function (j) {
                            if (input.value.trim() !== q) return;
                            show(j.places, j._status === 200 ? null : (j.error || 'Place search didn’t answer.'));
                        }, function (e) {
                            if (e && e.name === 'AbortError') return;
                            show([], 'Place search didn’t answer.');
                        });
                }, 500);
            });
            input.addEventListener('keydown', function (e) {
                if (list.hidden || !items.length) return;
                if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                    e.preventDefault();
                    active = (active + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
                    mark();
                } else if (e.key === 'Enter' && active >= 0) {
                    e.preventDefault();
                    choose(items[active]);
                } else if (e.key === 'Escape') {
                    close();
                }
            });
            input.addEventListener('blur', function () { setTimeout(close, 150); });
        });

        crossEl.addEventListener('change', function () { preview(); });
        nameEl.addEventListener('input', refresh);
        firstEl.addEventListener('change', refresh);
        if (typEl) typEl.addEventListener('input', refresh);

        var rebuildBtn = document.getElementById('rcs-rebuild');
        if (rebuildBtn && trip) {
            rebuildBtn.addEventListener('click', function () {
                rebuildBtn.disabled = true;
                rebuildBtn.textContent = 'Rebuilding…';
                post(root.dataset.rebuild, {trip_id: trip.id, revision: trip.revision}).then(function (j) {
                    if (j._status === 200 && j.ok) {
                        window.location.href = root.dataset.home + '?trip=' + j.id;
                        return;
                    }
                    rebuildBtn.textContent = 'Rebuild route';
                    rebuildBtn.disabled = false;
                    say(j.error || 'Not rebuilt. Try again.', j.tone);
                }, function () {
                    rebuildBtn.textContent = 'Rebuild route';
                    rebuildBtn.disabled = false;
                    say('Not rebuilt: couldn’t reach the hub. Try again.');
                });
            });
        }

        form.addEventListener('submit', function (e) {
            e.preventDefault();
            if (saveBtn.disabled) return;
            saveBtn.disabled = true;
            var body = {
                trip_id: trip ? trip.id : null, revision: trip ? trip.revision : null,
                name: nameEl.value.trim(), shown_first: firstEl.checked, token: st.placesChanged ? st.token : null
            };
            if (typEl) body.typical = typEl.value.trim();
            post(root.dataset.save, body).then(function (j) {
                if (j._status === 200 && j.ok) {
                    window.location.href = root.dataset.home + '?trip=' + j.id;
                    return;
                }
                say(j.error || 'Not saved. Try again.');
                refresh();
            }, function () {
                say('Not saved: couldn’t reach the hub. Try again.');
                refresh();
            });
        });

        var rm = document.getElementById('rcs-remove');
        if (rm && trip && window.bdh && window.bdh.hold) {
            window.bdh.hold(rm, function () {
                return post(root.dataset['delete'], {trip_id: trip.id, revision: trip.revision}).then(function (j) {
                    if (j._status === 200 && j.ok) {
                        setTimeout(function () { window.location.href = root.dataset.home; }, 900);
                        return {state: 'ok', label: 'Removed'};
                    }
                    say(j.error || 'Not removed. Try again.');
                    return 'err';
                }, function () { return 'maybe'; });
            });
        }
        refresh();
    }

    // ── provider keys: one pattern for every keyed source (511 Alberta key, WSDOT access code) ──
    Array.prototype.forEach.call(root.querySelectorAll('.rcs-src[data-url]'), function (row) {
        var codeForm = row.querySelector('.rcs-code-form');
        var codeEl = row.querySelector('.rcs-key');
        var codeBtn = row.querySelector('.rcs-key-save');
        var status = row.querySelector('.rcs-status');
        var replace = row.querySelector('.rcs-replace');
        var saved = row.querySelector('.rcs-saved');
        var word = row.dataset.word;
        function show(text, cls) {
            // The save message takes over the status line; a second line no longer applies.
            var two = row.querySelector('.rcs-st2');
            if (two) two.hidden = true;
            status.textContent = '';
            if (cls === 'info') {
                var ic = document.createElement('span');
                ic.className = 'rcs-si';
                ic.setAttribute('aria-hidden', 'true');
                ic.textContent = 'ⓘ';
                status.appendChild(ic);
            }
            var t = document.createElement('span');
            t.className = 'rcs-st';
            t.textContent = text;
            status.appendChild(t);
            status.className = 'rcs-status ' + cls;
        }
        codeEl.addEventListener('input', function () {
            codeBtn.disabled = !codeEl.value.trim();
            codeEl.classList.remove('bad');
        });
        if (replace) {
            replace.addEventListener('click', function () {
                saved.hidden = true;
                codeForm.hidden = false;
                codeEl.focus();
            });
        }
        function done() {
            codeBtn.textContent = word;
            codeEl.readOnly = false;
            codeBtn.disabled = !codeEl.value.trim();
        }
        codeForm.addEventListener('submit', function (e) {
            e.preventDefault();
            var code = codeEl.value.trim();
            if (!code) return;
            codeBtn.disabled = true;
            codeEl.readOnly = true;
            codeBtn.textContent = 'Checking…';
            post(row.dataset.url, {key: code}).then(function (j) {
                if (j._status === 200 && j.ok) {
                    window.location.reload();
                    return;
                }
                done();
                // Red only when the provider turned the key down; "didn't answer" and "asked the hub
                // to wait" are information; a key that doesn't look like one is neutral.
                var cls = j.tone === 'info' ? 'info' : j.tone === 'neutral' ? 'dim' : 'err';
                show(j.error || 'Not saved. Try again.', cls);
                if (cls === 'err') codeEl.classList.add('bad');
            }, function () {
                done();
                show('Not saved: couldn’t reach the hub. Try again. ' + row.dataset.kept, 'info');
            });
        });
    });
})();
