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
- `label-hidden` keeps the label for screen readers only, for a control in a table cell whose
  column says what it is.
- The control stays in the page, which owns its type, binding and `is-invalid` class. Not so a
  select that Select2 takes over (`RemoteSelect.vue`): it binds `v-select2-invalid` from
  `shared/select2.ts`, never `class`, which would make the hidden select show again.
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
const { validateForm, showRefusal, problem, onFieldBlur, onFieldInput } = useFormValidation(applyCustomRules);
```

```vue
<form novalidate @submit.prevent="submit" @focusout="onFieldBlur" @input="onFieldInput" @change="onFieldInput">
  ...
  <FormProblemLine :problem="problem" prefix="Not saved yet" />
  <button type="submit">Save</button>
</form>
```

- `validateForm(form)` gates a submit: it gives the invalid controls `is-invalid`, goes to the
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

## The reason under a field

Every refused field says why in one message (`shared/fieldMessages.ts`):

- A message the page shows (the server's, or the page's own) is the one. Else
  `useFormValidation` adds the browser's reason, in our words for URLs and email addresses; a
  `setCustomValidity()` rule keeps its text. It goes when the value is right.
- Editing a field hides what the server said about its old value. A form whose errors follow the
  typing by itself is marked `data-live-errors`, and its messages are left alone.
- `FormField` ties the messages to the control with `aria-describedby` and `aria-invalid`. A
  control outside a `FormField` gets the reason next to it, tied the same way.

## Going to the problem

- After a server refusal, put the errors on the page (clearing them before the post, as above)
  and call `await showRefusal(form)`. It scrolls to the first refused field and focuses it,
  opening a closed tab, collapse or `<details>` on the way; a tab or toggle that opens a part
  names it in `aria-controls`. With no field to blame, it scrolls to the form's alert.
- `problem` with `FormProblemLine` says beside the button what keeps it from working, with a link
  to the field and the number of other problems.

## Unsaved changes

A page whose form takes real work asks before it is left with changes:

```ts
const guard = useUnsavedChanges(formRef, { name: () => savedName.value });
await guard.markSaved(); // once the form shows what is saved
```

```vue
<LeaveDialog :guard="guard" />  <!-- outside the form -->
```

- "Unsaved" means that what the form would post differs from what `markSaved()` saw; a change
  taken back does not count. `ignore` names fields that are not the person's work and `also` adds
  a change the fields don't show. `guard.unsaved` is the same answer for the page to show.
- After a successful save call `markSaved()` again. If the form can be edited while saving, pass
  it what `guard.snapshot()` gave before the post. A failed save leaves the changes unsaved.
- Links, the header search and forms the browser posts ask with the dialog; closing, reloading
  and Back ask with the browser's own question. New tabs and downloads don't ask.
- The page's own redirects go through `leavePage()` / `reloadPage()` (`shared/leaving.ts`), which
  never ask. An expired session goes to the login the same way, and the changes are lost. Script
  that takes the person somewhere they chose uses `navigate()`, which asks.

## AdminLTE's required labels

AdminLTE appends a screen-reader-only " (required)" to the label of every required control present
when the page loads. `core/base.html` removes it, since our own marker already says so and the
extra text would rename the field.
