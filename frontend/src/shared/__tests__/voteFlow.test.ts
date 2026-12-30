import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import VoteFlow from "../components/VoteFlow.vue";

// Two seats: alice is elected at once, bob's surplus-less votes leave him eliminated in round 2.
const flows = [
  { from: "Voters", to: "Round 1 · bob", flow: 2 },
  { from: "Voters", to: "Round 1 · alice", flow: 5 },
  { from: "Voters", to: "Round 1 · carol", flow: 3 },
  { from: "Round 1 · alice", to: "Round 2 · alice", flow: 4 },
  { from: "Round 1 · alice", to: "Round 2 · carol", flow: 1 },
  { from: "Round 1 · bob", to: "Round 2 · carol", flow: 0.5 },
  { from: "Round 1 · bob", to: "Round 2 · No next choice", flow: 1.5 },
  { from: "Round 1 · carol", to: "Round 2 · carol", flow: 3 },
];

describe("VoteFlow", () => {
  it("lists each candidate's votes per round and how the count ended for them", () => {
    const wrapper = mount(VoteFlow, {
      props: {
        flows,
        electedNodes: ["Round 1 · alice", "Round 2 · alice"],
        eliminatedNodes: ["Round 1 · bob"],
        canvasId: "chart",
        canvasLabel: "Vote flow by round",
      },
    });

    const rows = wrapper.findAll("tr").map((row) => row.findAll("th, td").map((cell) => cell.text()));
    expect(rows).toEqual([
      ["Candidate", "Round 1", "Round 2", "Result"],
      ["alice", "5", "4", "Elected"],
      ["carol", "3", "4.5000", "Not elected"],
      ["bob", "2", "0", "Eliminated"],
      ["No next choice", "0", "1.5000", ""],
    ]);
  });
});
