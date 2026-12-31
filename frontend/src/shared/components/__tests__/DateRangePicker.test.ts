import { mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";
import { defineComponent, nextTick, ref } from "vue";

import DateRangePicker from "../DateRangePicker.vue";

interface Options {
  start?: string;
  end?: string;
  today?: string;
}

/** The picker as a page uses it: opened by a button, removed again on apply and cancel. */
async function open(options: Options = {}) {
  const applied: [string, string][] = [];
  const cancelled = vi.fn();
  const Host = defineComponent({
    components: { DateRangePicker },
    setup() {
      const shown = ref(false);
      const opener = ref<HTMLButtonElement | null>(null);
      return {
        shown,
        opener,
        start: options.start ?? "2026-11-02",
        end: options.end ?? "2026-12-31",
        today: options.today ?? "2026-12-31",
        summary: (days: number) => `${days} days`,
        apply: (from: string, to: string) => {
          applied.push([from, to]);
          shown.value = false;
        },
        cancel: () => {
          cancelled();
          shown.value = false;
        },
      };
    },
    template: `
      <button ref="opener" id="opener" type="button" @click="shown = true">Custom</button>
      <!-- AdminLTE makes the page's main part focusable by script. -->
      <main tabindex="-1"><canvas id="chart"></canvas></main>
      <input id="elsewhere">
      <a id="link" href="#there">Requests</a>
      <button id="period" type="button"><span id="period-text">Last 90 days</span></button>
      <label><span id="label-text">Search</span><input id="labelled"></label>
      <DateRangePicker v-if="shown" :start="start" :end="end" :today="today" :opener="opener"
        :summary="summary" @apply="apply" @cancel="cancel" />
    `,
  });
  const wrapper = mount(Host, { attachTo: document.body });
  await wrapper.get("#opener").trigger("click");
  await nextTick();
  return { wrapper, applied, cancelled };
}

function element<T extends HTMLElement = HTMLElement>(selector: string): T {
  const found = document.querySelector<T>(selector);
  expect(found, selector).not.toBeNull();
  return found!;
}

function field(label: "From" | "To"): HTMLInputElement {
  const found = [...document.querySelectorAll("label")].find((candidate) => candidate.textContent?.trim() === label);
  expect(found, label).toBeDefined();
  return found!.control as HTMLInputElement;
}

function fieldError(label: "From" | "To"): string {
  const input = field(label);
  const described = input.getAttribute("aria-describedby");
  if (input.getAttribute("aria-invalid") !== "true") {
    return "";
  }
  return document.getElementById(described ?? "")?.textContent?.trim() ?? "";
}

async function type(label: "From" | "To", text: string): Promise<void> {
  const input = field(label);
  input.focus();
  input.value = text;
  input.dispatchEvent(new Event("input", { bubbles: true }));
  await nextTick();
}

async function leave(label: "From" | "To"): Promise<void> {
  field(label).dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
  await nextTick();
}

function day(name: string): HTMLButtonElement {
  return element<HTMLButtonElement>(`[aria-label^="${name}"]`);
}

async function click(target: HTMLElement): Promise<void> {
  target.click();
  await nextTick();
  await nextTick();
}

async function press(key: string, target: Element = document.activeElement!): Promise<KeyboardEvent> {
  const event = new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true });
  target.dispatchEvent(event);
  await nextTick();
  await nextTick();
  return event;
}

function months(): string[] {
  return [...document.querySelectorAll('[role="grid"]')].map(
    (grid) => document.getElementById(grid.getAttribute("aria-labelledby")!)!.textContent!.trim(),
  );
}

function button(name: string): HTMLButtonElement {
  const found = [...document.querySelectorAll("button")].find(
    (candidate) => (candidate.getAttribute("aria-label") ?? candidate.textContent?.trim()) === name,
  );
  expect(found, name).toBeDefined();
  return found!;
}

function focusedName(): string | null {
  return document.activeElement?.getAttribute("aria-label") ?? null;
}

