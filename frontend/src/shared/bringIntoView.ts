/**
 * Give `element` the focus and scroll to it if it isn't visible: what says how an action went can be
 * far from the button pressed. At once, whatever the page's CSS says about scrolling.
 */
export function bringIntoView(element: HTMLElement): void {
  element.focus({ preventScroll: true });
  // jsdom has no scrollIntoView.
  element.scrollIntoView?.({ block: "nearest", behavior: "instant" });
}
