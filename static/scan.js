// Escáner (PWA). Reconoce la carta en el servidor y guarda una cola local de escaneos
// que se envía a /api/v1/scans; si no hay conexión, se envía al volver.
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

function scanner() {
    const saved = JSON.parse(localStorage.getItem('mtg-scan-opts') || '{}');
    return {
        locations: [],
        opts: { location_id: '', finish: 'nonfoil', condition: 'near_mint', language: 'en', auto_add: false, ...saved },
        liveSupported: window.isSecureContext && !!navigator.mediaDevices?.getUserMedia,
        cameraOn: false, stream: null, busy: false, status: '',
        online: navigator.onLine,
        result: null, exact: false, prints: [], qty: 1, manual: '',
        queue: JSON.parse(localStorage.getItem('mtg-scan-queue') || '[]'),
        history: JSON.parse(localStorage.getItem('mtg-scan-history') || '[]'),

        async init() {
            window.addEventListener('online', () => { this.online = true; this.flush(); });
            window.addEventListener('offline', () => { this.online = false; });
            try {
                const locs = await scanApi('/locations');
                const byParent = {};
                locs.forEach((l) => (byParent[l.parent_id || 0] ||= []).push(l));
                const out = [];
                const walk = (pid, prefix) => (byParent[pid] || []).forEach((l) => {
                    const label = prefix ? `${prefix} › ${l.name}` : l.name;
                    out.push({ id: String(l.id), label }); walk(l.id, label);
                });
                walk(0, '');
                this.locations = out;
            } catch (e) { this.status = e.message; }
            if (this.liveSupported) this.startCamera();
            this.flush();
            setInterval(() => this.flush(), 15000);
        },
        saveOpts() { localStorage.setItem('mtg-scan-opts', JSON.stringify(this.opts)); },
        persist() {
            localStorage.setItem('mtg-scan-queue', JSON.stringify(this.queue));
            localStorage.setItem('mtg-scan-history', JSON.stringify(this.history.slice(0, 30)));
        },

        // ---------- Cámara ----------
        async startCamera() {
            try {
                this.stream = await navigator.mediaDevices.getUserMedia({
                    video: { facingMode: 'environment', width: { ideal: 1920 }, height: { ideal: 1080 } }, audio: false,
                });
                this.$refs.video.srcObject = this.stream;
                this.cameraOn = true;
            } catch (e) {
                this.status = 'No se pudo abrir la cámara: ' + e.message;
                this.liveSupported = false;
            }
        },
        stopCamera() { this.stream?.getTracks().forEach((t) => t.stop()); this.cameraOn = false; },

        // Recorta del vídeo justo la zona del marco guía (proporción de carta).
        frameBlob() {
            const video = this.$refs.video, frame = this.$refs.frame;
            const vr = video.getBoundingClientRect(), fr = frame.getBoundingClientRect();
            const vw = video.videoWidth, vh = video.videoHeight;
            const scale = Math.max(vr.width / vw, vr.height / vh); // object-cover
            const offX = (vw * scale - vr.width) / 2, offY = (vh * scale - vr.height) / 2;
            const sx = (fr.left - vr.left + offX) / scale, sy = (fr.top - vr.top + offY) / scale;
            const sw = fr.width / scale, sh = fr.height / scale;
            const canvas = this.$refs.canvas;
            canvas.width = 750; canvas.height = Math.round(750 * 88 / 63);
            canvas.getContext('2d').drawImage(video, sx, sy, sw, sh, 0, 0, canvas.width, canvas.height);
            return new Promise((r) => canvas.toBlob(r, 'image/jpeg', 0.9));
        },
        async captureLive() { await this.recognize(await this.frameBlob()); },
        async capturePhoto(ev) {
            const file = ev.target.files[0];
            ev.target.value = '';
            if (file) await this.recognize(file);
        },

        async recognize(blob) {
            if (!this.online) { this.status = 'Sin conexión: usa la búsqueda cuando vuelva la red.'; return; }
            this.busy = true; this.status = 'Reconociendo...'; this.prints = [];
            try {
                const fd = new FormData();
                fd.append('image', blob, 'carta.jpg');
                fd.append('lang', this.opts.language);
                const r = await scanApi('/scans/recognize', { method: 'POST', body: fd });
                if (!r.card) { this.status = 'No la he reconocido. Prueba con más luz o búscala por nombre.'; this.result = null; return; }
                this.result = r.card; this.exact = r.exact_print; this.qty = 1;
                this.status = r.exact_print ? 'Reconocida' : 'Reconocida por el nombre';
                if (navigator.vibrate) navigator.vibrate(60);
                if (this.opts.auto_add && r.exact_print && this.opts.location_id) this.enqueue();
            } catch (e) { this.status = e.message; }
            finally { this.busy = false; }
        },
        async searchManual() {
            if (!this.manual.trim()) return;
            try {
                const r = await scanApi('/cards/prints?name=' + encodeURIComponent(this.manual.trim()));
                if (!r.cards.length) throw new Error('No encontrada');
                this.result = r.cards[0]; this.exact = r.cards.length === 1; this.prints = r.cards.length > 1 ? r.cards : [];
            } catch (e) {
                try { this.result = await scanApi('/cards/named?name=' + encodeURIComponent(this.manual.trim())); this.exact = false; }
                catch (e2) { this.status = e2.message; }
            }
        },
        async loadPrints() {
            try { this.prints = (await scanApi('/cards/prints?name=' + encodeURIComponent(this.result.name))).cards; }
            catch (e) { this.status = e.message; }
        },

        // ---------- Cola ----------
        enqueue() {
            if (!this.result || !this.opts.location_id) return;
            const item = {
                client_event_id: uuid(), card_id: this.result.id, location_id: Number(this.opts.location_id),
                quantity: this.qty || 1, finish: this.opts.finish, condition: this.opts.condition, language: this.opts.language,
            };
            this.queue.push(item);
            this.history.unshift({ client_event_id: item.client_event_id, name: this.result.name, quantity: item.quantity, status: 'pending' });
            this.result = null; this.prints = []; this.status = 'Añadida a la cola';
            this.persist();
            this.flush();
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
                    if (h) h.status = x.status;
                    if (x.status !== 'error') done.add(x.client_event_id); // los no encontrados no se reintentan
                });
                this.queue = this.queue.filter((q) => !done.has(q.client_event_id));
                this.persist();
            } catch (e) { /* se reintenta luego */ }
            finally { this._flushing = false; }
        },
    };
}
