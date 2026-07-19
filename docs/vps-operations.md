# Operación del stack en una VPS

Esta guía describe el despliegue funcional soportado de Prizma Agent Stack:
un único host durable ejecuta el plano de control, Docker, Clawbus y los
agentes; el operador entra desde cualquier equipo autorizado mediante
OpenSSH. Los nombres que aparecen aquí son contratos públicos del proyecto.
No se necesitan credenciales de proveedores para levantar la flota de
demostración.

## Estado funcional verificado

La ruta descrita en este documento se ha comprobado de extremo a extremo:

- construcción de la imagen y reconciliación de todos los recursos en la VPS;
- tres agentes presentes y con heartbeat vigente;
- ruta Clawbus `alpha → beta → alpha` y respuesta directa de `gamma`;
- acceso remoto por SSH para listar, ejecutar comandos y gestionar sesiones;
- una segunda ejecución de `apply` sin duplicar recursos ni perder estado;
- `down` limitado a los recursos propiedad de este stack.

Los contenedores que no tengan las etiquetas de propiedad de Prizma quedan
fuera del alcance de los comandos operativos.

## Arquitectura single-VPS

```text
equipo del operador
  └─ prizma-terminal --host HOST
       └─ OpenSSH
            └─ VPS durable
                 ├─ prizma-stack / prizma-fleet / agentctl
                 ├─ Docker
                 │  ├─ prizma-stack-clawbus
                 │  ├─ prizma-demo-alpha
                 │  ├─ prizma-demo-beta
                 │  └─ prizma-demo-gamma
                 └─ .runtime/ (estado persistente del host)
```

La autoridad vive junto al daemon de Docker. Esto es importante porque los
bind mounts de workspaces, estado y archivos de credenciales se resuelven en
el filesystem de la VPS, no en el equipo del operador. SSH es la frontera de
acceso remoto; no se expone el socket de Docker por Internet.

### Inventario Docker del golden path

| Tipo | Nombre público | Función |
|---|---|---|
| Imagen | `prizma-agent-stack-runtime:local` | Runtime Python del broker y los agentes, identificado por revisión del código |
| Red bridge | `prizma-stack-bus` | Dataplane privado entre Clawbus y la flota |
| Broker | `prizma-stack-clawbus` | Presencia y mensajería Clawbus para la sala `grp.demo` |
| Agente | `prizma-demo-alpha` | Participante `demo/alpha` |
| Agente | `prizma-demo-beta` | Participante `demo/beta` |
| Agente | `prizma-demo-gamma` | Participante `demo/gamma` |

El broker y los agentes usan `restart=unless-stopped`. Ninguno de los agentes
de demostración publica puertos del host. El script verifica etiquetas de
propiedad e identificador de instancia antes de reutilizar, reemplazar,
inspeccionar o detener un recurso con estos nombres.

Ultimate Terminal puede convivir como interfaz de navegador, pero es un
componente opcional externo al golden path. `prizma-terminal` sobre SSH es la
ruta operativa base.

## Prerrequisitos

En la VPS:

- Linux con Python 3.12 o superior;
- Docker Engine operativo para el usuario de despliegue;
- Git y salida HTTPS para obtener las dependencias fijadas;
- `tmux` para sesiones persistentes;
- `flock` (normalmente en `util-linux`) para serializar operaciones;
- servidor OpenSSH con una cuenta autorizada;
- espacio suficiente para construir la imagen local.

En el equipo del operador:

- cliente OpenSSH y una identidad autorizada en la VPS;
- Python 3.12 o superior con `prizma-agent-stack` instalado;
- `rsync` si las actualizaciones se envían desde un checkout local.

Verificar el host antes de instalar:

```bash
ssh HOST true
ssh HOST 'docker info >/dev/null && python3 --version && tmux -V && flock --version'
```

`HOST` puede ser un alias seguro de `~/.ssh/config` o un destino OpenSSH como
`usuario@nombre-del-host`. Se debe registrar y comprobar la clave del host en
`known_hosts`; ninguna clave privada forma parte del repositorio.

