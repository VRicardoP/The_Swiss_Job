# Frontend de SwissJob

React 19 + Vite + TailwindCSS v4. Habla sólo con el BFF, por `/api/v1`
(proxy de Vite en desarrollo, `nginx.conf` en producción).

```bash
npm ci
npm run dev                         # http://localhost:5173
npx vitest run && npx eslint .      # lo mismo que el CI
npm run build
```

- `src/config/api.js`: cliente HTTP (sesión, renovación y techo de tiempo).
- `src/hooks/`: acceso a datos con react-query; las páginas no llaman a la API.
- `src/components/ui/`: componentes base.
- `Dockerfile.prod`: imagen de producción (build + nginx).
