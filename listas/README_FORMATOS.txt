Formatos aceptados para los archivos de listas en esta carpeta (UTF-8):

1. Archivo de texto (.txt) — una película por línea
   - Líneas vacías y líneas que empiezan por # se ignoran.
   - Se limpia automáticamente la numeración inicial (1., 2), 3- ...).
   - Formatos válidos:
       El Padrino (1972)
       1. Casablanca (1942)
       Blade Runner | 1982
       2001: Una odisea del espacio | 1968 | tt0062622 | Nota del libro opcional
       tt0133093

2. Archivo CSV simple (.csv)
   - Con cabecera que incluya al menos Title/Name/Titulo/Título.
   - Columnas opcionales: Year/Año/Ano, ImdbId/IMDB, Description/Nota/Note.
   - Ejemplo:
       Title,Year,Description
       El Padrino,1972,Recomendación inicial

3. Archivo CSV exportado directamente de Letterboxd (.csv)
   - Formato oficial "Letterboxd list export v7" (incluye cabecera de metadatos
     en las primeras filas antes de Position,Name,Year,URL,Description).
   - El script detecta automáticamente la fila de cabecera y respeta el orden.