## Instalación en `/opt/prizma-agent-stack`

Obtenga un checkout limpio en el equipo operador y sincronícelo como se
describe en la sección de actualización. En una instalación inicial, prepare el
directorio y el entorno Python en la VPS:

```bash
ssh HOST 'sudo install -d -o "$(id -un)" -g "$(id -gn)" -m 0755 /opt/prizma-agent-stack'

rsync -a --no-owner --no-group \
  --exclude='.git/' \
  --exclude='.venv/' \
  --exclude='.runtime/' \
  --exclude='.env' \
  --exclude='.env.*' \
  --exclude='*.key' \
  --exclude='*.pem' \
  --exclude='*.token' \
  --exclude='credentials/' \
  --exclude='secrets/' \
  --exclude='build/' \
  --exclude='dist/' \
  --exclude='*.egg-info/' \
  --exclude='__pycache__/' \
  --exclude='.pytest_cache/' \
  --exclude='.vercel/' \
  ./ HOST:/opt/prizma-agent-stack/

ssh HOST 'cd /opt/prizma-agent-stack && \
  python3 -m venv .venv && \
  .venv/bin/python -m pip install --upgrade pip && \
  .venv/bin/python -m pip install .'
```

La cuenta SSH debe poder escribir en `/opt/prizma-agent-stack`; el primer
comando asigna ese directorio a la cuenta remota actual. Si la cuenta ya es
`root`, puede omitir `sudo`. No use permisos globales de escritura.

El cliente remoto invoca `prizma-terminal` por nombre. Exponga los entrypoints
en el `PATH` no interactivo de la cuenta operadora. Una instalación con enlaces
simbólicos puede hacerse así:

```bash
ssh HOST 'sudo ln -s /opt/prizma-agent-stack/ops/prizma-stack /usr/local/bin/prizma-stack && \
  sudo ln -s /opt/prizma-agent-stack/.venv/bin/agentctl /usr/local/bin/agentctl && \
  sudo ln -s /opt/prizma-agent-stack/.venv/bin/prizma-fleet /usr/local/bin/prizma-fleet && \
  sudo ln -s /opt/prizma-agent-stack/.venv/bin/prizma-terminal /usr/local/bin/prizma-terminal && \
  sudo ln -s /opt/prizma-agent-stack/.venv/bin/prizma-terminal-gateway /usr/local/bin/prizma-terminal-gateway'

ssh HOST 'command -v prizma-stack && command -v prizma-terminal && prizma-terminal --help >/dev/null'
```

`prizma-terminal-gateway` solo es necesario cuando se configura una clave SSH
restringida mediante `ForceCommand`; consulte `docs/remote-terminal.md` antes
de activar esa modalidad. Los comandos anteriores fallan deliberadamente si
algún nombre ya existe: inspeccione la colisión antes de reemplazarla.

## Despliegue y ciclo de vida

Ejecute en la VPS, desde cualquier directorio si instaló el enlace anterior:

```bash
prizma-stack config
prizma-stack apply
prizma-stack status
prizma-stack doctor
```

Los comandos disponibles son:

| Comando | Efecto |
|---|---|
| `prizma-stack config` | Muestra rutas, nombres, revisión e identificador resueltos; no muestra secretos |
| `prizma-stack apply` | Construye la imagen, crea o reconcilia red y broker, aplica los tres specs y ejecuta la prueba de comunicación |
| `prizma-stack status` | Muestra estado del broker e inventario agregado de agentes |
| `prizma-stack doctor` | Comprueba propiedad, broker, contenedores, estabilidad, fingerprints, heartbeats y mensajería |
| `prizma-stack down` | Detiene los tres agentes y el broker propios; conserva contenedores, imagen, red y estado |

`ops/prizma-stack` también ofrece `build`, `up` y `probe` para diagnóstico
acotado. La ruta habitual es `apply` seguida de `doctor`.

### Idempotencia y reconciliación

