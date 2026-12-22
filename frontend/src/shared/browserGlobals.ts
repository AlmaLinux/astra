// jQuery and select2 are page scripts from the admin theme's statics, not part of the bundle,
// so every lookup tolerates their absence.

export type Select2Event = { params?: { data?: { id?: unknown; text?: unknown } } };

export interface JQueryElement {
  select2?: (options?: unknown) => void;
  on?: (events: string, handler: (event: Select2Event) => void) => void;
  trigger?: (eventName: string) => void;
  val?: () => unknown;
}

export type JQueryFunction = ((element: Element) => JQueryElement) & { fn?: { select2?: unknown } };

/** The page's jQuery when select2 is loaded on it, else null: the plain <select> then works unenhanced. */
export function select2JQuery(): JQueryFunction | null {
  const globals = window as typeof window & { jQuery?: JQueryFunction; $?: JQueryFunction };
  const jquery = globals.jQuery || globals.$;
  return typeof jquery?.fn?.select2 === "function" ? jquery : null;
}
