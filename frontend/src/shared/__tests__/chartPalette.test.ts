import { describe, expect, it } from "vitest";

import { CHART_SERIES_COLORS, stackSponsorLevels, STATS_COLORS } from "../chartPalette";

const CARD_LIGHT = "#ffffff";
const CARD_DARK = "#082336";

function luminance(hex: string): number {
  const [red, green, blue] = [1, 3, 5].map((start) => {
    const channel = Number.parseInt(hex.slice(start, start + 2), 16) / 255;
    return channel <= 0.03928 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
}

function contrast(first: string, second: string): number {
  const [light, dark] = [luminance(first), luminance(second)].sort((a, b) => b - a);
  return (light + 0.05) / (dark + 0.05);
}

describe("chart series palette", () => {
  it("keeps every series colour at 3:1 or better on the light and the dark card", () => {
    for (const color of [...CHART_SERIES_COLORS, ...Object.values(STATS_COLORS)]) {
      expect(contrast(color, CARD_LIGHT), color).toBeGreaterThanOrEqual(3);
      expect(contrast(color, CARD_DARK), color).toBeGreaterThanOrEqual(3);
    }
  });
});

describe("sponsor levels", () => {
  const level = (code: string, annual_dues_usd: number) => ({ code, annual_dues_usd });

  it("stacks the known levels from Silver at the bottom to Platinum, whatever order they arrive in", () => {
    const stacked = stackSponsorLevels([level("platinum", 100000), level("gold", 20000), level("silver", 2500), level("ruby", 5000)]);

    expect(stacked.map(({ code }) => code)).toEqual(["silver", "gold", "ruby", "platinum"]);
    expect(new Set(stacked.map(({ color }) => color)).size).toBe(4);
  });

  it("keeps a level's colour when another one is missing", () => {
    const all = stackSponsorLevels([level("silver", 2500), level("gold", 20000), level("ruby", 5000)]);
    const withoutGold = stackSponsorLevels([level("silver", 2500), level("ruby", 5000)]);

    expect(withoutGold[1].color).toBe(all[2].color);
  });

  it("puts further levels on top, cheapest first, each in a colour of its own", () => {
    const stacked = stackSponsorLevels([level("diamond", 500000), level("bronze", 500), level("platinum", 100000), level("silver", 2500)]);

    expect(stacked.map(({ code }) => code)).toEqual(["silver", "platinum", "bronze", "diamond"]);
    expect(new Set(stacked.map(({ color }) => color)).size).toBe(4);
  });
});
