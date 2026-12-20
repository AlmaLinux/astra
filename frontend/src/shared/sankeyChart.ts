import { seriesColor } from "./chartPalette";
import { onChartThemeChange, readChartThemeColors } from "./chartTheme";
import { plural } from "./plural";

export interface SankeyFlow {
  from: string;
  to: string;
  flow: number;
}

interface SankeyNodeInfo {
  roundName: string;
  candidate: string;
  isRoundNode: boolean;
}

// The node of the votes that leave the count in a round: NO_NEXT_CHOICE in core/elections_sankey.py.
const NO_NEXT_CHOICE = "No next choice";

interface SankeyNode {
  key: string;
  in?: number;
  out?: number;
}

interface SankeyChartInstance {
  destroy?: () => void;
}

type ChartConstructor = new (...args: unknown[]) => SankeyChartInstance;

interface SankeyDatasetContext {
  dataset?: { data?: SankeyFlow[] };
  dataIndex?: number;
  raw?: Partial<SankeyFlow>;
}

// The plugin's tooltip items: a node's element carries its node, a flow's item its data row.
interface SankeyTooltipContext {
  element: { node?: SankeyNode };
  raw?: SankeyFlow;
}

function roundIndex(label: string): number {
  const match = /^Round\s+(\d+)/.exec(label);
  if (!match) {
    return 0;
  }
  return Number.parseInt(match[1], 10) || 0;
}

function splitNode(nodeId: string): SankeyNodeInfo {
  const raw = String(nodeId || "");
  if (raw.startsWith("Round ")) {
    const parts = raw.split(" · ");
    if (parts.length >= 2) {
      return {
        roundName: parts[0] || "",
        candidate: parts.slice(1).join(" · "),
        isRoundNode: true,
      };
    }
    return {
      roundName: raw,
      candidate: raw,
      isRoundNode: true,
    };
  }
  return {
    roundName: "",
    candidate: raw,
    isRoundNode: false,
  };
}

function readFlowNode(context: SankeyDatasetContext, key: "from" | "to"): string {
  const indexedRow = context.dataset?.data?.[context.dataIndex ?? -1];
  const row = indexedRow ?? context.raw;
  return String(row?.[key] || "");
}

function nodeSize(node: SankeyNode): number {
  const incoming = typeof node.in === "number" ? node.in : 0;
  const outgoing = typeof node.out === "number" ? node.out : 0;
  return Math.max(incoming || outgoing, outgoing || incoming, 0);
}

function formatVotes(value: number): string {
  if (!Number.isFinite(value)) {
    return "";
  }
  const rounded = Math.round(value);
  if (Math.abs(value - rounded) < 1e-6) {
    return String(rounded);
  }
  return Number(value).toFixed(4);
}

