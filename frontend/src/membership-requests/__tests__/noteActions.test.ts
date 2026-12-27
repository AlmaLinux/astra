import { describe, expect, it } from "vitest";

import { noteActionIcon, noteActionLabel, noteBubbleBackground } from "../noteActions";

describe("noteActionLabel", () => {
  it.each([
    [{ type: "request_created" }, "Request created"],
    [{ type: "request_reopened" }, "Request reopened"],
    [{ type: "on_hold_override_approved" }, "Request approved (on hold override)"],
    [{ type: "vote", value: "Approve " }, "Voted approve"],
    [{ type: "vote", value: "disapprove" }, "Voted disapprove"],
    [{ type: "vote", value: "maybe" }, "Voted"],
    [{ type: "contacted", kind: "accepted" }, "Approval email sent"],
    [{ type: "contacted", kind: "on_hold" }, "Asked for info"],
    [{ type: "contacted", kind: "rfi" }, "Asked for info"],
    [{ type: "contacted", kind: "submitted" }, "User contacted"],
    [{ type: "dues_changed", new_dues_usd: 20000, default_dues_usd: 20000, discount_percent: 0 }, "Dues set to the default $20,000"],
    [
      { type: "dues_changed", new_dues_usd: 5000, default_dues_usd: 20000, discount_percent: 75 },
      "Dues set to $5,000 of $20,000 (75% in-kind discount)",
    ],
    [
      { type: "expiry_changed", old_expires_at: "2026-10-01T23:59:59+00:00", new_expires_at: "2027-10-01T23:59:59+00:00" },
      "Expiration changed from Oct 1, 2026 to Oct 1, 2027",
    ],
    [{ type: "expiry_changed", old_expires_at: null, new_expires_at: "2027-10-01T23:59:59+00:00" }, "Expiration set to Oct 1, 2027"],
    [{ type: "terminated", expires_at: "2027-10-01T23:59:59+00:00" }, "Membership terminated (was due to expire Oct 1, 2027)"],
    [{ type: "terminated", expires_at: null }, "Membership terminated"],
    [{ type: "terminated", expires_at: null, reason_category: "no_longer_needed" }, "Membership terminated by member (No longer needed)"],
    [{ type: "expired", expires_at: "2027-10-01T23:59:59+00:00" }, "Membership expired on Oct 1, 2027"],
    [{ type: "freeipa_group_add_failed", group_cn: "almalinux-gold" }, "FreeIPA group access could not be granted (almalinux-gold)"],
    [{ type: "something_new" }, "something_new"],
  ])("words %o as %s", (action, expected) => {
    expect(noteActionLabel(action)).toBe(expected);
  });
});

describe("noteActionIcon", () => {
  it("gives every known action its own icon and falls back for unknown ones", () => {
    expect(noteActionIcon({ type: "request_reopened" })).toBe("fa-rotate-left");
    expect(noteActionIcon({ type: "vote", value: "disapprove" })).toBe("fa-thumbs-down");
    expect(noteActionIcon({ type: "expiry_changed" })).toBe("fa-calendar-days");
    expect(noteActionIcon({ type: "something_new" })).toBe("fa-bolt");
  });
});

describe("noteBubbleBackground", () => {
  it("keeps one colour per author, whatever the case, and greys system messages", () => {
    expect(noteBubbleBackground("Alice", false)).toBe(noteBubbleBackground("alice", false));
    expect(noteBubbleBackground("alice", false)).toMatch(/^#[0-9A-F]{6}$/);
    // System messages follow the theme (a CSS variable); only author colours are fixed pastels.
    expect(noteBubbleBackground("-", true)).toBe("var(--bs-secondary-bg)");
  });
});
