<script setup lang="ts">
// Figures as a table: the first column names the row, the others are numbers. On a phone each row
// is a block with the column's name beside each figure.
import "../../shared/stackedTable.css";

defineProps<{ columns: string[]; rows: string[][]; total?: string[] | null }>();
</script>

<template>
  <div class="table-stacked-room">
    <table class="table table-stacked stats-table mb-0">
      <thead>
        <tr>
          <th v-for="(column, index) in columns" :key="column" scope="col" :class="{ 'text-end': index }">{{ column }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in total ? [...rows, total] : rows" :key="row[0]" :class="{ 'fw-bold': row === total }">
          <th scope="row" class="stack-title fw-normal" :class="{ 'fw-bold': row === total }">{{ row[0] }}</th>
          <td v-for="(value, index) in row.slice(1)" :key="columns[index + 1]" class="text-end" :data-stack-label="columns[index + 1]">
            {{ value }}
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.stats-table {
  font-variant-numeric: tabular-nums;
}

/* Stacked, a figure sits at the far end of its column's name. */
@container stacked (max-width: 47.98em) {
  .table-stacked.stats-table > tbody > tr > td {
    display: flex;
    justify-content: space-between;
    gap: 1rem;
  }
}
</style>
