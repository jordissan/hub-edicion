# P8 · Widget «Dark Mode» con botones reales (Scriptable 1.8.1)

**Abierto:** 29-nov-2026 · **Dónde:** Mac + iPhone · **Estado:** Hecho (29-nov-2026)

## Qué
Scriptable 1.8.1 trae botones e interruptores en widgets. API (sacada del ejemplo «Espresso» de la galería):
`stack.setAction("etiqueta", { id })` → al tocar, el script corre en segundo plano con `args.widgetAction.id`
y el widget se redibuja. No está documentada en la web (nov-2026), solo en la app.

## Prueba
- `widgets/Dark Mode (interactivo).js` = «Dark Mode (global).js» + el selector DARK | LIGHT hecho con stacks tocables.
- Copia en iCloud como **«Dark Mode (prueba).js»** (la viva «Dark Mode.js» no se tocó).
- Tocar fuera de los botones sigue abriendo el atajo «Tema widget».

## Por verificar en el iPhone
1. ¿El botón cambia el tema sin abrir nada?
2. ¿Los otros widgets (Barras, Donas, Notion Dashboard) se redibujan solos o tardan hasta su siguiente refresco?
   (El atajo usaba «Refresh All Widgets»; desde un botón no hay API conocida para eso.)
3. ¿Se ve bien el selector en pequeño y mediano?

## Si funciona
Reemplazar «Dark Mode.js» en iCloud (respaldo en `docs/historico/`), actualizar `widgets/README.md`,
`docs/arquitectura.md` y el Registro de Notion, y publicar con ok de Jordi.

## Resultado (29-nov-2026)
Jordi lo probó en el iPhone: funcionó muy bien. Los botones reescribieron Barras, Donas y Notion Dashboard
(cambiaron en iCloud a las 13:34). Se reemplazó «Dark Mode.js» en iCloud y `widgets/Dark Mode (global).js`;
respaldos en `docs/historico/*pre-interactivo.2026-11-29.js`. «Dark Mode (prueba).js» de iCloud queda de sobra (Jordi puede quitarlo).
