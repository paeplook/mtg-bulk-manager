# MTG Collection Suite

Web multiusuario para gestionar una colección física de cartas de Magic: cuántas copias tienes, en qué
ubicación está cada una (cajas, álbumes, bulk, mazos) y qué cartas de un mazo tienes libres o metidas en otro mazo.

## Variables de entorno

| Variable | Por defecto | Para qué |
| --- | --- | --- |
| `DATABASE_URL` | (obligatoria) | URL de PostgreSQL (`postgres://...`) |
| `ALLOW_REGISTRATION` | `true` | Permitir que cualquiera cree una cuenta |
| `COOKIE_SECURE` | `false` | Ponlo a `true` cuando la web vaya por HTTPS |
| `SESSION_DAYS` | `30` | Duración de la sesión web |
| `PRICE_UPDATE_HOUR` | `4` | Hora UTC de la actualización diaria de precios (Scryfall) |
| `SCRYFALL_ENABLED` | `true` | Desactivar llamadas a Scryfall (pruebas sin internet) |

Las migraciones (Alembic) se aplican solas al arrancar.

## Estructura

- `app/models.py`: tablas (cartas, usuarios, ubicaciones, inventario, historial, mazos, precios).
- `app/routers/`: API JSON en `/api/v1` (la usa la web y la usará la app móvil con `Authorization: Bearer`).
- `app/services/`: lógica de inventario, importación de CSV de Manabox, mazos y catálogo de Scryfall.
- `templates/` y `static/`: la web (Alpine.js y Tailwind, servidos desde `static/vendor`, sin CDN).

## Desarrollo

```bash
pip install -r requirements.txt
export DATABASE_URL=postgresql://usuario:clave@localhost:5432/mtg
uvicorn main:app --reload
```

Si cambias clases de Tailwind en las plantillas, regenera el CSS:

```bash
npx tailwindcss@3 -c tailwind.config.js -o static/tailwind.css --minify
```
