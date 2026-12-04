# Seeed reBot Arm B601-DM

Investigación a partir del SDK oficial en `131dcf2`, MotorBridge `v0.6.1`, el seguidor LeRobot en `0da1a1a` y las descripciones de reBot-DevArm. El modelo DM debe seleccionarse explícitamente. Los ejemplos interactivos del SDK crean `RebotArm()` sin configuración, cuyo modelo por defecto es RS. La configuración DM define su URDF, `end_link`, los grupos `arm` y `gripper` y los IDs Damiao. El ejemplo de calibración escribe el cero y los ejemplos de movimiento arrancan con consignas en cero. El adaptador selecciona el YAML DM, conserva los IDs, lee los siete ejes y parte de los valores medidos. [SDK y ejemplos de Seeed](https://github.com/Seeed-Projects/reBotArm_control_py/tree/131dcf2c252802be54903e3f14c3222e16ce4125) · [Quick Start DM](https://wiki.seeedstudio.com/rebot_b601_dm_getting_started/)

## Bus y control

| Elemento | Implementación documentada |
| --- | --- |
| Transporte | Damiao sobre CAN clásico a 1 Mbit/s. El SDK acepta el puente serie DM a 921600 baudios y el transportador CAN de MotorBridge. El montaje de PhysicalOS usa XCAN-USB y PCBUSB en macOS. |
| IDs | Ejes 1–3 4340P, ejes 4–7 4310. Consignas con IDs base `0x01`–`0x07` y feedback `0x11`–`0x17`. |
| Modos | MIT (1) combina posición, velocidad, ganancias y par feedforward. POS_VEL (2) envía posición y límite de velocidad a `0x100 + ID`. VEL (3) envía velocidad a `0x200 + ID`. FORCE_POS (4) envía posición, límite de velocidad y fracción de corriente a `0x300 + ID`. |
| Protección | `OC_Value` en registro 3, `TIMEOUT` en 9 y `CTRL_MODE` en 10. La lectura de feedback incluye posición, velocidad, par, temperaturas y estado de la unidad. |

MotorBridge expone las lecturas y escrituras de registros además del envío de consignas. El método `connect()` del SDK registra los motores en el transporte. El adaptador comprueba muestras recientes de los siete, requiere deshabilitado y estacionario al iniciar movimiento y valida modo, límite de corriente y watchdog. El perfil de fábrica sostiene los seis ejes en POS_VEL a la vez, envía todas sus consignas cada 20 ms y usa FORCE_POS al 10 % exclusivamente para la pinza cuando participa. La única preparación de registros de este perfil es volátil en la pinza, y su restauración exige deshabilitación confirmada. El MIT con compensación de gravedad aparece en el SDK, mientras que este montaje se ensayó con los lazos POS_VEL de fábrica. [MotorBridge Damiao](https://github.com/motorbridge/motorbridge/tree/v0.6.1/motor_vendors/damiao) · [Configuración de LeRobot](https://github.com/Seeed-Projects/lerobot-robot-seeed-b601/blob/0da1a1a5575905d77823227003ffee7672059780/lerobot_robot_seeed_b601/config_seeed_b601_dm_follower.py)

## Modelo, límites y pinza

| Eje | LeRobot, grados | URDF del SDK, radianes |
| --- | --- | --- |
| 1 Base | −145 a 145 | −2,8 a 2,8 |
| 2 Hombro | −170 a 0 | −3,14 a 0 |
| 3 Codo | −200 a 0 | −3,14 a 0 |
| 4 Flexión de muñeca | −80 a 90 | −1,87 a 1,57 |
| 5 Desvío de muñeca | −90 a 90 | −1,57 a 1,57 |
| 6 Giro de muñeca | −130 a 130 | −3,14 a 3,14 |
| 7 Pinza | −270 a 0, referencia de LeRobot | Dos juntas prismáticas acopladas, ±28,5 mm por mordaza |

PhysicalOS aplica la intersección entre las dos primeras fuentes para los seis ejes del brazo y la estrecha con la envolvente del montaje. LeRobot aplica signos a los ejes 1, 2 y 6 y un factor −6 a la pinza al convertir sus acciones a coordenadas de motor. El URDF define un extremo fijo `end_link` y juntas prismáticas en sentidos opuestos mediante `mimic`. Esa abertura geométrica no calibra el eje motor de una pinza instalada. En el ensayo real, 3 % de corriente no movió las mordazas y 10 % produjo cierre. La búsqueda de apertura mostró una mordaza desplazándose en sentido opuesto a la otra y la asimetría persistió después del retorno. Queda pendiente revisar el mecanismo y medir los extremos válidos en ese montaje. [URDF del SDK](https://github.com/Seeed-Projects/reBotArm_control_py/blob/131dcf2c252802be54903e3f14c3222e16ce4125/urdf/DM/urdf/ReBot_Arm_DM.urdf) · [Código del seguidor LeRobot](https://github.com/Seeed-Projects/lerobot-robot-seeed-b601/blob/0da1a1a5575905d77823227003ffee7672059780/lerobot_robot_seeed_b601/seeed_b601_follower.py) · [Registro del ensayo](https://github.com/0xrouss/PhysicalOS/pull/46)

## Cinemática y alcance de la simulación

- Pinocchio resuelve FK hasta `end_link`; el solucionador IK de Seeed usa mínimos cuadrados amortiguados, búsqueda de paso y manejo de límites activos. Su simulador MeshCat visualiza FK, IK y la trayectoria cartesiana con CLIK. En el ensayo local, CLIK rechazó trayectos cartesianos y los movimientos articulares se ejecutaron. Por eso XYZ, desplazamientos cortos y agarre usan IK por objetivo e interpolación articular. El contrato anterior `arm.move_pose.v1` conserva su trayectoria cartesiana y sus posibles rechazos. [Código de IK de Seeed](https://github.com/Seeed-Projects/reBotArm_control_py/blob/131dcf2c252802be54903e3f14c3222e16ce4125/reBotArm_control_py/kinematics/inverse_kinematics.py) · [Pinocchio y MeshCat](https://wiki.seeedstudio.com/rebot_arm_b601_dm_pinocchio_meshcat/) · [Capítulo 26 del curso](https://wiki.seeedstudio.com/robotics/rebot_physical_ai_course_chapter_26/)
- ROS2 separa MoveIt con mock hardware y RViz del driver real. Su demo de agarre simulado adjunta objetos a la escena de planificación. reBot-DevArm distribuye URDF y STL DM, junto con MJCF para MuJoCo. El curso introduce asimismo MuJoCo e Isaac Sim. La simulación de PhysicalOS mueve las juntas según el URDF y reproduce las etapas y tiempos del plan. Mide XYZ y RPY de `end_link` y la apertura modelada. La simulación es cinemática, sin contacto, par, deslizamiento ni detección general de colisiones. [Integración ROS2](https://wiki.seeedstudio.com/rebot_arm_b601_dm_ros2_integration/) · [Modelos DM](https://github.com/Seeed-Projects/reBot-DevArm/tree/cd0b0e89a842d8def393e5c5ac9d7dc6d960e76d/Rebot_Arm_description/DM) · [Curso Physical AI](https://wiki.seeedstudio.com/robotics/rebot_physical_ai_course_introduction/)
- El demo visual añade RGB-D, detección YOLO, profundidad y calibración mano-ojo para transformar un objetivo de cámara al marco de la base. La cámara UVC de muñeca de PhysicalOS entrega JPEG; `arm.pick.v1` recibe el objetivo XYZ verificado del perfil, comprueba la altura de las mallas de ambas mordazas y, en el brazo real, requiere contacto según par y velocidad. [Demo visual de Seeed](https://wiki.seeedstudio.com/rebot_arm_b601_dm_grasping_demo/) · [Capítulo 29 del curso](https://wiki.seeedstudio.com/robotics/rebot_physical_ai_course_chapter_29/)

## Límites del ensayo físico

Se observaron lectura de siete motores, giro de base y movimiento de codo. La muñeca cedió por gravedad al dejar ejes sin mando. En el perfil continuo los seis se sostienen durante toda la secuencia; al finalizar o interrumpir, el ejecutor deshabilita los ejes y el brazo necesita el apoyo pasivo del montaje. La verificación geométrica local cubre la altura de las mordazas respecto al plano, mientras que el operador tiene que comprobar el barrido de los eslabones, cables, objetos y apoyos. El resultado de paro informa si se solicitó interrumpir una operación activa; la pérdida del enlace depende del watchdog del firmware. La misión y el resultado del simulador se identifican como simulados. [Sujeción de los ejes en PhysicalOS](https://github.com/0xrouss/PhysicalOS/pull/43) · [Geometría del montaje](https://github.com/0xrouss/PhysicalOS/pull/44) · [Secuencia continua](https://github.com/0xrouss/PhysicalOS/pull/46)
