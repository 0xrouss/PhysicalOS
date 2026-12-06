// PhysicalOS console: renders the server snapshot, follows the change stream and runs actions.
// Everything shown comes from /api/operator/*; devices and actions are never hard-coded lists.
(() => {
    const $ = selector => document.querySelector(selector);
    const VIEWS = ['front', 'side', 'back'];
    const STAGES = [['connected', 'Connected'], ['identified', 'Identified'], ['deployed', 'Adapter deployed'], ['capabilities', 'Online']];
    const LEARN_STAGES = [['connected', 'Connected'], ['unknown', 'Not recognised'], ['learning', 'Learned by OpenClaw'], ['capabilities', 'Online']];
    const TRANSPORTS = { network: 'USB network', usb: 'USB', serial: 'USB serial', wifi: 'Wi-Fi' };
    const WHO = { agent: 'OpenClaw', voice: 'Voice', operator: 'Console', system: 'System' };
    const STATE_TEXT = { succeeded: 'Done', failed: 'Failed', cancelled: 'Cancelled', running: 'Running…', accepted: 'Starting…', unknown: 'Unknown' };
    const LEVEL = { connected: 1, identified: 2, deploying: 2.5, deployed: 3, registered: 3.5, capabilities: 4 };
    const TITLES = {
        'vision.capture.v1': 'Capture photo', 'vision.preview.v1': 'Live view', 'vision.detect.v1': 'Detect objects', 'vision.ocr.v1': 'Read text', 'vision.describe.v1': 'Describe scene',
        'ui.display.v1': 'Show message', 'ui.prompt.v1': 'Ask a person',
        'arm.state.v1': 'Read joints', 'arm.move_joints.v1': 'Set joint angles', 'arm.home.v1': 'Return home',
        'arm.gripper.v1': 'Gripper', 'arm.move_pose.v1': 'Move to pose', 'arm.pick.v1': 'Pick object', 'arm.nudge.v1': 'Nudge',
        'arm.move_joint.v1': 'Turn joint', 'arm.pose.v1': 'Go to posture', 'arm.move_to.v1': 'Move to point',
        'arm.wrist_rotate.v1': 'Rotate wrist', 'arm.tool_state.v1': 'Read tool pose', 'arm.stop.v1': 'Stop arm',
        'arm.gesture.v1': 'Gesture', 'arm.record.v1': 'Record gesture', 'arm.replay.v1': 'Replay gesture',
        'arm.gesture_calibrate.v1': 'Calibrate spots',
    };
    // The arm library titles its gestures in Spanish for the voice bridge; the projected screen stays in English.
    const GESTURE_TEXT = {
        home: 'Rest', wave: 'Wave', nod: 'Nod yes', shake: 'Shake no', stretch: 'Stretch', look_down: 'Look at the table',
        point_camera: 'Point at the camera', pick_front: 'Pick up the piece', place_box: 'Drop in the box', pick_and_place: 'Pick and store',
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
        mic: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21"/>',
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
    let bridgeOnline = null;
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
    const words = text => { const t = String(text).replace(/[_-]+/g, ' ').trim(); return t ? t[0].toUpperCase() + t.slice(1) : t; };
    const tech = (...children) => el('span', { class: 'tech' }, ...children);

    // ---------- API ----------
    async function api(path, body, method = body ? 'POST' : 'GET') {
        const response = await fetch(path, {
            method,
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
            applyLiveCommands();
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
                link.dataset.state = 'live'; link.textContent = 'Live';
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
            link.dataset.state = 'poll'; link.textContent = 'Reconnecting';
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
            bridgeOnline = data.bridge_online ?? null;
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
        if (device.adapter_kind === 'operator_ui') return 'operator';
        return kindOf(device.capabilities.map(c => c.name));
    }
    const guessKind = text => /cam|pinecone/i.test(text) ? 'camera' : /arm|rebot/i.test(text) ? 'arm' : /stick|m5|screen/i.test(text) ? 'screen' : 'sensor';
    function kindOf(names) {
        if (names.some(n => n.startsWith('arm.'))) return 'arm';
        if (names.includes('vision.capture.v1')) return 'camera';
        if (names.some(n => n.startsWith('ui.') || n.startsWith('audio.'))) return 'screen';
        return 'sensor';
    }
    const byId = id => S?.devices.find(d => d.device_id === id);
    function transport(device) {
        if (device.virtual) return ['Browser'];
        if (device.simulated) return [TRANSPORTS[device.transport] || 'Local'];
        const labels = [];
        const attach = TRANSPORTS[device.transport];
        if (attach) labels.push(attach);
        const peer = { host: 'Local adapter', usb: 'USB link', lan: device.transport === 'wifi' ? null : 'Wi-Fi/LAN link' }[device.peer];
        if (peer && !(attach && peer === 'Local adapter')) labels.push(peer);
        return labels.length ? labels : ['—'];
    }

    // ---------- header ----------
    // Goals the server writes for missions nobody named, in the words shown on screen.
    const GOAL_TEXT = {
        'Operator console session: manual actions from the PhysicalOS screen.': 'Manual actions from this console',
        'Agent quick actions: capability calls without a mission.': 'Quick actions from OpenClaw',
    };
    const goalText = mission => GOAL_TEXT[mission.goal_text] || mission.goal_text;
    const MISSION_TEXT = { active: 'Active', awaiting_approval: 'Awaiting approval', paused: 'Paused', completed: 'Completed', cancelled: 'Cancelled' };
    function renderHeader() {
        const profile = $('#profile');
        // Simulation is the one profile the audience must be told about; Hardware is the normal case.
        profile.hidden = S.profile !== 'simulation' && !detailOn();
        profile.className = `profile ${S.profile}`;
        profile.textContent = S.profile === 'simulation' ? 'Simulation' : 'Hardware';
        profile.title = S.profile === 'simulation' ? 'Simulated devices, fixture images and canned inference' : 'Real devices';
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
                } catch (error) { toast(error.message, { error: true }); }
                refreshSoon(0);
            },
        }, label);
        const progress = done => el('span', { class: 'progress', title: `${done} of 3 views verified` },
            VIEWS.map(v => el('i', { class: mission.accepted_views[v] ? 'on' : '' })), el('span', {}, `${done}/3 views`));
        if (!mission || ['completed', 'cancelled'].includes(mission.status)) {
            const doneViews = mission ? VIEWS.filter(v => mission.accepted_views[v]).length : 0;
            fill(bar,
                mission ? el('span', { class: `mission-state ${mission.status}` }, MISSION_TEXT[mission.status] || words(mission.status)) : null,
                mission ? progress(doneViews) : null,
                el('span', { class: 'goal' }, mission ? goalText(mission) : 'No mission yet. Ask OpenClaw for something, or press any capability.'),
                el('div', { class: 'mission-actions' }, control('New mission', 'create')));
            return;
        }
        const done = VIEWS.filter(v => mission.accepted_views[v]).length;
        if (mission.status === 'active') {
            actions.append(control('Pause', 'pause'));
            if (done === 3) actions.append(el('button', { class: 'btn', type: 'button', onclick: approvalDialog }, 'Request approval'));
        }
        if (mission.status === 'paused') actions.append(control('Resume', 'resume'));
        if (mission.goal_text === 'Agent quick actions: capability calls without a mission.') {
            actions.append(control('New mission', 'create'));
        }
        actions.append(control('Cancel', 'cancel', {}, 'btn warn'));
        bar.replaceChildren(
            el('span', { class: `mission-state ${mission.status}` }, MISSION_TEXT[mission.status] || words(mission.status)),
            progress(done),
            el('span', { class: 'goal', title: mission.goal_text }, goalText(mission)),
            actions);
    }
    function tick() {
        $('#clock').textContent = time(new Date().toISOString());
        if (S) $('#agent-activity').textContent = S.last_agent_activity_at ? `OpenClaw active ${ago(S.last_agent_activity_at)}` : 'OpenClaw idle';
        if (S) renderHeadline();
        for (const timer of document.querySelectorAll('[data-since]')) {
            timer.textContent = `${Math.max(0, (Date.now() - Number(timer.dataset.since)) / 1000).toFixed(0)} s`;
        }
    }

    // ---------- the body as the audience sees it ----------
    // Registered hardware plus the StickS3 voice input, which reaches OpenClaw over USB without registering as a device.
    // This screen (operator-ui) is how the console answers prompts, not part of the body: it shows only in Details.
    const detailOn = () => document.body.classList.contains('detail');
    function voiceSticks() {
        const registered = S.devices.some(d => d.status === 'online' && /stick/i.test(`${d.adapter_kind} ${d.device_id}`));
        if (registered) return [];
        return (S.discovery || []).filter(item => item.stage === 'voice_usb');
    }
    function bodyDevices() {
        return S.devices.filter(d => !d.virtual || detailOn());
    }
    // A short, friendly reason an action cannot run right now; the health value itself stays in Details.
    function unavailableReason(device, cap) {
        if (device.status !== 'online') return `${deviceShort(device.device_id)} is offline. Plug it back in to use this.`;
        if (device.virtual) return 'This screen answers prompts from OpenClaw.';
        if (cap.health === 'ready') return '';
        if (cap.name.startsWith('vision.')) return 'The camera is not answering right now. Unplug it and plug it back in.';
        if (cap.name.startsWith('arm.')) return 'The arm is not ready. Check its power and USB cable.';
        return 'Not available right now.';
    }
    function needsAttention(device) {
        return device.status === 'online' && !device.virtual && device.capabilities.some(c => c.health !== 'ready');
    }
    function renderHeadline() {
        const box = $('#headline');
        const linked = $('#link').dataset.state === 'live';
        const setting = (S.discovery || []).find(item => !['capabilities', 'voice_usb', 'disconnected', 'error', 'unknown'].includes(item.stage)
            && Date.now() - new Date(item.updated_at).getTime() < 60000);
        const online = bodyDevices().filter(d => d.status === 'online' && !d.virtual);
        const count = online.length + voiceSticks().length;
        const trouble = online.find(needsAttention);
        const agent = S.last_agent_activity_at && Date.now() - new Date(S.last_agent_activity_at).getTime() < 600000;
        let text, tone = '';
        if (!linked && box.dataset.ever) { text = 'Reconnecting to PhysicalOS…'; tone = 'wait'; }
        else if (setting) { text = `Setting up ${setting.hardware || setting.product || 'a new device'}…`; tone = 'wait'; }
        else if (!count) { text = 'Plug in a device to start.'; tone = 'wait'; }
        else if (trouble) { text = `${deviceShort(trouble.device_id)} needs a replug`; tone = 'warn'; }
        else { text = `${count} device${count === 1 ? '' : 's'} ready${agent ? ' · OpenClaw is working' : ''}`; tone = 'ok'; }
        if (linked) box.dataset.ever = '1';
        if (box.textContent !== text) box.textContent = text;
        box.dataset.tone = tone;
    }

    // ---------- surface: what the agent sees ----------
    // Devices and capabilities grow as hardware is plugged in; the MCP tool list is fixed. Changes flash briefly so the
    // room sees two numbers move and the third stay put.
    const surfaceSeen = {};
    const surfaceMarks = {};
    function renderSurface() {
        const body = bodyDevices().filter(d => d.status === 'online' && !d.virtual);
        const tools = S.mcp_tools || [];
        const toolLine = tools.join(' · ');
        if ($('#tool-names').textContent !== toolLine) $('#tool-names').textContent = toolLine;
        const figures = [
            ['devices', 'Devices', body.length + voiceSticks().length, 'Devices online, the same count as Body'],
            ['capabilities', 'Capabilities', body.reduce((n, d) => n + d.capabilities.length, 0), 'Actions those devices declare, read by the agent with physical_list'],
            ['tools', 'MCP tools', tools.length, `One MCP server with fixed tools: ${tools.join(', ')}. Plugging in hardware adds inventory, never tools.`],
        ];
        const now = Date.now();
        let grew = false;
        for (const [key, , value] of figures) {
            const before = surfaceSeen[key];
            if (before !== undefined && before !== value) {
                surfaceMarks[key] = { delta: value - before, until: now + 8000 };
                if (key !== 'tools') grew = true;
            }
            surfaceSeen[key] = value;
        }
        if (grew && !(surfaceMarks.tools?.until > now && surfaceMarks.tools.delta)) surfaceMarks.tools = { delta: 0, until: now + 8000 };
        const key = JSON.stringify([figures, Object.entries(surfaceMarks).filter(([, m]) => m.until > now)]);
        const box = $('#surface');
        if (box.dataset.key === key) return;
        box.dataset.key = key;
        fill(box, figures.map(([name, label, value, about]) => {
            const mark = surfaceMarks[name]?.until > now ? surfaceMarks[name] : null;
            const change = !mark ? null : mark.delta ? `${mark.delta > 0 ? '+' : '−'}${Math.abs(mark.delta)}` : 'unchanged';
            return el('div', { class: `figure fig-${name} ${mark ? (mark.delta ? 'moved' : 'held') : ''}`, title: about },
                el('span', { class: 'label' }, label), el('b', {}, String(value)), change && el('span', { class: 'change' }, change));
        }));
        if (Object.values(surfaceMarks).some(m => m.until > now)) setTimeout(() => S && renderSurface(), 8100);
    }

    // ---------- plug & play ----------
    function renderPlug() {
        const now = Date.now();
        const items = (S.discovery || []).filter(item => {
            const age = (now - new Date(item.updated_at).getTime()) / 1000;
            if (item.stage === 'voice_usb') return false;
            if (item.stage === 'disconnected') return item.history?.at(-2)?.stage !== 'voice_usb' && age < 15;
            if (item.stage === 'capabilities') {
                // A device already attached when discovery started reports every stage at once: no ceremony.
                const took = (new Date(item.updated_at) - new Date(item.first_seen_at)) / 1000;
                return took > 1.5 && age < (learnedLive(item) ? 120 : presenting() ? 60 : 20);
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
            const sig = `${item.stage}|${item.updated_at}|${byId(item.device_id)?.capabilities.length || 0}`;
            if (card.dataset.sig === sig) return card;
            card.dataset.sig = sig;
            const failed = item.stage === 'error';
            const learned = learnedLive(item);
            card.className = `attach ${item.stage === 'unknown' ? 'unknown' : ''} ${item.stage === 'learning' ? 'learning' : ''} ${item.stage === 'disconnected' ? 'disconnected' : ''} ${item.stage === 'capabilities' ? 'done' : ''} ${failed ? 'failed' : ''}`;
            card.replaceChildren();
            const name = item.hardware ? item.hardware.replace(/^SIMULATED\s+/, '') : (item.product || 'USB device');
            const via = TRANSPORTS[item.transport];
            const sub = item.stage === 'disconnected' ? 'Unplugged'
                : item.stage === 'unknown' ? 'New hardware. PhysicalOS has no adapter for it yet'
                : item.stage === 'learning' ? 'OpenClaw is learning this device'
                : item.stage === 'capabilities' ? `Ready${via ? ` · over ${via}` : ''}${learned ? ` · learned live in ${learned}` : ''}`
                : `Plugged in${via ? ` over ${via}` : ''}`;
            card.append(el('div', { class: 'ident' },
                el('span', { class: 'device-icon', html: `<svg viewBox="0 0 24 24">${ICONS[item.capabilities?.length ? kindOf(item.capabilities) : guessKind(`${name} ${item.device_id || ''}`)] || ICONS.sensor}</svg>` }),
                el('b', {}, name),
                el('span', { class: 'sub' }, sub),
                tech([item.device_id, item.vid && `${item.vid}:${item.pid}`, item.hardware?.startsWith('SIMULATED') ? 'simulated' : ''].filter(Boolean).join(' · '))));
            if (item.stage === 'unknown') {
                card.append(el('div', { class: 'note' }, 'OpenClaw can learn it with the learn-unknown-device skill.'));
            } else if (item.stage === 'learning') {
                card.append(learnSteps(item));
            } else if (item.stage === 'disconnected') {
                card.append(el('div', { class: 'note' }, 'Its capabilities are gone. The rest of the body keeps working.'));
            } else if (learned || item.history?.some(h => h.stage === 'unknown')) {
                card.append(el('ol', { class: 'stages four', 'aria-label': 'Plug and learn progress' }, LEARN_STAGES.map(([key, label]) =>
                    el('li', { class: `stage ${item.stage === 'capabilities' || item.history?.some(h => h.stage === key) ? 'on' : ''}` }, el('span', { class: 'mark' }, label)))));
            } else {
                card.append(el('ol', { class: 'stages', 'aria-label': 'Plug and play progress' }, STAGES.map(([key, label], i) => {
                    const k = i + 1;
                    const history = (item.history || []).find(h => h.stage === key || (key === 'deployed' && h.stage === 'deploying'));
                    const cls = level >= k ? 'on' : Math.floor(level) + 1 === k ? 'wait' : '';  // the next stage always shows it is in progress
                    return el('li', { class: `stage ${cls} ${Math.ceil(level) === k && level >= k ? 'now' : ''}` }, el('span', { class: 'mark' }, label),
                        el('small', { class: 'tech' }, history ? `${time(history.at)}${history.detail ? ` · ${history.detail}` : ''}` : ''));
                })));
                if (failed) card.append(el('div', { class: 'note' }, item.detail || 'Setup failed.'));
            }
            // Once online, list every action the device registered, not just the ones discovery announced.
            const registered = item.stage === 'capabilities' && byId(item.device_id)?.capabilities.map(c => c.name);
            const actions = registered?.length ? registered : item.stage === 'disconnected' ? [] : item.capabilities || [];
            if (actions.length) {
                card.append(el('div', { class: 'caps' }, el('span', { class: 'lead' }, `${actions.length} new action${actions.length === 1 ? '' : 's'}`),
                    actions.map((c, i) => el('span', { class: 'chip', title: c, style: `animation-delay:${i * 90}ms` }, c === 'vision.preview.v1' ? 'Live view' : capTitle(c))),
                    el('span', { class: 'same-tools' }, `MCP tools still ${(S.mcp_tools || []).length}`)));
            }
            return card;
        }));
    }

    // Hardware PhysicalOS had no code for: discovery reported it unknown, then OpenClaw learned it.
    function learnedLive(item) {
        const history = item.history || [];
        const unknown = history.find(h => h.stage === 'unknown');
        const learning = history.filter(h => h.stage === 'learning');
        if (!unknown || !learning.length) return '';
        const done = history.find(h => h.stage === 'capabilities' && h.at >= learning[0].at);
        const end = done ? new Date(done.at) : new Date(learning[learning.length - 1].at);
        return `${Math.max(0, (end - new Date(unknown.at)) / 1000).toFixed(0)}\u00a0s`;
    }
    function learnSteps(item) {
        const steps = (item.history || []).filter(h => h.stage === 'learning');
        const started = steps.length ? new Date(steps[0].at) : new Date();
        return el('div', { class: 'learn' },
            el('div', { class: 'learn-head' }, el('span', { class: 'spinner' }), 'Learning with learn-unknown-device',
                el('span', { class: 'elapsed', 'data-since': String(started.getTime()) }, `${Math.max(0, (Date.now() - started) / 1000).toFixed(0)} s`)),
            el('ol', {}, steps.slice(-4).map((h, i, list) => el('li', { class: i === list.length - 1 ? 'now' : '' },
                el('time', { class: 'tech' }, time(h.at)), el('span', {}, h.detail)))));
    }

    // ---------- devices ----------
    function facts(device) {
        const out = [];
        for (const cap of device.capabilities) {
            for (const [key, value] of Object.entries(cap.properties || {})) {
                // Descriptions are long prose: they go on the button tooltip and in the action dialog instead.
                if (key === 'description' || (typeof value === 'string' && value.length > 40)) continue;
                if (out.some(([k]) => k === key.replace(/_/g, ' '))) continue;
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
        const devices = bodyDevices().sort((a, b) => (a.status === 'online' ? 0 : 1) - (b.status === 'online' ? 0 : 1)
            || (a.virtual ? 1 : 0) - (b.virtual ? 1 : 0) || a.device_id.localeCompare(b.device_id));
        const now = Date.now();
        const sticks = voiceSticks();
        const online = devices.filter(d => d.status === 'online').length + sticks.length;
        const offline = devices.length + sticks.length - online;
        $('#body-count').textContent = `${online} online${offline ? ` · ${offline} offline` : ''}`;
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
                node.top = el('div', { class: 'device-top' });
                node.caps = el('div', { class: 'caps-list' });
                node.append(node.top, node.caps);
                nodes.devices.set(id, node);
            }
            const flash = flashes.get(id);
            node.className = `device ${device.status === 'online' ? '' : 'offline'} ${flash && flash.until > now ? flash.kind : ''}`;
            const busy = device.busy_resources || [];
            const isOnline = device.status === 'online';
            const sub = device.virtual ? 'This screen'
                : isOnline ? transport(device).join(' · ')
                : `Last seen ${ago(device.last_seen_at)}`;
            const known = facts(device);
            const trouble = needsAttention(device);
            fill(node.top,
                el('div', { class: 'device-head' }, icon(deviceKind(device)),
                    el('div', {}, el('div', { class: 'device-name' }, deviceShort(id)), el('div', { class: 'device-sub' }, sub)),
                    el('span', { class: `status ${trouble ? 'attention' : ''}` }, !isOnline ? 'Offline' : trouble ? 'Needs a replug' : 'Online')),
                trouble ? el('div', { class: 'device-note' }, device.capabilities.some(c => c.name.startsWith('vision.') && c.health !== 'ready')
                    ? 'The camera stopped answering. Unplug it and plug it back in.' : 'Some actions are not ready. Unplug it and plug it back in.') : null,
                busy.length ? el('div', { class: 'busy-note' }, `Busy: ${busy.map(words).join(', ')}`) : null,
                el('div', { class: 'meta tech' },
                    el('span', {}, id),
                    device.simulated ? el('span', {}, 'simulated') : null,
                    device.virtual ? el('span', {}, 'virtual') : null,
                    el('span', {}, `epoch ${device.connection_epoch}`),
                    el('span', { title: device.boot_id }, `seen ${ago(device.last_seen_at)}`),
                    known.map(([k, v]) => el('span', {}, `${k} ${v}`))));
            // Buttons are rebuilt only when they change, so a click never lands on a node replaced mid-press.
            const capsKey = JSON.stringify([detailOn(), device.status, device.virtual, device.connection_epoch, device.capabilities.map(c => [c.name, c.health, !!c.declared_by_device])]);
            if (node.caps.dataset.key !== capsKey) {
                node.caps.dataset.key = capsKey;
                // Unavailable actions stay visible but inert, with the reason on hover (aria-disabled keeps hover events).
                // Calibration is an operator tool: Details only.
                node.caps.replaceChildren(...device.capabilities.filter(cap => detailOn() || !/calibrat/.test(cap.name)).map(cap => {
                    const reason = unavailableReason(device, cap);
                    return el('button', {
                        type: 'button', class: `cap ${reason ? 'off' : ''}`,
                        'aria-disabled': reason ? 'true' : undefined,
                        'data-reason': reason || cap.properties?.description || undefined,
                        onclick: () => reason ? null : cap.name === 'vision.preview.v1' ? toggleLive(byId(id) || device)
                            : openAction(byId(id) || device, (byId(id) || device).capabilities.find(c => c.name === cap.name) || cap),
                        'data-live': cap.name === 'vision.preview.v1' ? id : undefined,
                    }, cap.name === 'vision.preview.v1' ? 'Live view' : capTitle(cap.name), cap.declared_by_device ? el('span', { class: 'declared tech' }, 'declared') : null);
                }));
            }
            node.caps.querySelectorAll('[data-live]').forEach(button => {
                const on = live?.deviceId === id;
                button.classList.toggle('live-on', on);
                button.textContent = on ? 'Stop live view' : 'Live view';
            });
            return node;
        });
        for (const stick of sticks) {
            const key = `voice:${stick.connection}`;
            let node = nodes.devices.get(key);
            if (!node) { node = el('article', { class: 'device voice-device' }); nodes.devices.set(key, node); }
            const listening = bridgeOnline !== false;
            const sig = `${listening}`;
            if (node.dataset.sig !== sig) {
                node.dataset.sig = sig;
                fill(node, el('div', { class: 'device-top' },
                    el('div', { class: 'device-head' }, icon('mic'),
                        el('div', {}, el('div', { class: 'device-name' }, stick.hardware || 'StickS3'), el('div', { class: 'device-sub' }, `Microphone · ${TRANSPORTS[stick.transport] || 'USB'}`)),
                        el('span', { class: 'status' }, 'Online')),
                    el('div', { class: 'meta tech' }, el('span', {}, stick.interface || ''), stick.vid ? el('span', {}, `${stick.vid}:${stick.pid}`) : null)),
                el('div', { class: 'caps-list' },
                    el('span', { class: 'cap static', 'data-reason': 'Hold the StickS3 button and speak. OpenClaw answers on the right.' }, 'Push to talk'),
                    el('span', { class: 'cap static', 'data-reason': 'What it hears goes to OpenClaw, which uses the same four MCP tools.' }, 'Voice orders')));
            }
            list.push(node);
        }
        if (!list.length) list.push(el('div', { class: 'empty' }, S.profile === 'physical'
            ? [el('b', {}, 'No hardware connected'), 'Plug a device into USB. It shows up here with the capabilities it declares.']
            : [el('b', {}, 'No devices yet'), 'Start the simulator, or type plug pinecone-02 in its terminal.']));
        sync($('#devices'), list);
        seenOnce = true;
    }

    // ---------- mission views ----------
    function renderViews() {
        const mission = S.mission;
        const key = JSON.stringify([mission?.mission_id, mission?.accepted_views, (mission?.evidences || []).map(e => e.evidence_id)]);
        // Presentation mode hides the three-view board until the challenge has a verified view to show.
        $('#views').classList.toggle('idle', !VIEWS.some(v => mission?.accepted_views?.[v]));
        if ($('#views').dataset.key === key) return;
        $('#views').dataset.key = key;
        $('#views').replaceChildren(...VIEWS.map(view => {
            const evidenceId = mission?.accepted_views?.[view];
            const evidence = mission?.evidences?.find(e => e.evidence_id === evidenceId);
            const box = el('div', { class: `view ${evidenceId ? 'ok' : ''}` }, el('span', { class: 'label' }, `${evidenceId ? '✓ ' : ''}${words(view)}`));
            if (evidenceId) {
                image(evidenceId).then(img => box.prepend(el('img', { src: img.src, alt: `${view} view` }))).catch(() => {});
                const marker = evidence?.validation?.matched_marker;
                box.append(el('span', { class: 'marker' }, [marker !== undefined && marker !== null ? `Marker ${marker}` : '', evidence ? deviceShort(evidence.device_id) : ''].filter(Boolean).join(' · ')));
            } else {
                box.append(el('span', { class: 'pending' }, mission ? 'Not verified yet · click to verify' : 'No mission'));
                // The three-view challenge: a click asks a camera for this view with an explicit marker check.
                box.style.cursor = 'pointer';
                box.title = `Capture and verify the ${view} view`;
                box.addEventListener('click', () => {
                    const camera = S.devices.find(d => d.status === 'online' && d.capabilities.some(c => c.name === 'vision.capture.v1' && c.health === 'ready'));
                    if (!camera) return toast('No camera is online to verify this view.');
                    openAction(camera, camera.capabilities.find(c => c.name === 'vision.capture.v1'), { target_view: view });
                });
            }
            return box;
        }));
    }
    const deviceShort = id => { const d = byId(id); return d ? `${deviceName(d)} ${id.match(/\d+$/)?.[0] || ''}`.trim() : id; };

    // ---------- summaries ----------
    function inner(op) { return op.result?.result ?? op.result; }
    // A failure in two short lines for the room: what happened and what to do. Code and message stay in Details.
    function humanError(op) {
        const name = deviceShort(op.device_id);
        const code = op.error?.code;
        const known = {
            DEVICE_OFFLINE: [`${name} is not connected.`, 'Plug it back in and try again.'],
            DEVICE_BUSY: [`${name} is busy.`, 'Wait a moment and try again.'],
            STALE_SESSION: [`${name} just reconnected.`, 'Try again.'],
            INVALID_ARGUMENT: ['Those settings did not work.', 'Check them and try again.'],
            UNSUPPORTED_CAPABILITY: [`${name} cannot do that.`, 'Pick another action.'],
            MISSION_NOT_ACTIVE: ['A paused mission is holding actions.', 'Resume or cancel it in Details.'],
        }[code];
        if (known) return known;
        if (op.capability?.startsWith('vision.')) return ['The camera is not responding.', 'Unplug it and plug it back in.'];
        if (op.capability?.startsWith('arm.')) return ['The arm did not respond.', 'Check its power and USB cable, then try again.'];
        return [`${name} did not respond.`, 'Unplug it and plug it back in.'];
    }
    function failure(op) { return humanError(op).join(' '); }
    function gestureName(op) {
        const args = op.arguments || {};
        const value = args.name ?? args.gesture ?? Object.values(args).find(v => typeof v === 'string');
        return value === undefined ? '' : GESTURE_TEXT[value] || words(value);
    }
    // What the arm was told, in words; raw arguments and joint readings stay in detail mode.
    function armAsked(capability, a) {
        const deg = v => `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v)}°`;
        switch (capability) {
            case 'arm.nudge.v1': return a.direction ? `${words(a.direction)} ${a.cm ?? ''} cm`.replace('  ', ' ') : '';
            case 'arm.pose.v1': return a.name ? words(a.name) : '';
            case 'arm.move_joint.v1': return a.joint ? `J${a.joint} ${deg(a.delta_deg)}` : '';
            case 'arm.wrist_rotate.v1': return a.delta_deg !== undefined ? `Wrist ${deg(a.delta_deg)}` : '';
            case 'arm.gripper.v1': return a.action ? `${words(a.action)}${a.percent !== undefined ? ` ${a.percent} %` : ''}` : a.delta_rad !== undefined ? (a.delta_rad > 0 ? 'Open' : 'Close') : '';
            case 'arm.home.v1': return 'Home';
            case 'arm.stop.v1': return 'Stop';
            case 'arm.move_to.v1': return ['x', 'y', 'z'].every(k => a[k] !== undefined) ? `To ${a.x}, ${a.y}, ${a.z} m` : '';
            case 'arm.pick.v1': return a.target_id ? `Pick ${a.target_id}` : '';
            default: return '';
        }
    }
    // Only a capture that asked for a view check (verify_view) carries a verdict; a plain photo is simply done.
    const viewChecked = op => op.capability === 'vision.capture.v1' && !!op.validation && op.validation.reason !== 'not_requested';
    // A capture the server refused is a failure for the audience even though the operation itself succeeded.
    function opState(op) {
        if (viewChecked(op) && op.state === 'succeeded' && !op.validation.accepted) return ['failed', 'Rejected'];
        return [op.state, STATE_TEXT[op.state] || words(op.state)];
    }
    function summary(op) {
        if (op.error) return failure(op);
        if (op.capability === 'arm.gesture.v1') return gestureName(op);
        const args = op.arguments || {};
        const r = inner(op) || {};
        switch (op.capability) {
            case 'vision.capture.v1': {
                if (!args.verify_view) return op.evidence_id ? `Photo ${op.width}×${op.height}` : 'Photo';
                if (!op.evidence_id) return `${args.target_view} view`;
                const v = op.validation || {};
                return v.accepted ? `${args.target_view} view verified · marker ${v.matched_marker}` : `${args.target_view} · not accepted (${(v.reason || 'unverified').replace(/_/g, ' ')})`;
            }
            case 'vision.preview.v1': return r.streaming ? `Streaming up to ${r.seconds} s` : `Live for ${args.seconds ?? 60} s`;
            case 'vision.detect.v1':
                return r.boxes ? `${r.boxes.length} object${r.boxes.length === 1 ? '' : 's'}: ${r.boxes.slice(0, 3).map(b => `${b.label} ${Math.round(b.score * 100)}%`).join(', ')}` : `on ${args.source}`;
            case 'vision.ocr.v1':
                return r.lines ? (r.lines.map(l => `“${l.text}”`).join(' ') || 'no text') : `on ${args.source}`;
            case 'vision.describe.v1': return r.answer ? `“${r.answer}”` : `“${args.question || 'Describe what you see'}”`;
            case 'ui.display.v1': return `“${args.text}”`;
            case 'ui.prompt.v1': return `“${args.prompt}”${op.interaction?.answer ? ` → ${op.interaction.answer}` : op.interaction ? ` · ${op.interaction.state}` : ''}`;
            default: {
                if (Array.isArray(r.joints)) return r.joints.map(j => `J${j.joint_id} ${rad(j.position_rad)}`).join('  ');
                if (op.capability.startsWith('arm.')) {
                    const told = armAsked(op.capability, args);
                    if (told) return told;
                    // Spell out what was asked, then the arm's reported state.
                    const asked = Object.entries(args).map(([k, v]) => Array.isArray(v)
                        ? `${k.replace(/_(rad|m)$/, '')} ${v.map(n => +Number(n).toFixed(3)).join(', ')}` : `${k.replace(/_/g, ' ')} ${v}`).join(' · ');
                    const facts = [];
                    if (Array.isArray(r.position_m)) facts.push(`tool at ${r.position_m.map(n => n.toFixed(3)).join(', ')} m`);
                    if (typeof r.gripper_percent === 'number') facts.push(`jaw ${Math.round(r.gripper_percent)} %`);
                    if (Array.isArray(r.joints_rad) && !r.position_m) facts.push(r.joints_rad.map((v, i) => `J${i + 1} ${rad(v)}`).join(' '));
                    if (r.interrupt_requested !== undefined) facts.push(r.interrupt_requested ? 'interrupted the running move' : 'nothing was moving');
                    return [asked, facts.join(' · ')].filter(Boolean).join(' → ');
                }
                if (r.joint_id !== undefined && r.position_rad !== undefined) return `J${r.joint_id} → ${rad(r.position_rad)} rad`;
                const text = JSON.stringify(Object.keys(r).length ? r : args);
                return text === '{}' ? '' : text;
            }
        }
    }

    // ---------- log ----------
    const EVENT_TEXT = {
        'device.joined': e => [`${deviceShort(e.device_id)} joined the body`, tech(` epoch ${e.payload.connection_epoch}`)],
        'device.offline': e => [`${deviceShort(e.device_id)} disconnected`, tech(e.payload.reason ? ` ${e.payload.reason}` : '')],
        'runtime.restarted': () => 'PhysicalOS restarted · devices reconnected',
        'view.accepted': e => `View ${e.payload.view} accepted`,
        'mission.created': () => 'Mission created',
        'mission.paused': e => `Mission paused${e.payload.reason ? ` · ${e.payload.reason}` : ''}`,
        'mission.active': () => 'Mission active',
        'mission.awaiting_approval': () => 'Waiting for approval',
        'mission.completed': () => 'Mission completed · approved',
        'mission.cancelled': e => `Mission cancelled${e.payload.reason ? ` · ${e.payload.reason.replace(/_/g, ' ')}` : ''}`,
        'agent.note': e => `OpenClaw: ${e.payload.text}`,
        'interaction.responded': e => `Answered “${e.payload.choice_id}”`,
        'discovery.unknown': e => [`New hardware not recognised yet: ${e.payload.product || 'USB device'}`, tech(` ${e.payload.vid || ''}:${e.payload.pid || ''}`)],
    };
    // The room sees what changed, once: no repeated joins, no joins of this screen, one line per restart, and no
    // "not recognised" for hardware discovery identified later. Details shows the journal as it is.
    const RESTART_WINDOW = 90000;
    function curated(events) {
        if (detailOn()) return events;
        const out = [];
        const restarts = [];
        const at = e => new Date(e.created_at).getTime();
        for (const e of events) {
            if (e.payload?.reason === 'runtime_restarted' && ['device.offline', 'mission.paused'].includes(e.type)) {
                if (!restarts.some(r => Math.abs(at(r) - at(e)) < RESTART_WINDOW)) restarts.push(e);
            }
        }
        const afterRestart = e => restarts.some(r => at(e) >= at(r) && at(e) - at(r) < RESTART_WINDOW);
        const resolved = new Set((S.discovery || []).filter(i => i.device_id || i.stage === 'voice_usb').map(i => String(i.connection).split(':')[0]));
        const unknownSeen = new Set();
        const lastByDevice = new Map();
        for (const e of [...events].sort((x, y) => x.event_id - y.event_id)) {
            if (e.payload?.reason === 'runtime_restarted') continue;
            if (e.type.startsWith('mission.') && !['mission.completed', 'mission.awaiting_approval'].includes(e.type)) continue;
            if (e.device_id && (byId(e.device_id)?.virtual || e.device_id === 'operator-ui')) continue;
            if (e.type === 'discovery.unknown') {
                const product = e.payload.product || '';
                if (resolved.has(String(e.payload.connection).split(':')[0]) || !e.payload.vid || /^IOUSB/.test(product)) continue;
                unknownSeen.add(product);
            }
            if (e.type === 'device.joined' && afterRestart(e)) { lastByDevice.set(e.device_id, e.type); continue; }
            if (e.type === 'device.joined' || e.type === 'device.offline') {
                if (lastByDevice.get(e.device_id) === e.type) continue;
                lastByDevice.set(e.device_id, e.type);
            }
            out.push(e);
        }
        // One line per unknown product: the newest.
        const newest = new Map();
        for (const e of out) if (e.type === 'discovery.unknown') newest.set(e.payload.product || '', e.event_id);
        return [...out.filter(e => e.type !== 'discovery.unknown' || newest.get(e.payload.product || '') === e.event_id),
            ...restarts.map(r => ({ ...r, type: 'runtime.restarted', event_id: `r${r.event_id}`, device_id: null }))];
    }
    function renderLog() {
        const events = curated((S.events || []).filter(e => EVENT_TEXT[e.type] || e.payload?.reason === 'runtime_restarted'))
            .filter(e => EVENT_TEXT[e.type]).map(e => ({ at: e.created_at, event: e }));
        const shown = detailOn() ? S.operations : S.operations.filter(op => !(op.capability === 'ui.prompt.v1' && op.requested_by === 'system'));
        const items = [...shown.map(op => ({ at: op.created_at, op })), ...events].sort((a, b) => b.at.localeCompare(a.at)).slice(0, 90);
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
                const tone = { 'device.offline': 'bad', 'mission.cancelled': 'bad', 'runtime.restarted': 'quiet', 'device.joined': 'good', 'view.accepted': 'good', 'mission.completed': 'good' }[item.event.type] || '';
                node.className = `entry event-line ${tone} ${node.dataset.enter ? 'enter' : ''}`;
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
                    el('span', { class: `who ${op.requested_by}` }, WHO[op.requested_by] || words(op.requested_by)),
                    el('span', { class: `state ${opState(op)[0]}` }, opState(op)[1]),
                    device?.simulated ? tech('simulated') : null,
                    op.finished_at && op.dispatched_at ? tech(`${Math.max(0, new Date(op.finished_at) - new Date(op.created_at))} ms`) : null));
            return node;
        });
        if (!list.length) list.push(el('li', { class: 'empty' }, 'Nothing yet. Ask OpenClaw, or press an action on the left.'));
        sync($('#log'), list);
    }

    // ---------- voice ----------
    function renderVoice() {
        $('#voice-source').textContent = voiceSticks().length || S.devices.some(d => d.status === 'online' && /stick/i.test(d.device_id))
            ? 'StickS3 · OpenClaw' : 'OpenClaw';
        const fromJournal = (S.voice || []).map(e => ({ id: `j${e.event_id}`, type: e.type, created_at: e.created_at, ...e.payload }));
        const seen = new Set(fromJournal.map(v => `${v.turn_id}|${v.type}|${v.text}`));
        const extra = voiceExtra.filter(v => !seen.has(`${v.turn_id}|${v.type}|${v.text}`)).map(v => ({ id: `v${v.event_id}`, ...v }));
        const sorted = [...fromJournal, ...extra].sort((a, b) => (a.created_at || '').localeCompare(b.created_at || ''));
        // A decision and the action that carried it out read the same: show the step once, with its outcome.
        const lastStep = new Map(sorted.filter(i => !['voice.transcription', 'voice.response'].includes(i.type)).map(i => [`${i.turn_id}|${i.text}`, i.id]));
        const items = sorted.filter(i => ['voice.transcription', 'voice.response'].includes(i.type) || lastStep.get(`${i.turn_id}|${i.text}`) === i.id).slice(-30);
        const box = $('#voice');
        if (!items.length) {
            box.replaceChildren(el('div', { class: 'empty' }, el('b', {}, 'Talk to the body'), 'Hold the StickS3 button, or type below. What it heard, what OpenClaw did and its answer show up here.'));
            return;
        }
        // Where each turn came from, read off its transcription: the StickS3, this console or the Mac.
        const origins = new Map(items.filter(i => i.type === 'voice.transcription').map(i => [i.turn_id, i.details || {}]));
        const ORIGIN = { stick: 'StickS3', console: 'Console', mac: 'Mac' };
        const role = item => {
            const from = origins.get(item.turn_id) || item.details || {};
            const origin = ORIGIN[from.origin] ? ` · ${ORIGIN[from.origin]}` : '';
            if (item.type === 'voice.transcription') return ['user', from.source === 'text' ? 'Typed' : 'Heard', origin];
            if (item.type === 'voice.response') return ['agent', 'OpenClaw', ''];
            return ['step', '', ''];
        };
        const before = box.lastElementChild;
        // Only the newest exchange is full size; earlier turns step back so the room reads the current one.
        const lastUser = items.map(i => i.type).lastIndexOf('voice.transcription');
        sync(box, items.map((item, index) => {
            let node = nodes.voice.get(item.id);
            const [cls, label, origin] = role(item);
            if (cls === 'step') {
                node = node || el('div');
                nodes.voice.set(item.id, node);
                const text = item.text || (item.details ? JSON.stringify(item.details) : '');
                const op = item.details?.operation_id && S.operations.find(o => o.operation_id === item.details.operation_id);
                const [state, stateText] = op ? opState(op) : [];
                const device = item.details?.device_id ? ` · ${deviceShort(item.details.device_id)}` : '';
                const sig = `${text}|${state}`;
                if (node.dataset.sig !== sig) {
                    node.dataset.sig = sig;
                    node.className = 'turn step';
                    fill(node, el('div', { class: 'text' }, TITLES[text] ? `${TITLES[text]}${device}` : text,
                        state ? el('span', { class: `state ${state}` }, ` ${stateText}`) : null));
                }
                return node;
            }
            if (!node) {
                const raw = item.text || (item.details ? JSON.stringify(item.details) : '');
                const text = cls === 'agent' ? plainReply(raw) : raw;
                node = el('div', { class: `turn ${cls}` }, el('div', { class: 'who-said' }, label, origin && el('span', { class: 'origin' }, origin), tech(` ${time(item.created_at)}${item.language ? ` · ${item.language}` : ''}`)),
                        el('div', { class: 'text' }, text), text !== raw ? el('div', { class: 'tech' }, raw) : null);
                nodes.voice.set(item.id, node);
            }
            node.classList.toggle('old', cls !== 'step' && index < lastUser);
            return node;
        }));
        if (box.lastElementChild !== before || box.dataset.pinned !== '0') box.scrollTop = box.scrollHeight;
    }

    // A spoken reply that ends in a raw error ("…: The camera could not take the photo: … (NO_VALID_EVIDENCE).") keeps
    // its first sentence for the room; the technical tail stays in Details.
    function plainReply(text) {
        if (!/\([A-Z][A-Z_]{3,}\)|could not capture|Traceback|Error:/.test(text)) return text;
        const head = text.split(':')[0].trim();
        return head && head.length < text.length ? `${head.replace(/[.\s]+$/, '')}.` : text;
    }

    // The newest exchange stays in view when the column shrinks (a plug card appears) unless someone scrolled back.
    {
        const box = $('#voice');
        box.addEventListener('scroll', () => { box.dataset.pinned = box.scrollHeight - box.scrollTop - box.clientHeight < 24 ? '1' : '0'; });
        new ResizeObserver(() => { if (box.dataset.pinned !== '0') box.scrollTop = box.scrollHeight; }).observe(box);
    }

    // ---------- talk: typed or recorded orders from this console ----------
    // The voice bridge takes them like a StickS3 phrase: speech-to-text, OpenClaw (or its local plan B), the body, the reply.
    const talk = { recorder: null, chunks: [], started: 0, down: null, timer: null, sending: false, message: false, noteTimer: null };
    const OFFLINE = 'Voice is not connected right now.';
    // A message about the last thing you did; when it times out the line goes back to the standing hint.
    function note(message, { error = false, hold = false } = {}) {
        const line = $('#talk-note');
        line.textContent = message;
        line.classList.toggle('error', error);
        talk.message = Boolean(message);
        clearTimeout(talk.noteTimer);
        if (message && !hold) talk.noteTimer = setTimeout(() => { talk.message = false; renderTalk(); }, 5000);
        if (!message) renderTalk();
    }
    function renderTalk() {
        if (talk.message || talk.recorder || talk.sending) return;
        const line = $('#talk-note');
        line.textContent = bridgeOnline === false ? OFFLINE
            : !micReady() ? (window.isSecureContext ? 'This browser cannot record. Type instead.' : 'Voice needs localhost or HTTPS — type instead.') : '';
        line.classList.toggle('error', bridgeOnline === false);
    }
    function micReady() { return Boolean(window.isSecureContext && navigator.mediaDevices?.getUserMedia && window.MediaRecorder); }
    function speakReplies() { return $('#talk-sound').getAttribute('aria-pressed') === 'true'; }
    async function sendTalk(body, contentType) {
        talk.sending = true;
        note('Sending…', { hold: true });
        try {
            const response = await fetch(`/api/operator/voice-input?speak=${speakReplies() ? 1 : 0}`, {
                method: 'POST', headers: { Authorization: `Bearer ${token}`, 'Content-Type': contentType }, body,
            });
            const data = await response.json().catch(() => ({}));
            if (!response.ok) {
                if (data.error?.code === 'VOICE_BRIDGE_OFFLINE') bridgeOnline = false;
                throw new Error(data.error?.code === 'VOICE_BRIDGE_OFFLINE' ? OFFLINE : (data.error?.message || `HTTP ${response.status}`));
            }
            bridgeOnline = true;
            note('Sent. The reply shows above.');
            return true;
        } catch (error) {
            note(error.message, { error: true });
            return false;
        } finally {
            talk.sending = false;
        }
    }
    $('#talk').addEventListener('submit', async event => {
        event.preventDefault();
        const input = $('#talk-text');
        const text = input.value.trim();
        if (!text || talk.sending) return;
        if (await sendTalk(JSON.stringify({ text, speak: speakReplies() }), 'application/json')) input.value = '';
    });
    $('#talk-sound').addEventListener('click', event => {
        const on = !speakReplies();
        event.currentTarget.setAttribute('aria-pressed', String(on));
        event.currentTarget.textContent = on ? 'Sound on' : 'Sound off';
        try { localStorage.setItem('physical-os-talk-sound', on ? '1' : '0'); } catch (error) { /* private window */ }
    });
    try {
        if (localStorage.getItem('physical-os-talk-sound') === '0') $('#talk-sound').click();
    } catch (error) { /* private window */ }

    async function startRecording() {
        if (talk.recorder || talk.sending) return;
        let stream;
        try {
            stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
        } catch (error) {
            return note(error.name === 'NotAllowedError' ? 'Microphone blocked. Allow it for this page, or type instead.' : 'No microphone available. Type instead.', { error: true });
        }
        const recorder = new MediaRecorder(stream);
        talk.recorder = recorder;
        talk.chunks = [];
        talk.started = performance.now();
        recorder.addEventListener('dataavailable', event => { if (event.data.size) talk.chunks.push(event.data); });
        recorder.addEventListener('stop', async () => {
            stream.getTracks().forEach(track => track.stop());
            const seconds = (performance.now() - talk.started) / 1000;
            const blob = new Blob(talk.chunks, { type: recorder.mimeType || 'audio/webm' });
            talk.recorder = null;
            $('#talk-mic').setAttribute('aria-pressed', 'false');
            if (talk.cancelled) { talk.cancelled = false; return note(''); }
            if (seconds < 0.6 || !blob.size) return note('Too short. Hold the button while you speak.', { error: true });
            await sendTalk(blob, blob.type.split(';')[0] || 'audio/webm');
        });
        recorder.start();
        $('#talk-mic').setAttribute('aria-pressed', 'true');
        // Still held: release sends. Released already (a tap, or the permission prompt took the press): tap again.
        note(talk.down !== null ? 'Listening… release to send.' : 'Listening… tap again to send.', { hold: true });
        clearTimeout(talk.timer);
        talk.timer = setTimeout(() => stopRecording(), 10000);  // the bridge takes up to ten seconds, like the StickS3
    }
    function stopRecording({ cancel = false } = {}) {
        clearTimeout(talk.timer);
        if (!talk.recorder || talk.recorder.state === 'inactive') return;
        talk.cancelled = cancel;
        talk.recorder.stop();
    }
    const mic = $('#talk-mic');
    // Hold to talk; a short tap starts recording and the next tap sends. Escape discards.
    mic.addEventListener('pointerdown', event => {
        if (event.button !== 0) return;
        event.preventDefault();
        if (talk.recorder) return stopRecording();
        talk.down = performance.now();
        startRecording();
    });
    mic.addEventListener('pointerup', () => {
        const down = talk.down;
        talk.down = null;
        if (down === null || !talk.recorder) return;
        if (performance.now() - down < 350) note('Listening… tap again to send.', { hold: true });
        else stopRecording();
    });
    mic.addEventListener('pointercancel', () => stopRecording({ cancel: true }));
    mic.addEventListener('click', event => {
        if (event.detail !== 0) return;  // keyboard (Enter or Space): start, then send
        if (talk.recorder) stopRecording(); else startRecording();
    });
    document.addEventListener('keydown', event => { if (event.key === 'Escape' && talk.recorder) stopRecording({ cancel: true }); });
    mic.hidden = !micReady();

    // ---------- spotlight ----------
    function visual(op) { return op && (op.evidence_id || ['vision.detect.v1', 'vision.ocr.v1'].includes(op.capability) || (op.capability === 'vision.describe.v1' && inner(op)?.evidence_id)); }
    function renderSpotlight() {
        const arms = S.devices.filter(d => deviceKind(d) === 'arm');
        const latest = S.operations.find(op => op.capability !== 'ui.prompt.v1' || op.requested_by !== 'system');
        const latestVisual = S.operations.find(op => visual(op) && op.state === 'succeeded');
        const tabs = [['latest', 'Latest'], ['photo', 'Last photo'], ...arms.map(d => [`arm:${d.device_id}`, arms.length === 1 ? 'Arm' : deviceShort(d.device_id)])];
        if (live) tabs.unshift(['live', 'Live']);
        if (selected) tabs.push(['op', 'Selected']);
        if (!tabs.some(([k]) => k === tab)) tab = 'latest';
        const tabsKey = JSON.stringify([tabs, tab]);
        if ($('#stage-tabs').dataset.key !== tabsKey) {
            $('#stage-tabs').dataset.key = tabsKey;
            $('#stage-tabs').replaceChildren(...tabs.map(([key, label]) => el('button', {
                type: 'button', role: 'tab', 'aria-selected': String(key === tab), onclick: () => { tab = key; if (key !== 'op') selected = null; render(); },
            }, label)));
        }
        let target = null;
        let armId = null;
        if (tab === 'op') target = S.operations.find(op => op.operation_id === selected);
        else if (tab === 'photo') target = latestVisual;
        else if (tab.startsWith('arm:')) armId = tab.slice(4);
        else if (latest?.capability.startsWith('arm.')) armId = latest.device_id;
        else target = latest;
        const box = $('#spotlight');
        if (tab === 'live' && live) {
            if (spotKey !== 'live') { box.replaceChildren(live.node); spotKey = 'live'; }
            return;
        }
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
            box.replaceChildren(el('div', { class: 'frame' }, el('div', { class: 'placeholder' }, el('b', {}, 'Nothing to show yet'),
                'Ask OpenClaw to do something. Photos, detected objects, read text and arm motion appear here.')));
            return;
        }
        const key = `${target.operation_id}:${target.state}:${target.interaction?.state || ''}`;
        if (key === spotKey) return;
        spotKey = key;
        box.replaceChildren(shot(target));
    }

    // ---------- live view ----------
    // vision.preview.v1 makes the camera push JPEG frames to the server; the console reads the latest one
    // through the operator API (loopback + token) about eight times a second while Live is on.
    let live = null;
    let liveCursor = 0;
    function liveNode(device) {
        const canvas = el('canvas', { role: 'img', 'aria-label': `Live view from ${deviceShort(device.device_id)}` });
        const status = el('span', { class: 'state running' }, 'Starting…');
        const boxes = el('input', { type: 'checkbox', id: 'live-boxes' });
        const node = el('article', { class: 'shot live' },
            el('div', { class: 'shot-head' },
                el('div', {}, el('h3', {}, 'Live view'), el('div', { class: 'by' }, deviceShort(device.device_id), tech(` · ${device.device_id}`))),
                el('div', { class: 'when' }, status)),
            el('div', { class: 'frame' }, canvas),
            el('div', { class: 'shot-foot' }, el('label', { class: 'live-boxes', for: 'live-boxes' }, boxes, ' Draw detected objects (runs Detect objects every few seconds)')));
        return { node, canvas, status, boxes };
    }
    async function startPreview(state) {
        state.invokedAt = Date.now();
        try {
            await api('/api/operator/invoke', { device_id: state.deviceId, capability: 'vision.preview.v1', arguments: { seconds: 60 }, idempotency_key: `console-live-${crypto.randomUUID()}` });
        } catch (error) {
            if (error.code !== 'DEVICE_BUSY') state.status.textContent = `Could not start: ${error.message}`;
        }
    }
    async function detectForLive(state) {
        const device = byId(state.deviceId);
        if (!state.boxes.checked || state.detecting || !device?.capabilities.some(c => c.name === 'vision.detect.v1' && c.health === 'ready')) return;
        if (Date.now() - (state.detectedAt || 0) < 4000) return;
        state.detecting = true;
        try {
            const queued = await api('/api/operator/invoke', { device_id: state.deviceId, capability: 'vision.detect.v1', arguments: { source: 'frame' }, idempotency_key: `console-live-detect-${crypto.randomUUID()}` });
            for (let i = 0; i < 40 && live === state; i++) {
                await new Promise(r => setTimeout(r, 250));
                const op = S.operations.find(o => o.operation_id === queued.operation_id);
                if (op && !['accepted', 'running'].includes(op.state)) {
                    const r = inner(op);
                    if (op.state === 'succeeded' && r?.boxes) state.detection = { ...r, at: Date.now() };
                    break;
                }
            }
        } catch (error) { /* camera busy: try again on the next round */ }
        state.detectedAt = Date.now();
        state.detecting = false;
    }
    function drawLive(state, bitmap) {
        const { canvas } = state;
        if (canvas.width !== bitmap.width * 2) { canvas.width = bitmap.width * 2; canvas.height = bitmap.height * 2; }
        const ctx = canvas.getContext('2d');
        ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        const d = state.detection;
        if (state.boxes.checked && d && Date.now() - d.at < 8000) {
            const sx = canvas.width / (d.width || bitmap.width), sy = canvas.height / (d.height || bitmap.height);
            const font = Math.round(canvas.width / 34);
            ctx.font = `700 ${font}px Inter, ui-sans-serif, system-ui, sans-serif`;
            ctx.textBaseline = 'middle';
            d.boxes.forEach(b => {
                ctx.strokeStyle = 'rgba(0,0,0,.6)'; ctx.lineWidth = 7; ctx.strokeRect(b.x * sx, b.y * sy, b.w * sx, b.h * sy);
                ctx.strokeStyle = '#5ee6a0'; ctx.lineWidth = 3.5; ctx.strokeRect(b.x * sx, b.y * sy, b.w * sx, b.h * sy);
                const text = `${words(b.label)} ${Math.round(b.score * 100)}%`;
                const w = ctx.measureText(text).width + font * 0.6, h = font * 1.3, top = Math.max(0, b.y * sy - h);
                ctx.fillStyle = '#5ee6a0'; ctx.fillRect(b.x * sx, top, w, h);
                ctx.fillStyle = '#062014'; ctx.fillText(text, b.x * sx + font * 0.3, top + h / 2 + 1);
            });
        }
    }
    async function liveLoop(state) {
        let shown = 0, lastSeq = null, lastFrameAt = 0;
        const times = [];
        while (live === state) {
            const started = Date.now();
            try {
                const response = await fetch(`/api/operator/preview/${encodeURIComponent(state.deviceId)}`, { headers: { Authorization: `Bearer ${token}` }, cache: 'no-store' });
                if (response.ok) {
                    const seq = response.headers.get('X-Frame-Seq');
                    const blob = await response.blob();
                    if (seq !== lastSeq && live === state) {
                        lastSeq = seq; lastFrameAt = Date.now(); shown++;
                        times.push(lastFrameAt); while (times.length && lastFrameAt - times[0] > 2000) times.shift();
                        const bitmap = await createImageBitmap(blob);
                        if (live === state) drawLive(state, bitmap);
                        bitmap.close();
                        state.status.textContent = `● ${(times.length / 2).toFixed(1)} fps`;
                    }
                } else if (Date.now() - lastFrameAt > 3000) {
                    state.status.textContent = shown ? 'Reconnecting…' : 'Waiting for the camera…';
                }
            } catch (error) { /* transient: the next round retries */ }
            if (live !== state) break;
            // The camera streams for 60 s per request: renew before it ends, or at once if frames stopped.
            const stalled = Date.now() - Math.max(lastFrameAt, state.invokedAt) > 5000;
            if (Date.now() - state.invokedAt > 50000 || stalled) startPreview(state);
            detectForLive(state);
            await new Promise(r => setTimeout(r, Math.max(30, 120 - (Date.now() - started))));
        }
    }
    function toggleLive(device) {
        if (live?.deviceId === device.device_id) {
            closeLive();
        } else {
            openLive(device);
        }
        render();
    }
    function closeLive() {
        live = null;
        if (tab === 'live') tab = 'latest';
    }
    function openLive(device, alreadyStarted = false) {
        if (live?.deviceId !== device.device_id) {
            live = { deviceId: device.device_id, invokedAt: Date.now(), ...liveNode(device) };
            if (!alreadyStarted) startPreview(live);
            liveLoop(live);
        }
        tab = 'live'; selected = null; spotKey = '';
    }
    function applyLiveCommands() {
        for (const event of S.events || []) {
            if (event.event_id <= liveCursor) continue;
            if (event.type === 'voice.decision' && event.payload.details?.live === 'stop') {
                closeLive();
            } else if (event.type === 'operation.succeeded') {
                const op = S.operations.find(item => item.operation_id === event.operation_id);
                if (op?.capability !== 'vision.preview.v1' || !['agent', 'voice'].includes(op.requested_by)
                    || !inner(op)?.streaming) continue;
                const device = byId(op.device_id);
                if (device?.status === 'online') openLive(device, true);
            }
        }
        liveCursor = S.next_event_id;
    }

    function shot(op) {
        const device = byId(op.device_id);
        const r = inner(op) || {};
        const node = el('article', { class: 'shot' });
        const by = WHO[op.requested_by] || words(op.requested_by);
        node.append(el('div', { class: 'shot-head' },
            el('div', {}, el('h3', {}, capTitle(op.capability), op.capability === 'arm.gesture.v1' && gestureName(op) ? ` · ${gestureName(op)}` : ''),
                el('div', { class: 'by' }, `${deviceShort(op.device_id)} · asked by ${by}`, tech(` · ${op.operation_id}`))),
            el('div', { class: 'when' }, el('span', { class: `state ${opState(op)[0]}` }, opState(op)[1]), ` · ${time(op.created_at)}`)));
        const frame = el('div', { class: 'frame' });
        node.append(frame);
        const foot = el('div', { class: 'shot-foot' });
        node.append(foot);
        const evidenceId = op.evidence_id || r.evidence_id || (op.arguments?.source === 'evidence' ? op.arguments.evidence_id : null);
        const isVision = visual(op) && !op.error;
        if (op.error || op.state === 'failed') {
            const [what, advice] = humanError(op);
            frame.append(el('div', { class: 'outcome failed' }, el('b', {}, what), el('span', { class: 'advice' }, advice),
                op.error ? el('small', { class: 'tech' }, [op.error.code, op.error.message].filter(Boolean).join(' · ')) : null));
        } else if (isVision) {
            const canvas = el('canvas', { role: 'img', 'aria-label': summary(op) });
            frame.append(canvas);
            const draw = img => paint(canvas, img, op, r);
            if (evidenceId) image(evidenceId).then(draw).catch(() => draw(null));
            else draw(null);
            if (!evidenceId && op.capability !== 'vision.capture.v1') foot.append(el('div', { class: 'muted small' }, 'Detected on a live camera frame that was not uploaded. The boxes are drawn on a blank frame of the same size.'));
        } else if (['ui.prompt.v1', 'ui.display.v1'].includes(op.capability)) {
            const args = op.arguments || {};
            const choices = (args.choices || []).map(c => el('span', { class: `choice ${op.interaction?.answer === c.id ? 'picked' : ''}` }, c.label));
            frame.append(el('div', { class: 'said' }, el('p', {}, `“${args.prompt || args.text}”`),
                choices.length ? el('div', { class: 'choices' }, choices) : null,
                op.interaction && !op.interaction.answer ? el('div', { class: 'muted' }, op.interaction.state === 'pending' ? 'Waiting for an answer…' : words(op.interaction.state)) : null));
        } else {
            const text = summary(op);
            frame.append(el('div', { class: 'outcome' }, ['running', 'accepted'].includes(op.state) ? 'Working…' : (text && !text.startsWith('{') ? text : 'Done')));
        }
        if (op.capability === 'vision.capture.v1' && op.validation && !op.error && !viewChecked(op)) {
            foot.append(el('div', { class: 'kv tech' }, el('span', {}, `${op.width}×${op.height}`), el('span', {}, op.evidence_id)));
        }
        if (viewChecked(op) && !op.error) {
            const v = op.validation;
            foot.append(el('div', { class: `verdict ${v.accepted ? 'ok' : 'no'}` }, v.accepted
                ? `✓ ${words(op.target_view)} view verified with marker ${v.matched_marker}`
                : `✗ Not accepted: ${(v.reason || 'unverified').replace(/_/g, ' ')}`),
                el('div', { class: 'kv tech' }, el('span', {}, `markers seen: ${(op.detected_markers || []).join(', ') || 'none'}`),
                    el('span', {}, `${op.width}×${op.height}`), el('span', {}, op.evidence_id)));
        }
        if (op.capability === 'vision.ocr.v1' && r.lines) {
            foot.append(el('div', { class: 'ocr-lines' }, r.lines.length ? r.lines.map(l => el('div', {}, `“${l.text}”`, el('span', {}, `${Math.round(l.score * 100)}% sure`))) : el('div', { class: 'muted' }, 'No text found')));
        }
        if (op.capability === 'vision.describe.v1') {
            foot.append(el('div', { class: 'said describe' }, el('p', {}, `Q: “${op.arguments?.question || 'Describe what you see'}”`),
                r.answer ? el('p', {}, el('b', {}, r.answer)) : el('div', { class: 'muted' }, op.error ? '' : 'Looking…'),
                r.answer ? tech(`${r.fallback ? 'local detection (MiniCPM-V offline)' : r.model} · ${Math.round(r.latency_ms)} ms`) : null));
        }
        if (op.capability === 'vision.detect.v1' && r.boxes) {
            foot.append(el('div', { class: 'found' }, r.boxes.length ? r.boxes.map(b => el('span', {}, words(b.label), el('b', {}, `${Math.round(b.score * 100)}%`))) : el('span', { class: 'muted' }, 'No objects found'),
                r.model ? tech(r.model) : null));
        }
        if (device?.simulated) foot.append(el('div', { class: 'tech' }, 'Simulated device: fixture photos and canned results.'));
        if (op.arguments && Object.keys(op.arguments).length) foot.append(el('pre', { class: 'json tech' }, `arguments ${JSON.stringify(op.arguments, null, 2)}`));
        if (op.result || op.error) foot.append(el('pre', { class: 'json tech' }, `${op.error ? 'error' : 'result'} ${JSON.stringify(op.error || r, null, 2)}`));
        return node;
    }

    // Fixture photos are small (640×480); the canvas is drawn at projector resolution so boxes and labels stay sharp.
    function paint(canvas, img, op, r) {
        const natW = img?.naturalWidth || r.width || op.width || 640;
        const natH = img?.naturalHeight || r.height || op.height || 480;
        const k = Math.min(4, Math.max(1, Math.ceil(1600 / natW)));
        const width = natW * k, height = natH * k;
        canvas.width = width; canvas.height = height;
        const ctx = canvas.getContext('2d');
        ctx.imageSmoothingQuality = 'high';
        if (img) ctx.drawImage(img, 0, 0, width, height);
        else {
            ctx.fillStyle = '#141416'; ctx.fillRect(0, 0, width, height);
            ctx.strokeStyle = 'rgba(160,160,160,.1)'; ctx.lineWidth = 1;
            for (let x = 0; x < width; x += 40 * k) { ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, height); ctx.stroke(); }
            for (let y = 0; y < height; y += 40 * k) { ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(width, y); ctx.stroke(); }
        }
        const sx = width / (r.width || natW), sy = height / (r.height || natH);
        // The frame is shown at roughly a third of canvas size on a 1080p projector: size strokes and labels for that.
        const stroke = Math.max(3, width / 170);
        const font = Math.max(18, Math.round(width / 26));
        ctx.font = `700 ${font}px Inter, ui-sans-serif, system-ui, -apple-system, sans-serif`;
        ctx.lineJoin = 'round';
        const label = (text, x, y, color, ink = '#062014') => {
            const w = ctx.measureText(text).width + font * 0.7;
            const h = font * 1.35;
            const top = y - h < 0 ? y : y - h;
            const left = Math.min(Math.max(0, x - stroke / 2), width - w);
            ctx.fillStyle = color; ctx.fillRect(left, top, w, h);
            ctx.fillStyle = ink; ctx.textBaseline = 'middle'; ctx.fillText(text, left + font * 0.35, top + h / 2 + 1);
        };
        // A dark halo under every outline keeps it visible on light and dark parts of the photo.
        const outline = (path, color) => {
            ctx.strokeStyle = 'rgba(0,0,0,.65)'; ctx.lineWidth = stroke * 2.2; path(); ctx.stroke();
            ctx.strokeStyle = color; ctx.lineWidth = stroke; path(); ctx.stroke();
        };
        (r.boxes || []).forEach(b => {
            outline(() => { ctx.beginPath(); ctx.rect(b.x * sx, b.y * sy, b.w * sx, b.h * sy); }, '#5ee6a0');
            label(`${words(b.label)} ${Math.round(b.score * 100)}%`, b.x * sx, b.y * sy, '#5ee6a0');
        });
        (r.lines || []).forEach(l => {
            outline(() => { ctx.beginPath(); l.box.forEach(([x, y], i) => i ? ctx.lineTo(x * sx, y * sy) : ctx.moveTo(x * sx, y * sy)); ctx.closePath(); }, '#5ee6a0');
            // Under the text, so the label never covers what was read.
            const left = Math.min(...l.box.map(([x]) => x)), bottom = Math.max(...l.box.map(([, y]) => y));
            label(l.text, left * sx, bottom * sy + stroke * 1.5 + font * 1.35, '#5ee6a0');
        });
        if (viewChecked(op)) {
            label(op.validation.accepted ? `✓ ${words(op.target_view)} · marker ${op.validation.matched_marker}` : `✗ ${(op.validation.reason || '').replace(/_/g, ' ')}`,
                font * 0.6, font * 2, op.validation.accepted ? '#5ee6a0' : '#ff6f61', op.validation.accepted ? '#062014' : '#1a0402');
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
        const live = arm?.updated_at && Date.now() - new Date(arm.updated_at).getTime() < 5000;
        fill(ui.caption, el('b', {}, deviceName(device)),
            device?.status !== 'online' ? 'Offline · last known pose'
                : arm?.updated_at ? `${live ? 'Live joint state' : `Joint state from ${ago(arm.updated_at)}`} · drag to rotate` : 'No joint reading yet · press Read joints',
            tech(' · URDF kinematic model'));
        if (!ui.rows) {
            ui.rows = window.ArmModel.LIMITS.map((_, i) => {
                const marker = el('i');
                const val = el('span', { class: 'val' }, '—');
                return { marker, val, node: el('div', { class: 'joint' }, el('span', { class: 'name' }, i === 6 ? 'Grip' : `J${i + 1}`),
                    el('span', { class: 'bar' }, marker), val) };
            });
            ui.controls = el('div', { class: 'arm-controls' });
            ui.joints = el('div', { class: 'tech', style: 'display:grid;gap:.45rem' }, el('div', { class: 'group-title' }, 'Joints'), ...ui.rows.map(r => r.node));
            ui.side.replaceChildren(ui.controls, ui.joints);
        }
        // Joint rows update in place so live telemetry never rebuilds the buttons under the pointer.
        window.ArmModel.LIMITS.forEach(([low, high], i) => {
            const value = q[i];
            const row = ui.rows[i];
            row.marker.hidden = value === undefined;
            if (value !== undefined) row.marker.style.left = `calc(${Math.min(100, Math.max(0, (value - low) / (high - low) * 100))}% - 1.5px)`;
            row.val.textContent = value === undefined ? '—' : `${rad(value)} rad`;
        });
        const caps = Object.fromEntries((device?.capabilities || []).map(c => [c.name, c]));
        const online = device?.status === 'online';
        const sig = JSON.stringify([Object.values(caps).map(c => [c.name, c.health]), online, device?.connection_epoch,
            caps['arm.replay.v1']?.properties?.recorded, detailOn()]);
        if (sig === ui.sig) return;
        ui.sig = sig;
        ui.controls.replaceChildren(...armControls(device, caps, online));
    }

    // Every declared arm.* capability gets a control; arguments come from its input_schema.
    function armControls(device, caps, online) {
        const ready = name => online && caps[name]?.health === 'ready';
        const button = (name, args, text, cls = 'btn', title = '') => el('button', {
            class: cls, type: 'button', disabled: !ready(name), title: title || `${name} ${JSON.stringify(args)}`,
            onclick: () => invoke(device, name, args),
        }, text);
        const form = (name, text, preset) => el('button', {
            class: 'btn', type: 'button', disabled: !ready(name), title: `${name} · edit arguments`,
            onclick: () => openAction(device, caps[name], typeof preset === 'function' ? preset() : preset),
        }, text);
        const enumOf = (name, field) => caps[name]?.input_schema?.properties?.[field]?.enum || [];
        const groups = [];
        const group = (title, cls, ...items) => {
            const kept = items.flat().filter(Boolean);
            if (kept.length) groups.push(el('div', { class: 'arm-group' }, el('div', { class: 'group-title' }, title), el('div', { class: `jog ${cls}` }, kept)));
        };
        group('Safety', 'two',
            caps['arm.stop.v1'] && button('arm.stop.v1', {}, 'STOP', 'btn wide stop', 'Interrupt the current arm operation'),
            caps['arm.state.v1'] && button('arm.state.v1', {}, 'Read joints'),
            caps['arm.tool_state.v1'] && button('arm.tool_state.v1', {}, 'Where is the tool?'));
        gestureRow(device, caps, ready, group);
        const recorded = caps['arm.replay.v1']?.properties?.recorded || [];
        group('Teach', 'three',
            caps['arm.record.v1'] && form('arm.record.v1', 'Record…', { name: 'my_gesture', duration_s: 5 }),
            recorded.map(name => button('arm.replay.v1', { name }, `▶ ${words(name)}`)),
            detailOn() && caps['arm.gesture_calibrate.v1'] && [
                button('arm.gesture_calibrate.v1', { target: 'pick', mode: 'here' }, 'Pick spot here', 'btn', 'Save the current gripper posture as the pick_front grasp'),
                button('arm.gesture_calibrate.v1', { target: 'box', mode: 'here' }, 'Box spot here', 'btn', 'Save the current gripper posture as the place_box release'),
                form('arm.gesture_calibrate.v1', 'Adjust spot…', { target: 'pick', mode: 'offset', dx_cm: 0, dy_cm: 0, dz_cm: 0 })]);
        const grip = caps['arm.gripper.v1'];
        if (grip) {
            const props = grip.input_schema?.properties || {};
            if (props.delta_rad) {
                const step = Math.min(0.05, props.delta_rad.maximum ?? 0.05);
                group('Gripper', 'three', button('arm.gripper.v1', { delta_rad: step }, 'Open'), button('arm.gripper.v1', { delta_rad: -step }, 'Close'));
            } else {
                const actions = enumOf('arm.gripper.v1', 'action');
                group('Gripper', 'three',
                    actions.includes('open') && button('arm.gripper.v1', { action: 'open' }, 'Open'),
                    actions.includes('close') && button('arm.gripper.v1', { action: 'close' }, 'Close'),
                    actions.includes('percent') && button('arm.gripper.v1', { action: 'percent', percent: 50 }, '50 %'));
            }
        }
        const directions = enumOf('arm.nudge.v1', 'direction');
        if (directions.length) {
            const cm = Math.min(1, caps['arm.nudge.v1'].input_schema.properties.cm?.maximum ?? 1);
            const label = { forward: 'Forward', back: 'Back', left: 'Left', right: 'Right', up: 'Up', down: 'Down' };
            group(`Nudge tool · ${cm} cm`, 'three', directions.map(direction =>
                button('arm.nudge.v1', { direction, cm }, label[direction] || direction)));
        }
        group('Named pose', 'three', enumOf('arm.pose.v1', 'name').map(name =>
            button('arm.pose.v1', { name }, words(name))));
        const wrist = caps['arm.wrist_rotate.v1'];
        const turn = caps['arm.move_joint.v1'];
        const deg = spec => Math.min(10, spec?.maximum ?? 10);
        group('Wrist and joints', 'four',
            wrist && button('arm.wrist_rotate.v1', { delta_deg: -deg(wrist.input_schema.properties.delta_deg) }, `Wrist −${deg(wrist.input_schema.properties.delta_deg)}°`, 'btn two-col'),
            wrist && button('arm.wrist_rotate.v1', { delta_deg: deg(wrist.input_schema.properties.delta_deg) }, `Wrist +${deg(wrist.input_schema.properties.delta_deg)}°`, 'btn two-col'),
            turn && [1, 2, 3, 4, 5, 6].flatMap(joint => {
                const step = Math.min(5, turn.input_schema.properties.delta_deg?.maximum ?? 5);
                return [button('arm.move_joint.v1', { joint, delta_deg: -step }, `J${joint} −${step}°`),
                    button('arm.move_joint.v1', { joint, delta_deg: step }, `J${joint} +${step}°`)];
            }));
        const legacy = caps['arm.move_joints.v1']?.input_schema?.properties?.delta_rad ? caps['arm.move_joints.v1'] : null;
        if (legacy) {
            const step = Math.min(0.15, legacy.input_schema.properties.delta_rad.maximum ?? 0.15);
            group('Joints', 'four', (legacy.input_schema.properties.joint_id?.enum || [1]).flatMap(id => [
                button('arm.move_joints.v1', { joint_id: id, delta_rad: -step }, `J${id} −`),
                button('arm.move_joints.v1', { joint_id: id, delta_rad: step }, `J${id} +`)]));
        }
        const joints = () => jointArray(S.arms?.[device.device_id]).slice(0, 6).map(v => Number((v ?? 0).toFixed(3)));
        const pick = caps['arm.pick.v1']?.properties?.target;
        group('Targets', 'two',
            caps['arm.home.v1'] && button('arm.home.v1', {}, 'Home', 'btn'),
            caps['arm.move_to.v1'] && form('arm.move_to.v1', 'Move to XYZ…', () => {
                const [x, y, z] = lastResult(device.device_id, 'arm.tool_state.v1')?.position_m || [0.28, -0.03, 0.5];
                return { x: +x.toFixed(3), y: +y.toFixed(3), z: +z.toFixed(3) };
            }),
            caps['arm.move_joints.v1'] && !legacy && form('arm.move_joints.v1', 'Set joint angles…', () => ({ joints_rad: joints() })),
            caps['arm.move_pose.v1'] && form('arm.move_pose.v1', 'Move to pose…', () => {
                const state = lastResult(device.device_id, 'arm.tool_state.v1');
                return { position_m: (state?.position_m || [0.28, -0.03, 0.5]).map(v => +v.toFixed(3)),
                    rpy_rad: (state?.rpy_rad || [0, 0, 0]).map(v => +v.toFixed(3)) };
            }),
            caps['arm.pick.v1'] && (pick?.target_id && pick?.position_m
                ? button('arm.pick.v1', { target_id: pick.target_id, position_m: pick.position_m }, `Pick ${pick.target_id}`, 'btn', 'Pick, lift and return the commissioned target')
                : form('arm.pick.v1', 'Pick target…', {})));
        return groups;
    }
    // arm.gesture.v1: one named button per gesture the adapter enumerates in its input_schema.
    // Labels come from properties.gestures ([{name,label}] or names) when the adapter provides them.
    function gestureRow(device, caps, ready, group) {
        const cap = caps['arm.gesture.v1'];
        if (!cap) return;
        const props = cap.input_schema?.properties || {};
        const field = ['name', 'gesture', 'id'].find(k => props[k]?.enum) || Object.keys(props).find(k => props[k]?.enum);
        const declared = cap.properties?.gestures;
        const labelOf = Object.fromEntries((Array.isArray(declared) ? declared : []).map(g => typeof g === 'string' ? [g, words(g)] : [g.name ?? g.id, g.label ?? words(g.name ?? g.id)]));
        const names = field ? props[field].enum : Object.keys(labelOf);
        if (!names.length) return group('Gestures', 'gestures', el('button', { class: 'btn', type: 'button', disabled: !ready('arm.gesture.v1'),
            onclick: () => openAction(device, cap) }, 'Play a gesture…'));
        const key = field || 'name';
        group('Gestures', 'gestures', names.map(name => el('button', {
            class: 'btn', type: 'button', disabled: !ready('arm.gesture.v1'), title: `arm.gesture.v1 {"${key}":"${name}"}`,
            onclick: event => {
                const b = event.currentTarget;
                b.classList.add('running');
                invoke(device, 'arm.gesture.v1', { [key]: name }).catch(() => {}).finally(() => setTimeout(() => b.classList.remove('running'), 1200));
            },
        }, GESTURE_TEXT[name] || labelOf[name] || words(name))));
    }
    function lastResult(deviceId, capability) {
        const op = S.operations.find(o => o.device_id === deviceId && o.capability === capability && o.state === 'succeeded');
        return op?.result?.result;
    }

    // ---------- actions ----------
    function toast(message, { error = false, title } = {}) {
        const card = $('#prompt');
        if (!card.hidden && card.dataset.mode === 'prompt') return;
        card.dataset.mode = 'toast';
        card.classList.toggle('error', error);
        $('#prompt-kind').textContent = title || (error ? 'Action failed' : 'Notice');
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
            toast(failure({ device_id: device.device_id, capability, error }), { error: true, title: `${capTitle(capability)} did not run` });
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
        return { node: el('label', { for: id }, words(name), input, help ? el('span', { class: 'help' }, help) : null), read: () => [name, read()] };
    }

    function builtinFields(device, cap, preset = {}) {
        const captures = S.operations.filter(op => op.evidence_id && op.mission_id === S.mission?.mission_id && op.state === 'succeeded');
        switch (cap.name) {
            case 'vision.capture.v1': {
                // A plain photo by default; picking a view asks the server to verify its marker (three-view challenge).
                const options = [['', 'No check: plain photo'], ...VIEWS.map(v => [v, `Verify the ${v} view (marker)`])];
                const select = el('select', { id: 'f-view' }, options.map(([value, label]) => el('option', { value, selected: value === (preset.target_view || '') }, label)));
                return [{ node: el('label', { for: 'f-view' }, 'Mission view', select, el('span', { class: 'help' }, 'Only the three-view challenge needs a marker check')),
                    read: () => ['__view', select.value] }];
            }
            case 'ui.display.v1':
                return [fieldFor('text', { type: 'string', maxLength: 500, default: 'Hello from PhysicalOS' }, true)];
            case 'ui.prompt.v1': {
                const prompt = fieldFor('prompt', { type: 'string', maxLength: 500, default: 'Please turn the object to show its side' }, true);
                const choices = fieldFor('choices', { type: 'string', default: 'ok:OK', description: 'id:Label, separated by commas (up to 3)' }, true);
                return [prompt, { node: choices.node, read: () => ['choices', choices.read()[1].split(',').map(s => s.trim()).filter(Boolean).slice(0, 3).map(item => {
                    const [id, label] = item.includes(':') ? item.split(':') : [item.toLowerCase().replace(/\W+/g, '_'), item];
                    return { id: id.trim(), label: (label || id).trim() };
                })] }];
            }
            case 'vision.detect.v1':
            case 'vision.ocr.v1': {
                const options = [['frame', 'Live frame on the device'], ...captures.slice(0, 8).map(op => [op.evidence_id, `Stored photo ${time(op.finished_at)} · ${op.target_view} · ${op.device_id}`])];
                const select = el('select', { id: 'f-source' }, options.map(([value, label]) => el('option', { value }, label)));
                return [{ node: el('label', { for: 'f-source' }, 'Source', select, el('span', { class: 'help' }, 'Stored photos must belong to the open mission')),
                    read: () => ['__source', select.value] }];
            }
            default: return null;
        }
    }

    let current = null;
    function openAction(device, cap, preset = {}) {
        const dialog = $('#action');
        fill($('#action-device'), deviceShort(device.device_id), tech(` · ${device.device_id} · epoch ${device.connection_epoch}`));
        $('#action-title').textContent = capTitle(cap.name);
        $('#action-name').textContent = cap.name;
        $('#action-error').textContent = '';
        $('#action-about').textContent = cap.properties?.description || cap.input_schema?.description || '';
        let fields = builtinFields(device, cap, preset);
        const schema = cap.input_schema;
        if (!fields) {
            if (schema && typeof schema === 'object' && schema.type === 'object' && !schema.oneOf && !schema.anyOf) {
                const required = new Set(schema.required || []);
                fields = Object.entries(schema.properties || {}).map(([name, spec]) =>
                    fieldFor(name, preset[name] === undefined ? spec : { ...spec, default: preset[name] }, required.has(name)));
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
            else if (name === '__view') { if (value) Object.assign(args, { target_view: value, verify_view: true }); }
            else if (name === '__source') args = value === 'frame' ? { source: 'frame' } : { source: 'evidence', evidence_id: value };
            else if (value !== undefined) args[name] = value;
        }
        return args;
    }
    function approvalDialog() {
        const screens = S.devices.filter(d => d.status === 'online' && d.capabilities.some(c => c.name === 'ui.prompt.v1' && c.health === 'ready'));
        if (!screens.length) return toast('No screen is online to show the approval.');
        $('#action-device').textContent = 'Mission';
        $('#action-title').textContent = 'Request approval';
        $('#action-name').textContent = 'mission.request_approval';
        $('#action-error').textContent = '';
        $('#action-about').textContent = 'The screen shows Approve and Reject. The mission completes only on Approve.';
        const select = el('select', { id: 'f-target' }, screens.map(d => el('option', { value: d.device_id }, deviceShort(d.device_id))));
        $('#action-fields').replaceChildren(el('label', { for: 'f-target' }, 'Show it on', select));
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
            $('#action-error').textContent = error.code === 'INVALID_ARGUMENT' ? error.message : current.device ? failure({ device_id: current.device.device_id, capability: current.cap.name, error }) : error.message;
        } finally {
            button.disabled = false;
        }
    });
    document.querySelectorAll('[data-close]').forEach(b => b.addEventListener('click', () => $('#action').close()));

    // ---------- operator device ----------
    // A notice dismisses on click; operator prompts stay until answered or cleared by the server.
    $('#prompt').querySelector('.prompt-card').addEventListener('click', () => {
        if ($('#prompt').dataset.mode === 'toast') $('#prompt').hidden = true;
    });

    const operatorView = {
        clear() {
            const card = $('#prompt');
            if (card.dataset.mode === 'prompt') card.hidden = true;
            card.dataset.mode = '';
        },
        message(text) {
            const card = $('#prompt');
            card.dataset.mode = 'toast';
            card.classList.remove('error');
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
            card.classList.remove('error');
            clearTimeout(toast.timer);
            $('#prompt-kind').textContent = kind === 'approval' ? 'Approval needed' : 'OpenClaw asks';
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

    // ---------- hover reasons: one floating tip, kept inside the window so it never covers the header ----------
    {
        const tip = $('#tip');
        document.addEventListener('pointerover', event => {
            const target = event.target.closest?.('[data-reason]');
            if (!target) { tip.hidden = true; return; }
            tip.textContent = target.dataset.reason;
            tip.hidden = false;
            const box = target.getBoundingClientRect();
            const width = tip.offsetWidth, height = tip.offsetHeight;
            const left = Math.min(Math.max(8, box.left), window.innerWidth - width - 8);
            const below = box.bottom + 6;
            tip.style.left = `${left}px`;
            tip.style.top = `${below + height > window.innerHeight - 8 ? box.top - height - 6 : below}px`;
        });
        document.addEventListener('scroll', () => { tip.hidden = true; }, true);
    }

    // ---------- presentation mode: larger type and a calmer layout for a projector or a recording ----------
    function presenting() { return document.documentElement.classList.contains('presenting'); }
    function setPresenting(on, remember = true) {
        document.documentElement.classList.toggle('presenting', on);
        $('#present-toggle').setAttribute('aria-pressed', String(on));
        if (remember) try { localStorage.setItem('physical-os-present', on ? '1' : ''); } catch (error) { /* private window */ }
        if (S) render();
    }
    {
        const asked = new URLSearchParams(location.search).get('stage');
        if (asked !== null) setPresenting(!['0', 'false', 'off'].includes(asked), false);
        else try { setPresenting(localStorage.getItem('physical-os-present') === '1', false); } catch (error) { setPresenting(false, false); }
    }
    $('#present-toggle').addEventListener('click', () => setPresenting(!presenting()));

    // ---------- detail mode ----------
    function setDetail(on) {
        document.body.classList.toggle('detail', on);
        $('#detail-toggle').setAttribute('aria-pressed', String(on));
        try { localStorage.setItem('physical-os-detail', on ? '1' : ''); } catch (error) { /* private window */ }
        if (S) { $('#devices').replaceChildren(); nodes.devices.clear(); render(); }
    }
    try { setDetail(localStorage.getItem('physical-os-detail') === '1'); } catch (error) { setDetail(false); }
    $('#detail-toggle').addEventListener('click', () => setDetail(!document.body.classList.contains('detail')));
    document.addEventListener('keydown', event => {
        if (!['d', 'D', 'p', 'P'].includes(event.key)) return;
        if (event.metaKey || event.ctrlKey || event.altKey || event.target.closest('input, textarea, select, dialog')) return;
        if (event.key === 'p' || event.key === 'P') setPresenting(!presenting());
        else setDetail(!document.body.classList.contains('detail'));
    });

    function describeCondition({ predicate, device_id }) {
        const { type, label, field, threshold, question, transition } = predicate;
        const condition = {
            object_appears: `${label} appears`,
            object_disappears: `${label} disappears`,
            count_at_least: `at least ${threshold} ${label || field || 'objects'}`,
            value_above: `${field} > ${threshold}`,
            value_below: `${field} < ${threshold}`,
            yes_no: `${question} · ${transition === 'no_to_yes' ? 'No → Yes' : 'Yes → No'}`,
        };
        return `${deviceShort(device_id)} · ${condition[type]}`;
    }

    function describeRuleActions(actions) {
        return actions.map(action => action.say ? `“${action.say}”` :
            `${TITLES[action.capability] || action.capability} · ${deviceShort(action.device_id)}`).join(' · ');
    }

    let rulesKey = '';
    let ruleAlertsKey = '';
    function renderRules() {
        const rules = S.rules || [];
        $('.rules-wrap').hidden = !rules.length && !(S.rule_alerts || []).length;
        const key = JSON.stringify(rules);
        if (key !== rulesKey) {
            rulesKey = key;
            fill($('#rules'), rules.length ? rules.map(rule => {
                const cancel = el('button', { type: 'button', class: 'btn', onclick: async () => {
                    cancel.disabled = true;
                    try {
                        await api(`/api/operator/rules/${encodeURIComponent(rule.rule_id)}`, undefined, 'DELETE');
                        refreshSoon(0);
                    } catch (error) {
                        cancel.disabled = false;
                        toast(error.message, { error: true });
                    }
                } }, 'Cancel');
                return el('div', { class: 'rule-row' }, el('div', {},
                    el('div', {}, describeCondition(rule.when), ' → ', describeRuleActions(rule.then)),
                    el('small', { class: 'muted' }, rule.issue || (rule.ready ? 'Watching' : 'Reading baseline'),
                        ' · until ', time(rule.expires_at))), cancel);
            }) : el('span', { class: 'muted small' }, 'No active rules'));
        }
        const alerts = S.rule_alerts || [];
        const alertKey = JSON.stringify(alerts);
        if (alertKey === ruleAlertsKey) return;
        ruleAlertsKey = alertKey;
        fill($('#rule-alerts'), alerts.slice(0, 3).map(({ payload, created_at }) => {
            const alert = el('article', { class: 'rule-alert' },
                el('div', { class: 'rule-row' },
                    el('strong', {}, describeCondition(payload.when)),
                    el('time', { class: 'muted small', datetime: created_at }, time(created_at))),
                el('div', {}, describeRuleActions(payload.then)),
                (payload.issues || []).map(issue => el('div', { class: 'muted small' }, issue)));
            if (payload.evidence_id) {
                image(payload.evidence_id).then(img => alert.append(el('img', {
                    src: img.src, alt: 'Photo captured after the rule triggered',
                }))).catch(() => alert.append(el('small', { class: 'muted' }, 'Photo unavailable')));
            }
            return alert;
        }));
    }

    // ---------- main ----------
    function render() {
        if (!S) return;
        renderHeader();
        renderSurface();
        renderPlug();
        renderDevices();
        renderViews();
        renderRules();
        renderSpotlight();
        renderLog();
        renderVoice();
        renderTalk();
        tick();
    }

    function logout(message) {
        token = null;
        $('#login').hidden = false;
        $('#login-error').textContent = message || '';
    }

    async function open(candidate) {
        token = candidate;
        try {
            S = await api('/api/operator/state');
            liveCursor = S.next_event_id;
        } catch (error) {
            return logout(error.code === 'UNAUTHORIZED' ? 'That token was not accepted.' : error.message);
        }
        $('#login').hidden = true;
        render();
        follow();
        setInterval(tick, 1000);
        setInterval(() => refreshSoon(0), 4000);
        window.OperatorScreen.start(candidate, operatorView).catch(error => { console.warn('operator screen stopped', error); toast('This screen stopped answering prompts from OpenClaw. Reload the page.', { error: true, title: 'Reload needed' }); });
    }

    $('#login-form').addEventListener('submit', event => {
        event.preventDefault();
        const input = $('#token');
        const candidate = input.value.trim();
        input.value = '';
        if (candidate) open(candidate);
    });

    // `physical-os demo` opens /#login=<one-time code>; trade it for the token and drop it from the address bar.
    const code = new URLSearchParams(location.hash.slice(1)).get('login');
    if (code) {
        history.replaceState(null, '', location.pathname);
        fetch('/api/console/login', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code }),
        }).then(async response => {
            const data = await response.json();
            if (!response.ok) throw new Error(data.error?.message || `HTTP ${response.status}`);
            return open(data.token);
        }).catch(error => logout(`${error.message}. Paste the operator token instead.`));
    }
})();
