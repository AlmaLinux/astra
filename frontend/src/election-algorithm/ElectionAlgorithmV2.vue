<script setup lang="ts">
import { electionAlgorithmUrl } from "../shared/urlTemplates";
import { RUNBOOK_PATH, type ElectionAlgorithmBootstrap } from "./types";

defineProps<{
  bootstrap: ElectionAlgorithmBootstrap;
}>();
</script>

<template>
  <div data-election-algorithm-version-content="2.0">
    <h4>In short</h4>
    <ul>
      <li>You rank candidates in the order you prefer.</li>
      <li>A candidate is elected once their votes pass a threshold called the quota.</li>
      <li>An elected candidate keeps only the share of each vote they need; the rest of each vote moves on to that voter's next choice.</li>
      <li>If nobody new is elected, the candidate with the fewest votes is eliminated and their votes move on.</li>
      <li>This repeats until every seat is filled or no candidates are left.</li>
    </ul>

    <h4>The rules</h4>
    <ul>
      <li><strong>Quota.</strong> The votes currently held by the candidates still in the count, divided by the number of seats plus one. It is recalculated at every step, so a ballot that has run out of ranked candidates stops counting towards it.</li>
      <li><strong>Being elected.</strong> A candidate is elected when their total is higher than the quota. A candidate exactly on the quota is not yet elected.</li>
      <li><strong>Surplus.</strong> An elected candidate keeps the fraction of each incoming vote that leaves them on the quota. The rest continues to the voter's next choice.</li>
      <li><strong>Elimination.</strong> When the transfers have settled and seats are still open, the candidate with the lowest total is eliminated.</li>
      <li><strong>Last seats.</strong> When the candidates left are no more than the seats left, they are elected without further counting.</li>
      <li><strong>Exclusion groups.</strong> An election can limit how many candidates from a named group may be elected. Once a group reaches its limit, its other candidates leave the count and their votes move on. The limit always applies, so a seat can stay empty because of it. A candidate is not eliminated while the open seats could not be filled within these limits without them and someone else can be eliminated instead.</li>
      <li><strong>Ties.</strong> Two totals within a millionth of a vote (0.000001) of each other are tied. A tie is settled by, in order: the totals at the previous step; the votes currently reaching each candidate, before any are passed on; first-preference votes; and finally a random identifier given to each candidate when they are added to the election. For the order of election the higher value wins; for elimination the candidate with the lower value goes. The identifiers are published when the election starts, before any vote is cast, and every tie-break is listed in the audit log with the values that decided it.</li>
      <li><strong>Arithmetic.</strong> Vote shares are calculated in decimal arithmetic with 80 significant digits. Rounding in the last of those digits is the reason totals within a millionth of a vote are treated as tied instead of being compared digit by digit.</li>
      <li><strong>When a step ends.</strong> The transfer calculation repeats until the votes still to be moved add up to less than a billionth of a vote. As a safety net it stops after 1,000 repetitions; the audit log says so if that ever happens.</li>
      <li><strong>Fixed at the start.</strong> The seats, quorum, candidates, exclusion groups and the parameters above are recorded when the election starts and cannot be changed afterwards. The count uses the recorded values.</li>
    </ul>
    <p>This is a Meek-family method but not the PRF reference implementation, which is why it carries its own name and version.</p>

    <h4>How to check an election</h4>
    <ol>
      <li><strong>Your own ballot.</strong> Enter your receipt code on the ballot verification page. It tells you whether a ballot with that code is recorded and, after the election closes, whether it was counted or replaced by a later one. It cannot show which ranking was stored. For that, run <code>verify-ballot-chain.py</code> with your own ranking and weight.</li>
      <li><strong>The ballots.</strong> After the election closes, every ballot is published without a name: its ranking, its weight and its place in a chain of hashes. Changing, removing or adding a ballot afterwards breaks the chain. In elections started with version 2 the chain covers each ranking and weight and starts from a hash of the election's configuration. In older elections it covers only the receipt codes.</li>
      <li><strong>The public log.</strong> The start, any extension, a daily checkpoint, the close and the result are each signed with Astra's key and recorded in Rekor, a public log run by the Sigstore project that AlmaLinux cannot edit. <code>verify-audit-log.py</code> checks the published audit log against Rekor. The audit log says so if an election was not recorded there.</li>
      <li><strong>The count.</strong> The audit log lists every step: quota, totals, who was elected or eliminated, and how ties were settled. The scripts do not repeat the count. To recount, run <code>tally_meek</code> from <code>elections_meek.py</code> (plain Python, no dependencies) on the counted ballots with the published configuration and compare the winners; the <a :href="`${bootstrap.sourceUrl}${RUNBOOK_PATH}`" target="_blank" rel="noopener noreferrer">runbook</a> lists the exact inputs.</li>
    </ol>

    <h4>What this does not give you</h4>
    <ul>
      <li><strong>No protection against being pressured.</strong> Your receipt details, together with your ranking, prove how you voted to anyone you give them to. You can vote again while the election is open; only your last ballot counts.</li>
      <li><strong>Weights are public.</strong> Ballots are published without names but with their weight. A ballot with an uncommon weight, such as a sponsor's, may be traceable to that sponsor's representative.</li>
      <li><strong>Secrecy while voting is open depends on the operators.</strong> Until the election closes, the database links each ballot to a voter. At close the username is removed. The credential code stays on the ballot, so anyone holding a copy of your credential email can still find your ballot.</li>
      <li><strong>The checks detect changes, they do not prevent them.</strong> People who run the servers could change data before it is published or recorded in Rekor, and anyone able to write to Astra's database could get a false record signed. The runbook explains how to search Rekor for that.</li>
    </ul>

    <h4>What changed from version 1.0</h4>
    <p>Version 2.0 replaced <a :href="electionAlgorithmUrl('1.0')">version 1.0</a>. The differences:</p>
    <ul>
      <li>The quota is recalculated at every step instead of being fixed at the start.</li>
      <li>A candidate must exceed the quota; reaching it exactly is no longer enough.</li>
      <li>Totals within a millionth of a vote are tied; before, only exactly equal totals were.</li>
      <li>Exclusion group limits are applied every time a candidate is elected and are taken into account when eliminating.</li>
      <li>Candidates no more numerous than the open seats are elected at once and never eliminated.</li>
      <li>A step that does not settle no longer stops the count.</li>
      <li>The configuration is fixed and publicly recorded at the start, the ballot chain covers rankings and weights, and the public log records are linked to each other.</li>
    </ul>

    <h4>Further reading</h4>
    <p>
      The <a :href="`${bootstrap.sourceUrl}${RUNBOOK_PATH}`" target="_blank" rel="noopener noreferrer">Meek STV elections runbook</a>
      on GitHub is the specification an election's start record refers to.
    </p>
  </div>
</template>
