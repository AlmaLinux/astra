import { readDatasetString } from "../shared/dataset";

export interface DebugSankeyFlow {
  from: string;
  to: string;
  flow: number;
}

export interface DebugSankeyBootstrap {
  flowsJsonId: string;
  electedJsonId: string;
  eliminatedJsonId: string;
}

export function readDebugSankeyBootstrap(root: HTMLElement): DebugSankeyBootstrap | null {
  const flowsJsonId = readDatasetString(root.dataset.debugSankeyFlowsId);
  const electedJsonId = readDatasetString(root.dataset.debugSankeyElectedId);
  const eliminatedJsonId = readDatasetString(root.dataset.debugSankeyEliminatedId);
  if (!flowsJsonId || !electedJsonId || !eliminatedJsonId) {
    return null;
  }
  return { flowsJsonId, electedJsonId, eliminatedJsonId };
}