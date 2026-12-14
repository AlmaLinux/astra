import { describe, expect, it } from "vitest";

import { CHART_SERIES_COLORS, seriesColor } from "../chartPalette";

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
    for (const color of CHART_SERIES_COLORS) {
      expect(contrast(color, CARD_LIGHT), color).toBeGreaterThanOrEqual(3);
      expect(contrast(color, CARD_DARK), color).toBeGreaterThanOrEqual(3);
    }
  });

  it("wraps around when a chart has more series than colours", () => {
    expect(seriesColor(CHART_SERIES_COLORS.length)).toBe(seriesColor(0));
  });

  it("adds an alpha channel for translucent fills", () => {
    expect(seriesColor(0, 0.5)).toBe(`${CHART_SERIES_COLORS[0]}80`);
  });
});
