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
      <li><strong>Quota.</strong> The votes held by the candidates still in the count, divided by the number of seats plus one, cut to 9 decimal places, plus 0.000000001. It is recalculated at every step, so a ballot that has run out of ranked candidates stops counting towards it.</li>
      <li><strong>Being elected.</strong> A candidate is elected as soon as their votes reach the quota. The extra 0.000000001 means that reaching the quota is the same as exceeding the exact share.</li>
      <li><strong>Surplus and retention factors.</strong> Each elected candidate keeps a share (their retention factor) of every vote that reaches them, and the rest moves on to the voter's next choice. The retention factors are adjusted until the surplus, the votes elected candidates hold above the quota, is below 0.000001 of a vote or stops shrinking.</li>
      <li><strong>Elimination.</strong> When nobody new is elected and seats are still open, the candidate with the fewest votes is eliminated. Candidates within the remaining surplus of the lowest vote are tied with them.</li>
      <li><strong>Last seats.</strong> When the candidates left fit in the seats that can still be filled, they are all elected without further counting.</li>
      <li><strong>Exclusion groups.</strong> An election can limit how many candidates from a named group may be elected. Once a group reaches its limit, its other candidates leave the count and their votes move on. Each candidate is in at most one group. A candidate who is needed to fill the seats the limits allow is not eliminated, and a seat can stay empty because of the limits.</li>
      <li><strong>Ties.</strong> A tie is settled by a lot: each candidate gets a random identifier at the moment the election starts, recorded publicly before any vote is cast, and the tied candidate with the lowest identifier is eliminated. When exclusion groups make the order of election matter, candidates with exactly equal votes are elected highest identifier first. Every tie is listed in the audit log with the identifiers that decided it.</li>
      <li><strong>Arithmetic.</strong> Vote shares are whole numbers of billionths of a vote, rounded exactly as the rule says, so any correct program gets the same digits. Rarely, rounding in the ninth decimal place settles what exact arithmetic would call a tie; the audit log flags any decision closer than a millionth of a vote.</li>
      <li><strong>Safety net.</strong> A round of the count stops after 1,000 repetitions. This was never reached in testing; the audit log says so if it ever happens.</li>
      <li><strong>Fixed at the start.</strong> The seats, quorum, candidates, exclusion groups, the tie-break identifiers and the parameters above are recorded when the election starts and cannot be changed afterwards. The count uses the recorded values.</li>
    </ul>
    <p>
      These are the PR Foundation's
      <a href="https://prfound.org/resources/reference/reference-meek-rule/" target="_blank" rel="noopener noreferrer">Reference Meek Rule</a>,
      implemented exactly, with three additions it does not cover: exclusion groups, seats left empty because of them, and a limit on repetitions.
    </p>

    <h4>How to check an election</h4>
    <ol>
      <li><strong>Your own ballot.</strong> Enter your receipt code on the ballot verification page. It tells you whether a ballot with that code is recorded and, after the election closes, whether it was counted or replaced by a later one. It cannot show which ranking was stored. For that, run <code>verify-ballot-chain.py</code> with your own ranking and weight.</li>
      <li><strong>The ballots.</strong> After the election closes, every ballot is published without a name: its ranking, its weight and its place in a chain of hashes. Changing, removing or adding a ballot afterwards breaks the chain. In elections started with version 2 the chain covers each ranking and weight and starts from a hash of the election's configuration. In older elections it covers only the receipt codes.</li>
      <li><strong>The public log.</strong> The start, any extension, a daily checkpoint, the close and the result are each signed with Astra's key and recorded in Rekor, a public log run by the Sigstore project that AlmaLinux cannot edit. <code>verify-audit-log.py</code> checks the published audit log against Rekor. The audit log says so if an election was not recorded there.</li>
      <li><strong>The count.</strong> The audit log lists every step: quota, totals, retention factors, who was elected or eliminated, and how ties were settled. Run <code>verify-tally.py</code> (it recounts from the published files and checks every step), or recount independently with Droop's <code>meek-prf</code> using the <code>.blt</code> file the script writes; the <a :href="`${bootstrap.sourceUrl}${RUNBOOK_PATH}`" target="_blank" rel="noopener noreferrer">runbook</a> explains how.</li>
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
      <li>The quota is recalculated at every step and cut to 9 decimal places, instead of being fixed at the start.</li>
      <li>Votes are counted in exact 9-decimal arithmetic instead of 80-digit floating point.</li>
      <li>Ties are settled by a lot drawn at the start of the election instead of four rules.</li>
      <li>Exclusion group limits are applied every time a candidate is elected and when eliminating, and each candidate is in at most one group.</li>
      <li>Candidates who fit in the seats that can still be filled are elected at once and never eliminated.</li>
      <li>The count cannot stop for lack of convergence.</li>
      <li>The configuration is fixed and publicly recorded at the start, the ballot chain covers rankings and weights, and the public log records are linked to each other.</li>
    </ul>

    <h4>Further reading</h4>
    <p>
      The <a :href="`${bootstrap.sourceUrl}${RUNBOOK_PATH}`" target="_blank" rel="noopener noreferrer">Meek STV elections runbook</a>
      on GitHub is the specification an election's start record refers to. It quotes the rule and its sources. See also the PR Foundation's
      <a href="https://prfound.org/resources/reference/reference-meek-rule/" target="_blank" rel="noopener noreferrer">Reference Meek Rule</a>
      (<a href="http://web.archive.org/web/20261024090211/https://prfound.org/resources/reference/reference-meek-rule/" target="_blank" rel="noopener noreferrer">archived copy</a>),
      I. D. Hill, <a href="https://www.votingmatters.org.uk/ISSUE22/I22P2.pdf" target="_blank" rel="noopener noreferrer">Implementing STV by Meek's method</a> (2006),
      J. Lundell and I. D. Hill, <a href="https://www.votingmatters.org.uk/ISSUE24/I24P2.pdf" target="_blank" rel="noopener noreferrer">Notes on the Droop quota</a> (2007), and
      I. D. Hill, <a href="https://www.votingmatters.org.uk/ISSUE9/P1.HTM" target="_blank" rel="noopener noreferrer">STV with constraints</a> (1998).
    </p>
  </div>
</template>
