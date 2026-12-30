import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import ElectionActionCard from "../ElectionActionCard.vue";
import type { ElectionDetailBootstrap, ElectionInfoPayload, ElectionManageUrls } from "../types";

const manage: ElectionManageUrls = {
  extendApiUrl: "/api/v1/elections/1/extend-end",
  concludeApiUrl: "/api/v1/elections/1/conclude",
  autoEndApiUrl: "/api/v1/elections/1/auto-end",
  tallyApiUrl: "/api/v1/elections/1/tally",
  startApiUrl: "/api/v1/elections/1/start",
  startPreviewApiUrl: "/api/v1/elections/1/start-preview",
  startProgressApiUrl: "/api/v1/elections/1/mail-progress?kind=start",
  autoStartApiUrl: "/api/v1/elections/1/auto-start",
  reminderProgressApiUrl: "/api/v1/elections/1/mail-progress?kind=reminder",
  eligibleVotersApiUrl: "/api/v1/elections/1/eligible-voters",
  ineligibleVotersApiUrl: "/api/v1/elections/1/ineligible-voters",
  sendMailCredentialsApiUrl: "/api/v1/elections/1/send-mail-credentials",
  credentialEmailTemplateApiUrl: "/api/v1/elections/1/credential-email-template",
  credentialEmailPreviewUrl: "/elections/1/email/render-preview/",
  templateSaveUrlTemplate: null,
  templateSaveAsUrl: null,
};

const bootstrap: ElectionDetailBootstrap = {
  infoApiUrl: "/api/v1/elections/1/info",
  candidatesApiUrl: "/api/v1/elections/1/candidates",
  voteUrl: "/elections/1/vote/",
  membershipRequestUrl: "/membership/request/",
  auditLogUrl: "/elections/1/audit/",
  publicBallotsUrl: "/elections/1/public/ballots.json",
  publicAuditUrl: "/elections/1/public/audit.json",
  manage: null,
};

function electionPayload(overrides: Partial<ElectionInfoPayload> = {}): ElectionInfoPayload {
  return {
    id: 1,
    name: "Board election",
    description: "",
    url: "",
    status: "open",
    start_datetime: "2026-04-01T10:00:00+00:00",
    end_datetime: "2026-04-10T10:00:00+00:00",
    viewer_timezone: "UTC",
    number_of_seats: 1,
    quorum: 10,
    algorithm_name: "Meek STV (PR Foundation reference rule, with exclusion groups)",
    algorithm_version: "2.0",
    eligible_group_cn: "voters",
    can_vote: false,
    credential_sent_to: null,
    credential_issued_at: null,
    voted_at: null,
    eligibility_min_membership_age_days: 30,
    show_turnout_chart: false,
    turnout_stats: null,
    turnout_rows: [],
    exclusion_groups: [],
    election_is_finished: false,
    tally_winners: [],
    empty_seats: 0,
    ...overrides,
  };
}

