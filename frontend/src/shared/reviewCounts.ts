// The review numbers in base.html's sidebar and bell, which a decision changes without a reload.
export interface ReviewCounts {
  pending_count: number;
  on_hold_count: number;
}

function showBadge(badge: HTMLElement, count: number, colour: string): void {
  badge.classList.remove("text-bg-danger", "text-bg-warning", "text-bg-success", "d-none");
  badge.classList.add(colour);
  badge.textContent = String(count);
}

export function showReviewCounts({ pending_count, on_hold_count }: ReviewCounts): void {
  const [count, colour] = pending_count
    ? [pending_count, "text-bg-danger"]
    : [on_hold_count, "text-bg-warning"];
  // The sidebar shows a green 0; the bell hides, unless accepted invitations are waiting.
  const sidebar = document.querySelector<HTMLElement>('[data-review-badge="sidebar"]');
  if (sidebar) {
    showBadge(sidebar, count, count ? colour : "text-bg-success");
  }
  const bell = document.querySelector<HTMLElement>('[data-review-badge="bell"]');
  const invitations = Number(bell?.dataset.invitations ?? 0);
  if (bell) {
    showBadge(bell, count || invitations, count ? colour : "text-bg-success");
    bell.classList.toggle("d-none", !count && !invitations);
  }

  for (const [kind, kindCount] of [["pending", pending_count], ["on_hold", on_hold_count]] as const) {
    const item = document.querySelector<HTMLElement>(`[data-review-item="${kind}"]`);
    item?.classList.toggle("d-none", !kindCount);
    const number = item?.querySelector("[data-review-count]");
    if (number) {
      number.textContent = String(kindCount);
    }
  }
  document.querySelector("[data-review-none]")?.classList.toggle("d-none", Boolean(count || invitations));
}
