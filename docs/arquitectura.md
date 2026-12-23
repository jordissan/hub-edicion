# Hub de Edición — arquitectura y referencia técnica

> Referencia única para **mantener** el proyecto. La guía de uso está en el
> [`README.md`](guia-de-uso.md) de la raíz; la operación de la nube, en [`cloud/README.md`](../README.md).
> Este archivo vive en `docs/` y `sync-cloud.sh` lo copia a `cloud/docs/` (queda versionado en git).
>
> **Contexto de negocio** (estado, decisiones y el mapa de cómo se conectan Notion, la Mac, GitHub
> y el dashboard): Notion › Trabajo › 🤖 *Contexto Claude* (busca «Contexto Claude»). Aquí solo va
> lo técnico. Cuándo se actualiza qué: un cambio en cómo funciona algo → este archivo + una línea
> en el Registro de esa página; una decisión de negocio → solo la página; una idea para después →
> `pendientes/` (detalle en el `CLAUDE.md` del repo).

---

## 1. Piezas y flujo de datos

```
                       Notion (workspace "Trabajo")
                                   │  API (token de integración, lectura + escritura)
          ┌────────────────────────┴────────────────────────┐
   LOCAL (Mac, siempre encendida)                  NUBE (siempre encendida)
   server.py · launchd · :4599                     Extractor en el Mac (c/15 min y tras
     └─ c/15 min: corre cloud/publish.py ─────▶        cada sesión; sin GitHub, ver §10)
     GET  /api/data     payload completo             publish.py → importa server.py
     GET  /api/summary  resumen widgets                ├─ drain_pending(): cola de sprints → Notion
     POST /api/session  registra un sprint             ├─ build_data() / build_summary()
     POST /api/close    cierra escena/etapa (🟢)       │  (drain_pending también aplica cierres)
     GET/POST /api/sprint-state (ventana flotante)     │
     GET /api/outbox · POST /api/outbox/flush (cola sin internet, .outbox.json)
     GET /api/embed-link?boda= (enlace para Notion, .embed-secret)
     GET  /api/health                                  └─ escribe Cloudflare KV
     caché .cache.json + .archive.json             Cloudflare Pages (detrás de Access)
                                                     index.html
                                                     functions/api/edicion  → KV edicion:data
                                                     functions/api/summary  → KV edicion:summary
                                                     functions/api/session  → Notion o cola KV
                                                     functions/api/close    → Notion o cola KV
                                                     functions/embed (+/data) → tarjeta para Notion (fuera de Access, clave k)
          └────────────────────────┬────────────────────────┘
                     index.html (el MISMO archivo en ambos)
                     últimos datos guardados (o snapshot) → loadLive() → deriveModel() → render*
                     Widgets: iPhone (Scriptable → nube) · Mac (SwiftBar → local)
```

- **El local es la fuente.** Se edita en `~/HubEdicion/` y se porta a `cloud/` con
  `./sync-cloud.sh` (ver §8). `cloud/server.py` es una copia **idéntica** del raíz.
- **Todo cálculo vive en el navegador** (`deriveModel`): `server.py` solo extrae y normaliza
  Notion. Excepción: el resumen de widgets (`build_summary`) replica algunas reglas en Python
  (meta diaria, racha, avance, fase/color) — si cambias una, cambia la otra.

## 2. Contrato del payload (`/api/data` · KV `edicion:data` · `SNAPSHOT_DATA`)

```jsonc
{
  "generatedAt": "2026-10-28T00:17:38",   // hora local de la extracción
  "today": "2026-10-28",
  "live": true,
  "degraded": false,                      // true = solo bodas de respaldo → publish.py NO publica
  "weddings": [{                          // tablero: activas + finalizadas con sesiones en ≤45 días
    "name", "icon", "studio", "status", "priority", "url",   // studio = "Cliente / Línea" (13-nov-2026: se borró «Subcategoría»)
    "price": 13000,                       // propiedad "Total" (MXN); el front usa 13000 si falta
    "projectStart", "projectEnd",
    "stages": [{
      "id": "…",                          // página de la etapa (el sprint cambia su estado)
      "etapa": "Montaje (DCT)", "fase": "DCT",
      "estado": "done|live|wait",         // ⚪️ wait · 🔵 live · 🟢 done (norm_estado)
      "orden": 6, "start", "end",         // "Del → Al"
      "isCorrections": false,             // etapa "Cambios"/"Correcciones"
      "hours": 8.4, "sessions": 18,
      "sessionDb": "…",                   // DB "Sesiones" de la etapa (null si no tiene)
      "sessionLog": [{ "name", "inicio": "2026-10-27T17:05", "min": 43,
                       "tipo": "Edición|Gestión", "ronda": null, "escena": "<id>" }],
      "scenes": [{ "id", "escena", "estado", "orden", "cancion", "dia", "start", "end" }]
    }]
  }],
  "projects": [{                          // otros proyectos (Tipo = Proyecto), 12-nov-2026
    "name", "icon", "client",             // client = "Cliente / Línea" (Freelance, Estudio A…)
    "status", "price", "url", "projectStart", "projectEnd",
    "sessionDb": "…",                     // su DB Sesiones (destino del sprint, sin etapa)
    "hours": 4.2, "sessions": 3,
    "sessionLog": [{ "name", "inicio", "min", "tipo", "ronda", "escena": null }]
  }],
  "projectArchive": [{                    // proyectos TERMINADOS con horas (persistente, 18-dic-2026)
    "id", "name", "client", "hours", "sessions", "projectStart", "projectEnd", "archivedAt",
    "sessionLog": [{ "inicio", "min" }]   // solo lo que hace falta para Hoy / Tu ritmo / widgets
  }],
  "archive": [{                           // bodas entregadas con horas (persistente)
    "id",                                 // ID de la página de Notion = la llave (20-nov-2026)
    "aka": ["…"],                         // nombres anteriores (si se corrigió el título en Notion)
    "name", "icon", "hours", "scenes", "span", "price", "rounds", "lastEnd", "archivedAt",
    "ghost": { "v": 3, "projectStart", "projectEnd", "nDays": 1,   // nDays: boda de 1 o 2 días (v3)
               "stages": [{ "etapa", "fase", "isCorrections", "estado", "sessions",
                            "hours", "nScenes", "days": { "2026-09-07": 26 },
                            "hod": { "11": 95 },      // v3: minutos por hora del día
                            "durs": [22, 41, 9] }] }  // v3: duración de cada sesión (min)
  }]
}
```

**Widget de la dona (16-nov-2026):** el Scriptable `Hub Edición · Donas` NO usa el resumen: lee `/api/edicion` (payload completo, mismo Service Token) y rehace en el teléfono `currentKey` + `projModel` (fases, $ y %). Si cambia esa lógica en `deriveModel`, hay que copiarla a `widgets/HubEdicion-dona.scriptable.js`.

**Tema de los widgets (18-nov-2026):** Barras y Donas son imágenes de `DrawContext`, así que no siguen el aspecto del sistema por sí solas, y Atajos no tiene un disparador de «cambió el aspecto». Tocar el widget `Dark Mode` abre el atajo `Tema widget` (`widgets/atajo/make-atajo.py`): corre `Dark Mode` con `alternar`, pide `Refresh All Widgets` y regresa al inicio. **Desde el 29-nov-2026** el selector DARK | LIGHT del widget son botones reales de Scriptable 1.8.1 (`setAction` → el script corre en segundo plano con `args.widgetAction.id`): cambia el tema de todos los widgets sin abrir Atajos. El atajo `Tema widget` sigue para quien lo use.

**Resumen de widgets** (`/api/summary` · KV `edicion:summary`): `generatedAt, today, todayMin,
metaMin, streak, week[{key,min,meta}], overallProgress, active{wedding, icon, stage, stageColor,
stageProgress, stageHours, scene}, weddings[{name, icon, progress, done, live, wait, stages, hours}]`.
`progress` = etapas de edición hechas / etapas de edición (igual que el "Avance %" del dashboard);
`stageColor` = color de la fase (`PHASE_COLORS`, mismos tokens del dashboard).

## 3. Extracción (`server.py`)

| Función | Qué hace |
|---|---|
| `notion()` | Cliente HTTP: **throttle** 0,40 s entre peticiones (Notion ≈ 3 req/s) + **backoff** ante 429/5xx (6 intentos: 2-4-8-16-30 s, respeta `Retry-After`). Una extracción ≈ 200 peticiones ≈ 2 min. |
| `discover_wedding_pages()` | Páginas `Tipo = Boda` de la DB "Trabajo". Deja fuera las **finalizadas sin sesiones en 45 días** (`RECENT_DONE_DAYS`; la actividad sale de `lastActivity`/`lastEnd` del archivo previo o del fin de *Fecha*, y solo a falta de ambos de `last_edited_time`, para que una edición masiva en Notion no las regrese al tablero; "finalizada" = `DONE_STATUSES`, comparado en Python para que renombrar la opción en Notion no rompa la consulta). Si la consulta falla → `FALLBACK_WEDDING_PAGES` y `degraded: true`. |
| `build_wedding()` | Busca la sub-DB "Tracking de Edición" → etapas → dentro de cada etapa, sub-DBs de **escenas** (título "Escena…") y de **sesiones**. **Música (DCT)** (o «Selección musical (DCT)») nunca lleva escenas (`_etapa_sin_escenas`, 2-dic-2026): se trabaja como Setup, solo sesiones Edición/Gestión y *Finalizar la etapa*; su tabla «Selección musical» (columna «Momento») es la lista de canciones que lee musicar, y se ignora aunque una boda vieja aún diga «Escena». Sin tracking: DB "Sesiones" directa = etapa "Correcciones". Parsea por **tipo** de propiedad y sin acentos (conviven "Sesión"/"Sesion"). |
| `discover_project_pages()` / `build_project()` | **Otros proyectos** (`Tipo = Proyecto`): sin terminar, o finalizados con *Fecha* en ≤45 días (los ~50 viejos ni se abren). De su página solo se leen las DBs con Inicio y Fin (Sesiones); "Total" y "Panel de Control" se ignoran. Sin DB de Sesiones → no sale. Van en `projects`, **aparte de `weddings`**: el front los suma solo a Hoy/Tu ritmo (`sess`), al sprint y a la tarjeta Otros proyectos; `_all_sessions` (widgets) también. **Archivo de proyectos (18-dic-2026, P7):** `merge_project_archive()` guarda los terminados con horas en `.archive-projects.json` (por ID, solo crece; al publicar se une con el `projectArchive` de KV) y viaja como `projectArchive`: el front (`deriveModel`) y `_all_sessions` suman los que ya salieron de `projects`, así sus horas siguen en Hoy y Tu ritmo. |
| `total_db_ok()` | Antes de ligar una sesión a la fila Edición/Gestión, comprueba que la DB "Tiempo total" tenga una relación de vuelta a ESA tabla de Sesiones. Una tabla Sesiones copiada de otra boda conserva su columna Total apuntando a la boda original (pasó con el primer proyecto freelance, copiado de la etapa Cambios de una boda). Igual en `functions/api/session.js` (`totalDbOk`). |
| `is_session_log_db()` | Una DB es de sesiones solo si tiene fechas **Inicio y Fin**. ⚠️ "Tiempo total" también titula su columna "Sesión". |
| `adopt_archive_ids()` | **Identidad por ID de página** (20-nov-2026). Las entradas viejas sin `id` lo toman de la página con su mismo nombre o, si se renombró, de la única página sin entrada con el mismo inicio de proyecto (el fin, que se mueve, solo desempata). Si el título cambia en Notion, la entrada toma el nombre nuevo y guarda el viejo en `aka`. Dos entradas con el mismo ID se quedan en una. No corre en modo degradado. |
| `merge_archive` / `backfill_ghosts` | Upsert del archivo **por ID de página** (nombre solo para entradas sin ID) con las finalizadas del tablero; reconstruye desde Notion (máx. `BACKFILL_MAX` = 2 por corrida) las entradas sin `ghost` o con `GHOST_VERSION` vieja. Subir la versión fuerza el re-backfill. |
| `wedding_entregables()` / `wedding_days()` | **Qué se entrega y cuántos días tiene la boda** (20 y 22-nov-2026). «Entregables» de Trabajo se normaliza a `teaser` / `dct` / `completo` (`entOf` en el front); vacío = como antes. Días = 1 + preboda (escena «Día 1…» o columna Día = Preboda → `_dia_extra` la marca «Día 1») + tornaboda (Día = Tornaboda → «Día 3»). Tornaboda sin preboda = 2 días (decidido con Jordi). Solo teaser = siempre 1 día. El front usa la misma regla (`daysOf`) y, si los entregables de las dos bodas comparadas difieren, la Carrera lo dice en vez de comparar días. |
| `build_summary()` | Resumen para widgets (§2). |
| `create_session()` / `set_in_progress()` | Registro de sprints (§5). |

