// Lookups and classes for the server-described fields of the settings forms.
import { fieldClass } from "../shared/serverForm";
import type { SettingsField, SettingsForm } from "./types";

export function fieldsByName(form: SettingsForm | null): Record<string, SettingsField> {
  return Object.fromEntries((form?.fields ?? []).map((field) => [field.name, field]));
}

export function findField(form: SettingsForm, name: string): SettingsField | null {
  return form?.fields.find((field) => field.name === name) || null;
}

export function hasFieldErrors(field: SettingsField | null): boolean {
  return (field?.errors.length ?? 0) > 0;
}

export function invalidFieldClass(field: SettingsField | null, fallback = "form-control"): string {
  const baseClass = fieldClass(field, fallback);
  return hasFieldErrors(field) ? `${baseClass} is-invalid` : baseClass;
}

export function checkboxFieldClass(field: SettingsField | null): string {
  const baseClass = (field?.attrs.class || "form-check-input").replace(/\bcustom-control-input\b/g, "form-check-input").trim() || "form-check-input";
  return hasFieldErrors(field) ? `${baseClass} is-invalid` : baseClass;
}
