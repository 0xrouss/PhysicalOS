// The browser acts as the `operator-ui` device (README §10.4): register, heartbeat, poll,
// confirm a prompt only after it has been painted, and answer through the interaction route.
(() => {
    const path = '/v1/devices/operator-ui';
    const capabilities = ['ui.display.v1', 'ui.prompt.v1', 'ui.clear.v1'].map(name => ({ name, health: 'ready' }));
    const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
    const painted = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));

    async function start(token, view) {
        const boot_id = crypto.randomUUID();
        let session = null;
        let nextHeartbeat = 0;
        let registration;
        let pending = null;

        async function post(url, body) {
            const response = await fetch(url, {
                method: 'POST',
                headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
                signal: AbortSignal.timeout(4000),
            });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error?.code || `HTTP ${response.status}`);
            return data;
        }

        function clear() {
            pending = null;
            view.clear();
        }

        async function present(command) {
            const operation = `${path}/operations/${command.operation_id}`;
            await post(`${operation}/ack`, session);
            if (command.capability === 'ui.clear.v1') {
                const id = command.arguments.interaction_id;
                const cleared = pending === id;
                if (cleared) clear();
                await post(`${operation}/result`, { ...session, result: { cleared, interaction_id: id } });
                return;
            }
            if (command.capability === 'ui.display.v1') {
                view.message(command.arguments.text);
                await post(`${operation}/result`, { ...session, result: { displayed: true } });
                return;
            }
            const { interaction_id, result_revision, kind } = command.interaction;
            pending = interaction_id;
            const answer = async choice => {
                try {
                    await post(`${path}/interactions/${interaction_id}/response`, {
                        ...session, interaction_id, result_revision,
                        display_operation_id: command.operation_id, choice_id: choice.id,
                    });
                    if (pending === interaction_id) clear();
                    return true;
                } catch (error) {
                    if (pending !== interaction_id) return true;
                    if (error.message === 'STALE_INTERACTION') { clear(); return true; }
                    view.status(`Answer not delivered (${error.message})`);
                    return false;
                }
            };
            const enable = view.prompt({ text: command.arguments.prompt, choices: command.arguments.choices, kind }, answer);
            await painted();
            await post(`${operation}/result`, { ...session, result: { displayed: true, interaction_id } });
            enable();
        }

        while (true) {
            try {
                if (session === null) {
                    registration = await post('/v1/devices/register', {
                        schema_version: 1, device_id: 'operator-ui', boot_id,
                        label: 'Operator screen', adapter_kind: 'operator_ui', capabilities,
                    });
                    session = { boot_id, connection_epoch: registration.connection_epoch };
                    nextHeartbeat = 0;
                    clear();
                }
                if (performance.now() >= nextHeartbeat) {
                    await post(`${path}/heartbeat`, { ...session, capabilities });
                    view.status('');
                    nextHeartbeat = performance.now() + registration.heartbeat_interval_ms;
                }
                const { command } = await post(`${path}/poll`, session);
                if (command) await present(command);
                await pause(registration.poll_interval_ms);
            } catch (error) {
                if (error.message === 'UNAUTHORIZED') throw error;
                view.status(`Operator screen reconnecting (${error.message})`);
                if (error.message === 'STALE_SESSION') {
                    session = null;
                    clear();
                }
                await pause(500);
            }
        }
    }

    window.OperatorScreen = { start };
})();
