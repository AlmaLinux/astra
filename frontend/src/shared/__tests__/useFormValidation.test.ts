import { afterEach, describe, expect, it } from "vitest";

import { useFormValidation } from "../composables/useFormValidation";

function buildForm(): { form: HTMLFormElement; name: HTMLInputElement; email: HTMLInputElement; city: HTMLInputElement } {
  // The city is as a server rejection leaves it: nothing wrong for the browser, marked by the page.
  document.body.innerHTML = `
    <form novalidate>
      <input id="name" name="name" required>
      <input id="email" name="email" type="email">
      <input id="city" name="city" class="is-invalid" value="Atlantis">
    </form>`;
  return {
    form: document.querySelector("form") as HTMLFormElement,
    name: document.getElementById("name") as HTMLInputElement,
    email: document.getElementById("email") as HTMLInputElement,
    city: document.getElementById("city") as HTMLInputElement,
  };
}

function type(field: HTMLInputElement, value: string): void {
  field.value = value;
  field.dispatchEvent(new Event("input", { bubbles: true }));
}

function leave(field: HTMLInputElement): void {
  field.dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
}

describe("useFormValidation", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("blocks an invalid submit, marks only the wrong controls and focuses the first", () => {
    const { form, name, email, city } = buildForm();
    const { validateForm } = useFormValidation();

    expect(validateForm(form)).toBe(false);
    expect(name.classList).toContain("is-invalid");
    expect(email.classList).not.toContain("is-invalid");
    expect(city.classList).toContain("is-invalid");
    // Bootstrap's was-validated would draw every other control as a success.
    expect(form.classList).not.toContain("was-validated");
    expect(document.activeElement).toBe(name);

    name.value = "Alice";
    expect(validateForm(form)).toBe(true);
    expect(name.classList).not.toContain("is-invalid");
  });

  it("keeps a server's mark until the field is edited", () => {
    const { form, name, city } = buildForm();
    const { validateForm, onFieldBlur, onFieldInput } = useFormValidation();
    form.addEventListener("focusout", onFieldBlur);
    form.addEventListener("input", onFieldInput);
    name.value = "Alice";

    leave(city);
    expect(validateForm(form)).toBe(true);
    expect(city.classList).toContain("is-invalid");

    type(city, "Geneva");
    expect(city.classList).not.toContain("is-invalid");
  });

  it("follows every edit after a submit, without the field being left", () => {
    const { form, name, email } = buildForm();
    const { validateForm, onFieldInput } = useFormValidation();
    form.addEventListener("input", onFieldInput);
    validateForm(form);

    type(name, "Alice");
    expect(name.classList).not.toContain("is-invalid");
    type(email, "not-an-email");
    expect(email.classList).toContain("is-invalid");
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
    expect(email.classList).toContain("is-invalid");

    email.value = "free@example.com";
    leave(email);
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

    leave(name);
    expect(name.classList).toContain("is-invalid");

    type(name, "Alice");
    expect(name.classList).not.toContain("is-invalid");
    type(name, "");
    expect(name.classList).toContain("is-invalid");
  });
});