**Caché local:** stale-while-revalidate de 3 min (`CACHE_TTL`) en memoria + `.cache.json`.
Un **candado** (`_build_lock`) garantiza una sola extracción a la vez: el ↻ o un registro que
llega durante una extracción en curso espera su resultado en vez de lanzar otra.
**Una sola boda o etapa** (2-dic-2026): `GET /api/data?boda=<pageId>[&etapa=<stageId>]` → `refresh_item()`
relee solo esa etapa (`build_stage`, ~10 peticiones) o la boda (`build_wedding`, ~10 por etapa) o el
proyecto (`build_project`, que ahora lleva `id`) y la cambia dentro del caché (`_apply_item`: orden y
`merge_archive` como `build_data`; `generatedAt` nuevo, `at` igual). Solo IDs que ya están en el tablero.
No espera a la extracción completa: lo refrescado se guarda en `_patches` y `_do_build` lo vuelve a
aplicar sobre su resultado si llegó durante ella. Si falla, el caché no cambia.

## 4. El dashboard (`index.html`)

Un solo archivo: CSS (tokens Pantone, tema claro/oscuro) + HTML + un `<script>` en este orden:

1. **`SNAPSHOT_DATA`** — último payload real embebido: render instantáneo y respaldo sin servidor.
2. **`deriveModel(payload)`** (IIFE, sin DOM) — contrato Notion → modelo `M`. Reglas clave:
   - **Fase + rol** (`phaseOf`/`roleOf`/`keyOf`): las plantillas vieja y nueva se comparan.
     Fases: PREP · TEAS · DCT(doc) · HL/SF · CMB(cam).
   - **Cambios/Correcciones**: fuera de las horas *efectivas* (Carrera, ahorro, $/h, "edición
     lista"), dentro del tiempo trabajado (Hoy, Ritmo, racha, heatmap). Una etapa de Cambios
     viva no "reabre" la boda (`hasLive` la ignora).
   - **Boda en curso** (`inProgress`, nov-2026): `hasLive` **o** (con horas efectivas, no archivada,
     con alguna etapa de edición ≠ `done` —en curso o sin iniciar— y `status` que NO sea
     Finalizadas/Hecho/Correcciones). Cambios nunca cuenta. Antes se decía "terminada" cuando no
     había etapa `live`, y una boda con la etapa siguiente aún sin iniciar (una boda del 5-nov,
     Montaje HL/SF ⚪️) se daba por entregada. Una boda en curso queda fuera de `refCur`/`refGhost`,
     de la Carrera y de las métricas finales; chip EN CURSO en Proyectos y fila en Hoy.
   - **Carrera**: `refCur`/`refGhost` = las 2 bodas con edición terminada más recientes (incluye
     archivadas reconstruidas desde `ghost`); compara **solo fases compartidas**. Si alguna fase
     queda fuera, `buildRace(null)` calcula además `raceAll`/`heroAll` (todas las fases; `incl:true`,
     `onlyIn` = qué boda tenía la fase) para el selector **Sin/Con teaser** (`#raceMode`,
     `renderRaceMode`; `raceOf`/`heroOf` eligen; `localStorage hubRaceIncl`). `curDays/ghostDays`
     (1 o 2 días) solo si ambas son del tablero (el archivo no guarda escenas).
   - **h/escena** sin teaser; **$/h** con todo (el precio lo incluye).
   - **Heatmap**: sesiones del tablero + `ghost.days` de las archivadas fuera del tablero.
   - **Historial** (9-nov-2026): `M.hist` = una fila por boda medida (tablero + archivo, orden por
     `projectStart`) con `sin`/`con` (`histRow(w,P)`: eff, editDay, daysWorked, span, hDay, hWeek,
     `curve` sin Cambios hasta "edición lista"; *sin* = todas las fases menos TEAS) + hpe, perH
     (precio ÷ effH, `priceGuess` si no hay Total), teaser, nDays, live. Promedios/récords en el
     render (`histStats`, excluye `live`). `M.ritmoAll` = hod/semana/duraciones con TODO el historial
     (tablero + `ghost.hod/days/durs`); `hodMissing` cuenta archivadas sin `hod` todavía.
     Render: `renderHist` (tabla), `drawProg`, `drawAll` (tamaño real, ResizeObserver), `histHot`
     (realce sin redibujar). Ritmo/Sesiones: `rv(M)` mezcla `ritmoAll` si `ritmoHist`.
   - **Avance %** = etapas de edición hechas / etapas de edición (Cambios no cuenta): el 100 %
     es terminar la última etapa (Montaje HL/SF). Varias etapas pueden ir en curso a la vez.
   - **Rentabilidad**: $/h, $/escena, $/etapa sobre el precio cobrado (`Total`) de la última
     boda entregada vs la anterior.
   - **Proyectos**: bodas que miden (horas efectivas > 0) + Archivo (`archOrder`).
   - **`sprintTargets`**: etapas no terminadas con `sessionDb`, en curso primero.
3. **Capa de render** — `fmt/fmtHM/fmtMXN`, `S()` (SVG), `barPath`, tooltip, `liveBar`;
   `render{Chrome,Hero,Race,Hoy,Dia7,Ritmo,Adn,Mesa,Tarifa}`. `renderAll` aísla cada sección
   (si una falla, las demás se pintan). `regRebuild(nombre, fn)` registra las gráficas que cambian
   de geometría al cruzar 640 px (hoy: Horas por día y la lista de Etapas). **Horas por día** en escritorio se dibuja a
   escala real (viewBox = ancho de su tarjeta × 250, alto fijo) y un `ResizeObserver` sobre
   `.dia7card` la redibuja vía `rebuilds.get('dia7')` si cambia el ancho (7-nov-2026). La **Carrera** (`renderRace`) se dibuja al
   tamaño real del contenedor (viewBox = px) y un `ResizeObserver` la redibuja al cambiar el ancho;
   < 560 px usa la versión compacta (nombres como pastillas `#raceChips`). La curva es una guía
   visual (`raceCurve`). Primero, suavizado gaussiano (σ 1,7 días: «con ritmo», elegido por Jordi el
   9-nov sobre el σ 3,4 anterior, que la dejaba casi recta) con reflejo impar en los bordes:
   conserva el primer y el último valor reales y nunca baja. Después, cúbica monótona
   (Fritsch–Carlson) sobre nudos cada 2 días más "edición lista" y el último día. Resultado: curvas
   suaves, sin tirones, con los puntos clave sobre la línea. Tooltip, tabla y cifras usan los
   valores reales.
   **TRAZO (9-nov-2026) — un solo sistema para todas las gráficas de línea** (Carrera, Historial ·
   Progreso, Historial · Carrera de todas, salto de Tarifa). CSS (bloque «TRAZO» junto a `.gl`):
   `.ln` (puntas y uniones redondas) con `--ln-1` 2,75 px protagonista (`.l1`) · `--ln-2` 2 px
   comparación · `--ln-3` 1,5 px contexto (`.l3`); `.ln.off` = punteado `3 6` (cambios / boda en
   curso); `.gd` = guía punteada `2 5` (rejilla de valores, promedio, meta, bajada al eje — también
   en las gráficas de barras; el eje 0 sigue sólido con `.gl`). JS: `TZ` (radios, filo y suavizado),
   `curveOf(P)` (cúbica monótona por los puntos; la usa también Progreso, que antes iba con rectas),
   `curveY(C,x)` (altura de la curva en una x: anillos del cursor), `guide()` y `mark()` (anillo =
   hito · lleno = elegido/ahora). El halo `fxGlowL` va en `.rline` (curva de la Carrera y la boda
   elegida en «todas»). **Trampa:** en SVG el CSS gana a los atributos de presentación: el color de
   una guía o el tamaño de un rótulo con clase se fijan por atributo solo si el CSS no los define
   (`.gd` no fija `stroke`; el tamaño del nombre en Progreso móvil va por `style`). Tramos tras "edición
   lista" = Cambios (punteados, `.fadein`); las curvas de edición son `path.draw` (las anima
   `__playRace`). Las propuestas de diseño que llevaron a este hero están en
   `docs/propuestas/carrera.html`.
   **Auditoría de diseño (10-nov-2026, `docs/propuestas/auditoria-diseno-2026-11-10.md`; respaldo
   `docs/historico/index.pre-auditoria.2026-11-10.html`)** — solo presentación, ni datos ni cálculos:
   - **Tokens** en `:root`: texto `--fs-micro 11 · --fs-label 12 · --fs-sm 13 · --fs-md 14 · --fs-body 15`
     (nada por debajo de 11 px; display y `clamp()` aparte), radios `--r-xs/sm/md/lg/pill`, tracking
     `--tr-label .08em · --tr-wide .1em`. `--dim` sube a 5,2:1 (`#878791`; claro `#66666c`). En claro,
     `--sun-tx #4f620c` y `--naranja-tx #a83c16` (>=4,5:1 sobre sus pastillas tintadas).
   - **`--sun-data`** = lima cuando es un dato (barras de avance, fase Documental en `PHASES`, cinta,
     sidebar): en claro `#799100` (3:1 sobre blanco). `--sun-block` queda para botones con texto `--ink`.
     En claro también `--f-prep #3b82d6 · --f-teas #0e9683 · --naranja #d9642c`.
   - **Regla de color** (comentario junto a los tokens): lima = hoy / actual / mejor; violeta = referencia
     y peor; naranja = estado y atención, Cambios, récord de la semana; gris = contexto. Un cambio toma
     color por su signo con `tone(delta, menosEsMejor)` → `.is-better/.is-worse/.is-flat` (titular,
     tiles del hero, deltas y salto de Tarifa). Nada se colorea por posición (`:first-child`).
   - **Barras a tamaño real**: `fitChart(svg, fn)` + `chartW(svg, def)` (un `ResizeObserver` compartido,
     `fitW`) para `renderHod`, `renderWeek`, `renderSprints`; `renderDia7` también en móvil. Sin `viewBox`
     fijo en el marcado; alto 240. Hod rotula cada 4 h bajo 420 px y acorta «VENTANA DE ORO · N %».
     Al plegar el sidebar se redibujan una vez (`fitW.forEach`). Dia7 móvil escribe «3h42m» (sin espacio).
     Los `aria-label` de `#hod` y `#week` se escriben desde los datos.
   - **Proyectos (D2)**: `#etapas` es la lista única (estado · horas · $ · %; `%` oculto en el iPhone).
     `#dlg` bajo la dona = resumen por **fase** (`p.fases`); los totales de La cinta (`#fasetot`) se
     quitaron. Realce cruzado: `renderMesa._hotEt(nm)` (segmento ↔ fila, con el centro reactivo) y
     `_hotFase(f)` (fila de fase ↔ sus segmentos). iPhone: las fases completas arrancan plegadas
     (`button.ephase[aria-expanded]`, estado en `renderMesa._phOpen`, `.erow.folded`).
   - **Historial**: en el iPhone solo las 3 bodas más recientes (`tr.old` + `#histMore`, `histAll`).
     *Carrera de todas*: curvas de contexto con `ctxCol(r)` (rampa `--ghost`→`--mut`, opacidad .8–1,
     >=3:1), rótulo con el primer nombre al final de cada curva (`.rctx`, separación mínima 12 px y línea
     fina si se desplaza); la leyenda son `<button aria-pressed>`.
   - **Táctil (M1)**: capa al final del `<style>` con `@media (pointer:coarse),(max-width:640px)`:
     controles a 36–48 px visibles y `::after` invisible hasta 44 px. La tabbar pinta su pastilla en
     `a::before` (la celda entera, 52 px, es el área táctil). Clips de La cinta <24 px: sin `tabindex`
     ni tooltip táctil. `html.mini` (ventana flotante) queda fuera.
   - **Cabecera fija bajo 1024 px (M2)**: `.top` sticky; pasado el hero (`html.in-sec`, lo pone
     `setSec`) la miga `.crumb` reemplaza a la marca.
   - **Otros**: `.aip` en dos filas y etiquetas cortas (`.l .lg/.sh`) bajo 640 px; `#fab`/`#sMini` en
     reposo muestran ▶ y su `aria-label` dice el estado; con `#focus` a la vista (>=60 %)
     `html.sprint-card-in-view` pasa `.spr-go` a contorno; con alto <=820 px el sprint del sidebar va en
     una fila; *Horas por día* `pt=30` y escala `max(meta, récord)×1,1`; «Etapa activa» vacía dice
     «Sin etapa» y abre el destino del sprint (`[data-goto="dest"]`).
   - **Duraciones (S3)**: exactas de un día, una sesión o un total → `4h 14m` (`fmtHM`); agregados y
     comparaciones → decimal `20,3 h`; menos de 6 min → `N min` (`fmtDur`, un decimal fijo, en Etapas y
     el resumen por fase). Una tarjeta, un formato. El `′` queda solo en los esquemas del sprint.
