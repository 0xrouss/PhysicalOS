// Variant B, "Cinematic": one thing at a time, full screen. A new device takes over the stage
// while it walks Connected → Identified → Learned → Online; otherwise the latest conversation plays
// as subtitles over the photo it produced. Keys 1/2/3 pin a scene, 0 returns to automatic.
(() => {
    const { el, $, CUBE, image } = window.Show;
    const params = new URLSearchParams(location.search);
    let pinned = params.get('scene');
    let scene = null;
    let counts = null;
    const sigs = {};

    addEventListener('keydown', event => {
        const map = { 1: 'idle', 2: 'arrival', 3: 'voice', 0: null };
        if (event.key in map) { pinned = map[event.key]; sigs.force = Math.random(); }
    });

    function show(name) {
        if (scene === name) return;
        scene = name;
        for (const node of document.querySelectorAll('.scene')) node.classList.toggle('on', node.id === `scene-${name}`);
    }

    function tally(m) {
        const next = { tools: m.tools.length, devices: m.devices.filter(d => d.online).length, actions: m.capabilities };
        const node = $('#tally');
        if (!node.children.length) {
            node.append(el('span', { class: 'tools' }, el('b', { id: 't-tools' }), 'MCP tools'),
                        el('span', {}, el('b', { id: 't-devices' }), 'devices'),
                        el('span', {}, el('b', { id: 't-actions' }), 'actions'));
        }
        for (const key of Object.keys(next)) {
            const b = $(`#t-${key}`);
            if (counts && counts[key] !== next[key]) { b.classList.remove('bump'); void b.offsetWidth; b.classList.add('bump'); }
            b.textContent = next[key];
        }
        counts = next;
    }

    function idle(m) {
        const online = m.devices.filter(d => d.online);
        const sig = `${m.tools.length}|${online.map(d => d.name).join()}|${m.capabilities}`;
        if (sigs.idle === sig) return;
        sigs.idle = sig;
        const cube = el('div', { class: 'cube' }); cube.innerHTML = CUBE;
        const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
        $('#scene-idle').replaceChildren(el('div', { class: 'statement' }, cube,
            el('h1', {}, el('em', { text: plural(m.tools.length, 'tool', 'tools') }), '. Any hardware.'),
            online.length
                ? el('h2', { text: `${plural(online.length, 'device', 'devices')} plugged in · ${plural(m.capabilities, 'action', 'actions')} ready` })
                : el('h2', { text: 'Plug in a device' }),
            online.length ? el('div', { class: 'roster' }, ...online.map(d => el('span', { text: `${d.name} · ${d.kind}` })))
                          : el('div', { class: 'hint', text: 'It is discovered, identified and ready to use by voice.' })));
    }

    function arrival(m) {
        const a = m.arrival;
        if (!a) return;
        const sig = `${a.name}|${a.stages.map(s => s.done).join()}|${a.actions.length}`;
        if (sigs.arrival === sig) return;
        const first = !sigs.arrival || sigs.arrival.split('|')[0] !== a.name;
        sigs.arrival = sig;
        const t0 = a.stages[0].at || a.started;
        const current = a.stages.findIndex(s => !s.done);
        const node = el('div', { class: 'arrival' },
            el('div', { class: 'eyebrow' }, el('span', { class: 'live-dot' }), a.reached === 3 ? 'Online' : 'New device plugged in'),
            el('h1', { class: a.name.length > 12 ? 'long' : '', text: a.name }),
            el('div', { class: 'sub', text: [a.kind, a.hardware && a.hardware !== a.name ? a.hardware : '', a.learned ? 'learned by OpenClaw' : ''].filter(Boolean).join(' · ') }),
            el('div', { class: 'track' }, ...a.stages.map((s, i) => el('div', { class: `step${s.done ? ' done' : ''}${i === current ? ' current' : ''}` },
                el('div', { class: 'dot' }), el('div', { class: 'label', text: s.label === 'Learned' && !a.learned ? 'Ready' : s.label }),
                el('div', { class: 'time', text: s.done && s.at && t0 ? `+${((s.at - t0) / 1000).toFixed(1)} s` : '' })))),
            a.reached === 3 && a.actions.length
                ? el('div', { class: 'unlocked' }, el('span', { class: 'k', text: 'Now OpenClaw can' }),
                     ...a.actions.slice(0, 8).map((x, i) => el('span', { class: 'a', style: `animation-delay:${i * 0.08}s`, text: x.label })))
                : null);
        const foot = el('div', { class: 'footnote' }, 'MCP tools before: ', el('b', { text: String(m.tools.length) }), ' · after: ', el('b', { text: String(m.tools.length) }));
        if (!first) node.querySelector('h1').style.animation = 'none';
        if (!first) node.querySelector('.sub').style.animation = 'none';
        node.append(foot);
        $('#scene-arrival').replaceChildren(node);
    }

    async function photo(evidence, boxes) {
        const canvas = $('#photo');
        const backdrop = $('#backdrop');
        if (!evidence) { backdrop.classList.add('empty'); canvas.getContext('2d').clearRect(0, 0, canvas.width, canvas.height); return; }
        let img;
        try { img = await image(evidence); } catch (error) { backdrop.classList.add('empty'); return; }
        backdrop.classList.remove('empty');
        canvas.width = 1920; canvas.height = 1080;
        const ctx = canvas.getContext('2d');
        const scale = Math.max(1920 / img.naturalWidth, 1080 / img.naturalHeight);
        const w = img.naturalWidth * scale, h = img.naturalHeight * scale;
        const x = (1920 - w) / 2, y = (1080 - h) / 2 - 80;
        ctx.drawImage(img, x, y, w, h);
        ctx.lineWidth = 5; ctx.font = '600 30px Inter, sans-serif';
        for (const box of boxes || []) {
            if (![box.x, box.y, box.w, box.h].every(Number.isFinite)) continue;
            const bx = x + box.x * scale, by = y + box.y * scale, bw = box.w * scale, bh = box.h * scale;
            ctx.strokeStyle = '#5EE6A0'; ctx.strokeRect(bx, by, bw, bh);
            const text = `${box.label}${Number.isFinite(box.score) ? `  ${Math.round(box.score * 100)}%` : ''}`;
            const tw = ctx.measureText(text).width + 28;
            const ly = by - 48 < y + 140 ? by : by - 48;
            ctx.fillStyle = '#5EE6A0'; ctx.fillRect(bx - 2.5, ly, tw, 46);
            ctx.fillStyle = '#0b0b0c'; ctx.fillText(text, bx + 12, ly + 34);
        }
    }

    function voice(m) {
        const turn = m.turns[m.turns.length - 1];
        if (!turn) return;
        const evidence = turn.evidence || null;
        const sig = `${turn.id}|${turn.reply}|${turn.calls.map(c => c.state).join()}|${evidence}`;
        if (sigs.voice === sig) return;
        const first = !sigs.voice || !sigs.voice.startsWith(turn.id);
        sigs.voice = sig;
        photo(evidence, turn.boxes);
        const call = turn.calls[0];
        const lines = [
            el('div', { class: 'line' }, el('div', { class: 'who', text: 'You said' }), el('div', { class: 'said', text: `“${turn.said || '…'}”` })),
            call ? el('div', { class: 'did line', style: 'animation-delay:.25s' }, el('code', { text: 'physical_execute' }), el('span', { class: 'arrow', text: '→' }),
                      el('span', { text: `${call.device} · ${call.label}` }),
                      el('span', { class: 'state', text: { succeeded: 'done', failed: 'failed', accepted: 'running', dispatched: 'running' }[call.state] || call.state })) : null,
            turn.reply ? el('div', { class: 'reply line', style: 'animation-delay:.5s', text: turn.reply }) : null,
        ].filter(Boolean);
        if (!first) for (const line of lines) line.style.animation = 'none';
        $('#subtitles').replaceChildren(...lines);
    }

    function render(m) {
        tally(m);
        let want = pinned;
        if (!want) {
            const turn = m.turns[m.turns.length - 1];
            const arriving = m.arrival && m.arrival.age < 25000;
            const talking = turn && turn.age < 120000;
            if (arriving && (!talking || m.arrival.at > turn.at)) want = 'arrival';
            else if (talking) want = 'voice';
            else want = 'idle';
        }
        if (want === 'arrival' && !m.arrival) want = 'idle';
        if (want === 'voice' && !m.turns.length) want = 'idle';
        if (want === 'idle') idle(m);
        if (want === 'arrival') arrival(m);
        if (want === 'voice') voice(m);
        show(want);
    }

    window.Show.start(render);
})();
