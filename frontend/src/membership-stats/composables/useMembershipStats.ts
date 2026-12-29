import { ref, type Ref } from "vue";

import { useLatestRequest } from "../../shared/composables/useLatestRequest";
import { getJson, HttpError } from "../../shared/http";

import type {
  MembershipStatsBootstrap,
  SummaryData,
  CompositionChartsData,
  CompositionChartsApiData,
  TrendsChartsData,
  TrendsChartsApiData,
  TrendsChartPeriodBuckets,
  RetentionChartsData,
  RetentionChartsApiData,
  ActiveMembershipsChartsData,
  ActiveMembershipsChartsApiData,
  DaysPreset,
  PeriodBucket,
} from "../types";
import {
  activeMembershipsChartsFromApi,
  compositionChartsFromApi,
  retentionChartsFromApi,
  trendsChartsFromApi,
} from "../types";

export interface MembershipStatsState {
  summary: Ref<SummaryData | null>;
  compositionCharts: Ref<CompositionChartsData | null>;
  trendsCharts: Ref<TrendsChartsData | null>;
  retentionCharts: Ref<RetentionChartsData | null>;
  activeMembershipsCharts: Ref<ActiveMembershipsChartsData | null>;
  currentDays: Ref<DaysPreset>;
  isLoading: Ref<boolean>;
  error: Ref<string>;
  load: (days: DaysPreset) => Promise<void>;
}

export function useMembershipStats(bootstrap: MembershipStatsBootstrap): MembershipStatsState {
  const summary = ref<SummaryData | null>(null);
  const compositionCharts = ref<CompositionChartsData | null>(null);
  const trendsCharts = ref<TrendsChartsData | null>(null);
  const retentionCharts = ref<RetentionChartsData | null>(null);
  const activeMembershipsCharts = ref<ActiveMembershipsChartsData | null>(null);
  const currentDays = ref<DaysPreset>(bootstrap.currentDays);
  const { isLoading, error, run } = useLatestRequest();

  async function load(days: DaysPreset): Promise<void> {
    currentDays.value = days;
    const daysQuery = `?days=${days}`;

    const loaded = await run(
      () => Promise.all([
        getJson<{ summary: SummaryData }>(`${bootstrap.apiSummaryUrl}${daysQuery}`),
        getJson<{ charts: CompositionChartsApiData }>(bootstrap.apiCompositionUrl),
        getJson<{ charts: TrendsChartsApiData; period_bucket: PeriodBucket; chart_period_buckets: TrendsChartPeriodBuckets }>(
          `${bootstrap.apiTrendsUrl}${daysQuery}`,
        ),
        getJson<{ charts: RetentionChartsApiData; period_bucket: PeriodBucket }>(bootstrap.apiRetentionUrl),
        getJson<{ charts: ActiveMembershipsChartsApiData; period_bucket: PeriodBucket }>(`${bootstrap.apiActiveMembershipsUrl}${daysQuery}`),
      ]),
      ([summaryData, compositionData, trendsData, retentionData, activeMembershipsData]) => {
        summary.value = summaryData.summary;
        compositionCharts.value = compositionChartsFromApi(compositionData.charts);
        trendsCharts.value = trendsChartsFromApi(trendsData.charts, trendsData.period_bucket, trendsData.chart_period_buckets);
        retentionCharts.value = retentionChartsFromApi(retentionData.charts, retentionData.period_bucket);
        activeMembershipsCharts.value = activeMembershipsChartsFromApi(activeMembershipsData.charts, activeMembershipsData.period_bucket);
      },
      (caught) => (caught instanceof HttpError ? "Failed to load statistics. Please try again." : "Network error loading statistics."),
    );
    if (!loaded) {
      // What is left belongs to the range chosen before, not to the one now highlighted.
      summary.value = null;
      compositionCharts.value = null;
      trendsCharts.value = null;
      retentionCharts.value = null;
      activeMembershipsCharts.value = null;
    }
  }

  return {
    summary,
    compositionCharts,
    trendsCharts,
    retentionCharts,
    activeMembershipsCharts,
    currentDays,
    isLoading,
    error,
    load,
  };
}
