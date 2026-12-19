// Row selection of the CSV import previews. The ticked row numbers travel to the confirm step
// in the hidden `selected_row_numbers` field; "Select all" ticks every matched row.
(function () {
  function parseSelected(raw) {
    const out = new Set();
    for (const part of (raw || "").split(",")) {
      const n = Number.parseInt(part.trim(), 10);
      if (Number.isFinite(n) && n > 0) {
        out.add(n);
      }
    }
    return out;
  }

  function bootSelection() {
    const selectedInput = document.querySelector("input[name='selected_row_numbers']");
    if (!selectedInput) {
      return;
    }

    const allMatchInput = document.getElementById("id_all_match_row_numbers");
    const allMatch = parseSelected(allMatchInput ? allMatchInput.value : "");
    const selectAll = document.getElementById("id_select_all_matches");
    const checkboxes = Array.from(document.querySelectorAll("input.js-match-select[data-row-number]"));

    function rowNumber(checkbox) {
      return Number.parseInt(checkbox.dataset.rowNumber || "", 10);
    }

    function save(selected) {
      selectedInput.value = Array.from(selected).sort((a, b) => a - b).join(",");
      if (selectAll) {
        selectAll.checked = allMatch.size > 0 && allMatch.size === selected.size;
      }
    }

    let selected = parseSelected(selectedInput.value);
    for (const cb of checkboxes) {
      cb.checked = selected.has(rowNumber(cb));
      cb.addEventListener("change", function () {
        if (cb.checked) {
          selected.add(rowNumber(cb));
        } else {
          selected.delete(rowNumber(cb));
        }
        save(selected);
      });
    }
    save(selected);

    if (selectAll) {
      selectAll.addEventListener("change", function () {
        selected = selectAll.checked ? new Set(allMatch) : new Set();
        for (const cb of checkboxes) {
          cb.checked = selected.has(rowNumber(cb));
        }
        save(selected);
      });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bootSelection);
  } else {
    bootSelection();
  }
})();
