<script setup lang="ts">
// A popover that takes a first and a last day. Render it with v-if inside a positioned wrapper
// around the button that opens it: it hangs below the wrapper, aligned with its right edge (on a
// phone, as wide as the wrapper). Remove it on `apply` and `cancel`; it then gives the focus back
// to `opener`, unless it closed on a click on another control. All days are ISO days
// ("2026-03-06") in UTC.
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useId, useTemplateRef } from "vue";

import { useFormValidation } from "../composables/useFormValidation";
import { formatUtcDate, formatUtcFullDate, formatUtcMonth, parseTypedDay, shiftIsoDay } from "../dateFormatting";
import { keepTabInside, takesFocus } from "../focusTrap";
import FormField from "./FormField.vue";

const props = defineProps<{
  start: string;
  end: string;
  today: string;
  opener: HTMLElement | null;
  // The sentence under the calendar, for a valid period of that many days.
  summary: (days: number) => string;
}>();

const emit = defineEmits<{
  apply: [start: string, end: string];
  cancel: [];
}>();

const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

const id = useId();
const root = useTemplateRef<HTMLElement>("root");
const form = useTemplateRef<HTMLFormElement>("form");
const fromInput = useTemplateRef<HTMLInputElement>("fromInput");
const toInput = useTemplateRef<HTMLInputElement>("toInput");

const fromText = ref(formatUtcDate(props.start));
const toText = ref(formatUtcDate(props.end));
// "" while the text is not a date.
const from = computed(() => parseTypedDay(fromText.value));
const to = computed(() => parseTypedDay(toText.value));

// ISO days and months sort as text.
function notAfterToday(day: string): string {
  return day < props.today ? day : props.today;
}

function monthOf(day: string): string {
  return day.slice(0, 7);
}

function addMonths(month: string, count: number): string {
  const [year, number] = month.split("-").map(Number);
  return new Date(Date.UTC(year, number - 1 + count, 1)).toISOString().slice(0, 7);
}

function daysIn(month: string): number {
  const [year, number] = month.split("-").map(Number);
  return new Date(Date.UTC(year, number, 0)).getUTCDate();
}

/** 0 for Monday to 6 for Sunday. */
function weekday(day: string): number {
  return (new Date(day).getUTCDay() + 6) % 7;
}

/** The same day of another month, or its last one where the month is shorter. */
function sameDay(day: string, months: number): string {
  const month = addMonths(monthOf(day), months);
  return `${month}-${String(Math.min(Number(day.slice(8)), daysIn(month))).padStart(2, "0")}`;
}

const narrowScreen = window.matchMedia("(max-width: 767.98px)");
const isNarrow = ref(narrowScreen.matches);
const monthCount = computed(() => (isNarrow.value ? 1 : 2));

function onWidthChange(event: MediaQueryListEvent): void {
  isNarrow.value = event.matches;
}

// The month on the right, or the only one.
const lastMonth = ref(monthOf(notAfterToday(props.end)));

const months = computed(() =>
  Array.from({ length: monthCount.value }, (_, index) => {
    const month = addMonths(lastMonth.value, index + 1 - monthCount.value);
    const cells = [
      ...Array<string>(weekday(`${month}-01`)).fill(""),
      ...Array.from({ length: daysIn(month) }, (__, day) => `${month}-${String(day + 1).padStart(2, "0")}`),
    ];
    const weeks = Array.from({ length: Math.ceil(cells.length / 7) }, (__, week) =>
      Array.from({ length: 7 }, (___, column) => cells[week * 7 + column] ?? ""),
    );
    return { month, caption: formatUtcMonth(month), weeks };
  }),
);
const monthsShown = computed(() => months.value.map((month) => month.caption).join(" and "));
const atCurrentMonth = computed(() => lastMonth.value >= monthOf(props.today));

function isShown(day: string): boolean {
  return months.value.some((shown) => shown.month === monthOf(day));
}

