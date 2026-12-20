(function () {
  function norm(value) {
    return (value || "").toString().trim().toLowerCase().replace(/[^a-z0-9]/g, "");
  }

  function chooseDelimiter(line) {
    const candidates = [",", "\t", ";", "|"];
    let best = ",";
    let bestCount = -1;
    for (const delimiter of candidates) {
      const count = line.split(delimiter).length - 1;
      if (count > bestCount) {
        bestCount = count;
        best = delimiter;
      }
    }
    return best;
  }

  function parseCsvRow(line, delimiter) {
    const out = [];
    let current = "";
    let inQuotes = false;
    for (let i = 0; i < line.length; i += 1) {
      const ch = line[i];
      if (ch === '"') {
        if (inQuotes && line[i + 1] === '"') {
          current += '"';
          i += 1;
          continue;
        }
        inQuotes = !inQuotes;
        continue;
      }
      if (ch === delimiter && !inQuotes) {
        out.push(current.trim());
        current = "";
        continue;
      }
      current += ch;
    }
    if (current || line.endsWith(delimiter)) {
      out.push(current.trim());
    }
    return out.filter(Boolean);
  }

  function pickHeader(headers, preferredNorms) {
    const normalized = headers.map((header) => ({ raw: header, norm: norm(header) }));
    for (const preferred of preferredNorms) {
      const match = normalized.find((item) => item.norm === norm(preferred));
      if (match) {
        return match.raw;
      }
    }
    return "";
  }

  function ensureCsvFormatSelected(formatSelect) {
    if (!formatSelect) {
      return;
    }
    const csvOption = Array.from(formatSelect.options || []).find(
      (opt) => norm(opt.value).includes("csv") || norm(opt.text || opt.label || "").includes("csv"),
    );
    if (csvOption) {
      formatSelect.value = csvOption.value;
    }
  }

  // Replaces a select's options with the file's headers, keeping what the admin already chose.
  function populateSelect(select, headers) {
    const current = select.value;
    select.options.length = 0;
    const autoOption = document.createElement("option");
    autoOption.value = "";
    autoOption.textContent = "Auto-detect";
    select.appendChild(autoOption);
    for (const header of headers) {
      const option = document.createElement("option");
      option.value = header;
      option.textContent = header;
      select.appendChild(option);
    }
    if (current) {
      select.value = current;
    }
    if (window.jQuery) {
      try {
        window.jQuery(select).trigger("change.select2");
      } catch (e) {
        // Ignore if select2 is not bound.
      }
    }
  }

  // The header names an unset column select should pick: the select's own `data-preferred-norms`,
  // then its logical name (`id_start_date_column` -> `start_date`, `startdate`), then the page's aliases.
  function preferredNormsFor(select, aliases) {
    const fromAttribute = (select.dataset.preferredNorms || "").split("|").map(norm).filter(Boolean);
    const logicalName = (select.id || "").replace(/^id_/, "").replace(/_column$/, "");
    if (!logicalName) {
      return fromAttribute;
    }
    return [...fromAttribute, logicalName, logicalName.replaceAll("_", ""), ...(aliases[logicalName] || [])];
  }

  /**
   * Fills the importer's column dropdowns from the header line of the chosen CSV file.
   *
   * Every `select` whose id ends in `_column`, and every select with `data-preferred-norms`, is repopulated
   * and auto-picked. Options:
   *  - `fallbackNorms`: extra header names per logical column name, merged with the page's
   *    `#csv-column-fallback-norms` JSON when it has one.
   *  - `onFileChange(hasFile)`: shows the column rows; defaults to toggling `.js-column-selector-row`.
   *    Called when a file is chosen or cleared, and once on load.
   */
  function initCsvHeaderDropdowns(options = {}) {
    function init() {
      const fileInput = document.getElementById("id_import_file");
      if (!fileInput) {
        return;
      }
      const formatSelect = document.getElementById("id_format");
      const headerPreview = document.getElementById("csv-header-preview");
      const headerPreviewItems = document.getElementById("csv-header-preview-items");
      const pageNorms = document.getElementById("csv-column-fallback-norms");
      const aliases = { ...(pageNorms ? JSON.parse(pageNorms.textContent || "{}") : {}), ...(options.fallbackNorms || {}) };
      const selects = Array.from(document.querySelectorAll("select")).filter(
        (el) => (el.id && el.id.endsWith("_column")) || el.dataset.preferredNorms,
      );
      const rows = Array.from(document.querySelectorAll(".js-column-selector-row"));
      const onFileChange =
        options.onFileChange ||
        function (hasFile) {
          for (const row of rows) {
            row.style.display = hasFile ? "" : "none";
          }
        };
      const hasFile = () => !!(fileInput.files && fileInput.files.length);

      function applyHeaders(headers) {
        for (const select of selects) {
          const wasEmpty = !select.value;
          populateSelect(select, headers);
          if (wasEmpty) {
            const picked = pickHeader(headers, preferredNormsFor(select, aliases));
            if (picked) {
              select.value = picked;
            }
          }
        }
        if (headerPreview && headerPreviewItems) {
          headerPreviewItems.textContent = headers.join(", ");
          headerPreview.style.display = headers.length ? "block" : "none";
        }
      }

      fileInput.addEventListener("change", function () {
        const file = fileInput.files && fileInput.files[0];
        if (!file) {
          onFileChange(false);
          return;
        }
        ensureCsvFormatSelected(formatSelect);
        onFileChange(true);
        const reader = new FileReader();
        reader.onload = function () {
          const lines = (reader.result || "").toString().split(/\r\n|\n|\r/).filter(Boolean);
          if (!lines.length) {
            return;
          }
          const firstLine = lines[0].replace(/^﻿/, "");
          const headers = parseCsvRow(firstLine, chooseDelimiter(firstLine));
          if (headers.length) {
            applyHeaders(headers);
          }
        };
        reader.readAsText(file);
      });

      ensureCsvFormatSelected(formatSelect);
      onFileChange(hasFile());
    }

    // Bind synchronously once the DOM is there: a file picked before a deferred init would fire "change" unheard.
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", init);
    } else {
      init();
    }
  }

  window.csvImportHeaders = {
    norm,
    chooseDelimiter,
    parseCsvRow,
    pickHeader,
    initCsvHeaderDropdowns,
  };
})();
