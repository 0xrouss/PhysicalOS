# Demo y día de entrega · Claw Hack

Entrega: **5 de diciembre, 16:00 (UTC+8)**. Este documento es el guion operativo. Los detalles de cada pieza están en los READMEs enlazados.

## Pitch

- **Problema.** Los agentes viven dentro de una pantalla. Cada dispositivo físico necesita su integración, y el agente no se entera cuando se enchufa o se desconecta algo.
- **Qué es PhysicalOS.** Un cuerpo modular para OpenClaw. Enchufas hardware, se identifica solo y el agente lo usa al momento, sin tocar código. OpenClaw decide; PhysicalOS valida, ejecuta, observa y guarda el progreso.
- **Qué se ve.** Una PineaCam se enchufa y aparece en la consola con sus capacidades. Le hablamos al StickS3 y OpenClaw, con MiniCPM5 de ModelBest, responde por el altavoz, hace fotos y mueve el brazo Seeed reBot. Si desconectamos una cámara, el agente sigue con la otra.
- **Software.** Un servidor MCP con tres herramientas estables (`physical_list`, `physical_execute`, `physical_status`), un discovery USB/Wi‑Fi con adaptadores declarados por manifiesto, una consola en vivo y dos skills de OpenClaw: `physical-os` y `learn-unknown-device`.
- **Hardware.** Dos PineaCam (cámara con detección y OCR en la placa), un M5Stack StickS3 (micro, altavoz, pantalla, botones) y un brazo Seeed reBot B601-DM con 13 acciones MCP y su URDF.
- **Matiz honesto.** Sirve para cualquier hardware que tenga adaptador, y el propio agente puede escribir ese adaptador con `learn-unknown-device`.

Frase de una línea: *«PhysicalOS le da a un agente un cuerpo físico modular: enchufas hardware, se identifica solo y el agente puede usarlo por voz al momento, sin tocar código.»*

## Preparación en el venue

**Red.** Usad USB para las PineaCam y el brazo. MUSZ_Guest aísla a los clientes, así que un dispositivo en esa red no llega al puerto 8000 del Mac. Comprobad que ModelBest responde desde la red del venue antes de subir. Si necesitáis Wi‑Fi para algo, usad el hotspot del móvil y comprobad `ping <IP del dispositivo>` desde el Mac.

**Orden de conexión** (con el Mac ya arrancado y sin procesos viejos de PhysicalOS):

