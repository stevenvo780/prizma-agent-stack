# Registro del despliegue verificado

Este documento registra una aceptación funcional saneada del golden path. No
es un monitor en tiempo real ni una promesa de disponibilidad: antes de operar,
consultar siempre `prizma-stack status` y `prizma-stack doctor`.

## Corte verificado

| Campo | Valor |
|---|---|
| Fecha | 2026-07-19 UTC |
| Topología | Una VPS durable |
| Destino lógico del operador | `agora-storage` |
| Instalación | `/opt/prizma-agent-stack` |
| Estado persistente | `/opt/prizma-agent-stack/.runtime` |
| Rama desplegada | `agent/public-mvp` |
| Commit funcional desplegado | `c7f9af4` |
| Resultado de auditoría independiente | GO; 0 P0 y 0 P1 |

El nombre SSH es un alias local, no un endpoint público. Este repositorio no
publica la IP, claves, usuarios autorizados ni configuración del vault.

## Recursos administrados

| Tipo | Nombre | Contrato |
|---|---|---|
| Imagen | `prizma-agent-stack-runtime:local` | Runtime construido desde el checkout, con revisión e instancia etiquetadas. |
| Red | `prizma-stack-bus` | Bridge privado compartido por broker y agentes demo. |
| Broker | `prizma-stack-clawbus` | Clawbus persistente con restart `unless-stopped`. |
| Agente | `prizma-demo-alpha` | Participante `demo/alpha`. |
| Agente | `prizma-demo-beta` | Participante `demo/beta`. |
| Agente | `prizma-demo-gamma` | Participante `demo/gamma`. |

Todos los recursos llevan labels de ownership e instancia. El bootstrap rehúsa
usar o reemplazar recursos homónimos que no pertenezcan a la instancia
esperada. Los workloads Docker ajenos a Prizma quedaron fuera del alcance del
despliegue.

## Capacidades aceptadas

- Instalación del paquete y sus CLI en una venv aislada de la VPS.
- Invocación estable de `prizma-stack` desde el `PATH`, incluso mediante
  symlink.
- Build local con pin exacto de Clawbus y sin atestaciones no deterministas que
  cambien el ID de una imagen sin cambios de contenido.
- Reconciliación repetible del broker y de los tres agentes.
- Heartbeats recientes, fingerprints de spec exactos, cero OOM y cero reinicios
  durante la aceptación.
- Comunicación real `alpha → beta → alpha` y respuesta directa
  `gamma → stack-probe`.
- Listado, shell no interactivo y operaciones allowlisted de fleet desde otra
  máquina mediante `prizma-terminal --host` y OpenSSH.
- Creación, listado y eliminación de una sesión persistente tmux sin dejar una
  sesión de prueba residual.
- Segunda ejecución de `apply` sin recrear imagen, broker ni agentes; los tres
  agentes reportaron `already-running`.

Comprobación mínima desde el operador:

```bash
ssh agora-storage prizma-stack status
ssh agora-storage prizma-stack doctor
prizma-terminal --host agora-storage list
prizma-terminal --host agora-storage shell demo/alpha -- \
  sh -lc 'test "$PRIZMA_TENANT/$PRIZMA_AGENT" = demo/alpha'
```

El alias debe sustituirse por el destino OpenSSH configurado por cada operador.

## Evidencia de validación

- Suite Python: 98 pruebas correctas y 1 E2E opt-in omitida por diseño.
- Superficie Vercel: 4 pruebas Node correctas.
- Empaquetado: sdist y wheel construidos correctamente.
- `prizma-stack doctor`: broker accesible, 3/3 agentes sanos y ruta Clawbus
  completa.
- Auditoría read-only independiente: ownership coherente, restart policy
  correcta, ninguna sesión tmux Prizma residual y workloads previos preservados.

## Credenciales y vault

El despliegue reutilizó una identidad SSH ya autorizada. No fue necesario
desbloquear el vault, leer valores, copiar claves privadas ni crear `.env`.
Todo procedimiento de actualización debe mantener esa separación: sólo se
transfiere código público y los valores sensibles se provisionan fuera del
checkout.

## Pendientes conocidos

- Los contenedores demo no declaran un `HEALTHCHECK` Docker nativo. La señal
  profunda actual es `prizma-stack doctor`, que combina estado, heartbeat,
  estabilidad, fingerprint y comunicación.
- El rollout es single-host y no transaccional; no existe rollback automático
  de una actualización parcial.
- La imagen conserva dependencias de sistema y transitivas que no forman una
  cadena de suministro bit-reproducible completa.
- El mirror de Vercel es opcional y no participa en la disponibilidad del
  data plane.

Para instalación, actualización, diagnóstico y parada conservadora, seguir el
[runbook de VPS](vps-operations.md). Para el alcance no cubierto, consultar
[límites honestos](limitations.md).