function buildSankeyPresentation(flows: SankeyFlow[], electedNodes: string[], eliminatedNodes: string[]) {
  const candidateNames = new Set<string>();
  const nodeIds = new Set<string>();

  for (const flow of flows) {
    for (const nodeId of [String(flow.from || ""), String(flow.to || "")]) {
      nodeIds.add(nodeId);
      const { candidate } = splitNode(nodeId);
      // The votes that left the count take no series colour, so they are grey and never look like a candidate.
      if (candidate && candidate !== "Voters" && candidate !== NO_NEXT_CHOICE) {
        candidateNames.add(candidate);
      }
    }
  }

  // The votes that left the count run along the bottom, below every candidate.
  const priority: Record<string, number> = {};
  for (const nodeId of nodeIds) {
    if (splitNode(nodeId).candidate === NO_NEXT_CHOICE) {
      priority[nodeId] = 1;
    }
  }

  const colors: Record<string, string> = {};
  [...candidateNames].sort().forEach((label, index) => {
    colors[label] = seriesColor(index);
  });

  const electedSet = new Set(electedNodes.map((nodeId) => String(nodeId || "").trim()).filter(Boolean));
  const eliminatedSet = new Set(eliminatedNodes.map((nodeId) => String(nodeId || "").trim()).filter(Boolean));
  const candidateRounds: Record<string, { min: number; max: number }> = {};
  const firstElectedRound: Record<string, number> = {};

  for (const nodeId of nodeIds) {
    if (nodeId === "Voters") {
      continue;
    }
    const info = splitNode(nodeId);
    if (!info.roundName) {
      continue;
    }
    const index = roundIndex(info.roundName);
    if (!index) {
      continue;
    }
    const ranges = candidateRounds[info.candidate] || { min: index, max: index };
    ranges.min = Math.min(index, ranges.min);
    ranges.max = Math.max(index, ranges.max);
    candidateRounds[info.candidate] = ranges;
  }

  for (const nodeId of electedNodes) {
    const info = splitNode(String(nodeId || ""));
    if (!info.roundName) {
      continue;
    }
    const index = roundIndex(info.roundName);
    if (!index) {
      continue;
    }
    if (!firstElectedRound[info.candidate] || index < firstElectedRound[info.candidate]) {
      firstElectedRound[info.candidate] = index;
    }
  }

  const labels: Record<string, string> = {};
  for (const nodeId of nodeIds) {
    if (nodeId === "Voters") {
      labels[nodeId] = "AlmaLinux\nCommunity\nVoters";
      continue;
    }
    const info = splitNode(nodeId);
    const candidateLabel = info.candidate || nodeId;
    if (info.roundName) {
      const index = roundIndex(info.roundName);
      const ranges = candidateRounds[candidateLabel];
      const electedIndex = firstElectedRound[candidateLabel] || null;
      if (ranges && index !== ranges.min && index !== ranges.max && index !== electedIndex) {
        labels[nodeId] = "";
        continue;
      }
    }
    let prefix = "";
    if (eliminatedSet.has(nodeId)) {
      prefix = "X ";
    } else if (electedSet.has(nodeId)) {
      prefix = "✓ ";
    }
    labels[nodeId] = `${prefix}${candidateLabel}`;
  }

  return {
    labels,
    priority,
    colorForNode(nodeId: string): string {
      if (nodeId === "Voters") {
        // Read per call: a fixed dark navy vanishes on the dark card, and the chart re-resolves this on update.
        return readChartThemeColors().text;
      }
      const info = splitNode(nodeId);
      return colors[info.candidate] || "#6c757d";
    },
  };
}

function votesText(value: number): string {
  const votes = formatVotes(value);
  return `${votes} ${plural(Number(votes), "vote")}`;
}

function tooltipLabel(context: SankeyTooltipContext, labels: Record<string, string>): string {
  const node = context.element.node;
  if (!node) {
    return `${context.raw?.from} → ${context.raw?.to}: ${votesText(context.raw?.flow ?? Number.NaN)}`;
  }
  const info = splitNode(node.key);
  const roundLabel = info.roundName ? `${info.roundName} · ` : "";
  // Middle rounds hide their labels on the chart, so the tooltip falls back to the candidate.
  return `${roundLabel}${labels[node.key] || info.candidate}: ${votesText(nodeSize(node))}`;
}

export function buildSankeyChart(
  chartFactory: ChartConstructor,
  canvas: HTMLCanvasElement,
  flows: SankeyFlow[],
  electedNodes: string[],
  eliminatedNodes: string[],
): SankeyChartInstance | null {
  const context = canvas.getContext("2d");
  if (!context) {
    return null;
  }

  const presentation = buildSankeyPresentation(flows, electedNodes, eliminatedNodes);
  // The sankey plugin defaults its label and node border colours to black, ignoring Chart.defaults,
  // and reads them as plain values, so they are set here and refreshed on a theme change.
  const dataset = {
    data: flows,
    priority: presentation.priority,
    labels: presentation.labels,
    colorFrom: (context: SankeyDatasetContext) => presentation.colorForNode(readFlowNode(context, "from")),
    colorTo: (context: SankeyDatasetContext) => presentation.colorForNode(readFlowNode(context, "to")),
    colorMode: "gradient",
    borderWidth: 1,
    color: "",
    borderColor: "",
  };
  const applyThemeColors = (): void => {
    const { text, grid } = readChartThemeColors();
    dataset.color = text;
    dataset.borderColor = grid;
  };
  applyThemeColors();
  const chart = new chartFactory(context, {
    type: "sankey",
    data: { datasets: [dataset] },
    options: {
      plugins: {
        legend: {
          display: false,
        },
        tooltip: {
          callbacks: {
            label: (context: SankeyTooltipContext) => tooltipLabel(context, presentation.labels),
          },
        },
      },
    },
  });
  const stopThemeUpdates = onChartThemeChange(applyThemeColors);
  const destroyChart = chart.destroy?.bind(chart);
  chart.destroy = () => {
    stopThemeUpdates();
    destroyChart?.();
  };
  return chart;
}