<script setup lang="ts">
import { electionAlgorithmUrl } from "../shared/urlTemplates";
import { RUNBOOK_PATH, type ElectionAlgorithmBootstrap } from "./types";

defineProps<{
  bootstrap: ElectionAlgorithmBootstrap;
}>();

// The code that counted the elections of this version; the current code no longer implements it.
const VERSION_1_CODE_URL = "https://github.com/AlmaLinux/astra/blob/63435b9c/astra_app/core/elections_meek.py";
</script>

<template>
  <div data-election-algorithm-version-content="1.0">
    <h4>In short</h4>
    <ul>
      <li>Voters ranked candidates in the order they preferred.</li>
      <li>A candidate was elected once their votes reached a threshold called the quota.</li>
      <li>An elected candidate kept only the share of each vote they needed; the rest of each vote moved on to that voter's next choice.</li>
      <li>If nobody new was elected, the candidate with the fewest votes was eliminated and their votes moved on.</li>
      <li>This repeated until every seat was filled or no candidates were left.</li>
    </ul>

    <h4>The rules</h4>
    <ul>
      <li><strong>Quota.</strong> Fixed before counting began: the total weight of all counted ballots, divided by the number of seats plus one, rounded down to a whole number, plus one. It stayed the same for the whole count, including after ballots had run out of ranked candidates.</li>
      <li><strong>Being elected.</strong> A candidate was elected when their total reached the quota. If more candidates reached it in the same step than there were seats left, those with the highest totals were elected.</li>
      <li><strong>Surplus.</strong> An elected candidate kept the fraction of each incoming vote that left them on the quota. The rest continued to the voter's next choice.</li>
      <li><strong>Elimination.</strong> When the transfers had settled and seats were still open, the candidate with the lowest total was eliminated.</li>
      <li><strong>Last seats.</strong> When the candidates left were exactly as many as the seats left, they were all elected without further counting. When fewer candidates than seats were left, the count carried on, and a candidate who never reached the quota was eliminated, leaving that seat empty.</li>
      <li><strong>Exclusion groups.</strong> An election could limit how many candidates from a named group may be elected. When a candidate was elected by reaching the quota and that filled the group's limit, the group's other candidates left the count and their votes moved on. The limit was not checked in the "last seats" step, and elimination took no account of it, so in those situations a limit could be exceeded. Version 2.0 closed this gap.</li>
      <li><strong>Ties.</strong> Two totals were tied only when they were exactly equal. A tie was settled by, in order: the totals at the previous step; the votes currently reaching each candidate, before any were passed on; first-preference votes; and finally a random identifier given to each candidate when they were added to the election. For the order of election the higher value won; for elimination the candidate with the lower value went. When one of the first three rules singled out one candidate from a larger tied group, the others followed in the order of their internal candidate numbers. The identifiers were published when the election started, and every tie-break is listed in the audit log with the values that decided it.</li>
      <li><strong>Arithmetic.</strong> Vote shares were calculated in decimal arithmetic with 80 significant digits. There was no tolerance for rounding: two totals that were equal in exact arithmetic but differed in their last digits were not treated as tied. The order in which ballots were added up was not fixed, so a recount can differ from the published figures in those last digits.</li>
      <li><strong>When a step ended.</strong> The transfer calculation repeated until no elected candidate's share changed by more than 0.0000000000000000000000000001 (1e-28). If that had not happened after 200 repetitions, the count stopped with an error and produced no result.</li>
      <li><strong>What was fixed at the start.</strong> The candidates and their tie-break identifiers were published in the election's start record. The number of seats, the quorum and the exclusion groups were not part of that record: the count read them from the election's settings when it ran.</li>
    </ul>

    <h4>How to check an election counted with version 1.0</h4>
    <ol>
      <li><strong>Your own ballot.</strong> Enter your receipt code on the ballot verification page. It tells you whether a ballot with that code is recorded and whether it was counted or replaced by a later one. It cannot show which ranking was stored.</li>
      <li><strong>The ballots.</strong> Every ballot is published without a name: its ranking, its weight, its receipt code and its place in a chain of hashes. The chain links the receipt codes only, starting from a value derived from the election's number. Removing, adding or reordering ballots breaks it. Changing a stored ranking or weight does not, so each voter has to check their own row: <code>verify-ballot-chain.py</code> compares it with the ranking and weight you enter. The ballots files of the elections counted with version 1.0 were first published in an older format, which the current script cannot read. They were rebuilt once from the same ballots, with the election number and chain details added, so that the current script can check them.</li>
      <li><strong>The public log.</strong> The start, any extension and the close were each signed with Astra's key and recorded in Rekor, a public log run by the Sigstore project that AlmaLinux cannot edit. Unlike version 2.0 there were no daily checkpoints, the records are not linked to each other, and they do not name the election they belong to. The moment the turnout requirement was met was also recorded in Rekor; it is not part of the published audit log.</li>
      <li><strong>The count.</strong> The audit log lists every step. The <a :href="VERSION_1_CODE_URL" target="_blank" rel="noopener noreferrer">version 1.0 code</a> is published, and so are its inputs: the ballots, the candidates with their tie-break identifiers (in the start record), and the seats and exclusion groups (in the audit file). Whether a recount with that code reproduces a published result has not been checked end to end, so this page does not promise it.</li>
    </ol>

    <h4>What this does not give you</h4>
    <ul>
      <li>The four limits listed on the <a :href="electionAlgorithmUrl('2.0')">version 2.0 page</a> apply here too: pressure, public weights, secrecy while voting is open, and detection rather than prevention.</li>
      <li><strong>Rankings are only protected by their own voter's check.</strong> Nothing in the published chain would show a changed ranking to anyone but the voter who cast it.</li>
      <li><strong>The configuration was not recorded at the start.</strong> Nothing public fixes the number of seats or the exclusion groups an election was started with.</li>
      <li><strong>Database access can still link voters to ballots.</strong> For elections started before version 2.0, voting credentials were created in the alphabetical order of the voter list, so someone with access to the database can work out which ballot belongs to which voter, even after the election closed.</li>
    </ul>

    <h4>Further reading</h4>
    <p>
      The <a :href="`${bootstrap.sourceUrl}${RUNBOOK_PATH}`" target="_blank" rel="noopener noreferrer">Meek STV elections runbook</a>
      on GitHub describes the versions side by side.
    </p>
  </div>
</template>
