# P9 · Publicar lo pendiente del Hub mientras GitHub está suspendido

- **Estado:** Hecho
- **Dónde se ejecuta:** Mac (Terminal de Jordi) + panel de Cloudflare
- **Creado:** 2026-12-07, desde la Mac
- **Resumen:** desde el 2-dic la cuenta de GitHub está suspendida. Sin GitHub no hay `git push`
  ni Actions, así que ni el código (Cloudflare Pages despliega desde GitHub) ni los datos del
  dashboard en la nube se actualizan. Hay dos cosas separadas:

## Plan
1. **Datos de la nube (se puede ya):** `server.py` publica directo a Cloudflare KV si existe
   `~/.hub-cloudflare.env` (fuera del repo, permisos 600) con `CF_API_TOKEN`, `CF_ACCOUNT_ID` y
   `CF_KV_NAMESPACE_ID`. El token es de tipo *Custom* con permiso *Account › Workers KV Storage ›
   Edit*; el namespace es `hub`. Tras crearlo: reiniciar el server local y correr una publicación
   de prueba. Al volver GitHub se puede dejar o quitar (borrar/renombrar el archivo).
2. **Código (espera a GitHub):** quedan sin publicar, ya instalados en la Mac: botones «Ajustar
   hora de fin» / «Descartar sesión» del aviso de sesión sin registrar, Gestión sin escena,
   legibilidad del popover, «Actualizar desde Notion», etapa de Música sin escenas, el parche de
   publicación directa, cambios de la dona y de `widgets/README.md`, `docs/arquitectura.md` y
   `.gitignore` (`.sesiones-descartadas.json`). Cuando GitHub vuelva:
   `cd ~/HubEdicion && ./sync-cloud.sh --publicar "mensaje"`.

## Registro
- 2026-12-07: revisado. Cloudflare recuperado por correo; falta crear el token. GitHub sin respuesta a la apelación.
- 2026-12-12: la parte de datos ya funciona: el archivo de llaves existía desde el 3-dic y la Mac publica al KV `hub` cada 15 min y tras cada sesión (el registro del 7-dic lo daba por faltante). Respaldo del repo en un `git bundle` con la rama `respaldo-2026-12-12`, que incluye lo no publicado. Queda el paso 2 (código), cuando vuelva GitHub.
- 2026-12-18: GitHub volvió el 15-dic. El código sale en la misma publicación que P10; al publicar, este pendiente pasa a Hecho.
- 2026-12-18: Hecho. Publicado en 1531dc2 junto con P10 (sesiones sin registrar, publicador directo a KV, arquitectura §10, `.gitignore`).