4. **`Sprint`** — tarjeta de enfoque (§5). Justo después, el módulo **sprint compacto** (7-nov-2026,
   solo si `!MINI`): reacomoda los nodos reales de `#focus` (mismos ids y listeners) dentro de
   tres ventanas emergentes `.sx-pop` — esquema (`#fMode`, `#fPlan`, `#fAdj`, `#fEdit`), destino
   (`#fPick`) y ⋯ (`#fCut`, `#fDrop`) — y les pone disparadores (`.sx-chip`, `.sx-destbtn`, `.sx-more`)
   cuyos textos y visibilidad sigue un `MutationObserver` (los `hidden` que pone `paint()`). Clase
   `.focuscard.sx`. **La ventana flotante (`?mini=1`) no se toca**: su CSS depende de
   `#focus>div:nth-child(1|2)` y `.fact`, que se conservan en el HTML.
   **Acomodo (reacomodo B, 7-nov-2026):** cuadrícula de 12 columnas (capa «REACOMODO DE TARJETAS» al
   final del `<style>`, con `@container wrap` ≥931 / ≤930 y `@media` ≤640). `.hoy` = `#focus`,
   `.cifras` (envuelve `#tilesRow` y `#miniRow`, que van con `display:contents`), `.dia7card`,
   `.plan`. `#aipBox` vive en `.adn` entre *Duración* y `#anatCard`. Ojo: esa capa usa selectores
   simples y depende de ir **al final** de la hoja principal (no en `<style id="fonts">`).
5. **Navegación + tema**
   - **Sidebar `#side`** (≥1024 px; plegado = `html.side-closed`, guardado en `scSide`). Sin
     preferencia guardada, arranca desplegado desde 1280 px. El pre-script del `<head>` pone la
     clase antes de pintar, así no parpadea.
   - **Marca = icono de la app.** El símbolo `#i-mark` (tres pistas de timeline + playhead
     `--sun`) es la fuente. `icon-180/192/512.png` (apple-touch-icon, favicon y `manifest.json`)
     son ese mismo dibujo sobre tesela OLED `#050506` con vidrio y halo lima, a ancho completo
     (iOS/macOS redondean las esquinas). Si cambia la marca, se regeneran los PNG (y se copian a
     `cloud/` a mano: `sync-cloud.sh` no los porta). `server.py` los sirve por lista blanca.
   - **`renderSide(M)`** pinta el saludo, el dato vivo de cada sección y "En la mesa" (anillo de
     avance + segmentos por etapa). Tocar una boda llama a `renderMesa._select`.
   - **Espejo del sprint:** un `MutationObserver` sobre `#tcode`, `#focus`, `#focusBtn` y la etapa
     copia lo que pinta la tarjeta de Hoy. Su botón hace `click()` en el real, así que no hay
     lógica duplicada. El anillo del riel y el del botón móvil (`.dock .fab`) usan el bloque de
     `scSprint`; tocar el anillo lleva a la tarjeta.
   - **Scroll-spy** (IntersectionObserver sobre `.hero`/`.sec`): marca `nav a` (sidebar y
     tabbar), mueve la pastilla `#sInd`, actualiza la barra superior `.crumb` y pone `--amb1`
     (luz ambiente, propiedad `@property` con transición).
   - **Tema** en `scTheme` (`'light'` = claro, `''` = oscuro elegido, sin clave = **Auto**). El pre-script del
     `<head>` pone `html.thm-auto` y sigue `prefers-color-scheme`. `#thmBtn` recorre Auto → Claro → Oscuro → Auto
     (icono ◐ `#i-auto` en Auto). `thmApply()` aplica, actualiza `aria-label`/`data-tip` y escucha en vivo
     `THM_SYS` (`change`) y `storage` (ventana mini). Si cambia el tema: `renderAll` (no en mini) + `applyGlow()`, y
     `<meta name="theme-color">` pasa a `#f0eee9` / `#050506` (12-nov).
   - **Identidad A (capa CSS al final del `<style>`):**
     - El grano (`--grain`, ruido generado en un canvas) vive en `.amb::after` y en el `::before`
       de `.card`, `.m` y el sidebar; nunca encima de los datos.
     - Intensidad del grano: una perilla, **`--grain-k`** (0,5 desde el 30-oct = mitad de lo original),
       que multiplica la opacidad por tema (`--grain-o` fondo 0,55/0,45 · `--grain-c` materiales 0,42/0,32).
     - Los halos de los SVG son filtros del sprite (`fxGlow` barras señaladas `.glw`, `fxGlowL`
       la curva, `fxGlowD` el donut). Las barras usan degradados compartidos (`gfill()` →
       `#gSun/#gVio/#gNar`). La opacidad de su base es **`--bar-fade`**: 0,42 en oscuro y 0,61 en claro
       (velo −33 %, 3-nov-2026).
     - Heatmap «Intensidad diaria»: `--h1…--h5` por tema. En claro va de lima pálido a oliva-lima
       vivo (`#dae7b7 → #799100`), sin llegar a oscuro, más un halo en `.s5` (3-nov-2026).
     - Una sola perilla: **`--glow`** (0,72 oscuro, −28 % vs la maqueta; 0,3 claro).
       `applyGlow()` la lleva a los `feFuncA[data-g]`.
     - Las rejillas responden al ancho real del contenido con container queries sobre `.wrap`
       (con sidebar ya no basta el viewport).
     - Rendimiento:
       - Nada se mueve en bucle: la luz ambiente está quieta.
       - El cambio de color por sección funde dos capas (`.amb .o1`) solo por opacidad, en la GPU.
       - El grano son puntos claros y oscuros con alfa, sin `mix-blend-mode`.
       - Los halos se encienden al terminar la entrada (`.settled`), así no se recalculan
         cuadro a cuadro.
       - Donut: el halo va en un solo grupo (`#donut .dsegs`), no en cada segmento, y se apaga
         mientras gira (`#donut.swirl`, se quita al acabar las animaciones). Así, al cambiar de
         boda ya entrada no se recalculan 12 desenfoques por cuadro: el ráster del cambio bajó
         de ~1,9 s a ~0,2 s (Chromium por CPU; en WebKit los filtros SVG van por CPU).
       - Lo que late en bucle (etapa en curso del sidebar, `.wsegs i.l::after`) funde opacidad;
         animar `background` repintaba el sidebar en cada cuadro.
       - `fitLabels` (nombres de la cinta) escribe, lee y escribe en pasadas separadas: un solo
         layout, no uno por clip.
       - Al plegar el sidebar (`html.side-anim`), la Carrera y el salto se redibujan una sola
         vez al final.
     - Duraciones de entrada: piezas 520 ms, cascada 32 ms, curva 950 ms, donut 600 ms.
6. **Reveal** — cada pieza (hijos de `.hero`/`.sec` y de las rejillas) es una unidad `.rv`.
   Entra con WAAPI (no CSS, para no pisar los `transform` de hover) al cruzar el 8 % inferior,
   en cascada; se **rearma al salir del todo** y reentra desde la dirección del scroll (`.up`).
   `.in` dispara las transiciones internas (`.in .gbar`, `.in .heat .cell`…); `.settled` llega a
   los 1,6 s. Paneles-lista (`LIST_ROWS`): la tarjeta hace fade y sus filas entran con `cascade`
   (izquierda → derecha). Ganchos: `__playRace`/`__resetRace`, `__swirlDonut`.
   ⚠️ Si la tarjeta misma lleva la clase del componente (`.card.anat`) usa `.anat.in …`, no `.in .anat …`.
7. **Boot** — pinta al instante la **última lectura viva guardada** en este navegador
   (`localStorage scLastData`); solo si no hay (primera vez, o iOS la borró) usa el snapshot
   embebido. Luego `loadLive()`: en la nube (`*.pages.dev`) pide primero `/api/edicion`, en
   local `/api/data`; el otro de respaldo. Si llega el **mismo `generatedAt`** que ya está
   pintado, no se redibuja nada: solo se enciende EN VIVO (`renderChrome`). Cada lectura viva
   se guarda en `scLastData`. Marcas para medir: `performance.getEntriesByType('mark')` →
   `hub:inicial`, `hub:vivo`, `hub:vivo-igual`, `hub:reacceso`. Refresca **siempre al volver a
   primer plano** (`visibilitychange` + `pageshow` de la caché de páginas; como mucho uno cada
   30 s) y, a la vista, cada 10 min si los datos tienen > 5 min. ↻ = `fresh` (local: extracción
   síncrona; nube: relee KV).
   **Sello honesto (9-nov-2026):** EN VIVO · hora = la última lectura llegó bien. GUARDADO · hora
   (punto naranja; en móvil solo punto + hora) = lo pintado son los datos guardados en el aparato:
   al abrir mientras llega la lectura, o porque el refresco falló (sin red, Access…). Si la
   lectura no es de hoy se antepone el día (`8 NOV 18:13`). SNAPSHOT = el embebido de julio.
   **Access caducado:** el fetch va con `redirect:'manual'`; si `/api/edicion` responde con el
   302 de Cloudflare Access (`opaqueredirect`, o 401/403), la página se recarga sola
   (`reloginIfExpired`, máx. una vez cada 2 min vía `sessionStorage hubAuthReload`): es lo mismo
   que matar y reabrir la PWA → pasa por el login y vuelve con datos. Antes ese fallo era
   silencioso y el iPhone se quedaba con datos viejos diciendo EN VIVO.
   **Fuentes**: el alfabeto latino de Archivo, Inter y JetBrains Mono se sirve desde el propio
   sitio (`/fonts/*-latin-v1.woff2`, mismos archivos de Google Fonts, OFL) con `preload`; los
   demás alfabetos siguen apuntando a fonts.gstatic.com y solo se bajan si aparecen. Caché de un
   año (`cloud/_headers`; local, `server.py`): si se cambian, **renombrar** (`-v2`).

**Interfaz viva** (`@media(hover:hover)`, tras `.settled`): la barra bajo el cursor crece y el
resto se atenúa (`.fx` en el `<svg>` + `.hot` en la marca); el centro del donut muestra etapa ·
horas · $ · % al pasar por un segmento. Presión sutil (`:active`) en botones, filas y navegación
—fuera del gate de hover para que también anime al tocar en el iPhone.

Todo respeta `prefers-reduced-motion`. Animaciones solo con transform/opacity.

### 4.x Modo embebido — tarjeta para Notion (`/embed`, publicado 10-nov-2026)
- **Activación:** ruta `/embed` o parámetro `?embed=<tarjeta>` → clase `html.embed` (script del `<head>`,
  que también fija el tema). **Tarjetas** (`EMB_CARDS`: selector, si es de una boda, nombre, render):
  `donut` (por defecto), `etapas` (`#etapasCard`), `cinta` (`#cintaCard`) → de una boda, datos recortados;
  `dia7` (`#dia7Card`), `intensidad` (`#heatCard`), `tarifa-hora|escena|eficiencia|salto`
  (`#dineroRow>.card:nth-child(1..4)`) → del tablero entero (`EMB_SCOPE='todo'`, `boda=todo` en el enlace).
- **Cómo se aísla:** la tarjeta NO se mueve: `embMark()` le pone `.embtarget` y `.embpath` a sus contenedores
  (CSS: `display:contents` en el camino, `display:none` a todo lo demás). `renderEmbed` pinta con el render de
  la tarjeta, la marca y la vuelve a pintar ya visible (las gráficas miden su ancho); `after` (salto de Tarifa:
  `renderTarifa._build`) redibuja lo que se rehace oculto. Repinta al cambiar el tamaño del recuadro.
