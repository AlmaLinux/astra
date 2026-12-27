type FormControl = HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;

function isFormControl(target: EventTarget | null): target is FormControl {
  return target instanceof HTMLInputElement || target instanceof HTMLSelectElement || target instanceof HTMLTextAreaElement;
}

/**
 * Bootstrap client-side validation for forms rendered with `novalidate` (which turns off the
 * browser's own bubbles in favour of Bootstrap's styles). Only wrong fields are styled, with
 * `is-invalid`; there is no success state.
 *
 * - `validateForm(form)` gates a submit: it marks the invalid controls, focuses the first one
 *   and returns whether the browser's constraint checks pass.
 * - Bind `onFieldBlur` to the form's `focusout` and `onFieldInput` to its `input`/`change`: a
 *   field gets `is-invalid` once the user leaves it (or submits), then follows every edit.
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
    if (!isFormControl(event.target)) {
      return;
    }
    touched.add(event.target);
    beforeValidate?.();
    applyInvalidState(event.target);
  }

  function onFieldInput(event: Event): void {
    const field = event.target;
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
