/**
 * PDF Alt-Text Tool — SPA Logic
 *
 * Four screens: Upload → Processing → Review → Download
 */

const app = {
    // State
    sessionId: null,
    documentHash: null,
    images: [],           // [{image_id, page_number, width, height, content_hash, group_id, group_count}]
    altTexts: {},         // image_id -> {alt_text, summary, detected_type, warnings, confidence, table_data}
    statuses: {},         // image_id -> "pending"|"accepted"|"skipped"
    chatHistories: {},    // image_id -> [notes]
    currentIndex: 0,
    currentFilter: 'all',
    filteredIndices: [],
    originalAltTexts: {}, // image_id -> {alt_text, summary} — stores AI-generated originals for revert
    apiKey: null,
    _mediaQuery: null, // for OS theme change listener

    // ─── IndexedDB Cache ───

    _cacheDb: null,

    async openCache() {
        if (this._cacheDb) return this._cacheDb;
        return new Promise((resolve, reject) => {
            const req = indexedDB.open('alt-text-cache', 2);
            req.onupgradeneeded = (e) => {
                const db = e.target.result;
                if (!db.objectStoreNames.contains('entries')) {
                    db.createObjectStore('entries', { keyPath: 'key' });
                }
                if (!db.objectStoreNames.contains('session')) {
                    db.createObjectStore('session', { keyPath: 'id' });
                }
            };
            req.onsuccess = (e) => {
                this._cacheDb = e.target.result;
                resolve(this._cacheDb);
            };
            req.onerror = (e) => reject(e.target.error);
        });
    },

    async getCached(key) {
        try {
            const db = await this.openCache();
            return new Promise((resolve) => {
                const tx = db.transaction('entries', 'readonly');
                const req = tx.objectStore('entries').get(key);
                req.onsuccess = () => resolve(req.result ? req.result.value : null);
                req.onerror = () => resolve(null);
            });
        } catch (e) {
            return null;
        }
    },

    async setCached(key, value) {
        try {
            const db = await this.openCache();
            const tx = db.transaction('entries', 'readwrite');
            tx.objectStore('entries').put({ key, value, timestamp: Date.now() });
        } catch (e) {
            // Cache write failure is non-fatal
        }
    },

    // ─── Session State Persistence ───

    async saveState() {
        try {
            const db = await this.openCache();
            const tx = db.transaction('session', 'readwrite');
            tx.objectStore('session').put({
                id: 'current',
                sessionId: this.sessionId,
                documentHash: this.documentHash,
                images: this.images,
                altTexts: this.altTexts,
                statuses: this.statuses,
                chatHistories: this.chatHistories,
                currentIndex: this.currentIndex,
                currentFilter: this.currentFilter,
                originalAltTexts: this.originalAltTexts,
                timestamp: Date.now(),
            });
        } catch (e) {
            // State save failure is non-fatal
        }
    },

    async loadState() {
        try {
            const db = await this.openCache();
            return new Promise((resolve) => {
                const tx = db.transaction('session', 'readonly');
                const req = tx.objectStore('session').get('current');
                req.onsuccess = () => resolve(req.result || null);
                req.onerror = () => resolve(null);
            });
        } catch (e) {
            return null;
        }
    },

    async clearState() {
        try {
            const db = await this.openCache();
            const tx = db.transaction('session', 'readwrite');
            tx.objectStore('session').delete('current');
        } catch (e) {
            // Non-fatal
        }
    },

    async checkServerSession(sessionId) {
        try {
            const resp = await fetch(`/health`);
            if (!resp.ok) return false;
            const imgResp = await fetch(`/api/image/${sessionId}/${this.images[0].image_id}`, { method: 'HEAD' });
            return imgResp.ok;
        } catch (e) {
            return false;
        }
    },

    // ─── Initialization ───

    async init() {
        this.initTheme();
        this.setupDropZone();
        this.apiKey = sessionStorage.getItem('pdf_alt_text_api_key');
        if (this.apiKey) {
            document.getElementById('api-key-input').value = '••••••••';
        }
        document.getElementById('api-key-input').addEventListener('change', (e) => {
            const val = e.target.value.trim();
            if (val && !val.startsWith('••')) {
                this.apiKey = val;
                sessionStorage.setItem('pdf_alt_text_api_key', val);
            }
        });

        // Try to restore previous session
        const saved = await this.loadState();
        if (saved && saved.sessionId && saved.images && saved.images.length > 0) {
            this.sessionId = saved.sessionId;
            this.documentHash = saved.documentHash;
            this.images = saved.images;
            this.altTexts = saved.altTexts || {};
            this.statuses = saved.statuses || {};
            this.chatHistories = saved.chatHistories || {};
            this.originalAltTexts = saved.originalAltTexts || {};
            this.currentIndex = saved.currentIndex || 0;
            this.currentFilter = saved.currentFilter || 'all';

            // Check if server session is still alive
            const serverAlive = await this.checkServerSession(saved.sessionId);

            if (serverAlive) {
                // All images have alt-texts → go to review
                const allGenerated = this.images.every(img => this.altTexts[img.image_id]);
                if (allGenerated) {
                    this.updateFilteredIndices();
                    this.showScreen('review');
                    this.renderReview();
                } else {
                    // Partial generation — resume on processing screen
                    this.showScreen('processing');
                    await this.generateAllAltText();
                }
            } else {
                // Server session expired — show upload with hint
                this.showUploadError('Previous session expired. Re-upload your PDF to resume — cached alt-texts will be reused automatically.');
            }
        }
    },

    setupDropZone() {
        const zone = document.getElementById('drop-zone');
        if (!zone) return;

        zone.addEventListener('dragover', (e) => {
            e.preventDefault();
            zone.classList.add('drag-over');
        });
        zone.addEventListener('dragleave', () => {
            zone.classList.remove('drag-over');
        });
        zone.addEventListener('drop', (e) => {
            e.preventDefault();
            zone.classList.remove('drag-over');
            const file = e.dataTransfer.files[0];
            if (file) this.uploadFile(file);
        });
    },

    clearApiKey() {
        this.apiKey = null;
        sessionStorage.removeItem('pdf_alt_text_api_key');
        document.getElementById('api-key-input').value = '';
    },

    // ─── Theme ───

    initTheme() {
        var saved = localStorage.getItem('theme');
        this._mediaQuery = window.matchMedia('(prefers-color-scheme: dark)');
        if (saved === 'dark' || saved === 'light') {
            document.documentElement.classList.toggle('dark', saved === 'dark');
        } else {
            document.documentElement.classList.toggle('dark', this._mediaQuery.matches);
            this._mediaQuery.addEventListener('change', function(e) {
                if (!localStorage.getItem('theme')) {
                    document.documentElement.classList.toggle('dark', e.matches);
                    app.updateThemeIcon();
                }
            });
        }
        this.updateThemeIcon();
    },

    toggleTheme() {
        var isDark = document.documentElement.classList.toggle('dark');
        localStorage.setItem('theme', isDark ? 'dark' : 'light');
        this.updateThemeIcon();
    },

    updateThemeIcon() {
        var isDark = document.documentElement.classList.contains('dark');
        var moon = document.getElementById('theme-icon-moon');
        var sun = document.getElementById('theme-icon-sun');
        if (moon && sun) {
            moon.classList.toggle('hidden', isDark);
            sun.classList.toggle('hidden', !isDark);
        }
    },

    // ─── Screen Navigation ───

    showScreen(name) {
        document.querySelectorAll('.screen').forEach(s => s.classList.add('hidden'));
        document.getElementById(`screen-${name}`).classList.remove('hidden');
    },

    // ─── Screen 1: Upload ───

    handleFileSelect(event) {
        const file = event.target.files[0];
        if (file) this.uploadFile(file);
    },

    async uploadFile(file) {
        if (!this.apiKey) {
            this.showUploadError('Please enter your Anthropic API key before uploading.');
            return;
        }
        if (!file.name.toLowerCase().endsWith('.pdf')) {
            this.showUploadError('Please select a PDF file.');
            return;
        }
        if (file.size > 50 * 1024 * 1024) {
            this.showUploadError('File too large (max 50MB).');
            return;
        }

        this.showScreen('processing');
        this.setProcessing('Uploading PDF...', 'Sending file to server', 5);

        const formData = new FormData();
        formData.append('file', file);

        try {
            const resp = await fetch('/api/upload', { method: 'POST', body: formData });
            const data = await resp.json();

            if (!resp.ok) {
                this.showScreen('upload');
                this.showUploadError(data.error || 'Upload failed');
                return;
            }

            this.sessionId = data.session_id;
            this.documentHash = data.document_hash;
            this.images = data.images;
            this.altTexts = {};
            this.statuses = {};
            this.chatHistories = {};
            data.images.forEach(img => {
                this.statuses[img.image_id] = 'pending';
            });

            this.setProcessing('Extracting complete', `Found ${data.total_images} images across ${data.total_pages} pages`, 20);

            // Start generating alt-text for all images sequentially
            await this.generateAllAltText();

        } catch (err) {
            this.showScreen('upload');
            this.showUploadError(`Upload failed: ${err.message}`);
        }
    },

    showUploadError(msg) {
        const el = document.getElementById('upload-error');
        el.textContent = msg;
        el.classList.remove('hidden');
    },

    // ─── Screen 2: Processing ───

    setProcessing(title, detail, percent) {
        document.getElementById('processing-title').textContent = title;
        document.getElementById('processing-detail').textContent = detail;
        document.getElementById('processing-bar').style.width = `${percent}%`;
    },

    async generateAllAltText() {
        const total = this.images.length;
        let cacheHits = 0;

        for (let i = 0; i < total; i++) {
            const img = this.images[i];
            const pct = 20 + Math.round((i / total) * 75);

            // Check IndexedDB cache first
            const cacheKey = img.content_hash + '_' + this.documentHash;
            const cached = await this.getCached(cacheKey);

            if (cached) {
                cacheHits++;
                this.altTexts[img.image_id] = cached;
                if (!this.originalAltTexts[img.image_id]) {
                    this.originalAltTexts[img.image_id] = { alt_text: cached.alt_text, summary: cached.summary };
                }
                this.setProcessing(
                    `Generating alt-text...`,
                    `Image ${i + 1} of ${total} (Page ${img.page_number}) — cached`,
                    pct
                );
                document.getElementById('processing-count').textContent =
                    `${i + 1}/${total} complete (${cacheHits} from cache)`;
                continue;
            }

            this.setProcessing(
                `Generating alt-text...`,
                `Image ${i + 1} of ${total} (Page ${img.page_number})`,
                pct
            );
            document.getElementById('processing-count').textContent =
                `${i}/${total} complete` + (cacheHits > 0 ? ` (${cacheHits} from cache)` : '');

            try {
                const result = await this.callGenerateAltText(img.image_id);
                this.altTexts[img.image_id] = result;
                if (!this.originalAltTexts[img.image_id]) {
                    this.originalAltTexts[img.image_id] = { alt_text: result.alt_text, summary: result.summary };
                }
                await this.setCached(cacheKey, result);
                await this.saveState();
            } catch (err) {
                console.error(`Failed to generate alt-text for ${img.image_id}:`, err);
                this.altTexts[img.image_id] = {
                    alt_text: '',
                    summary: '',
                    detected_type: 'general',
                    warnings: [{ severity: 'high', message: `Generation failed: ${err.message}` }],
                    confidence: 0,
                };
            }
        }

        const doneDetail = cacheHits > 0
            ? `All images processed (${cacheHits} of ${total} from cache)`
            : 'All images processed';
        this.setProcessing('Done!', doneDetail, 100);
        document.getElementById('processing-count').textContent = `${total}/${total} complete`;

        await this.saveState();

        // Transition to review screen
        setTimeout(() => {
            this.currentIndex = 0;
            this.updateFilteredIndices();
            this.showScreen('review');
            this.renderReview();
        }, 500);
    },

    async callGenerateAltText(imageId, userNote = null) {
        const body = {
            session_id: this.sessionId,
            image_id: imageId,
        };
        if (userNote) body.user_note = userNote;
        if (this.apiKey) body.api_key = this.apiKey;

        const resp = await fetch('/api/generate-alt-text', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });

        if (!resp.ok) {
            const err = await resp.json();
            throw new Error(err.error || 'Generation failed');
        }

        const data = await resp.json();
        if (data.chat_history) {
            this.chatHistories[imageId] = data.chat_history;
        }

        // Update cache (including after regeneration with notes)
        const img = this.images.find(i => i.image_id === imageId);
        if (img && img.content_hash && this.documentHash) {
            const cacheKey = img.content_hash + '_' + this.documentHash;
            await this.setCached(cacheKey, data);
        }

        return data;
    },

    // ─── Screen 3: Review ───

    updateFilteredIndices() {
        this.filteredIndices = [];
        for (let i = 0; i < this.images.length; i++) {
            const img = this.images[i];
            const status = this.statuses[img.image_id] || 'pending';
            const alt = this.altTexts[img.image_id];
            const hasWarnings = alt && alt.warnings && alt.warnings.some(w => w.severity === 'high' || w.severity === 'medium');

            switch (this.currentFilter) {
                case 'all': this.filteredIndices.push(i); break;
                case 'pending': if (status === 'pending') this.filteredIndices.push(i); break;
                case 'accepted': if (status === 'accepted') this.filteredIndices.push(i); break;
                case 'skipped': if (status === 'skipped') this.filteredIndices.push(i); break;
                case 'warnings': if (hasWarnings) this.filteredIndices.push(i); break;
            }
        }
    },

    setFilter(filter) {
        this.currentFilter = filter;
        document.querySelectorAll('.filter-btn').forEach(btn => {
            btn.classList.toggle('active', btn.dataset.filter === filter);
        });
        this.updateFilteredIndices();
        if (this.filteredIndices.length > 0) {
            this.currentIndex = this.filteredIndices[0];
            this.renderReview();
        }
    },

    renderReview() {
        if (this.images.length === 0) return;

        const img = this.images[this.currentIndex];
        const alt = this.altTexts[img.image_id] || {};
        const status = this.statuses[img.image_id] || 'pending';

        // Progress
        const accepted = Object.values(this.statuses).filter(s => s === 'accepted').length;
        const skipped = Object.values(this.statuses).filter(s => s === 'skipped').length;
        const total = this.images.length;
        document.getElementById('review-progress').textContent =
            `${accepted} accepted, ${skipped} skipped, ${total - accepted - skipped} remaining`;

        // Image info
        document.getElementById('image-info').textContent =
            `Page ${img.page_number} | ${img.width}×${img.height}px | ${img.image_id}`;

        // Image preview
        document.getElementById('preview-image').src =
            `/api/image/${this.sessionId}/${img.image_id}`;

        // Confidence badge
        const badge = document.getElementById('confidence-badge');
        const conf = alt.confidence || 0;
        badge.textContent = `AI Confidence: ${Math.round(conf * 100)}%`;
        badge.className = 'text-xs font-medium px-2 py-1 rounded-full ' +
            (conf >= 0.8 ? 'confidence-high' : conf >= 0.6 ? 'confidence-medium' : 'confidence-low');

        // Type badge
        document.getElementById('type-badge').textContent = alt.detected_type || 'general';

        // Summary and alt-text fields
        document.getElementById('summary-field').value = alt.summary || '';
        document.getElementById('alt-text-field').value = alt.alt_text || '';

        // Warnings
        this.renderWarnings(alt.warnings || []);

        // Chat history
        this.renderChatHistory(img.image_id);

        // Navigation buttons
        const posInFiltered = this.filteredIndices.indexOf(this.currentIndex);
        document.getElementById('btn-prev').disabled = posInFiltered <= 0;

        // Check if this is the last pending image
        const pendingCount = Object.values(this.statuses).filter(s => s === 'pending').length;
        const isLastPending = pendingCount <= 1 && status === 'pending';
        const allReviewed = pendingCount === 0;

        // Swap Accept button to Finish when this is the last one
        const btnAccept = document.getElementById('btn-accept');
        if (isLastPending) {
            btnAccept.textContent = 'Finish & Generate PDF';
            btnAccept.className = 'bg-green-600 text-white px-6 py-2 rounded-md text-sm font-medium hover:bg-green-700';
        } else {
            btnAccept.innerHTML = 'Accept &amp; Next &rarr;';
            btnAccept.className = 'bg-blue-600 text-white px-6 py-2 rounded-md text-sm font-medium hover:bg-blue-700';
        }

        // Finish button in header
        document.getElementById('btn-finish').disabled = !allReviewed;

        // Thumbnails
        this.renderThumbnails();

        // Clear regen notes
        document.getElementById('regen-notes').value = '';
    },

    renderWarnings(warnings) {
        const container = document.getElementById('warnings-container');
        if (!warnings || warnings.length === 0) {
            container.classList.add('hidden');
            return;
        }
        container.classList.remove('hidden');
        container.innerHTML = warnings.map(w => `
            <div class="warning-banner ${w.severity}">
                <span class="font-medium shrink-0">${w.severity === 'high' ? '⚠' : w.severity === 'medium' ? '⚡' : 'ℹ'}</span>
                <span>${this.escapeHtml(w.message)}</span>
            </div>
        `).join('');
    },

    // ─── Revert to Original ───

    revertToOriginal() {
        const img = this.images[this.currentIndex];
        const original = this.originalAltTexts[img.image_id];
        if (!original) return;

        document.getElementById('alt-text-field').value = original.alt_text;
        document.getElementById('summary-field').value = original.summary;

        if (this.altTexts[img.image_id]) {
            this.altTexts[img.image_id].alt_text = original.alt_text;
            this.altTexts[img.image_id].summary = original.summary;
        }

        this.saveState();
    },

    renderChatHistory(imageId) {
        const history = this.chatHistories[imageId] || [];
        const container = document.getElementById('chat-history');
        const messages = document.getElementById('chat-messages');

        if (history.length === 0) {
            container.classList.add('hidden');
            return;
        }
        container.classList.remove('hidden');
        messages.innerHTML = history.map((note, i) =>
            `<div class="bg-white dark:bg-gray-800 rounded px-2 py-1 border border-gray-200 dark:border-gray-700 dark:text-gray-300">
                <span class="text-gray-500 dark:text-gray-400">${i + 1}.</span> ${this.escapeHtml(note)}
            </div>`
        ).join('');
    },

    renderThumbnails() {
        const strip = document.getElementById('thumbnail-strip');
        strip.innerHTML = '';

        this.images.forEach((img, i) => {
            const status = this.statuses[img.image_id] || 'pending';
            const alt = this.altTexts[img.image_id] || {};
            const hasWarnings = alt.warnings && alt.warnings.some(w => w.severity === 'high');

            // Check if this image passes the current filter
            const inFilter = this.filteredIndices.includes(i);

            const div = document.createElement('div');
            div.className = `thumbnail ${i === this.currentIndex ? 'current' : ''} ${status} ${hasWarnings ? 'has-warnings' : ''} ${!inFilter ? 'opacity-30' : ''}`;
            div.onclick = () => { this.currentIndex = i; this.renderReview(); };

            const imgEl = document.createElement('img');
            imgEl.src = `/api/image/${this.sessionId}/${img.image_id}`;
            imgEl.loading = 'lazy';
            div.appendChild(imgEl);

            // Status icon
            if (status === 'accepted' || status === 'skipped' || hasWarnings) {
                const icon = document.createElement('div');
                icon.className = `status-icon ${status === 'accepted' ? 'accepted' : status === 'skipped' ? 'skipped' : 'warning'}`;
                icon.textContent = status === 'accepted' ? '✓' : status === 'skipped' ? '—' : '!';
                div.appendChild(icon);
            }

            strip.appendChild(div);
        });
    },

    // ─── Review Actions ───

    async acceptAndNext() {
        const img = this.images[this.currentIndex];
        const altText = document.getElementById('alt-text-field').value;
        const summary = document.getElementById('summary-field').value;

        // Check if this is the last pending image before accepting
        const pendingCount = Object.values(this.statuses).filter(s => s === 'pending').length;
        const isLast = pendingCount <= 1 && (this.statuses[img.image_id] || 'pending') === 'pending';

        await this.saveAltText(img.image_id, altText, summary, 'accepted');

        this.statuses[img.image_id] = 'accepted';
        if (this.altTexts[img.image_id]) {
            this.altTexts[img.image_id].alt_text = altText;
            this.altTexts[img.image_id].summary = summary;
        }

        await this.saveState();

        if (isLast) {
            this.finishReview();
        } else {
            this.moveToNext();
        }
    },

    async skipImage() {
        const img = this.images[this.currentIndex];
        const groupCount = img.group_count || 1;

        let skipGroup = false;
        if (groupCount > 1 && img.group_id) {
            skipGroup = confirm(`This image appears ${groupCount} times. Skip all ${groupCount} occurrences?`);
        }

        const resp = await this.saveAltText(img.image_id, '', '', 'skipped', skipGroup);

        this.statuses[img.image_id] = 'skipped';
        if (resp && resp.skipped_ids) {
            resp.skipped_ids.forEach(id => { this.statuses[id] = 'skipped'; });
        }

        await this.saveState();
        this.moveToNext();
    },

    moveToNext() {
        this.updateFilteredIndices();
        const posInFiltered = this.filteredIndices.indexOf(this.currentIndex);

        // Find the next image in the filtered list that isn't already reviewed
        // (handles group-skip where multiple consecutive images get skipped at once)
        for (let j = posInFiltered + 1; j < this.filteredIndices.length; j++) {
            const nextIdx = this.filteredIndices[j];
            const nextImg = this.images[nextIdx];
            const nextStatus = this.statuses[nextImg.image_id] || 'pending';
            if (nextStatus === 'pending') {
                this.currentIndex = nextIdx;
                this.renderReview();
                return;
            }
        }

        // No pending images ahead — just move to the next one in list (or stay)
        if (posInFiltered < this.filteredIndices.length - 1) {
            this.currentIndex = this.filteredIndices[posInFiltered + 1];
        }
        this.renderReview();
    },

    prevImage() {
        this.updateFilteredIndices();
        const posInFiltered = this.filteredIndices.indexOf(this.currentIndex);
        if (posInFiltered > 0) {
            this.currentIndex = this.filteredIndices[posInFiltered - 1];
        }
        this.renderReview();
    },

    async regenerate() {
        const img = this.images[this.currentIndex];
        const note = document.getElementById('regen-notes').value.trim();
        if (!note) return;

        // Show spinner
        document.getElementById('generating-spinner').classList.remove('hidden');
        document.getElementById('btn-regenerate').disabled = true;

        try {
            const result = await this.callGenerateAltText(img.image_id, note);
            this.altTexts[img.image_id] = result;
            this.originalAltTexts[img.image_id] = { alt_text: result.alt_text, summary: result.summary };
            await this.saveState();
            this.renderReview();
        } catch (err) {
            alert(`Regeneration failed: ${err.message}`);
        } finally {
            document.getElementById('generating-spinner').classList.add('hidden');
            document.getElementById('btn-regenerate').disabled = false;
        }
    },

    async saveAltText(imageId, altText, summary, status, skipGroup = false) {
        const resp = await fetch('/api/save-alt-text', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                session_id: this.sessionId,
                image_id: imageId,
                alt_text: altText,
                summary: summary,
                status: status,
                skip_group: skipGroup,
            }),
        });
        return await resp.json();
    },

    // ─── Screen 4: Download ───

    finishReview() {
        this.showScreen('download');
        this.renderDownloadSummary();
    },

    renderDownloadSummary() {
        const tbody = document.getElementById('summary-table-body');
        tbody.innerHTML = '';

        let unresolvedCount = 0;

        this.images.forEach((img, i) => {
            const status = this.statuses[img.image_id] || 'pending';
            const alt = this.altTexts[img.image_id] || {};
            const hasHighWarnings = alt.warnings && alt.warnings.some(w => w.severity === 'high');

            if (hasHighWarnings && status === 'accepted') unresolvedCount++;

            const tr = document.createElement('tr');
            tr.className = `border-b dark:border-gray-700 ${hasHighWarnings ? 'has-warning' : ''}`;

            tr.innerHTML = `
                <td class="px-4 py-2">
                    <img src="/api/image/${this.sessionId}/${img.image_id}" class="w-12 h-12 object-cover rounded" loading="lazy">
                </td>
                <td class="px-4 py-2 text-gray-700 dark:text-gray-300">${img.page_number}</td>
                <td class="px-4 py-2">
                    <span class="text-xs font-medium px-2 py-0.5 rounded-full ${
                        status === 'accepted' ? 'bg-green-100 dark:bg-green-900/40 text-green-700 dark:text-green-300' :
                        status === 'skipped' ? 'bg-gray-100 dark:bg-gray-700 text-gray-600 dark:text-gray-400' :
                        'bg-yellow-100 dark:bg-yellow-900/40 text-yellow-700 dark:text-yellow-300'
                    }">${status}</span>
                    ${hasHighWarnings ? '<span class="text-xs text-amber-600 dark:text-amber-400 ml-1">⚠</span>' : ''}
                </td>
                <td class="px-4 py-2 text-xs text-gray-600 dark:text-gray-400 max-w-xs truncate">${this.escapeHtml((alt.summary || alt.alt_text || '—').substring(0, 100))}</td>
                <td class="px-4 py-2">
                    <button onclick="app.currentIndex = ${i}; app.showScreen('review'); app.renderReview();"
                        class="text-xs text-blue-600 dark:text-blue-400 hover:text-blue-800 dark:hover:text-blue-300">Edit</button>
                </td>
            `;
            tbody.appendChild(tr);
        });

        // Show unresolved warnings banner
        const banner = document.getElementById('unresolved-warnings');
        if (unresolvedCount > 0) {
            banner.classList.remove('hidden');
            banner.textContent = `${unresolvedCount} image(s) have unresolved high-severity warnings. You can still download, but the alt-text may contain placeholder brackets.`;
        } else {
            banner.classList.add('hidden');
        }
    },

    async downloadPdf() {
        const btn = document.getElementById('btn-download');
        const statusEl = document.getElementById('download-status');
        btn.disabled = true;
        statusEl.classList.remove('hidden');
        statusEl.textContent = 'Generating accessible PDF...';
        statusEl.className = 'mt-4 text-sm text-blue-600';

        try {
            const resp = await fetch('/api/download', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ session_id: this.sessionId }),
            });

            if (!resp.ok) {
                const err = await resp.json();
                throw new Error(err.error || 'Download failed');
            }

            const blob = await resp.blob();
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = 'accessible.pdf';
            a.click();
            URL.revokeObjectURL(url);

            statusEl.textContent = 'Download complete!';
            statusEl.className = 'mt-4 text-sm text-green-600';
        } catch (err) {
            statusEl.textContent = `Error: ${err.message}`;
            statusEl.className = 'mt-4 text-sm text-red-600';
        } finally {
            btn.disabled = false;
        }
    },

    startOver() {
        this.sessionId = null;
        this.documentHash = null;
        this.images = [];
        this.altTexts = {};
        this.statuses = {};
        this.chatHistories = {};
        this.originalAltTexts = {};
        this.currentIndex = 0;
        this.currentFilter = 'all';
        this.clearState();
        document.getElementById('file-input').value = '';
        document.getElementById('upload-error').classList.add('hidden');
        this.showScreen('upload');
    },

    // ─── Utilities ───

    escapeHtml(str) {
        const div = document.createElement('div');
        div.textContent = str;
        return div.innerHTML;
    },
};

// Initialize on load
document.addEventListener('DOMContentLoaded', () => app.init());
