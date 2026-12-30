// Finds what a refused form shows as wrong, and takes the person there.
import { nextTick } from "vue";

import { fieldContainer, isFormControl, messagesIn } from "./fieldMessages";

export interface FormProblem {
  // The field's label, and what is said after it.
  label: string;
  detail: string;
  // Fields with a problem, this one included.
  count: number;
  href: string;
  go: () => void;
}

interface Refused {
  container: HTMLElement;
  control: HTMLElement | null;
}

const CONTROLS = "input:not([type=hidden]):not(:disabled), select:not(:disabled), textarea:not(:disabled), [contenteditable='true']";
const OUT_OF_VIEW = '[hidden], [style*="display: none"]';
// Closed by class, so the user (and we) can open them.
const CLOSED = ".collapse:not(.show), .tab-pane:not(.active), details:not([open])";

/** The fields marked or with a message under them, in the order they appear. */
function refusedFields(form: HTMLElement): Refused[] {
  const found = new Map<HTMLElement, HTMLElement | null>();
  for (const element of form.querySelectorAll<HTMLElement>(`${CONTROLS}, .invalid-feedback`)) {
    const isMessage = element.classList.contains("invalid-feedback");
    if (!element.classList.contains(isMessage ? "d-block" : "is-invalid") || element.closest(OUT_OF_VIEW)) {
      continue;
    }
    const container = fieldContainer(element);
    if (!found.has(container)) {
      found.set(container, isMessage ? container.querySelector<HTMLElement>(CONTROLS) : element);
    }
  }
  return [...found].map(([container, control]) => ({ container, control }));
}

function labelText(form: HTMLElement, { container, control }: Refused): string {
  const label = [...form.querySelectorAll("label")].find((candidate) => control?.id && candidate.htmlFor === control.id)
    ?? container.querySelector("label, .form-label");
  const copy = label?.cloneNode(true) as Element | undefined;
  // The required marker.
  copy?.querySelectorAll('.visually-hidden, [aria-hidden="true"]').forEach((extra) => extra.remove());
  const text = copy?.textContent?.trim() || control?.getAttribute("aria-label") || "A field";
  // Asides such as "(optional)" or "(upload)" don't name the field.
  return text.replace(/\s*\([^()]*\)\s*$/, "").replace(/[\s.:]+$/, "");
}

function detail({ container, control }: Refused): string {
  const message = messagesIn(container).find((candidate) => !candidate.classList.contains("d-none"))?.textContent?.trim()
    ?? "";
  if (control instanceof HTMLInputElement && control.type === "file" && control.accept.startsWith("image")) {
    return " needs a valid image.";
  }
  const validity = isFormControl(control) ? control.validity : null;
  if (message === "This field is required." || validity?.valueMissing) {
    return " is required.";
  }
  if (control instanceof HTMLInputElement && validity?.typeMismatch) {
    return control.type === "url" ? " needs a full address." : " needs an email address.";
  }
  return `: ${message || (isFormControl(control) ? control.validationMessage : "")}`;
}

/** What Select2 shows in place of its hidden select. */
function visibleControl(control: HTMLElement): HTMLElement {
  if (!control.classList.contains("select2-hidden-accessible")) {
    return control;
  }
  return control.nextElementSibling?.querySelector<HTMLElement>(".select2-search__field, .select2-selection") ?? control;
}

/** The closed tabs and collapsed parts around `element`, outermost first. */
function closedAround(element: HTMLElement): HTMLElement[] {
  const closed: HTMLElement[] = [];
  for (let part = element.parentElement; part; part = part.parentElement) {
    if (part.matches(CLOSED)) {
      closed.unshift(part);
    }
  }
  return closed;
}

/** Open a part as a click on its toggle would, so the page knows. */
async function open(part: HTMLElement): Promise<void> {
  if (part instanceof HTMLDetailsElement) {
    part.open = true;
  } else {
    (part.getRootNode() as Document).querySelector<HTMLElement>(`[aria-controls="${part.id}"]`)?.click();
  }
  await nextTick();
}

// Scrolling is smooth or instant as the reader prefers: Bootstrap sets `scroll-behavior` by it.
function scrollTo(element: Element): void {
  element.scrollIntoView?.({ block: "center" });
}

async function goTo({ container, control }: Refused): Promise<void> {
  // With nothing to open, the focus moves at once.
  for (const part of closedAround(control ?? container)) {
    await open(part);
  }
  scrollTo(container);
  if (control) {
    visibleControl(control).focus({ preventScroll: true });
  }
}

/** The first problem a field of `form` shows, for the line beside the button. */
export function firstProblem(form: HTMLElement): FormProblem | null {
  const refused = refusedFields(form);
  const first = refused[0];
  if (!first) {
    return null;
  }
  return {
    label: labelText(form, first),
    detail: detail(first),
    count: refused.length,
    href: `#${first.control?.id ?? ""}`,
    go: () => void goTo(first),
  };
}

/** Scroll to the first refused field and focus it, or else to the alert that says what is wrong. */
export function goToProblem(form: HTMLElement): void {
  const first = refusedFields(form)[0];
  if (first) {
    void goTo(first);
    return;
  }
  const alert = form.querySelector(".alert-danger") ?? form.querySelector(".alert-warning");
  if (alert) {
    scrollTo(alert);
  }
}
