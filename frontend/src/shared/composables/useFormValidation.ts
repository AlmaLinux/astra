type FormControl = HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;

function isFormControl(target: EventTarget | null): target is FormControl {
  return target instanceof HTMLInputElement || target instanceof HTMLSelectElement || target instanceof HTMLTextAreaElement;
}

function applyInvalidState(field: FormControl): void {
  field.classList.toggle("is-invalid", field.willValidate && !field.checkValidity());
}

/**
 * Bootstrap client-side validation for forms rendered with `novalidate` (which turns off the
 * browser's own bubbles in favour of Bootstrap's styles).
 *
 * - `validateForm(form)` gates a submit: it adds `was-validated`, focuses the first invalid
 *   control and returns whether the browser's constraint checks pass.
 * - Bind `onFieldBlur` to the form's `focusout` and `onFieldInput` to its `input`/`change`: a
 *   field gets `is-invalid` once the user leaves it, then follows every edit.
 *
 * `beforeValidate` runs before every check, so pages can apply `setCustomValidity()` rules.
 */
export function useFormValidation(beforeValidate?: () => void) {
  const touched = new WeakSet<FormControl>();

  function validateForm(form: HTMLFormElement): boolean {
    beforeValidate?.();
    form.classList.add("was-validated");
    if (form.checkValidity()) {
      return true;
    }
    form.querySelector<FormControl>("input:invalid, select:invalid, textarea:invalid")?.focus();
    return false;
  }

  /** For a form that posts natively: stops only an invalid submit. */
  function onNativeSubmit(event: Event): void {
    if (!validateForm(event.target as HTMLFormElement)) {
      event.preventDefault();
    }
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
      applyInvalidState(field);
    }
  }

  return { validateForm, onNativeSubmit, onFieldBlur, onFieldInput };
}
