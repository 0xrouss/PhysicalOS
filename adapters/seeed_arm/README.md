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

En el equipo probado se leyeron las siete posiciones del B601-DM y un JPEG de muñeca de 1280 × 720 por MCP. El líder quedó registrado sin alimentación y sin telemetría disponible.

## Movimiento supervisado del seguidor

### Guardar una referencia de reposo local

Con discovery en solo lectura y los siete motores deshabilitados, deja el brazo estable en la pose que quieras conservar. Este comando comprueba la identidad emparejada, lee dos veces los siete encoders y guarda tanto las posiciones de motor usadas para las consignas como las posiciones medidas en los ejes de salida. El archivo queda en el estado local de discovery. La captura no cambia el cero de ningún motor.

```sh
REBOT_READ_APPROVED=1 uv run --locked --extra seeed-arm python -m adapters.seeed_arm.pose \
  rebot-follower --output discovery/.state/rebot-follower-home.json
```

Para un arranque con movimiento autorizado, fija `REBOT_HOME_FILE` a ese archivo en vez de `REBOT_BASE_REFERENCE_RAD`. El adaptador comprueba el ID y la ubicación USB y usa la referencia del primer eje en `arm.home.v1`. Los otros seis valores quedan disponibles para comprobar futuras trayectorias del montaje.

Con apoyo pasivo confirmado para una pérdida de par, `REBOT_PASSIVE_SUPPORT_APPROVED=1` habilita el selector `joint_id` de 1 a 6 en `arm.move_joints.v1` y `arm.home.v1`. Por ejemplo, `{"joint_id": 6, "delta_rad": 0.10}` solicita un paso y `{"joint_id": 6}` solicita su regreso. Sólo se habilita el eje seleccionado. El adaptador vigila los otros cinco ejes, aplica los límites de Seeed y detiene la operación si un eje inactivo cambia más de 0,025 rad. En los ejes 2–6 utiliza FORCE_POS en RAM con un límite de corriente del 10 %, una consigna de velocidad de 0,10 rad/s y un límite de feedback de 0,22 rad/s. La confirmación del apoyo pasivo es necesaria porque al deshabilitar un motor el software deja de sostenerlo.

La prueba del montaje movió el eje 6 de −0,38334 a −0,20647 rad en el encoder de salida. El regreso completo se detuvo por exceso de velocidad y dejó el eje alrededor de −0,27901 rad. La prueba del codo (eje 3) se detuvo cuando la flexión de muñeca (eje 4) se desplazó junto con él. En una prueba independiente, la pinza se detuvo por velocidad y después se midió un cambio de 2,56536 a 2,58792 rad en su encoder de salida. Se confirmó la deshabilitación de los siete motores y la restauración del watchdog de pinza. Este montaje aún necesita una trayectoria de retorno que mantenga controlados los ejes acoplados y referencias de apertura y cierre verificadas a la vista. Hasta entonces el `pick` queda pendiente.

Para el perfil coordinado, añade `REBOT_FACTORY_LOADED_AXES_APPROVED=1` junto con la referencia local y la confirmación de apoyo pasivo. El adaptador mantiene los seis ejes de brazo en POS_VEL y exige watchdog de 50–100 ms en cada eje habilitado. Mantiene el objetivo inicial de los ejes sin movimiento y aborta ante deriva superior a 0,045 rad, un estado inesperado o pérdida de feedback. En la pinza aplica FORCE_POS al 10 % y admite pasos observados de hasta 0,075 rad, con el watchdog temporal si está autorizado. Este perfil comprueba la deshabilitación de todos los ejes que sostuvo antes de restaurar el modo y watchdog de la pinza.

La prueba coordinada de pinza registró 2,58925 → 2,63801 rad en el encoder directo con los seis ejes del brazo sostenidos. El ensayo anterior de levantamiento en POS_VEL, con sostén en hombro y flexión de muñeca, registró en el codo −0,01841 → −0,29128 rad. El regreso se detuvo cerca de −0,11560 rad al cambiar la flexión de muñeca. La última imagen de la pinza mostró un cable en el recorrido y ya no mostró el objeto. Falta verificar la colocación y escala del objeto, la trayectoria y la apertura/cierre antes de publicar una secuencia de agarre.

### Altura nominal sobre la mesa