`apply` puede ejecutarse de nuevo. La imagen se identifica con un fingerprint
de las fuentes operativas y el pin exacto de Clawbus. Los agentes se
identifican por spec, imagen y base de estado. Sin deriva, los recursos ya
activos se reportan como `already-running`; con deriva autorizada, el golden
path los recrea mediante el `--replace` interno de la flota.

Las operaciones de stack y flota usan locks no bloqueantes. Si aparece
`another stack operation is already running` o `fleet_locked`, espere a que
termine la operación activa en lugar de lanzar dos reconciliaciones sobre el
mismo host.

La aplicación valida todos los YAML antes de la primera mutación, pero no es
una transacción multi-contenedor y no hace pruning implícito. Si falla el
agente N, los anteriores pueden haber cambiado; `doctor` y una nueva ejecución
de `apply` permiten completar la reconciliación.

## Persistencia

Con la instalación recomendada, el estado queda bajo
`/opt/prizma-agent-stack/.runtime`:

```text
.runtime/
  ├─ .fleet/desired.json
  ├─ stack/clawbus/
  └─ tenants/demo/agents/{alpha,beta,gamma}/
       ├─ home/
       ├─ workspace/
       ├─ state/
       └─ logs/
```

`desired.json` conserva la intención de la flota. El registro de Clawbus y los
cuatro directorios de cada agente son bind mounts del host. No borre ni
sincronice encima de `.runtime` durante una actualización. Las sesiones tmux
persisten al desconectar SSH, pero no ante la pérdida de la VPS o del servidor
tmux.

Para una base distinta, defina rutas absolutas estables antes de operar:

```bash
export PRIZMA_STACK_STATE_DIR=/srv/prizma-runtime/stack
export AGENTCTL_BASE_DIR=/srv/prizma-runtime
prizma-stack config
prizma-stack apply
```

Mantenga esos valores iguales en todas las ejecuciones. Cambiar la base cambia
el identificador de propiedad de los agentes.

## Acceso remoto por CLI

Instale el paquete también en el equipo del operador. Todos los ejemplos
siguientes se ejecutan desde ese equipo:

```bash
# Inventario JSON de agentes administrados
prizma-terminal --host HOST list

# Shell interactivo o comando de una sola ejecución
prizma-terminal --host HOST shell demo/alpha
prizma-terminal --host HOST shell demo/alpha -- sh -lc 'printf "agente-remoto-ok\n"'

# Crear, descubrir, adjuntar y terminar una sesión persistente
prizma-terminal --host HOST new demo/alpha trabajo
prizma-terminal --host HOST sessions demo/alpha
prizma-terminal --host HOST attach demo/alpha trabajo
prizma-terminal --host HOST kill demo/alpha trabajo
```

`attach` necesita terminal interactivo. `shell` abre un `docker exec` nuevo;
no se adjunta a una sesión tmux existente. Para ejecutar con otro usuario o
directorio dentro del contenedor:

```bash
prizma-terminal --host HOST shell demo/alpha \
  --user USUARIO_CONTENEDOR --workdir /agent/workspace -- COMANDO ARGUMENTO
```

Las operaciones de flota están permitidas bajo el subcomando `fleet`. Indique
la base remota de forma explícita para no depender del directorio inicial de
SSH:

```bash
prizma-terminal --host HOST fleet \
  --base-dir /opt/prizma-agent-stack/.runtime list
prizma-terminal --host HOST fleet \
  --base-dir /opt/prizma-agent-stack/.runtime doctor
prizma-terminal --host HOST fleet \
  --base-dir /opt/prizma-agent-stack/.runtime logs demo/alpha --tail 100
prizma-terminal --host HOST fleet \
  --base-dir /opt/prizma-agent-stack/.runtime restart demo/alpha --timeout 10
prizma-terminal --host HOST fleet \
  --base-dir /opt/prizma-agent-stack/.runtime apply \
  /opt/prizma-agent-stack/specs/demo --replace
prizma-terminal --host HOST fleet \
  --base-dir /opt/prizma-agent-stack/.runtime stop \
  /opt/prizma-agent-stack/specs/demo
```

