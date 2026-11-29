# P6 · Limpiar los restos del sync GitHub → Mac

- **Estado:** Hecho (2026-11-28)
- **Dónde se ejecuta:** Mac
- **Creado:** 2026-11-27, desde la Mac
- **Resumen:** el 27-nov se volvió a «local primero» y se apagó el sync al revés. Tras unos días
  sin problemas, se borran las piezas que quedaron guardadas por si había que regresar.

## Plan
1. Confirmar que se publicó al menos una vez con `./sync-cloud.sh --publicar` sin problemas.
2. Con el ok de Jordi, borrar en `~/HubEdicion`: `.retirado/`, `.sync-base`, `.sync-estado`,
   `.sync-avisado` (si existe) y `sync-cloud.sh.antes-sync`.
3. Borrar `~/Library/Logs/hub-edicion-sync.log` (lo pega Jordi en Terminal).
4. Quitar la fila de `.retirado/` en `docs/solo-en-la-mac.md` y publicar.

## Registro
- 2026-11-27: creado.
- 2026-11-28: revisión previa desde Claude: LaunchAgent y hook siguen fuera (.claude/settings.json vacío), privacidad OK, pre-push instalado, copia en seco OK. Falta la publicación de prueba.
- 2026-11-28 20:02: publicación de prueba 9228c93 OK (privacidad, pre-push, push). launchctl solo muestra com.jordi.hub-edicion.
- 2026-11-28: ejecutado con ok de Jordi: borrados `.retirado/`, `.sync-base`, `.sync-estado` y `sync-cloud.sh.antes-sync` (no había `.sync-avisado`); quitada la fila de `.retirado/` en solo-en-la-mac.md y ajustada arquitectura §8. El log `~/Library/Logs/hub-edicion-sync.log` lo borra Jordi.
