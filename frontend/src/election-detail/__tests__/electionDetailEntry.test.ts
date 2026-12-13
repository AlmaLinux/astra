import { afterEach, describe, expect, it, vi } from "vitest";

import { mountElectionDetailPage } from "../../entrypoints/electionDetail";
import { readElectionDetailBootstrap } from "../types";

const pageAttributes = {
  "data-election-detail-info-api-url": "/api/v1/elections/1/detail",
  "data-election-detail-candidates-api-url": "/api/v1/elections/1/candidates",
  "data-election-vote-url": "/elections/1/vote/",
  "data-election-membership-request-url": "/membership/request/",
  "data-election-audit-log-url": "/elections/1/audit/",
  "data-election-public-ballots-url": "/elections/1/public/ballots.json",
  "data-election-public-audit-url": "/elections/1/public/audit.json",
};

const manageAttributes = {
  "data-election-extend-api-url": "/api/v1/elections/1/extend-end",
  "data-election-conclude-api-url": "/api/v1/elections/1/conclude",
  "data-election-auto-end-api-url": "/api/v1/elections/1/auto-end",
  "data-election-tally-api-url": "/api/v1/elections/1/tally",
  "data-election-start-api-url": "/api/v1/elections/1/start",
  "data-election-start-preview-api-url": "/api/v1/elections/1/start-preview",
  "data-election-start-progress-api-url": "/api/v1/elections/1/mail-progress?kind=start",
  "data-election-auto-start-api-url": "/api/v1/elections/1/auto-start",
  "data-election-complete-start-api-url": "/api/v1/elections/1/complete-start",
  "data-election-reminder-progress-api-url": "/api/v1/elections/1/mail-progress?kind=reminder",
  "data-election-eligible-voters-api-url": "/api/v1/elections/1/eligible-voters",
  "data-election-ineligible-voters-api-url": "/api/v1/elections/1/ineligible-voters",
  "data-election-send-mail-credentials-api-url": "/api/v1/elections/1/send-mail-credentials",
  "data-election-credential-email-template-api-url": "/api/v1/elections/1/credential-email-template",
  "data-election-email-render-preview-url": "/api/v1/elections/1/email-render-preview",
};

const manageUrls = {
  extendApiUrl: "/api/v1/elections/1/extend-end",
  concludeApiUrl: "/api/v1/elections/1/conclude",
  autoEndApiUrl: "/api/v1/elections/1/auto-end",
  tallyApiUrl: "/api/v1/elections/1/tally",
  startApiUrl: "/api/v1/elections/1/start",
  startPreviewApiUrl: "/api/v1/elections/1/start-preview",
  startProgressApiUrl: "/api/v1/elections/1/mail-progress?kind=start",
  autoStartApiUrl: "/api/v1/elections/1/auto-start",
  completeStartApiUrl: "/api/v1/elections/1/complete-start",
  reminderProgressApiUrl: "/api/v1/elections/1/mail-progress?kind=reminder",
  eligibleVotersApiUrl: "/api/v1/elections/1/eligible-voters",
  ineligibleVotersApiUrl: "/api/v1/elections/1/ineligible-voters",
  sendMailCredentialsApiUrl: "/api/v1/elections/1/send-mail-credentials",
  credentialEmailTemplateApiUrl: "/api/v1/elections/1/credential-email-template",
  credentialEmailPreviewUrl: "/api/v1/elections/1/email-render-preview",
};

function buildRoot(attributes: Record<string, string>): HTMLDivElement {
  const root = document.createElement("div");
  root.setAttribute("data-election-detail-root", "");
  for (const [key, value] of Object.entries(attributes)) {
    root.setAttribute(key, value);
  }
  document.body.appendChild(root);
  return root;
}

describe("mountElectionDetailPage", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.restoreAllMocks();
  });

  it("mounts when required election detail bootstrap data exists", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));

    const root = buildRoot(pageAttributes);
    const app = mountElectionDetailPage(root);

    expect(app).not.toBeNull();
    expect(root.querySelector("[data-election-detail-vue-root]")).not.toBeNull();
  });

  it("reads the management URLs only when the page gives all of them", () => {
    expect(readElectionDetailBootstrap(buildRoot(pageAttributes))?.manage).toBeNull();
    expect(readElectionDetailBootstrap(buildRoot({ ...pageAttributes, ...manageAttributes }))?.manage).toEqual({
      ...manageUrls,
      templateSaveUrlTemplate: null,
      templateSaveAsUrl: null,
    });
  });

  it("reads the template save URLs for operators who may save email templates", () => {
    const root = buildRoot({
      ...pageAttributes,
      ...manageAttributes,
      "data-election-template-save-url-template": "/api/v1/email-tools/templates/__template_id__/edit",
      "data-election-template-save-as-url": "/api/v1/email-tools/templates/create",
    });

    expect(readElectionDetailBootstrap(root)?.manage).toEqual({
      ...manageUrls,
      templateSaveUrlTemplate: "/api/v1/email-tools/templates/__template_id__/edit",
      templateSaveAsUrl: "/api/v1/email-tools/templates/create",
    });
  });
});
