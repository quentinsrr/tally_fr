import { defineConfig } from "@playwright/test";

/**
 * Browser tests of the interface: an API server with the offline demo model slowed down (e2e/serveur.py) and the
 * web app in development mode, on their own ports so they run next to a started Tally.
 *
 *   TEST_DATABASE_URL=postgresql://tally:tally@127.0.0.1:55460/tally_test npx playwright test
 */
const API_PORT = 8100;
const WEB_PORT = 3100;
const PYTHON = process.env.TALLY_PYTHON ?? `${process.env.HOME}/micromamba/envs/text2sql/bin/python`;

export default defineConfig({
  testDir: "e2e",
  timeout: 90_000,
  workers: 1,
  reporter: [["list"]],
  use: { baseURL: `http://localhost:${WEB_PORT}`, locale: "fr-FR" },
  webServer: [
    {
      command: `${PYTHON} e2e/serveur.py ${API_PORT} ${WEB_PORT}`,
      url: `http://127.0.0.1:${API_PORT}/api/auth/me`,
      // /api/auth/me answers 401 once the server is up, which Playwright counts as ready.
      timeout: 120_000,
      reuseExistingServer: false,
    },
    {
      command: `npx next dev --port ${WEB_PORT}`,
      url: `http://127.0.0.1:${WEB_PORT}`,
      env: { NEXT_PUBLIC_API_URL: `http://localhost:${API_PORT}`, TALLY_WEB_DIST_DIR: ".next-e2e" },
      timeout: 180_000,
      reuseExistingServer: false,
    },
  ],
});
