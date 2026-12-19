(function () {
  "use strict";

  // The test notification uses the saved endpoint, not what is typed in the form. Once the form
  // is edited the button is disabled, so nobody tests text they have not saved.
  document.addEventListener("DOMContentLoaded", () => {
    const button = document.querySelector("[data-test-notification-button]");
    if (!button || !button.form) {
      return;
    }

    function disableUntilSaved() {
      button.disabled = true;
      button.title = "Save your changes first: the test uses the saved endpoint.";
    }

    button.form.addEventListener("input", disableUntilSaved);
    button.form.addEventListener("change", disableUntilSaved);
  });
})();
