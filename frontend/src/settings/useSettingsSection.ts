// The state of one settings section: its data, edited in place, and the outcome of its last save.
// A form field's `saved` is the value the server holds, against which edits are unsaved.
import { computed, reactive, ref, toRaw, type Ref } from "vue";

import { formatListValue, parseListValue, type ListOptions } from "../shared/listValue";
import type { SettingsField, SettingsForm, SettingsPayload } from "./types";

export interface Notice {
  level: "success" | "info" | "warning" | "danger";
  text: string;
}

export type SectionName = "profile" | "emails" | "socials" | "keys" | "security" | "privacy" | "agreements" | "membership";

export function fieldValue(field: SettingsField): string {
  return field.widget === "checkbox" ? String(Boolean(field.checked)) : field.value;
}

function trackForm(form: SettingsForm): void {
  for (const field of form.fields) {
    // A browser shows the first option when the value matches none, and a bound select must agree.
    if (field.options?.length && !field.options.some((option) => option.value === field.value)) {
      field.value = field.options[0].value;
    }
    field.saved = fieldValue(field);
  }
}

export function useSettingsSection<Name extends SectionName>(
  name: Name,
  initial: SettingsPayload,
  forms: (data: SettingsPayload[Name]) => Record<string, SettingsForm | null> = () => ({}),
  // The fields edited as lists, which compare by what they would store.
  lists: Record<string, ListOptions> = {},
) {
  type Data = SettingsPayload[Name];

  const presentForms = (data: Data): Array<[string, SettingsForm]> =>
    Object.entries(forms(data)).filter((entry): entry is [string, SettingsForm] => entry[1] !== null);

  function track(data: Data): Data {
    for (const [, form] of presentForms(data)) {
      trackForm(form);
    }
    return data;
  }

  function isUnsaved(form: SettingsForm): boolean {
    return form.fields.some((field) => {
      const list = lists[field.name];
      const stored = (value: string) => (list ? formatListValue(parseListValue(value, list), list) : value);
      return stored(fieldValue(field)) !== stored(field.saved ?? "");
    });
  }

  // A copy: edits and field errors must not reach the caller's object.
  const data = ref(track(structuredClone(toRaw(initial[name])))) as Ref<Data>;
  const notices = ref<Notice[]>([]);
  const justSaved = ref(false);

  return reactive({
    name,
    data,
    notices,
    justSaved,
    unsaved: computed(() => presentForms(data.value).some(([, form]) => isUnsaved(form))),
    clear(): void {
      notices.value = [];
      justSaved.value = false;
    },
    /** Take the server's data, keeping every form that still has unsaved edits. */
    refresh(payload: SettingsPayload): void {
      const fresh = payload[name];
      const current = forms(data.value);
      for (const [key, form] of presentForms(track(fresh))) {
        const edited = current[key];
        if (edited && isUnsaved(edited)) {
          Object.assign(form, edited);
        }
      }
      data.value = fresh;
    },
  });
}

/** What every section offers, whatever its data. */
export interface SettingsSection {
  name: SectionName;
  notices: Notice[];
  justSaved: boolean;
  readonly unsaved: boolean;
  clear(): void;
  refresh(payload: SettingsPayload): void;
}
