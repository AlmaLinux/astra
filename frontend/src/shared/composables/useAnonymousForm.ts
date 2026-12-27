import { ref, type Ref } from "vue";

import { applyFieldErrors, errorMessage, getJson, postJson, type ApiFormResult } from "../http";
import { normalizeServerForm, type ServerForm, type ServerFormApiPayload, type ServerFormField } from "../serverForm";
import { useLatestRequest } from "./useLatestRequest";

/**
 * The anonymous auth pages (/api/v1/auth/...): GET `apiUrl` describes the form (plus any `Extra`
 * data the page shows), POST `apiUrl` submits it. The visitor has no CSRF cookie yet, so the page
 * hands over its token.
 *
 * `query` (e.g. "?token=...") is appended to both calls. A rejected submit puts the field errors
 * on the form and form-wide ones in `nonFieldErrors`; nothing is thrown.
 */
export function useAnonymousForm<Extra extends object = Record<never, never>>(apiUrl: string, csrfToken: string) {
  const { isLoading, error: loadError, run } = useLatestRequest();
  const page: Ref<(Extra & { form: ServerForm }) | null> = ref(null);
  const isSubmitting = ref(false);

  function load(query = ""): Promise<boolean> {
    return run(
      () => getJson<Extra & { form: ServerFormApiPayload<ServerFormField> }>(`${apiUrl}${query}`),
      (payload) => {
        page.value = { ...payload, form: normalizeServerForm(payload.form) };
      },
      (failure) => errorMessage(failure, "Unable to load this page. Please try again."),
    );
  }

  /** POST the form's values; the result is returned whether it was accepted or not. */
  async function submit<T = Record<string, unknown>>(query = ""): Promise<ApiFormResult<T>> {
    const form = page.value!.form;
    const body = Object.fromEntries(
      form.fields.map((field) => [field.name, field.widget === "checkbox" ? Boolean(field.checked) : field.value]),
    );
    isSubmitting.value = true;
    // Cleared first, so a field refused again is marked again (see useFormValidation).
    applyFieldErrors(form.fields, {});
    const result = await postJson<T>(`${apiUrl}${query}`, body, undefined, "POST", { "X-CSRFToken": csrfToken });
    isSubmitting.value = false;
    if (!result.ok) {
      const formWide = applyFieldErrors(form.fields, result.errors);
      form.nonFieldErrors = result.error ? [...formWide, result.error] : formWide;
    }
    return result;
  }

  return { page, isLoading, loadError, isSubmitting, load, submit };
}
