// Shared data layer for the /dashboard views: sign in with the operator token, read
// /api/operator/state, follow /api/operator/stream, and turn the raw snapshot into the few
// facts a stage audience needs (devices, actions, arrivals, voice turns, rules).
(() => {
    const KEY = 'physical-os-dashboard-token';
    const $ = (selector, root = document) => root.querySelector(selector);
    let token = null;
    let state = null;
    let renderer = null;
    const images = new Map();

    const el = (tag, attrs = {}, ...children) => {
        const node = document.createElement(tag);
        for (const [key, value] of Object.entries(attrs || {})) {
            if (value === null || value === undefined || value === false) continue;
            if (key === 'class') node.className = value;
            else if (key === 'style') node.style.cssText = value;
            else if (key === 'text') node.textContent = value;
            else node.setAttribute(key, value === true ? '' : value);
        }
        for (const child of children.flat()) {
            if (child === null || child === undefined || child === false) continue;
            node.append(child instanceof Node ? child : document.createTextNode(String(child)));
        }
        return node;
    };

    // ---------- vocabulary ----------
    const ACTIONS = {
        'vision.capture': 'Take a photo', 'vision.preview': 'Live view', 'vision.detect': 'Detect objects',
        'vision.ocr': 'Read text', 'vision.describe': 'Describe the scene', 'vision.track': 'Track objects',
        'ui.display': 'Show a message', 'ui.prompt': 'Ask a question', 'ui.clear': 'Clear screen',
        'arm.look': 'Look at', 'arm.move': 'Move', 'arm.home': 'Go home', 'arm.pose': 'Strike a pose',
        'arm.wave': 'Wave', 'arm.gripper': 'Gripper', 'arm.nod': 'Nod', 'audio.listen': 'Listen', 'audio.speak': 'Speak',
    };
    const base = name => String(name || '').replace(/\.v\d+$/, '');
    const words = text => { const t = String(text || '').replace(/[._-]+/g, ' ').trim(); return t ? t[0].toUpperCase() + t.slice(1) : t; };
    function action(name) {
        const key = base(name);
        if (ACTIONS[key]) return ACTIONS[key];
        const parts = key.split('.');
        return words(parts.length > 1 ? parts.slice(1).join(' ') : key);
    }
    function kind(device) {
        const adapter = device.adapter_kind || '';
        const caps = (device.capabilities || []).map(c => c.name || c).join(' ');
        if (adapter === 'voice') return 'Microphone';
        if (/lamp/i.test(`${adapter} ${device.label || ''}`)) return 'Lamp';
        if (adapter === 'pinecone' || /^vision\./.test(caps) && !/arm\.|motion\./.test(caps)) return 'Camera';
        if (/seeed|rebot|arm/.test(adapter) || /arm\.|motion\.|joint/.test(caps)) return 'Robot arm';
        if (/serial|learned/.test(adapter)) return 'Learned device';
        if (/^ui\./.test(caps)) return 'Screen';
        return 'Device';
    }
    // Simulated hardware says so once, as a tag, not in front of every name.
    const plain = text => String(text || '').replace(/^SIMULATED\s+/i, '');
    const ms = iso => (iso ? Date.parse(iso) : 0);

    // ---------- model ----------
    const STAGE = { connected: 0, identified: 1, voice_usb: 1, unknown: 1, deploying: 2, deployed: 2, learning: 2,
                    registered: 2, capabilities: 3 };
    const STAGES = ['Connected', 'Identified', 'Learned', 'Online'];

    function model(S) {
        const now = ms(S.server_time) || Date.now();
        const online = S.devices.filter(d => !d.virtual);
        const attachments = S.discovery || [];
        const byDevice = new Map(attachments.filter(a => a.device_id).map(a => [a.device_id, a]));
        const joined = new Map();
        for (const event of S.events || []) {
            if (event.type === 'device.joined' && event.device_id) joined.set(event.device_id, ms(event.created_at));
        }
        const devices = online.map(d => {
            const attachment = byDevice.get(d.device_id);
            return {
                id: d.device_id, name: plain(d.label || d.device_id), kind: kind(d), online: d.status === 'online',
                hardware: plain(attachment?.hardware || ''), transport: attachment?.transport || d.transport || d.peer || '',
                simulated: !!d.simulated, raw: d,
                actions: (d.capabilities || []).filter(c => !/^ui\.clear/.test(c.name)).map(c => ({ name: c.name, label: action(c.name), ready: c.health !== 'unavailable' })),
                since: Math.max(joined.get(d.device_id) || 0, ms(attachment?.first_seen_at)),
            };
        });
        // Hardware that serves PhysicalOS without registering a device of its own: the StickS3 microphone.
        for (const a of attachments) {
            if (a.stage === 'voice_usb' && !a.device_id) {
                devices.push({ id: a.connection, name: a.hardware || 'Microphone', kind: 'Microphone', online: true,
                               hardware: a.hardware, transport: a.transport, simulated: false,
                               actions: [{ name: 'voice.listen', label: 'Listen', ready: true }, { name: 'voice.speak', label: 'Speak', ready: true }],
                               since: ms(a.first_seen_at) });
            }
        }
        devices.sort((a, b) => a.since - b.since || a.name.localeCompare(b.name));
        for (const d of devices) d.fresh = d.since && now - d.since < 15000;

        // The latest plug-in, as four stages.
        let arrival = null;
        const live = attachments.filter(a => a.stage !== 'disconnected' && a.stage !== 'error');
        const latest = live.sort((a, b) => ms(b.updated_at) - ms(a.updated_at))[0];
        if (latest) {
            const device = devices.find(d => d.id === latest.device_id || d.id === latest.connection);
            let reached = Math.max(...(latest.history || [latest]).map(h => STAGE[h.stage] ?? 0));
            if (latest.stage === 'voice_usb' || device?.online) reached = 3;
            const at = {};
            for (const h of latest.history || []) { const i = STAGE[h.stage] ?? 0; at[i] = at[i] || ms(h.at); }
            if (reached === 3 && !at[3]) at[3] = ms(latest.updated_at);
            arrival = {
                name: device?.name || plain(latest.hardware) || latest.product || 'New device',
                hardware: plain(latest.hardware || latest.product || ''), kind: device?.kind || (latest.stage === 'voice_usb' ? 'Microphone' : 'Device'),
                learned: (latest.history || []).some(h => h.stage === 'learning' || h.stage === 'unknown'),
                stages: STAGES.map((label, i) => ({ label, done: i <= reached, at: at[i] || 0 })),
                reached, actions: device?.actions || (latest.capabilities || []).map(name => ({ name, label: action(name) })),
                at: ms(latest.updated_at), started: ms(latest.first_seen_at), device,
            };
        }
        const newest = devices.filter(d => d.since).sort((a, b) => b.since - a.since)[0];
        if (newest && (!arrival || newest.since > arrival.at + 2000)) {
            arrival = { name: newest.name, hardware: newest.hardware, kind: newest.kind, learned: false, device: newest,
                        stages: STAGES.map(label => ({ label, done: true, at: newest.since })), reached: 3,
                        actions: newest.actions, at: newest.since, started: newest.since };
        }
        if (arrival) arrival.age = now - arrival.at;

        // Voice turns: what was said, what OpenClaw did, what it answered.
        const operations = new Map((S.operations || []).map(o => [o.operation_id, o]));
        const turns = new Map();
        for (const event of S.voice || []) {
            const p = event.payload || {};
            const id = p.turn_id || event.event_id;
            if (!turns.has(id)) turns.set(id, { id, at: ms(event.created_at), said: '', reply: '', calls: [], language: p.language });
            const turn = turns.get(id);
            turn.last = ms(event.created_at);
            if (event.type === 'voice.transcription') turn.said = p.text;
            else if (event.type === 'voice.response') turn.reply = p.text;
            else if (event.type === 'voice.action' || (event.type === 'voice.decision' && p.details?.device_id)) {
                const d = p.details || {};
                const capability = d.capability || p.text;
                const key = `${d.device_id}|${capability}`;
                let call = turn.calls.find(c => c.key === key);
                if (!call) turn.calls.push(call = { key, capability, device_id: d.device_id, arguments: d.arguments || {} });
                if (d.operation_id) call.operation = operations.get(d.operation_id) || { operation_id: d.operation_id, state: d.state };
            }
        }
        const names = new Map(devices.map(d => [d.id, d.name]));
        const list = [...turns.values()].filter(t => t.said || t.reply).sort((a, b) => a.at - b.at);
        for (const turn of list) {
            for (const call of turn.calls) {
                call.label = action(call.capability);
                call.device = names.get(call.device_id) || call.device_id || '';
                const result = call.operation?.result || {};
                const inner = result.result && typeof result.result === 'object' ? result.result : {};
                call.evidence = result.evidence_id || inner.evidence_id || null;
                call.boxes = inner.boxes || [];
                call.state = call.operation?.state || 'accepted';
                if (call.evidence && !turn.evidence) turn.evidence = call.evidence;
                if (call.boxes.length && !turn.boxes?.length) turn.boxes = call.boxes;
            }
            turn.age = now - turn.last;
        }

        // The photo to show: the newest evidence any operation produced.
        let photo = null;
        for (const o of S.operations || []) {
            const result = o.result || {};
            const inner = result.result && typeof result.result === 'object' ? result.result : {};
            const evidence = result.evidence_id || inner.evidence_id;
            if (o.state === 'succeeded' && evidence) {
                photo = { evidence, at: ms(o.finished_at), device: names.get(o.device_id) || o.device_id, capability: o.capability,
                          boxes: inner.boxes || [], answer: inner.answer || '' };
                break;
            }
        }

        const rules = (S.rules || []).map(r => ({ id: r.rule_id, ready: r.ready, when: describeWhen(r.when, names), then: (r.then || []).map(t => describeThen(t, names)) }));
        const alerts = (S.rule_alerts || []).map(a => ({ id: a.payload?.trigger_id || a.event_id, at: ms(a.created_at), age: now - ms(a.created_at),
                                                        when: describeWhen(a.payload?.when, names), then: (a.payload?.then || []).map(t => describeThen(t, names)),
                                                        evidence: a.payload?.evidence_id }));
        const lastOp = (S.operations || [])[0];
        return {
            operations: S.operations || [], arms: S.arms || {}, names, mission: S.mission, profile: S.profile,
            now, devices, arrival, turns: list, photo, rules, alerts,
            tools: S.mcp_tools || [], capabilities: devices.reduce((n, d) => n + d.actions.length, 0),
            busy: lastOp && !['succeeded', 'failed', 'cancelled', 'expired', 'rejected'].includes(lastOp.state)
                ? { label: action(lastOp.capability), device: names.get(lastOp.device_id) || lastOp.device_id } : null,
            lastOp: lastOp ? { device_id: lastOp.device_id, capability: lastOp.capability, state: lastOp.state,
                               label: action(lastOp.capability), device: names.get(lastOp.device_id) || lastOp.device_id,
                               age: now - ms(lastOp.created_at) } : null,
        };
    }
    function describeWhen(when, names) {
        if (!when) return '';
        const p = when.predicate || {};
        const who = names.get(when.device_id) || when.device_id || '';
        const what = {
            object_appears: `a ${p.label || 'object'} appears`, object_disappears: `the ${p.label || 'object'} leaves`,
            count_at_least: `${p.threshold} or more ${p.label || 'objects'}`, value_above: `${p.field || 'value'} goes above ${p.threshold}`,
            value_below: `${p.field || 'value'} drops below ${p.threshold}`, yes_no: p.question || 'the answer changes',
        }[p.type] || words(p.type);
        return { who, what };
    }
    function describeThen(step, names) {
        if (step.say) return { label: `Say “${step.say}”`, who: '' };
        return { label: action(step.capability), who: names.get(step.device_id) || step.device_id || '' };
    }

    // ---------- scenes ----------
    // /dashboard/1?scene=connected or ?scene=empty draws a fixed staged state in the browser for recordings.
    // Nothing is read from or sent to PhysicalOS in a scene: actions only light up locally.
    const SCENE = (() => { const s = new URLSearchParams(location.search).get('scene'); return ['connected', 'empty'].includes(s) ? s : null; })();
    const cap = (name, extra = {}) => ({ name, health: 'ready', properties: {}, ...extra });
    function sceneState() {
        const now = new Date(), iso = new Date(now - 10 * 60000).toISOString();
        const base = { server_time: now.toISOString(), devices: [], arms: {}, operations: sceneOps, events: [], voice: [], rules: [], rule_alerts: [], discovery: [],
                       mcp_tools: ['physical_list', 'physical_execute', 'physical_status', 'physical_when'], next_event_id: 0 };
        if (SCENE === 'empty') return base;
        const device = (id, label, adapter, capabilities) => ({ device_id: id, label, adapter_kind: adapter, capabilities, status: 'online', simulated: false });
        base.devices = [
            device('pineacam', 'PineaCam', 'pinecone', [cap('vision.capture.v1'), cap('vision.preview.v1'), cap('vision.describe.v1'), cap('vision.detect.v1'), cap('vision.ocr.v1')]),
            device('rebot-arm', 'reBot Arm B601', 'seeed_arm', [cap('arm.home.v1'), cap('arm.stop.v1'), cap('arm.state.v1'),
                cap('arm.gesture.v1', { input_schema: { properties: { name: { enum: ['wave', 'nod', 'look_down', 'shake'] } } } })]),
            device('autonomous-lamp', 'Autonomous Lamp', 'lamp', [cap('lamp.light_on.v1'), cap('lamp.follow.v1'), cap('lamp.nod.v1'), cap('lamp.light_off.v1'), cap('lamp.look_down.v1')]),
        ];
        base.discovery = [{ connection: 'sticks3', stage: 'voice_usb', hardware: 'StickS3', transport: 'serial', first_seen_at: iso, updated_at: iso, history: [] }];
        base.events = base.devices.map(d => ({ type: 'device.joined', device_id: d.device_id, created_at: iso }));
        base.arms = { 'rebot-arm': { joints: [0, -0.5, 1.1, 0.4, 0, 0.2].map((position_rad, i) => ({ joint_id: `j${i + 1}`, position_rad })) } };
        return base;
    }
    const sceneOps = [];
    function sceneApi(path, body, method) {
        if (path.startsWith('/api/operator/state')) return sceneState();
        if (path.startsWith('/api/operator/voice-events')) return { bridge_online: true, events: [] };
        if (path === '/api/operator/invoke' && body) {
            const at = new Date().toISOString();
            const op = { operation_id: `scene-${Date.now()}`, device_id: body.device_id, capability: body.capability, arguments: body.arguments, state: 'succeeded', created_at: at, finished_at: at, result: {} };
            sceneOps.unshift(op);
            return op;
        }
        if (method !== 'GET') return { ok: true };
        throw Object.assign(new Error('Not available in this scene'), { code: 'SCENE' });
    }

    // ---------- API ----------
    async function api(path, body, method = body ? 'POST' : 'GET') {
        if (SCENE) return sceneApi(path, body, method);
        const response = await fetch(path, {
            method, cache: 'no-store', body: body ? JSON.stringify(body) : undefined,
            headers: { Authorization: `Bearer ${token}`, ...(body ? { 'Content-Type': 'application/json' } : {}) },
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.ok === false) {
            const error = new Error(data.error?.message || `HTTP ${response.status}`);
            error.code = data.error?.code || String(response.status);
            throw error;
        }
        return data;
    }
    function image(evidenceId) {
        if (!evidenceId) return Promise.reject(new Error('none'));
        if (!images.has(evidenceId)) {
            images.set(evidenceId, fetch(`/api/operator/evidence/${encodeURIComponent(evidenceId)}`, { headers: { Authorization: `Bearer ${token}` } })
                .then(r => { if (!r.ok) throw new Error('missing'); return r.blob(); })
                .then(blob => new Promise((resolve, reject) => {
                    const img = new Image();
                    img.onload = () => resolve(img);
                    img.onerror = reject;
                    img.src = URL.createObjectURL(blob);
                })).catch(error => { images.delete(evidenceId); throw error; }));
        }
        return images.get(evidenceId);
    }

    let timer = null, busy = false, link = 'connecting';
    const soon = (delay = 60) => { clearTimeout(timer); timer = setTimeout(refresh, delay); };
    async function refresh() {
        if (busy) return soon(150);
        busy = true;
        try {
            state = await api('/api/operator/state');
            paint();
        } catch (error) {
            if (error.code === 'UNAUTHORIZED') return signOut('That token was not accepted.');
            link = 'offline'; paint();
        } finally { busy = false; }
    }
    function paint() {
        if (!state || !renderer) return;
        document.body.dataset.link = link;
        try { renderer(model(state), state); } catch (error) { console.warn('render failed', error); }
    }
    async function follow() {
        while (token) {
            try {
                const response = await fetch(`/api/operator/stream?after_event_id=${state?.next_event_id || 0}`, { headers: { Authorization: `Bearer ${token}` } });
                if (!response.ok) throw new Error(`HTTP ${response.status}`);
                link = 'live'; paint();
                const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
                let buffer = '';
                while (true) {
                    const { value, done } = await reader.read();
                    if (done) break;
                    buffer += value;
                    let cut;
                    while ((cut = buffer.indexOf('\n\n')) >= 0) {
                        const chunk = buffer.slice(0, cut);
                        buffer = buffer.slice(cut + 2);
                        if (/^event: change/m.test(chunk)) soon();
                    }
                }
            } catch (error) { /* polling below keeps the view current */ }
            link = 'poll';
            await new Promise(resolve => setTimeout(resolve, 1500));
        }
    }

    // ---------- sign-in ----------
    function signOut(message) {
        token = null;
        try { sessionStorage.removeItem(KEY); } catch (error) { /* private window */ }
        $('#show-login').hidden = false;
        $('#show-login-error').textContent = message || '';
    }
    async function open(candidate) {
        token = candidate;
        try { state = await api('/api/operator/state'); } catch (error) {
            return signOut(error.code === 'UNAUTHORIZED' ? 'That token was not accepted.' : 'PhysicalOS is not answering yet.');
        }
        try { sessionStorage.setItem(KEY, candidate); } catch (error) { /* private window */ }
        $('#show-login').hidden = true;
        paint();
        follow();
        setInterval(() => soon(0), 3000);
        setInterval(paint, 1000);
    }

    // Every view is drawn on a fixed 1920×1080 stage and scaled to the window (1280×720 is exactly 2/3).
    function fit() {
        const stage = $('.stage');
        if (!stage) return;
        const scale = Math.min(innerWidth / 1920, innerHeight / 1080);
        stage.style.transform = `translate(${(innerWidth - 1920 * scale) / 2}px, ${(innerHeight - 1080 * scale) / 2}px) scale(${scale})`;
    }

    function start(render) {
        renderer = render;
        fit();
        addEventListener('resize', fit);
        $('#show-login-form').addEventListener('submit', event => {
            event.preventDefault();
            const input = $('#show-token');
            const candidate = input.value.trim();
            input.value = '';
            if (candidate) open(candidate);
        });
        const code = new URLSearchParams(location.hash.slice(1)).get('login');
        if (code) {
            history.replaceState(null, '', location.pathname + location.search);
            fetch('/api/console/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code }) })
                .then(async response => { const data = await response.json(); if (!response.ok) throw new Error(); return open(data.token); })
                .catch(() => signOut('That sign-in link has expired. Paste the operator token.'));
            return;
        }
        if (SCENE) {
            document.body.dataset.scene = SCENE;
            state = sceneState(); $('#show-login').hidden = true; paint();
            setInterval(() => { state = sceneState(); paint(); }, 1000);
            return;
        }
        let saved = null;
        try { saved = sessionStorage.getItem(KEY); } catch (error) { /* private window */ }
        if (saved) open(saved); else signOut('');
    }

    const CUBE = '<svg viewBox="2 2 28 28" aria-hidden="true"><path d="M4.6 10.045 L4.6 22.655 L15.4 28.955 L15.4 16.345 Z" fill="#2FA36F"/><path d="M16.6 16.345 L16.6 28.955 L27.4 22.655 L27.4 10.045 Z" fill="#1B6B48"/><path d="M16 2.695 L11.191 5.5 L16 8.305 L20.809 5.5 Z" fill="#5EE6A0"/><path d="M22 6.195 L17.191 9 L22 11.805 L26.809 9 Z" fill="#5EE6A0"/><path d="M16 9.695 L11.191 12.5 L16 15.305 L20.809 12.5 Z" fill="#5EE6A0"/><path d="M10 6.195 L5.191 9 L10 11.805 L14.809 9 Z" fill="#5EE6A0"/></svg>';
    const ago = ms => ms < 5000 ? 'just now' : ms < 60000 ? `${Math.round(ms / 1000)} s ago` : ms < 3600000 ? `${Math.round(ms / 60000)} min ago` : `${Math.round(ms / 3600000)} h ago`;

    window.Show = { start, el, image, action, CUBE, ago, $, api, refresh: () => (SCENE ? (state = sceneState(), paint()) : soon(0)), token: () => token, scene: SCENE };
})();
