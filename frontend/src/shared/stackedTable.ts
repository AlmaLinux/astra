// Tables that show each row as a block below 768 px, so nothing has to be scrolled sideways.
// A table opts in with `v-stacked-table`; its cells choose their place with the `stack-*` classes
// (stackedTable.css) and may name themselves with `data-stack-label`.

import type { Directive } from "vue";

import "./stackedTable.css";

// Laying rows out as blocks makes some browsers drop the table's semantics, so they are stated.
function decorate(table: HTMLTableElement, enabled: boolean | undefined): void {
  if (enabled === false) {
    return;
  }
  table.classList.add("table-stacked");
  table.setAttribute("role", "table");
  for (const group of [table.tHead, ...table.tBodies]) {
    if (!group) {
      continue;
    }
    group.setAttribute("role", "rowgroup");
    for (const row of group.rows) {
      row.setAttribute("role", "row");
      for (const cell of row.cells) {
        const header = cell.getAttribute("scope") === "row" ? "rowheader" : "columnheader";
        cell.setAttribute("role", cell.tagName === "TH" ? header : "cell");
      }
    }
  }
}

export const vStackedTable: Directive<HTMLTableElement, boolean | undefined> = {
  mounted: (table, binding) => decorate(table, binding.value),
  updated: (table, binding) => decorate(table, binding.value),
};
