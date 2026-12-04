// PhysicalOS console: renders the server snapshot, follows the change stream and runs actions.
// Everything shown comes from /api/operator/*; devices and actions are never hard-coded lists.
(() => {
    const $ = selector => document.querySelector(selector);
    const VIEWS = ['front', 'side', 'back'];
    const STAGES = [['connected', 'Connected'], ['identified', 'Identified'], ['deployed', 'Adapter deployed'],
        ['registered', 'Registered'], ['capabilities', 'Capabilities']];
    const LEVEL = { connected: 1, identified: 2, deploying: 2.5, deployed: 3, registered: 4, capabilities: 5 };
    const TITLES = {
        'vision.capture.v1': 'Capture photo', 'vision.detect.v1': 'Detect objects', 'vision.ocr.v1': 'Read text',
        'ui.display.v1': 'Show message', 'ui.prompt.v1': 'Ask the human',
        'arm.state.v1': 'Read joints', 'arm.move_joints.v1': 'Move joint', 'arm.home.v1': 'Return home',
        'arm.gripper.v1': 'Gripper', 'arm.move_pose.v1': 'Move to pose', 'arm.pick.v1': 'Pick object', 'arm.nudge.v1': 'Nudge',
        'arm.move_joint.v1': 'Turn joint', 'arm.pose.v1': 'Go to posture', 'arm.move_to.v1': 'Move to point',
        'arm.wrist_rotate.v1': 'Rotate wrist', 'arm.tool_state.v1': 'Read tool pose', 'arm.stop.v1': 'Stop arm',
    };
    const KINDS = {
        pinecone: 'PineaCam', seeed_b601_dm: 'reBot Arm B601-DM', seeed_rebot_102: 'reBot Arm 102 (leader)',
        seeed_rebot_wrist: 'reBot wrist camera', m5_stick_s3: 'M5StickS3', operator_ui: 'Operator screen',
    };
    const PREFIXES = [[/^pinecone/, 'PineaCam'], [/^stick/, 'M5StickS3'], [/^m5/, 'M5Stack CoreS3'],
        [/^rebot-.*wrist/, 'reBot wrist camera'], [/^rebot-leader/, 'reBot Arm 102 (leader)'], [/^rebot/, 'reBot Arm B601-DM']];
    const ICONS = {
        camera: '<path d="M4 8h3l2-2.5h6L17 8h3v11H4z"/><circle cx="12" cy="13.5" r="3.6"/>',
        screen: '<rect x="7" y="2.5" width="10" height="19" rx="2.5"/><path d="M10 6.5h4M10.5 18h3"/>',
        arm: '<path d="M5 21h8M9 21v-4l-3-5 6-6 5 3"/><circle cx="6" cy="12" r="1.6"/><circle cx="12" cy="6" r="1.6"/><path d="M17 9l3-1M17 9l2 3"/>',
        operator: '<rect x="3" y="4.5" width="18" height="12" rx="1.5"/><path d="M8.5 20h7M12 16.5V20"/>',
        sensor: '<circle cx="12" cy="12" r="3"/><path d="M6.3 6.3a8 8 0 0 0 0 11.4M17.7 6.3a8 8 0 0 1 0 11.4M3.5 3.5a12 12 0 0 0 0 17M20.5 3.5a12 12 0 0 1 0 17"/>',
    };

    let token = null;
    let S = null;
    let selected = null;
    let tab = 'latest';
    const nodes = { devices: new Map(), log: new Map(), plug: new Map(), voice: new Map() };
    const flashes = new Map();
    const lastStatus = new Map();
    const images = new Map();
    const armViews = new Map();
    let spotKey = '';
    let voiceExtra = [];
    let voiceCursor = 0;
    let voiceEndpoint = true;
    let seenOnce = false;

    // ---------- tiny DOM helpers ----------
    function el(tag, attrs = {}, ...children) {
        const node = document.createElement(tag);
        for (const [key, value] of Object.entries(attrs)) {
            if (value === undefined || value === null || value === false) continue;
            if (key === 'class') node.className = value;
            else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
            else if (key === 'html') node.innerHTML = value;
            else node.setAttribute(key, value === true ? '' : value);
        }
        for (const child of children.flat()) {
            if (child === null || child === undefined || child === false) continue;
            node.append(child instanceof Node ? child : document.createTextNode(String(child)));
        }
        return node;
    }
    const fill = (node, ...children) => node.replaceChildren(...children.flat().filter(c => c !== null && c !== undefined && c !== false));
    // Reinserting a node restarts its CSS animation, so only reorder when the order changed.
    function sync(container, list) {
        const same = container.children.length === list.length && list.every((node, i) => container.children[i] === node);
        if (!same) container.replaceChildren(...list);
    }
    const icon = kind => el('span', { class: 'device-icon', html: `<svg viewBox="0 0 24 24">${ICONS[kind] || ICONS.sensor}</svg>` });
    const time = iso => iso ? new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }) : '';
    function ago(iso) {
        if (!iso) return '';
        const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
        if (s < 5) return 'just now';
        if (s < 60) return `${Math.round(s)} s ago`;
        if (s < 3600) return `${Math.round(s / 60)} min ago`;
        return `${Math.round(s / 3600)} h ago`;
    }
    const rad = v => `${v >= 0 ? '+' : '−'}${Math.abs(v).toFixed(2)}`;

    // ---------- API ----------
    async function api(path, body) {
        const response = await fetch(path, {
            method: body ? 'POST' : 'GET',
            headers: { Authorization: `Bearer ${token}`, ...(body ? { 'Content-Type': 'application/json' } : {}) },
            body: body ? JSON.stringify(body) : undefined,
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.ok === false) {
            const error = new Error(data.error?.message || `HTTP ${response.status}`);
            error.code = data.error?.code || String(response.status);
            throw error;
        }
        return data;
    }
    async function image(evidenceId) {
        if (!images.has(evidenceId)) {
            images.set(evidenceId, fetch(`/api/operator/evidence/${encodeURIComponent(evidenceId)}`, {
                headers: { Authorization: `Bearer ${token}` },
            }).then(r => { if (!r.ok) throw new Error('missing'); return r.blob(); })
                .then(blob => new Promise((resolve, reject) => {
                    const img = new Image();
                    img.onload = () => resolve(img);
                    img.onerror = reject;
                    img.src = URL.createObjectURL(blob);
                })).catch(error => { images.delete(evidenceId); throw error; }));
        }
        return images.get(evidenceId);
    }

    let refreshTimer = null;
    let refreshing = false;
    function refreshSoon(delay = 80) {
        clearTimeout(refreshTimer);
        refreshTimer = setTimeout(refresh, delay);
    }
    async function refresh() {
        if (refreshing) return refreshSoon(150);
        refreshing = true;
        try {
            S = await api('/api/operator/state');
            await pollVoice();
            render();
        } catch (error) {
            if (error.code === 'UNAUTHORIZED') return logout('The operator token was rejected.');
        } finally {
            refreshing = false;
        }
    }

    async function follow() {
        const link = $('#link');
        while (token) {
            try {
                const response = await fetch(`/api/operator/stream?after_event_id=${S?.next_event_id || 0}`, {
                    headers: { Authorization: `Bearer ${token}` },
                });
                if (!response.ok) throw new Error(`HTTP ${response.status}`);
                link.dataset.state = 'live'; link.textContent = 'live';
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
                        if (/^event: change/m.test(chunk)) refreshSoon();
                    }
                }
            } catch (error) {
                /* fall back to polling below */
            }
            link.dataset.state = 'poll'; link.textContent = 'polling';
            await new Promise(resolve => setTimeout(resolve, 1500));
        }
    }

    async function pollVoice() {
        if (!voiceEndpoint) return;
        try {
            const data = await api(`/api/operator/voice-events?after_event_id=${voiceCursor}`);
            for (const item of data.events || []) voiceExtra.push(item);
            voiceExtra = voiceExtra.slice(-60);
            voiceCursor = data.next_event_id ?? voiceCursor;
        } catch (error) {
            // Optional endpoint from the voice bridge; journal events still arrive through /state.
            voiceEndpoint = false;
            setTimeout(() => { voiceEndpoint = true; }, 30000);
        }
    }

    // ---------- naming ----------
    function capTitle(name) {
        if (TITLES[name]) return TITLES[name];
        const parts = name.replace(/\.v\d+$/, '').split('.');
        const words = parts.slice(1).join(' ').replace(/_/g, ' ');
        return `${parts[0][0].toUpperCase()}${parts[0].slice(1)} · ${words}`;
    }
    function deviceName(device) {
        if (!device) return 'Unknown device';
        if (KINDS[device.adapter_kind]) return KINDS[device.adapter_kind];
        const match = PREFIXES.find(([pattern]) => pattern.test(device.device_id));
        if (match) return match[1];
        return device.label.replace(/^SIMULATED\s+/i, '');
    }
    function deviceKind(device) {
        const names = device.capabilities.map(c => c.name);
        if (device.adapter_kind === 'operator_ui') return 'operator';
        if (names.some(n => n.startsWith('arm.'))) return 'arm';
        if (names.includes('vision.capture.v1')) return 'camera';
        if (names.some(n => n.startsWith('ui.') || n.startsWith('audio.'))) return 'screen';
        return 'sensor';
    }
    const byId = id => S?.devices.find(d => d.device_id === id);
    function transport(device) {
        if (device.virtual) return ['Browser'];
        if (device.simulated) {
            const t = { network: 'USB network', usb: 'USB', serial: 'USB serial', wifi: 'Wi-Fi' }[device.transport];
            return [t || 'Local'];
        }
        const labels = [];
        const attach = { network: 'USB network', usb: 'USB', serial: 'USB serial', wifi: 'Wi-Fi' }[device.transport];
        if (attach) labels.push(attach);
        const peer = { host: 'Local adapter', usb: 'USB link', lan: device.transport === 'wifi' ? null : 'Wi-Fi/LAN link' }[device.peer];
        if (peer && !(attach && peer === 'Local adapter')) labels.push(peer);
        return labels.length ? labels : ['—'];
    }

    // ---------- header ----------
    function renderHeader() {
        const profile = $('#profile');
        profile.hidden = false;
        profile.className = `profile ${S.profile}`;
        profile.textContent = S.profile === 'simulation' ? 'SIMULATED' : 'PHYSICAL';
        const bar = $('#mission-bar');
        const mission = S.mission;
        const sig = JSON.stringify(mission ? [mission.mission_id, mission.status, mission.accepted_views, mission.goal_text] : null);
        if (bar.dataset.sig === sig) return;
        bar.dataset.sig = sig;
        const actions = el('div', { class: 'mission-actions' });
        const control = (label, action, extra = {}, cls = 'btn') => el('button', {
            class: cls, type: 'button', onclick: async event => {
                event.currentTarget.disabled = true;
                try {
                    await api('/api/operator/control', { action, idempotency_key: crypto.randomUUID(), mission_id: mission?.mission_id, ...extra });
                } catch (error) { toast(error.message); }
                refreshSoon(0);
            },
        }, label);
        if (!mission || ['completed', 'cancelled'].includes(mission.status)) {
            const doneViews = mission ? VIEWS.filter(v => mission.accepted_views[v]).length : 0;
            bar.replaceChildren(
                mission ? el('span', { class: `mission-state ${mission.status}` }, mission.status) : el('span', { class: 'mission-state' }, 'no mission'),
                mission ? el('span', { class: 'progress' }, VIEWS.map(v => el('i', { class: mission.accepted_views[v] ? 'on' : '' })), ` ${doneViews}/3`) : '',
                el('span', { class: 'goal' }, mission ? mission.goal_text : 'Waiting for OpenClaw to start a mission'),
                el('div', { class: 'mission-actions' }, control('New session', 'create')));
            return;
        }
        const done = VIEWS.filter(v => mission.accepted_views[v]).length;
        if (mission.status === 'active') {
            actions.append(control('Pause', 'pause'));
            if (done === 3) actions.append(el('button', { class: 'btn', type: 'button', onclick: approvalDialog }, 'Request approval'));
        }
        if (mission.status === 'paused') actions.append(control('Resume', 'resume'));
        actions.append(control('Cancel', 'cancel', {}, 'btn warn'));
        bar.replaceChildren(
            el('span', { class: `mission-state ${mission.status}` }, mission.status.replace('_', ' ')),
            el('span', { class: 'progress' }, VIEWS.map(v => el('i', { class: mission.accepted_views[v] ? 'on' : '' })), ` ${done}/3`),
            el('span', { class: 'goal', title: mission.goal_text }, mission.goal_text),
            actions);
    }
    function tick() {
        $('#clock').textContent = time(new Date().toISOString());
        if (S) $('#agent-activity').textContent = S.last_agent_activity_at ? `Agent call ${ago(S.last_agent_activity_at)}` : 'No agent call yet';
    }

    // ---------- plug & play ----------
    function renderPlug() {
        const now = Date.now();
        const items = (S.discovery || []).filter(item => {
            const age = (now - new Date(item.updated_at).getTime()) / 1000;
            if (item.stage === 'disconnected') return age < 15;
            if (item.stage === 'capabilities') {
                // A device already attached when discovery started reports every stage at once: no ceremony.
                const took = (new Date(item.updated_at) - new Date(item.first_seen_at)) / 1000;
                return took > 1.5 && age < 20;
            }
            return age < 180;
        }).slice(-3);
        sync($('#plug'), items.map(item => {
            const level = LEVEL[item.stage] || 0;
            let card = nodes.plug.get(item.connection);
            if (!card || card.dataset.first !== item.first_seen_at) {
                card = el('article', { 'data-first': item.first_seen_at });
                nodes.plug.set(item.connection, card);
            }
            const sig = `${item.stage}|${item.updated_at}`;
            if (card.dataset.sig === sig) return card;
            card.dataset.sig = sig;
            card.className = `attach ${item.stage === 'unknown' ? 'unknown' : ''} ${item.stage === 'disconnected' ? 'disconnected' : ''} ${item.stage === 'capabilities' ? 'done' : ''}`;
            card.replaceChildren();
            const name = item.hardware ? item.hardware.replace(/^SIMULATED\s+/, '') : (item.product || 'USB device');
            const transportName = { network: 'USB network', usb: 'USB', serial: 'USB serial', wifi: 'Wi-Fi' }[item.transport];
            card.append(el('div', { class: 'ident' },
                el('b', {}, item.stage === 'disconnected' ? `${name} unplugged` : name),
                el('span', { class: 'sub' }, [item.device_id, transportName, item.vid && `${item.vid}:${item.pid}`].filter(Boolean).join(' · ')),
                item.hardware?.startsWith('SIMULATED') ? el('span', {}, el('span', { class: 'tag sim' }, 'SIMULATED')) : null));
            if (item.stage === 'unknown') {
                card.append(el('div', { class: 'note' }, 'Unknown device. Its report is ready for the learn-unknown-device skill.'));
            } else if (item.stage === 'disconnected') {
                card.append(el('div', { class: 'note' }, 'Session closed. The server marks it offline after the heartbeat timeout.'));
            } else {
                card.append(el('div', { class: 'stages' }, STAGES.map(([key, label], i) => {
                    const k = i + 1;
                    const history = (item.history || []).find(h => h.stage === key || (key === 'deployed' && h.stage === 'deploying'));
                    const cls = level >= k ? 'on' : Math.ceil(level) === k ? 'wait' : '';
                    return el('div', { class: `stage ${cls} ${Math.ceil(level) === k && level >= k ? 'now' : ''}` }, label,
                        el('small', {}, history ? `${time(history.at)}${history.detail ? ` · ${history.detail}` : ''}` : ''));
                })));
                if (item.stage === 'error') card.append(el('div', { class: 'note' }, item.detail));
                if (item.capabilities?.length) card.append(el('div', { class: 'caps' }, item.capabilities.map(c => el('span', { class: 'tag' }, c))));
            }
            return card;
        }));
    }

    // ---------- devices ----------
    function facts(device) {
        const out = [];
        for (const cap of device.capabilities) {
            for (const [key, value] of Object.entries(cap.properties || {})) {
                if (['string', 'number', 'boolean'].includes(typeof value)) out.push([key.replace(/_/g, ' '), typeof value === 'number' ? +value.toFixed(3) : String(value)]);
            }
        }
        for (const [key, value] of Object.entries(device.metadata || {})) {
            if (['string', 'number', 'boolean'].includes(typeof value)) out.push([key.replace(/_/g, ' '), String(value)]);
        }
        const arm = S.arms?.[device.device_id];
        if (arm?.joints?.length) out.push(['joints', `${arm.joints.length} read`]);
        const lastCapture = S.operations.find(op => op.device_id === device.device_id && op.evidence_id);
        if (lastCapture) out.push(['last photo', time(lastCapture.finished_at)]);
        return out.slice(0, 6);
    }
    function renderDevices() {
        const devices = [...S.devices].sort((a, b) => (a.status === 'online' ? 0 : 1) - (b.status === 'online' ? 0 : 1)
            || (a.virtual ? 1 : 0) - (b.virtual ? 1 : 0) || a.device_id.localeCompare(b.device_id));
        const now = Date.now();
        $('#body-count').textContent = `${devices.filter(d => d.status === 'online').length} online · ${devices.length} known`;
        const list = devices.map(device => {
            const id = device.device_id;
            const previous = lastStatus.get(id);
            if (previous !== undefined && previous !== device.status) flashes.set(id, { kind: device.status === 'online' ? 'fresh' : 'gone', until: now + 1500 });
            if (previous === undefined && seenOnce) flashes.set(id, { kind: 'fresh', until: now + 1500 });
            lastStatus.set(id, device.status);
            let node = nodes.devices.get(id);
            if (!node) {
                node = el('article');
                node.addEventListener('animationend', () => { const f = flashes.get(id); if (f) f.until = 0; node.classList.remove('fresh', 'gone'); });
                nodes.devices.set(id, node);
            }
            const flash = flashes.get(id);
            node.className = `device ${device.status === 'online' ? '' : 'offline'} ${flash && flash.until > now ? flash.kind : ''}`;
            const busy = device.busy_resources || [];
            fill(node,
                el('div', { class: 'device-head' }, icon(deviceKind(device)),
                    el('div', {}, el('div', { class: 'device-name' }, deviceName(device)), el('div', { class: 'device-id' }, id)),
                    el('span', { class: 'status' }, device.status)),
                el('div', { class: 'meta' },
                    device.simulated ? el('span', { class: 'tag sim' }, 'SIMULATED') : null,
                    device.virtual ? el('span', { class: 'tag virtual' }, 'virtual') : null,
                    transport(device).map(t => el('span', { class: 'tag' }, t)),
                    el('span', { class: 'tag' }, `epoch ${device.connection_epoch}`),
                    el('span', { class: 'tag', title: device.boot_id }, `seen ${ago(device.last_seen_at)}`),
                    busy.length ? el('span', { class: 'tag busy' }, `busy: ${busy.join(', ')}`) : null),
                facts(device).length ? el('div', { class: 'data-row' }, facts(device).map(([k, v]) => el('div', { class: 'datum' }, el('b', {}, v), el('span', {}, k)))) : null,
                el('div', { class: 'caps-list' }, device.capabilities.map(cap => el('button', {
                    type: 'button', class: `cap ${cap.health}`, title: cap.name,
                    disabled: device.status !== 'online' || cap.health !== 'ready' || device.virtual,
                    onclick: () => openAction(device, cap),
                }, el('span', { class: 'dot' }), capTitle(cap.name), cap.declared_by_device ? el('span', { class: 'declared' }, 'declared') : null))));
            return node;
        });
        if (!list.length) list.push(el('div', { class: 'empty' }, S.profile === 'physical'
            ? 'No hardware yet. Plug a PineaCam, StickS3 or the reBot arm by USB.' : 'No simulated devices are online.'));
        sync($('#devices'), list);
        seenOnce = true;
    }

    // ---------- mission views ----------
    function renderViews() {
        const mission = S.mission;
        $('#views').replaceChildren(...VIEWS.map(view => {
            const evidenceId = mission?.accepted_views?.[view];
            const evidence = mission?.evidences?.find(e => e.evidence_id === evidenceId);
            const box = el('div', { class: `view ${evidenceId ? 'ok' : ''}` }, el('span', { class: 'label' }, `${view}${evidenceId ? ' ✓' : ''}`));
            if (evidenceId) {
                image(evidenceId).then(img => box.prepend(el('img', { src: img.src, alt: `${view} view` }))).catch(() => {});
                const marker = evidence?.validation?.matched_marker;
                box.append(el('span', { class: 'marker' }, [marker !== undefined && marker !== null ? `marker ${marker}` : '', evidence ? deviceShort(evidence.device_id) : ''].filter(Boolean).join(' · ')));
                if (evidence?.simulated) box.append(el('span', { class: 'tag sim', style: 'position:absolute;right:.5rem;top:.5rem' }, 'SIMULATED'));
            } else {
                box.append(el('span', { class: 'pending' }, mission ? 'Pending' : 'No mission'));
            }
            return box;
        }));
    }
    const deviceShort = id => { const d = byId(id); return d ? `${deviceName(d)} ${id.match(/\d+$/)?.[0] || ''}`.trim() : id; };

    // ---------- summaries ----------
    function inner(op) { return op.result?.result ?? op.result; }
    function summary(op) {
        if (op.error) return op.error.message || op.error.code;
        const args = op.arguments || {};
        const r = inner(op) || {};
        switch (op.capability) {
            case 'vision.capture.v1': {
                if (!op.evidence_id) return `${args.target_view} view`;
                const v = op.validation || {};
                return v.accepted ? `${args.target_view} view verified · marker ${v.matched_marker}` : `${args.target_view} · not accepted (${(v.reason || 'unverified').replace(/_/g, ' ')})`;
            }
            case 'vision.detect.v1':
                return r.boxes ? `${r.boxes.length} object${r.boxes.length === 1 ? '' : 's'}: ${r.boxes.slice(0, 3).map(b => `${b.label} ${Math.round(b.score * 100)}%`).join(', ')}` : `on ${args.source}`;
            case 'vision.ocr.v1':
                return r.lines ? (r.lines.map(l => `“${l.text}”`).join(' ') || 'no text') : `on ${args.source}`;
            case 'ui.display.v1': return `“${args.text}”`;
            case 'ui.prompt.v1': return `“${args.prompt}”${op.interaction?.answer ? ` → ${op.interaction.answer}` : op.interaction ? ` · ${op.interaction.state}` : ''}`;
            default: {
                if (Array.isArray(r.joints)) return r.joints.map(j => `J${j.joint_id} ${rad(j.position_rad)}`).join('  ');
                if (r.joint_id !== undefined && r.position_rad !== undefined) return `J${r.joint_id} → ${rad(r.position_rad)} rad`;
                const text = JSON.stringify(Object.keys(r).length ? r : args);
                return text === '{}' ? '' : text;
            }
        }
    }

    // ---------- log ----------
    const EVENT_TEXT = {
        'device.joined': e => `${deviceShort(e.device_id)} joined · epoch ${e.payload.connection_epoch}`,
        'device.offline': e => `${deviceShort(e.device_id)} went offline${e.payload.reason ? ` (${e.payload.reason.replace(/_/g, ' ')})` : ''}`,
        'view.accepted': e => `View ${e.payload.view} accepted`,
        'mission.created': () => 'Mission created',
        'mission.paused': e => `Mission paused${e.payload.reason ? ` · ${e.payload.reason}` : ''}`,
        'mission.active': () => 'Mission active',
        'mission.awaiting_approval': () => 'Waiting for human approval',
        'mission.completed': () => 'Mission completed · approved',
        'mission.cancelled': e => `Mission cancelled${e.payload.reason ? ` · ${e.payload.reason.replace(/_/g, ' ')}` : ''}`,
        'agent.note': e => `Agent: ${e.payload.text}`,
        'interaction.responded': e => `Human answered “${e.payload.choice_id}”`,
        'discovery.unknown': e => `Unknown USB device ${e.payload.vid || ''}:${e.payload.pid || ''} ${e.payload.product || ''}`,
    };
    function renderLog() {
        const ops = S.operations.map(op => ({ at: op.created_at, op }));
        const events = (S.events || []).filter(e => EVENT_TEXT[e.type]).map(e => ({ at: e.created_at, event: e }));
        const items = [...ops, ...events].sort((a, b) => b.at.localeCompare(a.at)).slice(0, 90);
        $('#log-count').textContent = `${S.operations.length} recent`;
        const now = Date.now();
        const list = items.map(item => {
            const key = item.op ? item.op.operation_id : `e${item.event.event_id}`;
            let node = nodes.log.get(key);
            if (!node) {
                node = el('li');
                node.dataset.enter = now - new Date(item.at).getTime() < 10000 ? '1' : '';
                node.addEventListener('animationend', () => { node.dataset.enter = ''; node.classList.remove('enter'); });
                nodes.log.set(key, node);
            }
            if (item.event) {
                node.className = `entry event-line ${node.dataset.enter ? 'enter' : ''}`;
                node.replaceChildren(el('time', {}, time(item.at)), el('div', { class: 'what' }, EVENT_TEXT[item.event.type](item.event)));
                return node;
            }
            const op = item.op;
            const device = byId(op.device_id);
            node.className = `entry ${selected === op.operation_id ? 'selected' : ''} ${node.dataset.enter ? 'enter' : ''}`;
            node.onclick = () => { selected = op.operation_id; tab = 'op'; render(); };
            fill(node,
                el('time', {}, time(op.created_at)),
                el('div', { class: 'what' }, capTitle(op.capability), el('span', { class: 'on' }, deviceShort(op.device_id))),
                el('div', { class: 'detail', title: summary(op) }, summary(op)),
                el('div', { class: 'row' },
                    el('span', { class: `who ${op.requested_by}` }, op.requested_by),
                    el('span', { class: `state ${op.state}` }, op.state),
                    device?.simulated ? el('span', { class: 'tag sim' }, 'SIMULATED') : null,
                    op.finished_at && op.dispatched_at ? el('span', { class: 'tag' }, `${Math.max(0, new Date(op.finished_at) - new Date(op.created_at))} ms`) : null));
            return node;
        });
        if (!list.length) list.push(el('li', { class: 'empty' }, 'No actions yet. Ask OpenClaw for something, or press a capability on the left.'));
        sync($('#log'), list);
    }

    // ---------- voice ----------
    function renderVoice() {
        const fromJournal = (S.voice || []).map(e => ({ id: `j${e.event_id}`, type: e.type, created_at: e.created_at, ...e.payload }));
        const seen = new Set(fromJournal.map(v => `${v.turn_id}|${v.type}|${v.text}`));
        const extra = voiceExtra.filter(v => !seen.has(`${v.turn_id}|${v.type}|${v.text}`)).map(v => ({ id: `v${v.event_id}`, ...v }));
        const items = [...fromJournal, ...extra].sort((a, b) => (a.created_at || '').localeCompare(b.created_at || '')).slice(-30);
        const box = $('#voice');
        if (!items.length) {
            box.replaceChildren(el('div', { class: 'empty' }, 'Hold a button on the StickS3 and speak. The transcript and the agent’s answer appear here.'));
            return;
        }
        const role = type => type === 'voice.transcription' ? ['user', 'Heard'] : type === 'voice.response' ? ['agent', 'Agent'] : ['step', type.replace('voice.', '')];
        const before = box.lastElementChild;
        sync(box, items.map(item => {
            if (nodes.voice.has(item.id)) return nodes.voice.get(item.id);
            const [cls, label] = role(item.type);
            const text = item.text || (item.details ? JSON.stringify(item.details) : '');
            const node = el('div', { class: `bubble ${cls}` }, el('small', {}, `${label} · ${time(item.created_at)}${item.language ? ` · ${item.language}` : ''}`), text);
            nodes.voice.set(item.id, node);
            return node;
        }));
        if (box.lastElementChild !== before) box.scrollTop = box.scrollHeight;
    }

    // ---------- spotlight ----------
    function visual(op) { return op && (op.evidence_id || ['vision.detect.v1', 'vision.ocr.v1'].includes(op.capability)); }
    function renderSpotlight() {
        const arms = S.devices.filter(d => deviceKind(d) === 'arm');
        const latest = S.operations.find(op => op.capability !== 'ui.prompt.v1' || op.requested_by !== 'system');
        const latestVisual = S.operations.find(op => visual(op) && op.state === 'succeeded');
        const tabs = [['latest', 'Latest'], ['photo', 'Last photo'], ...arms.map(d => [`arm:${d.device_id}`, `${deviceName(d).split(' (')[0]} · ${d.device_id}`])];
        if (selected) tabs.push(['op', 'Selected']);
        if (!tabs.some(([k]) => k === tab)) tab = 'latest';
        $('#stage-tabs').replaceChildren(...tabs.map(([key, label]) => el('button', {
            type: 'button', role: 'tab', 'aria-selected': String(key === tab), onclick: () => { tab = key; if (key !== 'op') selected = null; render(); },
        }, label)));
        let target = null;
        let armId = null;
        if (tab === 'op') target = S.operations.find(op => op.operation_id === selected);
        else if (tab === 'photo') target = latestVisual;
        else if (tab.startsWith('arm:')) armId = tab.slice(4);
        else if (latest?.capability.startsWith('arm.')) armId = latest.device_id;
        else target = latest;
        const box = $('#spotlight');
        if (armId) {
            const key = `arm:${armId}`;
            let view = armViews.get(armId);
            if (!view) { view = buildArm(armId); armViews.set(armId, view); }
            updateArm(view, armId);
            if (spotKey !== key) { box.replaceChildren(view.node); spotKey = key; view.view.kick(); }
            return;
        }
        if (!target) {
            spotKey = '';
            box.replaceChildren(el('div', { class: 'frame' }, el('div', { class: 'placeholder' }, 'Results appear here: photos, detections drawn on the frame, OCR text and arm motion.')));
            return;
        }
        const key = `${target.operation_id}:${target.state}:${target.interaction?.state || ''}`;
        if (key === spotKey) return;
        spotKey = key;
        box.replaceChildren(shot(target));
    }

    function shot(op) {
        const device = byId(op.device_id);
        const r = inner(op) || {};
        const node = el('article', { class: 'shot' });
        node.append(el('div', { class: 'shot-head' },
            el('div', {}, el('div', { class: 'eyebrow' }, `${deviceShort(op.device_id)} · ${op.requested_by}`), el('h3', {}, capTitle(op.capability))),
            el('div', { class: 'when' }, `${time(op.created_at)} · `, el('span', { class: `state ${op.state}` }, op.state))));
        const frame = el('div', { class: 'frame' });
        node.append(frame);
        const foot = el('div', { class: 'shot-foot' });
        node.append(foot);
        if (device?.simulated) foot.append(el('div', {}, el('span', { class: 'tag sim' }, 'SIMULATED'), ' Fixture images and canned inference results.'));
        const evidenceId = op.evidence_id || (op.arguments?.source === 'evidence' ? op.arguments.evidence_id : null);
        const isVision = visual(op);
        if (isVision) {
            const canvas = el('canvas');
            frame.append(canvas);
            const draw = img => paint(canvas, img, op, r);
            if (evidenceId) image(evidenceId).then(draw).catch(() => draw(null));
            else draw(null);
            if (!evidenceId && op.capability !== 'vision.capture.v1') foot.append(el('div', { class: 'muted small' }, 'Analysed a live frame on the device. The frame itself was not uploaded, so boxes are drawn on a blank canvas of the same size.'));
        } else if (['ui.prompt.v1', 'ui.display.v1'].includes(op.capability)) {
            const args = op.arguments || {};
            const choices = (args.choices || []).map(c => el('span', { class: `choice ${op.interaction?.answer === c.id ? 'picked' : ''}` }, c.label));
            frame.append(el('div', { class: 'said' }, el('p', {}, `“${args.prompt || args.text}”`),
                choices.length ? el('div', { class: 'choices' }, choices) : null,
                op.interaction ? el('div', { class: 'muted' }, op.interaction.answer ? `Answered: ${op.interaction.answer}` : `Interaction ${op.interaction.state}`) : null));
        } else {
            frame.append(el('div', { class: 'placeholder' }, op.state === 'succeeded' ? 'Completed' : op.state));
        }
        if (op.capability === 'vision.capture.v1' && op.validation) {
            const v = op.validation;
            foot.append(el('div', { class: `verdict ${v.accepted ? 'ok' : 'no'}` }, v.accepted
                ? `✓ ${op.target_view} view verified · ArUco marker ${v.matched_marker}`
                : `✗ Not accepted: ${(v.reason || 'unverified').replace(/_/g, ' ')}`),
                el('div', { class: 'kv' }, el('span', { class: 'tag' }, `markers seen: ${(op.detected_markers || []).join(', ') || 'none'}`),
                    el('span', { class: 'tag' }, `${op.width}×${op.height}`), el('span', { class: 'tag' }, op.evidence_id)));
        }
        if (op.capability === 'vision.ocr.v1' && r.lines) {
            foot.append(el('div', { class: 'ocr-lines' }, r.lines.length ? r.lines.map(l => el('div', {}, l.text, el('span', {}, `${Math.round(l.score * 100)}%`))) : el('div', {}, 'No text found')));
        }
        if (op.capability === 'vision.detect.v1' && r.boxes) {
            foot.append(el('div', { class: 'kv' }, r.boxes.map(b => el('span', { class: 'tag' }, `${b.label} ${Math.round(b.score * 100)}%`)), r.model ? el('span', { class: 'tag' }, r.model) : null));
        }
        if ((!isVision && !['ui.prompt.v1', 'ui.display.v1'].includes(op.capability)) || op.error) {
            foot.append(el('div', { class: 'muted small' }, 'Arguments'), el('pre', { class: 'json' }, JSON.stringify(op.arguments, null, 2)));
            if (op.result || op.error) foot.append(el('div', { class: 'muted small' }, op.error ? 'Error' : 'Result'), el('pre', { class: 'json' }, JSON.stringify(op.error || r, null, 2)));
        }
        return node;
    }

    function paint(canvas, img, op, r) {
        const width = img?.naturalWidth || r.width || op.width || 640;
        const height = img?.naturalHeight || r.height || op.height || 480;
        canvas.width = width; canvas.height = height;
        const ctx = canvas.getContext('2d');
        if (img) ctx.drawImage(img, 0, 0, width, height);
        else {
            ctx.fillStyle = '#0a0e11'; ctx.fillRect(0, 0, width, height);
            ctx.strokeStyle = 'rgba(120,160,170,.12)'; ctx.lineWidth = 1;
            for (let x = 0; x < width; x += 40) { ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, height); ctx.stroke(); }
            for (let y = 0; y < height; y += 40) { ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(width, y); ctx.stroke(); }
        }
        const sx = width / (r.width || width), sy = height / (r.height || height);
        const stroke = Math.max(2, width / 260);
        const font = Math.max(14, Math.round(width / 34));
        ctx.font = `700 ${font}px ui-sans-serif, system-ui, sans-serif`;
        const label = (text, x, y, color) => {
            const w = ctx.measureText(text).width + font * 0.6;
            ctx.fillStyle = color; ctx.fillRect(x, Math.max(0, y - font * 1.3), w, font * 1.3);
            ctx.fillStyle = '#04140c'; ctx.fillText(text, x + font * 0.3, Math.max(font, y - font * 0.32));
        };
        (r.boxes || []).forEach(b => {
            ctx.strokeStyle = '#6cf0a8'; ctx.lineWidth = stroke;
            ctx.strokeRect(b.x * sx, b.y * sy, b.w * sx, b.h * sy);
            label(`${b.label} ${Math.round(b.score * 100)}%`, b.x * sx, b.y * sy, '#6cf0a8');
        });
        (r.lines || []).forEach(l => {
            ctx.beginPath();
            l.box.forEach(([x, y], i) => i ? ctx.lineTo(x * sx, y * sy) : ctx.moveTo(x * sx, y * sy));
            ctx.closePath(); ctx.strokeStyle = '#5ad8ff'; ctx.lineWidth = stroke; ctx.stroke();
            const [x, y] = l.box[0];
            label(l.text, x * sx, y * sy, '#5ad8ff');
        });
        if (op.capability === 'vision.capture.v1' && op.validation) {
            label(op.validation.accepted ? `✓ ${op.target_view} · marker ${op.validation.matched_marker}` : `✗ ${(op.validation.reason || '').replace(/_/g, ' ')}`,
                font * 0.6, font * 1.9, op.validation.accepted ? '#6cf0a8' : '#ff6f61');
        }
    }

    // ---------- arm ----------
    function buildArm(deviceId) {
        const canvas = el('canvas');
        const view = new window.ArmModel.ArmView(canvas);
        const side = el('div', { class: 'arm-side' });
        const caption = el('div', { class: 'caption' });
        const node = el('div', { class: 'arm' }, el('div', { class: 'arm-canvas' }, canvas, caption), side);
        return { node, view, side, caption, deviceId, sig: '' };
    }
    function jointArray(arm) {
        const q = [];
        for (const j of arm?.joints || []) {
            const index = (arm.leader ? j.joint_id + 1 : j.joint_id) - 1;
            if (index >= 0 && index < 7) q[index] = j.position_rad;
        }
        return q;
    }
    function updateArm(ui, deviceId) {
        const device = byId(deviceId);
        const arm = S.arms?.[deviceId];
        const q = jointArray(arm);
        ui.view.set(q);
        fill(ui.caption, el('b', {}, deviceName(device)),
            arm?.updated_at ? `Joint state ${ago(arm.updated_at)} · URDF kinematic model · drag to orbit` : 'No joint reading yet · press Read joints',
            device?.simulated ? el('div', {}, el('span', { class: 'tag sim' }, 'SIMULATED')) : null);
        const caps = Object.fromEntries((device?.capabilities || []).map(c => [c.name, c]));
        const online = device?.status === 'online';
        const sig = JSON.stringify([q, Object.keys(caps), online]);
        if (sig === ui.sig) return;
        ui.sig = sig;
        const rows = window.ArmModel.LIMITS.map(([low, high], i) => {
            const value = q[i];
            const pct = value === undefined ? null : Math.min(100, Math.max(0, (value - low) / (high - low) * 100));
            return el('div', { class: 'joint' }, el('span', { class: 'name' }, i === 6 ? 'Grip' : `J${i + 1}`),
                el('span', { class: 'bar' }, pct === null ? null : el('i', { style: `left:calc(${pct}% - 1.5px)` })),
                el('span', { class: 'val' }, value === undefined ? '—' : `${rad(value)} rad`));
        });
        const run = (name, args) => el('button', {
            class: 'btn', type: 'button', disabled: !online || !caps[name] || caps[name].health !== 'ready',
            onclick: () => invoke(device, name, args),
        });
        const jog = el('div', { class: 'jog' });
        const button = (name, args, text, cls = 'btn') => Object.assign(run(name, args), { textContent: text, className: cls });
        if (caps['arm.stop.v1']) jog.append(button('arm.stop.v1', {}, 'STOP', 'btn wide stop'));
        if (caps['arm.state.v1']) jog.append(button('arm.state.v1', {}, 'Read joints', 'btn wide'));
        else if (caps['arm.tool_state.v1']) jog.append(button('arm.tool_state.v1', {}, 'Read joints', 'btn wide'));
        const nudge = caps['arm.nudge.v1'];
        (nudge?.input_schema?.properties?.direction?.enum || []).forEach(direction =>
            jog.append(button('arm.nudge.v1', { direction, cm: 1 }, `Nudge ${direction}`)));
        const turn = caps['arm.move_joint.v1'];
        if (turn) {
            const step = Math.min(10, turn.input_schema?.properties?.delta_deg?.maximum ?? 10);
            for (let id = 1; id <= 6; id++) {
                jog.append(button('arm.move_joint.v1', { joint: id, delta_deg: -step }, `J${id} −${step}°`));
                jog.append(button('arm.move_joint.v1', { joint: id, delta_deg: step }, `J${id} +${step}°`));
            }
        }
        (caps['arm.pose.v1']?.input_schema?.properties?.name?.enum || []).forEach(name =>
            jog.append(button('arm.pose.v1', { name }, `Pose ${name.replace(/_/g, ' ')}`)));
        const move = caps['arm.move_joints.v1']?.input_schema?.properties?.delta_rad ? caps['arm.move_joints.v1'] : null;
        if (move) {
            const max = move.input_schema?.properties?.delta_rad?.maximum ?? 0.2;
            const step = Math.min(0.15, max);
            const ids = move.input_schema?.properties?.joint_id?.enum || [1];
            ids.forEach(id => {
                jog.append(Object.assign(run('arm.move_joints.v1', { joint_id: id, delta_rad: -step }), { textContent: `J${id} −` }));
                jog.append(Object.assign(run('arm.move_joints.v1', { joint_id: id, delta_rad: step }), { textContent: `J${id} +` }));
            });
        }
        const grip = caps['arm.gripper.v1'];
        if (grip) {
            const props = grip.input_schema?.properties || {};
            if (props.delta_rad) {
                const step = Math.min(0.05, props.delta_rad.maximum ?? 0.05);
                jog.append(Object.assign(run('arm.gripper.v1', { delta_rad: step }), { textContent: 'Grip open' }));
                jog.append(Object.assign(run('arm.gripper.v1', { delta_rad: -step }), { textContent: 'Grip close' }));
            } else {
                const [field, spec] = Object.entries(props).find(([, s]) => s.enum) || [];
                (spec?.enum || []).filter(value => value !== 'percent').forEach(value => jog.append(button('arm.gripper.v1', { [field]: value }, `Grip ${value}`)));
            }
        }
        if (caps['arm.home.v1']) jog.append(Object.assign(run('arm.home.v1', {}), { textContent: 'Home base', className: 'btn wide' }));
        ui.side.replaceChildren(el('div', { class: 'section-title' }, 'Joints'), ...rows, jog);
    }

    // ---------- actions ----------
    function toast(message) {
        const card = $('#prompt');
        if (!card.hidden && card.dataset.mode === 'prompt') return;
        card.dataset.mode = 'toast';
        $('#prompt-kind').textContent = 'Notice';
        $('#prompt-text').textContent = message;
        $('#prompt-choices').replaceChildren();
        card.hidden = false;
        clearTimeout(toast.timer);
        toast.timer = setTimeout(() => { if (card.dataset.mode === 'toast') card.hidden = true; }, 5000);
    }
    async function invoke(device, capability, args) {
        try {
            const result = await api('/api/operator/invoke', {
                device_id: device.device_id, capability, arguments: args, idempotency_key: `console-${crypto.randomUUID()}`,
            });
            if (!capability.startsWith('arm.')) { selected = result.operation_id; tab = 'op'; }
            refreshSoon(0);
            return result;
        } catch (error) {
            toast(`${capTitle(capability)} on ${device.device_id}: ${error.message}`);
            throw error;
        }
    }

    function fieldFor(name, schema, required) {
        const id = `f-${name}`;
        const help = [schema.description, schema.minimum !== undefined || schema.maximum !== undefined ? `range ${schema.minimum ?? '−∞'} … ${schema.maximum ?? '∞'}` : '', required ? '' : 'optional'].filter(Boolean).join(' · ');
        let input;
        let read;
        if (schema.enum) {
            input = el('select', { id }, required ? null : el('option', { value: '' }, '—'), schema.enum.map(v => el('option', { value: JSON.stringify(v) }, String(v))));
            if (schema.default !== undefined) input.value = JSON.stringify(schema.default);
            read = () => input.value === '' ? undefined : JSON.parse(input.value);
        } else if (schema.type === 'number' || schema.type === 'integer') {
            const fallback = schema.default ?? (required ? Math.min(schema.maximum ?? 0, Math.max(schema.minimum ?? 0, 0)) : '');
            input = el('input', { id, type: 'number', step: schema.type === 'integer' ? 1 : 'any', min: schema.minimum, max: schema.maximum, value: fallback });
            read = () => input.value === '' ? undefined : Number(input.value);
        } else if (schema.type === 'boolean') {
            input = el('input', { id, type: 'checkbox' });
            input.checked = !!schema.default;
            read = () => input.checked;
        } else if (schema.type === 'array' && ['number', 'integer'].includes(schema.items?.type) && schema.minItems && schema.minItems === schema.maxItems) {
            const parts = Array.from({ length: schema.minItems }, (_, i) => el('input', { type: 'number', step: 'any', value: schema.default?.[i] ?? 0, 'aria-label': `${name} ${i + 1}` }));
            input = el('div', { class: 'inline' }, parts);
            read = () => parts.map(p => Number(p.value));
        } else if (schema.type === 'string') {
            input = el('input', { id, type: 'text', maxlength: schema.maxLength, value: schema.default ?? '' });
            read = () => input.value === '' && !required ? undefined : input.value;
        } else {
            input = el('textarea', { id }, JSON.stringify(schema.default ?? null, null, 2));
            read = () => JSON.parse(input.value);
        }
        return { node: el('label', { for: id }, name.replace(/_/g, ' '), input, help ? el('span', { class: 'help' }, help) : null), read: () => [name, read()] };
    }

    function builtinFields(device, cap) {
        const captures = S.operations.filter(op => op.evidence_id && op.mission_id === S.mission?.mission_id && op.state === 'succeeded');
        switch (cap.name) {
            case 'vision.capture.v1':
                return [fieldFor('target_view', { enum: VIEWS, default: S.mission?.missing_views?.[0] || 'front', description: 'mission view to verify' }, true)];
            case 'ui.display.v1':
                return [fieldFor('text', { type: 'string', maxLength: 500, default: 'Hello from PhysicalOS' }, true)];
            case 'ui.prompt.v1': {
                const prompt = fieldFor('prompt', { type: 'string', maxLength: 500, default: 'Please turn the object to show its side' }, true);
                const choices = fieldFor('choices', { type: 'string', default: 'ok:OK', description: 'id:Label, comma separated (max 3)' }, true);
                return [prompt, { node: choices.node, read: () => ['choices', choices.read()[1].split(',').map(s => s.trim()).filter(Boolean).slice(0, 3).map(item => {
                    const [id, label] = item.includes(':') ? item.split(':') : [item.toLowerCase().replace(/\W+/g, '_'), item];
                    return { id: id.trim(), label: (label || id).trim() };
                })] }];
            }
            case 'vision.detect.v1':
            case 'vision.ocr.v1': {
                const options = [['frame', 'Live frame on the device'], ...captures.slice(0, 8).map(op => [op.evidence_id, `Stored photo ${time(op.finished_at)} · ${op.target_view} · ${op.device_id}`])];
                const select = el('select', { id: 'f-source' }, options.map(([value, label]) => el('option', { value }, label)));
                return [{ node: el('label', { for: 'f-source' }, 'source', select, el('span', { class: 'help' }, 'stored photos must belong to the open mission')),
                    read: () => ['__source', select.value] }];
            }
            default: return null;
        }
    }

    let current = null;
    function openAction(device, cap) {
        const dialog = $('#action');
        $('#action-device').textContent = `${deviceName(device)} · ${device.device_id} · epoch ${device.connection_epoch}`;
        $('#action-title').textContent = capTitle(cap.name);
        $('#action-name').textContent = cap.name;
        $('#action-error').textContent = '';
        let fields = builtinFields(device, cap);
        const schema = cap.input_schema;
        if (!fields) {
            if (schema && typeof schema === 'object' && schema.type === 'object' && !schema.oneOf && !schema.anyOf) {
                const required = new Set(schema.required || []);
                fields = Object.entries(schema.properties || {}).map(([name, spec]) => fieldFor(name, spec, required.has(name)));
            } else {
                fields = [{ node: el('label', {}, 'arguments (JSON)', el('textarea', { id: 'f-raw' }, '{}')), read: () => ['__raw', JSON.parse($('#f-raw').value)] }];
            }
        }
        $('#action-fields').replaceChildren(...fields.map(f => f.node),
            ...(fields.length ? [] : [el('p', { class: 'muted' }, 'This action takes no arguments.')]));
        current = { device, cap, fields };
        dialog.showModal();
    }
    function readArguments() {
        let args = {};
        for (const field of current.fields) {
            const [name, value] = field.read();
            if (name === '__raw') args = value;
            else if (name === '__source') args = value === 'frame' ? { source: 'frame' } : { source: 'evidence', evidence_id: value };
            else if (value !== undefined) args[name] = value;
        }
        return args;
    }
    function approvalDialog() {
        const screens = S.devices.filter(d => d.status === 'online' && d.capabilities.some(c => c.name === 'ui.prompt.v1' && c.health === 'ready'));
        if (!screens.length) return toast('No online screen can show the approval.');
        $('#action-device').textContent = 'Mission';
        $('#action-title').textContent = 'Request human approval';
        $('#action-name').textContent = 'mission.request_approval';
        $('#action-error').textContent = '';
        const select = el('select', { id: 'f-target' }, screens.map(d => el('option', { value: d.device_id }, `${deviceName(d)} · ${d.device_id}`)));
        $('#action-fields').replaceChildren(el('label', { for: 'f-target' }, 'show it on', select));
        current = { approval: true, select };
        $('#action').showModal();
    }

    $('#action-form').addEventListener('submit', async event => {
        event.preventDefault();
        const button = $('#action-run');
        button.disabled = true;
        try {
            if (current.approval) {
                await api('/api/operator/control', { action: 'request_approval', idempotency_key: crypto.randomUUID(), mission_id: S.mission.mission_id, device_id: current.select.value });
                refreshSoon(0);
            } else {
                let args;
                try { args = readArguments(); } catch (error) { throw new Error('Arguments are not valid JSON'); }
                const result = await api('/api/operator/invoke', { device_id: current.device.device_id, capability: current.cap.name, arguments: args, idempotency_key: `console-${crypto.randomUUID()}` });
                selected = result.operation_id;
                tab = current.cap.name.startsWith('arm.') ? `arm:${current.device.device_id}` : 'op';
                refreshSoon(0);
            }
            $('#action').close();
        } catch (error) {
            $('#action-error').textContent = error.message;
        } finally {
            button.disabled = false;
        }
    });
    document.querySelectorAll('[data-close]').forEach(b => b.addEventListener('click', () => $('#action').close()));

    // ---------- operator device ----------
    const operatorView = {
        clear() {
            const card = $('#prompt');
            if (card.dataset.mode === 'prompt') card.hidden = true;
            card.dataset.mode = '';
        },
        message(text) {
            const card = $('#prompt');
            card.dataset.mode = 'toast';
            $('#prompt-kind').textContent = 'Message for the operator';
            $('#prompt-text').textContent = text;
            $('#prompt-choices').replaceChildren();
            card.hidden = false;
            clearTimeout(toast.timer);
            toast.timer = setTimeout(() => { if (card.dataset.mode === 'toast') card.hidden = true; }, 8000);
        },
        prompt({ text, choices, kind }, answer) {
            const card = $('#prompt');
            card.dataset.mode = 'prompt';
            clearTimeout(toast.timer);
            $('#prompt-kind').textContent = kind === 'approval' ? 'Human approval · operator screen' : 'The agent asks · operator screen';
            $('#prompt-text').textContent = text;
            const buttons = choices.map(choice => el('button', {
                type: 'button', disabled: true, 'data-choice': choice.id,
                onclick: async () => {
                    buttons.forEach(b => { b.disabled = true; });
                    const ok = await answer(choice);
                    if (!ok) buttons.forEach(b => { b.disabled = false; });
                    refreshSoon(0);
                },
            }, choice.label));
            $('#prompt-choices').replaceChildren(...buttons);
            card.hidden = false;
            return () => buttons.forEach(b => { b.disabled = false; });
        },
        status(text) { $('#link').title = text; },
    };

    // ---------- main ----------
    function render() {
        if (!S) return;
        renderHeader();
        renderPlug();
        renderDevices();
        renderViews();
        renderSpotlight();
        renderLog();
        renderVoice();
        tick();
    }

    function logout(message) {
        token = null;
        $('#login').hidden = false;
        $('#login-error').textContent = message || '';
    }

    $('#login-form').addEventListener('submit', async event => {
        event.preventDefault();
        const input = $('#token');
        const candidate = input.value.trim();
        input.value = '';
        if (!candidate) return;
        token = candidate;
        try {
            S = await api('/api/operator/state');
        } catch (error) {
            return logout(error.code === 'UNAUTHORIZED' ? 'That token was rejected.' : error.message);
        }
        $('#login').hidden = true;
        render();
        follow();
        setInterval(tick, 1000);
        setInterval(() => refreshSoon(0), 4000);
        window.OperatorScreen.start(candidate, operatorView).catch(error => toast(`Operator screen stopped (${error.message})`));
    });
})();
