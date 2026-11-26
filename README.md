# Consumo de Claude Code

Informe web, generado en local, de dónde se gastan los tokens y el tiempo en las sesiones de Claude Code. Muestra los datos por proyecto, sesión, mensaje, subagente y llamada a la API.

Lee los transcripts que Claude Code guarda en `~/.claude/projects` y no llama a Claude ni a ningún otro servicio. No gasta tokens y los datos no salen del equipo.

## Requisitos

- Python 3.9 o superior. Solo usa la librería estándar, no hay que instalar nada.
- Un navegador para ver el informe.

`claude_usage.py`, `template.html`, `conversation.html` y la carpeta `vendor/` tienen que estar en la misma carpeta.

## Uso

```bash
# Analiza ~/.claude y abre el informe en el navegador
python3 claude_usage.py

# Analiza otra carpeta .claude (por ejemplo, una copia de otro equipo)
python3 claude_usage.py --claude-dir ~/Descargas/claude-trabajo

# Elige dónde guardar el HTML y no abre el navegador
python3 claude_usage.py --out ~/informes/claude-noviembre.html --no-open
```

| Opción | Por defecto | Qué hace |
|---|---|---|
| `--claude-dir RUTA` | `~/.claude` | Carpeta `.claude` que se analiza. El script lee su subcarpeta `projects/`. |
| `--out FICHERO` | `claude-usage.html` | Dónde se guarda el informe. |
| `--no-open` | — | Genera el informe sin abrir el navegador. |

El informe es un fichero HTML con los datos dentro (unos 9 MB para unas 400 sesiones), así que puedes abrirlo o guardarlo sin volver a generarlo. Junto a él se crea la carpeta `claude-usage-sessions/` (o `<nombre>-sessions/` si usas `--out`), con una página por sesión que muestra su conversación completa. Si mueves o copias el informe, lleva también esa carpeta. Al regenerar, solo se rehacen las páginas de las sesiones que han cambiado. Para ver datos nuevos, vuelve a ejecutar el script; con unos 1.000 MB de transcripts tarda unos 10 segundos.

> **Cuidado al copiar la carpeta de otro equipo:** no la llames `.claude` ni la pongas en la carpeta desde la que abres Claude Code. Claude Code la cargaría como configuración del proyecto, con sus hooks incluidos, y si esos hooks apuntan a scripts que no existen en este equipo bloquean sus herramientas. Usa otro nombre, por ejemplo `claude-trabajo`.

## La página

### Filtros (barra superior)

- **Proyecto:** la carpeta de trabajo de cada sesión. Están ordenados por consumo.
- **Desde / Hasta:** rango de fechas. Al hacer clic en una barra del gráfico se filtra ese día.
- **Métrica:** el valor por el que se ordenan las tablas y que dibujan el gráfico y las barras de las tablas.
  - *Tokens totales:* entrada + escritura en caché + lectura de caché + salida.
  - *Tokens sin caché leída:* lo mismo sin las lecturas de caché, que son lo más barato y casi siempre lo más abundante.
  - *Tokens de salida* y *Tokens leídos de caché.*
  - *Tiempo.*
- **Buscar:** filtra por texto (mensaje, título, tipo de agente, herramienta…).

### Navegación

La página se recorre de lo general a lo concreto haciendo clic en las filas:

**Proyectos → Sesiones → Mensajes → Subagentes → Llamadas API**

- **Un proyecto** abre sus sesiones.
- **Una sesión** abre sus mensajes.
- **Un mensaje** abre los subagentes que lanzó, o sus llamadas a la API si no lanzó ninguno.
- **Un subagente** abre sus llamadas a la API.

La ruta (*Todos los proyectos › Proyecto › Sesión › Mensaje › Subagente*) aparece encima de las pestañas. Al hacer clic en cualquier tramo vuelves a ese nivel. Las demás pestañas (Herramientas, Caché invalidada, Modelos…) respetan el nivel en que estás; por ejemplo, dentro de una sesión, «Herramientas» muestra solo las de esa sesión.

Funcionan los botones *Atrás* y *Adelante* del navegador. La dirección guarda dónde estás, así que puedes añadirla a marcadores o recargar sin perder la posición. Si regeneras el informe, las direcciones guardadas siguen valiendo.

Los filtros que no son niveles (tipo de subagente y fechas) aparecen como etiquetas junto a los controles, y la × de cada una lo quita.

### Conversación completa

Las tablas solo muestran el principio de cada mensaje. Para ver todo lo que pasó en una sesión, pulsa **↗** en la columna «Ver» de las pestañas Sesiones, Mensajes o Subagentes, o **Ver conversación completa ↗** a la derecha de la ruta. Se abre en otra pestaña del navegador una página con:

- Arriba, un gráfico con una barra por mensaje y sus tokens divididos por tipo (lectura de caché, escritura en caché, entrada y salida), incluidos los de los subagentes que lanzó. Al pasar el ratón se ve el desglose y al hacer clic se salta a ese mensaje. Como en el informe, la altura se ajusta al percentil 95 y las barras que se salen llevan un ▲.
- Tus mensajes y las respuestas del agente, completos. Las respuestas, los informes de los subagentes y los ficheros `.md` leídos se muestran con su formato markdown (títulos, listas, tablas, código).
- El razonamiento del modelo, plegado (si el transcript lo guarda).
- Cada llamada a una herramienta, con su entrada y su resultado plegados. Si son JSON, se muestran con sangría y colores. Los errores aparecen en rojo. Las salidas de más de 20.000 caracteres se recortan y se avisa de ello.
- Las conversaciones de los subagentes, desplegables dentro de la llamada que los lanzó.
- Encima de cada respuesta: modelo, tokens, tiempo y ⚠ si invalidó la caché.
- Mensajes de sistema y adjuntos (recordatorios, compactaciones, cambios de modo…), plegados.

Desde Mensajes se abre ya situada en ese mensaje, y desde Subagentes con el subagente desplegado. Arriba hay un selector para saltar a cualquier mensaje, casillas para ocultar el razonamiento o el sistema y los adjuntos, o para ver el markdown como texto original (se recuerdan en ese navegador) y botones para desplegar todas las salidas o plegarlo todo.

### Resumen y gráfico

Las tarjetas de arriba dan los totales con los filtros actuales. El gráfico cambia según el nivel en que estás:

- **Sin sesión elegida** (todos los proyectos o un proyecto): una barra por día. Al hacer clic en una barra se filtra ese día.
- **Dentro de una sesión** (o de un mensaje o subagente): una barra por cada elemento de la pestaña activa, en orden cronológico, con los mismos filtros que la tabla:

| Pestaña | Una barra por | Al hacer clic |
|---|---|---|
| Sesiones | sesión | Muestra sus mensajes. |
| Mensajes | mensaje | Muestra sus subagentes o sus llamadas. |
| Subagentes | subagente | Muestra sus llamadas a la API. |
| Llamadas API | llamada | Abre esa respuesta en la conversación completa. |
| ⚠ Caché invalidada | llamada que invalidó la caché | Abre esa respuesta en la conversación completa. |
| Ejecuciones | ejecución de herramienta (siempre en tiempo, sin las esperas de `AskUserQuestion` y `ExitPlanMode`) | Abre esa herramienta en la conversación completa. |
| Las demás | mensaje | Muestra sus subagentes o sus llamadas. |

A la derecha del título se elige cómo se dividen las barras:

- **Principal / subagentes:** sesión principal (azul) y subagentes (naranja). Es lo que se usa por defecto en el gráfico por día, Sesiones y Mensajes.
- **Por tipo de token:** lectura de caché, escritura en caché, entrada y salida. Solo aparecen los tipos que cuenta la métrica elegida (por ejemplo, con *Tokens de salida* solo la salida). Es lo que se usa por defecto en Subagentes, Llamadas API y Caché invalidada.

Con la métrica *Tiempo* las barras siempre se dividen en principal y subagentes. Un ⚠ encima de una barra indica que en ese día o elemento se invalidó la caché. En los gráficos por elemento (dentro de una sesión), la altura se ajusta al percentil 95 para que un elemento muy grande no aplaste a los demás; las barras que se salen llegan arriba y llevan un ▲, y su valor real se ve al pasar el ratón. Al pasar el ratón por una barra se ve su desglose.

### Pestañas

| Pestaña | Qué muestra | Al hacer clic |
|---|---|---|
| **Proyectos** | Consumo por carpeta de trabajo. | Filtra por ese proyecto. |
| **Sesiones** | Cada conversación: tokens y tiempo propios, de sus subagentes y en total. | Muestra sus mensajes. |
| **Mensajes** | Cada mensaje que inicia un turno y todo lo que se hizo hasta el siguiente, incluidos los subagentes lanzados en ese turno. | Muestra sus subagentes o sus llamadas. |
| **Subagentes** | Cada ejecución de un subagente, con el mensaje en que se lanzó. | Muestra sus llamadas a la API. |
| **Tipos de subagente** | Subagentes agrupados por tipo (por ejemplo, todos los `factory-builder`), con la media por ejecución. | Muestra las ejecuciones de ese tipo. |
| **Llamadas API** | Cada respuesta del modelo, con el desglose de tokens. | — |
| **⚠ Caché invalidada** | Las llamadas en que se reescribió la caché, con la causa probable. | Muestra las llamadas de ese mensaje. |
| **Herramientas** | Tiempo total, medio y máximo por herramienta. | Muestra sus ejecuciones. |
| **Ejecuciones** | Cada ejecución de herramienta, de la más lenta a la más rápida. | — |
| **Modelos** | Consumo por modelo. | — |

Las cabeceras de columna ordenan la tabla; con un segundo clic se invierte el orden. Cada tabla muestra como máximo 300 filas, así que conviene filtrar para ver el resto.