1. **Brazo.** Colocad el brazo sobre su apoyo pasivo, con la zona despejada y los cables fuera del recorrido. Conectad la fuente de **24 V** con el corte al alcance de la mano. Luego enchufad al Mac el XCAN-USB (`0c72:000c`) y, si se usa, la cámara de muñeca.
2. **Servidor y discovery.** Arrancadlos según el apartado [Arranque y parada](#arranque-y-parada). Abrid la consola en el proyector.
3. **PineaCam 1.** Conectadla con un cable USB‑C **de datos**: muchos cables sólo cargan. Esperad a que la consola marque *Capabilities*.
4. **StickS3.** Conectadlo por USB‑C de datos y localizad el puerto con `ls /dev/cu.usbmodem*`.
5. **PineaCam 2.** Dejadla **encendida, probada y desenchufada** junto a la mesa: es la que se enchufa en directo.

**Si una PineaCam no enumera** (no aparece la interfaz `enX` ni la banda de plug and play): apagadla y encendedla **con el cable de datos puesto**. Así se restauró la enumeración USB en la prueba física, y discovery abre una época nueva con el mismo ID. Si sigue sin aparecer, cambiad el cable antes que el puerto.

**StickS3 para voz.** El puente de voz usa el USB serie del Stick. Dejad `stick-01` fuera de `DISCOVERY_DEVICE_IDS` en `discovery/.env` durante la demo. Discovery reconoce el Stick por sus descriptores USB sin abrir el puerto y la consola lo muestra en *Voice*. Las aprobaciones se hacen en la consola (`operator-ui`). `./scripts/preflight.sh` copia `physicalos_voice.py` al Stick si falta o no coincide con el del repo, y lo verifica por sha256; hacedlo con el puente de voz parado. A mano:

```sh
PORT=/dev/cu.usbmodem101   # el que enumere
uv run --with mpremote mpremote connect "$PORT" resume cp \
  firmware/m5_stick_s3/src/physicalos_voice.py :/flash/physicalos_voice.py
```

## Arranque y parada

Necesitáis tres terminales en la raíz del repo, además del navegador.

**1 · Servidor y discovery** (perfil físico). La primera vez, haced `uv run physical-os init` y rellenad `discovery/.env` siguiendo la [guía de discovery](discovery/README.md). Para el brazo, añadid en ese archivo las aprobaciones y referencias del [README del reBot](adapters/seeed_arm/README.md#movimiento-supervisado-del-seguidor).

```sh
uv run python -m discovery.service install    # LaunchAgent: servidor + discovery juntos
uv run python -m discovery.service status
uv run physical-os token                       # token para la consola
open http://127.0.0.1:8000/
```

Alternativa en primer plano: `uv run physical-os serve --profile physical --host 0.0.0.0` en una terminal y `uv run --with mpremote==1.27.0 python -m discovery` en otra.

**La cámara entiende lo que ve** (`vision.describe.v1`: foto de la PineaCam + MiniCPM-V-4.7 de ModelBest, ~2–3 s). El servidor necesita `MODELBEST_API_KEY` en el `.env` de la raíz desde la que arranca (o en su entorno). Sin red responde con la detección YOLO local y lo dice. Frases para los jueces: *«¿Qué tengo en la mano?»*, *«¿Cuántas personas hay y de qué color es mi camiseta?»* y, tras mover algo, *«¿Y ahora qué ha cambiado?»*. «Cuenta los objetos» sigue usando la detección y «lee el texto», el OCR.

**2 · Gateway de OpenClaw** (MiniCPM5 vía ModelBest; `MODELBEST_API_KEY` en `.env`). Comprobad que `openclaw --version` devuelve 2026.12.2.

```sh
export OPENCLAW_STATE_DIR="$HOME/.cache/physicalos-openclaw-voice"
export PHYSICAL_OS_OPENCLAW_PROMPT_PLUGIN="$PWD/adapters/voice/openclaw-voice-prompt"
export PHYSICAL_OS_MCP_URL=http://127.0.0.1:8000/mcp
mkdir -p "$OPENCLAW_STATE_DIR"
cp adapters/voice/openclaw.modelbest.json "$OPENCLAW_STATE_DIR/openclaw.json"
export OPENCLAW_CONFIG_PATH="$OPENCLAW_STATE_DIR/openclaw.json" OPENCLAW_GATEWAY_PORT=18793
uv run --env-file .env openclaw mcp doctor physical_os --probe    # - physical_os: ok
uv run --env-file .env openclaw gateway run --allow-unconfigured --bind loopback --port 18793
```

**3 · Puente de voz**, con las mismas variables `OPENCLAW_*` y `PHYSICAL_OS_MCP_URL` exportadas:

```sh
uv run --env-file .env python -m adapters.voice --profile physical --openclaw-warm --usb "$PORT"
```

Con `--usb` el puente atiende también la caja *Talk to the body* del panel Voice de la consola. Sin StickS3, cambiad `--usb "$PORT"` por `--console`.

**StickS3 por Wi-Fi (opcional).** Con el puente USB parado, configurad y arrancad la app con `uv run python -m adapters.voice.stick_wifi setup --port "$PORT"`.
- Antes de arrancar el puente Wi-Fi, ejecutad `uv run python -m adapters.voice.stick_wifi check`. Si la red aísla a los clientes, probad el hotspot del móvil o del Mac y repetid la configuración.
- Arrancad el puente con `uv run --env-file .env python -m adapters.voice --profile physical --openclaw-warm --wifi`. El panel Voice sigue disponible. Añadid `--mac-speaker` para oír las respuestas en el Mac.
- Si apagáis el Stick, volved a arrancar la app con `uv run python -m adapters.voice.stick_wifi start --port "$PORT"`. La app se reconecta sola si se cae la red o el puente.
- Para volver a USB, parad el puente y borrad la configuración con `uvx mpremote connect "$PORT" resume rm :/flash/physicalos_wifi.json`. Después arrancad con `--usb "$PORT"`.

**StickS3 por Bluetooth LE.** Con el puerto del Stick libre, configurad y arrancad la app con `uv run python -m adapters.voice.stick_ble setup --port "$PORT"`.
- Ejecutad `uv run --with bleak python -m adapters.voice.stick_ble check`, autorizad Bluetooth en macOS si lo pide y desconectad el cable con el Stick encendido.
- Arrancad con `uv run --with bleak --env-file .env python -m adapters.voice --profile physical --openclaw-warm --ble --mac-speaker`. Mantened A para hablar. El Stick muestra el texto y el Mac reproduce la respuesta.
- Tras apagar el Stick, arrancad la app con `uv run python -m adapters.voice.stick_ble start --port "$PORT"`. Para volver al transporte previo, borrad sólo el perfil BLE con `uvx mpremote connect "$PORT" resume rm :/flash/physicalos_ble.json`.

**Parada.** Usad Ctrl+C en el puente y en el Gateway. Después ejecutad `uv run python -m discovery.service uninstall`, que para el servidor y discovery y conserva logs y configuración. Antes de desenchufar, apagad la fuente de 24 V del brazo.

**Logs.**

| Qué | Dónde |
| --- | --- |
| Servidor y discovery (servicio) | `~/Library/Logs/PhysicalOS/stdout.log` y `stderr.log` (`tail -f`) |
| Etapas de plug and play, operaciones, voz | Consola: banda *plug and play*, *Actions* y *Voice* |
| OpenClaw | Terminal del Gateway y `openclaw mcp doctor physical_os --probe` |
| Voz | Terminal del puente: transcripción, decisión, `operation_id` y tiempos |
| Estado de una operación | `physical_status` con su `operation_id`, o clic en *Actions* |

## Checklist física

Haced este repaso antes de cada ensayo y 10 minutos antes de subir. Empezad por `./scripts/preflight.sh` (o `uv run physical-os preflight`), con las variables `OPENCLAW_*` y `PHYSICAL_OS_MCP_*` exportadas: en unos segundos comprueba sin mover hardware un único servidor en el puerto, consola, tokens, MCP, dispositivos reales y simulados, misión abierta, servicio de discovery, OpenClaw y su Gateway, ModelBest, plan B, audio y que el StickS3 tiene el `physicalos_voice.py` del repo (si no, lo copia; `--no-stick-copy` sólo lo comprueba). Cada `FALLO` o `AVISO` dice qué hacer. Termina con `LISTO` o `NO LISTO`. Los tiempos con cifra se midieron en ensayos. Los marcados «medir» todavía no tienen medición: anotadlos en el primer ensayo.

| Dispositivo | Comando o acción | Qué debe verse | Tiempo |
| --- | --- | --- | --- |
| PineaCam 1 | Enchufar; en la consola, botón `vision.capture.v1` | Banda *Connected → Identified → Adapter deployed → Registered → Capabilities*, después la foto en *Spotlight* | medir el plug and play; la captura dura segundos |
| PineaCam 1 | Botón `vision.detect.v1` con `frame` | Cajas sobre la foto (YOLOv5s en la placa: 22 ms de inferencia) | segundos |
| PineaCam 2 | Enchufar y desenchufar | Mismo ID con una época nueva; offline tras el timeout de heartbeat (8 s) | medir |
| Brazo | `uv run --locked python -m adapters.seeed_arm.rehearsal --physical rebot-follower` | Primero las lecturas de los 7 encoders. Antes de cada movimiento pide `ejecutar` u `omitir`: pasos de 1°, 1 cm, home, agarre si está publicado y paro. El URDF de la consola se anima. | medir (aprox. 1 min con confirmaciones) |
| Brazo | En la consola, *Safety → STOP* | `arm.stop.v1` termina `succeeded`; en hardware inhibe movimientos hasta reiniciar el adaptador | inmediato |
| Stick, micro y voz | Mantened **A**, decid «¿Qué hardware tengo?» y soltad | Transcripción en *Voice*; «Vale, un momento» y después la respuesta por el altavoz | acuse 0,9 s; respuesta útil 5–7 s en el Mac (altavoz del Stick: medir) |
| Stick, botón B | Mantened A y pulsad **B** antes de soltar | Grabación cancelada, sin operación nueva | inmediato |

Ejecutad el STOP del brazo **al final** del repaso: después hay que reiniciar el adaptador para volver a mover.

## Pinza del brazo: revisión y decisión

En la última prueba las mordazas se desalinearon: al buscar extremos, una se abría mientras la otra se acercaba al centro, y la asimetría siguió al volver a 4,187 rad ([detalle](adapters/seeed_arm/README.md#perfil-continuo-con-el-sdk-de-seeed)).

1. **Con la fuente de 24 V cortada**, mirad ambas mordazas. Mover la pinza a mano no es parte del procedimiento. Revisad tornillos y acoplamiento del accionamiento, comprobad que ningún cable entra en el recorrido y que las dos mordazas son simétricas respecto al centro.
2. Con la fuente conectada, la zona despejada y el corte al alcance, ejecutad desde la consola `arm.gripper.v1` con `percent` 50. Luego probad `open` y `close` si los extremos `gripper.open_rad`/`close_rad`/`contact_nm` están configurados en el perfil SDK. Observad que **las dos** mordazas se mueven en sentido contrario y simétrico.
3. Cerrad sobre la pieza con `close`. El adaptador devuelve error si cierra hasta el extremo sin confirmar contacto.

**El «coger» (`arm.pick.v1`) entra en la demo sólo si se cumplen las tres condiciones:**

- La pinza abre y cierra simétrica y confirma contacto con la pieza.
- `arm.pick.v1` aparece publicado en `physical_list` (exige `pick` y `gripper` medidos en el perfil).
- Ha completado **3 agarres seguidos** en el ensayo sobre la pieza y en su posición marcada.

Si un ensayo sale bien, grabadlo en vídeo como respaldo. Si sólo falla el agarre pero la pinza es simétrica, enseñad abrir y cerrar. Si la pinza sigue asimétrica, no la mováis en la demo: enseñad desplazamientos, poses y STOP, y el agarre en el brazo simulado (la cabecera de la consola indica *Simulation*).

## Guion (2:30)

Una persona habla y otra opera. Usad frases cortas en un solo idioma. El guion está en español; la voz también entiende inglés si el jurado lo prefiere. La consola debe estar siempre en el proyector. Ensayadlo tres veces con cronómetro.

| Tiempo | Se dice / se hace | Hardware | Consola |
| --- | --- | --- | --- |
| 0:00–0:20 | «Los agentes de IA viven atrapados en una pantalla. Hoy le damos a OpenClaw un cuerpo.» | Brazo, PineaCam 1 y Stick conectados | *Body* con los dispositivos online |
| 0:20–0:50 | Se enchufa la **PineaCam 2**. «Nadie ha escrito código para este momento.» | La cámara se identifica, se despliega su adaptador y pasa su autoprueba JPEG | Banda *Connected → … → Capabilities*; aparece `pinecone-02` |
| 0:50–1:10 | Al Stick, manteniendo A: **«¿Qué hardware tengo?»** | El altavoz dice «Vale, un momento» y luego la respuesta | *Voice*: transcripción y respuesta (pulsad *Details* o la tecla D para ver capacidades, IDs y tiempos) |
| 1:10–1:30 | **«¿Qué ves?»** | La PineaCam captura y detecta en la placa | *Spotlight*: foto con cajas; *Actions*: `vision.detect.v1` |
| 1:30–2:00 | **«Mueve el brazo a la izquierda»**, después **«Abre la pinza»** (sólo si la pinza pasó la revisión) | El brazo se desplaza 1 cm; la pinza abre | El URDF se anima en directo; `arm.nudge.v1` y `arm.gripper.v1` en *Actions* |
| 2:00–2:20 | Se desenchufa la **PineaCam 1**. Cuando la consola la marque offline, al Stick: **«Haz una foto»** | La foto la hace la cámara que queda | La banda se pone en rojo; `pinecone-01` pasa a offline (unos 8 s; el puente refresca el inventario cada 10 s) y la operación sale en `pinecone-02` |
| 2:20–2:30 | «Hardware: cámaras, Stick y brazo de Seeed. Software: MCP, discovery y dos skills de OpenClaw, con MiniCPM de ModelBest. Open source.» | — | — |

La voz entiende inventario, foto («haz una foto»), escena («¿qué ves?»), desplazamientos de 1 cm en seis direcciones («sube el brazo», «mueve el brazo a la izquierda»), abrir y cerrar la pinza, volver a la posición inicial, «¿dónde está la herramienta?» y los gestos de la biblioteca: «saluda», «señala la cámara», «asiente», «niega», «estírate», «mira la mesa», «coge la pieza», «déjala en la caja». OpenClaw también recibe el resto de capacidades que declaran los dispositivos, con su esquema, salvo grabar, reproducir, calibrar y los movimientos absolutos. «Para» o «para el brazo» lanza `arm.stop.v1` en menos de un segundo sin pasar por el modelo; mientras el Stick espera el resultado de otro turno no escucha, así que para un STOP inmediato usad *Safety → STOP* en la consola. Los gestos tardan 6–11 s hasta la respuesta.

1. Con la botella visible para la PineaCam, di «Vigila la mesa. Si alguien coge la botella, avísame» y espera a que la regla indique *Watching* en *Rules*.
2. El juez coge la botella. En simulación, escribe `object pinecone-01 bottle absent` en el terminal de `physical-os demo`.
3. El Mac dice el aviso y *Rules* muestra la alerta con una foto de la mesa. Para cortar la vigilancia antes de que se cumpla, di «Para de vigilar».

Si YOLO falla con la cámara a ras de mesa, di «Vigila la mesa. Si alguien coge el móvil, avísame» o «Usa MiniCPM-V y avísame si alguien coge la botella». MiniCPM-V comprueba una imagen cada 3 s aproximadamente. Espera a *Watching* antes de retirar el objeto y deja pasar dos lecturas para el aviso.

## Momento estrella: hardware desconocido

Se enchufa un dispositivo para el que PhysicalOS no tiene ni una línea de código y el agente aprende a usarlo en directo. Es el Tindra Labs AN-2 `SIMULATED`, un nodo ambiental ficticio con temperatura, luz y un anillo RGB. Va por puerto serie (USB `1209:0010`). Su [datasheet](fixtures/tindra-an2/DATASHEET.md) tiene diez líneas, como el de un fabricante. El emulador publica el puerto en el bus virtual de discovery. No hay manifiesto, adaptador ni identidad para él: el comando borra `discovery/.state/learned/` al arrancar.

**Comando** (sustituye a `physical-os demo` en el ensayo de este momento; requiere `openclaw` 2026.12.2 y `MODELBEST_API_KEY` en `.env`):

```sh
uv run --env-file .env physical-os demo --unknown-device
```

En la terminal de la demo, `plug an2` enchufa el AN-2. `say <frase>` envía una orden de texto por OpenClaw, como haría el puente de voz. Después vienen `unplug an2` y `forget`, que olvida lo aprendido para repetir. `--plug-after 5` lo enchufa solo y `--rehearse 3` hace tres pasadas cronometradas y escribe el resumen en `discovery/.state/unknown-device-rehearsal.json`.

**Qué pasa y qué se ve** (ensayo con `--rehearse 3` en el Mac, desde el enchufe; registro a los 19,2 / 12,8 / 12,5 s y las dos órdenes de voz hechas a los 45,6 / 36,5 / 34,4 s):

| t | Qué ocurre | Consola |
| --- | --- | --- |
| 0 s | `plug an2` | Tarjeta *AN-2 Ambient Node · Plugged in over USB serial* |
| ~1 s | Discovery no lo reconoce y guarda el informe en `discovery/.state/unknown/` | Tarjeta amarilla *New hardware, not recognised yet* |
| ~1 s | OpenClaw (MiniCPM5) ejecuta la skill `learn-unknown-device` con el informe y el datasheet | Tarjeta azul *Unknown hardware · OpenClaw is learning it* con los pasos y el cronómetro |
| ~10 s | El borrador pasa la validación automática y la autoprueba de sólo lectura (`?ID`, `?T`, `?L`) contra el puerto | *Self-test passed: …* |
| ~10 s | Se generan el manifiesto y el adaptador y se provisiona su identidad | — |
| 12–20 s | Discovery recarga sin reiniciar, lo identifica y el lanzador genérico arranca el adaptador, que se registra | *Connected → … → Capabilities live · learned live in N s*, y el dispositivo en *Body* con un formulario por capacidad |
| ~25 s | `say ¿Qué temperatura hace?` → «Simulación: 23,7 °C» (11–15 s por orden) | *Voice* y *Actions* |
| ~35 s | `say Enciende la luz en rojo` → el anillo se pinta rojo en la terminal | *Actions*: la capacidad de color con `r=255` |

Los nombres de las capacidades los elige el modelo en cada pasada (`env.temperature.v1`, `light.color.v1`…). Las órdenes de voz se resuelven con la descripción y el esquema que declaró el dispositivo. Los botones de *Body* sirven igual.

**Frase:** «Este aparato no existía para PhysicalOS hace treinta segundos. El agente ha leído su hoja de datos, ha escrito su adaptador, lo ha probado sin tocar nada y ya lo usa por voz.»

**Seguridad que se puede contar:** el informe y el datasheet son datos no fiables. El borrador del modelo sólo pasa si cumple el formato, los esquemas y las expresiones. La autoprueba envía únicamente los comandos de lectura documentados; los de escritura sólo se renderizan. Con hardware real, la demo espera a que el operador escriba `learn yes` antes de enviar el primer byte.

**Con un dispositivo real del venue** (USB serie genérico con protocolo de texto por líneas y su documentación):

```sh
uv run --env-file .env physical-os demo --unknown-device --real-usb --datasheet ruta/al/protocolo.md
```

Discovery vigila también el USB real. El dispositivo aparece como desconocido y la terminal pide permiso para la autoprueba de sólo lectura (`learn yes` / `learn no`). El dispositivo no se marca `SIMULATED`; `say` lo usa en una misión física. Si el protocolo es binario o no tiene un comando de lectura seguro, quedaos con el AN-2.

**Plan B de este momento:**

| Falla | Qué hacer |
| --- | --- |
| Un borrador falla la validación | No hace falta nada: el error vuelve al modelo y lo corrige (como mucho tres borradores, unos 10 s cada uno). Contadlo como parte de la demo. |
| OpenClaw no arranca o tarda | `learn retry`. Si persiste, relanzad con `--learn-backend modelbest`, que envía el mismo brief directamente a MiniCPM5 sin OpenClaw, y decidlo en voz alta. |
| ModelBest no responde | Enseñad el vídeo del ensayo y, en directo, el resto de la demo. |
| La voz no ejecuta la orden | `say` ya repite la frase una vez si el agente no ejecutó nada (se ve en la terminal). Si vuelve a fallar, usad el formulario de la capacidad en *Body*: el contrato es el que el dispositivo declaró. |

## Plan B

Decidlo en voz alta y sin dramatismo: «esto es el modo simulado».

| Falla | Qué hacer |
| --- | --- |
| La voz o ModelBest no responde | El puente pasa solo a «Modo local» si ModelBest no responde, el Gateway está parado o no hay acción en 15 s: foto, «¿qué ves?», izquierda, pinza e inventario siguen funcionando ([plan B](adapters/voice/README.md#plan-b-sin-modelo)). Para lo demás, usad los botones de la consola: cada capacidad tiene uno. |
| No hay StickS3, o alguien del público quiere probar | Usad la caja *Talk to the body* del panel Voice de la consola: escribid y pulsad Enter, o mantened el micro. Sigue el mismo camino que el Stick (Whisper, OpenClaw o su plan B, capacidades) y la respuesta se oye en el Mac; *Sound on/off* la silencia. En físico, arrancad el puente con `--console` en lugar de `--usb`; `physical-os demo` ya lo arranca solo, con su propio Gateway caliente: ~7 s por orden. |
| La voz responde «Hay otra misión abierta» | Una misión de OpenClaw quedó abierta. Pulsad *Cancel* en la misión de la consola y repetid la orden. Las misiones de voz huérfanas se cierran solas. |
| PineaCam 2 no enumera en directo | Reiniciadla con el cable puesto. Si no aparece en 20 s, enseñad el plug and play con la otra cámara o en simulación. |
| El brazo falla o no es seguro | Pulsad *STOP*, cortad los 24 V y seguid con el brazo simulado. |
| Todo el hardware | `uv run physical-os demo` levanta el servidor, dos PineaCam, el StickS3 y el reBot DM simulados, con la consola ya iniciada. En su terminal, `plug pinecone-02` y `unplug pinecone-01` reproducen el plug and play y la desconexión; `approve` responde una aprobación. La cabecera de la consola indica *Simulation*. Requiere una vez `uv run python -m adapters.seeed_arm.sdk_setup`. |
| Voz en simulación | `uv run python -m adapters.voice --token-dir <dir que imprime la demo> --agent offline --usb "$PORT"` usa los comandos fijos sin LLM. |

## Skills de OpenClaw

`physical-os` convierte el MCP de PhysicalOS en un comportamiento que cualquier agente de OpenClaw sabe seguir. Le enseña a descubrir el cuerpo antes de actuar, a abrir la misión en el modo correcto y a ejecutar y seguir cada operación. También le indica que pida guía o aprobación a una persona en vez de aprobar por su cuenta, y que vuelva a listar dispositivos cuando algo se conecta o desaparece, sin perder el progreso. `learn-unknown-device` es la otra mitad. Cuando discovery ve un USB que no conoce, el agente identifica el modelo, escribe el manifiesto y un adaptador mínimo y lo prueba contra el servidor; antes de escribir en el dispositivo pide confirmación humana. Juntas, una skill usa el cuerpo y la otra lo amplía, y las dos funcionan con el formato estándar de skills de OpenClaw 2026.12.

```sh
openclaw skills install ./skills/physical-os
openclaw skills install ./skills/learn-unknown-device
openclaw skills info physical-os          # physical-os ✓ Ready · Config: ✓ mcp.servers.physical_os
```

Para enseñarlas, usad `/physical-os <petición>` en una sesión normal de OpenClaw y `/learn-unknown-device discovery/.state/unknown/<informe>.json`. La voz usa su propio prompt, porque MiniCPM5 rechaza el prompt por defecto de OpenClaw. Si `tools.allow` está restringido, añadid `skills_search` y `skills_read`. [Instalación y prueba](skills/README.md)

## Día de entrega

- **Mañana:** checklist completa, revisión de pinza y decisión sobre el agarre. Después, dos ensayos con cronómetro.
- **Antes de las 14:00:** congelad `main` (nada de merges que toquen la demo) y grabad el vídeo de respaldo del recorrido completo. Indicad en el vídeo cualquier tramo simulado.
- **Antes de las 15:30:** enviad la entrega con el enlace del repo, el vídeo y este pitch. Anotad el commit, la versión de OpenClaw (2026.12.2), el modelo (MiniCPM5-15B-A2.5B) y los IDs de dispositivo usados.
- **10 minutos antes de subir:** ejecutad `./scripts/preflight.sh` y resolved cada `FALLO`. Probad una foto desde la consola y decid «¿Qué hardware tengo?» al Stick.