- **Botones:** `embDecorate()` (al final de `renderAll` y en `renderEmbed`) añade `</>` + sol/luna a la
  cabecera `.cl` de cada tarjeta de `EMB_CARDS` (y un `.u.embnm` con la boda en las de boda).
- **JS:** `EMBED` junto a `MINI`. `Sprint` es un stub (`{update(){}}`): ni sincronía, ni `/api/session`,
  ni `/api/close`. Se saltan el sprint compacto, el sidebar, la navegación y el *reveal*.
  `bootRender` recorta el payload con `embedSlice(P, boda)` (misma lógica que `functions/embed/data.js`;
  `embSlug` = `slug` de `deriveModel`) y llama `renderEmbed` → `renderMesa` + `_select(boda)`.
  Mensajes en la tarjeta (`.embmsg`): Cargando… · No encuentro esta boda · aún sin horas medidas ·
  Enlace no válido (403) · Sin conexión.
- **Datos:** en la nube solo `/embed/data?boda&k` (nunca `/api/edicion`, que está tras Access, ni el
  re-login); en el Mac `/api/data`. Refresco igual que el dashboard (al volver a primer plano, c/10 min).
- **Clave:** `k = HMAC-SHA256(EMBED_SECRET, "embed:"+boda)` en hex, 20 caracteres (`boda=todo` para las tarjetas del tablero); `/api/embed-link` la da
  (nube: `functions/api/embed-link.js`; Mac: `server.py` `embed_link()` con `.embed-secret` o la variable
  `EMBED_SECRET`; mismo valor en los dos lados o los enlaces del Mac no abrirán).
  **Rotada el 18-dic-2026** (P7): clave nueva en `.embed-secret` y en Pages (variable cifrada; se aplica
  al redesplegar: reintento del último despliegue de producción). Las tarjetas pegadas en Notion se
  actualizaron por la API (PATCH del bloque `embed` con la clave nueva); las de `/embed/plantilla` no
  llevan clave. Cómo repetirlo: generar clave → Pages → redesplegar → `.embed-secret` → reiniciar el server →
  buscar los bloques `embed` con `hub-edicion` en las páginas de bodas y del Hub y cambiarles la `k`.
- **Botón `</>`** (`.cardbtn.embbtn[data-embed="donut"]`, solo dashboard): clic delegado → `embLink(card, boda)`
  (cacheado) → portapapeles con `ClipboardItem` + promesa (Safari exige copiar dentro del clic) → `toast()`
  (`.htoast`). Fallo → `prompt` con el enlace. Para otra tarjeta: botón con `data-embed="<tarjeta>"` +
  soporte en el modo embebido.
- **En Notion, la tarjeta al lado de la tabla:** Notion mete «Tracking de Edición» dentro de columnas. Desde
  el 11-nov `server.py` busca esa tabla con `iter_child_databases` (entra en columnas, toggles…); antes solo
  miraba el primer nivel y la boda se quedaba sin etapas y desaparecía del tablero.
