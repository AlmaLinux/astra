/** A choice of a select field. */
export interface ServerFormOption {
  value: string;
  label: string;
}

/**
 * One Django form field as core.form_payloads.form_field_payload describes it.
 * Pages narrow `Widget` to the kinds their forms use; send-mail's multi-selects widen `Value`.
 */
export interface ServerFormField<Widget extends string = string, Value = string> {
  name: string;
  id: string;
  widget: Widget;
  value: Value;
  required: boolean;
  disabled: boolean;
  errors: string[];
  attrs: Record<string, string>;
  // Only checkboxes.
  checked?: boolean;
  // Only selects.
  options?: ServerFormOption[];
}

/** A form as core.form_payloads.form_payload sends it. */
export interface ServerFormApiPayload<Field> {
  is_bound: boolean;
  non_field_errors: string[];
  fields: Field[];
}

export interface ServerForm<Field = ServerFormField> {
  isBound: boolean;
  nonFieldErrors: string[];
  fields: Field[];
}

export function normalizeServerForm<Field>(payload: ServerFormApiPayload<Field>): ServerForm<Field>;
export function normalizeServerForm<ApiField, Field>(
  payload: ServerFormApiPayload<ApiField>,
  mapField: (field: ApiField) => Field,
): ServerForm<Field>;
export function normalizeServerForm<ApiField, Field>(
  payload: ServerFormApiPayload<ApiField>,
  mapField?: (field: ApiField) => Field,
): ServerForm<ApiField | Field> {
  return {
    isBound: payload.is_bound,
    nonFieldErrors: payload.non_field_errors,
    fields: mapField === undefined ? payload.fields : payload.fields.map(mapField),
  };
}

type FieldWithAttrs = { attrs: Record<string, string> } | null | undefined;

/** The field's widget class, or `fallback` when the form declares none. */
export function fieldClass(field: FieldWithAttrs, fallback = "form-control"): string {
  return field?.attrs.class || fallback;
}

/** The widget's HTML attrs to bind on the control; class and rows are bound separately. */
export function fieldAttrs(field: FieldWithAttrs): Record<string, string> {
  const { class: _class, rows: _rows, ...attrs } = field?.attrs ?? {};
  return attrs;
}