`fleet stop` sin directorio detiene todo el estado deseado guardado en esa
base. La identidad SSH usada para `fleet apply` o `restart` tiene autoridad
equivalente a administrar workloads Docker; una identidad de terminal no es
una identidad de solo lectura.

Si el host usa puerto o clave SSH no predeterminados, las opciones globales
van antes del subcomando:

```bash
prizma-terminal --host HOST --port PUERTO \
  --identity-file /ruta/local/a/clave-privada list
```

La ruta de la clave solo se entrega al cliente OpenSSH local. No se copia ni
se envía a la VPS.

## Actualización segura con rsync

Desde un checkout revisado, ejecute:

```bash
rsync -a --no-owner --no-group --delete \
  --exclude='.git/' \
  --exclude='.venv/' \
  --exclude='.runtime/' \
  --exclude='.env' \
  --exclude='.env.*' \
  --exclude='*.key' \
  --exclude='*.pem' \
  --exclude='*.token' \
  --exclude='credentials/' \
  --exclude='secrets/' \
  --exclude='build/' \
  --exclude='dist/' \
  --exclude='*.egg-info/' \
  --exclude='__pycache__/' \
  --exclude='.pytest_cache/' \
  --exclude='.vercel/' \
  ./ HOST:/opt/prizma-agent-stack/

ssh HOST 'cd /opt/prizma-agent-stack && \
  .venv/bin/python -m pip install . && \
  prizma-stack config && \
  prizma-stack apply && \
  prizma-stack doctor'
```

Las exclusiones mantienen fuera del envío tanto credenciales locales como
estado remoto. No agregue `--delete-excluded`: borraría precisamente los
directorios protegidos. Mantenga los secretos reales en una raíz externa al
checkout y solo haga referencia a sus rutas absolutas desde specs privados no
versionados.

Antes de actualizar, conviene registrar la revisión activa y respaldar
`.runtime` mediante el mecanismo normal de snapshots de la VPS. No incluya el
respaldo ni archivos de credenciales en el repositorio.

## Verificación end-to-end

En la VPS:

```bash
cd /opt/prizma-agent-stack
bash -n ops/prizma-stack
prizma-stack apply
prizma-stack status
prizma-stack doctor
prizma-fleet --base-dir /opt/prizma-agent-stack/.runtime list
prizma-fleet --base-dir /opt/prizma-agent-stack/.runtime doctor
```

Un `doctor` correcto prueba broker, propiedad, estado de los agentes,
fingerprints, heartbeats y la comunicación real entre participantes. Para una
comprobación adicional desde el operador:

```bash
prizma-terminal --host HOST list
prizma-terminal --host HOST shell demo/alpha -- sh -lc 'printf "ssh-e2e-ok\n"'
prizma-terminal --host HOST new demo/alpha e2e -- sh -lc 'sleep 300'
prizma-terminal --host HOST sessions demo/alpha
prizma-terminal --host HOST kill demo/alpha e2e
```

