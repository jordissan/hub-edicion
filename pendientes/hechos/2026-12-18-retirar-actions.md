# P10 · Retirar GitHub Actions del refresco de datos

- **Estado:** Hecho
- **Dónde se ejecuta:** Mac (+ GitHub, Notion y Cloudflare para los tokens)
- **Creado:** 2026-12-18, desde la Mac
- **Resumen:** GitHub suspendió la cuenta del 2 al 15-dic-2026 por usar Actions como extractor
  Notion → Cloudflare. Se retira todo uso de Actions para datos; la Mac publica sola en KV.

## Plan
Decisión de Jordi (18-dic): **opción A** (quitar el workflow del todo, sin CI) y **rotar tokens**.

1. Confirmar que no corre nada: workflow «Publicar dashboard» deshabilitado, sin corridas desde
   el 2-dic, cola de KV vacía, ningún otro repo con workflows.
2. `server.py`: quitar el camino a `gh workflow run` (`cloud_ping_once` solo publica desde la Mac).
3. `sync-cloud.sh`: quitar el `gh workflow run publish.yml` tras publicar; solo reinicia el server.
4. Quitar `.github/workflows/publish.yml`.
5. Documentación: regla «Actions solo para CI/CD» en `CLAUDE.md`, `README.md`, `publish.py`,
   `functions/api/session.js` y `close.js`, `docs/arquitectura.md` (§1, §8, §10 y §11 nueva),
   guía de uso, `docs/solo-en-la-mac.md`, `widgets/README.md`, aviso de cola en `index.html`.
6. Publicar con `./sync-cloud.sh --publicar` (con el ok de Jordi tras ver el diff). Después: Actions
   sin corridas nuevas y Cloudflare Pages desplegando.
7. Borrar los 7 secretos del repo (Settings → Secrets and variables → Actions).
8. Rotar el token de la integración de Notion y revocar el token de Cloudflare que vivía en GitHub;
   actualizar las copias de la Mac (y de Pages, si usa el mismo token de Notion).
9. Registro en Notion › Contexto Claude de Trabajo y corregir «🧭 Infraestructura».

## Registro
- 2026-12-18: creado. Pasos 1-5 hechos en la Mac, sin publicar.
- 2026-12-18: pasos 1-7 y 9 hechos. Publicado 1531dc2; 7 secretos borrados; la Mac publicó en KV a las 13:20 con el server nuevo; Registro de Notion al día. Falta el paso 8 (rotar tokens, lo hace Jordi).
- 2026-12-18: paso 8, Notion: token nuevo (el viejo se revoca solo el 25-dic). Guardado en `~/.notion-dashboard-token`; la Mac publicó con él a las 18:08. En Pages no había `NOTION_TOKEN`.
- 2026-12-23: paso 8, Cloudflare: Jordi borró el token «hub-edicion-kv» (el que vivía en GitHub). Queda «Hub nube KV», el de la Mac: verificado activo y con acceso a KV. Hecho.
