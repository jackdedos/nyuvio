# Ñuvio — Catálogos personales de cine para Nuvio y Stremio

Proyecto estático (0 €) para publicar tus propias listas de películas (libros de cine, programas de televisión, listas de Letterboxd y tops personales) como un complemento de catálogos compatible con **Nuvio** y **Stremio**, alojado gratis en **GitHub Pages**.

- **URL del complemento:** `https://jackdedos.github.io/nyuvio/manifest.json`
- **Repositorio:** `https://github.com/jackdedos/nyuvio`
- **Nombre visible dentro de Nuvio:** **Ñuvio**

> GitHub no admite la letra `ñ` en las URLs de los repositorios, por eso el enlace usa `nyuvio`, mientras que dentro de Nuvio y Stremio aparece como **Ñuvio**.

## Estructura de carpetas

- `listas.json` — Configuración del complemento y lista de catálogos activos (en orden).
- `listas/` — Archivos `.txt` o `.csv` con tus listas de películas, organizados por carpetas temáticas (ver `listas/README_FORMATOS.txt`):
  - `listas/alejandro-g-calvo/` — Libros y tops de Alejandro G. Calvo (*Una película para cada año de tu vida*, SensaCine, etc.).
  - `listas/jose-luis-garci/` — Programas de José Luis Garci (*¡Qué grande es el cine!*, *Cine en blanco y negro*, etc.).
  - `listas/letterboxd/` — Listas exportadas en CSV desde Letterboxd.
- `build_catalogs.py` — Script en Python (solo librería estándar) que resuelve cada película con la API de TMDB en español, obtiene su ID real de IMDb (`tt...`), respeta el orden exacto y genera los JSON estáticos.
- `docs/` — Salida estática publicada por GitHub Pages (`manifest.json` y `catalog/movie/<id>.json`).
- `publicar.ps1` — Genera los catálogos y publica los cambios en GitHub usando tu sesión aislada (`C:\Users\jesus\.gh-nuvio`).
- `.env` — Tus credenciales locales de TMDB (**ignorado por Git**, nunca se sube a GitHub).

## Cómo organizar las carpetas visuales dentro de Nuvio

1. Instala el complemento pegando `https://jackdedos.github.io/nyuvio/manifest.json` en **Configuración → Multimedia → Contenido y descubrimiento → Complementos**.
2. Para agrupar tus listas en carpetas visuales en la pantalla de Inicio (por ejemplo, una carpeta *"Alejandro G. Calvo"* y otra *"José Luis Garci"*), entra en **Configuración → Multimedia → Contenido y descubrimiento → Colecciones** y crea una carpeta por cada autor/temática añadiendo sus catálogos de **Ñuvio**.
3. En **Catalogs** puedes reordenar las filas en el Inicio y ocultar las categorías genéricas que no te interesen.

## Añadir una lista nueva

1. Guarda el archivo `.txt` o `.csv` dentro de la carpeta correspondiente en `listas/` (por ejemplo `listas/alejandro-g-calvo/una-pelicula-cada-ano.txt`).
2. Regístrala en `listas.json`:

```json
{
  "id": "calvo-una-pelicula-cada-ano",
  "name": "Una película para cada año de tu vida",
  "file": "listas/alejandro-g-calvo/una-pelicula-cada-ano.txt",
  "enabled": true
}
```

3. Publica los cambios:

```powershell
.\publicar.ps1
```

## Comandos útiles

- Solo generar en local: `python build_catalogs.py`
- Forzar consulta sin caché: `python build_catalogs.py --no-cache`
- Probar el parser en local: `python build_catalogs.py --self-test`
