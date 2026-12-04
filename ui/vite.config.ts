import { defineConfig } from "vite";

// The page at http://localhost:5188; the API at http://localhost:8765, which
// names this origin under `cors` in tinderbox.yml.  Both by the name
// localhost, so that the session cookie is of the same site (docs/server.md).
export default defineConfig({
  server: { host: "localhost", port: 5188, strictPort: true },
});
