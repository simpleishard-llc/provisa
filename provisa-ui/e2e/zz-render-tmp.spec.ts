import { test, expect } from "./coverage";
test.describe.configure({ timeout: 150_000 });
for (const width of [1280, 1900]) {
  test(`modeling ${width}`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/relationships?sqlModeling=open");
    const choice = page.getByTestId("sql-modeling-nl-choice");
    await expect(choice).toBeVisible({ timeout: 90_000 });
    await page.waitForTimeout(800);
    await choice.click();
    await page.waitForTimeout(400);
    await page.screenshot({ path: test.info().outputPath(`modeling-${width}.png`) });
  });
  test(`form ${width}`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    page.setDefaultTimeout(20_000);
    await page.goto("/commands");
    await page.getByTestId("commands-toggle-form").click();
    await page.getByTestId("command-type").click();
    await page.getByRole("option", { name: "Agent" }).click();
    for (const s of ["contract", "page", "instructions", "command"]) {
      await page.getByTestId(`agent-section-${s}`).click();
      if (await page.getByTestId("agent-add-setting").isVisible()) break;
    }
    await page.getByTestId("agent-add-setting").click();
    const row = page.getByTestId("agent-setting-0");
    await row.getByLabel("Name").fill("strict");
    await row.getByLabel("Type").click();
    await page.getByRole("option", { name: "One of a list" }).or(page.getByRole("option", { name: "Choice", exact: true })).first().click();
    await row.locator("textarea").first().fill("api\nsql_cypher\nany_join");
    await row.getByLabel("Default").click();
    await page.waitForTimeout(400);
    await page.screenshot({ path: test.info().outputPath(`form-${width}.png`) });
  });
}