describe("ElectionActionCard", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("renders the open voter state with email hint and issued timestamp", () => {
    const election = electionPayload({
      can_vote: true,
      credential_sent_to: "viewer@example.com",
      // A non-UTC offset must be converted, not dropped, before printing "UTC".
      credential_issued_at: "2026-04-01T14:30:00+02:00",
    });
    const wrapper = mount(ElectionActionCard, { props: { bootstrap, election } });

    expect(wrapper.text()).toContain("Vote");
    expect(wrapper.text()).toContain("You'll need your voting credential, which was sent to viewer@example.com.");
    expect(wrapper.text()).toContain("Voting credential issued: Apr 1, 2026, 12:30 UTC");
  });

  it("names no address when none is known to have received the credential", () => {
    const wrapper = mount(ElectionActionCard, { props: { bootstrap, election: electionPayload({ can_vote: true }) } });

    expect(wrapper.text()).toContain("You'll need your voting credential.");
    expect(wrapper.text()).not.toContain("sent to");
  });

  it("tells a voter who has voted when, and offers to change the vote", () => {
    const election = electionPayload({
      can_vote: true,
      voted_at: "2026-12-29T19:41:00+00:00",
      credential_sent_to: "viewer@example.com",
    });
    const wrapper = mount(ElectionActionCard, { props: { bootstrap, election } });

    expect(wrapper.text()).toContain(
      "You voted on Dec 29, 2026, 19:41 UTC. You can change your vote until voting closes. Only the latest ballot counts.",
    );
    expect(wrapper.get('a[href="/elections/1/vote/"]').text()).toBe("Change your vote");
    // Changing it takes the credential again.
    expect(wrapper.text()).toContain("sent to viewer@example.com");
  });

  it.each([
    ["has not voted", { can_vote: true }],
    ["can no longer vote", { status: "closed", election_is_finished: true }],
  ])("says nothing about a vote to someone who %s", (_case, overrides) => {
    const wrapper = mount(ElectionActionCard, { props: { bootstrap, election: electionPayload(overrides) } });

    expect(wrapper.text()).not.toContain("You voted");
    expect(wrapper.text()).not.toContain("Change your vote");
  });

  it("renders the open ineligible state with membership request link", () => {
    const wrapper = mount(ElectionActionCard, { props: { bootstrap, election: electionPayload() } });

    expect(wrapper.text()).toContain("You're not eligible to vote in this election.");
    expect(wrapper.text()).toContain("Request membership");
    expect(wrapper.find('a[href="/membership/request/"]').exists()).toBe(true);
  });

  it("renders the finished state with the artifact URLs", () => {
    const wrapper = mount(ElectionActionCard, {
      props: { bootstrap, election: electionPayload({ status: "closed", election_is_finished: true }) },
    });

    expect(wrapper.find('a[href="/elections/1/audit/"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/elections/1/public/ballots.json"]').exists()).toBe(true);
    expect(wrapper.find('a[href="/elections/1/public/audit.json"]').exists()).toBe(true);
  });

  it("shows no manager actions without the manager URLs", () => {
    const wrapper = mount(ElectionActionCard, { props: { bootstrap, election: electionPayload() } });

    expect(wrapper.text()).not.toContain("Extend Election");
    expect(wrapper.text()).not.toContain("Conclude Election");
  });

  // The actions follow the status the API reports, not the one the page shell was rendered with.
  it.each([
    ["draft", ["Start Election"], ["Extend Election", "Conclude Election", "Tally Election"]],
    ["open", ["Extend Election", "Conclude Election"], ["Start Election", "Tally Election"]],
    ["closed", ["Tally Election"], ["Start Election", "Extend Election", "Conclude Election"]],
    ["tallied", [], ["Start Election", "Extend Election", "Conclude Election", "Tally Election"]],
  ])("shows the manager actions of a %s election", (status, shown, hidden) => {
    const wrapper = mount(ElectionActionCard, {
      props: {
        bootstrap: { ...bootstrap, manage },
        election: electionPayload({ status, auto_start_enabled: false, auto_end_enabled: false }),
      },
    });

    for (const label of shown) {
      expect(wrapper.text()).toContain(label);
    }
    for (const label of hidden) {
      expect(wrapper.text()).not.toContain(label);
    }
  });

  function mountForManager(overrides: Partial<ElectionInfoPayload> = {}) {
    return mount(ElectionActionCard, {
      props: { bootstrap: { ...bootstrap, manage }, election: electionPayload(overrides) },
    });
  }

  it.each([
    ["everyone has voted", { pending_voter_count: 0 }],
    ["voting is closed", { status: "closed", pending_voter_count: null }],
  ])("offers no reminder when %s", (_case, overrides) => {
    expect(mountForManager(overrides).find("[data-testid='send-reminder-pending-voters']").exists()).toBe(false);
  });

  it("reminds those who haven't voted with the stored reminder, after showing it", async () => {
    const reminder = { kind: "reminder", template_id: 12, subject: "Vote soon", html_content: "<p>Hi</p>", text_content: "Hi" };
    const invitation = { kind: "invitation", template_id: 10, subject: "Vote", html_content: "<p>V</p>", text_content: "V" };
    const posted: { url: string; body: unknown }[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      posted.push({ url, body: init?.body });
      if (url.includes("credential-email-template")) {
        return new Response(JSON.stringify({
          subject: "Vote", html_content: "<p>V</p>", text_content: "V", variables: [], template_options: [],
          selected_template_id: 10, emails: [invitation, reminder],
        }));
      }
      if (url.includes("render-preview")) {
        return new Response(JSON.stringify({ subject: "Vote soon, Ann", html: "<p>Hello Ann</p>", text: "Hello Ann" }));
      }
      return new Response(JSON.stringify({ ok: true, message: "Queued." }));
    }));
    const wrapper = mountForManager({ pending_voter_count: 3, can_edit_system_templates: false });
    const button = wrapper.get("[data-testid='send-reminder-pending-voters']");
    expect(button.text()).toBe("Remind 3 voters");

    await button.trigger("click");
    await flushPromises();

    const dialog = wrapper.get(".modal");
    expect(dialog.get(".modal-title").text()).toBe("Remind 3 voters");
    expect(dialog.text()).toContain("They haven't voted yet. Each gets their own email with their credential.");
    const rows = Object.fromEntries(
      dialog.findAll("dt").map((term) => [term.text(), term.element.nextElementSibling?.textContent?.trim()]),
    );
    expect(rows).toEqual({ Email: "Voting reminder", Subject: "Vote soon, Ann", Ends: "Apr 10, 2026, 10:00 UTC" });
    // The email as it arrives from the start: a changed HTML part must not hide behind the plain text.
    expect(dialog.get("iframe").attributes("srcdoc")).toContain("<p>Hello Ann</p>");
    const shortHeight = dialog.get("iframe").element.style.height;
    await dialog.get("[aria-expanded]").trigger("click");
    expect(dialog.get("iframe").element.style.height).not.toBe(shortHeight);
    // Nothing to write or change the text with, and no voter named for the preview.
    expect(dialog.find('input[name="subject"]').exists()).toBe(false);
    expect(dialog.find("[data-testid='edit-email-text']").exists()).toBe(false);
    expect(posted.map((call) => call.url).join(" ")).not.toContain("preview_username");

    const confirm = dialog.get("[data-testid='send-credentials-confirm']");
    expect(confirm.text()).toBe("Send 3 emails");
    await confirm.trigger("click");
    await flushPromises();

    const sent = posted.find((call) => call.url === manage.sendMailCredentialsApiUrl)!;
    expect(JSON.parse(sent.body as string)).toEqual({
      username: "",
      pending_voters_only: true,
      email_template_id: 12,
      subject_template: "Vote soon",
      html_template: "<p>Hi</p>",
      text_template: "Hi",
    });
    expect(wrapper.find(".modal").exists()).toBe(false);
    expect(wrapper.get(".alert-success").text()).toBe("Queued.");
  });

  it("shows the automatic end flag the API reports", () => {
    const wrapper = mount(ElectionActionCard, {
      props: { bootstrap: { ...bootstrap, manage }, election: electionPayload({ auto_end_enabled: true }) },
    });

    expect(wrapper.get('[aria-label="Cancel automatic end"]').attributes("aria-pressed")).toBe("true");
  });
});
