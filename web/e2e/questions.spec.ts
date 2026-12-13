import { expect, test, type Page } from "@playwright/test";

/** Questions keep going while the user browses: other pages, reload, other database, several at once. */

const HERO = "What was net revenue by region last calendar quarter vs the one before?";
// Under an answer: "N lignes" (HERO: 5 regions).

async function login(page: Page) {
  await page.goto("/");
  await page.getByLabel("Identifiant").fill("e2e");
  await page.getByLabel("Mot de passe").fill("mot-de-passe-des-tests");
  await page.getByRole("button", { name: "Se connecter" }).click();
  await expect(page.getByRole("heading", { name: "Interroger les données" })).toBeVisible();
}

async function ask(page: Page, question: string) {
  const box = page.locator("form input:not([type=checkbox])");
  await box.fill(question);
  await box.press("Enter");
  await expect(page.getByRole("heading", { name: question }).last()).toBeVisible();
}

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => window.localStorage.clear());
  await login(page);
});

test("leaving the page does not stop a question", async ({ page }) => {
  await ask(page, HERO);
  await page.getByRole("link", { name: /Journal d'audit/ }).click();
  await expect(page.getByRole("link", { name: /Demander/ })).toContainText("1"); // badge: one question running
  await page.getByRole("link", { name: /Demander/ }).click();
  await expect(page.locator("span", { hasText: /^5 lignes$/ })).toBeVisible({ timeout: 30_000 });
});

test("a reloaded page gets its question back and its answer", async ({ page }) => {
  await ask(page, HERO);
  await page.waitForTimeout(500); // the server has started it
  await page.reload();
  await expect(page.getByRole("heading", { name: HERO })).toBeVisible({ timeout: 15_000 });
  await expect(page.locator("span", { hasText: /^5 lignes$/ })).toBeVisible({ timeout: 30_000 });
});

test("another database is chosen without reloading, and the question goes on", async ({ page }) => {
  await page.evaluate(() => ((window as unknown as { marker: number }).marker = 1)); // lost on a reload
  await ask(page, HERO);
  const base = page.getByLabel("Base interrogée");
  const first = await base.inputValue();
  const other = first === "lumora-a" ? "lumora-b" : "lumora-a";
  await base.selectOption(other);
  await expect(page.getByRole("heading", { name: HERO })).toHaveCount(0); // the other database's own screen
  await base.selectOption(first);
  await expect(page.locator("span", { hasText: /^5 lignes$/ })).toBeVisible({ timeout: 30_000 });
  expect(await page.evaluate(() => (window as unknown as { marker?: number }).marker)).toBe(1);
});

test("a follow-up waits for the previous question of its conversation", async ({ page }) => {
  await ask(page, HERO);
  await ask(page, "Now by month");
  await expect(page.getByText("En attente de la question précédente de cette conversation")).toBeVisible();
  await expect(page.locator("span", { hasText: /^5 lignes$/ })).toBeVisible({ timeout: 30_000 });
  await expect(page.locator("span", { hasText: /^\d+ lignes$/ })).toHaveCount(2, { timeout: 30_000 });
});

test("a question is stopped, and so is a follow-up still waiting", async ({ page }) => {
  await ask(page, HERO);
  await ask(page, "Now by month");
  const stop = page.getByRole("button", { name: "■ Arrêter" });
  await expect(stop).toHaveCount(2);
  await stop.last().click(); // the follow-up, not sent yet
  await stop.first().click(); // the question running on the server
  await expect(page.getByText("Question arrêtée : rien n’a été enregistré.")).toHaveCount(2, { timeout: 30_000 });
  await expect(page.getByRole("link", { name: /Demander/ })).not.toContainText(/\d/);
});

test("an answer is downloaded, rated wrong, and reaches the administrators' list", async ({ page }) => {
  await ask(page, HERO);
  await expect(page.locator("span", { hasText: /^5 lignes$/ })).toBeVisible({ timeout: 30_000 });
  const [download] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: /Télécharger/ }).click()]);
  expect(download.suggestedFilename()).toMatch(/^what-was-net-revenue.*\.csv$/);
  const csv = (await (await download.createReadStream()).toArray()).join("");
  expect(csv.trim().split("\r\n")).toHaveLength(6); // header + 5 regions
  await page.getByRole("button", { name: "👎" }).click();
  await page.getByPlaceholder("Qu’est-ce qui ne va pas ? (facultatif)").fill("il manque les remboursements");
  await page.getByRole("button", { name: "Envoyer" }).click();
  await expect(page.getByText("signalée à l’administrateur, merci")).toBeVisible();
  const base = await page.getByLabel("Base interrogée").inputValue();
  await page.goto(`/bases/${base}/evaluation`);
  await expect(page.getByText("Réponses signalées par les utilisateurs (1)")).toBeVisible();
  await expect(page.getByText("« il manque les remboursements »")).toBeVisible();
  await page.getByRole("button", { name: "Ajouter aux questions de test" }).click();
  await expect(page.getByText("dans les questions de test (à enregistrer)")).toBeVisible();
});

test("the monitoring screen counts the questions asked", async ({ page }) => {
  await ask(page, HERO);
  await expect(page.locator("span", { hasText: /^5 lignes$/ })).toBeVisible({ timeout: 30_000 });
  await page.getByRole("link", { name: "Suivi" }).click();
  await expect(page.getByRole("heading", { name: "Suivi" })).toBeVisible();
  await expect(page.getByText("Questions par jour")).toBeVisible();
  await page.getByText("Tableau jour par jour").click();
  await expect(page.locator("td", { hasText: "Lumora" }).first()).toBeVisible();
  if (process.env.E2E_SCREENSHOT) await page.screenshot({ path: process.env.E2E_SCREENSHOT, fullPage: true });
});

test("the model proposes a table description, to review before saving", async ({ page }) => {
  const base = await page.getByLabel("Base interrogée").inputValue();
  await page.goto(`/bases/${base}`);
  await page.waitForLoadState("networkidle"); // the schema is read once more in development mode
  await page.getByRole("button", { name: "Décrire et annoter" }).first().click();
  const description = page.locator("textarea").first();
  await description.fill("");
  await page.getByRole("button", { name: "Proposer avec le modèle" }).click();
  await expect(description).toHaveValue(/description de démonstration/, { timeout: 30_000 });
  await expect(page.getByRole("button", { name: /Enregistrer \(1\)/ })).toBeVisible(); // not saved yet
});

test("the interface switches to English and back, and the question in progress goes on", async ({ page }) => {
  await ask(page, HERO);
  await page.getByRole("button", { name: "en", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Query the data" })).toBeVisible();
  await expect(page.getByRole("link", { name: /^Ask/ })).toBeVisible();
  await expect(page.locator("span", { hasText: /^5 rows$/ })).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText("Schema", { exact: true }).first()).toBeVisible(); // step labels too
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  if (process.env.E2E_SCREENSHOT_EN) await page.screenshot({ path: process.env.E2E_SCREENSHOT_EN, fullPage: true });
  await page.getByRole("button", { name: "fr", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Interroger les données" })).toBeVisible();
});
