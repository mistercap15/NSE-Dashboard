# Seasonal stock futures with purchased-put protection

18 October 2026. Research design only; no application settings, bots or orders changed. Supersedes the earlier proposal. Confirmed capital ₹20,00,000; purchased puts permitted; no call selling, no short puts. Total current futures notional, actual positions, holding dates and acceptable account drawdown remain unknown.

## Dashboard inspection and correction

The user selects four or five stocks from historical calendar-month seasonality rankings, then trades their futures. Preserve that selection baseline rather than replacing it with an unrelated trend strategy.

- `app/rankings/page.js:33`: requests the selected month's top 50 from `/api/rankings`; lines 61–67 apply a user-selected history-length filter.
- `app/api/rankings/route.js:60`: obtains the long ranking from external `get_monthly_ranking`; it enriches results with significance, trend and market information without re-sorting long picks locally. The upstream long-ranking calculation has not been source-verified here. UI score descriptions are not proof of the upstream implementation.
- `app/api/strategies/route.js`: a separate calendar-strategy view requires at least 10 per-month years and 75% positive-month frequency for strong longs, and returns up to three strong longs. Its fixed month narratives and results-drift claims are hard-coded text, not empirical validation. These filters must not be attributed automatically to the user's Rankings selections.
- `app/lib/conviction.js`: separate Playbook combines seasonal edge 45%, structure 30%, timing 25%, plus a confluence multiplier. It requires five years, reward/risk 1.2 and conviction 45. High conviction requests two lots; otherwise one, subject to risk and margin limits.
- `app/lib/levels.js`: seasonal target uses the historical monthly median, capped at 30%; stops sit 3% below a selected support, with seasonal holding-period distance checks and seasonal/fixed fallback. A historical worst monthly return is not a worst within-month loss bound.
- `app/lib/conviction.js`, RISK and allocateCapital: actual lot sizing uses `(entry-stop)*lotSize`, per-trade and aggregate budgets, plus a user-provided average margin cost. Defaults are 5% and 15%. At ₹20 lakh these represent ₹1 lakh per trade and ₹3 lakh combined planned stop risk. This is a recommendation calculation, not proof that account orders enforce these limits. Saved browser settings can override defaults and were not inspected.

Correction to the first assessment: `portfolio.js` only reports a risk scalar, but the Playbook DOES use risk limits to size suggested lots. Neither inspected path prices protective puts, includes their debit in sizing, or verifies a protected account floor. The Playbook uses spot-derived price levels and snapshot lot sizes; a hedge implementation must resolve executable futures prices and current contract quantities rather than silently treating spot as futures.

Existing expiry issue: playbook route calls lastThursday for holding end. Use actual listed contract expiry and broker deadline instead in any new design. No production repair is included in this planning task.

## Proposed strategy: preserve picks, admit only affordable protected packages

1. Snapshot the month's ranked candidates and selected four/five names before entry, with all history cut off at that time. Keep existing discretionary choices separately tagged. Do not claim a deterministic top-five rule until the exact ranking/filter and selection policy is recorded. Four/five is a maximum, not a quota.
2. For each selected stock future, quote a put on the SAME stock, same expiry, and matched underlying share quantity. For cash positions, size to actual shares; unmatched quantities remain explicitly exposed. Verify derivative availability and liquidity for each name, including the discretionary examples; no assumption that every name has a suitable option.
3. Compare available near-ATM and moderately OTM strikes. Select the lowest executable premium among packages that pass the rupee loss cap, adequate bid/ask depth, holding-period coverage, expected-margin cash stress and a positive net target payoff. Do not choose a cheap remote strike simply to claim the trade is insured. Use ask for purchase and conservative exit bid, never LTP alone.
4. Keep the strategy's existing structural invalidation and seasonal exit for the baseline. The put protects overnight/deep losses; it does not justify holding indefinitely or averaging down. Exit the remaining put with the underlying unless a separately specified portfolio hedge is intended. No naked short options at any point.
5. Reserve premium and cash for futures MTM BEFORE admitting the trade. A put can be valuable without funding today's futures cash debit. Use actual broker package margin and delivery rules; averageLotCost is insufficient.

At matched expiry, for q shares, actual futures entry F, put strike K and premium P:

`terminal P&L = q * (ST - F + max(K-ST,0) - P) - charges`

`terminal loss bound = max(0, q*(F-K+P) + charges)`

The formula assumes identical underlying/expiry/quantity and maintained positions. It is not a broker-liquidation guarantee or an executable pre-expiry floor. Costs must include closing/settlement allowances. Buying protection now cannot erase prior losses. For existing holdings measure prospective downside from current marked equity separately from lifetime trade P&L.

## ₹20 lakh risk translation — provisional, not user-approved limits

Retain the earlier conservative research proposal of 0.5% per idea = ₹10,000; combined remaining protected downside 3% = ₹60,000. The acceptable drawdown is still unanswered. These caps may reject many futures lots, even with puts; do not quietly increase them to manufacture four/five trades. Include discretionary holdings in the same ₹60,000 total. The earlier provisional gross/name/sector exposure ceilings remain research constraints pending actual contract feasibility, not settings to deploy.

Illustration, NOT a live quote: one lot has ₹10 lakh notional. A put 3% below futures entry costing 1.5% of notional gives ₹45,000 terminal downside before charges—2.25% of the ₹20 lakh account. Four such positions expose ₹1.8 lakh (9%) despite all having puts. Even an ATM put costing 2% would cost ₹20,000 per such lot, already above the proposed ₹10,000 risk limit. If the minimum viable package fails, use smaller cash exposure or skip; protection cannot make arbitrary leverage safe at negligible cost.

Budget premium as an explicit recurring cost. ₹30,000 spent each month is ₹3.6 lakh of annual gross premium outlay, 18% of ₹20 lakh, before any hedge recoveries and without compounding. It is not necessarily net loss, but shows why continuous insurance must be tested after costs. A positive historical median or high win frequency alone does not establish positive insured expectancy.

## Protecting accumulated gains

Maintain combined cash-flow-adjusted high-water equity including open futures and option marks. Review protection and available MTM cash daily. Model 3% (₹60,000 at starting equity) and 5% (₹1 lakh) drawdown intervention levels only as provisional variants; these are not maximum-loss guarantees and thresholds scale with the chosen equity convention.

Test one separate gain-protection variant: after a completed daily close, if prospective total remaining downside exceeds the aggregate budget, either reduce underlying quantity or roll puts upward to restore it. Reprice the complete package including old-put bid and new-put ask; do not silently reset the original entry loss ledger. Preserve protection through staged execution. If neither action is feasible, stop new exposure and flag the breach; do not report a false floor. Baseline and this variant must remain separate in results.

NIFTY puts may be a cheaper supplementary market hedge, but cannot establish a floor for concentrated stock-specific losses. They are not a substitute for the promised stock-level protection.

## Validate the overlay, not a different selection strategy

Compare identical as-of selected stocks, quantities and entry/exit dates: unhedged baseline versus matched purchased puts. Separately compare a smaller-position baseline to identify how much improvement comes merely from less exposure. Keep market-regime filters out of the initial comparison; test one separately only after fixing its rules. No recent-correction tuning disguised as out-of-sample evidence.

Need actual timestamped stock choices/trades, futures contracts and premium bid/ask history, fees, historical lots, margins and corporate actions. NIFTY candles cannot establish these stock-hedge returns. Report net return, drawdown, worst month, upside retained, premium paid/recovered, residual exposure, and cash-funding breaches. Stress stock-specific falls, market crashes, option illiquidity, gaps and a sharp rebound after an exit.

Dashboard proposal: preserve Rankings and add a protection sheet showing actual future and put expiry/quantity, executable premium, protected versus unprotected shares, rupee terminal downside, percentage of ₹20 lakh, premium drag, and margin/MTM cash reserve. Display “no affordable protection” rather than increasing risk limits automatically. No UI implementation or deployment is authorized by this document alone.

## Sources checked

https://www.optionseducation.org/videolibrary/protective-put-example-breakeven-and-maximum-loss
https://prd-web.optionseducation.org/strategies/all-strategies/protective-put-married-put
https://upstox.com/announcements/physical-settlement/

Stock F&O delivery obligations and broker closeout deadlines must be checked for the actual contract; bought puts do not eliminate delivery-related operational requirements. These sources establish mechanics, not the profitability of this proposed overlay.