- **Aspecto:** se funde con Notion: `--embbg` (#191919 oscuro / #FFFFFF claro) en html, body y tarjeta;
  sin borde, radio, sombra, grano ni halo de la dona; `color-scheme` dark/light (evita esquinas opacas).
- **Interruptor general** (`tema`, `#temaCard`, `nodata`: no carga datos ni pide clave): Claro | Oscuro (`.rmode`)
  → `scEmbedTheme` + borra `scEmbedTheme:*` + `scEmbedThemeAt`; las demás tarjetas escuchan `storage`
  (`scEmbedThemeAt`) y aplican. Su `</>` (`.embtop`) va junto al botón de tema de la barra superior.
  Botones solo con símbolo (sol · luna · `#i-auto`; nombre en `aria-label`/`title`, 12-nov).
  **Auto** (12-nov, `data-t="auto"`, icono `#i-auto`): borra también `scEmbedTheme`; sin tema guardado cada tarjeta
  sigue `prefers-color-scheme` y escucha su `change` (`SYS_LIGHT`; regla única en `embWantedLight()`: tarjeta >
  general > `&tema=` > sistema). Lo aprovecha el atajo «Modo oscuro» del iPhone (`docs/atajo-modo-oscuro.md`).
- **Sol/luna** (`.cardbtn.embthm`, solo embebida; guarda solo el de ESA tarjeta en `scEmbedTheme:<tarjeta>:<boda>`): va pegado al final del título (la esquina superior derecha es de la barra «···» de Notion); alterna `data-theme`, guarda `scEmbedTheme`, `applyGlow()` y
  `renderEmbed(M)`. El script del `<head>` lo lee antes de pintar: `scEmbedTheme` > `&tema=` > sistema.
- **Sin scroll propio (11-nov):** el navegador solo pasa la rueda / los dos dedos a la página padre (Notion) si
  nada dentro del iframe puede desplazarse, y `overscroll-behavior:contain` lo corta siempre. Por eso en modo
  embebido: html/body `overflow:hidden`; `.embtarget` y `#embBox` `overflow:clip` (fallback `hidden`), SIN
  `overscroll-behavior`; `.heatwrap` `overflow:hidden` (renderHeat sigue fijando `scrollLeft` al final).
  Lo que no cabe se corta: `embCut()` pone `.embcut` (máscara, 36 px de desvanecido abajo) si
  `scrollHeight > clientHeight`; se llama en `renderEmbed`, tras `fonts.ready` y al asentarse. Nunca añadir
  `overflow:auto|scroll` ni listeners de `wheel`/`touchmove` con `preventDefault` en lo que se ve embebido.
  Probado con una página larga con las 10 tarjetas en iframes de otro origen y rueda real (700×360, 320×220
  claro, 760×180): la página baja en todas. **Trampa al probar en el panel oculto:** tras `scrollTo` por código
  el panel no repinta y la rueda cae en el iframe que había antes en ese punto → hacer una captura antes.

## 5. Sprint de enfoque (registro de sesiones)

- **Front (`Sprint`)**: destino (etapa · escena · tipo), esquemas (Mediana, Pomodoro 25/5 con
  largo de 15 cada 4, 52/17, 90/20, Libre, Propio), ciclos foco → descanso. Solo los bloques de
  **foco** se registran. Reloj con hora real de inicio; duración **redondeada al minuto**
  (≥ 30 s sube), Fin = Inicio + duración; < 30 s no se registra. Rechazo de Notion o server.py
  sin responder → queda pendiente en el dispositivo (`scSprintPend`, **lista**; reintentar /
  descartar), nunca se pierde; lo que falló por no llegar al server (`net:true`) se reenvía solo
  en cuanto `pull()` vuelve a contestar. **Sin internet, en el Mac, ni eso: ver §5.2.**
- **Sesión atorada** (7-dic-2026; p. ej. un sprint olvidado de más de 8 h, que Notion rechaza): la
  tarjeta y el aviso del popover muestran inicio → fin y duración, con **Ajustar hora de fin**
  (eliges la hora real, mismo inicio, máx. 8 h; el día es el del inicio o el siguiente si queda antes;
  `SprintCmd('pend-fin:<ms>')`) y **Descartar sesión** (`pend-drop`, no se registra nada). En ambos
  casos la original se **archiva**, nunca se borra: `POST /api/session-archive` → `.sesiones-descartadas.json`
  en el Mac (`{item,label,motivo:'descartada'|'ajustada',at}`; fuera de git); si el server no
  responde, en `localStorage.scSprintPendArch` (últimas 100).
- **Petición** `POST /api/session`: `{id, db, stageId, escena, inicio, fin, tipo, ronda}` con
  fechas ISO **con zona horaria**.
- **Validación** (`validate_session` + `target_error`, igual en `session.js`): 1 min–8 h, tipo
  Edición/Gestión, y lista blanca: `db` = una `sessionDb` del tablero, `stageId` su etapa,
  `escena` una de sus escenas. Dedup por `id`.
- **Escritura** (`create_session`, igual al registro manual): título "Sesión", Inicio, Fin,
  Tipo, Escena y **Total** → fila *Edición*/*Gestión* de la DB "Tiempo total" de la etapa.
  Se niega a escribir en una DB sin Inicio/Fin.
- **Estados** (`set_in_progress`): etapa/escena ⚪️ o vacía → 🔵 y llena su fecha de inicio vacía
  (etapa: "Del → Al", solo día; escena: "Inicio", con hora). Nunca retrocede. En la UI los estados
  se muestran como palabras agrupadas, sin emojis.
- **Nube**: con el secreto `NOTION_TOKEN` en Pages escribe directo; sin él (o si Notion falla)
  deja `edicion:pending:<id>` y `publish.py` lo crea en la siguiente corrida (≤ 30 min).
- **Cerrar al terminar** (escalera Pausa · Escena · Etapa, `run.cerrar`; vuelve a *Pausa* en cada
  bloque): al terminar, `queueClose()` guarda el cierre en `scSprintClose` con **8 s de gracia**
  (Deshacer) y lo envía `POST /api/close` `{id, db, stageId, escena, cerrar, fin}`. Lo envía el
  cliente que terminó (el otro solo si aquel desapareció, +6 s). `validate_close` + la misma lista
  blanca (`target_error`); dedup por `id`. **`set_done`**: Estado → 🟢 (nunca toca algo ya 🟢) y
  fecha de fin vacía — escena "Fin" (con hora), etapa final de "Del → Al" (si no tenía inicio,
  el mismo día). *Etapa* cierra escena + etapa. En la nube `functions/api/close.js` hace lo mismo
  o deja `edicion:pending-close:<id>` (lo aplica `drain_pending`). Hasta que el tablero se
  reconstruye, los ids cerrados (`scSprintClosed`, 30 min) se marcan terminados en el selector y
  el destino salta a la siguiente escena abierta o a la siguiente etapa de esa boda (por `orden`).
- **Finalizar sin bloque en marcha** (botones *Finalizar la escena «…»* y *Finalizar la etapa «…»*,
  en la ventana y en el popover del reloj, comandos `close-escena` / `close-etapa`): mismo camino
  (`queueClose`, 8 s para deshacer) con `ultima: true`. La fecha de fin **no es la del clic**: el
  servidor (`last_session_end`, y `lastSessionEnd` en `close.js`) busca en Notion el *Fin* más
  reciente de la DB de Sesiones (solo las de esa escena, si se cierra la escena) y usa ese; la hora
  del clic queda de respaldo si no hay sesiones. Se calcula una vez (`step["fin"]`) y la respuesta
  la devuelve (`fin`) para el aviso «cerrada en Notion (fin: …)».

### 5.2 Cola sin internet (`server.py`, nov-2026)
- **Todo envío pasa por la cola**: `POST /api/session` y `/api/close` validan y comprueban la lista
  blanca como siempre, y `_via_outbox` lo apunta en `.outbox.json` (`outbox_add`, escritura atómica
  con fsync) ANTES de tocar Notion; luego `outbox_flush(until=id)` sube la cola en orden hasta él.
  Respuestas: subido → igual que antes (`{ok,url,moved}` / `{ok,closed}`); sin red → `{ok, queued,
  local, pending}` (la tarjeta: *✓ Guardada en el Mac…*); rechazo 4xx al primer intento → sale de la
  cola y 502 como antes (Reintentar/Descartar, porque no es la red). Mismo `id` en cola → `queued`.
- **Entrada**: `{kind: session|close, id, item, label, at, tries, err, perm, next, step}`. `label` lo
  manda la página (campo extra del POST, se quita antes de validar). Sale de la cola solo tras la
  respuesta OK de Notion; entonces queda en `_session_done`/`_close_done` (dedup por id).
- **Orden y reintento**: FIFO. Un fallo pasajero (`is_transient`: sin red, timeout, 429, 5xx, sin
  token) corta la ronda (lo de detrás esperaría igual, y una sesión debe llegar antes que el cierre
  de su escena: si no, `set_in_progress` la devolvería a 🔵). Un rechazo (4xx) marca `perm`, se
  aparta (reintento cada 15 min, nunca se borra solo) y la ronda sigue. Hilo `_outbox_loop`: cada
  30 s si hay algo (backoff por entrada 30 s × intentos, máx. 120 s); `POST /api/outbox/flush`
  (`outbox_poke`) lo despierta y fuerza. Lo llama la app del reloj: **NWPathMonitor** al pasar la red
  a `.satisfied` (+2 s), `NSWorkspace.didWakeNotification` (+8 s) y *Subir ahora*.
- **Modo cola en `notion()`** (`_notion_opts.fast`, solo el hilo que sube): timeout 8 s y un solo
  reintento de red (sin internet falla en ~1 s, antes ~30 s de backoff); el `POST /pages` que crea
  la sesión no se reintenta ante red/5xx (pudo crearse igual).
- **Idempotencia (`step`)**: `create_session(item, step, save_step)` guarda `posting` antes del POST
  y `page` después; si un envío quedó en `posting` sin `page` (corte justo al crear), el siguiente
  busca en la DB una sesión con el mismo Inicio y Fin (`find_session_page`, ±1 min) antes de crear.
  Con `page`, solo rehace los estados (`status`/`moved`). `close_targets` guarda `did`/`closed`
  (`set_done` ya es idempotente). Sin `step` (`publish.py`) funcionan como antes.
- **Aviso**: `outbox_summary()` = `{n, items:[{kind,label,mins,cerrar,at,err,perm}], sent:{at,n}}`
  (`sent` = última subida diferida; agrupa las de 10 min). Va en `GET /api/outbox` y dentro de
  `/api/sprint-state` (`outbox`). Tarjeta: línea en `#fPend` (*↑ Guardado en el Mac: N sesiones (X
  min) y M cierres…* / *✓ Subido a Notion a las HH:MM*, 1 h). Reloj: en reposo icono
  `icloud.and.arrow.up` + número; menú: «Guardado en el Mac: …», «Subir ahora», «⚠︎ Notion
  rechazó…», «✓ Subido a Notion a las HH:MM» (12 h).
- **Probar sin Notion ni el sprint real** (lo que se hizo): copia de `server.py`+`index.html`+
  `.cache.json` en el scratchpad y un arrancador que parchea `urllib.request.urlopen` (Notion
  simulado; un archivo `offline` lanza `URLError`, `cut_post` corta tras crear, `reject` da 400),
  `get_token`, `_refresh_in_background`, en el puerto 4611. App: build `-D DUMP_MENU` en un bundle
  `com.jordi.hub-sprint.prueba` (ejecutable `SprintTest`, `hkOff`/`loginSetup`/`panelVisible` en sus
  defaults) con `HUB_BASE=http://localhost:4611 HUB_PICK="wait:8,red"` (`red` = como si volviera la
  red; el dump imprime el icono y el título de la barra).

### 5.1 Ventana flotante del Mac (`mac/SprintFlotante/`)
- **Por qué nativa:** la web app del Mac es de Safari, que no tiene *Document Picture-in-Picture*
  (solo PiP de video, sin controles). La app es un `NSPanel` (`.floating`, `.nonactivatingPanel`,
  `canJoinAllSpaces` + `fullScreenAuxiliary`) con un `WKWebView` que carga
  **`http://localhost:4599/?mini=1`**: el MISMO `index.html`, nada reimplementado. Sin Dock
  (`LSUIElement`), esquema de URL **`hubsprint://`** (el botón ⤢ navega a `hubsprint://open`).
  Arrastre: franja superior de 48 px (menos los 84 px de botones a la derecha, y salvo donde la
  página señala un control, como el menú del esquema) y cualquier zona sin controles → `performDrag`. Para saber qué hay bajo el ratón, la vista nativa tiene su
  propio `NSTrackingArea` (`.activeAlways`: el panel casi nunca es key y WebKit no reporta el
  hover ahí) y en cada `mouseMoved` pregunta `window.__hubDragAt(x,y)` (nada de
  `button,a,input,select,…,.fcut,.fmode,.fpick,.fedit`, ni el reloj en reposo, que abre Ajustar).
  Nivel: `.floating` o, en la pestaña *Ventana y barra → En el escritorio*, `desktopIconWindow + 1` (`.stationary`).
  Puente JS → nativo: `webkit.messageHandlers.hub.postMessage('dashboard'|'close'|{k:'state',…})`
  — `close` y ⌘W **ocultan** (`orderOut`); la app sigue viva en la barra de menús.
- **Barra de menús** (`NSStatusItem`): cada 1 s lee `GET /api/sprint-state` (sin `?from=mini`:
  no es latido) y pinta el reloj con los mismos datos que la tarjeta (`scSprint.start/target`,
  `scSprintBrk.start/secs`, `scSprintPend`, `scSprintClose`). **Popover** (24-nov-2026, PR #9;
  antes era un `NSMenu`): el clic en el reloj abre un `NSPopover` con SwiftUI (`SprintPopover`,
  `NSHostingController` con `sizingOptions = .preferredContentSize`, apariencia oscura): logo del Hub
  (`HubLogo` = el dibujo de `HubIcon` a 24 pt), barra de pestañas con iconos (`PopTab`: *Sprint*,
  *Ventana y barra*, *Detector*, *Sonidos*, *Atajos*; la activa en lima `#d9ed2f`), secciones con
  título en versalitas y tarjetas (`PopSection`/`Card`), chips (`Chip`/`ChipGrid`), interruptores
  (`HubSwitch`) y abajo *Abrir dashboard* / *Salir*. Pestaña *Sprint*: tarjeta del bloque (`hero()`:
  estado, etapa · escena, reloj a la derecha y un **playhead** que avanza hacia la meta; naranja en
  tiempo extra, violeta en el descanso), botones (`popActions()`, con el atajo global al lado),
  *Próximo bloque* (`pickKinds()`) y *Avisos* (`notices()`). Las mismas funciones alimentan la vista y
  la prueba `DUMP_MENU`. Se refresca con `PopModel.bump()` (cada segundo con el popover abierto y tras
  cada cambio). **Cierre:** `behavior = .applicationDefined`; lo cierran un clic fuera (monitores
  global y local de `mouseDown`, salvo en el propio reloj o en la lista), Esc (monitor local de
  teclado), otra app al frente (`didResignActive`) o *Abrir dashboard*. **Anclaje:** si el reloj
  cambia de ancho con el popover abierto (p. ej. «Ahora no» quita «¿Iniciar?»), la ventanita del
  status item avisa `didMove`/`didResize` y `reanchorPopover()` vuelve a llamar `show(relativeTo:)`,
  que solo lo mueve bajo el icono (la lista de al lado es ventana hija y lo sigue). Al abrir, la app se activa
  (para que Esc llegue) y al cerrar vuelve al frente la que estaba (`prevApp`). Elegir **no** lo
  cierra. Las
  acciones **no se reimplementan**: `callAsyncJavaScript` → `window.SprintCmd(c)` en la página
  mini aunque esté oculta, que primero hace `pull()` y luego ejecuta (`finish` /
  `finish-escena` / `finish-etapa` / `discard` / `endcycle` / `start` / `undo`; devuelve
  `'ok'` o por qué no). La página manda `{k:'state', dest, note, pick, etapas, etapa, escenas,
  escena, tipos, tipo, pickModo, modos, modo}` (destino propuesto, último aviso, las listas de
  `#fTarget`/`#fScene` tal cual —cada opción `{v, t, g}` con `g` = su `optgroup`— y los esquemas
  de `SCHEMES` con su `TAG`; `tipos` = los dos botones de `#fTipo`) desde `paint()` y `remember()`.
  **Etapa / Escena** (nov-2026): filas de *Próximo bloque* en reposo y en el descanso (`pick` =
  sin bloque y con etapas; con bloque no salen, como en la ventana: `run` fija db/escena del
  registro). Al **pasar el cursor** por la fila se abre su lista al lado del popover, como un
  submenú (`SubList` en un `SubPanel` sin bordes, hijo de la ventana del popover, que no toma el
  foco y acepta el primer clic): grupos de la página, ✓ en la actual, a la izquierda del popover
  (a la derecha si no cabe) con la primera fila a la altura de la de Etapa/Escena. Se cierra 0,4 s
  después de sacar el cursor de la fila y de la lista (`closeSubSoon`), al cambiar de pestaña o al
  cerrar el popover. Elegir marca ya la opción (`pickOverride`, se descarta si la página no la
  acepta o al llegar su `state`). Elegir = `SprintCmd('etapa:<db>'|'escena:<id>')`: pone el valor en el
  `<select>` y dispara `change` (mismo `fillScenes`/`remember` → `scSprintDest` → sync); con
  bloque devuelve `running`. **Actualizar desde Notion** (2-dic-2026): botón de la pestaña Sprint sin
  bloque en marcha → `SprintCmd('refresh')` → `loadLive(false, {boda: wid, etapa: stageId})` (`/api/data?boda=&etapa=`:
  solo la etapa elegida; un proyecto, entero; espera si hay otra carga). El `state` lleva `refreshing` (título «Actualizando…»).
  **Proyecto** (25-nov-2026, PR #11): fila arriba de Etapa, con las
  mismas reglas y la misma lista al pasar el cursor. Etapa solo lista las del proyecto elegido, con
  su nombre corto. Por defecto el proyecto es el de la etapa elegida; al cambiarlo se elige su
  primera etapa (la última trabajada si hay una en curso; si no, la siguiente por empezar). Con un
  solo proyecto la fila no sale. Para eso `tellNative` (index.html) manda en cada etapa `p`
  (proyecto: la boda, o «Proyecto · Cliente» si es freelance) y `s` (nombre corto); con una página
  vieja sin `p` la app sigue con la lista única de etapas. **Tipo** (3-nov-2026, chips entre Escena y Esquema; mismas reglas que
  Etapa/Escena: reposo y descanso, nunca con bloque): `SprintCmd('tipo:<Edición|Gestión>')` =
  `setTipo` + `remember()` como tocar el botón de `#fTipo` (→ `scSprintDest.tipo` → sync); valor
  desconocido → `unknown`, con bloque `running`. El bloque en marcha conserva su `run.tipo`
  (fijado en `startBlock`), por eso no se cambia a mitad. **Gestión sin escena** (2-dic-2026): los tres caminos
  (botón de `#fTipo`, `tipo:` y `tipo-toggle`/⌃⌥B) pasan por `switchTipo`: al entrar a Gestión guarda la
  escena elegida en `scSprintDest.edEsc` (`{db, escena}`, se sincroniza) y deja «Sin escena»; al volver a
  Edición la restaura si sigue abierta en esa etapa (si no, `proposeScene`). Una escena elegida a mano
  estando en Gestión se respeta. En Gestión, cambiar de etapa también sale «Sin escena» y la propuesta
  queda en `edEsc`. **Esquema** (chips en 2 columnas) solo en reposo (`pickModo` = sin bloque ni
  descanso): `SprintCmd('modo:<k>')` = `setMode(k)` como el botón (reinicia el ciclo; `custom`
  usa `mode.custom` sin abrir Ajustar); con bloque `running`, en descanso `break`. Genérico en
  `main.swift` (`PICKS`, `can`, `pickKinds`, `choose`). Prueba sin pantalla:
  `swiftc -D DUMP_MENU` imprime el contenido del popover (y con `HUB_SNAPSHOT_POPOVER=/ruta.png`
  guarda su captura y la de la lista de Etapa, `-etapa.png`) y ejecuta `HUB_PICK="modo:pomo,proyecto:<nombre>,etapa:<db>,tipo:Gestión,…"` por
  `send` (no va en la build de `build.sh`). Al abrir el popover la app pide `SprintCmd('sync')` (oculta, la
  página no hace `pull()` sola). `scSprintDest.escena`: `''` = «Sin escena» elegida a propósito
  (se respeta en esa etapa), `null` = proponer (la recordada / última sesión / primera abierta). Oculta, la página recibe `window.__hubShown=false` (también
  como `WKUserScript` para recargas): no hace latido. En modo mini la página **nunca** pone su tono de
  meta (`chimeOnce` calla si `MINI`): el aviso lo da siempre la app (`Sounds.play("goal")`,
  visible u oculta) si la meta/descanso se cumplió hace < 15 s. Login item con `SMAppService.mainApp`
  (se registra en el primer arranque). Preferencias en `UserDefaults` (`panelVisible`,
  `onDesktop`, `showRemaining`, `hk*`, `snd.*`). `HUB_BASE=http://localhost:4611` apunta la app a otro server
  (pruebas sin tocar el sprint real).
  Frame recordado (`setFrameAutosaveName`). `./build.sh` compila con `swiftc` (sin Xcode), firma
  ad-hoc, instala en `~/Applications` y registra el esquema. `HUB_SNAPSHOT=/ruta.png` (vía
  `open --env`) guarda una captura del contenido al cargar (para pruebas).
- **Atajos globales** (`HotKey` + `registerHotKeys` en `main.swift`): Carbon
  `RegisterEventHotKey` + `InstallEventHandler(kEventHotKeyPressed)` — global y **sin permiso de
  Accesibilidad** (no es un `CGEventTap`). Dos registros con firma `'SPRT'`: id 1 = tecla
  (por defecto **⌃⌥N**), id 2 = la misma con ⇧ (**⌃⌥⇧N**), id 3 = la misma con ⌘ (**⌃⌥⌘N**,
  `togglePanel()`: `orderFrontRegardless`/`orderOut`, sin activar la app; no se registra si la
  tecla base ya lleva ⌘, posible solo con atajos grabados antes). id 1 *alterna*: manda `finish` y,
  si responde `'no-run'`, `start` (así decide con el estado recién sincronizado por `pull()`,
  no con el último sondeo); id 2 manda `discard`. Mismo camino que el popover (`send(cmd)` →
  `SprintCmd`). Feedback: `Sounds.play(acción)` + el icono de la barra cambia 1,5 s a
  `play`/`checkmark`/`xmark.circle` (`flash` en `render()`); si no aplica, `Sounds.play("error")`.
  **id 4 = Edición ↔ Gestión (⌃⌥B, 6-nov-2026)**: mismos modificadores que la tecla base, tecla B
  (`HotKey.tipoKey`; si la base ya es B, N). `toggleTipo()` → `SprintCmd('tipo-toggle')` (index.html,
  junto a `tipo:`): rota `#fTipo` con `setTipo` + `remember()` + `paint()`; devuelve `'ok:<tipo>'`,
  `'running'` con bloque en marcha (misma regla que Tipo: el bloque conserva su `run.tipo`) o
  `'unknown'`. Aviso: `flash` ahora lleva texto (el reloj muestra 2 s «Edición»/«Gestión» con icono
  `scissors`/`folder`) y suena la acción `tipo` (Pop; 1 toque = Edición, 2 = Gestión); en error,
  `Sounds.play("error")`. En el popover, la fila *Tipo* muestra el atajo a su lado.
  Probar sin pantalla: `HUB_PICK="hotkey:4,…"` en la build `-D DUMP_MENU` ejecuta `hotKey(4)` e
  imprime el título de la barra; `HUB_LOG=1` registra el resultado de cada `RegisterEventHotKey`.
- **Detector de Final Cut** (nov-2026, solo en `main.swift`; sin permisos de Accesibilidad): si Final
  Cut (`com.apple.FinalCut`) o Premiere (prefijo `com.adobe.PremierePro`) está al frente, se usó teclado
  o ratón hace menos de `det.idle` y no hay bloque, cuenta segundos activos. Al cambiar de app se
  pausa; tras `det.snooze` sin editar vuelve a cero. **Aviso A** a los `det.wait`: el reloj dice
  «¿Iniciar?», suena `nudge`, manda `SprintCmd('tipo:Edición')` y el popover gana arriba la tarjeta «Estás
  editando en Final Cut sin timer» con *Iniciar sprint* y *Ahora no*. **Aviso B** tras `det.escalate` activos más: `showPanel()` sin robar el foco
  (`detOpenedPanel`; va encima aunque la ventana esté «En el escritorio»). Si lo ignoras, sigue el
  «¿Iniciar?» sin repetir nada durante `det.snooze` y vuelve a contar de cero. «Ahora no» calla hasta
  cerrar la app vigilada. Iniciar un bloque por cualquier vía apaga el aviso y oculta la ventana si la
  abrió el detector. Al cerrar la última app vigilada con un bloque corriendo: `NSAlert` «Llevas X min.
  ¿Terminar el bloque?» (no sale al apagar el Mac). Un descanso ya vencido cuenta como reposo porque
  `scSprintBrk` sigue guardado hasta empezar otro bloque. Piezas: `struct Detector` (lógica pura, entre
  `DETECTOR-INICIO` y `DETECTOR-FIN`), `detectorTick()` en el sondeo de 1 s, pestaña *Detector* (`DetectorTab`).
  `UserDefaults`: `det.on`, `det.apps` (`fcp`, `premiere`), `det.wait` 120, `det.escalate` 300,
  `det.snooze` 1200, `det.idle` 180 y `snd.nudge` (Purr); todo se cambia en las pestañas *Detector* y
  *Sonidos* del popover. **Probar sin Final Cut:** build `-D DUMP_MENU` en un bundle de prueba contra
  `HUB_BASE=http://localhost:4611`, con `HUB_DET_BUNDLE=com.apple.finder` y `HUB_PICK` con
  `det-front:<bundle>`, `det-quit:<bundle>`, `det-idle:<s>` y `det-mute`; `HUB_DET_ANSWER=terminar`
  contesta el diálogo y `defaults write <id-prueba> det.wait -int 6` acorta los tiempos.
- **Sonidos** (`enum Sounds` + `SonidosTab` en `main.swift`, pestaña *Sonidos*): acciones
  `start` (de serie Tink), `finish` (Hero), `discard` (Funk), `goal` (Glass, meta/descanso), `tipo` (Pop, ⌃⌥B) y
  `error` (aviso del sistema; también cuando falla una acción del popover). Guardado en
  `UserDefaults` `snd.<acción>`: nombre de un sonido (`NSSound(named:)`, lista de
  `/System/Library/Sounds` + `~/Library/Sounds`), `"·sistema"` = `NSSound.beep()` o `""` =
  ninguno; sin clave = el de serie (*Restablecer* borra las claves). Cada acción tiene un
  selector (`Picker` de menú, con la lista leída al abrir la app: `Sounds.installed`); al elegir suena,
  y el botón ▶ la repite.
  Hasta nov-2026 iniciar era Pop; Jordi lo cambió a Tink. El grabador de atajos sigue usando
  `NSSound.beep()` para rechazar una tecla.
  Configurable en la pestaña *Atajos* (presets N/B/P/J/K con ⌃⌥ en chips, *Grabar otro…* con
  un `NSAlert` + monitor local: exige ⌃ y/o ⌥, sin ⇧ ni ⌘, que se reservan; *Sin atajo*).
  `UserDefaults`: `hkCode` (keyCode virtual), `hkMods` (`NSEvent.ModifierFlags`), `hkChar`,
  `hkOff`. Los botones Iniciar/Terminar/Descartar y el interruptor de la ventana muestran el
  atajo a su lado, y la pestaña lista qué hace cada uno (`hotKeyLegend`). Conflictos revisados (oct-2026): Final Cut usa ⌃⌥ con 0–6, C D E F L M R S T
  V y flechas, y ⌃⌥⌘ con dígitos, C, O, S, M, flechas (no N/B/P/J/K) (set JORDISSAN ≈ el de serie); Premiere (perfil de Jordi) y macOS no usan ⌃⌥;
  ⌃⌥ es el prefijo de VoiceOver (solo si está activo). `HUB_LOG=1` (vía `open --env`) registra
  cada atajo en stderr. **Probar:** bundle de prueba con otro bundle id **y otro
  `CFBundleExecutable`** (System Events referencia el proceso por nombre y si no abre el menú
  de la app real), `defaults write <id-prueba> loginSetup -bool true` antes del primer arranque
  (si no se apunta como login item), y disparar con `osascript … key code 45 using {control
  down, option down}` con Finder al frente.
- **Siri / Atajos (URLs de orden):** `application(_:open:)` atiende `hubsprint://start`,
  `hubsprint://finish` y `hubsprint://toggle` con `run(cmd, tries: 30)` — el mismo camino y
  feedback que el atajo (`hotKey` también llama a `run`): `start` solo empieza (`'running'` →
  pitido), `finish` solo termina, `toggle` = ⌃⌥N. Cualquier otro host (`open`) muestra la ventana.
  No trae la ventana al frente. **En frío** macOS entrega la URL *antes* de
  `applicationDidFinishLaunching` (sin `web` ni `panel`; antes eso tumbaba la app): se guarda en
  `earlyURLs` y se atiende al final del arranque; mientras la página carga, `run` reintenta cada
  0,5 s si `SprintCmd` responde `not-ready`/`error`/`busy` (~15 s). Siri = dos Atajos de la app
  Atajos ("Iniciamos", "Terminamos" — "sprint" Siri lo entendía mal y "Nueva sesión" lo capturaba el intent nativo de calendario, que pregunta la fecha; el nombre debe no parecerse a órdenes de serie: acciones *URL* → *Abrir URL*), generados y
  firmados (`shortcuts sign --mode anyone`) por `mac/Siri/make-shortcuts.py`; Jordi los importa
  con doble clic. Se descartó App Intents (necesita el procesado de metadatos de Xcode; la app se
  compila con `swiftc` a pelo) y un endpoint del server (el server no sabe arrancar el sprint:
  la lógica vive en la página). **iPhone no:** en `*.pages.dev` `SYNC_ON` es falso (no hay
  `/api/sprint-state` en la nube), el sprint vive en el `localStorage` de la PWA, e iOS no deja
  que un Atajo abra la PWA (abriría Safari, con otro `localStorage`). **Probar las URLs:** el
  bundle de prueba necesita también **otro esquema** (`hubsprinttest`) y vivir en
  `~/Applications` (Launch Services ignora las apps en carpetas temporales); quitarlo después con
  `lsregister -u` + borrar.
- **`build.sh` fija `-target <arch>-apple-macos13.0`:** sin él `swiftc` apunta a la versión del
  SDK (Command Line Tools de macOS 28 en un Mac con 27.2) y la app no abre (`-10825`).
- **Modo mini (`?mini=1`)**: el `<head>` pone `html.mini` antes de pintar; la tarjeta `#focus`
  se mueve a `<body>` (antes del reveal) y el CSS oculta todo lo demás; `bootRender` solo hace
  `Sprint.update(M)` (sin gráficas). **Desde el 18-nov-2026 usa el sprint compacto del
  dashboard (`.sx`):** vidrio oscuro (o claro según el tema), reloj lima y menús plegables (esquema ▾ en la
  cabecera, destino ▾ junto al reloj y ⋯ junto al botón), con el mismo espaciado de la tarjeta (relleno
  14/18 px, cabecera de 32 px, 16 px alrededor del reloj). **La ventana mide lo que la tarjeta:** un
  `ResizeObserver` en modo mini manda `{k:'height', h}` y la app fija ese alto (`fitHeight`: conserva el
  borde de arriba y bloquea el alto con `minSize`/`maxSize`; el ancho sigue libre). Con un menú abierto
  manda el alto de la hoja + 68 px, así la ventana crece mientras está abierto; al mostrar la ventana la
  app llama `window.__hubFit()`. Los menús se abren como hoja fija bajo la cabecera. Desde 560 px de
  ancho reloj, destino y botón van en una fila (la misma `@container sx` del dashboard); < 380 px de ancho
  se oculta el título. Ancho mínimo: 240 px. El acomodo anterior (tarjeta lima en tres zonas) está en
  `docs/historico/index.pre-ventana-sx.2026-11-18.html`. El fondo nativo del panel (`PANEL_BG`) es el
  `--bg` oscuro o claro según el sistema, igual que la página de «sin conexión».
- **Sincronía** (`GET/POST /api/sprint-state`, solo local; `.sprint-state.json`): cada cliente
  sigue en su `localStorage`; `save()` de las claves del sprint marca `scSprintRev` = ms y sube
  todo (debounce 120 ms). Cada 1,5 s a la vista (y al volver/enfocar) baja la copia común: si
  su `rev` es mayor, la escribe en `localStorage` y `Sprint.reload()` relee variables y repinta;
  si es menor, sube la suya (server recién arrancado). Gana el cambio más reciente. Un estado
  previo a la sincronía cuenta como `rev` 1. La ventana pregunta con `?from=mini` (latido) →
  `miniOpen` → clase `.floating` en la tarjeta del dashboard. El aviso sonoro es **por
  cliente** (`scSprintChimed`, no se sincroniza) y el dashboard calla si la ventana está
  abierta; en la ventana suena la app nativa (pestaña *Sonidos*), no el tono de la página. Doble "Terminar" del mismo bloque no duplica: `/api/session` deduplica por `id`.
  En la nube (`*.pages.dev`) no hay sincronía ni botón.

## 6. Claves de estado

| Dónde | Clave | Contenido |
|---|---|---|
| KV | `edicion:data` | payload completo (§2) |
| KV | `edicion:summary` | resumen de widgets |
| KV | `edicion:archive` | archivo histórico (estado persistente de la nube) |
| KV | `edicion:pending:<id>` | sprint en cola (sin `NOTION_TOKEN` en Pages) |
| KV | `edicion:done:<id>` | resultado de un sprint ya registrado (dedup, 24 h) |
| KV | `edicion:pending-close:<id>` · `edicion:closed:<id>` | cierre de escena/etapa en cola · ya aplicado (dedup, 24 h) |
| Mac | `.cache.json` · `.archive.json` · `.archive-projects.json` | caché local · archivo histórico local · archivo de proyectos no-boda |
| Mac | `.sprint-state.json` | sprint compartido dashboard ⇄ ventana flotante (`{rev, data}`) |
| Mac | `.outbox.json` | cola de envíos a Notion guardados sin internet (`{items, sent}`, §5.2); se vacía sola |
| Navegador | `scTheme` | tema del dashboard: `light` · `''` (oscuro) · sin clave = Auto (sigue al sistema) |
| Navegador | `hubHistMet` · `hubRitmoHist` | dato elegido en Progreso del Historial · Tu ritmo en *Historial* (`1`) o *Tablero* |
| Navegador | `hubRaceIncl` | selector de la Carrera: `1` = con teaser, `0`/sin clave = sin teaser |
| Navegador | `scLastData` | última lectura viva (payload completo, ~90 KB) para pintar al abrir |
| Navegador | `scEmbed:<boda>` | modo embebido (`/embed`): última lectura de esa boda (recortada); no toca `scLastData` |
| Navegador | `scEmbedTheme` · `scEmbedTheme:<tarjeta>:<boda>` · `scEmbedThemeAt` | tema general de las tarjetas en Notion (sin clave = Auto, sigue el sistema) · el de una tarjeta (manda sobre el general) · aviso de cambio del interruptor |
| Mac | `.embed-secret` | secreto para los enlaces de Notion (= `EMBED_SECRET` de Pages; 600, fuera de git) |
| Navegador | `scSprint` · `scSprintBrk` · `scSprintCyc` | bloque en curso · descanso · ciclo |
| Navegador | `scSprintMode` · `scSprintDest` · `scSprintPend` | esquema · último destino · registros pendientes (lista `[{item,label,net}]`; antes un objeto, aún se lee) |
| Navegador | `scSprintClose` · `scSprintClosed` | cierre en espera (8 s para deshacer) · ids cerrados aún no reflejados en el tablero |
| Navegador | `scSprintRev` · `scSprintChimed` | versión del sprint para la sincronía · último bloque que ya sonó (por cliente) |

## 7. Plantilla de Notion que espera

- DB raíz **Trabajo** (`TRABAJO_DB_ID`, sale de `.hub-config.json` o del secreto `HUB_TRABAJO_DB_ID`) con `Tipo = Boda`, `Status`, `Total`, fecha del proyecto.
- En cada boda, sub-DB **"Tracking de Edición"**: etapas con `Etapa` (título), `Fase`
  (PREP/TEAS/DCT/HL/SF/CMB), `Estado` (⚪️/🔵/🟢), `Orden` (admite decimales), `Del → Al`.
- En cada etapa: DB de **escenas** (título "Escena", `Estado (Select)` + fórmula `Estado`,
  `Orden`, `Inicio`, `Fin`), DB **Sesiones** (`Sesión`, `Inicio`, `Fin`, `Tipo`, `Escena`,
  `Total`, `Ronda` en Cambios) y DB **Tiempo total** (filas *Edición* y *Gestión*).
- Teaser = la boda tiene etapas TEAS. 2 días = una escena "Día 1…".
- **Otros proyectos** (`Tipo = Proyecto`): en la página, DB **Sesiones** (`Inicio`, `Fin`, `Tipo`,
  `Total`) + DB **Total** (filas *Edición*/*Gestión*, relación de vuelta "Sesiones", rollup
  "Minutos totales" y fórmula "Tiempo total") + **Panel de Control** (fila "Consola", vista
  galería con los botones Sesión/Gestión/Finalización, que se configuran a mano: la API no crea
  botones). `Cliente / Línea` y `Total` (precio) de la fila en Trabajo.

