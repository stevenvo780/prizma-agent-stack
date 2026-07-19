# Documentación de Prizma Agent Stack

Este directorio documenta el contrato público, el despliegue soportado y la
operación diaria del stack. La fuente de verdad ejecutable sigue siendo el
código: cuando una guía y un CLI difieran, se debe corregir la guía y validar el
comportamiento con `--help`, las pruebas y `prizma-stack doctor`.

## Ruta de lectura

| Documento | Cuándo usarlo |
|---|---|
| [Arquitectura funcional](architecture.md) | Para entender responsabilidades, límites de autoridad y flujo entre SSH, Docker, Clawbus, Ultimate Terminal y Vercel. |
| [Quickstart](quickstart.md) | Para instalar el proyecto, validar specs y levantar por primera vez la flota demo. |
| [Runbook de VPS](vps-operations.md) | Para instalar, actualizar, verificar, operar y detener el stack en la VPS durable. |
| [Terminal remoto](remote-terminal.md) | Para listar runtimes, abrir shells y administrar sesiones persistentes por SSH. |
| [Registro del despliegue verificado](deployment-status.md) | Para conocer el estado comprobado del golden path y la evidencia de aceptación. |
| [Límites honestos](limitations.md) | Para saber qué no resuelve todavía esta arquitectura y qué falta antes de un entorno hostil o multi-host. |
| [Política de seguridad](../SECURITY.md) | Para preparar identidades, archivos de credenciales y exposición de red. |

## Invariantes operativos

- La VPS durable es el control plane y el data plane: allí viven Docker, los
  agentes, Clawbus, los paths persistentes y los comandos de lifecycle.
- La estación del operador cruza ese límite mediante OpenSSH y
  `prizma-terminal`; no usa un socket Docker remoto.
- Vercel es únicamente un espejo/demo HTTP opcional. Nunca recibe autoridad
  SSH, Docker, Clawbus, Nexus, PTY ni credenciales de proveedores.
- Los secretos se representan como rutas a archivos ya provisionados en la
  VPS. Sus valores no pertenecen al repositorio, specs, logs ni documentación.
- `ops/prizma-stack apply` es la reconciliación soportada del golden path;
  `ops/prizma-stack doctor` es su gate de salud y comunicación.

## Disciplina de actualización documental

Cuando cambie un CLI, spec, nombre Docker o flujo operativo:

1. Actualizar la guía que describe ese contrato.
2. Validar los ejemplos contra `--help` y el código correspondiente.
3. Ejecutar las pruebas proporcionales al cambio.
4. Si cambia el golden path, ejecutar `apply` dos veces: la segunda debe
   conservar los IDs y reportar los agentes como `already-running`.
5. Ejecutar `doctor` y actualizar el registro de despliegue sólo con evidencia
   reciente y saneada.
