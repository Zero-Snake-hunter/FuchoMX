# Frontend de FuchoMX

App web (y base para Android/iOS) de FuchoMX: https://fucho.com.mx

Está hecha con React Native y **Expo 54**. Expo es la base del proyecto: navegación entre
pantallas (`expo-router`), iconos, compartir enlaces, notificaciones y compilación.
No hace falta Expo Go ni una cuenta de Expo para la web.

## Uso

```bash
npm ci                              # instalar
npm run web                         # desarrollo en el navegador
npx expo export --platform web      # compilar el sitio (queda en dist/)
npm run lint
```

La dirección del backend se toma de `EXPO_PUBLIC_BACKEND_URL`; sin ella usa producción
(`https://fuchomx.onrender.com`).

## Carpetas

- `app/`: pantallas; cada archivo es una ruta del sitio.
- `components/`, `hooks/`: piezas compartidas.
- `public/`: archivos que se publican tal cual (`robots.txt`, `_headers`, `_redirects`).

## Publicación

El sitio está en Cloudflare Pages: cada PR genera una vista previa y fusionar a `main` publica.

## Librerías

`overrides` en `package.json` fija versiones corregidas de librerías indirectas. Al subir de
versión de Expo, revisar cuáles siguen haciendo falta y correr `npm audit`.