## 8. Mantenimiento

1. Edita **local**: `index.html` y/o `server.py`. Si tocaste `server.py`:
   `launchctl kickstart -k gui/$(id -u)/com.jordi.hub-edicion`.
2. Verifica con datos reales en <http://localhost:4599> (en Claude Code: configuración
   `hub-vivo` de `.claude/launch.json`).
3. `./sync-cloud.sh` → revisa el diff → `./sync-cloud.sh --publicar "mensaje"`
   (commit + `pull --rebase` + push; Pages despliega en 1-2 min; si cambió `server.py` reinicia el
   server local, que republica los datos solo).
4. `publish.py`, `functions/`, `pendientes/`, `CLAUDE.md` y el `README.md` del repo se
   editan directamente en `cloud/` y salen con la misma publicación.
5. Actualiza la documentación en la misma pasada si cambió comportamiento o datos.
6. Para ver la versión nueva **del diseño** en el iPhone: **matar la PWA** desde el app switcher y
   reabrir (no hay service worker: es la caché de WebKit de la app). Los **datos** no lo necesitan:
   se refrescan solos al volver a primer plano.

Datos a mano: reinicia el server local (`launchctl kickstart -k gui/$(id -u)/com.jordi.hub-edicion`);
publica en KV ~2 min después de arrancar. **Nunca con GitHub Actions** (ver §11).
`sync-cloud.sh` también copia `fonts/` (las fuentes) a `cloud/fonts/`.

