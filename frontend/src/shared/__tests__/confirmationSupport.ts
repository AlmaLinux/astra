// What every page's confirmation does: it takes the focus and is scrolled into view if it isn't
// visible. jsdom has no layout, so what is checked is the request the browser gets.
import { expect, vi, type Mock } from "vitest";

export function watchScroll(): Mock {
  const scroll = vi.fn();
  Element.prototype.scrollIntoView = scroll;
  return scroll;
}

export function expectBroughtIntoView(line: Element, scroll: Mock): void {
  expect(document.activeElement).toBe(line);
  expect(scroll.mock.contexts.at(-1)).toBe(line);
  expect(scroll).toHaveBeenLastCalledWith({ block: "nearest", behavior: "instant" });
}
