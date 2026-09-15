/** What concurrency actually means in business terms.
 *
 * The hard part is not the tiers, it is that for LLM workloads concurrency and
 * request rate are not interchangeable. A chat request takes seconds, so
 *
 *     req/s  ≈  concurrency / mean latency (s)
 *
 * Eight concurrent streams against a 5-second model is 1.6 req/s, not 8. So
 * concurrency is the honest dial — it is "how many people are waiting at once"
 * — and req/s is the outcome. The guide shows both, and recomputes the rate
 * from the latency actually being measured rather than a guessed one.
 */

const TIERS = [
  {
    name: "Home lab",
    concurrency: "1",
    daily: "a few hundred requests/day",
    looks: "you, a side project, an assistant bot for one person",
  },
  {
    name: "Coffee shop",
    concurrency: "2–4",
    daily: "~10k requests/day",
    looks: "a small site, or an internal tool one team leans on",
  },
  {
    name: "Mid-size SaaS",
    concurrency: "8–16",
    daily: "~100k–1M requests/day",
    looks: "a few thousand daily actives with an AI feature in the product",
  },
  {
    name: "Large SaaS",
    concurrency: "32–64",
    daily: "~5M+ requests/day",
    looks: "a product people have heard of. Shared capacity stops being viable here",
  },
  {
    name: "Hyperscale",
    concurrency: "1000s",
    daily: "billions/day",
    looks: "beyond this console — one browser cannot generate it; you need a distributed load generator and reserved capacity",
    outOfRange: true,
  },
];

export function ScaleGuide({ latencyMs, concurrency }: { latencyMs: number | null; concurrency: number }) {
  // Little's law, in the only form that matters here.
  const rateFor = (streams: number) =>
    latencyMs && latencyMs > 0 ? (streams / (latencyMs / 1000)) : null;

  const current = rateFor(concurrency);

  return (
    <div className="banner guide">
      <h3>How much traffic is this?</h3>
      <p style={{ margin: "4px 0 10px" }}>
        Concurrency is <em>how many people are waiting at once</em> — that is the dial
        that matches a real user base. Request rate is the <em>result</em>, because an
        LLM call takes seconds:{" "}
        <code>req/s ≈ concurrency ÷ latency</code>.
        {current != null && (
          <>
            {" "}At the latency measured here, your {concurrency} streams work out to about{" "}
            <b>{current.toFixed(1)} req/s</b>.
          </>
        )}
      </p>
      <div className="scroll-x">
        <table>
          <thead>
            <tr>
              <th>tier</th><th>concurrency</th><th>implied req/s</th><th>roughly</th><th>what it looks like</th>
            </tr>
          </thead>
          <tbody>
            {TIERS.map((t) => {
              // "8–16" implies a rate range, not a single number; showing only
              // the low end understates the top of the tier by half.
              const bounds = t.concurrency.match(/\d+/g)?.map(Number) ?? [];
              const rates = t.outOfRange ? [] : bounds.map(rateFor).filter((r): r is number => r != null);
              const label =
                rates.length === 0 ? "—"
                : rates.length === 1 ? `~${rates[0].toFixed(1)}`
                : `~${rates[0].toFixed(1)}–${rates[rates.length - 1].toFixed(1)}`;
              return (
                <tr key={t.name} style={t.outOfRange ? { opacity: 0.6 } : undefined}>
                  <td><b>{t.name}</b></td>
                  <td>{t.concurrency}</td>
                  <td>{label}</td>
                  <td>{t.daily}</td>
                  <td style={{ textAlign: "left", whiteSpace: "normal" }}>{t.looks}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="sub" style={{ marginTop: 8 }}>
        {latencyMs
          ? "Implied rates use the p50 latency from the current run, so they move as the endpoint does."
          : "Run once and these rates will be recomputed from your own measured latency."}
        {" "}Tiers are orders of magnitude for orientation, not benchmarks — size by your own
        peak concurrent users, not your daily total.
      </p>
    </div>
  );
}
