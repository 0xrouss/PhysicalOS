# Seeed Studio reBot B601-DM

## Integración por discovery

El montaje aparece como tres adjuntos USB independientes. Cada uno tiene su propio ID de dispositivo, token y época de registro.

| Adjunto observado | Manifiesto | Capacidad MCP |
| --- | --- | --- |
| XCAN-USB `0c72:000c` | `rebot-follower.json` | `arm.state.v1` |
| Puerto serie `USB Serial` `1a86:7523` del reBot Arm 102 | `rebot-leader.json` | `arm.state.v1` |
| `USB HD Camera` UVC `1e45:8022` | `rebot-wrist.json` | `vision.capture.v1` |

Discovery puede generar los informes de los tres adjuntos en `discovery/.state/unknown/` a partir de sus descriptores USB. Esos informes son la entrada de [learn-unknown-device](../../skills/learn-unknown-device/README.md). Los manifiestos del reBot están en `discovery/manifests/` y lanzan el adaptador con el mecanismo genérico. El puente serie usa un chip presente en muchos productos. Confirma físicamente cada cable y empareja la ubicación USB del informe antes de desplegar.

1. Provisiona tres identidades físicas distintas en el archivo de credenciales del servidor. Autoriza `arm.state.v1` en las del seguidor y del líder, y `vision.capture.v1` en la de la cámara. Añade los tres IDs a `DISCOVERY_DEVICE_IDS`. Para cada ID configura `DISCOVERY_DEVICE_<ID>_USB_LOCATION` con los ocho dígitos hexadecimales del informe y `DISCOVERY_DEVICE_<ID>_TOKEN` con su credencial privada. Cambiar de puerto u orden en un hub puede requerir actualizar la ubicación.
2. En macOS Apple Silicon instala el controlador de usuario [PCBUSB](https://mac-can.github.io/drivers/libPCBUSB.html) y haz que su `libPCBUSB.dylib` esté disponible en la ruta de búsqueda del proceso. El manifiesto usa `PCAN_USBBUS1` para un solo puente XCAN-USB y el adaptador rechaza una selección ambigua. La cámara requiere Swift y acceso a Cámara para la aplicación anfitriona de macOS. Se selecciona por la identidad AVFoundation derivada de ubicación, VID y PID.
3. Obtén la aprobación del operador siguiendo la autoprueba de la skill antes de abrir los buses de los motores. Después arranca discovery con `REBOT_READ_APPROVED=1` en su entorno. El seguidor pide feedback Damiao por CAN a 1 Mbit/s. El líder consulta `0x0a` en UART a 1 Mbaud. La cámara puede funcionar sin la aprobación de los buses. Cada capacidad pasa a `ready` al obtener una lectura válida. [Seeed y LeRobot](https://wiki.seeedstudio.com/rebot_arm_b601_dm_lerobot/) · [Manual Damiao](https://files.seeedstudio.com/products/Damiao/DM-J4310-en.pdf) · [Protocolo Fashion Star](https://fashionstar.com.hk/wiki/protocols/servo/uart-rs485/)
4. En OpenClaw, usa `physical_list` para identificar cada proveedor y su época. Llama a `physical_execute` con `action: "capability.invoke"`, una misión activa, el ID, la época y una clave de idempotencia nueva. Para `arm.state.v1` usa `arguments: {}`. Para la cámara usa `arguments: {"target_view": "front"}` o la vista solicitada por la misión. La posición de la cámara depende del montaje. `physical_status` devuelve las posiciones en radianes, los IDs que faltan o el JPEG nuevo con `include_images: true`. El líder usa IDs 0–6 y el seguidor usa 1–7. El último motor es la pinza en ambos.

El adaptador ofrece lectura y captura. Las posiciones son las devueltas por cada bus y pueden tener referencias angulares distintas entre brazos. Para aprobar la lectura en la pantalla local de PhysicalOS, abre `/`, introduce el token de operador y responde a la solicitud en esa pestaña. Si el líder enumera por USB y los siete servos no responden, verifica también su alimentación independiente de 12 V / 2 A. El USB lleva datos. [Montaje y alimentación según Seeed](https://wiki.seeedstudio.com/rebot_arm_b601_dm_lerobot/)

En el equipo probado se leyeron las siete posiciones del B601-DM y un JPEG de muñeca de 1280 × 720 por MCP. El adaptador carece de comandos de movimiento, homing, calibración o teleoperación. El seguidor estaba configurado en modo POS_VEL, con protección de corriente al 80 % y `TIMEOUT` igual a cero en la pinza. El valor de velocidad de POS_VEL no impone un límite bajo de par. Hace falta un modo y un watchdog verificados antes de habilitar movimiento con este montaje.

Ejecuta `uv run --locked pytest -q tests/test_seeed_rebot.py tests/test_discovery_macos.py` para ensayar el recorrido discovery → registro → lectura MCP con un brazo simulado y el decodificador UART sin hardware.

## Monitor de puente XCAN-USB

El monitor independiente publica la presencia del puente USB‑CAN `XCAN-USB` (`0c72:000c`) en macOS y ofrece telemetría Damiao por MCP.

```sh
uv run --locked python -m adapters.seeed_arm --probe
```

El estado es `connected`, `disconnected` o `ambiguous`. Si hay varios puentes iguales, usa `ioreg -p IOUSB -w0` para identificar el puerto conectado y pasa su dirección hex con `--usb-location`. La presencia del puente confirma el enlace USB con el Mac.

## Registro en PhysicalOS

Provisiona un ID con token propio, `simulated: false`, `virtual: false` y la capacidad `robot.arm.bridge_status.v1`. Arranca el adaptador con `PHYSICAL_OS_DEVICE_ID`, `PHYSICAL_OS_DEVICE_TOKEN` y `PHYSICAL_OS_DEVICE_URL` en su entorno privado.

```sh
uv run --locked python -m adapters.seeed_arm
```

`physical_list` muestra el estado del puente en `capabilities[].properties.bridge_status`. La operación `robot.arm.bridge_status.v1` acepta `{}` y lee el estado actual.

## Telemetría CAN

Añade `robot.arm.telemetry.v1` a las capacidades provisionadas. Con un controlador PCBUSB compatible instalado, selecciona el canal que corresponde al puente del brazo. El siguiente ejemplo usa el primer canal USB de PCAN.

```sh
uv run --locked --with 'python-can==4.6.1' python -m adapters.seeed_arm --pcan-channel PCAN_USBBUS1
```

El lector configura y verifica el modo escucha de PCBUSB. La operación `robot.arm.telemetry.v1` acepta `{}` y recoge hasta 600 ms de tramas CAN estándar de los motores 1–7. Devuelve las muestras recibidas y los IDs de los motores ausentes en `missing_joints`. La posición, velocidad y par se expresan como valores codificados de la trama. Las temperaturas se expresan en °C. [B601-DM de Seeed Studio](https://wiki.seeedstudio.com/rebot_b601_dm_getting_started/) · [Tramas Damiao](https://damiao.enactic.ai/en/products/hardware/dm-j4340p-2ec-v1.0/#feedback-frame) · [Controlador PCBUSB](https://mac-can.github.io/drivers/libPCBUSB.html)

Para ensayar ambas consultas, provisiona otro ID con `simulated: true`, autoriza ambas capacidades y pasa `--simulate`. El servidor etiqueta su telemetría como simulada.

## Lectura activa con MotorBridge

En un Mac Apple Silicon con PCBUSB instalado, añade `robot.arm.telemetry.v2` a las capacidades provisionadas. Sustituye la ubicación USB del ejemplo por la de tu puente y selecciona su canal PCBUSB.

```sh
uv sync --locked --extra seeed-arm
DYLD_LIBRARY_PATH="$HOME/lib" uv run --locked --extra seeed-arm \
  python -m adapters.seeed_arm --usb-location 01130000 --motorbridge-channel PCAN_USBBUS1
```

`robot.arm.telemetry.v2` acepta `{}` y solicita una muestra a cada motor con MotorBridge. Devuelve `missing_joints` y expresa posición en radianes, velocidad en radianes por segundo, par en N·m y temperatura en °C. Invócala con `physical_execute` (`capability.invoke`) y recoge el resultado con `physical_status`. [Contrato MCP](../../README.md#92-physical_execute) · [MotorBridge 0.6.1](https://github.com/motorbridge/motorbridge/tree/v0.6.1) · [PCBUSB en macOS](https://github.com/motorbridge/motorbridge/blob/v0.6.1/README.md#macos-pcan-runtime-pcbusb)
