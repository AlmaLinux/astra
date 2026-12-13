import { describe, expect, it } from "vitest";

import { readAccountInvitationsBootstrap, readAccountInvitationsUploadBootstrap } from "../types";

function rootWith(attributes: Record<string, string>): HTMLElement {
  const root = document.createElement("div");
  for (const [name, value] of Object.entries(attributes)) {
    root.setAttribute(name, value);
  }
  return root;
}

const invitationsAttributes = {
  "data-account-invitations-pending-api-url": "/api/v1/membership/invitations/pending/detail",
  "data-account-invitations-accepted-api-url": "/api/v1/membership/invitations/accepted/detail",
  "data-account-invitations-refresh-api-url": "/api/v1/membership/invitations/refresh",
  "data-account-invitations-resend-api-url": "/api/v1/membership/invitations/__invitation_id__/resend",
  "data-account-invitations-dismiss-api-url": "/api/v1/membership/invitations/__invitation_id__/dismiss",
  "data-account-invitations-bulk-api-url": "/api/v1/membership/invitations/bulk",
  "data-account-invitations-mail-progress-api-url": "/api/v1/mail-progress?kind=invitation_resend",
  "data-account-invitations-page-size": "25",
};

describe("readAccountInvitationsBootstrap", () => {
  it("reads every attribute the template sets", () => {
    expect(readAccountInvitationsBootstrap(rootWith(invitationsAttributes))).toMatchObject({ pageSize: 25 });
  });

  it("refuses a missing or invalid page size instead of paging by NaN", () => {
    const { "data-account-invitations-page-size": _pageSize, ...withoutPageSize } = invitationsAttributes;
    expect(readAccountInvitationsBootstrap(rootWith(withoutPageSize))).toBeNull();
    expect(readAccountInvitationsBootstrap(rootWith({ ...invitationsAttributes, "data-account-invitations-page-size": "many" }))).toBeNull();
  });
});

describe("readAccountInvitationsUploadBootstrap", () => {
  it("returns null without its API URLs, so the page is not mounted", () => {
    expect(readAccountInvitationsUploadBootstrap(rootWith({}))).toBeNull();
    expect(readAccountInvitationsUploadBootstrap(rootWith({
      "data-upload-api-url": "/api/v1/membership/invitations/upload",
      "data-send-api-url": "/api/v1/membership/invitations/send",
    }))).toEqual({
      uploadApiUrl: "/api/v1/membership/invitations/upload",
      sendApiUrl: "/api/v1/membership/invitations/send",
    });
  });
});
