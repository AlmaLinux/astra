import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import ContactedEmailModal from "../components/ContactedEmailModal.vue";
import MembershipNotesCard from "../components/MembershipNotesCard.vue";
import { noteBubbleBackground } from "../noteActions";

describe("MembershipNotesCard", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();
  });

  it("has one control, which says whether the notes are open, and a header that toggles by mouse", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ note_count: 0, approvals: 0, disapprovals: 0, current_user_vote: null, groups: [], avatar_urls: {} }))),
    );
    const wrapper = mount(MembershipNotesCard, {
      props: { requestId: 3, summaryUrl: "/s", detailUrl: "/d", addUrl: "/a", canWrite: false },
    });
    await flushPromises();
    const header = wrapper.get('[data-membership-notes-header="3"]');
    const control = wrapper.get('[data-membership-notes-collapse="3"]');

    expect(header.attributes("role")).toBeUndefined();
    expect(header.attributes("tabindex")).toBeUndefined();
    expect(control.attributes("aria-label")).toBe("Membership committee notes");
    expect(control.attributes("aria-expanded")).toBe("false");

    await header.trigger("click");
    await flushPromises();
    expect(control.attributes("aria-expanded")).toBe("true");
    await control.trigger("click");
    expect(control.attributes("aria-expanded")).toBe("false");
  });

  it("starts collapsed without localStorage restore and shows legacy loading placeholders", async () => {
    window.localStorage.setItem("membership_notes_open_15", "true");

    let resolveSummary: ((value: Response) => void) | undefined;
    const fetchMock = vi.fn(
      () => new Promise<Response>((resolve) => {
        resolveSummary = resolve;
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipNotesCard, {
      props: {
        requestId: 15,
        summaryUrl: "/api/v1/membership/notes/15/summary",
        detailUrl: "/api/v1/membership/notes/15",
        addUrl: "/membership/requests/15/notes/add/",
        canWrite: true,
      },
    });

    expect(wrapper.find('[data-membership-notes-card="15"]').classes()).toContain("collapsed-card");
    expect(wrapper.find('[data-membership-notes-count="15"]').text()).toBe("...");
    expect(wrapper.find('[data-membership-notes-count="15"]').attributes("title")).toBe("Loading note summary");
    expect(wrapper.find('[data-membership-notes-approvals="15"]').text()).toContain("...");
    expect(wrapper.find('[data-membership-notes-disapprovals="15"]').text()).toContain("...");
    expect(wrapper.find(".card-footer").exists()).toBe(true);

    resolveSummary?.(new Response(JSON.stringify({ note_count: 3, approvals: 1, disapprovals: 0, current_user_vote: null })));
    await flushPromises();
    await flushPromises();

    expect(wrapper.find('[data-membership-notes-count="15"]').text()).toBe("3");
    expect(wrapper.find('[data-membership-notes-count="15"]').attributes("title")).toBe("3 Messages");
  });

  it("loads summary eagerly, fetches detail lazily, and rereads after a successful post", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === "POST") {
        return new Response(JSON.stringify({ ok: true }));
      }
      if (url.endsWith("/summary")) {
        return new Response(
          JSON.stringify({
            note_count: 2,
            approvals: 1,
            disapprovals: 0,
            current_user_vote: "approve",
          }),
        );
      }
      return new Response(
        JSON.stringify({
          groups: [
            {
              username: "reviewer",
              is_self: true,
              is_custos: false,
              timestamp: "2026-04-21T12:00:00+00:00",
              entries: [{ kind: "message", note_id: 1, rendered_html: "<p>First note</p>" }],
            },
          ],
          avatar_urls: {},
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipNotesCard, {
      props: {
        requestId: 10,
        summaryUrl: "/api/v1/membership/notes/10/summary",
        detailUrl: "/api/v1/membership/notes/10",
        addUrl: "/membership/requests/10/notes/add/",
        canWrite: true,
      },
    });

    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(wrapper.find('[data-membership-notes-card="10"]').classes()).toEqual(
      expect.arrayContaining(["card", "card-primary", "card-outline", "direct-chat", "direct-chat-primary", "collapsed-card"]),
    );
    expect(wrapper.find(".membership-notes-header-compact").exists()).toBe(true);
    expect(wrapper.find(".membership-notes-title").text()).toContain("Membership Committee notes");
    expect(wrapper.find('[data-membership-notes-count="10"]').classes()).toContain("text-bg-primary");
    expect(wrapper.find('[data-membership-notes-approvals="10"]').classes()).toContain("text-bg-warning");
    expect(wrapper.find('[data-membership-notes-disapprovals="10"]').classes()).toContain("text-bg-danger");
    expect(wrapper.find('[data-membership-notes-collapse="10"]').classes()).toEqual(expect.arrayContaining(["btn", "btn-tool"]));
    expect(wrapper.find('[data-membership-notes-collapse="10"] [aria-hidden="true"]').classes()).toContain("fa-plus");
    expect(wrapper.find(".card-tools").text()).not.toContain("You voted");

    await wrapper.get('[data-membership-notes-toggle="10"]').trigger("click");
    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(wrapper.html()).toContain("First note");
    expect(wrapper.find(".direct-chat-messages").exists()).toBe(true);
    expect(wrapper.find(".direct-chat-msg").exists()).toBe(true);
    expect(wrapper.find(".direct-chat-infos").exists()).toBe(true);
    expect(wrapper.find(".direct-chat-text").exists()).toBe(true);
    expect(wrapper.find('[data-membership-notes-collapse="10"] [aria-hidden="true"]').classes()).toContain("fa-minus");
    expect(wrapper.find(".card-footer").exists()).toBe(true);
    expect(wrapper.find(".card-footer .input-group").exists()).toBe(true);
    expect(wrapper.find('.input-group > .d-flex > button[data-note-action="message"]').exists()).toBe(true);
    expect(wrapper.find('.input-group .btn-group').exists()).toBe(false);
    expect(wrapper.find('[data-note-action="message"]').attributes("aria-label")).toBe("Send note");
    expect(wrapper.find('[data-note-action="message"] [aria-hidden="true"]').classes()).toContain("fa-paper-plane");
    expect(wrapper.find('[role="group"][aria-label="Vote actions"]').exists()).toBe(true);
    expect(wrapper.find('[data-note-action="vote_approve"]').classes()).toEqual(expect.arrayContaining(["btn-outline-secondary", "btn-sm", "flex-fill"]));

    await wrapper.get('[data-membership-notes-toggle="10"]').trigger("click");
    await wrapper.get('[data-membership-notes-toggle="10"]').trigger("click");
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(2);

    await wrapper.get('textarea[name="message"]').setValue("Second note");
    await wrapper.get('button[data-note-action="message"]').trigger("click");
    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(5);
    expect(fetchMock.mock.calls[2]?.[1]?.method).toBe("POST");
  });

  it("renders write failures without dropping the existing detail state", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === "POST") {
        return new Response(JSON.stringify({ ok: false, error: "Failed to add note." }), { status: 500 });
      }
      if (url.endsWith("/summary")) {
        return new Response(JSON.stringify({ note_count: 0, approvals: 0, disapprovals: 0, current_user_vote: null }));
      }
      return new Response(JSON.stringify({ groups: [], avatar_urls: {} }));
    });
    vi.stubGlobal("fetch", fetchMock);

    // A user's timeline spans requests, so it takes messages but no votes.
    const wrapper = mount(MembershipNotesCard, {
      props: {
        requestId: 11,
        summaryUrl: "/api/v1/membership/notes/11/summary",
        detailUrl: "/api/v1/membership/notes/11",
        addUrl: "/membership/requests/11/notes/add/",
        canWrite: true,
        targetType: "user",
        target: "alice",
      },
    });

    await flushPromises();
    await wrapper.get('[data-membership-notes-toggle="11"]').trigger("click");
    await flushPromises();
    await wrapper.get('textarea[name="message"]').setValue("Bad note");
    await wrapper.get('button[data-note-action="message"]').trigger("click");
    await flushPromises();

    expect(wrapper.find('[data-membership-notes-approvals="11"]').exists()).toBe(false);
    expect(wrapper.find('[data-note-action="vote_approve"]').exists()).toBe(false);
    expect(wrapper.text()).toContain("Failed to add note.");
    expect(wrapper.text()).toContain("No notes yet.");
    await wrapper.get('[data-membership-notes-error-close="11"]').trigger("click");
    expect(wrapper.find(".card-footer .alert").exists()).toBe(false);
    expect((wrapper.get('textarea[name="message"]').element as HTMLTextAreaElement).value).toBe("Bad note");
  });

  it.each([
    ["vote_approve", "approve", "approvals"],
    ["vote_disapprove", "disapprove", "disapprovals"],
  ])("posts %s and then highlights the vote cast", async (noteAction, vote, badge) => {
    let cast: string | null = null;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === "POST") {
        cast = vote;
        return new Response(JSON.stringify({ ok: true }));
      }
      if (String(input) === "/s") {
        return new Response(JSON.stringify({ note_count: 0, approvals: 0, disapprovals: 0, current_user_vote: cast }));
      }
      return new Response(JSON.stringify({ groups: [], avatar_urls: {} }));
    });
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(MembershipNotesCard, {
      props: { requestId: 3, summaryUrl: "/s", detailUrl: "/d", addUrl: "/a", canWrite: true, initialOpen: true },
    });
    await flushPromises();
    const badgeClasses = () => wrapper.get(`[data-membership-notes-${badge}="3"]`).classes();
    expect(badgeClasses()).not.toContain("text-bg-warning");

    await wrapper.get(`[data-note-action="${noteAction}"]`).trigger("click");
    await flushPromises();

    const post = fetchMock.mock.calls.find(([, init]) => init?.method === "POST")!;
    expect((post[1]!.body as URLSearchParams).get("note_action")).toBe(noteAction);
    expect(badgeClasses()).toContain("text-bg-warning");
  });

  it("disables message submission until the composer has non-whitespace text", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === "POST") {
        return new Response(JSON.stringify({ ok: true }));
      }
      if (url.endsWith("/summary")) {
        return new Response(JSON.stringify({ note_count: 0, approvals: 0, disapprovals: 0, current_user_vote: null }));
      }
      return new Response(JSON.stringify({ groups: [], avatar_urls: {} }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipNotesCard, {
      props: {
        requestId: 17,
        summaryUrl: "/api/v1/membership/notes/17/summary",
        detailUrl: "/api/v1/membership/notes/17",
        addUrl: "/membership/requests/17/notes/add/",
        canWrite: true,
      },
    });

    await flushPromises();
    await wrapper.get('[data-membership-notes-toggle="17"]').trigger("click");
    await flushPromises();

    const textarea = wrapper.get('textarea[name="message"]');
    const submitButton = wrapper.get('button[data-note-action="message"]');
    expect(submitButton.attributes("disabled")).toBeDefined();
    expect(submitButton.element.parentElement?.getAttribute("title")).toBe("Write a note first.");

    await textarea.setValue("   ");
    expect(submitButton.attributes("disabled")).toBeDefined();

    await submitButton.trigger("click");
    await textarea.trigger("keydown", { key: "Enter", ctrlKey: true });
    expect(fetchMock).toHaveBeenCalledTimes(2);

    await textarea.setValue("Ready to send");
    expect(submitButton.attributes("disabled")).toBeUndefined();
    expect(submitButton.element.parentElement?.getAttribute("title")).toBe("Send (Ctrl+Enter)");
  });

  it("keeps the form hidden for read-only viewers", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ note_count: 1, approvals: 0, disapprovals: 0, current_user_vote: null }))),
    );

    const wrapper = mount(MembershipNotesCard, {
      props: {
        requestId: 12,
        summaryUrl: "/api/v1/membership/notes/12/summary",
        detailUrl: "/api/v1/membership/notes/12",
        addUrl: "/membership/requests/12/notes/add/",
        canWrite: false,
      },
    });

    await flushPromises();

    expect(wrapper.find('textarea[name="message"]').exists()).toBe(false);
    expect(wrapper.find('button[data-note-action="message"]').exists()).toBe(false);
    expect(wrapper.find('[data-membership-notes-approvals="12"]').exists()).toBe(false);
  });

  it.each([["ctrlKey"], ["metaKey"]])("submits the message on Enter with %s, not on Enter alone", async (modifier) => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === "POST") {
        return new Response(JSON.stringify({ ok: true }));
      }
      if (url.endsWith("/summary")) {
        return new Response(JSON.stringify({ note_count: 0, approvals: 0, disapprovals: 0, current_user_vote: null }));
      }
      return new Response(JSON.stringify({ groups: [], avatar_urls: {} }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipNotesCard, {
      props: {
        requestId: 99,
        summaryUrl: "/api/v1/membership/notes/99/summary",
        detailUrl: "/api/v1/membership/notes/99",
        addUrl: "/membership/requests/99/notes/add/",
        canWrite: true,
      },
    });

    await flushPromises();
    await wrapper.get('[data-membership-notes-toggle="99"]').trigger("click");
    await flushPromises();

    const textarea = wrapper.get('textarea[name="message"]');
    await textarea.setValue("Send via keyboard");
    const posted = () => fetchMock.mock.calls.some(([, init]) => init?.method === "POST");

    await textarea.trigger("keydown", { key: "Enter" });
    expect(posted()).toBe(false);
    await textarea.trigger("keydown", { key: "Enter", [modifier]: true });
    await flushPromises();
    expect(posted()).toBe(true);
  });

  it("degrades summary failures to the legacy warning badge state", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/summary")) {
        return new Response(JSON.stringify({ error: "summary failed" }), { status: 503 });
      }
      return new Response(JSON.stringify({ error: "detail failed" }), { status: 503 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(MembershipNotesCard, {
      props: {
        requestId: 13,
        summaryUrl: "/api/v1/membership/notes/13/summary",
        detailUrl: "/api/v1/membership/notes/13",
        addUrl: "/membership/requests/13/notes/add/",
        canWrite: true,
      },
    });

    await flushPromises();
    await flushPromises();

    expect(wrapper.find('[data-membership-notes-count="13"]').text()).toBe("!");
    expect(wrapper.find('[data-membership-notes-count="13"]').classes()).toContain("text-bg-warning");
    expect(wrapper.find('[data-membership-notes-count="13"]').attributes("title")).toBe("Note summary unavailable");
    expect(wrapper.find(".alert").exists()).toBe(false);

    await wrapper.get('[data-membership-notes-toggle="13"]').trigger("click");
    await flushPromises();
    await flushPromises();

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(wrapper.text()).toContain("Failed to load notes.");
    expect(wrapper.find(".card-footer .alert .btn-close").exists()).toBe(true);
  });

  it("renders legacy compact header layout, request links, bubble styling, and diff line breaks", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/summary")) {
          return new Response(JSON.stringify({ note_count: 1, approvals: 0, disapprovals: 1, current_user_vote: "disapprove" }));
        }
        return new Response(
          JSON.stringify({
            groups: [
              {
                username: "astra-custodia",
                is_self: false,
                is_custos: true,
                timestamp: "2026-04-21T12:00:00+00:00",
                membership_request_id: 123,
                entries: [
                  { kind: "message", note_id: 1, rendered_html: "<p>Styled note</p>" },
                  {
                    kind: "action",
                    note_id: 2,
                    action: { type: "request_resubmitted" },
                    request_resubmitted_diff_rows: [
                      {
                        question: "Why?",
                        old_value: "Line one\nLine two",
                        new_value: "Updated one\nUpdated two",
                      },
                    ],
                  },
                ],
              },
              {
                username: "Bob",
                is_self: false,
                is_custos: false,
                timestamp: "2026-04-22T12:00:00+00:00",
                membership_request_id: 123,
                entries: [{ kind: "message", note_id: 3, rendered_html: "<p>Bob's note</p>" }],
              },
              {
                username: "alice",
                is_self: true,
                is_custos: false,
                timestamp: "2026-04-23T12:00:00+00:00",
                membership_request_id: 124,
                entries: [{ kind: "message", note_id: 4, rendered_html: "<p>My note</p>" }],
              },
            ],
            avatar_urls: { bob: "https://avatars.example/bob.png" },
          }),
        );
      }),
    );

    const wrapper = mount(MembershipNotesCard, {
      props: {
        requestId: 16,
        summaryUrl: "/api/v1/membership/notes/16/summary",
        detailUrl: "/api/v1/membership/notes/16",
        addUrl: "/membership/requests/16/notes/add/",
        canWrite: true,
        targetType: "user",
        target: "alice",
      },
    });

    await flushPromises();
    await wrapper.get('[data-membership-notes-toggle="16"]').trigger("click");
    await flushPromises();
    await flushPromises();

    expect(wrapper.find(".direct-chat-messages").attributes("style")).toContain("max-height: 260px");
    const [custosGroup, bobGroup, ownGroup] = wrapper.findAll(".direct-chat-msg");
    expect(ownGroup?.find('.direct-chat-infos a[href="/membership/request/124/"]').text()).toBe("(req. #124)");
    expect(custosGroup?.find(".direct-chat-infos .direct-chat-name.float-start").text()).toBe("Astra Custodia");
    expect(custosGroup?.find(".direct-chat-infos .direct-chat-timestamp.float-end").text()).toContain("Apr 21, 2026, 12:00 UTC");
    expect(custosGroup?.find('.direct-chat-infos a[href="/membership/request/123/"]').text()).toContain("(req. #123)");
    expect(custosGroup?.find(".direct-chat-img").attributes("src")).toBe("/static/core/images/almalinux-logo.svg");
    const custosBubbles = custosGroup?.findAll(".membership-notes-bubbles .direct-chat-text") ?? [];
    expect(custosBubbles[0]?.attributes("style")).toContain("border: 1px dashed var(--bs-border-color)");
    expect(custosBubbles[0]?.attributes("style")).toContain("--bubble-fg: var(--bs-body-color)");
    expect(custosBubbles[1]?.attributes("style")).toContain("--bubble-bg: var(--bs-tertiary-bg)");
    expect(custosBubbles[1]?.attributes("style")).toContain("--bubble-fg: var(--bs-body-color)");
    expect(custosBubbles[1]?.text()).toContain("Request resubmitted");
    expect(custosBubbles[1]?.find("i").classes()).toContain("fa-rotate-right");

    // Avatars are keyed by lowercased username; another author's bubble takes their colour.
    expect(bobGroup?.find(".direct-chat-img").attributes("src")).toBe("https://avatars.example/bob.png");
    expect(bobGroup?.find(".direct-chat-text").attributes("style")).toContain(`--bubble-bg: ${noteBubbleBackground("Bob", false)}`);
    // A pastel author colour keeps the CSS's fixed dark text; --bs-body-color would turn white on dark.
    expect(bobGroup?.find(".direct-chat-text").attributes("style")).not.toContain("--bubble-fg");
    const oldResponse = wrapper.get('[data-request-resubmitted-old]');
    const newResponse = wrapper.get('[data-request-resubmitted-new]');
    expect(oldResponse.element.textContent).toBe("Line one\nLine two");
    expect(oldResponse.attributes("style")).toContain("white-space: pre-line");
    expect(newResponse.element.textContent).toBe("Updated one\nUpdated two");
    expect(newResponse.attributes("style")).toContain("white-space: pre-line");
    expect(wrapper.find('[data-membership-notes-disapprovals="16"]').exists()).toBe(false);
  });

  it("restores the legacy contacted-email diagnostics without rendering raw html in the modal body", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/summary")) {
          return new Response(JSON.stringify({ note_count: 1, approvals: 0, disapprovals: 0, current_user_vote: null }));
        }
        return new Response(
          JSON.stringify({
            groups: [
              {
                username: "reviewer",
                is_self: true,
                is_custos: false,
                timestamp: "2026-04-21T13:45:00+00:00",
                entries: [
                  {
                    kind: "action",
                    note_id: 5,
                    action: { type: "contacted", kind: "approved", email_id: 77 },
                    contacted_email: {
                      email_id: 77,
                      to: ["alice@example.com"],
                      cc: ["cc@example.com"],
                      bcc: ["bcc@example.com"],
                      subject: "Approval notice",
                      from_email: "noreply@example.com",
                      reply_to: "committee@example.com",
                      recipient_delivery_status: 20,
                      headers: [["X-Test", "value"]],
                      html: "<img src=x onerror=alert('boom')><p>HTML body</p>",
                      text: "Plain text body",
                      logs: [
                        {
                          date: "2026-04-21T13:45:00+00:00",
                          status: 0,
                          message: "accepted by relay",
                          exception_type: "",
                        },
                      ],
                    },
                  },
                ],
              },
            ],
            avatar_urls: {},
          }),
        );
      }),
    );

    const wrapper = mount(MembershipNotesCard, {
      props: {
        requestId: 14,
        summaryUrl: "/api/v1/membership/notes/14/summary",
        detailUrl: "/api/v1/membership/notes/14",
        addUrl: "/membership/requests/14/notes/add/",
        canWrite: false,
      },
    });

    await flushPromises();
    await wrapper.get('[data-membership-notes-toggle="14"]').trigger("click");
    await flushPromises();
    await flushPromises();

    expect(wrapper.find(".direct-chat-text").text()).toContain("Approval email sent");
    // The email opens in a Vue-controlled dialog, and only on request.
    expect(wrapper.find(".modal").exists()).toBe(false);
    await wrapper.get('button[aria-label="View email"]').trigger("click");
    const modal = wrapper.get("#membership-email-modal-14-77");
    expect(modal.text()).toContain("From");
    expect(modal.text()).toContain("Reply-To");
    expect(modal.text()).toContain("Other headers");
    expect(modal.text()).toContain("Plain text body");
    // Status codes are named in the UI; three recipients share one rolled-up status.
    expect(modal.text()).toContain("Delivered");
    expect(modal.text()).toContain("Single rolled-up status across all recipients.");
    const logCells = modal.findAll("tbody td").map((cell) => cell.text());
    const expectedTimestamp = "Apr 21, 2026, 13:45 UTC";
    expect(logCells[0]).toBe(expectedTimestamp);
    expect(logCells[1]).toBe("sent");
    expect(logCells[2]).toContain("accepted by relay");

    expect(wrapper.find(".direct-chat-infos .direct-chat-timestamp.float-start").text()).toContain(expectedTimestamp);
    expect(wrapper.find('iframe[title="Email HTML preview"]').attributes("srcdoc")).toContain("<img src=x onerror=alert('boom')><p>HTML body</p>");
    expect(wrapper.find('.modal-body img').exists()).toBe(false);
    expect(wrapper.find('.modal-body script').exists()).toBe(false);
    expect(wrapper.get('iframe[title="Email HTML preview"]').attributes("sandbox")).toBe("");

    await modal.get(".modal-footer .btn-outline-secondary").trigger("click");
    expect(wrapper.find(".modal").exists()).toBe(false);
    await wrapper.get('button[aria-label="View email"]').trigger("click");
    await wrapper.get(".modal-header button").trigger("click");
    expect(wrapper.find(".modal").exists()).toBe(false);
  });

  it("says what an email has no record of, and shows codes it has no name for", () => {
    const email = {
      email_id: 1,
      to: ["alice@example.com"],
      cc: [],
      bcc: [],
      subject: "Approval notice",
      from_email: "",
      reply_to: "",
      recipient_delivery_status: null,
      headers: [],
      html: "",
      text: "Plain",
      logs: [],
    };
    const bare = mount(ContactedEmailModal, { props: { modalId: "m1", contactedEmail: email } });
    expect(bare.text()).toContain("No aggregate recipient status recorded.");
    expect(bare.text()).toContain("No HTML content.");
    expect(bare.text()).toContain("No delivery logs recorded.");
    expect(bare.find("iframe").exists()).toBe(false);

    const unnamed = mount(ContactedEmailModal, {
      props: {
        modalId: "m2",
        contactedEmail: {
          ...email,
          recipient_delivery_status: 95,
          logs: [{ date: "2026-04-21T13:45:00+00:00", status: 96, message: "refused", exception_type: "SMTPDataError" }],
        },
      },
    });
    expect(unnamed.text()).toContain("95");
    expect(unnamed.findAll("tbody td").map((cell) => cell.text().replace(/\s+/g, " ")).slice(1)).toEqual([
      "96",
      "refused SMTPDataError",
    ]);
  });

  it("links the old and new representatives of a representative change to their profiles", async () => {
    const representativeChange = (noteId: number, old: string) => ({
      kind: "action",
      note_id: noteId,
      action: { type: "representative_changed", old, new: "bob" },
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input).endsWith("/summary")) {
          return new Response(JSON.stringify({ note_count: 2, approvals: 0, disapprovals: 0, current_user_vote: null }));
        }
        return new Response(
          JSON.stringify({
            groups: [
              {
                username: "reviewer",
                is_self: true,
                is_custos: false,
                timestamp: "2026-10-18T10:00:00+00:00",
                entries: [representativeChange(1, "carol"), representativeChange(2, "")],
              },
            ],
            avatar_urls: {},
          }),
        );
      }),
    );

    const wrapper = mount(MembershipNotesCard, {
      props: {
        requestId: 15,
        summaryUrl: "/api/v1/membership/notes/15/summary",
        detailUrl: "/api/v1/membership/notes/15",
        addUrl: "/membership/requests/15/notes/add/",
        canWrite: false,
      },
    });

    await flushPromises();
    await wrapper.get('[data-membership-notes-toggle="15"]').trigger("click");
    await flushPromises();
    await flushPromises();

    const bubbles = wrapper.findAll(".membership-notes-bubbles .direct-chat-text");
    expect(bubbles.map((bubble) => bubble.text().replace(/\s+/g, " "))).toEqual([
      "Representative changed carol → bob",
      "Representative changed (none) → bob",
    ]);
    expect(bubbles[0]?.find('a[href="/user/carol/"]').text()).toBe("carol");
    expect(bubbles[0]?.find('a[href="/user/bob/"]').text()).toBe("bob");
    expect(bubbles[1]?.findAll("a").map((link) => link.attributes("href"))).toEqual(["/user/bob/"]);
  });

  it("posts a note once however often the buttons are clicked while the request is pending", async () => {
    let finishPost: ((value: Response) => void) | undefined;
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === "POST") {
        return new Promise<Response>((resolve) => {
          finishPost = resolve;
        });
      }
      if (String(input).endsWith("/summary")) {
        return Promise.resolve(new Response(JSON.stringify({ note_count: 0, approvals: 0, disapprovals: 0, current_user_vote: null })));
      }
      return Promise.resolve(new Response(JSON.stringify({ groups: [], avatar_urls: {} })));
    });
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(MembershipNotesCard, {
      props: {
        requestId: 12,
        summaryUrl: "/api/v1/membership/notes/12/summary",
        detailUrl: "/api/v1/membership/notes/12",
        addUrl: "/membership/requests/12/notes/add/",
        canWrite: true,
        initialOpen: true,
      },
    });
    await flushPromises();

    await wrapper.get('textarea[name="message"]').setValue("Once only");
    await wrapper.get('button[data-note-action="message"]').trigger("click");
    await wrapper.get('textarea[name="message"]').trigger("keydown", { key: "Enter", ctrlKey: true });
    await wrapper.get('button[data-note-action="vote_approve"]').trigger("click");

    const posts = () => fetchMock.mock.calls.filter(([, init]) => init?.method === "POST");
    expect(posts()).toHaveLength(1);
    expect(wrapper.get('button[data-note-action="message"]').attributes("disabled")).toBeDefined();
    expect(wrapper.get('button[data-note-action="vote_approve"]').attributes("disabled")).toBeDefined();
    expect(wrapper.get('button[data-note-action="vote_disapprove"]').attributes("disabled")).toBeDefined();

    finishPost?.(new Response(JSON.stringify({ ok: true })));
    await flushPromises();
    await flushPromises();

    expect(wrapper.get('button[data-note-action="vote_approve"]').attributes("disabled")).toBeUndefined();
  });
});