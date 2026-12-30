<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from "vue";

import { select2JQuery, type JQueryElement } from "../browserGlobals";
import { announcePick, nameOpenSearchField, vSelect2Invalid } from "../select2";

/** A picked option: the submitted value and what the operator sees. */
export interface SelectChoice {
  id: string;
  text: string;
  // Listed but not selectable, with `note` saying why.
  disabled?: boolean;
  note?: string;
}

// A single-choice select whose options come from a search API. When select2 is loaded it
// owns the <option>s (it adds the picked result itself), so Vue renders none and this
// component only mirrors `value` into the select and reports picks.
const props = withDefaults(
  defineProps<{
    id?: string;
    name: string;
    value: string;
    label: string;
    ajaxUrl: string;
    placeholder?: string;
    invalid?: boolean;
    // How many characters to type before searching; 0 lists results as soon as it opens.
    minimumInputLength?: number;
    extraParams?: () => Record<string, string>;
    toChoices: (payload: unknown) => SelectChoice[];
  }>(),
  { minimumInputLength: 0 },
);

const emit = defineEmits<{ change: [choice: SelectChoice] }>();

const selectEl = ref<HTMLSelectElement | null>(null);
let select2: JQueryElement | null = null;

function showValue(value: string, label: string): void {
  const element = selectEl.value;
  if (element === null) {
    return;
  }
  // The blank option backs select2's placeholder and clear button.
  element.replaceChildren(new Option("", ""));
  if (value) {
    element.append(new Option(label || value, value, true, true));
  }
  element.value = value;
  // Only select2 needs to hear about it; a plain "change" would loop back into a pick.
  select2?.trigger?.("change.select2");
}

function report(id: string, text: string): void {
  if (id === props.value) {
    return;
  }
  emit("change", { id, text: text || id });
}

// How select2 lists an option; a plain string is shown as text.
function listedChoice(choice: SelectChoice): string | HTMLElement {
  if (!choice.note) {
    return choice.text;
  }
  const option = document.createElement("div");
  // A note is a sentence: it has to wrap in a narrow dropdown.
  option.className = "text-wrap";
  for (const [text, className] of [[choice.text, ""], [choice.note, "small"]]) {
    const line = option.appendChild(document.createElement("div"));
    line.className = className;
    line.textContent = text;
  }
  return option;
}

function onNativeChange(): void {
  const element = selectEl.value!;
  report(element.value, element.selectedOptions.item(0)?.textContent || "");
}

onMounted(() => {
  showValue(props.value, props.label);
  const jq = select2JQuery();
  if (jq === null || selectEl.value === null) {
    return;
  }
  select2 = jq(selectEl.value);
  select2.select2?.({
    width: "100%",
    allowClear: true,
    placeholder: props.placeholder || "",
    minimumInputLength: props.minimumInputLength,
    templateResult: listedChoice,
    ajax: {
      url: props.ajaxUrl,
      dataType: "json",
      delay: 200,
      data: (params: { term?: string } | undefined) => ({
        q: params?.term != null ? String(params.term) : "",
        ...(props.extraParams?.() ?? {}),
      }),
      processResults: (payload: unknown) => ({ results: props.toChoices(payload) }),
      cache: true,
    },
  });
  // select2 announces picks through jQuery only, which native listeners never see.
  select2.on?.("select2:select", (event) => {
    const data = event.params?.data;
    report(String(data?.id ?? ""), String(data?.text ?? ""));
    announcePick(selectEl.value!);
  });
  select2.on?.("select2:clear", () => {
    report("", "");
    announcePick(selectEl.value!);
  });
  select2.on?.("select2:open", () => nameOpenSearchField(selectEl.value!));
});

watch(
  () => props.value,
  (value) => {
    if (selectEl.value !== null && selectEl.value.value !== value) {
      showValue(value, props.label);
    }
  },
);

onBeforeUnmount(() => {
  select2?.select2?.("destroy");
});
</script>

<template>
  <select
    :id="id"
    ref="selectEl"
    :name="name"
    v-select2-invalid="invalid"
    class="form-select"
    :data-ajax-url="ajaxUrl"
    :data-placeholder="placeholder"
    @change="onNativeChange"
  ></select>
</template>
