/**
 * Save / save-as for the ComposeCard email editor.
 *
 * templated_email.js reports confirmed Save and Save-as dialogs as document events.
 * `useComposeSaveHandlers()` posts the compose content to the URLs ComposeCard renders
 * on its container, reports the outcome in the compose's notice modal, and selects a
 * newly created template.
 */
import { nextTick, onBeforeUnmount, type Ref } from "vue";

import { postForm, type ApiFormResult } from "../shared/http";
import { fillUrlTemplate } from "../shared/urlTemplates";
import type { ComposeTemplateOption } from "./types";

export interface ComposeValues {
  subject: string;
  html: string;
  text: string;
}

/** The instance API templated_email.js creates for each compose container. */
export interface ComposeInstance {
  container: HTMLElement;
  getValues: () => ComposeValues;
  setValues: (values: ComposeValues) => void;
  getTemplateId: () => string;
  setTemplateId: (id: string) => void;
  // Shows the compose's notice modal; the project avoids browser alerts.
  notify: (title: string, message: string) => void;
  // Makes the given (default: current) content the reference for the "Unsaved changes" badge and Restore.
  markBaseline: (values?: ComposeValues) => void;
  setRestoreEnabled: (enabled: boolean) => void;
}

/** The compose instance templated_email.js made for the card inside `root`, once initAll has run. */
export function findComposeInstance(root: HTMLElement | null): ComposeInstance | null {
  const instances = window.TemplatedEmailComposeRegistry?.getAll() ?? [];
  return instances.find((instance) => root !== null && root.contains(instance.container)) ?? null;
}

/** The editor API's rejection (e.g. a duplicate name or a template syntax error) as notice text. */
function failureText(result: ApiFormResult<unknown>): string {
  return [result.error, ...Object.values(result.errors).flat()].filter(Boolean).join(" ")
    || "Something went wrong. Please try again.";
}

function composeFormData(instance: ComposeInstance): FormData {
  const values = instance.getValues();
  const data = new FormData();
  data.append("subject", values.subject);
  data.append("html_content", values.html);
  data.append("text_content", values.text);
  return data;
}

export interface UseComposeSaveOptions {
  /** Reactive list of template options rendered into the compose `<select>`; extended on save-as. */
  templateOptions: Ref<ComposeTemplateOption[]>;
  /** Reactive selected template id, updated on save-as. */
  selectedTemplateId: Ref<number | null>;
  /**
   * Called after a successful save or save-as, before the new state re-renders the
   * compose card (e.g. to keep uncontrolled inputs' values).
   */
  onAfterSave?: () => void;
}

/**
 * Wire up the `templated-email-compose:save-confirmed` and `:save-as-confirmed`
 * document events until the calling component unmounts.
 */
export function useComposeSaveHandlers(options: UseComposeSaveOptions): void {
  async function handleSaveConfirmed(event: Event): Promise<void> {
    const instance = (event as CustomEvent<{ instance: ComposeInstance }>).detail.instance;
    // The Save button stays disabled until a template is selected.
    const templateId = instance.getTemplateId();
    if (!templateId) {
      return;
    }
    const url = fillUrlTemplate(instance.container.dataset.composeSaveUrlTemplate!, "__template_id__", templateId);

    const result = await postForm(url, composeFormData(instance));
    if (!result.ok) {
      instance.notify("Template not saved", failureText(result));
      return;
    }
    instance.notify("Template saved", "The selected template now has the current subject and contents.");
    instance.markBaseline();
    options.onAfterSave?.();
  }

  async function handleSaveAsConfirmed(event: Event): Promise<void> {
    const { instance, name } = (event as CustomEvent<{ instance: ComposeInstance; name: string }>).detail;
    const data = composeFormData(instance);
    // templated_email.js only confirms a non-blank, trimmed name.
    data.append("name", name);

    const result = await postForm<{ id: number; name: string }>(instance.container.dataset.composeSaveAsUrl!, data);
    if (!result.ok || result.data === null) {
      instance.notify("Template not created", failureText(result));
      return;
    }
    const created = result.data;
    instance.notify("Template created", `Created "${created.name}" from the current subject and contents.`);

    options.templateOptions.value = [...options.templateOptions.value, { id: created.id, name: created.name }];
    options.selectedTemplateId.value = created.id;
    options.onAfterSave?.();

    // Once Vue renders the new option, let templated_email.js treat it as the loaded template.
    await nextTick();
    instance.setTemplateId(String(created.id));
    instance.markBaseline();
    instance.setRestoreEnabled(true);
  }

  document.addEventListener("templated-email-compose:save-confirmed", handleSaveConfirmed);
  document.addEventListener("templated-email-compose:save-as-confirmed", handleSaveAsConfirmed);

  onBeforeUnmount(() => {
    document.removeEventListener("templated-email-compose:save-confirmed", handleSaveConfirmed);
    document.removeEventListener("templated-email-compose:save-as-confirmed", handleSaveAsConfirmed);
  });
}
