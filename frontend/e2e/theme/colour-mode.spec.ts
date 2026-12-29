import { expect, test } from "../support/test";

import { loginViaForm } from "../support/auth";

import type { Page } from "@playwright/test";

const DARK_CANVAS = "rgb(0, 5, 24)";
const LIGHT_CANVAS = "rgb(250, 245, 245)";

const html = (page: Page) => page.locator("html");
const bodyBackground = (page: Page) => page.locator("body").evaluate((el) => getComputedStyle(el).backgroundColor);

async function chooseTheme(page: Page, value: "light" | "dark" | "auto"): Promise<void> {
  await page.getByRole("button", { name: "Choose colour theme" }).click();
  await page.locator(`[data-bs-theme-value="${value}"]`).click();
}

// As a visitor with no stored choice, the site follows my operating system's colour scheme.
test("theme-follows-os-preference", async ({ browser }) => {
  for (const [scheme, canvas] of [["dark", DARK_CANVAS], ["light", LIGHT_CANVAS]] as const) {
    const context = await browser.newContext({ colorScheme: scheme });
    const page = await context.newPage();
    await page.goto("/login/");
    await expect(html(page)).toHaveAttribute("data-bs-theme", scheme);
    await expect.poll(() => bodyBackground(page)).toBe(canvas);
    await context.close();
  }
});

// As a user, I can pick Light/Dark/Auto: the choice applies at once, survives reloads, is shared with the Django admin,
// and Auto hands control back to my operating system.
test("theme-chooser-persists-choice", async ({ browser }) => {
  const context = await browser.newContext({ colorScheme: "dark" });
  const page = await context.newPage();
  await page.goto("/login/");
  await expect(html(page)).toHaveAttribute("data-bs-theme", "dark");

  await chooseTheme(page, "light");
  await expect(html(page)).toHaveAttribute("data-bs-theme", "light");
  await expect.poll(() => bodyBackground(page)).toBe(LIGHT_CANVAS);

  await page.reload();
  await expect(html(page)).toHaveAttribute("data-bs-theme", "light");

  await loginViaForm(page, "admin", "admin-password");
  await expect(html(page)).toHaveAttribute("data-bs-theme", "light");
  await page.goto("/admin/");
  await expect(html(page)).toHaveAttribute("data-bs-theme", "light");

  await page.goto("/");
  await chooseTheme(page, "auto");
  await expect(html(page)).toHaveAttribute("data-bs-theme", "dark");
  await page.emulateMedia({ colorScheme: "light" });
  await expect(html(page)).toHaveAttribute("data-bs-theme", "light");
  await page.emulateMedia({ colorScheme: "dark" });
  await expect(html(page)).toHaveAttribute("data-bs-theme", "dark");
  await context.close();
});

// As a user in light mode, dropdown menus opened from the always-dark header still match the page, not the header.
test("theme-header-menus-follow-page", async ({ browser }) => {
  const context = await browser.newContext({ colorScheme: "light" });
  const page = await context.newPage();
  await loginViaForm(page, "admin", "admin-password");
  await page.goto("/users/");

  const header = page.locator("nav.app-header");
  const menu = page.locator("#global-search-menu");
  await expect(header).toHaveAttribute("data-bs-theme", "dark");
  await expect(menu).toHaveAttribute("data-bs-theme", "light");

  await page.emulateMedia({ colorScheme: "dark" });
  await expect(html(page)).toHaveAttribute("data-bs-theme", "dark");
  await expect(menu).toHaveAttribute("data-bs-theme", "dark");

  await chooseTheme(page, "light");
  await expect(menu).toHaveAttribute("data-bs-theme", "light");
  await expect(header).toHaveAttribute("data-bs-theme", "dark");
  await context.close();
});

// As a visitor with no stored choice, the chooser says "Auto" (not the light/dark my OS happens to resolve to).
test("theme-chooser-indicates-auto-by-default", async ({ browser }) => {
  for (const scheme of ["dark", "light"] as const) {
    const context = await browser.newContext({ colorScheme: scheme });
    const page = await context.newPage();
    await page.goto("/login/");
    await expect(html(page)).toHaveAttribute("data-bs-theme", scheme);

    const toggle = page.getByRole("button", { name: "Choose colour theme" });
    await expect(toggle.locator("[data-lte-theme-icon]:visible")).toHaveAttribute("data-lte-theme-icon", "auto");
    await toggle.click();
    for (const value of ["light", "dark", "auto"] as const) {
      await expect(page.locator(`[data-bs-theme-value="${value}"]`)).toHaveAttribute(
        "aria-pressed",
        value === "auto" ? "true" : "false",
      );
    }
    await context.close();
  }
});

// As a user, the chooser's toggle icon reflects the choice I made.
test("theme-chooser-icon-shows-choice", async ({ browser }) => {
  const context = await browser.newContext({ colorScheme: "dark" });
  const page = await context.newPage();
  await page.goto("/login/");

  const icons = ["light", "dark", "auto"] as const;
  const toggle = page.getByRole("button", { name: "Choose colour theme" });
  for (const choice of ["light", "dark", "auto"] as const) {
    await chooseTheme(page, choice);
    for (const icon of icons) {
      const locator = toggle.locator(`[data-lte-theme-icon="${icon}"]`);
      if (icon === choice) {
        await expect(locator).toBeVisible();
      } else {
        await expect(locator).toBeHidden();
      }
    }
  }
  await context.close();
});

// As a user pointing at a button, menu entry, page number or tab that is a link, I see the same colours as on a real
// button: its label never turns into the colour of its background.
test("theme-link-buttons-keep-their-colours-on-hover", async ({ browser }) => {
  const variants = ["primary", "secondary", "success", "danger", "warning", "info", "light", "dark"];
  const classes = [
    ...variants.flatMap((variant) => [`btn btn-${variant}`, `btn btn-outline-${variant}`]),
    "btn btn-link",
    "dropdown-item",
    "page-link active",
    "nav-link active",
  ];
  for (const colorScheme of ["light", "dark"] as const) {
    // Reduced motion switches Bootstrap's colour transitions off, so hover colours apply at once.
    const context = await browser.newContext({ colorScheme, reducedMotion: "reduce" });
    const page = await context.newPage();
    await loginViaForm(page, "regular01", "password");
    await page.goto("/user/regular01/");
    await page.locator(".app-main").evaluate((main, names) => {
      main.insertAdjacentHTML(
        "afterbegin",
        names.map((name, index) => `<div class="nav-pills"><a href="#" class="${name}" data-probe="a-${index}">Label</a>
          <button type="button" class="${name}" data-probe="button-${index}">Label</button></div>`).join(""),
      );
    }, classes);

    const hoveredColours = async (probe: string) => {
      const element = page.locator(`[data-probe="${probe}"]`);
      await element.hover();
      return element.evaluate(async (el) => {
        // The browser marks the element as hovered with the next frame.
        await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
        const style = getComputedStyle(el);
        return { color: style.color, background: style.backgroundColor, border: style.borderTopColor };
      });
    };
    for (const [index, name] of classes.entries()) {
      const link = await hoveredColours(`a-${index}`);
      expect.soft(link, `hovered ${name} link, ${colorScheme}`).toEqual(await hoveredColours(`button-${index}`));
    }
    // The blue button's label stays white on its darker blue.
    expect((await hoveredColours("a-0")).color).toBe("rgb(255, 255, 255)");
    await context.close();
  }
});
