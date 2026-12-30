import { enableAutoUnmount } from "@vue/test-utils";
import { afterEach, beforeEach } from "vitest";

// A page left mounted keeps its timers and window listeners. They reach later tests, or fire after
// jsdom is torn down ("window is not defined"), which fails the whole run.
enableAutoUnmount(afterEach);

// jsdom stays on the page after a redirect: a real one would be gone (see shared/leaving.ts).
afterEach(() => window.dispatchEvent(new Event("pageshow")));

// What base.html renders for these routes (core/tests/test_base_branding_shell.py checks the same values).
const SITE_URL_TEMPLATES = {
  user_profile: "/user/__username__/",
  organization_detail: "/organization/__organization_id__/",
  organization_edit: "/organization/__organization_id__/edit/",
  organization_invoice: "/organization/__organization_id__/invoice/__invoice_number__/",
  membership_request_detail: "/membership/request/__request_id__/",
  group_detail: "/group/__group_name__/",
  election_detail: "/elections/__election_id__/",
  election_algorithm: "/elections/algorithm/__version__/",
  email_template_content: "/api/v1/email-tools/templates/__template_id__/content",
  login: "/login/",
  logo: "/static/core/images/almalinux-logo.svg",
};

// jsdom has no media queries: every test runs on a wide screen unless it stubs this itself.
window.matchMedia = () =>
  ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} }) as unknown as MediaQueryList;

// jsdom does no layout; CodeMirror (the compose card's editors) only needs these to answer "nothing measurable".
Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
Range.prototype.getBoundingClientRect = () => new DOMRect();

// What base.html gives every page: Django's CSRF cookie (the logout form renders the token)
// and the site URL templates. Re-added each time because some tests empty document.head.
beforeEach(() => {
  document.cookie = "csrftoken=csrf-token; path=/";
  document.getElementById("site-url-templates")?.remove();
  const script = document.createElement("script");
  script.id = "site-url-templates";
  script.type = "application/json";
  script.textContent = JSON.stringify(SITE_URL_TEMPLATES);
  document.head.append(script);
});
