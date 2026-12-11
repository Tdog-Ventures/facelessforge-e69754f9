// Length-based render pricing. Matches backend render_credit_cost
// (backend/app/render.py). <=90s = 6 credits, <=180s = 7, then 23 credits
// per started 30 min (181s-30min = 23, 31-60min = 46). App max
// target_duration is 3600s, so the top charge is 46 credits.
// Unknown/missing duration charges the middle band (7).
export function renderCreditCost(durationSeconds) {
  const seconds = Number(durationSeconds);
  if (!seconds || seconds <= 0) return 7;
  if (seconds <= 90) return 6;
  if (seconds <= 180) return 7;
  return 23 * Math.ceil(seconds / 1800);
}
