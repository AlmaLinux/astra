// Keeps the side menu folded from page to page on wide screens. Loaded as the first thing in <body>, so a folded
// menu is never drawn open; AdminLTE's own persistence only applies after the first paint, and it also lets what
// is done on a phone overwrite the choice.
(() => {
  const STORAGE_KEY = "astra:sidebar";
  // AdminLTE's `sidebar-expand-lg`: narrower than this the menu is an overlay that always starts closed.
  const wide = window.matchMedia("(min-width: 992px)");

  try {
    if (wide.matches && window.localStorage.getItem(STORAGE_KEY) === "collapsed") {
      document.body.classList.add("sidebar-collapse");
    }
  } catch {
    // Storage blocked: nothing was remembered.
  }

  document.addEventListener("click", (event) => {
    if (!wide.matches || !event.target.closest('[data-lte-toggle="sidebar"]')) return;
    // AdminLTE's handler, registered after this one, has toggled by the time the timer runs.
    window.setTimeout(() => {
      try {
        const collapsed = document.body.classList.contains("sidebar-collapse");
        window.localStorage.setItem(STORAGE_KEY, collapsed ? "collapsed" : "open");
      } catch {
        // Storage blocked: the choice lasts for this page only.
      }
    });
  });
})();
