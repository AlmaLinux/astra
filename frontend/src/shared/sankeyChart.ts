import type { ChartDataset, TooltipItem } from "chart.js";
import {
  Flow,
  NodeElement,
  SankeyController,
  type SankeyDataPoint,
  type SankeyNode,
  type SankeyScriptableContext,
} from "chartjs-chart-sankey";

import { Chart } from "./chart";
import { seriesColor } from "./chartPalette";
import { onChartThemeChange, readChartThemeColors } from "./chartTheme";
import { plural } from "./plural";

// Only the audit log and debug pages draw a sankey, so only they pay for the plugin.
Chart.register(SankeyController, Flow, NodeElement);

export type SankeyFlow = SankeyDataPoint;

interface SankeyNodeInfo {
  roundName: string;
  candidate: string;
  isRoundNode: boolean;
}

// The node of the votes that leave the count in a round: NO_NEXT_CHOICE in core/elections_sankey.py.
const NO_NEXT_CHOICE = "No next choice";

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

function nodeSize(node: SankeyNode): number {
  return Math.max(node.in || node.out, node.out || node.in, 0);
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

export interface SankeyRoundRow {
  candidate: string;
  // Aligned with the table's rounds, as the chart's tooltips word them.
  votes: string[];
  result: "Elected" | "Eliminated" | "Not elected" | "";
}

export interface SankeyRoundTable {
  rounds: string[];
  rows: SankeyRoundRow[];
}

const RESULT_ORDER: SankeyRoundRow["result"][] = ["Elected", "Not elected", "Eliminated", ""];

/** What the chart draws, as a table: each candidate's votes per round and how the count ended for them. */
export function sankeyRoundTable(flows: SankeyFlow[], electedNodes: string[], eliminatedNodes: string[]): SankeyRoundTable {
  const incoming = new Map<string, number>();
  const outgoing = new Map<string, number>();
  for (const flow of flows) {
    outgoing.set(flow.from, (outgoing.get(flow.from) ?? 0) + flow.flow);
    incoming.set(flow.to, (incoming.get(flow.to) ?? 0) + flow.flow);
  }

  // A candidate with no votes at all has no flow, only the node that says how they ended.
  const nodeIds = new Set([...incoming.keys(), ...outgoing.keys(), ...electedNodes, ...eliminatedNodes]);
  nodeIds.delete("Voters");
  const nodes = [...nodeIds].map((id) => ({ id, ...splitNode(id) }));
  const rounds = [...new Set(nodes.map((node) => node.roundName))].sort((a, b) => roundIndex(a) - roundIndex(b));
  const elected = new Set(electedNodes.map((id) => splitNode(id).candidate));
  const eliminated = new Set(eliminatedNodes.map((id) => splitNode(id).candidate));

  const rows = [...new Set(nodes.map((node) => node.candidate))].map((candidate) => {
    const totals = rounds.map((roundName) => {
      const node = nodes.find((other) => other.candidate === candidate && other.roundName === roundName);
      return node ? Math.max(incoming.get(node.id) ?? 0, outgoing.get(node.id) ?? 0) : 0;
    });
    const result: SankeyRoundRow["result"] = candidate === NO_NEXT_CHOICE ? ""
      : elected.has(candidate) ? "Elected"
        : eliminated.has(candidate) ? "Eliminated" : "Not elected";
    return { candidate, totals, result };
  });
  rows.sort((a, b) => (
    RESULT_ORDER.indexOf(a.result) - RESULT_ORDER.indexOf(b.result)
    || (b.totals.at(-1) ?? 0) - (a.totals.at(-1) ?? 0)
    || a.candidate.localeCompare(b.candidate)
  ));

  return { rounds, rows: rows.map(({ candidate, totals, result }) => ({ candidate, votes: totals.map(formatVotes), result })) };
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

// A node's tooltip item holds the node's bar, a flow's item the flow it is for.
function tooltipLabel(context: TooltipItem<"sankey">, labels: Record<string, string>): string {
  const node = context.element instanceof NodeElement ? context.element.node : undefined;
  if (!node) {
    const { from, to, flow } = context.parsed._custom;
    return `${from.key} → ${to.key}: ${votesText(flow)}`;
  }
  const info = splitNode(node.key);
  const roundLabel = info.roundName ? `${info.roundName} · ` : "";
  // Middle rounds hide their labels on the chart, so the tooltip falls back to the candidate.
  return `${roundLabel}${labels[node.key] || info.candidate}: ${votesText(nodeSize(node))}`;
}

export function buildSankeyChart(
  canvas: HTMLCanvasElement,
  flows: SankeyFlow[],
  electedNodes: string[],
  eliminatedNodes: string[],
): Chart<"sankey", SankeyFlow[]> | null {
  const context = canvas.getContext("2d");
  if (!context) {
    return null;
  }

  const presentation = buildSankeyPresentation(flows, electedNodes, eliminatedNodes);
  // The sankey plugin defaults its label and node border colours to black, ignoring Chart.defaults,
  // and reads them as plain values, so they are set here and refreshed on a theme change.
  const dataset: ChartDataset<"sankey", SankeyFlow[]> = {
    data: flows,
    parsing: { from: "from", to: "to", flow: "flow" },
    priority: presentation.priority,
    labels: presentation.labels,
    colorFrom: (context: SankeyScriptableContext) => presentation.colorForNode(context.raw.from),
    colorTo: (context: SankeyScriptableContext) => presentation.colorForNode(context.raw.to),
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
  const chart = new Chart<"sankey", SankeyFlow[]>(context, {
    type: "sankey",
    data: { datasets: [dataset] },
    options: {
      // The box it sits in sets the height; a fixed ratio would squash it on a narrow screen.
      maintainAspectRatio: false,
      plugins: {
        legend: {
          display: false,
        },
        tooltip: {
          callbacks: {
            label: (context) => tooltipLabel(context, presentation.labels),
          },
        },
      },
    },
  });
  const stopThemeUpdates = onChartThemeChange(applyThemeColors);
  const destroyChart = chart.destroy.bind(chart);
  chart.destroy = () => {
    stopThemeUpdates();
    destroyChart();
  };
  return chart;
}