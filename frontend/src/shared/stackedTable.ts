// Tables that show each row as a block below 768 px, so nothing has to be scrolled sideways.
// A table opts in with `v-stacked-table`; its cells choose their place with the `stack-*` classes
// (stackedTable.css) and may name themselves with `data-stack-label`.
// From 768 px a table can also do so for lack of room around it: `v-stacked-table="'wide'"` for one
// of many columns, `"'narrow'"` for one of a few in a narrow column.

import type { Directive } from "vue";

import "./stackedTable.css";

type StackedTable = boolean | "wide" | "narrow" | undefined;

// Laying rows out as blocks makes some browsers drop the table's semantics, so they are stated.
function decorate(table: HTMLTableElement, mode: StackedTable): void {
  if (mode === false) {
    return;
  }
  table.classList.add("table-stacked");
  // The room the table has is its parent's; stackedTable.css asks how much that is.
  table.parentElement!.classList.add("table-stacked-room");
  if (mode === "wide" || mode === "narrow") {
    table.parentElement!.classList.add(`table-stacked-room-${mode}`);
  }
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

export const vStackedTable: Directive<HTMLTableElement, StackedTable> = {
  mounted: (table, binding) => decorate(table, binding.value),
  updated: (table, binding) => decorate(table, binding.value),
};
