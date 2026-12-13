import { describe, expect, it } from "vitest";

import { groupChoices, userChoices } from "../selectChoices";

describe("selectChoices", () => {
  it("labels users with their full name when it differs from the username", () => {
    expect(userChoices({
      users: [
        { username: "bob", full_name: "Bob Example" },
        { username: "carol", full_name: "" },
        { username: "dave", full_name: "dave" },
      ],
    })).toEqual([
      { id: "bob", text: "Bob Example (bob)" },
      { id: "carol", text: "carol" },
      { id: "dave", text: "dave" },
    ]);
  });

  it("labels groups with their description, truncating long ones", () => {
    const choices = groupChoices({
      groups: [
        { cn: "infra-very-long-group", description: "A very long description ".repeat(8).trim() },
        { cn: "docs", description: "Documentation" },
        { cn: "plain", description: "" },
      ],
    });

    expect(choices[0]?.id).toBe("infra-very-long-group");
    expect(choices[0]?.text).toMatch(/^infra-very-long-group: A very long description .*\.\.\.$/);
    expect(choices[0]?.text.length).toBeLessThan(100);
    expect(choices.slice(1)).toEqual([
      { id: "docs", text: "docs: Documentation" },
      { id: "plain", text: "plain" },
    ]);
  });

  it("treats a payload without results as no choices", () => {
    expect(userChoices({})).toEqual([]);
    expect(groupChoices(null)).toEqual([]);
  });
});
