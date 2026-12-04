# Seeed Studio reBot B601-DM

El adaptador publica la presencia del puente USB‑CAN `XCAN-USB` (`0c72:000c`) en macOS y puede consultar la telemetría Damiao en modo escucha.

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
