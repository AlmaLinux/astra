/**
 * State and actions of a ComposeCard: the subject and bodies being edited, the saved baseline
 * (for the "Unsaved changes" badge and Restore), template loading, the debounced live preview,
 * and saving over a template or as a new one. The page owns the composable; ComposeCard renders it.
 */
import { computed, onBeforeUnmount, ref, watch } from "vue";

import { getJson, postForm, type ApiFormResult } from "../shared/http";
import { emailTemplateContentUrl, fillUrlTemplate } from "../shared/urlTemplates";
import { htmlToPlainText } from "./htmlToPlainText";
import type { ComposePreview, ComposeTemplateOption, EmailCheck, TemplateUses } from "./types";

export interface ComposeValues {
  subject: string;
  html: string;
  text: string;
}

export interface UseComposeCardOptions {
  /** A function: the preview URL can depend on page state (e.g. the voter being previewed). */
  previewUrl: () => string;
  /** Given both (only to operators who may save templates), the card offers Restore/Save/Save as. */
  saveUrlTemplate?: string | null;
  saveAsUrl?: string | null;
  /** Page state the preview endpoint needs besides the content, e.g. an election's unsaved details. */
  extraPreviewFields?: () => Record<string, string>;
  /** Called once Save as has created (and selected) a template. */
  onTemplateCreated?: (templateId: number) => void;
  /** Posted with Save as besides the content. */
  extraSaveAsFields?: Record<string, string>;
  initial?: {
    values?: ComposeValues;
    preview?: ComposePreview;
    check?: EmailCheck | null;
    templateOptions?: ComposeTemplateOption[];
    selectedTemplateId?: number | null;
  };
}

// Typing is previewed once it settles.
const PREVIEW_DEBOUNCE_MS = 50;

/** The API's rejection (e.g. a duplicate name or a template syntax error) as dialog text. */
function failureText(result: ApiFormResult<unknown>): string {
  return [result.error, ...Object.values(result.errors).flat()].filter(Boolean).join(" ")
    || "Something went wrong. Please try again.";
}