Se puede abrir una pestaña directamente añadiendo su nombre a la dirección: `#projects`, `#sessions`, `#turns`, `#subagents`, `#agentTypes`, `#calls`, `#cache`, `#tools`, `#runs` o `#models`. Por ejemplo, `claude-usage.html#cache`.

La forma completa de la dirección es `#tab=…&p=proyecto&s=id-sesión&t=nº-mensaje&a=id-subagente`, con los parámetros opcionales `type`, `from`, `to`, `m` (métrica), `q` (búsqueda) y `st` (división de las barras del gráfico: `agent` o `type`).

## Cómo se calculan los datos

### Mensajes (turnos)

Un turno empieza con:

- Un mensaje tuyo (origen «tú»).
- El aviso de que un subagente ha terminado («aviso subagente»).
- Una notificación de una tarea en segundo plano («notificación»).

El turno incluye todas las llamadas a la API que vienen después, hasta el siguiente inicio de turno. Los tokens de los subagentes se suman al turno en que se lanzaron, aunque terminen más tarde.

### Tiempo

- **Mensajes y sesiones:** el tiempo es lo que tardó el agente en trabajar. Se toma la duración que guarda Claude Code, recortada a las marcas de hora reales, porque a veces viene inflada. Se descuenta lo que estuvo esperando a que respondieras a `AskUserQuestion` o `ExitPlanMode`; ese tiempo aparece en la columna «Esperándote».
- **Subagentes:** se suman sus tramos de trabajo. Si uno se reanuda días después, la espera no cuenta. Como los subagentes pueden trabajar a la vez que la sesión principal, su tiempo se muestra aparte y no se suma al de la sesión.
- **Llamadas API:** desde que se envía la petición hasta el último bloque de la respuesta. Una espera de más de una hora se ignora (cuenta como 0), porque suele deberse a una sesión reanudada.
- **Herramientas:** desde que el modelo pide la herramienta hasta que llega su resultado.

### Duplicados

Al reanudar o bifurcar una sesión, Claude Code copia mensajes a un fichero nuevo. Cada respuesta de la API se cuenta una sola vez, en el fichero más antiguo.

### Caché invalidada

Una llamada se marca como invalidación cuando se cumplen las tres condiciones:

1. La llamada anterior tenía más de 20.000 tokens de contexto.
2. La nueva leyó de caché menos de la mitad de ese contexto.
3. La nueva escribió en caché más de 10.000 tokens.

«Reescrito» es la parte del contexto que se volvió a escribir pudiendo haberse leído. Escribir en caché cuesta bastante más que leer, y cuenta más contra los límites de uso.

La causa se deduce de lo que hay en el registro, porque Claude Code no la guarda:

| Causa | Cuándo se asigna |
|---|---|
| Compactación | Hubo una compactación entre las dos llamadas. Es esperable. |
| Cambio de modelo | La llamada usa un modelo distinto de la anterior. |
| Caché caducada | Pasó más tiempo que la duración de la caché: 5 min, o 1 h si se escribió con caché de 1 h. |
| Cambio de herramientas / MCP / skills | Se cargaron o quitaron herramientas, servidores MCP o skills. |
| Cambio de modo o permisos | Cambió el modo (plan, auto…) o el de permisos. |
| Desconocida | Ninguna de las anteriores. |

Las tres primeras son fiables; las de herramientas y modo son probables.

Un caso habitual con la software factory: un subagente que se reanuda con `SendMessage` horas después siempre tiene la caché caducada y vuelve a escribir todo su contexto.

## Limitaciones

- **No calcula coste en dólares.** Los registros de coste solo cubren parte de las sesiones y de ellos no se pueden sacar precios por token fiables.
- **Esperas de permisos:** el tiempo que el agente pasa esperando a que apruebes una acción no queda registrado, así que cuenta como tiempo de trabajo.
- **Peticiones que no se registran:** las peticiones internas de Claude Code que no aparecen en los transcripts (generar títulos, clasificadores…) no se cuentan.
- **Cambios de formato:** el formato de los transcripts no es público y puede cambiar entre versiones de Claude Code. Si algún dato sale vacío o raro tras una actualización, puede que haya que ajustar el script.

## Ficheros

| Fichero | Qué es |
|---|---|
| `claude_usage.py` | Lee los transcripts y genera el informe. |
| `template.html` | Plantilla de la página: estilos y JavaScript. El script inserta los datos en ella. |
| `conversation.html` | Plantilla de la página de conversación de cada sesión. |
| `vendor/marked.min.js` | [marked](https://github.com/markedjs/marked) 15.0.12 (licencia MIT), que formatea el markdown. Va dentro de cada página de conversación, así que no hace falta conexión. |
| `claude-usage.html` | Informe generado. Se puede borrar y regenerar. |
| `claude-usage-sessions/` | Páginas de conversación generadas, una por sesión. Se puede borrar y regenerar. |
| `capturas/` | Capturas de ejemplo de cada pestaña (`01-…` a `10-…`) y de cada nivel de navegación (`nav1-…` a `nav4-…`). |
