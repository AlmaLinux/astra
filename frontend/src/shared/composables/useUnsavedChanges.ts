import { nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch, type Ref } from "vue";

import { isLeaving, leavePage, NAVIGATE_EVENT, setLeaving } from "../leaving";

export interface UnsavedChangesOptions {
  // What would be lost, for the question; "" when it has no name yet.
  name?: () => string;
  // Fields of the form that are not the person's work, e.g. which tab is open.
  ignore?: string[];
  // A change the form's fields don't show.
  also?: () => boolean;
}

/** What the form would post, so that a value changed and changed back compares equal. */
function serialize(form: HTMLFormElement, ignore: string[]): string {
  return JSON.stringify(
    [...new FormData(form)]
      .filter(([name]) => !ignore.includes(name))
      .map(([name, value]) => [
        name,
        typeof value === "string"
          ? value.replaceAll("\r\n", "\n")
          // An empty file input makes a new File each time, dated now.
          : [value.name, value.size, value.name ? value.lastModified : 0],
      ]),
  );
}

/**
 * Ask before a form's unsaved changes are left behind: on links, the search and other forms of the
 * page with a dialog (LeaveDialog), on closing, reloading and Back with the browser's own question.
 *
 * The page calls `markSaved()` once the form shows what is saved (after loading it) and after a
 * successful save; when the person may edit during the save, pass what `snapshot()` gave before it.
 * Redirects the page does itself go through `leavePage()` (shared/leaving.ts), which never asks.
 */
export function useUnsavedChanges(form: Readonly<Ref<HTMLFormElement | null>>, options: UnsavedChangesOptions = {}) {
  let baseline: string | null = null;
  // The same answer, for the page to show. Kept up with edits, and with what the page renders.
  const unsaved = ref(false);
  // The move waiting on the question.
  const pending = shallowRef<(() => void) | null>(null);

  function snapshot(): string | null {
    return form.value ? serialize(form.value, options.ignore ?? []) : null;
  }

  function isUnsaved(): boolean {
    const now = snapshot();
    return baseline !== null && now !== null && (now !== baseline || Boolean(options.also?.()));
  }

  function refresh(): void {
    unsaved.value = isUnsaved();
  }

  async function markSaved(saved?: string | null): Promise<void> {
    // The values just loaded are not in the form until it has rendered.
    await nextTick();
    baseline = saved ?? snapshot();
    refresh();
  }

  function onBeforeUnload(event: BeforeUnloadEvent): void {
    if (!isLeaving() && isUnsaved()) {
      event.preventDefault();
    }
  }

  // Listened for only while needed: a page with this listener is not kept for Back.
  watch(unsaved, (value) => {
    if (value) {
      window.addEventListener("beforeunload", onBeforeUnload);
    } else {
      window.removeEventListener("beforeunload", onBeforeUnload);
    }
  });
  watch(() => options.also?.(), refresh);

  function ask(event: Event, move: () => void): void {
    if (isUnsaved()) {
      event.preventDefault();
      pending.value = move;
    }
  }

  function onClick(event: MouseEvent): void {
    // Modified and middle clicks open elsewhere.
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return;
    }
    const link = (event.target as Element).closest<HTMLAnchorElement>("a[href]");
    if (!link || link.hasAttribute("download") || (link.target && link.target !== "_self")) {
      return;
    }
    const href = link.getAttribute("href")!;
    const url = new URL(link.href, window.location.href);
    const samePage = href.startsWith("#") || (url.hash !== "" && url.href.split("#")[0] === window.location.href.split("#")[0]);
    if (samePage || (url.protocol !== "http:" && url.protocol !== "https:")) {
      return;
    }
    ask(event, () => leavePage(url.href));
  }

  // Forms the browser posts itself, e.g. Logout in the header.
  function onSubmit(event: SubmitEvent): void {
    const submitted = event.target as HTMLFormElement;
    if (event.defaultPrevented || submitted.method === "dialog" || submitted.target === "_blank") {
      return;
    }
    ask(event, () => {
      setLeaving();
      HTMLFormElement.prototype.submit.call(submitted);
    });
  }

  function onNavigate(event: Event): void {
    const url = (event as CustomEvent<string>).detail;
    ask(event, () => leavePage(url));
  }

  function onEdit(): void {
    void nextTick(refresh);
  }

  let observer: MutationObserver | null = null;
  // Rows added or removed and hidden inputs filled by the page change the form without an event.
  watch(form, (element) => {
    observer?.disconnect();
    if (element) {
      element.addEventListener("input", onEdit);
      element.addEventListener("change", onEdit);
      observer = new MutationObserver(refresh);
      observer.observe(element, { subtree: true, childList: true, attributes: true });
    }
  }, { flush: "post" });

  onMounted(() => {
    document.addEventListener("click", onClick);
    document.addEventListener("submit", onSubmit);
    window.addEventListener(NAVIGATE_EVENT, onNavigate);
  });

  onBeforeUnmount(() => {
    observer?.disconnect();
    document.removeEventListener("click", onClick);
    document.removeEventListener("submit", onSubmit);
    window.removeEventListener(NAVIGATE_EVENT, onNavigate);
    window.removeEventListener("beforeunload", onBeforeUnload);
  });

  function stay(): void {
    pending.value = null;
  }

  function leave(): void {
    const move = pending.value;
    pending.value = null;
    move?.();
  }

  return { unsaved, pending, snapshot, isUnsaved, markSaved, stay, leave, name: () => options.name?.() ?? "" };
}

export type UnsavedChanges = ReturnType<typeof useUnsavedChanges>;
