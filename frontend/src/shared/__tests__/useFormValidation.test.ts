import { afterEach, describe, expect, it } from "vitest";

import { useFormValidation } from "../composables/useFormValidation";

function buildForm(): { form: HTMLFormElement; name: HTMLInputElement; email: HTMLInputElement } {
  document.body.innerHTML = `
    <form novalidate>
      <input id="name" name="name" required>
      <input id="email" name="email" type="email">
    </form>`;
  return {
    form: document.querySelector("form") as HTMLFormElement,
    name: document.getElementById("name") as HTMLInputElement,
    email: document.getElementById("email") as HTMLInputElement,
  };
}

function type(field: HTMLInputElement, value: string): void {
  field.value = value;
  field.dispatchEvent(new Event("input", { bubbles: true }));
}

describe("useFormValidation", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("blocks an invalid submit, shows Bootstrap's validated state and focuses the first invalid control", () => {
    const { form, name } = buildForm();
    const { validateForm } = useFormValidation();

    expect(validateForm(form)).toBe(false);
    expect(form.classList).toContain("was-validated");
    expect(document.activeElement).toBe(name);

    name.value = "Alice";
    expect(validateForm(form)).toBe(true);
  });

  it("runs the page's custom checks before every validation", () => {
    const { form, name, email } = buildForm();
    name.value = "Alice";
    const { validateForm, onFieldBlur } = useFormValidation(() =>
      email.setCustomValidity(email.value === "taken@example.com" ? "Taken." : ""),
    );
    form.addEventListener("focusout", onFieldBlur);

    email.value = "taken@example.com";
    expect(validateForm(form)).toBe(false);

    email.value = "free@example.com";
    email.dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
    expect(email.classList).not.toContain("is-invalid");
    expect(validateForm(form)).toBe(true);
  });

  it("marks a field invalid only once it was left, then follows each edit", () => {
    const { form, name } = buildForm();
    const { onFieldBlur, onFieldInput } = useFormValidation();
    form.addEventListener("focusout", onFieldBlur);
    form.addEventListener("input", onFieldInput);

    type(name, "");
    expect(name.classList).not.toContain("is-invalid");

    name.dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
    expect(name.classList).toContain("is-invalid");

    type(name, "Alice");
    expect(name.classList).not.toContain("is-invalid");
    type(name, "");
    expect(name.classList).toContain("is-invalid");
  });
});
