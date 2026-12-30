import { answerServerMessages, isFormControl, syncReason, type FormControl } from "../fieldMessages";

// Whether a mouse button or finger is down, i.e. a click may be on its way.
let pointerDown = false;
for (const [type, down] of [["pointerdown", true], ["pointerup", false], ["pointercancel", false]] as const) {
  window.addEventListener(type, () => (pointerDown = down), true);
}

/**
 * A message that appears moves what is below it. Leaving a field by pressing on Save must not move
 * the button from under the pointer before the click lands.
 */
function afterClick(run: () => void): void {
  if (pointerDown) {
    window.addEventListener("pointerup", () => window.setTimeout(run), { once: true });
  } else {
    run();
  }
}

/**
 * Bootstrap client-side validation for forms rendered with `novalidate` (which turns off the
 * browser's own bubbles in favour of Bootstrap's styles). Only wrong fields are styled, with
 * `is-invalid` and the browser's reason under them; there is no success state.
 *
 * - `validateForm(form)` gates a submit: it marks the invalid controls, focuses the first one
 *   and returns whether the browser's constraint checks pass.
 * - Bind `onFieldBlur` to the form's `focusout` and `onFieldInput` to its `input`/`change`: a
 *   field gets `is-invalid` once the user leaves it (or submits), then follows every edit. An
 *   edit also takes away what the server said about the field.
 *
 * A control the page marks `is-invalid` itself (a server refusal) keeps the mark until it is
 * edited. The page clears its field errors before posting again, so that a repeated refusal
 * puts the mark back.
 *
 * `beforeValidate` runs before every check, so pages can apply `setCustomValidity()` rules.
 */
export function useFormValidation(beforeValidate?: () => void) {
  // Controls that follow every edit.
  const touched = new WeakSet<FormControl>();
  // Controls whose mark may be taken off without an edit; any other mark is the page's.
  const marked = new WeakSet<FormControl>();

  function applyInvalidState(field: FormControl): void {
    if (field.willValidate && !field.checkValidity()) {
      field.classList.add("is-invalid");
      marked.add(field);
    } else if (marked.delete(field)) {
      field.classList.remove("is-invalid");
    }
    syncReason(field);
  }

  function validateForm(form: HTMLFormElement): boolean {
    beforeValidate?.();
    for (const field of form.querySelectorAll<FormControl>("input, select, textarea")) {
      touched.add(field);
      applyInvalidState(field);
    }
    if (form.checkValidity()) {
      return true;
    }
    form.querySelector<FormControl>("input:invalid, select:invalid, textarea:invalid")?.focus();
    return false;
  }

  function onFieldBlur(event: Event): void {
    const field = event.target;
    if (!isFormControl(field)) {
      return;
    }
    touched.add(field);
    afterClick(() => {
      beforeValidate?.();
      applyInvalidState(field);
    });
  }

  function onFieldInput(event: Event): void {
    const field = event.target;
    if (!(field instanceof HTMLElement)) {
      return;
    }
    answerServerMessages(field);
    if (!isFormControl(field)) {
      return;
    }
    beforeValidate?.();
    if (touched.has(field) || field.classList.contains("is-invalid")) {
      // An edit answers whatever marked the field.
      marked.add(field);
      applyInvalidState(field);
    }
  }

  return { validateForm, onFieldBlur, onFieldInput };
}