`geometry` combina una captura local de los encoders con el URDF y las mallas de colisión originales del B601-DM. Usa el plano `z=0` de la base como mesa. Calcula la altura de `end_link` y los puntos más bajos de las dos mordazas a lo largo de todo su recorrido nominal. Ejecuta el diagnóstico con la configuración del montaje que quieras comprobar. [URDF y mallas de Seeed](https://github.com/Seeed-Projects/reBot-DevArm/tree/b62b027d649823bf9b1d5f137455d530d9ba8508/Rebot_Arm_description/DM)

```sh
uv run --locked python -m adapters.seeed_arm.geometry \
  --urdf /ruta/reBot-DevArm/Rebot_Arm_description/DM/urdf/ReBot_Arm_DM.urdf \
  --pose discovery/.state/rebot-follower-pick-geometry.json
```

En la pose de prueba, el modelo estimó `end_link` a 92–95 mm y la mordaza más baja a 62–65 mm de la mesa, según el encoder elegido, con las mordazas en su apertura nominal máxima. En el mismo extremo de apertura, ambas mordazas diferían más de 50 mm en altura. Con `--roll-offset-deg 30` se puede diagnosticar una orientación hipotética sin mover el robot. Con el encoder del motor, ese giro redujo el componente vertical del eje de cierre de −0,534 a −0,121 y elevó la altura mínima nominal a 86 mm. El cálculo supone que los radianes de cada encoder corresponden directamente al eje del URDF. La comprobación de un descenso requiere verificar esa correspondencia y medir la transformación de la cámara respecto a la pinza. La referencia aparente en píxeles no basta para fijar un punto de contacto ni un recorrido sin colisión.

En el perfil POS_VEL coordinado se puede reducir la velocidad de consigna con `REBOT_FACTORY_LOADED_SPEED_RAD_S`. Admite 0,08–0,22 rad/s y conserva el límite de velocidad de feedback. A 0,08 rad/s, la nivelación completó dos pasos de muñeca registrados en el encoder directo: −0,47856 → −0,38419 rad y −0,38703 → −0,16831 rad. El modelo posterior estimó una altura mínima de 89 mm. El primer paso de descenso la redujo a 84 mm y reportó pérdida de posición tras la deshabilitación. Un agarre continuo necesita sostener los ejes hasta que el objeto haya vuelto a apoyarse y verificar previamente los límites mecánicos reales de la pinza.

En el montaje de la demo, el eje de la pinza registró 2,532 rad en el motor y 2,566 rad en su encoder de salida. La diferencia entre ambas lecturas es de unos 2° y ambas son positivas. La conversión a grados no explica el signo opuesto al rango de Seeed. La configuración de LeRobot multiplica la consigna de apertura por −6 y presupone el cero del motor en su propia referencia de cierre. Estas lecturas no bastan para identificar los extremos mecánicos ni para confirmar un desfase de calibración. Verifica a la vista el sentido y las posiciones reales antes de configurar apertura y cierre. [Configuración y comprobación del cero de Seeed](https://github.com/Seeed-Projects/lerobot-robot-seeed-b601/blob/main/lerobot_robot_seeed_b601/seeed_b601_follower.py)

El perfil de demostración puede mover la base alrededor de una referencia local verificada. `arm.move_joints.v1` aplica un desplazamiento de hasta 0,02 rad a la base con `{"delta_rad": 0.017}`. `arm.home.v1` con `{}` vuelve a esa misma referencia si queda a un paso. `arm.gripper.v1` admite el mismo desplazamiento en el motor de la pinza si tiene una referencia propia y un watchdog verificado. El homing de este perfil mueve sólo la base y usa la referencia existente del motor.

Autoriza en la credencial del seguidor las capacidades de movimiento del manifiesto y reinicia el servidor si cambian. Tras la aprobación explícita del operador con la zona despejada y el corte de 24 V al alcance, inicia discovery con `REBOT_READ_APPROVED=1`, `REBOT_MOTION_APPROVED=1` y las referencias verificadas. `REBOT_BASE_REFERENCE_RAD` habilita la base y `REBOT_GRIPPER_REFERENCE_RAD` habilita la pinza. Puedes configurar una sola referencia para armar únicamente ese motor.

El adaptador exige un watchdog CAN de 50–100 ms en el motor que va a mover. Con autorización específica, `REBOT_GRIPPER_WATCHDOG_APPROVED=1` permite preparar la pinza si su watchdog está a cero. El adaptador escribe y verifica 100 ms en RAM antes del `enable` y restaura el valor anterior tras confirmar la deshabilitación. Si pierde el enlace antes de confirmar la deshabilitación, conserva el watchdog activo para que el motor pueda detenerse. El movimiento está limitado a 0,10 rad/s, una consigna de corriente del 3 % y una envolvente de ±0,05 rad alrededor de la referencia. El modo FORCE_POS y el watchdog temporal se aplican en RAM. Un error bloquea el movimiento hasta reiniciar el adaptador y revisar el montaje. [Parámetros Damiao según Seeed](https://wiki.seeedstudio.com/damiao_series/)

En el ensayo físico se pidieron 0,017 rad. El feedback de la base cambió 0,00725 rad antes de que venciera el plazo del adaptador. El regreso posterior por `arm.home.v1` cambió la lectura de 0,17872 a 0,17643 rad y dejó un error de 0,00496 rad respecto a la referencia, superior a la tolerancia de 0,003 rad. El feedback de la pinza cambió de 2,52327 a 2,53128 rad tras el paso. Esas lecturas vienen del feedback del motor. El encoder directo del eje de salida se consultó después del ensayo y falta su lectura inicial para cuantificar el giro mecánico. Al terminar ambos motores quedaron deshabilitados, en POS_VEL, con el watchdog de base a 100 ms y el de pinza restaurado a cero. La calibración, el homing de todo el brazo y la teleoperación quedan fuera de este perfil.

### Preparar un giro visible de la base

Las dos operaciones de base terminaron a los 0,55 s por el plazo de la aplicación. El feedback siguió llegando durante el ensayo. En reposo, el puente XCAN-USB seguía enumerado y los siete motores respondieron deshabilitados, con código de estado `0`, tensión de bus de 23,95–24,33 V, temperaturas MOS de 29–32 °C y de rotor de 27–30 °C. A 0,10 rad/s, recorrer 0,017 rad requeriría como mínimo 0,17 s sin considerar el arranque, el frenado o el asentamiento. La consigna de corriente al 3 % equivale a unos 0,62 A de `Imax≈20,52 A`. Esa consigna, la fricción y el ajuste del lazo pueden alargar el movimiento. Las lecturas de ajuste incluyen `KP_APR=54` y `KI_APR=0`. Hace falta un registro de velocidad y esfuerzo durante el paso para distinguir saturación de corriente de un asentamiento lento.

El perfil de pasos cortos sigue disponible. Para un giro visible de la base, verifica con el operador el barrido de cables y objetos y añade `REBOT_FACTORY_BASE_DEMO_APPROVED=1` al entorno de discovery. Este perfil mantiene POS_VEL y la protección de corriente de fábrica de la articulación, exige el watchdog del firmware y limita la velocidad a 0,22 rad/s. Admite pasos de hasta 30,1° y queda limitado a esa distancia de la referencia local y al rango de ±145° de Seeed. Se detiene cuando falta feedback o progreso, se supera la velocidad o vence el plazo. Las operaciones completadas registran las lecturas anterior y posterior del encoder directo de salida. [Configuración del seguidor de Seeed](https://github.com/Seeed-Projects/lerobot-robot-seeed-b601/blob/main/lerobot_robot_seeed_b601/config_seeed_b601_dm_follower.py)

En el ensayo con ese perfil, el primer retorno corto cambió el encoder de salida de 0,15869 a 0,15794 rad. El giro visible cambió la lectura de 0,15794 a 0,68837 rad (30,4°); el firmware quedó deshabilitado al vencer el plazo de la aplicación antes de alcanzar la tolerancia original. El tramo de vuelta registró 0,68887 → 0,17248 rad (−29,6°), dentro de la tolerancia de demostración de 0,012 rad en el feedback del motor para recorridos largos. El perfil no mueve las articulaciones que soportan la carga. La pinza del montaje reportó una posición motor de +145° fuera del rango motor de −270° a 0° publicado por Seeed. Se requiere comprobar su referencia y sentido antes de usar el recorrido de apertura o cierre completo.

Ejecuta `uv run --locked pytest -q tests/test_seeed_rebot.py tests/test_discovery_macos.py` para ensayar el recorrido discovery → registro → lectura MCP con un brazo simulado y el decodificador UART sin hardware.

## Perfil continuo con el SDK de Seeed

Instala [reBotArm_control_py](https://github.com/Seeed-Projects/reBotArm_control_py/tree/131dcf2c252802be54903e3f14c3222e16ce4125) en un entorno Python 3.11 independiente con Pinocchio 4.1.0 y MotorBridge 0.6.1. Configura `REBOT_SDK_ROOT` con la ruta del checkout fijado, `REBOT_SDK_PYTHON` con la ruta al `python` de ese entorno y `REBOT_SDK_PROFILE` con la ruta a un JSON local. Usa el home emparejado y el apoyo pasivo descritos arriba. Añade al permiso de la identidad del seguidor las capacidades que se vayan a registrar y consulta sus esquemas en `physical_list` al arrancar el perfil.

| Capacidad en el perfil SDK | Argumentos |
| --- | --- |
| `arm.move_joints.v1` | `joints_rad`, las seis consignas absolutas en el orden de los ejes |
| `arm.move_pose.v1` | `position_m` y `rpy_rad` de `end_link` respecto a la base |
| `arm.home.v1` | `{}`, usa la referencia completa guardada |
| `arm.gripper.v1` | `action` con `open`, `close` o `percent`; para `percent`, añade `percent` de 0 a 100 |
| `arm.pick.v1` | `target_id` y `position_m`, coincidentes con el objetivo local verificado |

El JSON local contiene `speed_rad_s` entre 0,05 y 0,22 y `arm_effort_nm` con seis máximos de par observados. Para publicar la pinza, añade `gripper` con `open_rad`, `close_rad` y `contact_nm`, medidos y comprobados en el montaje. Para publicar el agarre, añade también `pick` con `target_id`, `position_m`, `rpy_rad` y `table_z_m`. `position_only: true` permite resolver el agarre sin imponer orientación y `return_to_start: true` selecciona la postura inicial medida como retorno. Verifica esa postura como pose apoyada antes de usar la opción. Las posiciones están en el marco de la base del URDF DM. El presupuesto de `PHYSICAL_OS_CAPTURE_TIMEOUT_MS` debe cubrir el plan completo, incluida la pinza y el asentamiento, antes de habilitar los motores.

El SDK calcula la cinemática y la trayectoria cartesiana de `move_pose`. El agarre usa la IK del SDK y tramos interpolados en espacio articular. Se valida la altura de las mordazas de cada muestra con la malla DM y el plano local. En una sola operación, los seis ejes permanecen en POS_VEL durante la aproximación, el descenso, el cierre, la elevación de 5 cm, la devolución, la apertura y el retorno. La pinza usa FORCE_POS al 10 % y el adaptador devuelve un error si cierra hasta su extremo sin confirmar contacto. Tras confirmar que los motores están deshabilitados, restaura los registros temporales de la pinza. Ante fallo de seguimiento o pérdida de feedback, se deshabilitan los ejes sobre el apoyo pasivo. El perfil POS_VEL usa el control de fábrica. La compensación de gravedad del SDK requiere MIT.

En el montaje físico se obtuvieron siete lecturas y un JPEG nuevo por MCP. Con la postura medida, la planificación articular sin motores habilitados encontró una aproximación al punto de prueba con `end_link` en `[0.20972, 0.03254, 0.020]` m. La prueba de sentido con el SDK cerró las mordazas al pasar de 2,606 a 3,093 rad, con los seis ejes del brazo sostenidos. La búsqueda de extremos mostró que una mordaza se abrió mientras la otra se acercaba al centro al llegar a 6,773 rad. La asimetría persistió al volver a 4,187 rad. Quedó pendiente revisar el accionamiento de ambas mordazas, medir los extremos válidos y ensayar la secuencia completa sobre la pieza. `uv run --locked pytest -q tests/test_rebot_sdk_motion.py` verifica la ejecución continua y el paro con motores simulados.

## Acciones para OpenClaw y otros clientes MCP

El seguidor anuncia sus capacidades por dispositivo en `physical_list`. Consulta `health`, `input_schema`, `output_schema` y `properties.description`. Crea una misión mediante `physical_execute` con `action: mission.create`, `template_id: document_three_views`, `fixture_id: three_faces_v1`, `goal_text`, `mode` y una clave de idempotencia. Invoca cada capacidad con `action: capability.invoke`, `mission_id`, `device_id`, `connection_epoch`, `capability`, `arguments` y una clave nueva. Usa `physical_status` con el ID de operación hasta el estado terminal. Para la UI, los eventos `operation.*` incluyen el ID que permite leer ese resultado. Los movimientos devuelven `joints_rad`, `gripper_rad` y las etapas ejecutadas. El sobre del resultado incluye `simulated`.

| Frase | Capacidad | Argumentos |
| --- | --- | --- |
| «Lee los siete encoders» | `arm.state.v1` | `{}` |
| «¿Dónde está la pinza?» | `arm.tool_state.v1` | `{}`. Devuelve `position_m` y `rpy_rad` de `end_link`, `joints_rad`, `gripper_rad` y `gripper_percent` si hay extremos configurados. |
| «Abre la pinza», «ciérrala», «ábrela al 35 %» | `arm.gripper.v1` | `{"action":"open"}`, `{"action":"close"}` o `{"action":"percent","percent":35}`. 0 es cierre y 100 es apertura. |
| «Gira el motor 3 cinco grados» | `arm.move_joint.v1` | `{"joint":3,"delta_deg":5}`. Ejes 1–6, paso firmado de hasta 15°. |
| «Gira la muñeca cinco grados» | `arm.wrist_rotate.v1` | `{"delta_deg":5}`. Aplica el giro al eje 6. |
| «Mueve el brazo a la izquierda dos centímetros», «sube el brazo un centímetro» | `arm.nudge.v1` | `{"direction":"left","cm":2}` o `{"direction":"up","cm":1}`. `forward/back` siguen ±X, `left/right` ±Y y `up/down` ±Z respecto a la base. Paso de hasta 5 cm. |
| «Ve a reposo», «mira hacia abajo», «apunta a la izquierda» | `arm.pose.v1` | `{"name":"rest"}`, `{"name":"look_down"}` o `{"name":"point_left"}`. El simulador también ofrece `home`, `wave` (pose estática) y `point_right`. El esquema del brazo físico enumera las poses enseñadas. |
| «Lleva la pinza al punto 0,28, −0,03, 0,50 m» | `arm.move_to.v1` | `{"x":0.28,"y":-0.03,"z":0.50}`. Coordenadas absolutas en metros respecto a la base. La orientación puede cambiar. |
| «Ve a inicio» | `arm.home.v1` | `{}` |
| «Lleva los ejes a estos ángulos absolutos» | `arm.move_joints.v1` | `joints_rad` en orden del eje 1 al 6. |
| «Lleva la pinza a este punto con esta orientación» | `arm.move_pose.v1` | `position_m` y `rpy_rad`, cada uno con tres componentes. |
| «Recoge y devuelve la pieza de la prueba» | `arm.pick.v1` | `target_id` y `position_m` publicados en `properties.target`. Eleva la pieza 5 cm, vuelve al objetivo y la suelta. |
| «Saluda», «señala la cámara», «coge la pieza», «déjala en la caja» | `arm.gesture.v1` | `{"name":"wave"}`, `{"name":"point_camera"}`, `{"name":"pick_front"}` o `{"name":"place_box"}`. Ver [gestos con nombre](#gestos-con-nombre). |
| «Detén el brazo» | `arm.stop.v1` | `{}`. Cancela una entrega pendiente o solicita interrumpir la activa aunque el brazo figure ocupado. `interrupt_requested` indica que se solicitó la interrupción activa. Comprueba también el estado terminal de esa operación. En hardware este paro inhibe los movimientos hasta reiniciar el adaptador. |

### Simulación

Con las rutas `REBOT_SDK_ROOT` y `REBOT_SDK_PYTHON` del SDK DM configuradas, este comando levanta PhysicalOS en loopback, registra el seguidor cinemático y ejecuta todas las frases de la checklist con el SDK MCP sobre HTTP. Usa almacenamiento temporal y cierra el servidor al acabar.

```sh
uv run --locked python -m adapters.seeed_arm.rehearsal --simulate
```

El siguiente ejemplo prepara el entorno desde cero con rutas locales fuera del checkout de PhysicalOS.

```sh
export REBOT_SDK_ROOT=/ruta/local/reBotArm_control_py
git clone https://github.com/Seeed-Projects/reBotArm_control_py "$REBOT_SDK_ROOT"
git -C "$REBOT_SDK_ROOT" checkout 131dcf2c252802be54903e3f14c3222e16ce4125
uv venv --no-project --python 3.11 /ruta/local/rebot-sdk-venv
export REBOT_SDK_PYTHON=/ruta/local/rebot-sdk-venv/bin/python
uv pip install --python "$REBOT_SDK_PYTHON" 'pin==4.1.0' 'motorbridge==0.6.1' 'meshcat==0.3.2' PyYAML
```

Para dejar el brazo disponible a OpenClaw o a la UI, ejecuta `uv run --locked physical-os init`, añade al archivo de credenciales una identidad `sim-rebot` con token propio, `simulated: true`, `virtual: false` y las 17 capacidades de la tabla y de la sección de gestos. Desde la raíz del repo, con las mismas rutas del SDK exportadas, inicia el servidor y el adaptador en procesos separados.

```sh
uv run --locked physical-os serve --profile simulation
```

```sh
# Exporta PHYSICAL_OS_DEVICE_TOKEN con el token de sim-rebot.
PHYSICAL_OS_DEVICE_ID=sim-rebot PHYSICAL_OS_DEVICE_LABEL="reBot simulado" \
  PHYSICAL_OS_DEVICE_URL=http://127.0.0.1:8000 \
  uv run --locked python -m adapters.seeed_arm.discovered follower --simulate-dm
```

Configura OpenClaw con `http://127.0.0.1:8000/mcp` y el token MCP, distinto del token del seguidor. El simulador usa Pinocchio, el URDF DM y las mallas oficiales para calcular las poses y comprobar el plano. Reproduce el agarre como secuencia cinemática sin un modelo de contacto. Los resultados llevan `simulated: true` y la misión debe usar el modo del brazo registrado. [Configuración MCP de OpenClaw](../../README.md#163-configuración-openclaw) · [Investigación y límites](RESEARCH.md)

Para la consola en vivo no hace falta configurar la identidad a mano: `uv run python -m adapters.seeed_arm.sdk_setup` instala el SDK fijado en `~/.cache/physical-os` y `uv run physical-os demo` lanza este mismo seguidor como `rebot-arm-01` junto al resto del simulador. Con un actuador cinemático, el heartbeat incluye `properties.joints` en `arm.state.v1` (siete `{joint_id, position_rad}`, con la pinza como eje 7) y se envía cada 0,1 s mientras se mueve.

Añade `--meshcat` al adaptador `--simulate-dm` y abre la URL local que imprime. La vista 3D sigue las seis articulaciones y las dos mordazas mientras llegan órdenes por MCP.

### Checklist física supervisada

1. Con el brazo disponible, revisa alimentación, apoyo pasivo para la deshabilitación y el barrido de cables y eslabones. Confirma las lecturas de cada eje, el sentido y la referencia del URDF con la postura real. Mantén un corte de alimentación accesible.
2. Configura el perfil SDK y el home emparejado descritos arriba. Añade al JSON local `control.joint_limits_rad` con seis pares medidos, mín/máx, `control.table_z_m` con el plano respecto de la base y `control.poses_rad` con seis radianes por cada postura enseñada. El adaptador toma `home` del archivo emparejado y las demás posturas del perfil. La pinza y el agarre se publican solo al configurar sus extremos y el objetivo revisados. En este montaje quedan pendientes la reparación de la desalineación y la comprobación de extremos.
3. Añade a la identidad física del seguidor las capacidades del perfil configurado y arranca el servidor y discovery según las secciones anteriores. Ejecuta la checklist desde la raíz del repo. Lee cada acción y aprueba solo las que correspondan al espacio y soporte verificados. La checklist empieza con lecturas, usa pasos articulares de 1° y desplazamientos de 1 cm, y termina con home, el agarre si está disponible, y el paro. El paro de software está sujeto al enlace y al watchdog.

```sh
uv run --locked python -m adapters.seeed_arm.rehearsal --physical rebot-follower
```

El ensayo automatizado con el URDF se activa con `REBOT_SDK_ROOT` y `REBOT_SDK_PYTHON` al ejecutar `uv run --locked pytest -q tests/test_rebot_sdk_motion.py`.

## Gestos con nombre

La biblioteca de [`gestures/`](gestures/) guarda cada gesto en un JSON declarativo: descripción para el LLM, frases de voz y keyframes articulares con tiempo. Todos empiezan y terminan en el reposo plegado y apoyado (`home`), así el brazo queda aparcado cuando los ejes se deshabilitan al final de la operación. `library.json` fija el reposo medido en el montaje, la postura de trabajo, el plano de la mesa y la dirección por defecto de la PineaCam. `targets.json` guarda los objetivos de la pieza, la caja y la vista de la mesa.

La reproducción interpola cada eje con segmentos quínticos por los keyframes, con velocidad y aceleración continuas. Un tramo de entrada lleva el brazo desde la postura medida hasta el primer keyframe. Si algún eje supera la referencia de fábrica de unos 150°/s (2,6 rad/s) por `speed_scale`, solo se alarga ese tramo. En el brazo real, los seis ejes quedan habilitados en POS_VEL durante todo el gesto. Cada tick de 20 ms envía la consigna de los seis, con un `vlim` por eje derivado de la velocidad planificada, y comprueba seguimiento, velocidad y par. La pinza entra en FORCE_POS al 10 % solo en los gestos que la usan y solo si el perfil SDK tiene `gripper`. Sin ese bloque, el gesto se ejecuta sin pinza y el resultado devuelve `gripper_used: false`.

| Gesto | Qué hace | Frases | Duración a 1.0 en simulación |
| --- | --- | --- | ---: |
| `home` | Vuelve al reposo plegado | «reposo», «vuelve a casa» | 0,3 s + entrada |
| `wave` | Levanta la pinza y saluda dos veces | «saluda», «di hola» | 4,1 s |
| `nod` | Mira al frente y asiente dos veces | «asiente», «di que sí» | 3,5 s |
| `shake` | Mira al frente y niega | «niega», «di que no» | 4,0 s |
| `point_camera` | Gira la base hacia la PineaCam y la señala; `azimuth_deg` opcional, + izquierda | «señala la cámara» | 3,6 s |
| `look_down` | Inclina la cámara de muñeca 60° hacia la mesa; `hold_s` alarga la pausa para la foto | «mira la mesa» | 3,6 s |
| `stretch` | Se estira hacia arriba y gira la muñeca | «estírate» | 4,9 s |
| `pick_front` | Abre, aproxima 6 cm por encima, baja, cierra, sube y aparca con la pieza | «coge la pieza» | 4,2 s |
| `place_box` | Lleva la pieza sobre la caja, baja, suelta y aparca | «déjala en la caja» | 4,3 s |
| `pick_and_place` | Las dos anteriores en un solo movimiento | «coge la pieza y déjala en la caja» | 6,9 s |

`pick_front`, `place_box`, `pick_and_place` y `look_down` se generan con la IK del SDK sobre el URDF DM oficial. El resto son keyframes escritos a mano. `python -m adapters.seeed_arm.gesture_model check` muestrea cada gesto a 20 ms y comprueba el rango articular común de Seeed y del URDF, la autocolisión con las mallas de colisión del URDF y la distancia mínima de 10 mm entre la geometría y la mesa (`z=0` de la base). Ignora solo los pares de eslabones que se tocan en la postura cero. `point_camera` se comprueba además en −120°, −45°, 0°, 45° y 120°. El informe de cada gesto queda en su campo `check`. La mesa es el único obstáculo modelado; la caja, los cables y la PineaCam no lo están.

```sh
cd "$REBOT_SDK_ROOT" && PYTHONPATH=/ruta/PhysicalOS "$REBOT_SDK_PYTHON" -m adapters.seeed_arm.gesture_model check
uv run python -m adapters.seeed_arm.gestures            # duración y velocidad pico de cada gesto
```

| Capacidad | Argumentos |
| --- | --- |
| `arm.gesture.v1` | `name` del enum de la biblioteca; `speed_scale` 0,1–1,0 (1,0 por defecto); `azimuth_deg` solo para `point_camera`; `hold_s` para `point_camera` y `look_down` |
| `arm.record.v1` | `name`, `duration_s` 1–15 y `description` opcional. Con los motores deshabilitados, lee los encoders a 50 Hz mientras se guía el brazo a mano y guarda `gestures/recorded/<name>.json` |
| `arm.replay.v1` | `name` de un gesto grabado y `speed_scale` |
| `arm.gesture_calibrate.v1` | `target` `pick`, `box` o `camera`. `mode: "here"` guarda la postura actual; `mode: "offset"` desplaza el objetivo con `dx_cm`, `dy_cm` y `dz_cm`; `mode: "reset"` vuelve a la posición XYZ guardada. Para `camera` se pasa `azimuth_deg` |

El enum de `arm.gesture.v1` y la descripción de cada gesto salen de la biblioteca, así que aparecen solos en `physical_list`, en la consola y en las opciones de voz. `properties.gestures` publica título, descripción, frases y duración. `properties.recorded` lista las grabaciones. La consola muestra un botón por gesto con su título y, en *Teach*, la grabación, la reproducción de lo grabado y la calibración. Una grabación se valida al reproducirla desde el reposo y se descarta si sale del rango o baja de la mesa. La grabación lee el brazo sin par; hay que sostenerlo durante toda la ventana.

Mediciones en simulación por MCP real (`rehearsal --simulate --gestures`, servidor en loopback, sondeo de 100 ms):

| Gesto | Orden MCP → primer movimiento visto en telemetría | Inicio en el adaptador | Duración |
| --- | ---: | ---: | ---: |
| wave | 432 ms | 199 ms | 4,12 s |
| nod | 399 ms | 187 ms | 3,52 s |
| shake | 416 ms | 198 ms | 4,04 s |
| point_camera | 440 ms | 201 ms | 3,60 s |
| look_down | 422 ms | 187 ms | 3,60 s |
| stretch | 403 ms | 195 ms | 4,86 s |
| pick_front | 444 ms | 209 ms | 4,24 s |
| place_box | 410 ms | 190 ms | 4,34 s |
| pick_and_place | 445 ms | 226 ms | 6,92 s |

El inicio en el adaptador incluye lanzar el worker del SDK, cargar el URDF, planificar y comprobar el gesto. En el brazo real se añaden la conexión CAN y la lectura de registros. Con voz, OpenClaw y MiniCPM5 de ModelBest eligieron el gesto correcto para «Saluda», «Señala la cámara», «Coge la pieza» y «Déjala en la caja». El modelo tardó 3,4–7,2 s hasta la llamada a la herramienta y la primera voz («Vale, un momento») sonó a los 0,65–0,94 s.

### Calibración en el venue

`pick_front` y `place_box` dependen de dónde estén la marca y la caja. Hay tres formas de ajustarlos; cada una regenera los cuatro gestos dependientes con IK y la comprobación del URDF en 1–2 s:

1. **Llevar la pinza a mano.** Con el brazo en reposo y los motores deshabilitados, lleva las mordazas abiertas alrededor de la marca, a la altura de agarre, y sostenlo. Pulsa «Pick mark = here» en la consola o invoca `arm.gesture_calibrate.v1` con `{"target":"pick","mode":"here"}`. Esa postura exacta pasa a ser el agarre. La aproximación queda 6 cm por encima con la misma orientación. Repite sobre la caja con «Box = here» o `{"target":"box","mode":"here"}`, a la altura de soltar.
2. **Ajustar en centímetros.** `{"target":"pick","mode":"offset","dx_cm":1.5,"dy_cm":-1,"dz_cm":0}` en el marco de la base: +X hacia delante, +Y a la izquierda, +Z arriba. La consola lo ofrece en «Adjust target…».
3. **Editar `targets.json`** y regenerar: `cd "$REBOT_SDK_ROOT" && PYTHONPATH=/ruta/PhysicalOS "$REBOT_SDK_PYTHON" -m adapters.seeed_arm.gesture_model generate`.

La dirección de la PineaCam se fija con `{"target":"camera","azimuth_deg":40}`: grados desde el frente del brazo, positivos a la izquierda. Los valores por defecto son la pieza en `[0.30, 0, 0.02]` m, la caja en `[0.12, 0.28, 0.10]` m (izquierda, punto de suelta) y la cámara a 45°. `REBOT_GESTURES_DIR` permite usar otra copia de la biblioteca.

### Checklist física de gestos (10 minutos)

Requisitos: el perfil SDK con `control` (envolvente, mesa y poses), el home emparejado, el apoyo pasivo y la credencial del seguidor con `arm.gesture.v1`, `arm.replay.v1`, `arm.record.v1` y `arm.gesture_calibrate.v1` además de las capacidades del perfil. El perfil admite `"gestures": {"max_speed_rad_s": 2.6}` para bajar el techo de velocidad. Para gestos rápidos, `arm_effort_nm` debe tener margen sobre el par real; el valor por defecto de Seeed es 27/27/27/7/7/7 N·m.

1. (1 min) Zona despejada, corte de 24 V al alcance, brazo en el reposo plegado y apoyado. Arranca servidor y discovery con el perfil continuo. En la consola, «Read joints» y «Where is the tool?» deben coincidir con la postura real.
2. (2 min) Calibra la pieza y la caja con «Pick mark = here» y «Box = here», o ajusta en cm. Si la PineaCam no está a 45° a la izquierda, fija `camera`.
3. (4 min) Ejecuta cada gesto a 0,3× y confirma uno a uno. Empieza por `home`, `nod`, `shake`, `wave`, `point_camera`, `look_down` y `stretch`, y deja para el final `pick_front` con la pieza, `place_box` y `pick_and_place`:

   ```sh
   uv run --locked python -m adapters.seeed_arm.rehearsal --physical rebot-follower --gestures --speed-scale 0.3
   ```

   El script pide `ejecutar` antes de cada gesto e imprime inicio y duración. Detén con STOP o el corte si un eslabón se acerca a un cable, a la caja o a la cámara.
4. (2 min) Repite a 1.0. Con `--only wave point_camera pick_front place_box` se ejecutan solo los gestos de la demo.
5. (1 min) Prueba por voz «saluda», «señala la cámara», «coge la pieza» y «déjala en la caja».

Si la pinza sigue desalineada, quita `gripper` del perfil. Los gestos de agarre harán el recorrido sin accionar las mordazas. Si la pieza cae al aparcar tras `pick_front`, usa `pick_and_place`, que no aparca entre coger y soltar. Si un gesto se detiene por seguimiento o par, el adaptador deshabilita todos los ejes; el brazo cae sobre el apoyo pasivo. Revisa la postura y vuelve a 0,3× antes de reintentar.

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
