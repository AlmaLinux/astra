// Select2 hides the <select> and shows its own control after it. These carry a field's state over.
import type { Directive } from "vue";

/** What Select2 shows in place of its hidden select: the search field of a multiple one. */
export function visibleControl(control: HTMLElement): HTMLElement {
  if (!control.classList.contains("select2-hidden-accessible")) {
    return control;
  }
  const shown = control.nextElementSibling;
  return shown?.querySelector<HTMLElement>(".select2-search__field")
    ?? shown?.querySelector<HTMLElement>(".select2-selection")
    ?? control;
}

/** Tell screen readers on the visible control what the page says on the hidden one. */
function describeVisibleControl(select: HTMLSelectElement): void {
  const control = visibleControl(select);
  if (control === select) {
    return;
  }
  // The field's label points at the hidden select, so the shown control has to be named after it.
  const label = select.labels?.[0];
  if (label) {
    label.id ||= `${select.id}-label`;
    // Select2 names a single select's control after what is picked; that stays.
    const picked = (control.dataset.ownLabelledby ??= control.getAttribute("aria-labelledby") ?? "");
    control.setAttribute("aria-labelledby", [label.id, picked].filter(Boolean).join(" "));
    // A single select also shows what is picked in a text box of its own, which needs a name too.
    control.querySelector("[role='textbox']")?.setAttribute("aria-labelledby", label.id);
  }
  const invalid = select.getAttribute("aria-invalid");
  if (invalid === null) {
    control.removeAttribute("aria-invalid");
  } else {
    control.setAttribute("aria-invalid", invalid);
  }
  // Select2 may describe its control itself; that stays.
  const own = (control.dataset.ownDescribedby ??= control.getAttribute("aria-describedby") ?? "");
  const ids = [own, select.getAttribute("aria-describedby")].filter(Boolean).join(" ");
  if (ids) {
    control.setAttribute("aria-describedby", ids);
  } else {
    control.removeAttribute("aria-describedby");
  }
}

/** An opened single select searches in a field of its own, at the end of the page, which Select2 leaves without a name. */
export function nameOpenSearchField(select: HTMLSelectElement): void {
  const label = select.labels?.[0];
  if (label) {
    label.id ||= `${select.id}-label`;
    document.querySelector(".select2-container--open .select2-dropdown .select2-search__field")
      ?.setAttribute("aria-labelledby", label.id);
  }
}

const observers = new WeakMap<HTMLSelectElement, MutationObserver>();

/**
 * `v-select2-invalid="hasError"` on a select that Select2 takes over. Never bind such a select's
 * `class`: Vue would rewrite it, dropping Select2's class that hides it. The red border comes from
 * select2_overrides.css.
 */
export const vSelect2Invalid: Directive<HTMLSelectElement, boolean> = {
  mounted(select, { value }) {
    select.classList.toggle("is-invalid", value);
    const observer = new MutationObserver(() => describeVisibleControl(select));
    observer.observe(select, { attributeFilter: ["class", "aria-invalid", "aria-describedby"] });
    observers.set(select, observer);
  },
  updated(select, { value, oldValue }) {
    // Only on a change: an edit takes the mark off while the page still holds the error.
    if (value !== oldValue) {
      select.classList.toggle("is-invalid", value);
    }
  },
  unmounted(select) {
    observers.get(select)?.disconnect();
  },
};

/** Select2 reports picks through jQuery only; the form's `input` listeners need to hear of them. */
export function announcePick(select: HTMLSelectElement): void {
  select.dispatchEvent(new Event("input", { bubbles: true }));
}
