# Form validation standard

Forms are Django forms validated on the server, rendered by Vue from the API's form payload, and
checked in the browser with Bootstrap 5's validation styles before they are submitted.

## Server side (Django)

- Forms inherit from `core.forms_base.StyledForm` or `StyledModelForm`. They add Bootstrap widget
  classes, set the `required` attribute on required widgets and append `is-invalid` to widgets
  with errors.
- APIs describe a form with `core.form_payloads.form_payload()` / `form_field_payload()` (name, id,
  widget, value, required, errors, attrs) and reject a submission with
  `core.form_payloads.form_errors_response(form)`.
- The server is always the authority: client-side checks only save a round trip.

## Field markup (Vue)

Render every labelled control with `frontend/src/shared/components/FormField.vue`:

```vue
<FormField :field="field" label="Organization name" help-text="Shown publicly.">
  <input :id="field.id" v-model="field.value" :name="field.name" class="form-control"
         :class="{ 'is-invalid': field.errors.length }" :required="field.required" v-bind="field.attrs">
</FormField>
```

- It renders the label (pointing at `field.id`), the required marker (`*` plus visually hidden
  "Required"), the control from the default slot, help text (`help-text` or the `help` slot) and
  the field's server errors as `.invalid-feedback`.
- Without a server field, pass `input-id`, `required` and `errors` directly; they also override
  what `field` says (e.g. a field that is required only for some choices).
- `check` puts a checkbox before its label (`form-check` layout).
- `id` and `class` attributes go on the wrapper (e.g. `class="col-md-6"`).
- The control stays in the page, which owns its type, binding and `is-invalid` class.
- `ServerFormFields.vue` renders a whole simple server form with it.
- Put a refusal's errors on the fields with `applyFieldErrors()` (`shared/http.ts`) and show what
  it returns above the form: the form-wide errors, plus those of fields that aren't on view (a
  hidden input, a part the page has hidden with `v-show`, a name the form doesn't have).
- A question that doesn't apply goes in a hidden, disabled `<fieldset>`: its answer is kept on the
  page but neither checked nor sent.

## Client-side checks

Use `frontend/src/shared/composables/useFormValidation.ts` on every form marked `novalidate`
(which turns off the browser's bubbles in favour of Bootstrap's styles):

```ts
const { validateForm, onFieldBlur, onFieldInput } = useFormValidation(applyCustomRules);
```

```vue
<form novalidate @submit.prevent="submit" @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
```

- `validateForm(form)` gates a submit: it gives the invalid controls `is-invalid`, focuses the
  first one and returns whether the browser's constraint checks (`required`, `type`, `pattern`,
  `min`, ...) pass. Submit handlers return early when it is false.
- `onFieldBlur` / `onFieldInput` give a field `is-invalid` once the user has left it, then follow
  every edit.
- Only wrong fields are styled. Never add `was-validated` or `is-valid`: Bootstrap's success
  styling would also cover the fields the server refused.
- A refused field keeps its `is-invalid` until it is edited. Every control therefore binds the
  class to its server errors (as above), and the page clears those errors before posting again
  (`applyFieldErrors(fields, {})`), so that a repeated refusal marks the field again.
- The optional callback runs before every check; use it for page rules via `setCustomValidity()`
  (e.g. the mirror membership domain and pull request URLs).

## AdminLTE's required labels

AdminLTE appends a screen-reader-only " (required)" to the label of every required control present
when the page loads. `core/base.html` removes it, since our own marker already says so and the
extra text would rename the field.
