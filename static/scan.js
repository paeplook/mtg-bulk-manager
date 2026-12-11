// Escáner del móvil (PWA). Flujo: apuntar a la carta → se reconoce sola → tocar dónde va → se guarda.
// Lo escaneado va a una cola en el propio móvil que se envía a /api/v1/scans; sin conexión se envía al volver.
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
const FINISH_LABEL = { nonfoil: 'Normal', foil: 'Foil', etched: 'Etched' };

function scanner() {
    return {
        // Opciones por defecto de lo que se guarda (se recuerdan en el móvil)
        opts: { finish: 'nonfoil', condition: 'near_mint', language: 'en', fixed_location: '', auto: true,
                ...load('mtg-scan-opts', {}) },
        tree: [], flat: {}, recent: load('mtg-scan-recent', []),
        liveSupported: window.isSecureContext && !!navigator.mediaDevices?.getUserMedia,
        cameraOn: false, stream: null, torch: false, torchSupported: false, wakeLock: null,
        busy: false, hint: '', steady: false,
        online: navigator.onLine,
        // Carta reconocida pendiente de elegir ubicación
        result: null, exact: false, owned: [], prints: [], showPrints: false, qty: 1, finish: 'nonfoil', deckFilter: '',
        manual: '', settings: false, toast: null,
        queue: load('mtg-scan-queue', []),
        history: load('mtg-scan-history', []),

        async init() {
            window.addEventListener('online', () => { this.online = true; this.flush(); });
            window.addEventListener('offline', () => { this.online = false; });
            document.addEventListener('visibilitychange', () => {
                if (document.hidden) this.stopCamera();
                else if (this.liveSupported && this._wantCamera) this.startCamera();
            });
            await this.loadLocations();
            if (this.liveSupported) { this._wantCamera = true; this.startCamera(); }
            else this.hint = '';
            this.flush();
            setInterval(() => this.flush(), 15000);
        },
        async loadLocations() {
            try {
                const locs = await scanApi('/locations');
                const byParent = {};
                locs.forEach((l) => (byParent[l.parent_id || 0] ||= []).push(l));
                const flat = {};
                const build = (pid, prefix) => (byParent[pid] || []).map((l) => {
                    const label = prefix ? `${prefix} › ${l.name}` : l.name;
                    flat[l.id] = { id: l.id, name: l.name, label, kind: l.kind, cards: l.cards };
                    return { id: l.id, name: l.name, label, kind: l.kind, cards: l.cards, children: build(l.id, label) };
                });
                this.tree = build(0, '');
                this.flat = flat;
                this.recent = this.recent.filter((id) => flat[id]);
                if (this.opts.fixed_location && !flat[this.opts.fixed_location]) this.opts.fixed_location = '';
            } catch (e) { this.hint = e.message; }
        },
        saveOpts() { localStorage.setItem('mtg-scan-opts', JSON.stringify(this.opts)); },
        persist() {
            localStorage.setItem('mtg-scan-queue', JSON.stringify(this.queue));
            localStorage.setItem('mtg-scan-history', JSON.stringify(this.history.slice(0, 60)));
            localStorage.setItem('mtg-scan-recent', JSON.stringify(this.recent.slice(0, 4)));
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

        // Zona del vídeo que queda dentro del marco guía (en píxeles del vídeo).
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

        // Modo automático: mira el marco varias veces por segundo; cuando la imagen se queda quieta
        // y hay algo con contraste (una carta), la reconoce. No repite hasta que la imagen cambie.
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
                if (diff > 14) { this._armed = true; still = 0; this.steady = false; return; }  // se ha movido: lista para la siguiente
                still = diff < 6 ? still + 1 : 0;
                this.steady = still >= 2 && sd > 25;
                if (this.opts.auto && this._armed && this.steady && still >= 3 && !this.busy && !this.result && this.online) {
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
                this.show(r.card, r.exact_print, r.owned || []);
            } catch (e) { this.hint = e.message; }
            finally { this.busy = false; }
        },
        show(card, exact, owned) {
            this.result = card; this.exact = exact; this.owned = owned; this.qty = 1; this.prints = []; this.showPrints = !exact;
            this.finish = this.opts.finish; this.deckFilter = '';
            if (!exact) this.loadPrints();
            // Con ubicación fija y edición segura se guarda sin preguntar.
            if (this.opts.fixed_location && exact) this.place(Number(this.opts.fixed_location));
        },
        async searchManual() {
            const q = this.manual.trim();
            if (!q) return;
            try {
                let cards = [];
                try { cards = (await scanApi('/cards/prints?name=' + encodeURIComponent(q))).cards; } catch { /* probar aproximada */ }
                let card = cards[0];
                if (!card) card = await scanApi('/cards/named?name=' + encodeURIComponent(q));
                const owned = (await scanApi('/scans/owned?card_id=' + encodeURIComponent(card.id)).catch(() => ({ owned: [] }))).owned;
                this.manual = '';
                this.result = card; this.exact = cards.length === 1; this.owned = owned; this.qty = 1;
                this.finish = this.opts.finish; this.prints = cards.length > 1 ? cards : []; this.showPrints = cards.length > 1;
            } catch (e) { this.flash(e.message); }
        },
        async loadPrints() {
            if (!this.result) return;
            this.showPrints = true;
            if (this.prints.length) return;
            try { this.prints = (await scanApi('/cards/prints?name=' + encodeURIComponent(this.result.name))).cards; }
            catch (e) { this.flash(e.message); }
        },
        pickPrint(p) { this.result = p; this.exact = true; this.showPrints = false; },
        discard() { this.result = null; this.prints = []; this.showPrints = false; },
        price(card, finish) {
            const p = finish !== 'nonfoil' ? (card?.price_eur_foil ?? card?.price_eur) : card?.price_eur;
            return p != null ? p.toFixed(2).replace('.', ',') + ' €' : '';
        },
        ownedTotal() { return this.owned.reduce((s, o) => s + o.quantity, 0); },
        decksOf(node) {
            const f = this.deckFilter.trim().toLowerCase();
            return f ? node.children.filter((c) => c.name.toLowerCase().includes(f)) : node.children;
        },

        // ---------- Guardar ----------
        place(locationId) {
            if (!this.result || !locationId) return;
            const loc = this.flat[locationId];
            const item = {
                client_event_id: uuid(), card_id: this.result.id, location_id: locationId, quantity: this.qty || 1,
                finish: this.finish, condition: this.opts.condition, language: this.opts.language,
            };
            this.queue.push(item);
            this.history.unshift({
                client_event_id: item.client_event_id, name: this.result.name, image: this.result.image_small,
                set: (this.result.set_code || '').toUpperCase() + ' #' + this.result.collector_number,
                quantity: item.quantity, finish: item.finish, location: loc?.label || '', status: 'pending',
                value: Number(item.finish !== 'nonfoil' ? (this.result.price_eur_foil ?? this.result.price_eur) : this.result.price_eur) || 0,
            });
            this.recent = [locationId, ...this.recent.filter((id) => id !== locationId)].slice(0, 4);
            this.result = null; this.prints = []; this.showPrints = false;
            this.persist();
            this.flash(`${item.quantity}× guardada en ${loc?.name || 'la ubicación'}`, item.client_event_id);
            this.flush();
        },
        flash(text, undoId = null) {
            clearTimeout(this._toastT);
            this.toast = { text, undoId };
            this._toastT = setTimeout(() => { this.toast = null; }, undoId ? 5000 : 3000);
        },
        async undo(id) {
            const h = this.history.find((x) => x.client_event_id === id);
            if (!h || h.status === 'undone') return;
            this.toast = null;
            const queued = this.queue.findIndex((q) => q.client_event_id === id);
            if (queued >= 0) {
                this.queue.splice(queued, 1);
                h.status = 'undone';
            } else {
                try { await scanApi('/scans/undo', { method: 'POST', json: { client_event_id: id } }); h.status = 'undone'; }
                catch (e) { this.flash(e.message); return; }
            }
            this.persist();
            this.flash('Deshecho');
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

        // ---------- Sesión ----------
        sessionRows() { return this.history.filter((h) => h.status !== 'undone'); },
        sessionCount() { return this.sessionRows().reduce((s, h) => s + h.quantity, 0); },
        sessionValue() { return this.sessionRows().reduce((s, h) => s + (h.value || 0) * h.quantity, 0).toFixed(2).replace('.', ',') + ' €'; },
        clearSession() { this.history = this.history.filter((h) => h.status === 'pending'); this.persist(); },
        statusLabel(s) { return { ok: 'Guardada', pending: 'En cola', not_found: 'No encontrada', error: 'Error', undone: 'Deshecha' }[s] || s; },
        statusClass(s) { return s === 'ok' ? 'st-ok' : s === 'pending' ? 'st-pending' : s === 'undone' ? 'st-undone' : 'st-bad'; },
    };
}
