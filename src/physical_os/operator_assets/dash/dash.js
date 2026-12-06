// Operator dashboard: the body map (cube wired to every device, each with its actions), the result
// (photo, Live, detections), the conversation with OpenClaw, rules, activity and a STOP that is always there.
// Both layouts share this file; their HTML only arranges the panels.
(() => {
    const { el, $, CUBE, image, api, action, ago } = window.Show;
    const wide = document.body.dataset.map !== 'column';
    // The simple layout (/dashboard/1): big cards, three actions per device and the rest under More.
    const simple = document.body.dataset.simple === '1';
    const PRIMARY = ['vision.capture.v1', 'vision.preview.v1', 'vision.describe.v1', 'gesture:wave', 'arm.home.v1', 'arm.stop.v1', 'ui.display.v1'];
    const SHORT = { 'vision.describe.v1': 'Describe', 'ui.display.v1': 'Message', 'vision.capture.v1': 'Photo', 'vision.preview.v1': 'Live', 'arm.stop.v1': 'Stop', 'arm.home.v1': 'Home' };
    const cards = new Map();
    const pending = new Set();
    let M = null;
    let counts = null;
    let selected = null;        // operation the result panel shows
    let selectedAt = 0;
    let live = null;            // { deviceId, until, frame, detection }
    let bridgeOnline = null;
    let toastTimer = null;

    $('#cube').innerHTML = CUBE;
    const key = () => `dashboard-${crypto.randomUUID()}`;
    const secs = (a, b) => (a && b ? `${((Date.parse(b) - Date.parse(a)) / 1000).toFixed(1)} s` : '');
    const clock = iso => (iso ? new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '');
    const STATE = { accepted: 'Queued', dispatched: 'Running', acknowledged: 'Running', running: 'Running', succeeded: 'Done', failed: 'Failed', cancelled: 'Cancelled', expired: 'Timed out', rejected: 'Rejected' };
    const done = s => ['succeeded', 'failed', 'cancelled', 'expired', 'rejected'].includes(s);

    function toast(text, error = true) {
        const node = $('#toast');
        node.textContent = text; node.dataset.error = error ? '1' : ''; node.hidden = false;
        clearTimeout(toastTimer); toastTimer = setTimeout(() => { node.hidden = true; }, 4500);
    }

    // ---------- actions ----------
    const DEFAULTS = {
        'vision.capture.v1': {}, 'vision.detect.v1': { source: 'frame' }, 'vision.ocr.v1': { source: 'frame' },
        'vision.describe.v1': { question: '¿Qué ves?' }, 'vision.preview.v1': { seconds: 60 },
        'ui.display.v1': { text: 'Hola desde PhysicalOS' },
    };
    const SKIP = new Set(['ui.prompt.v1', 'ui.clear.v1', 'arm.gesture.v1', 'arm.record.v1', 'arm.replay.v1', 'arm.gesture_calibrate.v1']);
    function buttonsFor(device) {
        const out = [];
        for (const cap of device.raw?.capabilities || []) {
            if (SKIP.has(cap.name)) continue;
            let args = DEFAULTS[cap.name];
            if (!args) {
                const required = cap.input_schema?.required || [];
                if (required.length) continue;
                args = {};
            }
            out.push({ name: cap.name, label: action(cap.name), args, ready: cap.health === 'ready' && device.online });
        }
        const gesture = (device.raw?.capabilities || []).find(c => c.name === 'arm.gesture.v1');
        if (gesture) {
            const props = gesture.input_schema?.properties || {};
            const field = ['name', 'gesture', 'id'].find(k => props[k]?.enum) || Object.keys(props).find(k => props[k]?.enum);
            for (const name of field ? props[field].enum : []) {
                out.push({ name: 'arm.gesture.v1', label: action(name), args: { [field]: name }, ready: gesture.health === 'ready' && device.online, gesture: true });
            }
        }
        // Device-level actions first, then gestures; Stop for the arm lives in the global STOP too.
        return out;
    }
    async function run(device, capability, args, button) {
        if (button) { button.classList.add('running'); button.disabled = true; }
        try {
            // Detect and read text on a fresh photo, so the boxes are drawn on the very image they were found in.
            if ((capability === 'vision.detect.v1' || capability === 'vision.ocr.v1') && args.source === 'frame' && live?.deviceId !== device.id
                && (device.raw?.capabilities || []).some(c => c.name === 'vision.capture.v1' && c.health === 'ready')) {
                const shot = await api('/api/operator/invoke', { device_id: device.id, capability: 'vision.capture.v1', arguments: {}, idempotency_key: key() });
                selected = shot.operation_id; selectedAt = Date.now(); window.Show.refresh();
                const evidence = await evidenceOf(shot.operation_id);
                if (evidence) args = { source: 'evidence', evidence_id: evidence };
            }
            const result = await api('/api/operator/invoke', { device_id: device.id, capability, arguments: args, idempotency_key: key() });
            if (capability === 'vision.preview.v1') startLive(device.id);
            else if (!capability.startsWith('arm.') && !capability.startsWith('ui.')) {
                selected = result.operation_id; selectedAt = Date.now();
                if (capability === 'vision.detect.v1' && live?.deviceId === device.id) live.detectOp = result.operation_id;
            }
            pending.add(result.operation_id);
            window.Show.refresh();
        } catch (error) {
            const who = device.name || 'The device';
            toast(!simple ? `${action(capability)} did not run: ${error.message}`
                : /reserved|busy|conflict/i.test(error.message) ? `${who} is busy with something else. Try again in a moment.`
                : `${who} could not do that right now. Check it is connected and try again.`);
        } finally {
            if (button) setTimeout(() => { button.classList.remove('running'); button.disabled = false; }, 900);
        }
    }

    async function evidenceOf(operationId) {
        for (let i = 0; i < 40; i++) {
            const state = await api('/api/operator/state');
            const op = state.operations.find(o => o.operation_id === operationId);
            if (op && op.state === 'succeeded') return op.result?.evidence_id || op.result?.result?.evidence_id || null;
            if (op && done(op.state)) return null;
            await new Promise(resolve => setTimeout(resolve, 250));
        }
        return null;
    }

    // ---------- STOP ----------
    $('#stop').addEventListener('click', async () => {
        const jobs = [];
        for (const d of M?.devices || []) {
            if ((d.raw?.capabilities || []).some(c => c.name === 'arm.stop.v1')) {
                jobs.push(api('/api/operator/invoke', { device_id: d.id, capability: 'arm.stop.v1', arguments: {}, idempotency_key: key() }));
            }
        }
        for (const r of M?.rules || []) jobs.push(api(`/api/operator/rules/${encodeURIComponent(r.id)}`, undefined, 'DELETE'));
        stopLive();
        const results = await Promise.allSettled(jobs);
        const failed = results.filter(r => r.status === 'rejected').length;
        toast(failed ? `Stopped, but ${failed} request${failed > 1 ? 's' : ''} failed` : 'Stopped: arms halted, rules cancelled, Live closed', !!failed);
        window.Show.refresh();
    });

    // ---------- body map ----------
    // Each device is drawn as the model PhysicalOS mapped it to; the scan builds it when its card appears.
    function card(device) {
        const canvas = el('canvas', { class: 'model', 'aria-hidden': 'true' });
        const node = el('article', { class: 'node enter' }, canvas, el('div', { class: 'info' },
            el('div', { class: 'node-head' }, el('span', { class: 'dot' }), el('span', { class: 'kind' }), el('span', { class: 'tag' }), el('span', { class: 'since' })),
            el('div', { class: 'name' }), el('div', { class: 'meta' }), el('div', { class: 'stages' }), el('div', { class: 'acts' })));
        setTimeout(() => node.classList.remove('enter'), 1200);
        const model = window.Models.modelFor(device);
        return { node, born: performance.now(), view: new window.Models.View(canvas, model, { scan: true, joints: jointsOf(device) }), model };
    }
    function jointsOf(device) {
        const arm = M?.arms?.[device.id];
        if (!arm?.joints?.length) return null;
        return arm.joints.slice().sort((a, b) => String(a.joint_id).localeCompare(String(b.joint_id), undefined, { numeric: true })).map(j => j.position_rad);
    }
    // Hardware PhysicalOS can drive that is not plugged in: shown dim, without actions.
    const shelfViews = new Map();
    function renderShelf(m) {
        const shelf = $('#shelf');
        if (!shelf) return;
        const present = m.devices.map(d => `${d.raw?.adapter_kind || ''} ${d.hardware} ${d.name} ${d.id}`).join(' | ');
        const missing = window.Models.CATALOG.filter(item => !item.match.test(present));
        const sig = missing.map(item => item.name).join();
        if (shelf.dataset.sig === sig) return;
        shelf.dataset.sig = sig;
        shelfViews.forEach(v => v.destroy()); shelfViews.clear();
        shelf.replaceChildren(el('div', { class: 'shelf-k', text: 'Plug in to add' }), ...missing.map(item => {
            const canvas = el('canvas', { class: 'model', 'aria-hidden': 'true' });
            shelfViews.set(item.name, new window.Models.View(canvas, item.model, { dim: true }));
            return el('div', { class: 'ghost' }, canvas, el('div', {}, el('b', { text: item.name }), el('span', { text: `${item.note} · not connected` })));
        }));
        shelf.hidden = !missing.length;
    }
    function renderMap(m) {
        const cols = [$('#col-l'), $('#col-r')];
        const hot = m.lastOp && m.lastOp.age < 8000 && !done(m.lastOp.state) ? m.lastOp : (m.lastOp && m.lastOp.age < 4000 ? m.lastOp : null);
        const seen = new Set();
        m.devices.forEach((device, i) => {
            seen.add(device.id);
            let entry = cards.get(device.id);
            if (!entry) cards.set(device.id, entry = card(device));
            const col = wide ? cols[i % 2] : cols[0];
            if (entry.node.parentNode !== col || [...col.children].indexOf(entry.node) !== Math.floor(wide ? i / 2 : i)) col.append(entry.node);
            const { node } = entry;
            if (entry.model === 'arm') { const joints = jointsOf(device); if (joints) entry.view.setJoints(joints); }
            if (device.fresh && !entry.scanned) { entry.scanned = true; if (performance.now() - entry.born > 2500) entry.view.scan(); }
            node.classList.toggle('fresh', !!device.fresh);
            node.classList.toggle('offline', !device.online);
            node.querySelector('.kind').textContent = device.kind;
            const tag = node.querySelector('.tag');
            tag.textContent = device.fresh ? 'NEW' : device.simulated ? 'SIM' : '';
            tag.hidden = !tag.textContent;
            tag.className = `tag${device.fresh ? ' new' : ''}`;
            node.querySelector('.since').textContent = device.online ? (device.since ? `up ${ago(m.now - device.since).replace(' ago', '')}` : 'online') : 'offline';
            const nameEl = node.querySelector('.name');
            if (nameEl.dataset.name !== device.name) {
                nameEl.dataset.name = device.name;
                // Words never split at a hyphen: "B601-DM" stays on one line.
                if (simple) nameEl.replaceChildren(...device.name.split(' ').flatMap((w, i) => [i ? ' ' : '', el('span', { class: 'word', text: w })]));
                else nameEl.textContent = device.name;
            }
            const transport = { usb: 'USB', serial: 'USB serial', network: 'Network', wifi: 'Wi-Fi', lan: 'Network', host: 'This computer' }[device.transport] || device.transport;
            node.querySelector('.meta').textContent = [device.hardware && device.hardware !== device.name ? device.hardware : '', transport, `${device.actions.length} actions`].filter(Boolean).join(' · ');
            const stages = node.querySelector('.stages');
            const arriving = device.fresh && m.arrival?.device?.id === device.id;
            stages.hidden = !arriving;
            if (arriving) stages.replaceChildren(...m.arrival.stages.map(s => el('span', { class: s.done ? 'done' : '', text: s.label })));
            const acts = node.querySelector('.acts');
            const buttons = device.kind === 'Microphone' ? [] : buttonsFor(device);
            let shown = buttons;
            if (simple && buttons.length) {
                const rank = b => { const k = b.gesture ? `gesture:${Object.values(b.args)[0]}` : b.name; const i = PRIMARY.indexOf(k); return i < 0 ? 99 : i; };
                const sorted = buttons.slice().sort((a, b) => rank(a) - rank(b));
                const gestures = sorted.filter(b => b.gesture);
                let top = sorted.filter(b => rank(b) < 99).slice(0, 3);
                if (top.length < 3 && gestures.length && !top.some(b => b.gesture)) top = [gestures[0], ...top].slice(0, 3);
                for (const b of sorted) if (top.length < 3 && !top.includes(b)) top.push(b);
                shown = entry.more ? [...top, ...sorted.filter(b => !top.includes(b))] : top;
                shown = shown.map(b => ({ ...b, label: (!b.gesture && SHORT[b.name]) || b.label, primary: top.includes(b) }));
                if (sorted.length > 3) shown.push({ more: true, label: entry.more ? 'Less' : 'More' });
            }
            const sig = JSON.stringify([shown.map(b => [b.label, b.ready]), hot?.device_id === device.id ? hot.capability : '', live?.deviceId === device.id]);
            if (acts.dataset.sig !== sig) {
                acts.dataset.sig = sig;
                acts.replaceChildren(...(shown.length ? shown.map(b => {
                    if (b.more) {
                        const more = el('button', { type: 'button', class: 'act more', text: b.label });
                        more.addEventListener('click', () => { entry.more = !entry.more; node.classList.toggle('expanded', entry.more); acts.dataset.sig = ''; renderMap(M); });
                        return more;
                    }
                    const isLive = b.name === 'vision.preview.v1' && live?.deviceId === device.id;
                    const btn = el('button', { type: 'button', class: `act${b.gesture && !b.primary ? ' gesture' : ''}${b.primary ? ' primary' : ''}${hot?.device_id === device.id && hot.capability === b.name && !b.gesture ? ' hot' : ''}${isLive ? ' on' : ''}`,
                                               disabled: !b.ready, title: `${b.name} ${JSON.stringify(b.args)}`, text: isLive ? (simple ? 'Live on' : 'Live on') : b.label });
                    btn.addEventListener('click', () => (isLive ? stopLive() : run(device, b.name, b.args, btn)));
                    return btn;
                }) : [el('span', { class: 'act-note', text: device.kind === 'Microphone' ? (simple ? 'Listening for your voice' : 'Voice input for OpenClaw') : 'No direct actions' })]));
            }
        });
        for (const [id, entry] of cards) if (!seen.has(id)) { entry.node.remove(); entry.view.destroy(); cards.delete(id); }
        renderShelf(m);
        $('#map-empty').hidden = m.devices.length > 0;
        requestAnimationFrame(() => wires(m));
    }
    function wires(m) {
        const map = $('#map'), svg = $('#wires'), cube = $('#cube');
        const W = map.clientWidth, H = map.clientHeight;
        svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
        const pos = node => { let x = 0, y = 0, n = node; while (n && n !== map) { x += n.offsetLeft; y += n.offsetTop; n = n.offsetParent; } return { x, y, w: node.offsetWidth, h: node.offsetHeight }; };
        const c = pos(cube);
        const cx = c.x + c.w / 2, cy = c.y + c.h / 2;
        const ns = 'http://www.w3.org/2000/svg';
        const parts = [];
        let sig = `${W}x${H}`;
        for (const device of m.devices) {
            const entry = cards.get(device.id);
            if (!entry) continue;
            const n = pos(entry.node);
            let d;
            if (wide) {
                const left = n.x + n.w / 2 < cx;
                const from = [left ? c.x + 8 : c.x + c.w - 8, cy], to = [left ? n.x + n.w : n.x, n.y + 34];
                const mid = (from[0] + to[0]) / 2;
                d = `M${from[0]},${from[1]} C${mid},${from[1]} ${mid},${to[1]} ${to[0]},${to[1]}`;
            } else {
                // A bus down the left gutter: out of the cube, down the rail, then into each card.
                const top = c.y + c.h - 10, rail = n.x - 14, y = n.y + 30;
                d = `M${cx},${top} C${cx},${top + 40} ${rail},${top + 10} ${rail},${top + 60} L${rail},${y - 12} Q${rail},${y} ${rail + 12},${y} L${n.x},${y}`;
            }
            sig += d + device.online;
            const fresh = performance.now() - entry.born < 1300;
            const base = document.createElementNS(ns, 'path');
            base.setAttribute('d', d); base.setAttribute('class', `wire${device.online ? '' : ' off'}${fresh ? ' draw' : ''}`);
            parts.push(base);
            if (device.online) {
                const flow = document.createElementNS(ns, 'path');
                const busy = m.lastOp && m.lastOp.device_id === device.id && m.lastOp.age < 6000;
                flow.setAttribute('d', d); flow.setAttribute('class', `wire flow${busy ? ' busy' : ''}`);
                sig += busy;
                parts.push(flow);
            }
        }
        if (svg.dataset.sig !== sig) { svg.dataset.sig = sig; svg.replaceChildren(...parts); }
    }

    // ---------- top bar ----------
    function renderTop(m) {
        const next = { tools: m.tools.length, devices: m.devices.filter(d => d.online).length, actions: m.capabilities };
        for (const k of Object.keys(next)) {
            const b = $(`#n-${k}`);
            if (counts && counts[k] !== next[k]) { b.classList.remove('bump'); void b.offsetWidth; b.classList.add('bump'); }
            b.textContent = next[k];
        }
        counts = next;
        // physical_execute lights while an action runs; physical_when while a rule is watching or just fired; physical_status while OpenClaw follows a turn.
        const lastTurn = m.turns[m.turns.length - 1];
        const lit = {
            physical_list: m.arrival && m.arrival.age < 6000,
            physical_execute: m.lastOp && m.lastOp.age < 6000,
            physical_status: lastTurn && lastTurn.age < 6000,
            physical_when: m.rules.length > 0 || (m.alerts[0] && m.alerts[0].age < 8000),
        };
        if (simple) {
            const used = ['physical_execute', 'physical_list', 'physical_status', 'physical_when'].find(t => lit[t] && t !== 'physical_when') || (m.alerts[0]?.age < 8000 ? 'physical_when' : '');
            const key = $('.counter.key');
            key.classList.toggle('hot', !!used);
            key.title = `The agent's whole surface: ${m.tools.join(', ')}`;
            $('#tool-used').textContent = used || 'always';
        }
        const tools = $('#tools');
        const sig = m.tools.map(t => t + !!lit[t]).join();
        if (tools.dataset.sig !== sig) {
            tools.dataset.sig = sig;
            tools.replaceChildren(...m.tools.map(t => el('span', { class: `tool${lit[t] ? ' hot' : ''}`, text: t })));
        }
        $('#clock').textContent = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
        $('#profile').textContent = m.profile === 'simulation' ? 'Simulation' : 'Hardware';
    }

    // ---------- result ----------
    function resultOf(op) {
        const r = op?.result || {};
        return r.result && typeof r.result === 'object' ? { ...r.result, evidence_id: r.evidence_id || r.result.evidence_id } : r;
    }
    function pickOp(m) {
        const ops = m.operations;
        const newest = ops.find(o => /^vision\.(capture|detect|ocr|describe)/.test(o.capability) && o.state !== 'failed') || null;
        const chosen = selected && ops.find(o => o.operation_id === selected);
        // A pick from the board or the activity list holds for 20 s; after that the newest result (from voice or rules) takes over.
        if (chosen && (Date.now() - selectedAt < 20000 || !newest || newest.created_at <= chosen.created_at)) return chosen;
        return newest;
    }
    let paintedSig = null;
    async function renderResult(m) {
        const head = $('#result-head');
        if (live && Date.now() < live.until) {
            const name = m.names.get(live.deviceId) || live.deviceId;
            head.replaceChildren(...[el('span', { class: 'r-title' }, el('span', { class: 'rec' }), `Live · ${name}`),
                simple && !(live.detection && Date.now() - live.detection.at < 8000) ? null : el('span', { class: 'r-meta', text: live.detection && Date.now() - live.detection.at < 8000 ? `${live.detection.boxes.length} objects detected` : 'about 8 frames per second' }),
                el('button', { type: 'button', class: 'mini', text: 'Close Live', onclick: stopLive })].filter(Boolean));
            const detect = live.detectOp && m.operations.find(o => o.operation_id === live.detectOp);
            if (detect && detect.state === 'succeeded') { const r = resultOf(detect); live.detection = { ...r, at: Date.now() }; live.detectOp = null; }
            $('#answer').hidden = true;
            return;
        }
        if (live) stopLive();
        const op = pickOp(m);
        if (!op) {
            head.replaceChildren(...(simple ? [] : [el('span', { class: 'r-title', text: 'Result' }), el('span', { class: 'r-meta', text: 'Press an action on a device' })]));
            if (simple) $('#result-empty').textContent = m.empty ? '' : 'Press Photo or Live';
            $('#result-empty').hidden = false; $('#answer').hidden = true;
            return;
        }
        $('#result-empty').hidden = true;
        const r = resultOf(op);
        const device = m.names.get(op.device_id) || op.device_id;
        head.replaceChildren(...[el('span', { class: 'r-title', text: simple ? device : `${action(op.capability)} · ${device}` }),
            simple && done(op.state) ? null : el('span', { class: `r-state s-${op.state}`, text: STATE[op.state] || op.state }),
            simple ? null : el('span', { class: 'r-meta', text: [clock(op.created_at), done(op.state) ? secs(op.created_at, op.finished_at) : ''].filter(Boolean).join(' · ') })].filter(Boolean));
        const text = op.error ? (simple ? humanFailure(op, m) : op.error.message) : (simple ? clean(r.answer) : r.answer) || (r.lines ? r.lines.map(l => l.text).join(' · ') : '')
            || (r.boxes ? (r.boxes.length ? r.boxes.map(b => `${b.label} ${Math.round(b.score * 100)}%`).join(' · ') : 'No objects found') : '');
        const answer = $('#answer');
        answer.hidden = !text;
        answer.dataset.error = op.error ? '1' : '';
        answer.textContent = text;
        const sig = `${op.operation_id}|${op.state}`;
        if (sig === paintedSig) return;
        paintedSig = sig;
        let img = null;
        // Detect and read text on a photo return boxes only; the photo is the one named in the arguments.
        const evidence = r.evidence_id || op.arguments?.evidence_id;
        if (evidence) { try { img = await image(evidence); } catch (error) { img = null; } }
        paint($('#frame'), img, r);
    }
    // Draw the photo whole (no crop) and the boxes in the photo's own pixel space, so they line up.
    function paint(canvas, img, r) {
        const natW = img?.naturalWidth || img?.width || r.width || 640, natH = img?.naturalHeight || img?.height || r.height || 480;
        const k = Math.max(1, Math.ceil(1400 / natW));
        canvas.width = natW * k; canvas.height = natH * k;
        const ctx = canvas.getContext('2d');
        if (img) ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
        else {
            ctx.fillStyle = '#18181b'; ctx.fillRect(0, 0, canvas.width, canvas.height);
            ctx.strokeStyle = 'rgba(245,245,245,.06)';
            for (let x = 0; x < canvas.width; x += 40 * k) { ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, canvas.height); ctx.stroke(); }
            for (let y = 0; y < canvas.height; y += 40 * k) { ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(canvas.width, y); ctx.stroke(); }
        }
        const sx = canvas.width / (r.width || natW), sy = canvas.height / (r.height || natH);
        const stroke = Math.max(3, canvas.width / 220), font = Math.max(18, Math.round(canvas.width / 34));
        ctx.font = `700 ${font}px Inter, sans-serif`; ctx.textBaseline = 'middle';
        const label = (text, x, y) => {
            const w = ctx.measureText(text).width + font * .7, h = font * 1.35;
            const top = y - h < 0 ? y : y - h, left = Math.min(Math.max(0, x), canvas.width - w);
            ctx.fillStyle = '#5EE6A0'; ctx.fillRect(left, top, w, h);
            ctx.fillStyle = '#062014'; ctx.fillText(text, left + font * .35, top + h / 2 + 1);
        };
        const outline = path => { ctx.strokeStyle = 'rgba(0,0,0,.6)'; ctx.lineWidth = stroke * 2.2; path(); ctx.stroke(); ctx.strokeStyle = '#5EE6A0'; ctx.lineWidth = stroke; path(); ctx.stroke(); };
        for (const b of r.boxes || []) {
            outline(() => { ctx.beginPath(); ctx.rect(b.x * sx, b.y * sy, b.w * sx, b.h * sy); });
            label(`${b.label} ${Math.round((b.score || 0) * 100)}%`, b.x * sx, b.y * sy);
        }
        for (const l of r.lines || []) {
            if (!Array.isArray(l.box)) continue;
            outline(() => { ctx.beginPath(); l.box.forEach(([x, y], i) => (i ? ctx.lineTo(x * sx, y * sy) : ctx.moveTo(x * sx, y * sy))); ctx.closePath(); });
            label(l.text, Math.min(...l.box.map(p => p[0])) * sx, (Math.max(...l.box.map(p => p[1])) * sy) + font * 1.5);
        }
    }

    // ---------- Live ----------
    function startLive(deviceId) {
        live = { deviceId, until: Date.now() + 60000, frame: null, detection: null };
        paintedSig = null;
        $('#result-empty').hidden = true;
        loop(live);
    }
    function stopLive() { live = null; paintedSig = null; }
    async function loop(state) {
        while (live === state && Date.now() < state.until) {
            try {
                const response = await fetch(`/api/operator/preview/${encodeURIComponent(state.deviceId)}`, { headers: { Authorization: `Bearer ${window.Show.token()}` }, cache: 'no-store' });
                if (response.ok) {
                    const bitmap = await createImageBitmap(await response.blob());
                    if (live !== state) break;
                    const d = state.detection && Date.now() - state.detection.at < 8000 ? state.detection : {};
                    paint($('#frame'), bitmap, d);
                }
            } catch (error) { /* the next frame will do */ }
            await new Promise(resolve => setTimeout(resolve, 125));
        }
    }

    // ---------- voice ----------
    async function pollBridge() {
        try { bridgeOnline = (await api('/api/operator/voice-events?after_event_id=999999999')).bridge_online; } catch (error) { bridgeOnline = null; }
        const status = $('#voice-status');
        status.textContent = bridgeOnline ? 'OpenClaw listening' : bridgeOnline === false ? 'Voice bridge offline' : '';
        status.dataset.off = bridgeOnline === false ? '1' : '';
    }
    $('#talk').addEventListener('submit', async event => {
        event.preventDefault();
        const input = $('#talk-text');
        const text = input.value.trim();
        if (!text) return;
        if (window.Show.scene) { input.value = ''; return toast('This is a staged scene: nothing is sent.', false); }
        input.disabled = true;
        try {
            const response = await fetch('/api/operator/voice-input?speak=1', {
                method: 'POST', headers: { Authorization: `Bearer ${window.Show.token()}`, 'Content-Type': 'application/json' }, body: JSON.stringify({ text }),
            });
            const data = await response.json().catch(() => ({}));
            if (!response.ok) throw new Error(data.error?.code === 'VOICE_BRIDGE_OFFLINE' ? 'OpenClaw is not connected to this screen right now' : data.error?.message || `HTTP ${response.status}`);
            input.value = '';
        } catch (error) { toast(error.message); } finally { input.disabled = false; input.focus(); }
        window.Show.refresh();
    });
    let voiceSig = null;
    function renderVoice(m) {
        if (simple) return renderLastTurn(m);
        const turns = m.turns.slice(-8);
        const sig = turns.map(t => `${t.id}${t.reply}${t.calls.map(c => c.state)}`).join('|');
        if (sig === voiceSig) return;
        const before = voiceSig || '';
        voiceSig = sig;
        const list = $('#turns');
        list.replaceChildren(...(turns.length ? turns.map(t => el('div', { class: `turn${before && !before.includes(t.id) ? ' enter' : ''}` },
            el('div', { class: 'said-row' }, el('span', { class: 't', text: clock(new Date(t.at).toISOString()) }), el('span', { class: 'said', text: t.said || '…' })),
            ...t.calls.map(c => el('div', { class: 'call' }, el('code', { text: 'physical_execute' }), el('span', { text: `${c.device} · ${c.label}` }), el('span', { class: `cs s-${c.state}`, text: STATE[c.state] || c.state }))),
            t.reply ? el('div', { class: 'reply', text: t.reply }) : el('div', { class: 'reply wait', text: 'OpenClaw is working…' })))
            : [el('div', { class: 'empty-line', text: 'Say or type “what do you see?” to start.' })]));
        list.scrollTop = list.scrollHeight;
    }

    function renderLastTurn(m) {
        const t = m.turns[m.turns.length - 1];
        const sig = t ? `${t.id}${t.reply}${t.calls.map(c => c.state)}` : (m.empty ? 'E' : '');
        if (sig === voiceSig) return;
        const fresh = voiceSig !== null && t && !voiceSig.startsWith(t.id);
        voiceSig = sig;
        const call = t?.calls[0];
        $('#turns').replaceChildren(...(t ? [el('div', { class: `last${fresh ? ' enter' : ''}` },
            el('div', { class: 'said', text: `“${t.said || '…'}”` }),
            el('div', { class: 'reply-row' }, call ? el('span', { class: 'did', text: `${call.device} · ${call.label}` }) : null,
                el('span', { class: `reply${t.reply ? '' : ' wait'}`, text: t.reply || 'OpenClaw is working…' })))]
            : m.empty ? [] : [el('div', { class: 'said hint', text: 'Say “what do you see?”' })]));
    }

    // ---------- rules ----------
    let ruleSig = null;
    function renderRules(m) {
        const cameras = m.devices.filter(d => d.online && (d.raw?.capabilities || []).some(c => c.name === 'vision.detect.v1'));
        const select = $('#rule-device');
        const camSig = cameras.map(c => c.id).join();
        if (select.dataset.sig !== camSig) {
            select.dataset.sig = camSig;
            select.replaceChildren(...cameras.map(c => el('option', { value: c.id, text: c.name })));
            $('#rule-create').disabled = !cameras.length;
        }
        const sig = JSON.stringify([m.rules, m.alerts.slice(0, 3).map(a => [a.id, Math.floor(a.age / 30000)])]);
        if (sig === ruleSig) return;
        ruleSig = sig;
        const items = m.rules.map(r => el('div', { class: 'rule' },
            el('div', { class: 'rule-text' }, el('b', { text: 'When ' }), `${r.when.what}`, el('span', { class: 'muted', text: r.when.who ? ` · ${r.when.who}` : '' }),
                el('br'), el('b', { text: 'then ' }), r.then.map(t => t.label).join(', ')),
            el('span', { class: `rule-state${r.ready ? ' on' : ''}`, text: r.ready ? 'Watching' : 'Starting' }),
            (() => { const b = el('button', { type: 'button', class: 'mini', text: 'Cancel' }); b.addEventListener('click', async () => { b.disabled = true; try { await api(`/api/operator/rules/${encodeURIComponent(r.id)}`, undefined, 'DELETE'); } catch (error) { toast(error.message); } window.Show.refresh(); }); return b; })()));
        const fired = m.alerts.slice(0, 3).map(a => el('div', { class: `fired${a.age < 10000 ? ' now' : ''}` },
            el('span', { class: 'fire-k', text: a.age < 10000 ? 'FIRED' : 'Fired' }), el('span', { text: `${a.when.what || 'Condition met'} → ${a.then.map(t => t.label).join(', ')}` }), el('span', { class: 'muted', text: ago(a.age) })));
        if (simple) $('#rule-list').replaceChildren(...items, ...fired.slice(0, 1).filter(f => f.classList.contains('now')));
        else $('#rule-list').replaceChildren(...(items.length ? items : [el('div', { class: 'empty-line', text: 'No rules. Create one below or say “tell me when a person appears”.' })]), ...fired);
    }
    $('#rule-form').addEventListener('submit', async event => {
        event.preventDefault();
        const device = $('#rule-device').value;
        const [type, label] = $('#rule-when').value.split(':');
        const then = $('#rule-then').value === 'photo' ? [{ device_id: device, capability: 'vision.capture.v1' }]
            : [{ say: $('#rule-say').value.trim() || (type === 'object_appears' ? `Ha aparecido: ${label}` : `Se ha ido: ${label}`) }];
        try {
            await api('/api/operator/rules', { when: { device_id: device, capability: 'vision.detect.v1', arguments: { source: 'frame' }, predicate: { type, label } }, then, language: 'es', idempotency_key: key() });
        } catch (error) { toast(error.message); }
        $('#rule-modal')?.setAttribute('hidden', '');
        window.Show.refresh();
    });
    for (const [open, target] of [['#new-rule', '#rule-modal'], ['#show-activity', '#activity-drawer']]) {
        $(open)?.addEventListener('click', () => $(target).toggleAttribute('hidden'));
    }
    for (const close of document.querySelectorAll('[data-close]')) close.addEventListener('click', () => close.closest('.overlay').setAttribute('hidden', ''));
    $('#rule-then').addEventListener('change', () => { $('#rule-say').hidden = $('#rule-then').value !== 'say'; });

    // ---------- activity ----------
    let actSig = null;
    // A failure that happens now becomes one short human sentence; old failures stay in the activity drawer.
    const openedAt = Date.now();
    const toldFailures = new Set();
    const FAILED = new Set(['failed', 'expired', 'rejected']);
    function humanFailure(op, m) {
        const device = m.names.get(op.device_id) || 'The device';
        if (op.state === 'expired') return `${device} did not answer in time. Check it is on and connected, then try again.`;
        if (/^vision\./.test(op.capability)) return `${device} could not do that. Check the camera is connected and try again.`;
        if (/^arm\./.test(op.capability)) return `${device} could not move. Check it is powered and has room, then try again.`;
        return `${action(op.capability)} did not work on ${device}. Try again.`;
    }
    function tellFailures(m) {
        for (const op of m.operations) {
            if (!FAILED.has(op.state) || toldFailures.has(op.operation_id)) continue;
            toldFailures.add(op.operation_id);
            if (Date.parse(op.finished_at || op.created_at) > openedAt) toast(humanFailure(op, m));
        }
    }
    let clearedAt = 0;
    function renderActivity(m) {
        if (simple) return renderDrawer(m);
        const ops = m.operations.slice(0, 14);
        const sig = ops.map(o => o.operation_id + o.state).join();
        if (sig === actSig) return;
        actSig = sig;
        $('#activity').replaceChildren(...(ops.length ? ops.map(o => {
            const row = el('button', { type: 'button', class: `op${o.operation_id === selected ? ' sel' : ''}` },
                el('span', { class: 't', text: clock(o.created_at) }), el('span', { class: 'op-a', text: action(o.capability) }),
                el('span', { class: 'op-d', text: m.names.get(o.device_id) || o.device_id }),
                el('span', { class: `cs s-${o.state}`, text: STATE[o.state] || o.state }), el('span', { class: 'op-s', text: done(o.state) ? secs(o.created_at, o.finished_at) : '' }));
            row.addEventListener('click', () => { selected = o.operation_id; selectedAt = Date.now(); stopLive(); actSig = null; window.Show.refresh(); });
            return row;
        }) : [el('div', { class: 'empty-line', text: 'Nothing has run yet.' })]));
    }

    // Simple layout: the drawer groups repeats (five Live views in a row are one line) and Clear empties it in this browser only.
    function renderDrawer(m) {
        const groups = [];
        for (const o of m.operations) {
            if (Date.parse(o.created_at) <= clearedAt) continue;
            const last = groups[groups.length - 1];
            if (last && last.op.capability === o.capability && last.op.device_id === o.device_id && FAILED.has(last.op.state) === FAILED.has(o.state)) { last.count++; continue; }
            if (groups.length === 30) break;
            groups.push({ op: o, count: 1 });
        }
        const sig = groups.map(g => g.op.operation_id + g.op.state + g.count).join() + clearedAt;
        if (sig === actSig) return;
        actSig = sig;
        $('#activity').replaceChildren(...(groups.length ? groups.map(({ op: o, count }) => {
            const row = el('button', { type: 'button', class: `op${o.operation_id === selected ? ' sel' : ''}` },
                el('span', { class: 't', text: clock(o.created_at) }), el('span', { class: 'op-a', text: `${action(o.capability)}${count > 1 ? ` ×${count}` : ''}` }),
                el('span', { class: 'op-d', text: m.names.get(o.device_id) || o.device_id }),
                el('span', { class: `cs s-${o.state}`, text: STATE[o.state] || o.state }));
            row.addEventListener('click', () => { selected = o.operation_id; selectedAt = Date.now(); stopLive(); actSig = null; window.Show.refresh(); });
            return row;
        }) : [el('div', { class: 'empty-line', text: 'Nothing here yet.' })]));
    }
    $('#clear-activity')?.addEventListener('click', () => { clearedAt = Date.now(); actSig = null; if (M) renderDrawer(M); });

    // Replies never show engine or model names, or a "Simulation:" prefix.
    const ENGINE = /\b(MiniCPM[\w-]*|YOLO\w*|Gemma\w*|Qwen\w*|Llama\w*|GPT[\w.-]*|Claude|Gemini|ModelBest|OpenAI)\b/i;
    function clean(text) {
        if (!text) return text;
        let t = String(text).replace(/^\s*Simulaci(on|ón)\s*:\s*/i, '').replace(/^\s*Simulat(ion|ed)\s*:\s*/i, '');
        const seen = t.match(/detec\S*[^:]*:\s*([^.;]+)/i);
        if (seen && ENGINE.test(t)) {
            const labels = seen[1].split(/,|\by\b|\band\b/).map(x => x.trim()).filter(Boolean);
            const a = w => (/^[aeiou]/i.test(w) ? `an ${w}` : `a ${w}`);
            return labels.length ? `I see ${labels.map(a).join(' and ')}.` : 'I do not see anything.';
        }
        const kept = t.split(/(?<=[.;!?])\s+/).filter(x => !ENGINE.test(x));
        return kept.join(' ').trim() || 'I could not look right now.';
    }
    // Simple layout: only what is connected counts and is shown; with nothing connected the dashboard is empty.
    function visible(m) {
        const devices = m.devices.filter(d => d.online || d.fresh);
        const empty = !devices.length;
        return { ...m, devices, capabilities: devices.reduce((n, d) => n + d.actions.length, 0),
                 turns: empty ? [] : m.turns.map(t => ({ ...t, reply: clean(t.reply) })),
                 rules: empty ? [] : m.rules, alerts: empty ? [] : m.alerts, operations: empty ? [] : m.operations,
                 lastOp: empty ? null : m.lastOp, arrival: empty ? null : m.arrival, empty };
    }

    function render(m) {
        if (simple) { m = visible(m); if (m.empty && live) stopLive(); document.body.dataset.empty = m.empty ? '1' : ''; }
        M = m;
        if (simple) tellFailures(m);
        renderTop(m);
        renderMap(m);
        renderResult(m);
        renderVoice(m);
        renderRules(m);
        renderActivity(m);
    }
    addEventListener('resize', () => M && requestAnimationFrame(() => wires(M)));
    setInterval(pollBridge, 5000); setTimeout(pollBridge, 800);
    window.Show.start(render);
})();