/** Move the calendar as little as it takes to show `day`. */
function show(day: string): void {
  const month = monthOf(notAfterToday(day));
  if (month > lastMonth.value) {
    lastMonth.value = month;
  } else if (!isShown(`${month}-01`)) {
    lastMonth.value = monthOf(notAfterToday(`${addMonths(month, monthCount.value - 1)}-01`));
  }
}

function showPreviousMonth(): void {
  lastMonth.value = addMonths(lastMonth.value, -1);
}

function showNextMonth(): void {
  if (!atCurrentMonth.value) {
    lastMonth.value = addMonths(lastMonth.value, 1);
  }
}

// The calendar's one tab stop.
const focusedDay = ref(notAfterToday(props.end));
const tabStop = computed(() =>
  [focusedDay.value, to.value, from.value, `${lastMonth.value}-01`].find(
    (day) => day !== "" && day <= props.today && isShown(day),
  ),
);

const hasRange = computed(() => from.value !== "" && from.value <= to.value && to.value <= props.today);
const sentence = computed(() =>
  hasRange.value ? props.summary((Date.parse(to.value) - Date.parse(from.value)) / 86_400_000 + 1) : "",
);

function inRange(day: string): boolean {
  return hasRange.value && day > from.value && day < to.value;
}

function isEndPoint(day: string): boolean {
  return day !== "" && day <= props.today && (day === from.value || day === to.value);
}

function dayName(day: string): string {
  const role = [day === from.value ? "start" : "", day === to.value ? "end" : ""].filter(Boolean).join(" and ");
  return role ? `${formatUtcFullDate(day)}, ${role}` : formatUtcFullDate(day);
}

// Whether the next day picked is the end, and whether To is still waiting for that pick.
let pickingEnd = false;
let awaitingEnd = false;

function endProblem(): string {
  if (!to.value) {
    return awaitingEnd && !toText.value ? "" : "Enter a date.";
  }
  if (to.value > props.today) {
    return "The end can't be in the future.";
  }
  return from.value && to.value < from.value ? "The end can't be before the start." : "";
}

const { validateForm, onFieldBlur, onFieldInput } = useFormValidation(() => {
  // A field left by pressing Cancel is checked after the click, when the picker may be gone.
  fromInput.value?.setCustomValidity(from.value ? "" : "Enter a date.");
  toInput.value?.setCustomValidity(endProblem());
});

/** Check a field again after something other than typing in it changed what is right. */
function recheck(input: HTMLInputElement | null): void {
  input?.dispatchEvent(new Event("change", { bubbles: true }));
}

function onTypedStart(): void {
  pickingEnd = false;
  awaitingEnd = false;
  if (from.value) {
    show(from.value);
  }
  recheck(toInput.value);
}

function onTypedEnd(): void {
  pickingEnd = false;
  awaitingEnd = false;
  if (to.value) {
    lastMonth.value = monthOf(notAfterToday(to.value));
  }
}

/** A date accepted in either form is shown in the UI's own. */
function onLeaveForm(event: FocusEvent): void {
  if (event.target === fromInput.value && from.value) {
    fromText.value = formatUtcDate(from.value);
  } else if (event.target === toInput.value && to.value) {
    toText.value = formatUtcDate(to.value);
  }
  onFieldBlur(event);
}

async function pick(day: string): Promise<void> {
  focusedDay.value = day;
  if (!pickingEnd) {
    fromText.value = formatUtcDate(day);
    toText.value = "";
    pickingEnd = true;
    awaitingEnd = true;
  } else if (day < from.value) {
    fromText.value = formatUtcDate(day);
  } else {
    toText.value = formatUtcDate(day);
    pickingEnd = false;
    awaitingEnd = false;
  }
  await nextTick();
  recheck(fromInput.value);
  recheck(toInput.value);
}

