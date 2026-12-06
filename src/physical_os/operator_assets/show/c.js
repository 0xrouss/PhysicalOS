// Variant C, "Mission control": the camera large, the plugged-in devices with their actions,
// the voice timeline and the active rules, with a banner when a rule fires.
(() => {
    const { el, $, image } = window.Show;
    const W = 1160, H = 590;
    const known = new Set();
    let counts = null;
    let photoSig = null;
    const sigs = {};
    const time = t => new Date(t).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

    async function drawPhoto(photo) {
        const sig = photo ? photo.evidence : 'none';
        if (sig === photoSig) return;
        const first = photoSig !== null;
        photoSig = sig;
        $('#frame-empty').hidden = !!photo;
        const canvas = $('#photo');
        canvas.width = W; canvas.height = H;
        const ctx = canvas.getContext('2d');
        if (!photo) return ctx.clearRect(0, 0, W, H);
        let img;
        try { img = await image(photo.evidence); } catch (error) { $('#frame-empty').hidden = false; return; }
        const scale = Math.max(W / img.naturalWidth, H / img.naturalHeight);
        const w = img.naturalWidth * scale, h = img.naturalHeight * scale, x = (W - w) / 2, y = (H - h) / 2;
        ctx.drawImage(img, x, y, w, h);
        ctx.lineWidth = 4; ctx.font = '600 22px Inter, sans-serif';
        for (const box of photo.boxes || []) {
            if (![box.x, box.y, box.w, box.h].every(Number.isFinite)) continue;
            const bx = x + box.x * scale, by = y + box.y * scale;
            ctx.strokeStyle = '#5EE6A0'; ctx.strokeRect(bx, by, box.w * scale, box.h * scale);
            const text = `${box.label}${Number.isFinite(box.score) ? `  ${Math.round(box.score * 100)}%` : ''}`;
            const ly = by - 36 < 70 ? by : by - 36;
            ctx.fillStyle = '#5EE6A0'; ctx.fillRect(bx - 2, ly, ctx.measureText(text).width + 22, 34);
            ctx.fillStyle = '#141416'; ctx.fillText(text, bx + 9, ly + 25);
        }
        if (first) { const frame = $('#frame'); frame.classList.remove('fresh'); void frame.offsetWidth; frame.classList.add('fresh'); }
    }

    function render(m) {
        $('#clock').textContent = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
        const next = { tools: m.tools.length, devices: m.devices.filter(d => d.online).length, actions: m.capabilities };
        for (const key of Object.keys(next)) {
            const b = $(`#n-${key}`);
            if (counts && counts[key] !== next[key]) { b.classList.remove('bump'); void b.offsetWidth; b.classList.add('bump'); }
            b.textContent = next[key];
        }
        counts = next;

        // Camera.
        const turn = m.turns[m.turns.length - 1];
        drawPhoto(m.photo);
        $('#camera-sub').textContent = m.photo ? `${m.photo.device} · ${window.Show.ago(m.now - m.photo.at)}` : '';
        const answer = m.photo?.answer || (turn && turn.evidence === m.photo?.evidence ? turn.reply : '');
        const answerSig = answer;
        if (sigs.answer !== answerSig) {
            sigs.answer = answerSig;
            $('#answer').replaceChildren(...(answer ? [el('small', { text: 'OpenClaw' }), answer] : []));
        }

        // Devices.
        const hot = m.lastOp && m.lastOp.age < 9000 ? m.lastOp : null;
        const devSig = JSON.stringify(m.devices.map(d => [d.id, d.online, d.fresh, d.actions.length, hot?.device_id === d.id && hot.capability])) + (m.arrival?.stages.map(s => s.done).join() || '');
        $('#devices-sub').textContent = `${m.devices.length} connected`;
        if (sigs.devices !== devSig) {
            sigs.devices = devSig;
            const list = $('#device-list');
            if (!m.devices.length) {
                list.replaceChildren(el('div', { class: 'empty-devices' }, el('div', {}, el('b', { text: 'Plug in a device' }), el('span', { text: 'It appears here with everything it can do.' }))));
            } else {
                list.replaceChildren(...[...m.devices].sort((a, b) => (b.fresh ? 1 : 0) - (a.fresh ? 1 : 0)).slice(0, 3).map(d => {
                    const arriving = d.fresh && m.arrival?.device?.id === d.id;
                    const node = el('div', { class: `device${d.fresh ? ' fresh' : ''}${d.online ? '' : ' offline'}${known.has(d.id) ? '' : ' enter'}` },
                        el('div', { class: 'row' }, el('span', { class: 'kind', text: d.kind }), d.fresh ? el('span', { class: 'tag', text: 'NEW' }) : null),
                        el('div', { class: 'name', text: d.name }),
                        arriving ? el('div', { class: 'steps' }, ...m.arrival.stages.map(s => el('span', { class: s.done ? 'done' : '', text: s.label }))) : null,
                        el('div', { class: 'acts' }, ...d.actions.slice(0, 5).map(a => el('span', { class: hot?.device_id === d.id && hot.capability === a.name ? 'hot' : '', text: a.label })),
                           ...(d.actions.length > 5 ? [el('span', { text: `+${d.actions.length - 5}` })] : [])));
                    known.add(d.id);
                    return node;
                }), ...(m.devices.length > 3 ? [el('div', { class: 'more-devices', text: `+${m.devices.length - 3} more plugged in` })] : []));
            }
        }

        // Voice timeline: newest first.
        const turns = m.turns.slice(-2).reverse();
        const voiceSig = turns.map(t => `${t.id}${t.reply}${t.calls.map(c => c.state)}`).join('|');
        if (sigs.voice !== voiceSig) {
            const before = sigs.voice || '';
            sigs.voice = voiceSig;
            $('#timeline').replaceChildren(...(turns.length ? turns.map((t, i) => {
                const call = t.calls[0];
                return el('div', { class: `turn${i === 0 ? ' latest' : ''}${before && !before.includes(t.id) ? ' enter' : ''}` },
                    el('div', { class: 't', text: time(t.at) }), el('div', { class: 'said', text: t.said ? `“${t.said}”` : '…' }),
                    call ? el('div', { class: 'did' }, el('code', { text: 'physical_execute' }), el('span', { text: `${call.device} · ${call.label}` })) : null,
                    t.reply ? el('div', { class: 'reply', text: t.reply }) : null);
            }) : [el('div', { class: 'empty-line', text: 'Say “what do you see?” to start.' })]));
        }

        // Rules and the latest firing.
        const ruleSig = JSON.stringify([m.rules, m.alerts[0]?.id]);
        if (sigs.rules !== ruleSig) {
            sigs.rules = ruleSig;
            const items = m.rules.map(r => el('div', { class: 'rule' },
                el('div', {}, el('span', { class: 'w', text: 'WHEN' }), `${r.when.what}`, r.when.who ? el('span', { style: 'color:var(--fg-3)', text: ` · ${r.when.who}` }) : null),
                el('div', {}, el('span', { class: 'd', text: 'THEN' }), r.then.map(t => t.who ? `${t.label} · ${t.who}` : t.label).join(', ')),
                el('div', { class: 'meta', text: r.ready ? 'watching' : 'starting' })));
            const fired = m.alerts.slice(0, Math.max(0, 2 - items.length)).map(a => el('div', { class: 'rule fired' },
                el('div', {}, el('span', { class: 'w', text: 'WHEN' }), a.when.what || 'condition met'),
                el('div', {}, el('span', { class: 'd', text: 'THEN' }), a.then.map(t => t.label).join(', ')),
                el('div', { class: 'meta', text: `fired ${window.Show.ago(a.age)}` })));
            const all = [...items, ...fired];
            $('#rule-list').replaceChildren(...(all.length ? all : [el('div', { class: 'empty-line', text: 'Say “tell me when a person appears”.' })]));
        }
        const alert = m.alerts[0];
        const banner = $('#alert');
        if (alert && alert.age < 10000) {
            if (banner.dataset.id !== String(alert.id)) {
                banner.dataset.id = alert.id;
                banner.replaceChildren(el('span', { class: 'k', text: 'RULE FIRED' }),
                    el('div', { class: 'txt' }, `${alert.when.what || 'Condition met'} `, el('span', { text: `→ ${alert.then.map(t => t.label).join(', ')}` })));
            }
            banner.hidden = false;
        } else banner.hidden = true;
    }

    window.Show.start(render);
})();
