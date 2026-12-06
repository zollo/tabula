import { useState, type FormEvent } from "react";
import { api, ApiError } from "../../api/client";
import { formatDateTime } from "../../lib/format";
import type { ScrapflyAccount, SystemSettings } from "../../types";

interface Props {
  settings: SystemSettings;
  // Saves settings changes; resolves once saved.
  onSave: (body: Partial<SystemSettings>, message: string) => Promise<void>;
}

// Credits for one rendered page: keep in step with backend platforms/scrapfly.estimate_cost.
function estimate(unblocker: boolean, residential: boolean, maxCost: number): number {
  const fixed = (residential ? 25 : 1) + 5;
  return unblocker ? Math.max(fixed, maxCost) : fixed;
}

/** Admin card: Scrapfly credit budget, opt-in anti-bot options, and usage. */
export default function ScrapflyCollection({ settings, onSave }: Props) {
  const [budget, setBudget] = useState(settings.scrapfly_monthly_credit_budget);
  const [maxCost, setMaxCost] = useState(settings.scrapfly_max_request_cost);
  const [unblocker, setUnblocker] = useState(settings.scrapfly_unblocker);
  const [residential, setResidential] = useState(settings.scrapfly_residential);
  const [account, setAccount] = useState<ScrapflyAccount | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);

  const usage = settings.scrapfly_usage;
  const perPage = estimate(unblocker, residential, maxCost);
  const pagesLeft = Math.max(0, Math.floor((budget - usage.credits_used) / perPage));

  const save = (e: FormEvent) => {
    e.preventDefault();
    void onSave(
      {
        scrapfly_monthly_credit_budget: budget,
        scrapfly_max_request_cost: maxCost,
        scrapfly_unblocker: unblocker,
        scrapfly_residential: residential,
      },
      "Scrapfly settings saved.",
    );
  };

  const check = async () => {
    setError(null);
    setChecking(true);
    try {
      setAccount(await api.get<ScrapflyAccount>("/api/settings/scrapfly-account"));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't reach Scrapfly");
    } finally {
      setChecking(false);
    }
  };

  return (
    <form className="card" onSubmit={save}>
      <h2>Scrapfly</h2>
      <p className="muted small" style={{ marginTop: -6 }}>
        Scrapfly (scrapfly.io) loads X profiles in its own cloud browser, so no X login or API
        tier is needed. It only sees what a signed-out visitor sees: the profile's latest posts,
        not older history. Every page costs credits (the free plan has 1,000 a month), so Tabula
        stops at the monthly budget below and waits for the next month. Pick it as X's source
        above and save the API key under Platform connections.
      </p>
      {error && <div className="alert error">{error}</div>}

      <p className="small">
        <strong>{usage.credits_used}</strong> of {budget} credits used in {usage.period} over{" "}
        {usage.requests} requests, about {pagesLeft} more pages at {perPage} credits each.
        {usage.account_remaining !== null && (
          <> The account had {usage.account_remaining} credits left at {formatDateTime(usage.account_remaining_at)}.</>
        )}
      </p>

      <div className="grid two">
        <div className="field">
          <label htmlFor="sf-budget">Credits Tabula may spend per month</label>
          <input
            id="sf-budget"
            type="number"
            min={0}
            value={budget}
            onChange={(e) => setBudget(Number(e.target.value))}
          />
          <div className="help">0 stops Scrapfly requests. Counted per calendar month (UTC).</div>
        </div>
        <div className="field">
          <label htmlFor="sf-max">Most credits one page may cost</label>
          <input
            id="sf-max"
            type="number"
            min={6}
            value={maxCost}
            onChange={(e) => setMaxCost(Number(e.target.value))}
          />
          <div className="help">Applies with the Unblocker on. Each request reserves this much.</div>
        </div>
      </div>
      <div className="field">
        <label className="check">
          <input
            type="checkbox"
            checked={residential}
            onChange={(e) => setResidential(e.target.checked)}
          />
          Use residential proxies (25 credits a page instead of 1, plus 5 for rendering)
        </label>
        <label className="check">
          <input
            type="checkbox"
            checked={unblocker}
            onChange={(e) => setUnblocker(e.target.checked)}
          />
          Use Scrapfly's Unblocker, which works around bot checks for Tabula (may cost more)
        </label>
        <div className="help">
          Both are off by default: X tends to block datacenter IPs, but these route around the
          site's protections, which Tabula itself never does.
        </div>
      </div>

      <div className="row">
        <button className="btn">Save Scrapfly settings</button>
        <button type="button" className="btn ghost" onClick={() => void check()} disabled={checking}>
          {checking ? "Checking…" : "Check account (free)"}
        </button>
      </div>
      {account && (
        <p className="small" style={{ marginBottom: 0 }}>
          {account.plan ?? "Unknown"} plan: {account.used ?? "?"} of {account.limit ?? "?"} credits
          used, {account.remaining ?? "?"} left
          {account.period_end ? ` until ${account.period_end}` : ""}
          {account.concurrency_limit ? `, ${account.concurrency_limit} requests at once` : ""}.
        </p>
      )}
    </form>
  );
}