**Todo el sistema en el repo (20-nov-2026).** Además del dashboard, `sync-cloud.sh` copia con
`privacidad.py copiar`:
- `docs/` (las guías y referencias, no las capturas);
- `mac/` (la app del sprint y los atajos de Siri);
- `widgets/` (Scriptable y SwiftBar);
- el README de la raíz, que en el repo es `docs/guia-de-uso.md`;
- y las herramientas de la raíz, que en el repo van a `scripts/`.

Al copiar, cambia los nombres reales por nombres de ejemplo y los montos en pesos por `$XX,XXX`, y
re-apunta los enlaces de los `.md`. Luego `privacidad.py revisar cloud` lee todo lo que git subiría.
Si encuentra una llave real (las toma de la Mac: token de Notion, `.embed-secret`, Service Token de
los widgets en iCloud), un correo, un ID de 32 hex o un UUID, un nombre real o un binario que no sea
un icono, **no publica**. Ningún archivo tiene permiso para IDs: los de Notion y el precio por defecto
viven en `.hub-config.json` (solo en la Mac) (P4, 2026-11-28; los secretos `HUB_*` de Actions se
retiraron en dic-2026).
Un nombre nuevo que se cuele se añade en `.privacidad.json` → `extra`. La lista exacta de lo que
sube está en `ARCHIVOS` de `sync-cloud.sh`; lo que no sube y por qué, en `docs/solo-en-la-mac.md`.
Un archivo nuevo que deba subir se añade a esa lista.

**Local primero (27-nov-2026).** `~/HubEdicion` es la fuente de verdad: todo se edita y se prueba
aquí, y `./sync-cloud.sh --publicar` lo lleva a GitHub (y de ahí a Cloudflare). GitHub solo recibe.
Del 21 al 27-nov hubo un sync al revés (GitHub → Mac: `--traer`, el LaunchAgent
`com.jordi.hub-edicion.sync` y un hook `SessionStart`) para trabajar desde sesiones en la nube; se
retiró y sus piezas se borraron el 28-nov (P6). Lo que quedó de esa etapa es un **freno**: antes de
copiar, `sync-cloud.sh` pone `cloud/` al día con GitHub (solo fast-forward) y, si GitHub trae
cambios de un archivo que nace en la Mac y no salió de aquí, se detiene en lugar de pisarlo
(`--forzar` lo pisa). Además, `cloud/.git/hooks/pre-push` corre `privacidad.py revisar cloud`
ante cualquier `git push`, aunque sea a mano: sin eso, nada sale del clon.

## 9. Trampas conocidas

- **Vistas previas de Pages sin Access (20-nov-2026):** cada deploy tiene también su URL
  `<hash>.hub-edicion.pages.dev`, y esa URL sale en el check «Cloudflare Pages» de cada commit
  (repo público). El Access app solo cubría `hub-edicion.pages.dev`, así que `/api/*` servía los datos
  reales ahí sin login. Arreglos: `functions/api/_middleware.js` (404 en `/api` para cualquier host
  que no sea el de producción; protege desde el deploy 63f7fff) y la app de Access **`hub-vistas-previas`**
  (destino `*.hub-edicion.pages.dev`, política «Solo yo»), que cierra también los deploys viejos.
  **Trampa:** el `*` no cubre `hub-edicion.pages.dev`. Por eso es una app aparte: si se cambiara el
  destino de la app principal por `*.…`, el dominio principal quedaría abierto. Un host nuevo (por ejemplo, un dominio propio) hay que añadirlo a `PRODUCCION`.
- **"Tiempo total"** titula su columna "Sesión": nunca la trates como DB de sesiones (§3).
- **Estado de escena** es una fórmula → `p_select` lee fórmulas de texto.
- **iOS / PWA**: `backdrop-filter` + `transform` animado necesita `will-change:transform`; `:active`
  requiere un listener `touchstart` (hay uno global); el hover del tap se queda pegado (hay
  limpieza); campos de < 16 px hacen zoom al enfocar; la caché de la PWA solo se va matando la app.
- **Panel de preview de Claude Code**: si está oculto no corre frames (IntersectionObserver,
  rAF y timers se frenan) — una captura fuerza un frame. Las transiciones no avanzan durante un eval.
  Para probar con datos reales, navegar el panel a `localhost:4599` (el estático trae el snapshot de
  ejemplo). Para el estado final de una transición: `transition:'none'`, aplicar la clase, leer y
  restaurar. Para hover en gráficas, despachar un `MouseEvent('mouseover')` real en el punto medio del
  segmento (`getPointAtLength` + `getScreenCTM`). Tras cambiar `index.html`, el panel puede servir la
  PWA vieja: desregistrar el service worker, `caches.delete` y recargar con `?v=`. La primera captura
  tras un clic suele mostrar el estado anterior: tomar dos.
- **Rendimiento (29 y 30-oct-2026)**: nada grande animado en bucle; nunca animar colores ni
  `@property` (fundido de opacidad entre dos capas); grano sin `mix-blend-mode`; halos SVG
  (`filter:url()`) en un solo grupo y apagados mientras la geometría se anima (un halo por segmento
  del donut hacía que cambiar de proyecto tardara ~1,9 s). Medir con Chromium sin interfaz y
  `--disable-gpu` (ráster por CPU, como WebKit): el panel oculto va a 1 fps y no sirve.
- **Foco de gráficas**: al resaltar un segmento, los demás bajan a opacidad ~.4, no menos: más abajo
  los colores del donut se confunden entre sí. El texto encimado sobre una gráfica lleva
  `pointer-events:none` o tapa el hover.
- **Notion no refresca solo los cambios por API**: al cerrar una escena desde el sprint, Notion la
  muestra hasta pulsar ⌘R. No hay forma oficial de forzarlo; Jordi eligió quedarse con ⌘R (3-nov-2026).
  Opciones ya evaluadas: que la app pulse ⌘R (pide Accesibilidad, que se pierde en cada recompilación
  por la firma ad-hoc) o mostrar `Estado (Select)` en vez de la fórmula. Abrir `notion://` no recarga.
- **Barra de título de la app del Mac (Safari, macOS 26+)**: la franja de ~32 pt de arriba
  (semáforos) la dibuja macOS: es translúcida, el contenido pasa por debajo y la oscurece
  ~80 % con gris `#101012`. No se controla desde la página (ni `theme-color` ni safe-area la
  cambian); los `position:fixed/sticky` con `top:0` quedan justo debajo. Por eso la cabecera
  fija «Tú / Hoy» (≥1024 px) usa el mismo vidrio en tema oscuro: tokens `--top-bg`
  (`--bg` al 82 %; primero fue `#101012`, pero Safari a veces pinta la franja sólida con el negro de
  `--bg`) y `--top-fx` (`blur(24px)`) → las dos franjas se leen como una sola
  (3-nov-2026). El tema claro conserva el vidrio anterior (62 % de `--bg`).
- **Snapshot embebido**: renovarlo SOLO con `./snapshot-demo.py` (lo embebe por concatenación
  de texto; nunca con `re.sub`, que se come las barras invertidas del JSON y rompe el script).
