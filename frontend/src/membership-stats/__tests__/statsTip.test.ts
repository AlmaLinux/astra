import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import StatsTip from "../components/StatsTip.vue";

// jsdom lays nothing out: a 1024x640 window, a tip 100 wide and 70 high, and a parent whose top
// the test places.
const HEIGHT = 70;
let parentTop = 0;

beforeEach(() => {
  vi.stubGlobal("innerHeight", 640);
  Object.defineProperties(HTMLElement.prototype, {
    offsetWidth: { configurable: true, get: () => 100 },
    offsetHeight: { configurable: true, get: () => HEIGHT },
    offsetParent: {
      configurable: true,
      get: () => ({ getBoundingClientRect: () => ({ left: 100, top: parentTop, bottom: parentTop + 240 }) }),
    },
  });
  vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(1024);
});

afterEach(() => {
  for (const name of ["offsetWidth", "offsetHeight", "offsetParent"]) {
    delete (HTMLElement.prototype as unknown as Record<string, unknown>)[name];
  }
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

/** Where the tip for a point `y` below the parent's top ends up in the window, and its arrow. */
async function tip(top: number, y: number): Promise<{ top: number; bottom: number; arrow: string }> {
  parentTop = top;
  const wrapper = mount(StatsTip, { props: { x: 50, y, title: "March 2027", lines: ["97"] } });
  await flushPromises();
  const element = wrapper.element as HTMLElement;
  const shown = top + Number.parseFloat(element.style.top);
  const arrow = element.classList.contains("stats-tip-bare")
    ? "none"
    : element.classList.contains("stats-tip-above") ? "down" : "up";
  return { top: shown, bottom: shown + HEIGHT, arrow };
}

describe("a tip", () => {
  it("hangs below its point, or above it where the window ends just below", async () => {
    expect(await tip(100, 200)).toMatchObject({ top: 300, arrow: "up" });
    const flipped = await tip(400, 200);
    expect(flipped.arrow).toBe("down");
    expect(flipped.bottom).toBeLessThan(600);
  });

  it.each([
    ["below", 500, 200],
    ["just below", 500, 160],
  ])("stays wholly in the window, without an arrow, when its point is %s it", async (_where, top, y) => {
    expect(await tip(top, y)).toEqual({ top: 562, bottom: 632, arrow: "none" });
  });

  it("stays wholly in the window, without an arrow, when its point is above it", async () => {
    // The chart is cut by the upper edge: its foot still shows.
    expect(await tip(-150, 100)).toEqual({ top: 8, bottom: 78, arrow: "none" });
  });

  it("is placed again as the page scrolls, and leaves with a chart that is scrolled away", async () => {
    // As when focusing a chart scrolls it into view after the tip has appeared.
    parentTop = 500;
    const wrapper = mount(StatsTip, { props: { x: 50, y: 200, title: "March 2027", lines: ["97"] } });
    await flushPromises();
    const top = () => parentTop + Number.parseFloat((wrapper.element as HTMLElement).style.top);
    const scroll = async (to: number) => {
      parentTop = to;
      document.dispatchEvent(new Event("scroll"));
      await flushPromises();
    };

    await scroll(100);
    expect(top()).toBe(300);
    expect(wrapper.classes()).not.toContain("stats-tip-bare");
    await scroll(-700);
    expect(top()).toBe(-500);
  });

  it("follows a new point back into sight", async () => {
    parentTop = -150;
    const wrapper = mount(StatsTip, { props: { x: 50, y: 100, title: "March 2027", lines: ["97"] } });
    await flushPromises();
    await wrapper.setProps({ y: 400 });
    await flushPromises();

    expect((wrapper.element as HTMLElement).style.top).toBe("400px");
    expect(wrapper.classes()).not.toContain("stats-tip-bare");
  });
});
