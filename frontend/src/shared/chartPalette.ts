// Series colours that keep 3:1 or better against both the light card (#fff) and the dark card
// (#082336), so marks stay visible whichever theme the page is in. The first is Science Blue.
// Contrast on #fff / #082336: 5.21/3.09, 3.58/4.50, 4.01/4.02, 4.62/3.49, 3.93/4.10,
// 4.95/3.25, 3.37/4.77, 3.49/4.61, 4.37/3.69, 4.71/3.42.
export const CHART_SERIES_COLORS = [
  "#0069da",
  "#e8590c",
  "#4a8f1f",
  "#d6336c",
  "#0f8f8f",
  "#7950f2",
  "#ff4649",
  "#9a8a00",
  "#6b7a8f",
  "#a1662f",
] as const;

/** The colour of the series at `index`, wrapping around; `alpha` (0-1) makes a translucent fill. */
export function seriesColor(index: number, alpha = 1): string {
  const color = CHART_SERIES_COLORS[index % CHART_SERIES_COLORS.length];
  return alpha >= 1 ? color : `${color}${Math.round(alpha * 255).toString(16).padStart(2, "0")}`;
}
