import { describe, expect, it } from "vitest";

import { spreadLabels } from "../endLabels";

describe("spreadLabels", () => {
  it("leaves labels with room where they are", () => {
    expect(spreadLabels([150, 90, 20], 16, 0, 200)).toEqual([150, 90, 20]);
  });

  it("moves crowded labels apart, keeping their order, without leaving the plot", () => {
    // From the bottom of the stack up: the last two sit on top of each other at the plot's top.
    const spread = spreadLabels([120, 40, 12, 10], 16, 8, 200);

    expect(spread).toEqual([120, 40, 24, 8]);
  });

  it("starts above the plot's bottom edge", () => {
    expect(spreadLabels([199, 198], 16, 0, 200)).toEqual([199, 183]);
  });
});
