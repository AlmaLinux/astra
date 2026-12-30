import AxeBuilder from "@axe-core/playwright";
import { expect, type Page } from "@playwright/test";

/**
 * Runs axe's rules over the page as it is now, in the light and the dark theme.
 * Call it once the content the page fetches is on screen. Every rule is on; add an exception only with its reason.
 */
export async function expectAccessible(page: Page): Promise<void> {
  await expect(page.getByText(/^Loading\b/)).toHaveCount(0);
  // The footer's scripts have run, so AdminLTE and Bootstrap have added their attributes.
  await page.waitForLoadState("load");

  for (const colorScheme of ["light", "dark"] as const) {
    // Without motion, colours change with the theme at once instead of fading through in-between values.
    await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
    await expect(page.locator("html")).toHaveAttribute("data-bs-theme", colorScheme);
    const { violations } = await new AxeBuilder({ page })
      // Email previews are sandboxed frames that run no script: the default mode waits on them for ever,
      // while this one gives up on a frame that does not answer.
      .setLegacyMode()
      // Card titles are h3/h5 straight under the page's h1 across most components; renumbering them is a
      // pass of its own (best practice, not a WCAG failure).
      .disableRules(["heading-order"])
      .analyze();
    expect.soft(
      violations.flatMap((violation) => violation.nodes.map((node) => `${violation.id}: ${node.target.join(" ")}`)),
      `${new URL(page.url()).pathname} (${colorScheme})`,
    ).toEqual([]);
  }
}