Compruebe que la sesión `e2e` ya no aparezca después de `kill`. Para validar
el código antes de desplegarlo:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/pytest
npm --prefix vercel test
npm --prefix vercel run check
```

## Diagnóstico funcional

### `prizma-terminal` no existe en la sesión remota

```bash
ssh HOST 'command -v prizma-terminal; printf "%s\n" "$PATH"'
```

Instale el paquete en la VPS y exponga el entrypoint en un directorio del
`PATH` no interactivo, por ejemplo `/usr/local/bin`. El binario local por sí
solo no basta: con `--host`, OpenSSH ejecuta otro `prizma-terminal` en la VPS.

### SSH falla antes de llegar al CLI

```bash
ssh -v HOST true
```

Revise resolución del alias, usuario, clave pública autorizada, puerto y
fingerprint del host. No desactive la verificación de `known_hosts` para
ocultar un cambio inesperado.

### Docker o el build no están disponibles

```bash
ssh HOST 'docker info'
ssh HOST 'docker buildx version || true'
```

El build necesita acceso al daemon y salida a las fuentes fijadas de Python,
APT y Clawbus. Un proxy de Docker que rechace operaciones de build no puede
servir esta ruta; construya directamente en el daemon de la VPS o cargue una
imagen equivalente con las etiquetas de procedencia esperadas.

### El broker no queda listo

```bash
ssh HOST 'docker inspect prizma-stack-clawbus'
ssh HOST 'docker logs --tail 100 prizma-stack-clawbus'
ssh HOST 'cd /opt/prizma-agent-stack && ops/prizma-stack probe'
```

Confirme que el contenedor esté conectado a `prizma-stack-bus` y que no haya
otra operación del stack en curso.

### `doctor` informa heartbeat, deriva o estado deseado ausente

```bash
ssh HOST 'prizma-fleet --base-dir /opt/prizma-agent-stack/.runtime list'
ssh HOST 'prizma-fleet --base-dir /opt/prizma-agent-stack/.runtime doctor'
ssh HOST 'prizma-fleet --base-dir /opt/prizma-agent-stack/.runtime logs demo/alpha --tail 100'
```

`desired_state_missing` suele indicar que aún no se ejecutó `apply` sobre esa
base o que se usó una base distinta. Un fingerprint diferente requiere una
reconciliación intencional con `prizma-stack apply` o `fleet apply --replace`.
Un heartbeat vencido requiere revisar logs, estabilidad del contenedor y reloj
de la VPS.

### Colisión con un recurso Docker ajeno

El launcher se detiene si un nombre público ya existe sin sus etiquetas de
propiedad e instancia. Inspeccione primero el recurso y su propietario. No lo
re-etiquete ni elimine a ciegas; use una VPS limpia o retire el recurso ajeno
con un plan de recuperación explícito.

### `attach` falla en automatización

`attach` exige entrada y salida TTY. Use una terminal interactiva para
adjuntarse; para CI o smoke tests use `shell ... -- COMANDO`, `sessions` y
`kill`.

## Parada y rollback no destructivos

Para detener exclusivamente el golden path y conservar todo lo necesario
para arrancarlo otra vez:

```bash
ssh HOST 'prizma-stack down'
ssh HOST 'prizma-stack status'
```

`down` no elimina contenedores, imagen, red, desired state, workspaces ni
registro del broker. `prizma-stack apply` los inicia o reconcilia de nuevo.

Para volver a una revisión anterior:

1. Ejecute `prizma-stack down`.
2. Restaure o sincronice el checkout anterior conservando `.runtime` y
   `.venv` mediante las exclusiones anteriores.
3. Reinstale esa revisión con `.venv/bin/python -m pip install .`.
4. Ejecute `prizma-stack config`, `prizma-stack apply` y
   `prizma-stack doctor`.

No use `docker system prune`, no borre `/opt/prizma-agent-stack/.runtime` y no
elimine volúmenes o redes globalmente como procedimiento de rollback.

## Limitaciones conocidas

- La topología soportada es una sola VPS: no hay scheduler, locks, failover ni
  sincronización de estado entre hosts.
- La imagen demo no declara todavía un `HEALTHCHECK` Docker nativo. La señal
  profunda de disponibilidad es `prizma-stack doctor`, que además valida
  heartbeat y comunicación; `docker ps` por sí solo no basta.
- `apply` no es un rollout transaccional ni hace pruning por defecto.
- Las sesiones tmux sobreviven a una desconexión SSH, no a la pérdida de la
  VPS.
- El Clawbus público fijado demuestra transporte y presencia dentro de una red
  confiable; no representa aislamiento hostil multi-tenant.
- Ultimate Terminal es opcional y no reemplaza la autoridad de ciclo de vida
  de `agentctl`/`prizma-fleet`.
- Vercel es, como máximo, un espejo o demo HTTP opcional y stateless. Nunca es
  dataplane, host Docker, broker, relay PTY ni plano de control, y su
  disponibilidad no es una señal de salud de la flota.