function sentence(): string {
  return element('[role="dialog"] [data-summary]').textContent!.trim();
}

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("DateRangePicker", () => {
  it("opens with the period shown now and the focus in From", async () => {
    await open();

    expect(field("From").value).toBe("Nov 2, 2026");
    expect(field("To").value).toBe("Dec 31, 2026");
    expect(field("From").type).toBe("text");
    expect(field("To").type).toBe("text");
    expect(document.activeElement).toBe(field("From"));
    expect(months()).toEqual(["November 2026", "December 2026"]);
    expect(element('[role="dialog"]').getAttribute("aria-label")).toBe("Custom period");
  });

  it("starts the weeks on Monday", async () => {
    await open();

    const grid = element('[role="grid"]');
    expect([...grid.querySelectorAll("th")].map((cell) => cell.textContent!.trim())).toEqual(
      ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"],
    );
    // November 1, 2026 is a Sunday.
    const firstWeek = [...grid.querySelectorAll("tbody tr")[0].querySelectorAll("td")].map((cell) => cell.textContent!.trim());
    expect(firstWeek).toEqual(["", "", "", "", "", "", "1"]);
  });

  it("names each day by its full date, and says which one is the start and the end", async () => {
    await open();

    expect(day("Monday, November 2").getAttribute("aria-label")).toBe("Monday, November 2, 2026, start");
    expect(day("Thursday, December 31").getAttribute("aria-label")).toBe("Thursday, December 31, 2026, end");
    expect(day("Tuesday, November 3").getAttribute("aria-label")).toBe("Tuesday, November 3, 2026");
  });

  it("takes dates typed either way, and the calendar follows without taking the focus", async () => {
    const { applied } = await open();

    await type("From", "2025-03-05");
    expect(months()).toEqual(["March 2025", "April 2025"]);
    expect(day("Wednesday, March 5, 2025").getAttribute("aria-label")).toContain("start");
    expect(document.activeElement).toBe(field("From"));

    await type("To", "april 9 2025");
    expect(months()).toEqual(["March 2025", "April 2025"]);
    expect(day("Wednesday, April 9, 2025").getAttribute("aria-label")).toContain("end");
    expect(document.activeElement).toBe(field("To"));

    await leave("To");
    expect(field("To").value).toBe("Apr 9, 2025");

    await click(button("Apply"));
    expect(applied).toEqual([["2025-03-05", "2025-04-09"]]);
  });

  it("puts the end's month on the right, also for a range longer than the two months", async () => {
    await open({ start: "2026-01-10", end: "2026-08-20" });

    expect(months()).toEqual(["July 2026", "August 2026"]);

    await type("From", "Jan 12, 2026");
    expect(months()).toEqual(["January 2026", "February 2026"]);
    await type("To", "Aug 19, 2026");
    expect(months()).toEqual(["July 2026", "August 2026"]);
  });

  it.each([
    ["To", "", "Enter a date."],
    ["To", "tomorrow", "Enter a date."],
    ["From", "Feb 30, 2026", "Enter a date."],
    ["To", "Nov 1, 2026", "The end can't be before the start."],
    ["To", "Jan 1, 2027", "The end can't be in the future."],
  ] as const)("refuses %s = %j at the field, on leaving it and on Apply", async (label, text, message) => {
    const { applied } = await open();

    await type(label, text);
    expect(fieldError(label)).toBe("");
    await leave(label);
    expect(fieldError(label)).toBe(message);

    button("Cancel").focus();
    await click(button("Apply"));
    expect(applied).toEqual([]);
    expect(fieldError(label)).toBe(message);
    expect(document.activeElement).toBe(field(label));
  });

  it("announces a message that takes the place of another, on leaving and on Apply, and each once", async () => {
    await open();
    // As AdminLTE's live region does: it speaks a message that is added to the page.
    const spoken: string[] = [];
    const listener = new MutationObserver((changes) => {
      for (const node of changes.flatMap((change) => [...change.addedNodes])) {
        if (node instanceof Element && node.matches(".invalid-feedback")) {
          spoken.push(node.textContent!);
        }
      }
    });
    listener.observe(document.body, { childList: true, subtree: true });

    await type("To", "");
    await leave("To");
    expect(spoken).toEqual(["Enter a date."]);

    await type("To", "Jan 1, 2027");
    await leave("To");
    await leave("To");
    expect(spoken).toEqual(["Enter a date.", "The end can't be in the future."]);
    expect(fieldError("To")).toBe("The end can't be in the future.");

    await type("To", "");
    await click(button("Apply"));
    expect(spoken).toEqual(["Enter a date.", "The end can't be in the future.", "Enter a date."]);
    await leave("To");
    await click(button("Apply"));
    expect(spoken).toHaveLength(3);
    expect(fieldError("To")).toBe("Enter a date.");
    listener.disconnect();
  });

  it("says a wrong date on Apply too, and goes to the first wrong field", async () => {
    const { applied } = await open();

    await type("From", "x");
    await type("To", "y");
    await click(button("Apply"));

    expect(applied).toEqual([]);
    expect(fieldError("From")).toBe("Enter a date.");
    expect(fieldError("To")).toBe("Enter a date.");
    expect(document.activeElement).toBe(field("From"));
  });

  it("takes the refusal of the end away when the start is corrected", async () => {
    await open();

    await type("From", "Dec 31, 2026");
    await type("To", "Dec 1, 2026");
    await leave("To");
    expect(fieldError("To")).toBe("The end can't be before the start.");

    await type("From", "Nov 1, 2026");
    expect(fieldError("To")).toBe("");
  });

  it("sets the start with the first click and the end with the second; an earlier second click is the start", async () => {
    const { applied } = await open();

    await click(day("Tuesday, November 10"));
    expect([field("From").value, field("To").value]).toEqual(["Nov 10, 2026", ""]);

    await click(day("Thursday, November 5"));
    expect([field("From").value, field("To").value]).toEqual(["Nov 5, 2026", ""]);

    await click(day("Friday, November 20"));
    expect([field("From").value, field("To").value]).toEqual(["Nov 5, 2026", "Nov 20, 2026"]);

    await click(day("Tuesday, December 1"));
    expect([field("From").value, field("To").value]).toEqual(["Dec 1, 2026", ""]);
    await click(day("Tuesday, December 1"));
    await click(button("Apply"));
    expect(applied).toEqual([["2026-12-01", "2026-12-01"]]);
  });

  it("doesn't complain about the end between the two clicks, but does on Apply", async () => {
    const { applied } = await open();
    field("To").focus();
    await leave("To");

    await click(day("Tuesday, November 10"));
    expect(fieldError("To")).toBe("");

    await click(button("Apply"));
    expect(applied).toEqual([]);
    expect(fieldError("To")).toBe("Enter a date.");
    expect(document.activeElement).toBe(field("To"));

    await click(day("Friday, November 20"));
    expect(fieldError("To")).toBe("");
  });

  it("offers no day after today and no month after the current one", async () => {
    await open({ start: "2026-11-02", end: "2026-12-15", today: "2026-12-15" });

    expect(day("Tuesday, December 15").disabled).toBe(false);
    expect(day("Wednesday, December 16").disabled).toBe(true);
    expect(button("Next month").getAttribute("aria-disabled")).toBe("true");
    await click(button("Next month"));
    expect(months()).toEqual(["November 2026", "December 2026"]);

    await click(button("Previous month"));
    expect(months()).toEqual(["October 2026", "November 2026"]);
    expect(button("Next month").getAttribute("aria-disabled")).toBe("false");
    await click(button("Next month"));
    expect(months()).toEqual(["November 2026", "December 2026"]);
  });

  it("shows one month on a phone, the one with the end", async () => {
    vi.stubGlobal("matchMedia", () => ({ matches: true, addEventListener: () => {}, removeEventListener: () => {} }));
    await open();

    expect(months()).toEqual(["December 2026"]);
    await click(button("Previous month"));
    expect(months()).toEqual(["November 2026"]);
  });

  it("passes the days of a valid period to the sentence, both ends counted", async () => {
    await open();
    expect(sentence()).toBe("60 days");

    await click(day("Thursday, December 31"));
    expect(sentence()).toBe("");
    await click(day("Thursday, December 31"));
    expect(sentence()).toBe("1 days");

    await type("To", "Dec 1, 2026");
    expect(sentence()).toBe("");
  });

  it.each(["Cancel", "Escape", "a click outside", "a click on a chart"])(
    "closes on %s without a change and gives the focus back to the button",
    async (way) => {
      const { applied, cancelled } = await open();
      await type("From", "Jan 1, 2026");

      if (way === "Cancel") {
        await click(button("Cancel"));
      } else if (way === "Escape") {
        await press("Escape");
      } else {
        // Where a browser puts the focus when the mouse goes down there.
        if (way === "a click on a chart") {
          element("main").focus();
          await click(element("#chart"));
        } else {
          field("From").blur();
          await click(element("body"));
        }
      }

      expect(document.querySelector('[role="dialog"]')).toBeNull();
      expect(cancelled).toHaveBeenCalledTimes(1);
      expect(applied).toEqual([]);
      expect(document.activeElement).toBe(element("#opener"));
    },
  );

  it.each([
    ["a field", "#elsewhere", "#elsewhere"],
    ["a link", "#link", "#link"],
    ["a button", "#period-text", "#period"],
    ["a label", "#label-text", "#labelled"],
  ])("closes on a click on %s and leaves the focus there", async (_, clicked, focused) => {
    const { cancelled } = await open();

    element(focused).focus();
    await click(element(clicked));

    expect(cancelled).toHaveBeenCalled();
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(document.activeElement).toBe(element(focused));
  });

  it("gives the focus back to the button after Apply", async () => {
    await open();

    await click(button("Apply"));

    expect(document.activeElement).toBe(element("#opener"));
  });

  it("closes without an error when a press on Cancel takes the focus from a field", async () => {
    vi.useFakeTimers();
    const errors = vi.fn();
    window.addEventListener("error", errors);
    await open();

    // The field's check waits for the click, which removes the picker.
    window.dispatchEvent(new Event("pointerdown"));
    await leave("From");
    await click(button("Cancel"));
    window.dispatchEvent(new Event("pointerup"));
    vi.runAllTimers();

    window.removeEventListener("error", errors);
    vi.useRealTimers();
    expect(errors).not.toHaveBeenCalled();
  });

  it("keeps Escape to itself", async () => {
    await open();
    const outer = vi.fn();
    window.addEventListener("keydown", outer);

    const event = await press("Escape");

    window.removeEventListener("keydown", outer);
    expect(event.defaultPrevented).toBe(true);
    expect(outer).not.toHaveBeenCalled();
  });

  it("stays open for clicks inside, on its button, and for a drag that ends outside", async () => {
    const { cancelled } = await open();

    await click(element('[role="dialog"]'));
    await click(button("Previous month"));
    await click(element("#opener"));
    field("From").dispatchEvent(new Event("pointerdown", { bubbles: true }));
    await click(element("#chart"));

    expect(cancelled).not.toHaveBeenCalled();
    await click(element("#chart"));
    expect(cancelled).toHaveBeenCalledTimes(1);
  });

  it("keeps Tab inside", async () => {
    await open();
    button("Apply").focus();

    await press("Tab");

    expect(document.activeElement).toBe(field("From"));
  });

  it("has one tab stop in the calendar, and moves by day, week and month", async () => {
    await open({ start: "2026-11-02", end: "2026-12-16" });
    const stops = () => [...document.querySelectorAll<HTMLElement>('[role="grid"] button[tabindex="0"]')];
    expect(stops().map((stop) => stop.getAttribute("aria-label"))).toEqual(["Wednesday, December 16, 2026, end"]);
    stops()[0].focus();

    for (const [key, expected] of [
      ["ArrowRight", "Thursday, December 17, 2026"],
      ["ArrowLeft", "Wednesday, December 16, 2026, end"],
      ["ArrowDown", "Wednesday, December 23, 2026"],
      ["ArrowUp", "Wednesday, December 16, 2026, end"],
      ["Home", "Monday, December 14, 2026"],
      ["End", "Sunday, December 20, 2026"],
      ["PageUp", "Friday, November 20, 2026"],
      ["PageUp", "Tuesday, October 20, 2026"],
      ["PageDown", "Friday, November 20, 2026"],
      ["PageDown", "Sunday, December 20, 2026"],
      // Nothing after today.
      ["PageDown", "Thursday, December 31, 2026"],
      ["ArrowRight", "Thursday, December 31, 2026"],
    ]) {
      const event = await press(key);
      expect(focusedName(), key).toBe(expected);
      expect(event.defaultPrevented, key).toBe(true);
      expect(stops(), key).toEqual([document.activeElement]);
    }
  });

  it("keeps a tab stop when the arrows leave its month behind", async () => {
    await open();

    await click(button("Previous month"));
    await click(button("Previous month"));

    expect(months()).toEqual(["September 2026", "October 2026"]);
    expect(document.querySelectorAll('[role="grid"] button[tabindex="0"]')).toHaveLength(1);
  });

  it("announces a change of month", async () => {
    await open();
    const status = element('[role="dialog"] [data-months-status]');
    expect(status.getAttribute("aria-live")).toBe("polite");
    day("Monday, November 2").focus();

    await press("PageUp");

    expect(status.textContent!.trim()).toBe("October 2026 and November 2026");
  });

  it("crosses a leap day and the turn of the year", async () => {
    await open({ start: "2028-01-31", end: "2028-01-31", today: "2028-03-10" });
    day("Monday, January 31").focus();

    await press("PageDown");
    expect(focusedName()).toBe("Tuesday, February 29, 2028");
    await press("ArrowRight");
    expect(focusedName()).toBe("Wednesday, March 1, 2028");

    await type("From", "Dec 31, 2027");
    day("Friday, December 31").focus();
    await press("ArrowRight");
    expect(focusedName()).toBe("Saturday, January 1, 2028");
  });

  it.each(["Pacific/Kiritimati", "Pacific/Pago_Pago"])("counts in UTC in a browser in %s", async (zone) => {
    vi.stubEnv("TZ", zone);
    // Local time is another day there.
    expect(new Date("2026-11-02T00:00:00Z").getTimezoneOffset()).not.toBe(0);
    const { applied } = await open();

    expect(field("From").value).toBe("Nov 2, 2026");
    expect(day("Monday, November 2").getAttribute("aria-label")).toContain("start");
    expect(day("Thursday, December 31").disabled).toBe(false);
    await type("From", "2026-12-30");
    await click(button("Apply"));
    expect(applied).toEqual([["2026-12-30", "2026-12-31"]]);
  });

  it("applies on Enter in a field", async () => {
    const { applied } = await open();

    element('[role="dialog"] form').dispatchEvent(new Event("submit", { cancelable: true }));
    await nextTick();

    expect(applied).toEqual([["2026-11-02", "2026-12-31"]]);
  });
});
