import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import TableBase from "../components/TableBase.vue";

describe("TableBase", () => {
  const rows = [
    { id: 11, name: "Alice", status: "pending" },
    { id: 12, name: "Bob", status: "pending" },
  ];

  it("renders slot-based row cells and emits bulk-submit with selected IDs", async () => {
    const wrapper = mount(TableBase, {
      props: {
        rows,
        count: 2,
        currentPage: 1,
        pageSize: 30,
        isLoading: false,
        error: "",
        getRowId: (row) => (row as { id: number }).id,
        columns: [
          { key: "name", label: "Name" },
          { key: "status", label: "Status" },
        ],
        checkboxClass: "shared-checkbox",
        paginationAriaLabel: "Shared pagination",
        buildPageHref: (pageNumber: number) => `?page=${pageNumber}`,
        bulkActions: [
          { value: "approve", label: "Approve" },
        ],
      },
      slots: {
        "header-tools": "",
        "header-meta": "",
        "row-cells": '<td class="name-cell">{{ row.name }}</td><td>{{ row.status }}</td>',
        "empty-state": "",
        "footer-meta": "",
      },
    });

    const rowCheckbox = wrapper.get<HTMLInputElement>('tbody input[type="checkbox"][name="selected"][value="11"]');
    await rowCheckbox.setValue(true);
    await wrapper.find("select[name='bulk_action']").setValue("approve");
    await wrapper.find("form").trigger("submit");

    expect(wrapper.emitted("bulk-submit")?.[0]?.[0]).toEqual({
      action: "approve",
      scope: undefined,
      selectedIds: ["11"],
    });
    expect(wrapper.find(".name-cell").text()).toBe("Alice");
  });

  it("keeps a table that stacks its rows readable as a table, with a visible select all", async () => {
    const wrapper = mount(TableBase, {
      props: {
        rows,
        count: 2,
        currentPage: 1,
        pageSize: 30,
        isLoading: false,
        error: "",
        getRowId: (row) => (row as { id: number }).id,
        columns: [{ key: "name", label: "Name" }],
        checkboxClass: "shared-checkbox",
        paginationAriaLabel: "Shared pagination",
        buildPageHref: (pageNumber: number) => `?page=${pageNumber}`,
        stacked: true,
      },
      slots: { "row-cells": "<td>{{ row.name }}</td>" },
    });

    // Laying the rows out as blocks can drop the built-in semantics, so they are stated.
    expect(wrapper.get("table").attributes("role")).toBe("table");
    expect(wrapper.findAll("thead th").map((th) => th.attributes("role"))).toEqual(["columnheader", "columnheader"]);
    expect(wrapper.findAll("tbody tr").map((tr) => tr.attributes("role"))).toEqual(["row", "row"]);
    expect(wrapper.findAll("tbody td").every((td) => td.attributes("role") === "cell")).toBe(true);

    expect(wrapper.get("thead label").text()).toBe("Select all");
    await wrapper.get("thead input").setValue(true);
    expect(wrapper.findAll<HTMLInputElement>("tbody input").map((box) => box.element.checked)).toEqual([true, true]);

    // Rows that arrive later get the roles too.
    await wrapper.setProps({ rows: [...rows, { id: 13, name: "Carol", status: "pending" }] });
    expect(wrapper.findAll("tbody tr")[2].attributes("role")).toBe("row");
  });

  it("pages through the shared pager and clears the selection on page change", async () => {
    const wrapper = mount(TableBase, {
      props: {
        rows,
        count: 75,
        currentPage: 2,
        pageSize: 30,
        isLoading: false,
        error: "",
        getRowId: (row) => (row as { id: number }).id,
        columns: [{ key: "name", label: "Name" }],
        checkboxClass: "shared-checkbox",
        paginationAriaLabel: "Shared pagination",
        buildPageHref: (pageNumber: number) => `?page=${pageNumber}`,
      },
      slots: {
        "row-cells": "<td>{{ row.name }}</td>",
        "footer-meta": "<span class='selected-meta'>{{ selectedCount }} selected</span>",
      },
    });

    expect(wrapper.text()).toContain("Showing 31-60 of 75");
    expect(wrapper.get("ul.pagination").attributes("aria-label")).toBe("Shared pagination");

    await wrapper.get<HTMLInputElement>('tbody input[value="11"]').setValue(true);
    expect(wrapper.get(".selected-meta").text()).toBe("1 selected");

    await wrapper.get('a[aria-label="Next"]').trigger("click");
    expect(wrapper.emitted("page-change")).toEqual([[3]]);
    expect(wrapper.get(".selected-meta").text()).toBe("0 selected");
  });

  it("selects every row on screen at once, and sends nothing while a bulk action is running", async () => {
    const wrapper = mount(TableBase, {
      props: {
        rows,
        count: 2,
        currentPage: 1,
        pageSize: 30,
        isLoading: false,
        error: "",
        getRowId: (row) => (row as { id: number }).id,
        columns: [{ key: "name", label: "Name", align: "center" as const }],
        checkboxClass: "shared-checkbox",
        paginationAriaLabel: "Shared pagination",
        buildPageHref: (pageNumber: number) => `?page=${pageNumber}`,
        bulkActions: [{ value: "approve", label: "Approve" }],
        bulkSubmitting: true,
      },
      slots: { "row-cells": "<td>{{ row.name }}</td>" },
    });
    const selectAll = wrapper.get<HTMLInputElement>('input[aria-label="Select all rows"]');
    const selected = () => wrapper.findAll<HTMLInputElement>('input[name="selected"]').filter((box) => box.element.checked).length;

    expect(wrapper.findAll("th")[1].classes()).toContain("text-center");
    await selectAll.setValue(true);
    expect(selected()).toBe(2);

    await wrapper.find("select[name='bulk_action']").setValue("approve");
    await wrapper.find("form").trigger("submit");
    expect(wrapper.emitted("bulk-submit")).toBeUndefined();

    await wrapper.setProps({ bulkSubmitting: false });
    await wrapper.find("form").trigger("submit");
    expect(wrapper.emitted("bulk-submit")).toEqual([[{ action: "approve", scope: undefined, selectedIds: ["11", "12"] }]]);

    await selectAll.setValue(false);
    expect(selected()).toBe(0);
  });

  it("renders loading, error, and empty states inside tbody rows", async () => {
    const loadingWrapper = mount(TableBase, {
      props: {
        rows: [],
        count: 0,
        currentPage: 1,
        pageSize: 30,
        isLoading: true,
        error: "",
        getRowId: (row) => (row as { id: number }).id,
        columns: [{ key: "name", label: "Name" }],
        checkboxClass: "shared-checkbox",
        paginationAriaLabel: "Shared pagination",
        buildPageHref: (pageNumber: number) => `?page=${pageNumber}`,
      },
      slots: {
        "header-tools": "",
        "header-meta": "",
        "row-cells": "<td></td>",
        "empty-state": "",
        "footer-meta": "",
      },
    });
    expect(loadingWrapper.get("tbody td").attributes("colspan")).toBe("2");
    expect(loadingWrapper.get("tbody td").text()).toContain("Loading...");

    await loadingWrapper.setProps({ isLoading: false, error: "boom" });
    expect(loadingWrapper.get("tbody td").text()).toContain("boom");

    await loadingWrapper.setProps({ error: "" });
    expect(loadingWrapper.get("tbody td").text()).toContain("No items.");
  });
});