async function onDayKeydown(event: KeyboardEvent, day: string): Promise<void> {
  if (event.altKey || event.ctrlKey || event.metaKey) {
    return;
  }
  const moves: Record<string, () => string> = {
    ArrowLeft: () => shiftIsoDay(day, -1),
    ArrowRight: () => shiftIsoDay(day, 1),
    ArrowUp: () => shiftIsoDay(day, -7),
    ArrowDown: () => shiftIsoDay(day, 7),
    Home: () => shiftIsoDay(day, -weekday(day)),
    End: () => shiftIsoDay(day, 6 - weekday(day)),
    PageUp: () => sameDay(day, -1),
    PageDown: () => sameDay(day, 1),
  };
  const move = moves[event.key];
  if (!move) {
    return;
  }
  event.preventDefault();
  const target = notAfterToday(move());
  focusedDay.value = target;
  show(target);
  await nextTick();
  root.value?.querySelector<HTMLElement>(`[data-day="${target}"]`)?.focus();
}

function apply(): void {
  awaitingEnd = false;
  if (validateForm(form.value!)) {
    emit("apply", from.value, to.value);
  }
}

// A drag that starts inside (selecting a field's text) and ends outside is not a click outside.
let pressedInside = false;

function isInside(event: Event): boolean {
  // The path as it was when the event fired: the target may have been re-rendered since.
  const path = event.composedPath();
  return path.includes(root.value!) || (props.opener !== null && path.includes(props.opener));
}

function onDocumentPointerDown(event: Event): void {
  pressedInside = isInside(event);
}

// Set when the click that closes the picker was on a control, which then keeps the focus.
let focusTaken = false;

function onDocumentClick(event: Event): void {
  const outside = !pressedInside && !isInside(event);
  pressedInside = false;
  if (outside) {
    // Judged by what was clicked: a click on blank space may focus an ancestor such as <main>.
    focusTaken = event.composedPath().some(takesFocus);
    emit("cancel");
  }
}

// Capture: nothing on the page can keep a click from it, and the click that opened the picker is past.
onMounted(() => {
  document.addEventListener("pointerdown", onDocumentPointerDown, true);
  document.addEventListener("click", onDocumentClick, true);
  narrowScreen.addEventListener("change", onWidthChange);
  fromInput.value!.focus();
});

onBeforeUnmount(() => {
  document.removeEventListener("pointerdown", onDocumentPointerDown, true);
  document.removeEventListener("click", onDocumentClick, true);
  narrowScreen.removeEventListener("change", onWidthChange);
  if (!focusTaken) {
    props.opener?.focus();
  }
});
</script>

