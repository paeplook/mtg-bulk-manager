// Escáner del móvil (PWA). Flujo: apuntar a cada carta → se reconoce sola y entra en el lote →
// revisar edición y cantidades → "Añadir a" una ubicación de la colección o un mazo → se guarda todo junto.
// Lo guardado va a una cola en el propio móvil que se envía a /api/v1/scans; sin conexión se envía al volver.
if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => {});

async function scanApi(path, opts = {}) {
    const headers = { 'X-Requested-With': 'mtg-web', ...(opts.headers || {}) };
    if (opts.json !== undefined) { headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(opts.json); }
    const res = await fetch('/api/v1' + path, { ...opts, headers });
    if (res.status === 401) { location.href = '/login?next=/scan'; throw new Error('Inicia sesión'); }
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'Error ' + res.status);
    return body;
}

function uuid() {
    if (crypto.randomUUID) return crypto.randomUUID();
    return 'xxxxxxxxxxxx4xxxyxxxxxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
        const r = (Math.random() * 16) | 0; return (c === 'x' ? r : (r & 0x3) | 0x8).toString(16);
    });
}

const load = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } };
const euro = (n) => (Number(n) || 0).toFixed(2).replace('.', ',') + ' €';

function scanner() {
    return {
        opts: { finish: 'nonfoil', condition: 'near_mint', language: 'en', auto: true, ...load('mtg-scan-opts', {}) },
        dest: { collection: [], decks: [] }, destFilter: '',
        liveSupported: window.isSecureContext && !!navigator.mediaDevices?.getUserMedia,
        cameraOn: false, stream: null, torch: false, torchSupported: false, wakeLock: null,
        busy: false, hint: '', steady: false, online: navigator.onLine,
        // Lote: cartas escaneadas que aún no se han añadido a ninguna ubicación
        lote: load('mtg-scan-lote', []),
        sheet: null,          // null | 'lote' | 'add' | 'prints' | 'settings'
        printsFor: null, prints: [], printsFilter: '', printsLoading: false,
        manual: '', toast: null,
        queue: load('mtg-scan-queue', []),
        history: load('mtg-scan-history', []),

        async init() {
            window.addEventListener('online', () => { this.online = true; this.flush(); });
            window.addEventListener('offline', () => { this.online = false; });
            document.addEventListener('visibilitychange', () => {
                if (document.hidden) this.stopCamera();
                else if (this.liveSupported && this._wantCamera) this.startCamera();
            });
            this.loadDestinations();
            if (this.liveSupported) { this._wantCamera = true; this.startCamera(); }
            this.flush();
            setInterval(() => this.flush(), 15000);
        },
        async loadDestinations() {
            try { this.dest = await scanApi('/scans/destinations'); } catch (e) { this.hint = e.message; }
        },
        saveOpts() { localStorage.setItem('mtg-scan-opts', JSON.stringify(this.opts)); },
        persist() {
            localStorage.setItem('mtg-scan-lote', JSON.stringify(this.lote));
            localStorage.setItem('mtg-scan-queue', JSON.stringify(this.queue));
            localStorage.setItem('mtg-scan-history', JSON.stringify(this.history.slice(0, 80)));
        },

        // ---------- Cámara ----------
        async startCamera() {
            try {
                this.stream = await navigator.mediaDevices.getUserMedia({
                    video: { facingMode: 'environment', width: { ideal: 1920 }, height: { ideal: 1440 } }, audio: false,
                });
                this.$refs.video.srcObject = this.stream;
                this.cameraOn = true;
                const track = this.stream.getVideoTracks()[0];
                this.torchSupported = !!track.getCapabilities?.().torch;
                try { track.applyConstraints({ advanced: [{ focusMode: 'continuous' }] }); } catch { /* opcional */ }
                try { this.wakeLock = await navigator.wakeLock?.request('screen'); } catch { /* opcional */ }
                this.startWatch();
            } catch (e) {
                this.hint = 'No se pudo abrir la cámara: ' + e.message;
                this.liveSupported = false;
            }
        },
        stopCamera() {
            this.stream?.getTracks().forEach((t) => t.stop());
            this.stream = null; this.cameraOn = false; this.torch = false;
            clearInterval(this._watch); this._watch = null;
            this.wakeLock?.release?.().catch(() => {}); this.wakeLock = null;
        },
        toggleCamera() { this._wantCamera = !this.cameraOn; this.cameraOn ? this.stopCamera() : this.startCamera(); },
        async toggleTorch() {
            const track = this.stream?.getVideoTracks()[0];
            if (!track) return;
            try { await track.applyConstraints({ advanced: [{ torch: !this.torch }] }); this.torch = !this.torch; } catch { /* sin linterna */ }
        },
        frameRect() {
            const video = this.$refs.video, frame = this.$refs.frame;
            const vr = video.getBoundingClientRect(), fr = frame.getBoundingClientRect();
            const vw = video.videoWidth, vh = video.videoHeight;
            const scale = Math.max(vr.width / vw, vr.height / vh); // object-fit: cover
            const offX = (vw * scale - vr.width) / 2, offY = (vh * scale - vr.height) / 2;
            return { sx: (fr.left - vr.left + offX) / scale, sy: (fr.top - vr.top + offY) / scale, sw: fr.width / scale, sh: fr.height / scale };
        },
        frameBlob() {
            const r = this.frameRect();
            const canvas = this.$refs.canvas;
            canvas.width = 750; canvas.height = Math.round(750 * 88 / 63);
            canvas.getContext('2d').drawImage(this.$refs.video, r.sx, r.sy, r.sw, r.sh, 0, 0, canvas.width, canvas.height);
            return new Promise((res) => canvas.toBlob(res, 'image/jpeg', 0.9));
        },
        // Modo automático: cuando la imagen del marco se queda quieta y tiene contraste (una carta), la reconoce.
        // No repite hasta que la imagen cambie (al poner la siguiente carta).
        startWatch() {
            clearInterval(this._watch);
            const small = document.createElement('canvas');
            small.width = 24; small.height = 34;
            const ctx = small.getContext('2d', { willReadFrequently: true });
            let prev = null, still = 0;
            this._armed = true;
            this._watch = setInterval(() => {
                const video = this.$refs.video;
                if (!this.cameraOn || !video.videoWidth) return;
                const r = this.frameRect();
                ctx.drawImage(video, r.sx, r.sy, r.sw, r.sh, 0, 0, 24, 34);
                const px = ctx.getImageData(0, 0, 24, 34).data;
                const g = new Float32Array(24 * 34);
                let sum = 0;
                for (let i = 0; i < g.length; i++) { g[i] = (px[i * 4] + px[i * 4 + 1] + px[i * 4 + 2]) / 3; sum += g[i]; }
                const mean = sum / g.length;
                let varc = 0, diff = 0;
                for (let i = 0; i < g.length; i++) { varc += (g[i] - mean) ** 2; if (prev) diff += Math.abs(g[i] - prev[i]); }
                const sd = Math.sqrt(varc / g.length);
                diff = prev ? diff / g.length : 255;
                prev = g;
                if (diff > 14) { this._armed = true; still = 0; this.steady = false; return; }
                still = diff < 6 ? still + 1 : 0;
                this.steady = still >= 2 && sd > 25;
                if (this.opts.auto && this._armed && this.steady && still >= 3 && !this.busy && !this.sheet && this.online) {
                    this._armed = false;
                    this.captureLive(true);
                }
            }, 350);
        },
        async captureLive(auto = false) { await this.recognize(await this.frameBlob(), auto); },
        async capturePhoto(ev) {
            const file = ev.target.files[0];
            ev.target.value = '';
            if (file) await this.recognize(file, false);
        },
        async recognize(blob, auto) {
            if (!this.online) { this.hint = 'Sin conexión: busca la carta por nombre cuando vuelva la red.'; return; }
            this.busy = true; this.hint = 'Reconociendo...';
            try {
                const fd = new FormData();
                fd.append('image', blob, 'carta.jpg');
                fd.append('lang', this.opts.language);
                const r = await scanApi('/scans/recognize', { method: 'POST', body: fd });
                if (!r.card) {
                    this.hint = auto ? 'No la reconozco: acércala, con más luz, o pulsa el botón' : 'No la he reconocido. Prueba con más luz o búscala por nombre.';
                    return;
                }
                if (navigator.vibrate) navigator.vibrate(50);
                this.hint = '';
                this.addToLote(r.card, r.exact_print, r.owned || []);
            } catch (e) { this.hint = e.message; }
            finally { this.busy = false; }
        },
        async searchManual() {
            const q = this.manual.trim();
            if (!q) return;
            try {
                let cards = [];
                try { cards = (await scanApi('/cards/prints?name=' + encodeURIComponent(q))).cards; } catch { /* probar aproximada */ }
                const card = cards[0] || await scanApi('/cards/named?name=' + encodeURIComponent(q));
                const owned = (await scanApi('/scans/owned?card_id=' + encodeURIComponent(card.id)).catch(() => ({ owned: [] }))).owned;
                this.manual = '';
                const item = this.addToLote(card, cards.length === 1, owned);
                if (cards.length > 1) { this.prints = cards; this.openPrints(item, true); }
            } catch (e) { this.flash(e.message); }
        },

        // ---------- Lote ----------
        addToLote(card, exact, owned) {
            const finish = this.opts.finish;
            const same = this.lote.find((x) => x.card.id === card.id && x.finish === finish);
            if (same) {  // otra copia de la misma carta: suma una
                same.qty++; same.at = Date.now();
                this.lote = [same, ...this.lote.filter((x) => x !== same)];
            } else {
                this.lote.unshift({ key: uuid(), card, exact, owned, qty: 1, finish, at: Date.now() });
            }
            this.persist();
            return this.lote[0];
        },
        get last() { return this.lote[0] || null; },
        loteCount() { return this.lote.reduce((s, x) => s + x.qty, 0); },
        loteValue() { return euro(this.lote.reduce((s, x) => s + this.priceOf(x.card, x.finish) * x.qty, 0)); },
        priceOf(card, finish) {
            const p = finish !== 'nonfoil' ? (card?.price_eur_foil ?? card?.price_eur) : card?.price_eur;
            return Number(p) || 0;
        },
        price(card, finish) {
            const p = finish !== 'nonfoil' ? (card?.price_eur_foil ?? card?.price_eur) : card?.price_eur;
            return p != null ? euro(p) : '—';
        },
        setIcon(card) { return card?.set_code ? `--icon: url(/api/v1/set-icons/${card.set_code}.svg)` : ''; },
        rarityClass(card) { return 'r-' + (card?.rarity || 'common'); },
        cycleFinish(item) {
            item.finish = { nonfoil: 'foil', foil: 'etched', etched: 'nonfoil' }[item.finish] || 'nonfoil';
            this.persist();
        },
        finishLabel(f) { return { nonfoil: 'Normal', foil: 'Foil', etched: 'Etched' }[f] || f; },
        bump(item, d) {
            item.qty = Math.max(0, item.qty + d);
            if (!item.qty) this.removeItem(item); else this.persist();
        },
        removeItem(item) { this.lote = this.lote.filter((x) => x !== item); this.persist(); },
        clearLote() { this.lote = []; this.sheet = null; this.persist(); },
        ownedText(item) {
            if (!item.owned?.length) return 'Nueva en tu colección';
            const total = item.owned.reduce((s, o) => s + o.quantity, 0);
            return `Ya tienes ${total}: ` + item.owned.map((o) => `${o.quantity} en ${o.location}`).join(', ');
        },

        // ---------- Elegir edición / ilustración ----------
        async openPrints(item, keep = false) {
            this.printsFor = item; this.printsFilter = ''; this.sheet = 'prints';
            if (keep) return;
            this.prints = []; this.printsLoading = true;
            try { this.prints = (await scanApi('/cards/prints?name=' + encodeURIComponent(item.card.name))).cards; }
            catch (e) { this.flash(e.message); }
            finally { this.printsLoading = false; }
        },
        filteredPrints() {
            const f = this.printsFilter.trim().toLowerCase();
            if (!f) return this.prints;
            return this.prints.filter((p) => (p.set_name || '').toLowerCase().includes(f) || p.set_code.toLowerCase().includes(f)
                || String(p.collector_number).includes(f));
        },
        pickPrint(p) {
            if (this.printsFor) { this.printsFor.card = p; this.printsFor.exact = true; }
            this.persist();
            this.sheet = this._returnTo || null; this._returnTo = null;
        },
        editPrint(item) { this._returnTo = 'lote'; this.openPrints(item); },

        // ---------- Añadir a ----------
        openAdd() { if (this.lote.length) { this.destFilter = ''; this.sheet = 'add'; this.loadDestinations(); } },
        artCrop(url) { return url ? url.replace('/normal/', '/art_crop/').replace('/large/', '/art_crop/') : ''; },
        filteredDecks() {
            const f = this.destFilter.trim().toLowerCase();
            return f ? this.dest.decks.filter((d) => d.name.toLowerCase().includes(f) || (d.commander || '').toLowerCase().includes(f)) : this.dest.decks;
        },
        addAll(loc) {
            if (!this.lote.length) return;
            const ids = [];
            for (const x of [...this.lote].reverse()) {
                const item = {
                    client_event_id: uuid(), card_id: x.card.id, location_id: loc.id, quantity: x.qty,
                    finish: x.finish, condition: this.opts.condition, language: this.opts.language,
                };
                ids.push(item.client_event_id);
                this.queue.push(item);
                this.history.unshift({
                    client_event_id: item.client_event_id, name: x.card.name, image: x.card.image_small,
                    set_code: x.card.set_code, rarity: x.card.rarity, number: x.card.collector_number,
                    quantity: x.qty, finish: x.finish, location: loc.name, status: 'pending',
                    value: this.priceOf(x.card, x.finish),
                });
            }
            const n = this.loteCount();
            this.lote = []; this.sheet = null;
            this.persist();
            this.flash(`${n} ${n === 1 ? 'carta añadida' : 'cartas añadidas'} a ${loc.name}`, ids);
            this.flush();
        },

        // ---------- Avisos, deshacer y envío ----------
        flash(text, undoIds = null) {
            clearTimeout(this._toastT);
            this.toast = { text, undoIds };
            this._toastT = setTimeout(() => { this.toast = null; }, undoIds ? 6000 : 3000);
        },
        async undo(ids) {
            this.toast = null;
            let failed = 0;
            for (const id of [].concat(ids)) {
                const h = this.history.find((x) => x.client_event_id === id);
                if (!h || h.status === 'undone') continue;
                const queued = this.queue.findIndex((q) => q.client_event_id === id);
                if (queued >= 0) { this.queue.splice(queued, 1); h.status = 'undone'; continue; }
                try { await scanApi('/scans/undo', { method: 'POST', json: { client_event_id: id } }); h.status = 'undone'; }
                catch { failed++; }
            }
            this.persist();
            this.flash(failed ? `No se pudieron deshacer ${failed}` : 'Deshecho');
        },
        async flush() {
            if (!this.queue.length || !navigator.onLine || this._flushing) return;
            this._flushing = true;
            try {
                const batch = this.queue.slice(0, 100);
                const r = await scanApi('/scans', { method: 'POST', json: { items: batch } });
                const done = new Set();
                r.results.forEach((x) => {
                    const h = this.history.find((h) => h.client_event_id === x.client_event_id);
                    if (h && h.status !== 'undone') h.status = x.status === 'duplicate' ? 'ok' : x.status;
                    if (x.status !== 'error') done.add(x.client_event_id); // los no encontrados no se reintentan
                });
                this.queue = this.queue.filter((q) => !done.has(q.client_event_id));
                this.persist();
            } catch (e) { /* se reintenta luego */ }
            finally { this._flushing = false; }
        },
        sessionRows() { return this.history.filter((h) => h.status !== 'undone'); },
        sessionCount() { return this.sessionRows().reduce((s, h) => s + h.quantity, 0); },
        sessionValue() { return euro(this.sessionRows().reduce((s, h) => s + (h.value || 0) * h.quantity, 0)); },
        clearSession() { this.history = this.history.filter((h) => h.status === 'pending'); this.persist(); },
        statusLabel(s) { return { ok: 'Guardada', pending: 'En cola', not_found: 'No encontrada', error: 'Error', undone: 'Deshecha' }[s] || s; },
        statusClass(s) { return s === 'ok' ? 'st-ok' : s === 'pending' ? 'st-pending' : s === 'undone' ? 'st-undone' : 'st-bad'; },
    };
}
