/* GTA 6 Shorts Studio — minimal dark UI (transcript-first workflow). */
(() => {
    'use strict';

    const $ = (id) => document.getElementById(id);
    const els = {
        url: $('video-url'), saveDir: $('save-dir'), plan: $('plan-clips-btn'),
        exportBtn: $('export-selected-btn'), approve: $('clips-approved'),
        md: $('clips-md-preview'), tools: $('tools-status'),
        facecam: $('facecam-toggle'), burned: $('burned-toggle'), captions: $('captions-toggle'),
        regions: $('regions-list'), regionCount: $('region-count'),
        addRegion: $('add-region-btn'), clearAll: $('btn-clear-all'),
        queue: $('queue-list'), queueCount: $('queue-count'),
        statusText: $('status-text'), statusDot: $('status-dot'),
    };

    const state = { clips: [], captions: [], approved: false, busy: false };
    const LS_URL = 'gta6:url';
    const LS_DIR = 'gta6:dir';

    const pad = (n) => String(n).padStart(2, '0');
    const clock = (secs) => {
        const s = Math.max(0, Math.floor(Number(secs) || 0));
        return `${pad(Math.floor(s / 3600))}:${pad(Math.floor((s % 3600) / 60))}:${pad(s % 60)}`;
    };
    const status = (text, kind) => {
        els.statusText.textContent = text;
        els.statusDot.className = `dot ${kind || ''}`.trim();
    };
    const step = (n) => document.querySelectorAll('.step').forEach((el) =>
        el.classList.toggle('active', Number(el.dataset.step) === n));
    const api = async (url, body) => {
        const res = await fetch(url, body === undefined ? {} : {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
        });
        return res.json();
    };

    /* ---------- gate: nothing downloads until the plan is approved ---------- */
    function refreshGate() {
        const hasPlan = state.captions.length > 0;
        const unlocked = state.clips.length > 0 && (!hasPlan || state.approved);
        els.exportBtn.disabled = state.busy || !unlocked;
        els.exportBtn.title = unlocked ? '' : 'Approve clips.md first';
        els.addRegion.disabled = state.busy;
        els.clearAll.disabled = state.busy || state.clips.length === 0;
        els.regionCount.textContent = `${state.clips.filter((c) => c.enabled).length} selected`;
    }

    /* ---------- clips table ---------- */
    function renderClips() {
        if (!state.clips.length) {
            els.regions.innerHTML = '<tr><td colspan="6" class="empty">No clips planned yet.</td></tr>';
            refreshGate();
            return;
        }
        els.regions.innerHTML = '';
        state.clips.forEach((clip, i) => {
            const row = document.createElement('tr');
            row.className = clip.enabled ? '' : 'off';
            row.innerHTML = `
                <td><input type="checkbox" ${clip.enabled ? 'checked' : ''} aria-label="Include clip ${i + 1}"></td>
                <td><input class="title" value="${clip.title.replace(/"/g, '&quot;')}" aria-label="Clip title"></td>
                <td class="mono">${clock(clip.start)}</td>
                <td class="mono">${clock(clip.end)}</td>
                <td class="mono">${Math.round(clip.end - clip.start)}s</td>
                <td><button class="icon" title="Remove">✕</button></td>`;
            const [toggle] = row.querySelectorAll('input[type="checkbox"]');
            const title = row.querySelector('input.title');
            toggle.onchange = () => { clip.enabled = toggle.checked; renderClips(); };
            title.onchange = () => { clip.title = title.value.trim() || clip.title; clip.hook = clip.title; };
            row.querySelector('button.icon').onclick = () => {
                state.clips.splice(state.clips.indexOf(clip), 1);
                renderClips();
            };
            els.regions.appendChild(row);
        });
        refreshGate();
    }

    /* ---------- Step 1: plan from the transcript (no video download) ---------- */
    async function planClips(asrFallback = false) {
        const url = els.url.value.trim();
        if (!url) return els.url.focus();
        if (state.busy) return;
        state.busy = true;
        els.plan.disabled = true;
        els.plan.textContent = 'Planning…';
        status('Step 1: fetching captions (no download)…', 'busy');
        step(1);
        try {
            const data = await api('/api/clips/plan', { url, max_clips: 3, asr_fallback: asrFallback });
            if (data.error && !(data.candidates || []).length) {
                if (/no subtitles/i.test(data.error) && !data.asr_attempted &&
                    confirm('No caption track found.\n\nTranscribe with a small speech model instead?\nSlower, and uncertain words need a manual check.')) {
                    state.busy = false;
                    els.plan.disabled = false;
                    els.plan.textContent = 'Plan clips';
                    return planClips(true);
                }
                if (/no subtitles/i.test(data.error)) {
                    state.clips = [];
                    renderClips();
                    els.md.textContent = 'No captions or transcript for this video — nothing to plan.';
                }
                status(`Plan failed: ${data.error}`, 'error');
                return;
            }
            state.captions = data.captions || [];
            state.approved = false;
            els.approve.checked = false;
            state.clips = (data.candidates || []).map((c) => ({
                start: c.start, end: c.end, title: c.title, hook: c.title, rating: c.rating_stars,
                enabled: true,
            }));
            els.md.textContent = data.clips_md || 'No viable 30–55s moments in this video.';
            renderClips();
            step(2);
            status(`Planned ${state.clips.length} clip${state.clips.length === 1 ? '' : 's'} — review clips.md, then approve.`, 'busy');
        } catch (err) {
            status(`Plan failed: ${err.message}`, 'error');
        } finally {
            state.busy = false;
            els.plan.disabled = false;
            els.plan.textContent = 'Plan clips';
            refreshGate();
        }
    }

    /* ---------- Steps 3-5: export approved clips ---------- */
    async function exportClips() {
        const url = els.url.value.trim();
        const clips = state.clips.filter((c) => c.enabled);
        if (!url || !clips.length || state.busy) return;
        if (state.captions.length && !state.approved) {
            status('Approve clips.md before exporting.', 'error');
            return;
        }
        if (clips.length > 3 && !confirm(`${clips.length} clips selected — the default is 3.\n\nOK exports all, Cancel exports the first 3.`)) {
            clips.length = 3;
        }
        state.busy = true;
        refreshGate();
        step(3);
        status('Step 3: downloading sections only (≤1440p)…', 'busy');
        try {
            const data = await api('/api/clip', {
                url,
                save_dir: els.saveDir.value.trim(),
                regions: clips.map((c) => ({ start: c.start, end: c.end, label: c.title, hook: c.hook, enabled: true })),
                facecam: els.facecam.checked,
                burned_in: els.burned.checked,
                captions: els.captions.checked ? state.captions : [],
                title: `GTA 6 Shorts (${clips.length})`,
            });
            status(data.error ? `Export failed: ${data.error}` : 'Queued — render and QA follow automatically.', data.error ? 'error' : 'busy');
        } catch (err) {
            status(`Export failed: ${err.message}`, 'error');
        } finally {
            state.busy = false;
            refreshGate();
        }
    }

    /* ---------- queue (SSE) ---------- */
    function renderQueue(tasks) {
        if (!tasks.length) {
            els.queue.innerHTML = '<p class="empty">Nothing rendering.</p>';
            els.queueCount.textContent = 'idle';
            return;
        }
        const active = tasks.filter((t) => ['pending', 'downloading', 'clipping'].includes(t.status)).length;
        els.queueCount.textContent = active ? `${active} active` : 'idle';
        els.queue.innerHTML = tasks.map((t) => {
            const pct = Math.round(t.progress || 0);
            const delivered = (t.delivered || []).map((d) =>
                `<li><span>${d.filename}</span><em>${d.duration}s ${d.qa_passed ? '· QA ✓' : '· QA check'}</em></li>`).join('');
            return `<article class="job ${t.status}">
                <div class="job-top">
                    <strong>${t.title || 'Clip export'}</strong>
                    <span class="badge">${t.status}</span>
                    ${['pending', 'downloading', 'clipping'].includes(t.status)
                        ? `<button class="icon" data-cancel="${t.id}" title="Cancel">✕</button>`
                        : `<button class="icon" data-remove="${t.id}" title="Remove">✕</button>`}
                </div>
                <div class="bar"><i style="width:${pct}%"></i></div>
                <div class="job-meta"><span>${pct}%</span><span>${t.eta || ''}</span></div>
                ${t.error ? `<p class="err">${t.error}</p>` : ''}
                ${delivered ? `<ul class="files">${delivered}</ul>` : ''}
            </article>`;
        }).join('');
        if (tasks.some((t) => t.status === 'completed')) step(4);
    }

    function connectQueue() {
        const source = new EventSource('/api/stream');
        source.onmessage = (event) => {
            const msg = JSON.parse(event.data);
            if (msg.type === 'init') return renderQueue(msg.data);
            if (msg.type === 'task_update') return api('/api/queue').then(renderQueue);
        };
        source.onerror = () => status('Queue connection lost — retrying…', 'error');
    }

    /* ---------- wiring ---------- */
    els.plan.onclick = () => planClips(false);
    els.exportBtn.onclick = exportClips;
    els.approve.onchange = () => {
        state.approved = els.approve.checked;
        step(state.approved ? 3 : 2);
        status(state.approved ? 'Clips approved — export unlocked.' : 'Approval revoked.', state.approved ? '' : 'busy');
        refreshGate();
    };
    els.addRegion.onclick = () => {
        state.clips.push({ start: 0, end: 30, title: `Manual clip ${state.clips.length + 1}`, hook: '', enabled: true });
        renderClips();
    };
    els.clearAll.onclick = () => { state.clips = []; renderClips(); status('Cleared.'); };
    els.url.oninput = () => {
        els.plan.disabled = !els.url.value.trim();
        localStorage.setItem(LS_URL, els.url.value.trim());
    };
    els.saveDir.oninput = () => localStorage.setItem(LS_DIR, els.saveDir.value.trim());
    els.queue.onclick = (event) => {
        const { cancel, remove } = event.target.dataset;
        if (cancel) api('/api/cancel', { task_id: cancel });
        if (remove) api('/api/remove', { task_id: remove }).then(() => api('/api/queue').then(renderQueue));
    };

    /* ---------- boot ---------- */
    const boot = typeof window.APP_CONFIG === 'object' ? window.APP_CONFIG : {};
    els.url.value = localStorage.getItem(LS_URL) || '';
    els.saveDir.value = localStorage.getItem(LS_DIR) || boot.defaultSaveDir || '';
    els.plan.disabled = !els.url.value.trim();
    api('/api/tools/check').then((tools) => {
        const ok = Object.values(tools).every(Boolean);
        els.tools.textContent = Object.entries(tools).map(([name, has]) => `${name} ${has ? '✓' : '✗'}`).join('  ');
        els.tools.classList.toggle('bad', !ok);
        if (!ok) status('Missing tool — install what is marked ✗.', 'error');
    }).catch(() => { els.tools.textContent = 'tools unavailable'; });
    renderClips();
    connectQueue();
})();