<template>
  <div
    ref="root"
    class="date-range-picker card mb-0"
    role="dialog"
    aria-label="Custom period"
    tabindex="-1"
    @keydown.esc.prevent.stop="emit('cancel')"
    @keydown.tab="keepTabInside($event, root, root)"
  >
    <form
      ref="form"
      novalidate
      @submit.prevent="apply"
      @focusout="onLeaveForm"
      @input="onFieldInput"
      @change="onFieldInput"
    >
      <div class="card-body">
        <div class="row gx-3">
          <FormField class="col-md-6" label="From" :input-id="`${id}-from`">
            <input
              :id="`${id}-from`"
              ref="fromInput"
              v-model="fromText"
              type="text"
              class="form-control"
              autocomplete="off"
              @input="onTypedStart"
            />
          </FormField>
          <FormField class="col-md-6" label="To" :input-id="`${id}-to`">
            <input
              :id="`${id}-to`"
              ref="toInput"
              v-model="toText"
              type="text"
              class="form-control"
              autocomplete="off"
              @input="onTypedEnd"
            />
          </FormField>
        </div>

        <div class="d-flex justify-content-between">
          <div v-for="(shown, index) in months" :key="index" class="month">
            <div class="d-flex align-items-center justify-content-between">
              <button
                v-if="index === 0"
                type="button"
                class="btn btn-link text-reset month-arrow"
                aria-label="Previous month"
                @click="showPreviousMonth"
              >
                <i class="fas fa-chevron-left" aria-hidden="true"></i>
              </button>
              <span v-else class="month-arrow"></span>
              <strong :id="`${id}-month-${index}`">{{ shown.caption }}</strong>
              <!-- aria-disabled, not disabled: the button keeps the focus it was pressed with. -->
              <button
                v-if="index === months.length - 1"
                type="button"
                class="btn btn-link text-reset month-arrow"
                aria-label="Next month"
                :aria-disabled="atCurrentMonth"
                @click="showNextMonth"
              >
                <i class="fas fa-chevron-right" aria-hidden="true"></i>
              </button>
              <span v-else class="month-arrow"></span>
            </div>
            <table class="calendar" role="grid" :aria-labelledby="`${id}-month-${index}`">
              <thead>
                <tr>
                  <th v-for="name in WEEKDAYS" :key="name" scope="col" :abbr="name">{{ name.slice(0, 2) }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(week, row) in shown.weeks" :key="row">
                  <td
                    v-for="(day, column) in week"
                    :key="column"
                    :class="{ 'in-range': inRange(day) }"
                    :aria-selected="day ? inRange(day) || isEndPoint(day) : undefined"
                  >
                    <button
                      v-if="day"
                      type="button"
                      class="day"
                      :class="{ 'end-point': isEndPoint(day) }"
                      :data-day="day"
                      :aria-label="dayName(day)"
                      :tabindex="day === tabStop ? 0 : -1"
                      :disabled="day > today"
                      @click="pick(day)"
                      @keydown="onDayKeydown($event, day)"
                    >
                      {{ Number(day.slice(8)) }}
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
        <div class="visually-hidden" aria-live="polite" data-months-status>{{ monthsShown }}</div>

        <p class="small text-body-secondary mt-3 mb-0" aria-live="polite" data-summary>{{ sentence }}</p>
      </div>
      <div class="card-footer bg-body-tertiary d-flex justify-content-end gap-2">
        <button type="button" class="btn btn-sm btn-outline-secondary" @click="emit('cancel')">Cancel</button>
        <button type="submit" class="btn btn-sm btn-primary">Apply</button>
      </div>
    </form>
  </div>
</template>

<style scoped>
.date-range-picker {
  position: absolute;
  top: 100%;
  right: 0;
  /* Above the cards, below the top bar and the sidebar. */
  z-index: 1020;
  width: 40rem;
  margin-top: 0.5rem;
  text-align: left;
  box-shadow: 0 0.75rem 2.125rem rgba(0, 0, 0, 0.28);
}

.date-range-picker :deep(.form-label) {
  font-weight: 700;
}

.month {
  width: 17.5rem;
}

.month-arrow {
  width: 2rem;
  padding-inline: 0;
}

.month-arrow[aria-disabled="true"] {
  opacity: 0.4;
  cursor: default;
}

.calendar {
  width: 100%;
  table-layout: fixed;
  border-collapse: separate;
  border-spacing: 0 2px;
  text-align: center;
  font-variant-numeric: tabular-nums;
}

.calendar th {
  height: 2.125rem;
  color: var(--bs-secondary-color);
  font-size: 0.75rem;
  font-weight: 400;
}

.calendar td {
  padding: 0;
}

.calendar td.in-range {
  background: var(--bs-info-bg-subtle);
}

.day {
  display: block;
  width: 100%;
  height: 2.125rem;
  padding: 0;
  border: 0;
  border-radius: 0.375rem;
  background: transparent;
  color: inherit;
  font-size: 0.875rem;
}

.day:hover:not(:disabled) {
  box-shadow: inset 0 0 0 1px var(--bs-secondary-color);
}

.day:focus-visible {
  position: relative;
  outline: 2px solid var(--bs-emphasis-color);
}

.day.end-point {
  background: var(--bs-primary);
  color: #fff;
  font-weight: 700;
}

/* The blue alone is too faint against the dark theme's tinted days. Thinner than the focus ring,
   inside the day and another colour, so the two stay apart. */
[data-bs-theme="dark"] .day.end-point {
  box-shadow: inset 0 0 0 1px var(--bs-primary-text-emphasis);
}

.day:disabled {
  opacity: 0.4;
}

@media (max-width: 767.98px) {
  .date-range-picker {
    left: 0;
    width: auto;
  }

  .month {
    width: 100%;
  }
}
</style>
