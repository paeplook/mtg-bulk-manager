// Lógica de la web (Alpine.js). Todas las llamadas van a /api/v1.
async function api(path, opts = {}) {
    const headers = { 'X-Requested-With': 'mtg-web', ...(opts.headers || {}) };
    if (opts.json !== undefined) {
        headers['Content-Type'] = 'application/json';
        opts.body = JSON.stringify(opts.json);
    }
    const res = await fetch('/api/v1' + path, { ...opts, headers });
    if (res.status === 401) { location.href = '/login'; throw new Error('Sesión caducada'); }
    const body = res.headers.get('content-type')?.includes('json') ? await res.json() : await res.text();
    if (!res.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'Error ' + res.status);
    return body;
}

function mtgApp() {
    return {
        tabs: [
            { id: 'home', label: 'Inicio', icon: 'home' },
            { id: 'collection', label: 'Colección', icon: 'grid' },
            { id: 'locations', label: 'Ubicaciones', icon: 'box' },
            { id: 'decks', label: 'Mazos', icon: 'layers' },
            { id: 'import', label: 'Importar', icon: 'upload' },
            { id: 'activity', label: 'Actividad', icon: 'clock' },
        ],
        rarities: [
            { id: 'common', label: 'Común' }, { id: 'uncommon', label: 'Infrecuente' },
            { id: 'rare', label: 'Rara' }, { id: 'mythic', label: 'Mítica' },
        ],
        kinds: [
            { id: 'bulk', label: 'Bulk' }, { id: 'box', label: 'Caja' }, { id: 'binder', label: 'Álbum' },
            { id: 'deck', label: 'Mazo' }, { id: 'other', label: 'Otro' },
        ],
        conditions: [
            { id: 'mint', label: 'Mint' }, { id: 'near_mint', label: 'Near Mint' }, { id: 'excellent', label: 'Excellent' },
            { id: 'good', label: 'Good' }, { id: 'light_played', label: 'Light Played' }, { id: 'played', label: 'Played' },
            { id: 'poor', label: 'Poor' },
        ],
        tab: 'home',
        // Instalar el escáner como app (Android/Chrome lanza beforeinstallprompt; iPhone se instala desde Safari).
        installEvt: null, installed: false, scanUrl: location.origin + '/scan',
        view: 'grid',
        filtersOpen: false,
        sets: { loading: false, list: [], key: null }, setQ: '', setSort: 'released',
        locOpen: {},
        deckForm: null,
        busy: false,
        stats: { unique_cards: 0, total_cards: 0, value_eur: 0 },
        locations: [],
        f: { q: '', location_id: '', set_code: '', sort: 'price_desc', colors: [], color_mode: 'any', rarity: [], type: '', finish: '' },
        inv: { total: 0, page: 1, per_page: 60, results: [] },
        card: null,
        where: { total: 0, copies: [] },
        tr: { loading: false, data: null, error: '' },
        legal: { loading: false, data: null, error: '' },
        whereOpen: {}, whereMore: {}, whereAnchor: null,
        showBack: false,
        add: { open: false, query: '', names: [], prints: [], card_id: '', location_id: '', finish: 'nonfoil', condition: 'near_mint', language: 'en', quantity: 1, proxy: false },
        newLoc: { name: '', kind: 'box', parent_id: '' },
        decks: [], deck: null, bulkDecks: { files: [], source: 'add', running: false, done: 0, results: [] }, deckView: 'list', deckHover: null, deckRename: null, pullAsk: false, dissolve: { open: false, loc: null, plan: null, move_to: '', delete_decklist: false, busy: false }, newDeck: { name: '', decklist: '', location_id: '', add: true }, pullFrom: '',
        imp: { preview: null, mapping: {}, loc: '', useFolders: true, includeSide: true, mode: 'collection', deckName: '', deckAdd: false, pasteOpen: false, paste: '', busy: false, msg: '', result: null },
        events: [], lastEventId: 0, toasts: [],

        async init() {
            const hash = location.hash.slice(1);
            if (this.tabs.some(t => t.id === hash) || hash === 'apps') this.tab = hash;
            window.addEventListener('hashchange', () => {
                const h = location.hash.slice(1) || 'home';
                if (h !== this.tab && (this.tabs.some(t => t.id === h) || h === 'apps')) this.tab = h;
            });
            this.setupInstall();
            await Promise.all([this.loadLocations(), this.loadStats(), this.search(1), this.loadDecks(), this.loadEvents(true)]);
            setInterval(() => this.loadEvents(false), 5000);
        },
        go(id) { this.tab = id; location.hash = id; window.scrollTo(0, 0); if (id === 'collection') this.search(this.inv.page); },
        // ---------- Inicio y Aplicaciones ----------
        get platform() {
            const ua = navigator.userAgent;
            if (/iPhone|iPad|iPod/.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1)) return 'ios';
            return /Android/.test(ua) ? 'android' : 'desktop';
        },
        setupInstall() {
            this.installed = matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
            if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => {});
            window.addEventListener('beforeinstallprompt', (e) => { e.preventDefault(); this.installEvt = e; });
            window.addEventListener('appinstalled', () => { this.installEvt = null; this.installed = true; this.toast('Escáner instalado en este dispositivo'); });
        },
        async installApp() {
            if (!this.installEvt) return;
            this.installEvt.prompt();
            const { outcome } = await this.installEvt.userChoice;
            this.installEvt = null;
            if (outcome === 'accepted') this.installed = true;
        },
        qrSvg(text) {
            if (typeof qrcode !== 'function') return '';
            const qr = qrcode(0, 'M'); qr.addData(text); qr.make();
            return qr.createSvgTag({ cellSize: 4, margin: 2, scalable: true });
        },
        copyScanUrl() { navigator.clipboard?.writeText(this.scanUrl).then(() => this.toast('Enlace copiado')); },
        homeArts() {
            const seen = new Set();
            return this.decks.map(d => d.image).filter(u => u && !seen.has(u) && seen.add(u)).slice(0, 3).map(u => this.artCrop(u));
        },
        homeCollectionArt() {
            const r = this.inv.results.find(x => x.card.image_normal);
            return r ? this.artCrop(r.card.image_normal) : '';
        },
        eur(v) { return v == null ? '—' : Number(v).toLocaleString('es-ES', { style: 'currency', currency: 'EUR' }); },
        toggle(arr, v) { const i = arr.indexOf(v); i >= 0 ? arr.splice(i, 1) : arr.push(v); },
        toast(text) { const id = Date.now() + Math.random(); this.toasts.push({ id, text }); setTimeout(() => this.toasts = this.toasts.filter(t => t.id !== id), 4000); },
        async safe(fn) { try { return await fn(); } catch (e) { this.toast(e.message); } },
        kindLabel(k) { return (this.kinds.find(x => x.id === k) || {}).label || k; },
        condLabel(c) { return (this.conditions.find(x => x.id === c) || {}).label || c; },
        locName(id) { return (this.locations.find(l => l.id === id) || {}).name; },

        // Árbol de ubicaciones aplanado con sangría
        locationTree() {
            const byParent = {};
            this.locations.forEach(l => (byParent[l.parent_id || 0] ||= []).push(l));
            const out = [];
            const walk = (pid, depth, prefix) => (byParent[pid] || []).forEach(l => {
                const label = prefix ? `${prefix} › ${l.name}` : l.name;
                out.push({ ...l, depth, label });
                walk(l.id, depth + 1, label);
            });
            walk(0, 0, '');
            return out;
        },

        // Filas de Ubicaciones: con totales que suman las sububicaciones y plegadas por defecto.
        locationRows() {
            const tree = this.locationTree();
            const kids = {};
            this.locations.forEach(l => { if (l.parent_id) (kids[l.parent_id] ||= []).push(l.id); });
            const byId = Object.fromEntries(this.locations.map(l => [l.id, l]));
            const total = (id) => (kids[id] || []).reduce((acc, k) => {
                const t = total(k); return [acc[0] + t[0], acc[1] + t[1]];
            }, [byId[id].cards, byId[id].value_eur]);
            const visible = (l) => !l.parent_id || (this.locOpen[l.parent_id] && visible(byId[l.parent_id]));
            return tree.filter(visible).map(l => {
                const [c, v] = total(l.id);
                return { ...l, children: (kids[l.id] || []).length, total_cards: c, total_value: Math.round(v * 100) / 100 };
            });
        },
        deckValue(d) { return (this.locations.find(l => l.id === d.location_id) || {}).value_eur || 0; },
        // Recorte de la ilustración (Scryfall sirve la misma imagen en tamaño art_crop).
        artCrop(url) { return url ? url.replace('/normal/', '/art_crop/').replace('/large/', '/art_crop/') : ''; },
        addPrint() { return this.add.prints.find(p => p.id === this.add.card_id); },

        // ---------- Colección por edición ----------
        setView(v) {
            this.view = v;
            if (v === 'sets') this.loadSets();
        },
        async loadSets() {
            const key = this.f.location_id || '';
            this.sets.loading = true;
            await this.safe(async () => {
                this.sets.list = await api('/sets' + (key ? '?location_id=' + key : ''));
                this.sets.key = key;
            });
            this.sets.loading = false;
        },
        setPct(st) { return st.card_count ? Math.min(100, Math.round(st.unique * 100 / st.card_count)) : 0; },
        setsFiltered() {
            const q = this.setQ.trim().toLowerCase();
            const list = this.sets.list.filter(st => !q || st.name.toLowerCase().includes(q) || st.set_code.includes(q));
            const by = {
                released: (a, b) => (b.released || '').localeCompare(a.released || ''),
                name: (a, b) => a.name.localeCompare(b.name),
                progress: (a, b) => this.setPct(b) - this.setPct(a) || b.unique - a.unique,
                unique: (a, b) => b.unique - a.unique,
                value: (a, b) => b.value_eur - a.value_eur,
            }[this.setSort];
            return list.slice().sort(by);
        },
        setName(code) { return (this.sets.list.find(st => st.set_code === code) || {}).name || code.toUpperCase(); },
        openSet(st) { this.f.set_code = st.set_code; this.view = 'grid'; this.f.sort = 'price_desc'; this.search(1); },

        async loadLocations() { this.locations = await api('/locations'); },
        async loadStats() { this.stats = await api('/stats'); },
        async refresh() { await Promise.all([this.loadLocations(), this.loadStats(), this.search(this.inv.page)]); if (this.card) this.loadWhere(); },

        rarityLabel(r) { return (this.rarities.find(x => x.id === r) || {}).label || 'Especial'; },
        // Cambiar de página vuelve arriba para ver las cartas nuevas desde el principio.
        async goPage(page) {
            await this.search(page);
            window.scrollTo({ top: 0, behavior: 'smooth' });
        },
        async search(page) {
            const p = new URLSearchParams({ sort: this.f.sort, page, per_page: 60 });
            if (this.f.q) p.set('q', this.f.q);
            if (this.f.location_id) p.set('location_id', this.f.location_id);
            if (this.f.colors.length) { p.set('colors', this.f.colors.join(',')); p.set('color_mode', this.f.color_mode); }
            if (this.f.rarity.length) p.set('rarity', this.f.rarity.join(','));
            if (this.f.type) p.set('type', this.f.type);
            if (this.f.finish) p.set('finish', this.f.finish);
            if (this.f.set_code) p.set('set_code', this.f.set_code);
            await this.safe(async () => { this.inv = await api('/inventory?' + p); });
        },

        // ---------- Carta ----------
        async openCard(card) { this.card = card; this.showBack = false; this.whereOpen = {}; this.whereMore = {}; this.whereAnchor = card.id; this.loadTranslation(); await this.loadWhere(); },
        // Resumen de "¿Dónde está?": copias por ubicación, de más a menos.
        whereSummary() {
            const by = {};
            for (const c of this.where.copies) {
                by[c.location_id] ??= { id: c.location_id, name: c.location, qty: 0 };
                by[c.location_id].qty += c.quantity;
            }
            return Object.values(by).sort((a, b) => b.qty - a.qty || a.name.localeCompare(b.name));
        },
        whereText() {
            if (!this.where.total) return '';
            const s = this.whereSummary();
            const inDecks = this.where.copies.filter(c => this.locations.find(l => l.id === c.location_id)?.kind === 'deck');
            const deckQty = inDecks.reduce((n, c) => n + c.quantity, 0);
            const deckCount = new Set(inDecks.map(c => c.location_id)).size;
            const parts = s.filter(g => this.locations.find(l => l.id === g.id)?.kind !== 'deck').map(g => `${g.qty} en ${g.name}`);
            if (deckQty) parts.push(`${deckQty} en ${deckCount} ${deckCount === 1 ? 'mazo' : 'mazos'}`);
            return `${this.where.total} copias: ` + parts.join(', ');
        },
        // Copias agrupadas por ubicación; el grupo con esta edición va primero.
        whereGroups() {
            // El orden se fija con la carta con la que se abrió la ficha, para que no salte al cambiar de copia.
            const id = this.whereAnchor || this.card?.id, by = {};
            for (const c of this.where.copies) {
                by[c.location_id] ??= { id: c.location_id, name: c.location, qty: 0, copies: [], current: false,
                    kind: this.locations.find(l => l.id === c.location_id)?.kind };
                const g = by[c.location_id];
                g.qty += c.quantity; g.copies.push(c); if (c.card.id === id) g.current = true;
            }
            return Object.values(by).sort((a, b) => b.current - a.current || b.qty - a.qty || a.name.localeCompare(b.name));
        },
        whereIsOpen(g) {
            if (g.id in this.whereOpen) return this.whereOpen[g.id];
            // Por defecto: todo abierto si hay pocas filas; si no, solo el grupo con esta edición.
            return this.where.copies.length <= 6 || g.current || g.copies.some(c => c.card.id === this.card?.id);
        },
        whereToggle(g) { this.whereOpen = { ...this.whereOpen, [g.id]: !this.whereIsOpen(g) }; },
        whereGroupRows(g) {
            const id = this.whereAnchor || this.card?.id;
            const rows = g.copies.slice().sort((a, b) => (b.card.id === id) - (a.card.id === id)
                || a.card.set_code.localeCompare(b.card.set_code) || String(a.card.collector_number).localeCompare(String(b.card.collector_number), 'es', { numeric: true }));
            return this.whereMore[g.id] ? rows : rows.slice(0, 8);
        },
        condShort(c) { return { mint: 'M', near_mint: 'NM', excellent: 'EX', good: 'GD', light_played: 'LP', played: 'PL', poor: 'PO' }[c] || c; },
        async openCardByName(name) {
            const w = await api('/where?name=' + encodeURIComponent(name));
            if (w.copies.length) { this.card = w.copies[0].card; this.showBack = false; this.where = w; this.whereOpen = {}; this.whereMore = {}; this.whereAnchor = this.card.id; this.loadTranslation(); }
            else this.openAdd(name);
        },
        // Legalidad por formato: se carga al abrir el desplegable (o al abrir la ficha si ya está guardada).
        legalFormats: [
            ['standard', 'Standard'], ['pioneer', 'Pioneer'], ['modern', 'Modern'], ['legacy', 'Legacy'],
            ['vintage', 'Vintage'], ['commander', 'Commander'], ['oathbreaker', 'Oathbreaker'], ['pauper', 'Pauper'],
            ['paupercommander', 'Pauper Commander'], ['brawl', 'Brawl'], ['standardbrawl', 'Standard Brawl'],
            ['historic', 'Historic'], ['timeless', 'Timeless'], ['alchemy', 'Alchemy'], ['premodern', 'Premodern'],
            ['penny', 'Penny Dreadful'], ['duel', 'Duel Commander'], ['predh', 'PreDH'], ['oldschool', 'Old School'],
            ['gladiator', 'Gladiator'], ['future', 'Future'],
        ],
        legalStatus: { legal: 'Legal', not_legal: 'No legal', banned: 'Prohibida', restricted: 'Restringida' },
        async loadLegal() {
            const id = this.card?.id;
            if (!id) return;
            this.legal = { loading: true, data: null, error: '' };
            try {
                const data = await api(`/cards/${id}/legalities`);
                if (this.card?.id === id) this.legal = { loading: false, data, error: '' };
            } catch (e) {
                if (this.card?.id === id) this.legal = { loading: false, data: null, error: e.message };
            }
        },
        legalRows() {
            const d = this.legal.data || {};
            return this.legalFormats.filter(([id]) => id in d)
                .map(([id, label]) => ({ id, label, status: d[id], statusLabel: this.legalStatus[d[id]] || d[id] }));
        },
        legalSummary() {
            if (!this.legal.data) return 'Pulsa para ver en qué formatos es legal';
            if (!this.legalRows().length) return 'Scryfall no tiene datos de legalidad para esta carta';
            const legal = this.legalRows().filter(f => f.status === 'legal').map(f => f.label);
            return legal.length ? `Legal en ${legal.length} formatos` : 'No es legal en ningún formato';
        },
        async loadTranslation() {
            const id = this.card.id;
            this.tr = { loading: true, data: null, error: '' };
            this.legal = { loading: false, data: null, error: '' };
            if (document.querySelector('.legal-box')?.open) this.loadLegal();
            try {
                const data = await api(`/cards/${id}/translation?lang=es`);
                if (this.card?.id === id) this.tr = { loading: false, data, error: '' };
            } catch (e) {
                if (this.card?.id === id) this.tr = { loading: false, data: null, error: e.message };
            }
        },
        // Texto de reglas con los símbolos de maná ({T}, {2}{U}, {W/U}...) dibujados con la fuente mana.
        rulesHtml(text) {
            const esc = (text || '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
            return esc.replace(/\{([^}]{1,5})\}/g, (_, sym) => {
                const s = sym.toLowerCase().replace('/', '');
                const cls = s === 't' ? 'tap' : s === 'q' ? 'untap' : s;
                return `<i class="ms ms-cost ms-shadow ms-${cls}" title="{${sym}}"></i>`;
            });
        },
        cardImage() {
            const c = this.card;
            if (!c) return '';
            // Siempre la imagen en inglés: las imágenes traducidas a menudo se ven mal.
            if (this.showBack && c.image_back_large) return c.image_back_large;
            return c.image_large || c.image_normal || c.image_small || '';
        },
        // Solo las cartas de dos caras (cada cara con su imagen) tienen cara de atrás.
        hasBack() { return !!this.card?.image_back_large; },
        // Cambiar la ficha a otra copia de la lista (otra edición, u otra copia en otra ubicación).
        viewPrint(c) {
            if (c.card.id === this.card?.id) return;
            this.whereOpen = { ...this.whereOpen, [c.location_id]: true };
            this.card = c.card; this.showBack = false;
            this.loadTranslation();
            if (matchMedia('(max-width: 767px)').matches) document.querySelector('.modal-card')?.scrollTo({ top: 0, behavior: 'smooth' });
        },
        async loadWhere() { this.where = await api('/where?card_id=' + this.card.id); },
        async changeQty(c, delta) {
            await this.safe(() => api(`/inventory/${c.id}`, { method: 'PATCH', json: { quantity: c.quantity + delta } }));
            this.refresh();
        },
        async toggleProxy(c) {
            await this.safe(async () => {
                await api(`/inventory/${c.id}`, { method: 'PATCH', json: { proxy: !c.proxy } });
                this.toast(c.proxy ? 'Marcada como original' : 'Marcada como proxy: ya no suma al valor');
            });
            this.refresh();
        },
        async moveCopy(c, to) {
            if (!to) return;
            let qty = c.quantity;
            if (qty > 1) { qty = parseInt(prompt(`¿Cuántas mueves? (tienes ${c.quantity})`, c.quantity)); if (!qty) return; }
            await this.safe(() => api(`/inventory/${c.id}`, { method: 'PATCH', json: { move_to: Number(to), move_quantity: qty } }));
            this.refresh();
        },
        async removeCopy(c) {
            if (!confirm(`¿Quitar ${c.quantity} copia(s) de ${c.location}?`)) return;
            await this.safe(() => api(`/inventory/${c.id}`, { method: 'DELETE' }));
            this.refresh();
        },

        // ---------- Añadir ----------
        openAdd(name = '') {
            Object.assign(this.add, { open: true, query: name, names: [], prints: [], card_id: '', quantity: 1, proxy: false });
            if (!this.add.location_id && this.locations.length) this.add.location_id = String(this.locations[0].id);
            if (name) this.loadPrints(name);
        },
        async suggest() {
            if (this.add.query.length < 2) { this.add.names = []; return; }
            await this.safe(async () => { this.add.names = (await api('/cards/autocomplete?q=' + encodeURIComponent(this.add.query))).names; });
        },
        async loadPrints(name) {
            this.add.query = name; this.add.names = [];
            await this.safe(async () => {
                this.add.prints = (await api('/cards/prints?name=' + encodeURIComponent(name))).cards;
                this.add.card_id = this.add.prints[0]?.id || '';
            });
        },
        async saveAdd() {
            const a = this.add;
            await this.safe(async () => {
                await api('/inventory', { method: 'POST', json: { card_id: a.card_id, location_id: Number(a.location_id), quantity: a.quantity, finish: a.finish, condition: a.condition, language: a.language || 'en', proxy: !!a.proxy } });
                this.toast('Carta añadida');
                a.open = false;
                this.refresh();
            });
        },

        // ---------- Ubicaciones ----------
        async createLocation() {
            const n = this.newLoc;
            await this.safe(async () => {
                await api('/locations', { method: 'POST', json: { name: n.name, kind: n.kind, parent_id: n.parent_id ? Number(n.parent_id) : null } });
                n.name = '';
                this.loadLocations();
            });
        },
        async renameLocation(l) {
            const name = prompt('Nuevo nombre', l.name);
            if (!name) return;
            await this.safe(() => api(`/locations/${l.id}`, { method: 'PATCH', json: { name } }));
            this.loadLocations();
        },
        async deleteLocation(l) {
            // Un mazo con cartas se deshace: cada carta vuelve a la ubicación de la que vino.
            if (l.kind === 'deck' && l.cards) {
                await this.safe(async () => {
                    const plan = await api(`/locations/${l.id}/return-plan`);
                    const fallback = this.locations.find(x => x.kind === 'bulk' && x.id !== l.id) || this.locations.find(x => x.id !== l.id);
                    Object.assign(this.dissolve, { open: true, loc: l, plan, move_to: fallback ? String(fallback.id) : '', delete_decklist: false, busy: false });
                });
                return;
            }
            let q = '';
            if (l.cards) {
                const opts = this.locationTree().filter(x => x.id !== l.id).map(x => `${x.id}: ${x.label}`).join('\n');
                const to = prompt(`"${l.name}" tiene ${l.cards} cartas. Escribe el número de la ubicación a la que moverlas:\n${opts}`);
                if (!to) return;
                q = '?move_to=' + Number(to);
            } else if (!confirm(`¿Borrar "${l.name}"?`)) return;
            await this.safe(() => api(`/locations/${l.id}${q}`, { method: 'DELETE' }));
            this.refresh();
        },

        // ---------- Mazos ----------
        async loadDecks() { this.decks = await api('/decks'); if (!this.decks.length) this.deckForm = 'new'; },
        async openDeck(id) {
            await this.safe(async () => { this.deck = await api(`/decks/${id}/check`); this.deckHover = null; this.deckRename = null; });
        },
        deckGroupLabels: {
            Commander: 'Comandante', Creature: 'Criaturas', Planeswalker: 'Planeswalkers', Battle: 'Batallas',
            Instant: 'Instantáneos', Sorcery: 'Conjuros', Artifact: 'Artefactos', Enchantment: 'Encantamientos',
            Land: 'Tierras', Other: 'Otras', Sideboard: 'Banquillo',
        },
        deckGroups(sortBy) {
            if (!this.deck) return [];
            const order = this.deck.categories || Object.keys(this.deckGroupLabels);
            const byName = (a, b) => a.card_name.localeCompare(b.card_name);
            const byCmc = (a, b) => (a.cmc ?? 99) - (b.cmc ?? 99) || byName(a, b);
            return order.map(cat => {
                const cards = this.deck.cards.filter(c => (c.category || 'Other') === cat).sort(sortBy === 'cmc' ? byCmc : byName);
                return { cat, label: this.deckGroupLabels[cat] || cat, cards, count: cards.reduce((n, c) => n + c.needed, 0) };
            }).filter(g => g.cards.length);
        },
        deckStats() {
            const cards = (this.deck?.cards || []).filter(c => c.board !== 'side');
            const n = cs => cs.reduce((t, c) => t + c.needed, 0);
            const spells = cards.filter(c => c.category !== 'Land');
            const curve = Array.from({ length: 8 }, (_, i) => ({ label: i === 7 ? '7+' : String(i), count: 0 }));
            spells.forEach(c => { if (c.cmc != null) curve[Math.min(7, Math.floor(c.cmc))].count += c.needed; });
            const curveMax = Math.max(1, ...curve.map(b => b.count));
            const withCmc = spells.filter(c => c.cmc != null);
            const avg = n(withCmc) ? withCmc.reduce((t, c) => t + c.cmc * c.needed, 0) / n(withCmc) : 0;
            const names = { W: 'Blanco', U: 'Azul', B: 'Negro', R: 'Rojo', G: 'Verde', C: 'Incoloro' };
            const pips = { W: 0, U: 0, B: 0, R: 0, G: 0, C: 0 };
            spells.forEach(c => (c.mana_cost || '').replace(/\{([^}]+)\}/g, (_, sym) => {
                const hit = sym.toUpperCase().split('/').filter(x => x in pips);
                hit.forEach(x => { pips[x] += c.needed; });
                return '';
            }));
            const colors = Object.keys(pips).filter(k => pips[k]).map(k => ({ key: k, label: names[k], count: pips[k] }));
            const pipTotal = colors.reduce((t, x) => t + x.count, 0) || 1;
            colors.forEach(x => { x.pct = Math.round(x.count * 100 / pipTotal); });
            const order = this.deck?.categories || Object.keys(this.deckGroupLabels);
            const types = order.filter(cat => cat !== 'Sideboard').map(cat => ({ label: this.deckGroupLabels[cat] || cat, count: n(cards.filter(c => (c.category || 'Other') === cat)) })).filter(t => t.count);
            const typeMax = Math.max(1, ...types.map(t => t.count));
            const top = [...cards].filter(c => c.price_eur).sort((a, b) => b.price_eur - a.price_eur).slice(0, 5);
            return { total: n(cards), lands: n(cards.filter(c => c.category === 'Land')), spells: n(spells),
                     avg: avg.toFixed(2), curve, curveMax, colors, types, typeMax, top,
                     value: cards.reduce((t, c) => t + (c.price_eur || 0) * c.needed, 0) };
        },
        deckPreview() {
            if (this.deckHover) return this.deckHover;
            const cards = this.deck?.cards || [];
            return cards.find(c => c.board === 'commander' && (c.image_normal || c.image)) || cards.find(c => c.image_normal || c.image) || null;
        },
        deckStatus(c) {
            if (c.in_deck >= c.needed) return 'here';
            if (c.in_deck + c.free >= c.needed) return 'free';
            if (c.in_other_decks) return 'other_deck';
            return 'missing';
        },
        deckStatusShort(c) {
            return { here: 'En el mazo', free: 'Libre', other_deck: 'En otro mazo', missing: 'No la tienes' }[this.deckStatus(c)];
        },
        deckStatusText(c) {
            const parts = [];
            if (c.in_deck) parts.push(`${c.in_deck} en este mazo`);
            if (c.free) parts.push(`${c.free} libres`);
            if (c.in_other_decks) parts.push(`${c.in_other_decks} en otros mazos`);
            if (c.missing) parts.push(`faltan ${c.missing}`);
            return `${c.card_name}: ${parts.join(' · ') || 'no la tienes'}`;
        },
        async openDeckCard(c) {
            // Con la carta identificada se abre siempre su ficha, aunque no tengas ninguna copia.
            if (!c.card_id) return this.openCardByName(c.card_name);
            await this.safe(async () => { this.openCard(await api('/cards/' + c.card_id)); });
        },
        pickDeckFiles(ev) {
            this.bulkDecks.files = [...ev.target.files];
            this.bulkDecks.results = [];
            this.bulkDecks.done = 0;
        },
        // Crea un mazo por cada .txt y, si se elige una ubicación de origen, mueve allí sus copias.
        async importDecks() {
            const b = this.bulkDecks;
            if (!b.files.length || b.running) return;
            b.running = true; b.done = 0; b.results = [];
            for (const file of b.files) {
                const name = file.name.replace(/\.[^.]+$/, '');
                const row = { name, cards: 0, moved: 0, missing: 0, added: null, notFound: [], error: '' };
                try {
                    const add = b.source === 'add';
                    const deck = await api('/decks', { method: 'POST', json: { name, decklist: await file.text(), location_id: null, add_to_collection: add } });
                    row.cards = deck.cards;
                    if (add) { row.added = deck.collection.added; row.notFound = deck.collection.not_found; }
                    else if (b.source) {
                        const r = await api(`/decks/${deck.id}/pull`, { method: 'POST', json: { source_location_ids: [Number(b.source)] } });
                        row.moved = r.moved.reduce((n, m) => n + m.quantity, 0);
                        row.missing = r.missing.reduce((n, m) => n + m.quantity, 0);
                    }
                } catch (e) { row.error = e.message; }
                b.results.push(row); b.done++;
            }
            b.running = false; b.files = [];
            this.$refs.deckFiles.value = '';
            this.loadDecks(); this.loadLocations(); this.refresh();
        },
        async loadDeckFile(ev) {
            const file = ev.target.files[0];
            ev.target.value = '';
            if (!file) return;
            this.newDeck.decklist = await file.text();
            if (!this.newDeck.name) this.newDeck.name = file.name.replace(/\.[^.]+$/, '');
        },
        async createDeck() {
            const d = this.newDeck;
            await this.safe(async () => {
                const deck = await api('/decks', { method: 'POST', json: { name: d.name, decklist: d.decklist, location_id: d.location_id ? Number(d.location_id) : null, add_to_collection: d.add } });
                Object.assign(d, { name: '', decklist: '', location_id: '' });
                if (deck.collection) this.toast(`${deck.collection.added} cartas añadidas a tu colección` + (deck.collection.not_found.length ? ` · no encontradas: ${deck.collection.not_found.join(', ')}` : ''));
                await Promise.all([this.loadDecks(), this.loadLocations()]);
                this.refresh();
                this.openDeck(deck.id);
            });
        },
        async renameDeck() {
            const name = (this.deckRename || '').trim();
            if (!name) return;
            await this.safe(async () => {
                await api(`/decks/${this.deck.deck_id}`, { method: 'PATCH', json: { name } });
                this.deck.name = name; this.deckRename = null;
                this.toast('Nombre cambiado');
                this.loadDecks();
            });
        },
        async editDeck() {
            const current = await api(`/decks/${this.deck.deck_id}`);
            const text = prompt('Decklist (una carta por línea)', current.decklist);
            if (text == null) return;
            await this.safe(() => api(`/decks/${this.deck.deck_id}`, { method: 'PATCH', json: { decklist: text } }));
            this.loadDecks(); this.openDeck(this.deck.deck_id);
        },
        async deleteDeck() {
            if (!confirm('¿Borrar la lista? Las cartas y su ubicación no se tocan.')) return;
            await this.safe(() => api(`/decks/${this.deck.deck_id}`, { method: 'DELETE' }));
            this.deck = null; this.loadDecks();
        },
        pullPreview() {
            const cards = this.deck?.cards || [];
            const move = cards.reduce((t, c) => t + Math.min(Math.max(0, c.needed - c.in_deck), c.free), 0);
            return { move, missing: this.deck?.missing_total || 0, where: this.locName(this.deck?.location_id) || 'el mazo',
                     from: this.pullFrom ? this.locName(Number(this.pullFrom)) : '' };
        },
        async confirmDissolve() {
            const d = this.dissolve;
            const q = new URLSearchParams({ return_origin: 'true', delete_decklist: d.delete_decklist ? 'true' : 'false' });
            if (d.move_to) q.set('move_to', d.move_to);
            d.busy = true;
            await this.safe(async () => {
                await api(`/locations/${d.loc.id}?${q}`, { method: 'DELETE' });
                this.toast(`Mazo "${d.loc.name}" deshecho: las cartas han vuelto a su sitio`);
                d.open = false;
                this.refresh(); this.loadDecks();
            });
            d.busy = false;
        },
        async pullDeck() {
            this.pullAsk = false;
            await this.safe(async () => {
                const r = await api(`/decks/${this.deck.deck_id}/pull`, { method: 'POST', json: { source_location_ids: this.pullFrom ? [Number(this.pullFrom)] : null } });
                this.toast(`Movidas ${r.moved.reduce((s, m) => s + m.quantity, 0)} cartas. Faltan ${r.missing.reduce((s, m) => s + m.quantity, 0)}.`);
                this.openDeck(this.deck.deck_id); this.refresh();
            });
        },

        // ---------- Importar ----------
        // Importador universal: primero vista previa de lo detectado, luego importar.
        impFile() {
            if (this.imp.pasteOpen) return this.imp.paste.trim() ? new File([this.imp.paste], 'lista.txt', { type: 'text/plain' }) : null;
            return this.$refs.impFile?.files[0] || null;
        },
        impReset() {
            Object.assign(this.imp, { preview: null, mapping: {}, msg: '', result: null });
        },
        async impPreview(mapping = null) {
            const file = this.impFile();
            if (!file) { this.imp.msg = this.imp.pasteOpen ? 'Pega una lista primero.' : 'Elige un archivo.'; return; }
            const fd = new FormData();
            fd.append('file', file);
            if (mapping) fd.append('mapping', JSON.stringify(mapping));
            this.imp.busy = true; this.imp.msg = 'Leyendo el archivo…'; this.imp.result = null;
            try {
                const p = await api('/import/preview', { method: 'POST', body: fd });
                this.imp.preview = p;
                this.imp.mapping = Object.fromEntries(Object.entries(p.mapping).map(([k, v]) => [k, v === null ? '' : String(v)]));
                this.imp.useFolders = p.folders.length > 0;
                this.imp.includeSide = true;
                this.imp.mode = p.kind === 'text' ? 'deck' : 'collection';
                this.imp.deckName = (file.name || '').replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ').trim();
                if (this.imp.deckName === 'lista') this.imp.deckName = '';
                if (!this.imp.loc && this.locations.length) this.imp.loc = String((this.locations.find(l => l.kind === 'bulk') || this.locations[0]).id);
                this.imp.msg = '';
            } catch (e) { this.imp.preview = null; this.imp.msg = e.message; }
            this.imp.busy = false;
        },
        impRemap() {
            const m = Object.fromEntries(Object.entries(this.imp.mapping).map(([k, v]) => [k, v === '' ? null : Number(v)]));
            this.impPreview(m);
        },
        impHeader(field) {
            const i = this.imp.preview?.mapping[field];
            return i === null || i === undefined ? '' : this.imp.preview.headers[i];
        },
        async impRun() {
            const p = this.imp.preview, file = this.impFile();
            if (!p || !file) return;
            this.imp.busy = true; this.imp.msg = 'Importando… (las cartas nuevas se buscan en Scryfall, puede tardar un poco)';
            try {
                if (p.kind === 'text' && this.imp.mode === 'deck') {
                    if (!this.imp.deckName.trim()) throw new Error('Pon un nombre al mazo.');
                    const r = await api('/decks', { method: 'POST', json: { name: this.imp.deckName.trim(), decklist: p.text, add_to_collection: this.imp.deckAdd } });
                    this.imp.result = { title: `Mazo «${r.name}» creado con ${r.cards} cartas.`,
                                        lines: r.collection ? [`${r.collection.added} copias añadidas a su ubicación.`] : [],
                                        skipped: r.collection?.not_found || [] };
                    this.loadDecks();
                } else {
                    const fd = new FormData();
                    fd.append('file', file); fd.append('location_id', this.imp.loc);
                    if (p.kind === 'csv') fd.append('mapping', JSON.stringify(Object.fromEntries(Object.entries(this.imp.mapping).map(([k, v]) => [k, v === '' ? null : Number(v)]))));
                    fd.append('use_folders', p.folders.length && this.imp.useFolders ? 'true' : 'false');
                    fd.append('include_side', this.imp.includeSide ? 'true' : 'false');
                    const r = await api('/import/run', { method: 'POST', body: fd });
                    this.imp.result = { title: `Importadas ${r.copies} copias (${r.rows} filas) desde ${r.source}.`,
                                        lines: r.locations.map(l => `${l.copies} en ${l.location}`)
                                            .concat(r.pending_catalog ? [`${r.pending_catalog} cartas sin datos de Scryfall todavía: se completan solas en unos minutos.`] : []),
                                        skipped: r.skipped };
                }
                this.imp.preview = null; this.imp.msg = '';
                if (this.$refs.impFile) this.$refs.impFile.value = '';
                this.imp.paste = '';
                this.refresh();
            } catch (e) { this.imp.msg = e.message; }
            this.imp.busy = false;
        },

        // ---------- Actividad (incluye lo escaneado desde el móvil) ----------
        async loadEvents(first) {
            try {
                const evs = await api('/events?since_id=' + this.lastEventId);
                if (!evs.length) return;
                this.lastEventId = evs[0].id;
                this.events = [...evs, ...this.events].slice(0, 200);
                if (!first) {
                    evs.filter(e => e.source === 'mobile').forEach(e => this.toast('Escaneada: ' + e.card_name));
                    if (evs.some(e => e.source === 'mobile')) this.refresh();
                }
            } catch (e) { /* sin conexión: se reintenta */ }
        },
        describe(e) {
            const q = `${e.quantity}× ${e.card_name}${e.finish !== 'nonfoil' ? ' (' + e.finish + ')' : ''}`;
            if (e.action === 'move') return `${q}: ${e.from || '?'} → ${e.to || '?'}`;
            if (e.action === 'remove') return `${q} quitada de ${e.from || '?'}`;
            return `${q} añadida a ${e.to || '?'}`;
        },

        // Estilo visual (catalogo = claro, taller = oscuro): se guarda en la cuenta del usuario.
        tema: document.documentElement.dataset.tema === 'taller' ? 'taller' : 'catalogo',
        async setTema(t) {
            this.tema = t;
            localStorage.setItem('tema', t);
            document.documentElement.dataset.tema = t;
            document.getElementById('tema-css').href = `/static/themes/${t}.css?v=${document.documentElement.dataset.v || ''}`;
            document.querySelector('meta[name=theme-color]')?.setAttribute('content', t === 'taller' ? '#111110' : '#f2eee4');
            await this.safe(() => api('/auth/me', { method: 'PATCH', json: { theme: t } }));
        },

        async logout() { await api('/auth/logout', { method: 'POST' }); location.href = '/login'; },
    };
}