export function useComposeCard(options: UseComposeCardOptions) {
  const initialValues = options.initial?.values ?? { subject: "", html: "", text: "" };
  const subject = ref(initialValues.subject);
  const html = ref(initialValues.html);
  const text = ref(initialValues.text);
  const baseline = ref<ComposeValues>({ ...initialValues });
  // Restore has nothing to go back to until a template or saved content was loaded.
  const restorable = ref(false);

  const templateOptions = ref<ComposeTemplateOption[]>(options.initial?.templateOptions ?? []);
  const selectedTemplateId = ref<number | null>(options.initial?.selectedTemplateId ?? null);

  const preview = ref<ComposePreview>(options.initial?.preview ?? { subject: "", html: "", text: "" });
  // Why the server refused to render the current content; empty when the preview is current.
  const previewError = ref("");
  // What the preview endpoint found wrong with the content, for the pages it tells.
  const check = ref<EmailCheck | null>(options.initial?.check ?? null);
  // Who relies on the template Save is asking about.
  const uses = ref<TemplateUses | null>(null);

  const dialog = ref<"save" | "save-as" | null>(null);
  const dialogError = ref("");
  const busy = ref(false);
  const notice = ref<{ title: string; message: string } | null>(null);

  const canSave = Boolean(options.saveUrlTemplate && options.saveAsUrl);

  let previewTimer: number | undefined;
  // Only the newest request may update the preview: responses can arrive out of order.
  let previewVersion = 0;
  // The content the preview on show was rendered from, so an edit that settles back on it is not previewed again.
  let previewedContent = "";

  function values(): ComposeValues {
    return { subject: subject.value, html: html.value, text: text.value };
  }

  const dirty = computed(() => (
    subject.value !== baseline.value.subject || html.value !== baseline.value.html || text.value !== baseline.value.text
  ));

  function setValues(next: ComposeValues): void {
    subject.value = next.subject;
    html.value = next.html;
    text.value = next.text;
  }

  function markSaved(): void {
    baseline.value = values();
    restorable.value = true;
  }

  /**
   * Show server-side content (a template, or what an election has saved) as the saved state.
   * The preview on show is taken to match it; a caller that has none calls `refreshPreview()`.
   */
  function load(content: ComposeValues, templateId?: number | null): void {
    setValues(content);
    if (templateId !== undefined) {
      selectedTemplateId.value = templateId;
    }
    markSaved();
    previewedContent = JSON.stringify(values());
  }

  function restore(): void {
    setValues(baseline.value);
  }

  function copyHtmlToText(): void {
    text.value = htmlToPlainText(html.value);
  }

  async function pickTemplate(templateId: number | null): Promise<void> {
    selectedTemplateId.value = templateId;
    if (templateId === null) {
      return;
    }
    try {
      const content = await getJson<{ subject: string; html_content: string; text_content: string }>(
        emailTemplateContentUrl(templateId),
      );
      // The operator may have picked another template while this one was loading.
      if (selectedTemplateId.value === templateId) {
        load({ subject: content.subject, html: content.html_content, text: content.text_content });
        await refreshPreview();
      }
    } catch {
      notice.value = { title: "Template not loaded", message: "The template could not be loaded. Please try again." };
    }
  }

  function composeFormData(): FormData {
    const data = new FormData();
    data.append("subject", subject.value);
    data.append("html_content", html.value);
    data.append("text_content", text.value);
    return data;
  }

  /** Posts the content to a save endpoint; a refusal stays in the open dialog. */
  async function post<T>(url: string, data: FormData): Promise<T | null> {
    busy.value = true;
    dialogError.value = "";
    const result = await postForm<T>(url, data);
    busy.value = false;
    if (!result.ok || result.data === null) {
      dialogError.value = failureText(result);
      return null;
    }
    dialog.value = null;
    markSaved();
    return result.data;
  }

  /** Opens the Save dialog, which says what relies on the selected template. */
  async function askSave(): Promise<void> {
    if (selectedTemplateId.value === null) {
      return;
    }
    try {
      uses.value = (await getJson<{ uses: TemplateUses }>(emailTemplateContentUrl(selectedTemplateId.value))).uses;
    } catch {
      notice.value = { title: "Template not saved", message: "The template could not be checked. Please try again." };
      return;
    }
    dialogError.value = "";
    dialog.value = "save";
  }

  async function save(): Promise<void> {
    // The Save button stays disabled until a template is selected.
    if (selectedTemplateId.value === null || !options.saveUrlTemplate) {
      return;
    }
    const url = fillUrlTemplate(options.saveUrlTemplate, "__template_id__", selectedTemplateId.value);
    if (await post(url, composeFormData()) !== null) {
      notice.value = { title: "Template saved", message: "The selected template now has the current subject and contents." };
    }
  }

  async function saveAs(name: string): Promise<void> {
    const data = composeFormData();
    data.append("name", name);
    for (const [key, value] of Object.entries(options.extraSaveAsFields ?? {})) {
      data.append(key, value);
    }
    const created = await post<{ id: number; name: string }>(options.saveAsUrl!, data);
    if (created === null) {
      return;
    }
    templateOptions.value = [...templateOptions.value, { id: created.id, name: created.name }];
    selectedTemplateId.value = created.id;
    notice.value = { title: "Template created", message: `Created "${created.name}" from the current subject and contents.` };
    options.onTemplateCreated?.(created.id);
  }

  async function refreshPreview(): Promise<void> {
    window.clearTimeout(previewTimer);
    const version = ++previewVersion;
    const data = composeFormData();
    for (const [name, value] of Object.entries(options.extraPreviewFields?.() ?? {})) {
      data.append(name, value);
    }
    previewedContent = JSON.stringify(values());
    const result = await postForm<ComposePreview & { check?: EmailCheck }>(options.previewUrl(), data);
    if (version !== previewVersion) {
      return;
    }
    if (result.data !== null) {
      check.value = result.data.check ?? null;
    }
    if (result.ok) {
      preview.value = result.data!;
      previewError.value = "";
    } else if (result.data !== null) {
      // An answer that refuses the content; a failed request is transient and keeps what is shown.
      previewError.value = result.error;
    }
  }

  watch([subject, html, text], () => {
    window.clearTimeout(previewTimer);
    previewTimer = window.setTimeout(() => {
      if (JSON.stringify(values()) !== previewedContent) {
        void refreshPreview();
      }
    }, PREVIEW_DEBOUNCE_MS);
  });

  onBeforeUnmount(() => {
    window.clearTimeout(previewTimer);
    // A response still on its way must not update a page that has gone.
    previewVersion += 1;
  });

  return {
    subject, html, text, templateOptions, selectedTemplateId, preview, previewError, check, uses,
    dirty, restorable, canSave, dialog, dialogError, busy, notice,
    values, load, markSaved, restore, copyHtmlToText, pickTemplate, askSave, save, saveAs, refreshPreview,
  };
}

export type ComposeCardState = ReturnType<typeof useComposeCard>;
