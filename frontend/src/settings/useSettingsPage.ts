// What the settings sections share: which one is open, their registry, and how a form is submitted
// and reported. The page provides it once; each section component takes it from there.
import { inject, nextTick, provide, ref, shallowReactive, shallowRef, type InjectionKey } from "vue";

import { bringIntoView } from "../shared/bringIntoView";
import { useFormValidation } from "../shared/composables/useFormValidation";
import { applyFieldErrors, postForm } from "../shared/http";
import type { ListOptions } from "../shared/listValue";
import {
  fetchSettingsPayload,
  settingsTabLabels,
  type SettingsBootstrap,
  type SettingsForm,
  type SettingsPayload,
  type SettingsSaveResult,
} from "./types";
import { fieldValue, useSettingsSection, type Notice, type SectionName, type SettingsSection } from "./useSettingsSection";

interface RegisteredSection {
  section: SettingsSection;
  // Edits held outside the section's forms.
  alsoUnsaved: () => boolean;
}

interface SaveOptions {
  // Sections to refresh when the save changes more than its own.
  affected?: SectionName[];
  followReturn?: boolean;
}

function createSettingsPage(bootstrap: SettingsBootstrap, payload: SettingsPayload) {
  const sections = shallowReactive<Partial<Record<SectionName, RegisteredSection>>>({});
  const clearers: Array<() => void> = [];
  const tabs = ref(payload.tabs);
  const activeTab = ref(payload.activeTab);
  const submitting = ref(false);
  // Who is signed in: shown beside every section, and never edited here.
  const identity = shallowRef(payload.profile);
  const avatarDialogOpen = ref(false);
  const { validateForm, showRefusal, onFieldBlur, onFieldInput } = useFormValidation();

  /** Each section owns its data, so saving one leaves unsaved edits in the others alone. */
  function section<Name extends SectionName>(
    name: Name,
    forms?: (data: SettingsPayload[Name]) => Record<string, SettingsForm | null>,
    lists?: Record<string, ListOptions>,
    alsoUnsaved: () => boolean = () => false,
  ) {
    const created = useSettingsSection(name, payload, forms, lists);
    sections[name] = { section: created, alsoUnsaved };
    return created;
  }

  function isUnsaved(tab: string): boolean {
    const registered = sections[tab as SectionName];
    return registered !== undefined && (registered.section.unsaved || registered.alsoUnsaved());
  }

  function unsavedElsewhere(saved: SettingsSection): string[] {
    if (!saved.justSaved) {
      return [];
    }
    return tabs.value.filter((tab) => tab !== saved.name && isUnsaved(tab)).map((tab) => settingsTabLabels[tab] || tab);
  }

  /** Register messages kept outside the sections, so they are cleared with them. */
  function onClear(clear: () => void): void {
    clearers.push(clear);
  }

  /** Messages are about the last action: they go once the person moves on. */
  function clearNotices(): void {
    for (const registered of Object.values(sections)) {
      registered.section.clear();
    }
    clearers.forEach((clear) => clear());
  }

  /** A dialog shows only its own messages: drop those of earlier actions, its form's included. */
  function prepareDialog(form: SettingsForm): void {
    clearNotices();
    form.nonFieldErrors = applyFieldErrors(form.fields, {});
  }

  function openAvatarDialog(): void {
    clearNotices();
    avatarDialogOpen.value = true;
  }

  function showTab(tab: string): void {
    activeTab.value = tab;
    const url = new URL(window.location.href);
    url.searchParams.set("tab", tab);
    window.history.replaceState({}, "", url.toString());
  }

  function activateTab(tab: string): void {
    if (tab !== activeTab.value) {
      clearNotices();
    }
    showTab(tab);
  }

  /** The section on screen, where messages about something that isn't a section's save belong. */
  function activeSection(): SettingsSection {
    return sections[activeTab.value as SectionName]!.section;
  }

  /** The detail endpoint for a section, keeping the agreement and highlight the page was opened with. */
  function detailUrl(tab: SectionName): string {
    const url = new URL(bootstrap.apiUrl, window.location.origin);
    const pageParams = new URLSearchParams(window.location.search);
    for (const key of ["agreement", "highlight"]) {
      const value = pageParams.get(key);
      if (value) {
        url.searchParams.set(key, value);
      }
    }
    url.searchParams.set("tab", tab);
    return `${url.pathname}${url.search}`;
  }

  // Forms can sit far from their messages (e.g. the end of the profile tab), so bring them into view.
  function revealNotices(target: SettingsSection): void {
    // Looked up once rendered: a section's list view has no notices box until it has a notice.
    nextTick(() => {
      const notices = document.querySelector<HTMLElement>(`[data-settings-tab-pane="${target.name}"] [data-settings-notices]`);
      if (notices) {
        bringIntoView(notices);
      }
    });
  }

  /** Refetch what a successful submit changed and report it in the section that was saved. */
  async function reloadWith(saved: SettingsSection, list: Notice[], affected: SectionName[] = [saved.name]): Promise<void> {
    const shown = [...list];
    let reported = saved;
    try {
      const fresh = await fetchSettingsPayload(detailUrl(saved.name));
      tabs.value = fresh.tabs;
      identity.value = fresh.profile;
      // Agreements come and go with the list entry, so they follow every refresh.
      for (const name of new Set<SectionName>([...affected, "agreements"])) {
        sections[name]?.section.refresh(fresh);
      }
      if (!fresh.tabs.includes(activeTab.value)) {
        showTab("profile");
        reported = activeSection();
      }
    } catch {
      // The page stays as it is: replacing it would lose what was typed.
      shown.push({ level: "danger", text: "Unable to load settings right now." });
    }
    reported.notices = shown;
    reported.justSaved = true;
    revealNotices(reported);
  }

  /**
   * POST to a settings API endpoint, from a form's submit event or an explicit body. Rejections land on
   * `form` (the server-described form being submitted) when there is one, otherwise in `report`.
   */
  async function submitSettings<T>(
    url: string,
    source: Event | FormData,
    form: SettingsForm | null,
    report: SettingsSection | { notices: Notice[] },
  ): Promise<T | null> {
    // Before the browser's checks: a submit they refuse is still a new attempt.
    clearNotices();
    if (source instanceof Event && !validateForm(source.target as HTMLFormElement)) {
      return null;
    }
    const element = source instanceof Event ? (source.target as HTMLFormElement) : null;
    const body = source instanceof FormData ? source : new FormData(element as HTMLFormElement);
    const submitted = form?.fields.map(fieldValue) ?? [];
    submitting.value = true;
    if (form !== null) {
      // Cleared first, so a field refused again is marked again (see useFormValidation).
      form.nonFieldErrors = applyFieldErrors(form.fields, {});
      form.refusedLines = undefined;
    }
    const result = await postForm<T>(url, body);
    submitting.value = false;
    // Passwords and one-time codes are typed again, whatever the outcome.
    for (const secret of element?.querySelectorAll<HTMLInputElement>('input[type="password"], input[autocomplete="one-time-code"]') ?? []) {
      secret.value = "";
    }
    if (form !== null) {
      form.nonFieldErrors = applyFieldErrors(form.fields, result.errors);
      form.refusedLines = (result.data as { refused_lines?: SettingsForm["refusedLines"] } | null)?.refused_lines;
    }
    if (result.ok) {
      form?.fields.forEach((field, index) => {
        field.saved = submitted[index];
      });
      return result.data;
    }
    if (form !== null) {
      if (result.error) {
        form.nonFieldErrors.push(result.error);
      }
      if (element) {
        await showRefusal(element);
      }
    } else {
      report.notices = [{ level: "danger", text: result.error || Object.values(result.errors).flat().join(" ") }];
      if ("name" in report) {
        revealNotices(report);
      }
    }
    return null;
  }

  /** Submit, then refetch and report `successText`; returns whether the submit succeeded. */
  async function submitAndReload(
    saved: SettingsSection,
    url: string,
    source: Event | FormData,
    form: SettingsForm | null,
    successText: string,
    affected?: SectionName[],
  ): Promise<boolean> {
    if ((await submitSettings(url, source, form, saved)) === null) {
      return false;
    }
    await reloadWith(saved, [{ level: "success", text: successText }], affected);
    return true;
  }

  /** Pages that send users here to fix something link with `?return=` (a same-site path, or "profile") to come back afterwards. */
  function returnTarget(): string | null {
    const target = new URLSearchParams(window.location.search).get("return") || "";
    let destination: string | null = null;
    if (target === "profile") {
      destination = bootstrap.routeConfig.userProfileUrl;
    } else if (target.startsWith("/") && !target.startsWith("//")) {
      const url = new URL(target, window.location.origin);
      // Backslash tricks like "/\evil.example" resolve off-site; only same-origin targets are followed.
      // Follow the verified URL itself: a rebuilt path like "//evil.example/x" (from "/.//evil.example/x")
      // would be read as a scheme-relative URL and leave the site.
      if (url.origin === window.location.origin) {
        destination = url.href;
      }
    }
    return destination;
  }

  function followReturnTarget(): boolean {
    const destination = returnTarget();
    if (destination === null) {
      return false;
    }
    window.location.assign(destination);
    return true;
  }

  /** The outcome of a section's Save; `labels` name the fields FreeIPA refused to store. */
  function saveNotices(result: SettingsSaveResult, successText: string, labels: Record<string, string>): Notice[] {
    const list: Notice[] = result.skipped_fields.map((name) => ({
      level: "warning",
      text: `Saved, but '${labels[name] || name}' can't be changed here.`,
    }));
    if (result.changed) {
      list.push({ level: "success", text: successText });
    }
    if (result.validation_sent) {
      list.push({ level: "success", text: "We sent you an email to validate your new email address. Please check your inbox." });
    }
    if (list.length === 0) {
      list.push({ level: "info", text: "No changes to save." });
    }
    return list;
  }

  async function saveTab(
    saved: SettingsSection,
    event: Event,
    url: string,
    form: SettingsForm,
    labels: Record<string, string>,
    successText: string,
    { affected, followReturn = false }: SaveOptions = {},
  ): Promise<void> {
    const result = await submitSettings<SettingsSaveResult>(url, event, form, saved);
    if (result === null || (followReturn && result.changed && followReturnTarget())) {
      return;
    }
    await reloadWith(saved, saveNotices(result, successText, labels), affected);
  }

  return {
    bootstrap,
    tabs,
    activeTab,
    submitting,
    identity,
    avatarDialogOpen,
    openAvatarDialog,
    prepareDialog,
    section,
    isUnsaved,
    unsavedElsewhere,
    onClear,
    clearNotices,
    activateTab,
    activeSection,
    reloadWith,
    submitSettings,
    submitAndReload,
    saveTab,
    returnTarget,
    followReturnTarget,
    onFieldBlur,
    onFieldInput,
  };
}

export type SettingsPageContext = ReturnType<typeof createSettingsPage>;

const settingsPageKey: InjectionKey<SettingsPageContext> = Symbol("settings-page");

export function provideSettingsPage(bootstrap: SettingsBootstrap, payload: SettingsPayload): SettingsPageContext {
  const page = createSettingsPage(bootstrap, payload);
  provide(settingsPageKey, page);
  return page;
}

export function useSettingsPage(): SettingsPageContext {
  const page = inject(settingsPageKey);
  if (page === undefined) {
    throw new Error("A settings section was mounted outside the settings page.");
  }
  return page;
}
