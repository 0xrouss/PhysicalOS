// Variant A, "The body": the PhysicalOS cube in the middle, every device wired to it with its
// actions on the card. The MCP tools counter stays at four while devices and actions grow.
(() => {
    const { el, $, CUBE } = window.Show;
    const SLOTS = [[130, 170], [1410, 170], [1410, 510], [130, 510], [560, 140], [990, 140]];
    const CENTER = [960, 470];
    const cards = new Map();
    let counts = null;
    let lastTurn = null;
    let lastBeat = 0;

    $('#cube').innerHTML = CUBE;

    function card(device) {
        const node = el('article', { class: 'node enter' },
            el('div', { class: 'kind' }, el('span', { class: 'live-dot' }), el('span', { class: 'kind-label' }), el('span', { class: 'new', text: 'NEW' })),
            el('div', { class: 'name' }), el('div', { class: 'meta' }), el('div', { class: 'chips' }), el('div', { class: 'stages' }));
        $('#nodes').append(node);
        setTimeout(() => node.classList.remove('enter'), 1500);
        return { node, wire: null, born: performance.now() };
    }

    function anchor(slot) {
        const [x, y] = slot;
        const left = x < CENTER[0];
        return { from: [CENTER[0] + (left ? -100 : 100), CENTER[1] - 14], to: [left ? x + 380 : x, y + 70] };
    }
    function path({ from, to }) {
        const mid = (from[0] + to[0]) / 2;
        return `M${from[0]},${from[1]} C${mid},${from[1]} ${mid},${to[1]} ${to[0]},${to[1]}`;
    }

    function render(m) {
        const devices = m.devices.slice(0, SLOTS.length);
        $('#empty').hidden = devices.length > 0;
        const hot = m.lastOp && m.lastOp.age < 9000 ? m.lastOp : null;

        // Cards.
        const seen = new Set();
        devices.forEach((device, i) => {
            seen.add(device.id);
            let entry = cards.get(device.id);
            if (!entry) cards.set(device.id, entry = card(device));
            const { node } = entry;
            const [x, y] = SLOTS[i];
            node.style.left = `${x}px`; node.style.top = `${y}px`;
            node.classList.toggle('fresh', !!device.fresh);
            node.classList.toggle('offline', !device.online);
            node.querySelector('.kind-label').textContent = device.kind;
            node.querySelector('.new').hidden = !device.fresh;
            node.querySelector('.name').textContent = device.name;
            const meta = [device.hardware && device.hardware !== device.name ? device.hardware : '', device.transport ? { usb: 'USB', serial: 'USB', network: 'Network', wifi: 'Wi-Fi', lan: 'Network', host: 'This computer' }[device.transport] || device.transport : '',
                          device.online ? '' : 'Unplugged', device.simulated ? 'Simulated' : ''].filter(Boolean);
            node.querySelector('.meta').textContent = meta.join(' · ');
            const chips = node.querySelector('.chips');
            const shown = device.actions.slice(0, 4);
            const key = shown.map(a => a.label).join('|') + (hot?.device_id === device.id ? hot.capability : '');
            if (chips.dataset.key !== key) {
                chips.dataset.key = key;
                chips.replaceChildren(...shown.map((a, j) => el('span', { class: `chip${hot?.device_id === device.id && hot.capability === a.name ? ' hot' : ''}`, style: `animation-delay:${0.35 + j * 0.08}s`, text: a.label })),
                    ...(device.actions.length > 4 ? [el('span', { class: 'chip more', text: `+${device.actions.length - 4} more` })] : []));
            }
            const stages = node.querySelector('.stages');
            const arriving = m.arrival && m.arrival.device?.id === device.id && device.fresh;
            stages.hidden = !arriving;
            if (arriving) stages.replaceChildren(...m.arrival.stages.map(s => el('span', { class: s.done ? 'done' : '', text: s.label })));
        });
        for (const [id, entry] of cards) {
            if (!seen.has(id)) { entry.node.remove(); cards.delete(id); }
        }

        // Wires: one quiet line and one flowing line per device, drawn in when the device arrives.
        const svg = $('#wires');
        const ns = 'http://www.w3.org/2000/svg';
        const parts = [];
        devices.forEach((device, i) => {
            const d = path(anchor(SLOTS[i]));
            const fresh = performance.now() - cards.get(device.id).born < 1200;
            const base = document.createElementNS(ns, 'path');
            base.setAttribute('d', d); base.setAttribute('class', `wire${device.online ? '' : ' off'}${fresh ? ' draw' : ''}`);
            parts.push(base);
            if (device.online) {
                const flow = document.createElementNS(ns, 'path');
                flow.setAttribute('d', d); flow.setAttribute('class', 'wire flow');
                if (fresh) flow.style.animationDelay = '1s';
                parts.push(flow);
            }
        });
        const signature = devices.map((d, i) => `${d.id}:${i}:${d.online}`).join(',');
        if (svg.dataset.sig !== signature) { svg.dataset.sig = signature; svg.replaceChildren(...parts); }

        // Tools: always the same four; the one OpenClaw just used lights up.
        const tools = $('#tools');
        const lit = hot ? 'physical_execute' : m.alerts[0]?.age < 9000 ? 'physical_when' : null;
        const toolKey = m.tools.join('|') + lit;
        if (tools.dataset.key !== toolKey) {
            tools.dataset.key = toolKey;
            tools.replaceChildren(...m.tools.map(name => el('div', { class: `tool${name === lit ? ' hot' : ''}`, text: name })));
        }
        if (hot && hot.age < 3000 && performance.now() - lastBeat > 3000) {
            lastBeat = performance.now();
            const cube = $('#cube'); cube.classList.remove('beat'); void cube.offsetWidth; cube.classList.add('beat');
        }

        // Counters.
        const next = { tools: m.tools.length, devices: m.devices.filter(d => d.online).length, actions: m.capabilities };
        for (const [key, id] of [['tools', '#n-tools'], ['devices', '#n-devices'], ['actions', '#n-actions']]) {
            const node = $(id);
            if (counts && counts[key] !== next[key]) { node.classList.remove('bump'); void node.offsetWidth; node.classList.add('bump'); }
            node.textContent = next[key];
        }
        counts = next;

        // The latest thing someone said, and what OpenClaw did with it.
        const turn = m.turns[m.turns.length - 1];
        const voice = $('#voice');
        if (!turn) { voice.replaceChildren(); return; }
        const sig = `${turn.id}|${turn.reply}|${turn.calls.map(c => c.state).join()}`;
        if (sig === lastTurn) return;
        const isNew = !lastTurn || !lastTurn.startsWith(turn.id);
        lastTurn = sig;
        const call = turn.calls[0];
        voice.replaceChildren(...[
            el('div', { class: 'who', text: 'You said' }),
            turn.said ? el('div', { class: 'said', text: `“${turn.said}”` }) : null,
            call ? el('div', { class: 'did' }, el('code', { text: 'physical_execute' }), el('span', { text: `${call.device} · ${call.label}` })) : null,
            turn.reply ? el('div', { class: 'reply', text: turn.reply }) : null].filter(Boolean));
        if (isNew) { voice.classList.remove('enter'); void voice.offsetWidth; voice.classList.add('enter'); }
    }

    window.Show.start(render);
})();
