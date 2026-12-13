import { afterEach, describe, expect, it, vi } from "vitest";

import { mountMembershipRequestFormPage } from "../../entrypoints/membershipRequestForm";

const attributes = {
  "data-membership-request-form-api-url": "/api/v1/membership/request/detail",
  "data-membership-request-form-cancel-url": "/user/alice/",
  "data-membership-request-form-submit-url": "/api/v1/membership/request/submit",
  "data-membership-request-form-page-title": "Request Membership",
  "data-membership-request-form-privacy-policy-url": "/privacy-policy/",
};

function buildRoot(rootAttributes: Record<string, string>): HTMLDivElement {
  const root = document.createElement("div");
  root.setAttribute("data-membership-request-form-root", "");
  for (const [key, value] of Object.entries(rootAttributes)) {
    root.setAttribute(key, value);
  }
  document.body.appendChild(root);
  return root;
}

describe("mountMembershipRequestFormPage", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.unstubAllGlobals();
  });

  it("mounts when the form shell API bootstrap exists", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({
        organization: null,
        no_types_available: false,
        prefill_type_unavailable_name: null,
        form: {
          is_bound: false,
          non_field_errors: [],
          fields: [],
        },
      }))),
    );

    const root = buildRoot(attributes);

    const app = mountMembershipRequestFormPage(root);

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-membership-request-form-vue-root]")).not.toBeNull();
  });

  it("does not mount without the URLs it loads from and submits to", () => {
    for (const missing of [
      "data-membership-request-form-api-url",
      "data-membership-request-form-submit-url",
    ]) {
      const root = buildRoot(Object.fromEntries(Object.entries(attributes).filter(([key]) => key !== missing)));

      expect(mountMembershipRequestFormPage(root)).toBeNull();
    }
  });
});
