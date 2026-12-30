// How pages move on by themselves. A guard of unsaved changes (useUnsavedChanges) asks about the
// person's links and searches, never about where the page takes them after doing what they asked.

/** Offered to the page before a move the person chose; a guard cancels it to ask first. */
export const NAVIGATE_EVENT = "alx:navigate";

let leaving = false;
// Back from the browser's cache, the page is in use again.
window.addEventListener("pageshow", () => (leaving = false));

/** Whether the page itself is on its way out, so nothing should be asked. */
export function isLeaving(): boolean {
  return leaving;
}

export function setLeaving(): void {
  leaving = true;
}

/** The page's own redirect, after a save, a delete or an expired session. */
export function leavePage(url: string): void {
  setLeaving();
  window.location.assign(url);
}

export function reloadPage(): void {
  setLeaving();
  window.location.reload();
}

/** Go where the person asked to, unless a page with unsaved changes wants to ask first. */
export function navigate(url: string): void {
  if (window.dispatchEvent(new CustomEvent(NAVIGATE_EVENT, { cancelable: true, detail: url }))) {
    window.location.assign(url);
  }
}