- **Privacidad — el repo de la nube es público** (resuelto 9-nov-2026): `SNAPSHOT_DATA` son
  **datos de ejemplo**. `snapshot-demo.py` toma el payload vivo y cambia nombres de parejas
  (inventados), estudio, precio (15 000 fijo), enlaces e ids de Notion, nombres de escenas y
  canciones; conserva fechas, duraciones y etapas. Marca el payload con `"demo": true` y
  `sync-cloud.sh` se niega a copiar a `cloud/` un snapshot sin esa marca. **Ojo:** el historial de
  git anterior al 9-nov aún contiene el snapshot real de julio; borrarlo exigiría reescribir la
  historia (force-push) o pasar el repo a privado.
- **Server local solo en este Mac** (9-nov-2026): escucha en `127.0.0.1` (antes `0.0.0.0`, visible
  para toda la Wi-Fi con CORS `*`). Pendiente menor: un sitio web abierto en el navegador del Mac
  aún podría hacer un POST a `localhost:4599` (lo frena la lista blanca de etapas, no el origen).
- **Una boda = un ID de Notion** (20-nov-2026): el archivo histórico se indexaba por **nombre**. Al
  corregir el título de una boda ya archivada, la entrada vieja seguía viva con el nombre anterior y
  el dashboard la tomaba como otra boda: el fantasma era la misma boda («0 días, 0 h», dos curvas
  iguales). Ahora `weddings[].id` y `archive[].id` = ID de la página; `merge_archive`,
  `discover_wedding_pages` y `backfill_ghosts` buscan por ID; el front (`onBoardA` en deriveModel)
  descarta del archivo lo que ya está en el tablero por ID o nombre; y `/embed/data` + `embedSlice`
  aceptan los nombres viejos (`aka`), así una tarjeta pegada en Notion con el nombre anterior sigue
  viva. Las entradas existentes se migran solas en la primera extracción (`adopt_archive_ids`).
- **El archivo histórico solo crece** (10-dic-2026): al publicar a Cloudflare desde el Mac
  (`cloud/publish.py` con `~/.hub-cloudflare.env`), el archivo previo llegó vacío de KV y
  `build_data(prev_archive=…)` guardó ese resultado encima del `.archive.json` local: el
  Historial quedó con 3 bodas en la Mac y en la nube. Ahora `build_data` hace
  `union_archive(KV, disco)`: lo que falte en uno se toma del otro, nunca se quita nada.
  Las 5 bodas viejas se recuperaron del snapshot real de `docs/propuestas/reacomodo-tarjetas.html`
  (7-nov); respaldos en `.archive.respaldo-2026-12-10.json` (las 2) y `.archive.recuperado-2026-12-10.json` (las 7).
- **Escrituras atómicas** (9-nov-2026): `.cache.json`, `.archive.json` y `.sprint-state.json` se
  escriben a un temporal y se renombran (`_write_json_atomic`). Antes, un apagón a media escritura
  dejaba el archivo truncado y `load_archive()` lo leía como "sin historia" → se perdía el archivo local.
- **Registro sin duplicados** (9-nov-2026): `POST /api/session` va bajo `_session_lock`; un
  reintento del mismo sprint que llega mientras el primero sigue escribiendo en Notion espera y
  recibe su resultado (antes creaba la sesión otra vez: 3 peticiones simultáneas = 3 sesiones).
- **Sin internet = cola, no error** (10-nov-2026): antes `notion()` reintentaba ~30 s, devolvía 502
  y la tarjeta pedía Reintentar/Descartar; y un segundo fallo **pisaba** el primero (`scSprintPend`
  era un solo objeto → se perdía una sesión). Ahora §5.2. Trampa al probar en la página: no adelantar
  `Date.now` (las `rev` quedan en el futuro y la sincronía repone datos viejos); atrasar el inicio.
- **Estado del sprint**: `SPRINT_KEYS` debe incluir TODAS las claves que sincroniza el front
  (`SYNC_KEYS`). Hasta el 9-nov faltaban `scSprintClose` y `scSprintClosed`: el server las
  descartaba y el reloj del Mac nunca mostraba «Deshacer el cierre» ni el aviso de cierre fallido.

## 10. Refresco de la nube y rendimiento de carga (nov-dic 2026)

**Cómo se actualiza la nube (desde el 18-dic-2026).** El **server local** (launchd, puerto 4599)
publica él mismo los datos en Cloudflare KV: corre `cloud/publish.py` (Notion → KV) en un proceso
aparte con **este** `server.py` (runpy, para que use `.hub-config.json` y el token de Notion del Mac)
y las llaves de `~/.hub-cloudflare.env` (fuera del repo, `chmod 600`, líneas `CF_API_TOKEN=…`,
`CF_ACCOUNT_ID=…`, `CF_KV_NAMESPACE_ID=…`; token con permiso *Account › Workers KV Storage › Edit*).
GitHub Actions **no participa** (ver §11).
- cada 15 min (`start_cloud_ping`); si la última publicación fue hace < 12 min no repite; una a la vez;
- **inmediato tras cada sesión o cierre** (`cloud_ping_soon`): `POST /api/session` y `/api/close`
  publican 20 s después del último evento (agrupa sesión + cierre), sin el filtro de 12 min, con 3
  reintentos si no hay red. Así el iPhone ve la sesión en ~3 min aunque luego se cierre la tapa;
- `publish.py` también vacía la cola de la nube (`edicion:pending:*`, `edicion:pending-close:*`: lo
  que el iPhone registró cuando Pages no pudo escribir en Notion);
- solo en el server del puerto 4599 (no en copias de prueba con otro `DASHBOARD_PORT`); se apaga con
  `HUB_CLOUD_PING=0` (todo) o `HUB_CLOUD_LOCAL=0` (solo la publicación);
- log en `/tmp/hub-edicion.err`: `[nube] HH:MM · publicado desde el Mac · Publicado: …` o `error local: …`;
- se mide con la hora del reloj y se revisa cada minuto (el `sleep` de macOS no cuenta el tiempo
  dormido); tras un error, reintento a los 3 min;
- si a `~/.hub-cloudflare.env` le falta algo, **no se publica** (log `error: faltan las llaves…`);
  ya no hay camino de vuelta a GitHub;
- **con el Mac dormido, apagado o sin red la nube no se refresca**: conserva los últimos datos buenos
  y el iPhone los muestra con su sello de fecha. Lo que se registre desde el iPhone entra a Notion
  por Pages (o a la cola de KV) y aparece en el dashboard en la siguiente publicación del Mac.
- Si `publish.py` lee una extracción degradada (0 o 1 bodas), aborta sin tocar KV (`ABORTADO: …`).

Historia: hasta el 2-dic-2026 esto lo hacía GitHub Actions (`publish.yml`, cron `*/30` +
`workflow_dispatch` que el server pedía cada 15 min con `gh`). Del 3 al 17-dic convivieron las dos
vías (la del Mac si existía el archivo de llaves, si no GitHub). El 18-dic se quitaron el workflow,
los pings a GitHub de `server.py` y `sync-cloud.sh` y los secretos del repo.

**Estado al 12-dic-2026: «solo datos + respaldo» (decisión de Jordi; histórico, la suspensión
terminó el 15-dic).** Mientras duró la suspensión:
- **Datos:** salen por la vía de arriba. Permiso mínimo del token: *Account › Workers KV Storage ›
  Edit*, limitado a la cuenta (no necesita Pages, DNS ni Workers). Escribe `edicion:data`,
  `edicion:summary` y `edicion:archive` en el KV `hub`. Para comprobarlo sin pasar por Access: el
  `generatedAt` y la `week` de `edicion:summary`.
- **Código:** no se actualiza en la nube (Pages despliega desde GitHub). Sale con
  `./sync-cloud.sh --publicar "mensaje"` cuando vuelva la cuenta.
- **Respaldo del repo:** `git bundle create … --all` de `cloud/` en el Drive de Jordi, carpeta
  Respaldos, con la fecha en el nombre. Para que incluya lo que aún no se publica sin tocar `main`:
  se copia `cloud/` a una carpeta temporal con el remoto anulado, se corre ahí
  `HUB_CLOUD_DIR=<copia> ./sync-cloud.sh` (limpia y revisa privacidad, sin push), se hace el commit en una
  rama `respaldo-AAAA-MM-DD` y se trae a `cloud/` con `git fetch <copia> <rama>:<rama>`. No hacer ese
  commit en `main`: con el árbol limpio, `--publicar` diría «Nada que publicar» y no haría push.
  Restaurar: `git clone <archivo>.bundle hub-edicion`. Al publicar de nuevo, la rama se puede borrar.

**Consumo (peor caso: 96 publicaciones/día) frente a los límites gratuitos:**

| Recurso | Por corrida | Al día (96) | Límite gratuito |
|---|---|---|---|
| Notion API | ~250 peticiones en ~100 s (2,5/s por el throttle) | ~24 000 | 3 peticiones/s de media por integración, sin cuota diaria ([docs](https://developers.notion.com/reference/request-limits)) |
| Cloudflare KV escrituras | 3 (`data`, `summary`, `archive`) | 288 | 1 000/día ([docs](https://developers.cloudflare.com/kv/platform/limits/)) |
| Cloudflare KV lecturas | ~2 + cola | ~200 + aperturas | 100 000/día |
| Pages Functions | — | aperturas de la PWA | cuentan en las 100 000 peticiones/día del plan Free de Workers |

No se puede mover la extracción a un Worker de Cloudflare gratis: admite 50 sub-peticiones por
invocación y una extracción hace ~250. Si algún día se quiere refresco con la Mac apagada, tiene que
ser un servicio propio (p. ej. Workers de pago, o un Cron Trigger que reparta la extracción en
varias invocaciones), **nunca** GitHub Actions.

**Carga (medido en el Mac, servidor de prueba con la caché copiada, 5 aperturas c/u):**

| | Antes | Después |
|---|---|---|
| Primer pintado | ~83 ms, con los datos de **julio** (snapshot) | ~90 ms, con la **última lectura real** |
| Datos reales en pantalla | ~240 ms (segundo dibujo completo) | ~90 ms |
| EN VIVO confirmado | ~240 ms | ~110 ms (sin redibujar si no cambió) |
| Fuentes | CSS de fonts.googleapis.com bloqueando el pintado (142 ms en frío) + fonts.gstatic.com | mismo origen, precargadas, sin conexiones extra |

En el iPhone el ahorro absoluto es mayor (CPU más lenta → cada dibujo completo cuesta más; en
datos móviles, cada conexión nueva a Google son 2-3 idas y vueltas). Ya estaban bien y no se
tocaron: la nube no consulta Notion al abrir (lee KV precalculado), Cloudflare ya comprime HTML
y JSON, y paralelizar Notion no acelera nada (manda el límite de 3/s). Pendiente opcional: un
service worker (abrir sin red), con el coste de que cada versión nueva se vea a la segunda apertura.

## 11. Suspensión de GitHub (dic-2026) y regla de Actions

- **2-dic-2026 ~18:00 (CDMX):** GitHub suspendió la cuenta `jordissan` sin decir el motivo.
  Apelación el 3-dic, seguimiento el 11-dic. **15-dic:** quitaron la restricción.
- **Motivo (correo de GitHub Developer Support, 16-dic):** repositorios que usan GitHub Actions solo
  para interactuar con sitios de terceros o para cómputo general pueden violar los *GitHub
  Additional Product Terms*. Aquí: `publish.yml` era un extractor Notion → Cloudflare con
  `cron */30`, y el Mac lo disparaba con `gh workflow run` cada 15 min y tras cada sesión.
  GitHub pide quitar esos workflows y sus credenciales, no tener jobs que se mantengan vivos ni
  horarios frecuentes para consultar o publicar en otros sitios, y mover la automatización continua
  a un servidor propio. **Otra falta puede ser bloqueo permanente.**
- **Qué se hizo (18-dic):** se deshabilitó y luego se retiró `publish.yml`; `server.py` y
  `sync-cloud.sh` ya no llaman a GitHub; se borraron los secretos del repo y se rotaron los tokens
  de Notion y Cloudflare que estaban ahí. Los datos los publica solo el Mac (§10). Cloudflare Pages
  sigue desplegando el código desde GitHub con su propia integración («Connect to Git»), que no es
  Actions y está permitida.
- **Regla:** GitHub Actions solo para CI/CD (construir, probar, desplegar código). Nada con
  `schedule:` que lea o escriba en Notion, Cloudflare u otras APIs; nada que dispare workflows de
  forma repetida; ningún secreto de servicios externos en el repo para ese fin. Antes de agregar o
  cambiar cualquier archivo en `.github/workflows/`, preguntarle a Jordi.
