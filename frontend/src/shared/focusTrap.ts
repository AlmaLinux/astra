const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

export function focusables(container: Element | null): HTMLElement[] {
  return [...(container?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? [])];
}

/** Whether a click or tap on `target` puts the focus somewhere of its own: a control, or its label. */
export function takesFocus(target: EventTarget): boolean {
  return target instanceof Element && (target.matches(FOCUSABLE) || (target instanceof HTMLLabelElement && target.control !== null));
}

/** On a Tab keydown, wraps at either end of `container`, so focus stays in the dialog. */
export function keepTabInside(event: KeyboardEvent, container: Element | null, fallback: HTMLElement | null): void {
  if (event.key !== "Tab") {
    return;
  }
  const items = focusables(container);
  const edge = event.shiftKey ? items[0] : items.at(-1);
  const wrapTo = event.shiftKey ? items.at(-1) : items[0];
  // On the container itself (a click on its blank space), Shift+Tab would step out of it.
  const outside = !container?.contains(document.activeElement) || (event.shiftKey && document.activeElement === container);
  if (items.length === 0 || outside || document.activeElement === edge) {
    event.preventDefault();
    (wrapTo ?? fallback)?.focus();
  }
}
