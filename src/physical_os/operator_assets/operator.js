const login = document.querySelector('#login');
const input = document.querySelector('#token');
const connectionStatus = document.querySelector('#status');
const message = document.querySelector('#message');
const choices = document.querySelector('#choices');
const path = '/v1/devices/operator-ui';
const capabilities = ['ui.display.v1', 'ui.prompt.v1', 'ui.clear.v1'].map(name => ({ name, health: 'ready' }));
let pending = null;

function show(text = '') {
    message.textContent = text;
    choices.replaceChildren();
    pending = null;
}

async function serve(token) {
    const boot_id = crypto.randomUUID();
    let session = null;
    let nextHeartbeat = 0;
    let registration;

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

    async function present(command) {
        const operation = `${path}/operations/${command.operation_id}`;
        await post(`${operation}/ack`, session);
        if (command.capability === 'ui.clear.v1') {
            const id = command.arguments.interaction_id;
            const cleared = pending === id;
            if (cleared) show();
            await post(`${operation}/result`, { ...session, result: { cleared, interaction_id: id } });
            return;
        }
        if (command.capability === 'ui.display.v1') {
            show(command.arguments.text);
            await post(`${operation}/result`, { ...session, result: { displayed: true } });
            return;
        }
        const { interaction_id, result_revision } = command.interaction;
        show(command.arguments.prompt);
        pending = interaction_id;
        const buttons = command.arguments.choices.map(choice => {
            const button = document.createElement('button');
            button.type = 'button';
            button.textContent = choice.label;
            button.disabled = true;
            button.addEventListener('click', async () => {
                buttons.forEach(item => { item.disabled = true; });
                try {
                    await post(`${path}/interactions/${interaction_id}/response`, {
                        ...session, interaction_id, result_revision,
                        display_operation_id: command.operation_id, choice_id: choice.id,
                    });
                    if (pending === interaction_id) show(`Respuesta registrada: ${choice.label}`);
                } catch (error) {
                    if (pending !== interaction_id) return;
                    if (error.message === 'STALE_INTERACTION') show('La solicitud ya no está activa.');
                    else {
                        connectionStatus.textContent = `No se recibió la respuesta (${error.message}).`;
                        buttons.forEach(item => { item.disabled = false; });
                    }
                }
            });
            return button;
        });
        choices.replaceChildren(...buttons);
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        await post(`${operation}/result`, { ...session, result: { displayed: true, interaction_id } });
        buttons.forEach(button => { button.disabled = false; });
    }

    while (true) {
        try {
            if (session === null) {
                registration = await post('/v1/devices/register', {
                    schema_version: 1, device_id: 'operator-ui', boot_id,
                    label: 'Pantalla del operador', adapter_kind: 'operator_ui', capabilities,
                });
                session = { boot_id, connection_epoch: registration.connection_epoch };
                nextHeartbeat = 0;
            }
            if (performance.now() >= nextHeartbeat) {
                await post(`${path}/heartbeat`, { ...session, capabilities });
                connectionStatus.textContent = 'Conectado';
                nextHeartbeat = performance.now() + registration.heartbeat_interval_ms;
            }
            const { command } = await post(`${path}/poll`, session);
            if (command) await present(command);
            await new Promise(resolve => setTimeout(resolve, registration.poll_interval_ms));
        } catch (error) {
            if (error.message === 'UNAUTHORIZED') throw error;
            connectionStatus.textContent = `Reconectando (${error.message})`;
            if (error.message === 'STALE_SESSION') {
                session = null;
                show();
            }
            await new Promise(resolve => setTimeout(resolve, 500));
        }
    }
}

login.addEventListener('submit', async event => {
    event.preventDefault();
    const token = input.value.trim();
    input.value = '';
    if (!token) return;
    login.hidden = true;
    connectionStatus.textContent = 'Conectando…';
    try {
        await serve(token);
    } catch (error) {
        connectionStatus.textContent = `Conexión rechazada (${error.message})`;
        show();
        login.hidden = false;
        input.focus();
    }
});
