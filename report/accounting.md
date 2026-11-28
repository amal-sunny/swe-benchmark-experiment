# Accounting and interpretation

Read this before comparing `results/policies.csv` or the three Pareto plots. USD values below are recorded response-price subtotals unless explicitly labeled normalized or hypothetical; **none is an invoice**. Query totals count logical model queries, not necessarily physical dispatch attempts/retries.

## 1. Recorded historical evidence

| Scope | Known response price, USD | Meaning |
| --- | ---: | --- |
| Full selected historical baseline | 1.68695807 | Includes failed scikit-learn work; not just the nine successful submissions |
| All nine primary fresh high reviews | 0.40320705 | Historical review execution before normalized eligibility filtering |
| Primary repair, 9 Django + 19 Xarray queries | 0.06665355 | New repair responses only; retained A context is not a second generation run |
| Full primary policy known subtotal | **2.15681867** | Baseline once + all nine reviews + primary repair |
| Independent high-generation baseline | **1.20039221** | 396 queries; nine of ten officially resolved |

The failed scikit-learn trajectory records **438 priced responses across 439 calls**. Two initial failed trajectories have no cost available. Do not replace any missing cost with zero, convert a known subtotal into complete spend, or subtract failed/unselected work from the historical record. The primary policy subtotal is not the entire project's metered spend. The [scoped historical ledger](operations.md) additionally includes both review controls and repeat repair: **$3.94140068** in known bill-equivalent prices across **1,904 unique response IDs**, with 724 embedded-prefix occurrences excluded from repeat charging. Its 18 selected run directories and three grading campaigns define the measured-export boundary; unrelated campaigns and activity outside the export are not inventoried. See `results/experiment_spend.csv` and `results/operational_audit.json` for run-level inclusion, unknowns and source hashes.

The independent high baseline is the `a-high100` through `e-high100` export, graded in `grade-baseline-high-20261126-214154`. It is not a reconstruction of capped original A and must not be conflated with it.

## 2. Normalized valid-algorithm comparison

This analytical view applies a retrospective 100-logical-query A prefix cap and excludes identified infrastructure-only attempts from the valid-algorithm policy. Those attempts remain historical spending. Exclusion is not a fraud allegation, invoice adjustment, or assertion that infrastructure was free.

- A: **$0.88503415 / 556 queries / 5 of 10**. SymPy-18621 and failed scikit-learn-13142 are DNF within the cap. A submission after query 100 receives no credit; intermediate prefix successes are not invented.
- Eight A patches are eligible for normalized review. The historical nine-review run also reviewed SymPy-18621, which is not eligible under this A cap.
- Eligible default/minimal fresh review: **$0.18311939 / 143 queries**, no candidates; total **$1.06815354 / 699 queries / 5 of 10**. The provider default was requested by omission of an explicit reasoning override; do not label it an explicitly configured minimal/off setting.
- Eligible history review: **$0.20800649 / 73 queries**; A + review subtotal **$1.09304064 / 629 queries**. The Django review submits a candidate, but repair B and the final full-history policy outcome are unobserved (**—**, null in analysis). This repair arm is incomplete, not a measured 5/10 or synthetic 6/10. A structural-gate `keep_A` is pre-repair, not the final policy. The reviewer sees reviewer instructions plus A history, not a resumed solver prompt.
- Eligible fresh high review: **$0.33811094 / 155 queries**; two routed candidates. Review alone retains A: **$1.22314509 / 711 queries / 5 of 10**.
- Primary repair adds **$0.06665355 / 28 queries**: **$1.28979864 / 739 queries / 6 of 10**, before any extra cache assumption.

These are not all prospectively executed end-to-end policies. In particular, the capped original A result is a retrospective prefix calculation, not a claim that an instructed 100-call solver would produce the same behavior. Original elapsed time cannot be relabeled as capped runtime.

## 3. Correct hypothetical repair-cache model

This sensitivity analysis leaves A and review prices unchanged. It models only **additional** eligible repair-input cache hits beyond those already observed.

For a repair response, let:

- `I` be its recorded input-token count;
- `C_repair` be its already cached input-token count;
- `E = min(full_final_A_input, I)` be the eligible leading A prefix;
- `H = min(max(0, E - C_repair), max(0, I - C_repair))` be additional modeled hits.

The subtraction assumes the already cached tokens occupy the same aligned leading prefix. Aggregate cached-token counts alone do not prove that overlap. The full final A input is **7,498 tokens for Django-11001** and **27,210 for Xarray-4094**. Do not substitute a shorter nonterminal-history input or a character-count estimate.

Assumed rates per million tokens: uncached input **$0.30**, cached input **$0.03**, output **$2.50**. Output tokens do not receive this cache credit. Compute the extra saving as `sum(H) × (0.30 - 0.03) / 1,000,000`.

| Quantity | USD |
| --- | ---: |
| Additional modeled repair-cache credit | **0.01080864** |
| Primary repair after modeled credit | **0.05584491** |
| Normalized pipeline after modeled credit | **1.27899000** |
| Normalized pipeline without this extra cache model | **1.28979864** |

Both pipeline views retain **739 queries and 6 of 10** successes. Reusing history does not itself establish a provider cache hit, prefix eligibility, TTL validity or actual financial savings. The unit rates reconcile to saved prices and are user-attested as accurate, not independently invoice-verified; the additional cache-hit behavior remains hypothetical. Never write the modeled credit back into raw recorded-response accounting.

## 4. Grade composition and repeats

Primary `repair-fresh-20261125-215551` selected two byte-changed patches, both officially graded. Its 6/10 composes unchanged-A grades and the two B outcomes: Django adds one resolved task, Xarray adds none. Xarray B is **source-equivalent to A**, with identical hunks/blob IDs and only the diff index-line mode `100755` → `100644` differing. This is not evidence of a functional correction or actual repository chmod. Historical B selection, all **19 calls / $0.05220589**, and its unresolved official outcome remain unchanged; the saved public assertion still fails. The [operational audit](operations.md) records exact source coordinates and patch hashes. Five successes remain unchanged A. The baseline failure/missing-generation task remains in the denominator. This is not a full-cohort B regrade.

Repeat `repair-fresh-20261125-225753` has the **same 30-query cap**, not a different inference budget. Its Django B matches primary B and Xarray falls back to A. A synthetic fallback/composition yielding six is not another observed six-success policy or a separate official grading result. Patch/grade reuse must remain explicit; do not count the repeat as an independent success or budget point. Keep repeat costs separate from the primary policy.

Structural reproduction is not semantic verification. The history Django candidate rediscovered the same `get_extra_select` omission but used a whole-SQL substring assertion that also forbids valid CASE text. The fresh assertion scopes the first extra SELECT expression and checks it does not start with `then`. Neither repeated observation is proof of a valid oracle; there is no duplicate-defect success credit.

## 5. Plot semantics, latency and budget boundary

- [recorded.svg](../results/recorded.svg): historical policy points priced from saved responses, with incomplete-price caveats.
- [normalized100.svg](../results/normalized100.svg): valid-algorithm normalization; no extra hypothetical cache discount.
- [hypothetical_cache.svg](../results/hypothetical_cache.svg): explicitly modeled cache sensitivity, not another measured experiment.

Use the same ten-task success denominator wherever an outcome is known; the incomplete history arm has no final outcome and is not plotted. The additional [budget replay](budgets.md) derives shared total-query-cap curves from existing trajectories; prospective budget-aware and matched-dollar experiments have not been run. No fabricated intermediate patch grades, post-cap submissions or interpolated performance belong on a curve. In normalized cost/success space, A and independent high generation are nondominated; high generation dominates the repair pipeline even with the modeled credit. Query count is a separate resource measure, not latency.

**Why latency is not a headline comparison.** The experimenter used free-tier Gemini access under provider rate limits. Quota waits, configured pacing, transient service errors and retry backoff confound raw elapsed time as a measure of the algorithm's inference efficiency. Logged elapsed time remains a valid operational observation of that setup; it is not an intrinsic speed comparison or a reconstructed budget-prefix latency. Preserve supplied phase timings and nulls, and make no claim that fewer queries establishes faster completion. The [operational audit](operations.md) now recovers **20/22 generation dispatch-to-save bounds**, all **31 review/repair phase durations**, and **21 grader container lifecycle bounds**, with source coordinates and unknown reasons. These overlapping intervals are not additive and do not provide full-policy or budget-prefix wall time. The experimenter reports updated challenge guidance removing latency as **verbal/private guidance**, without public written proof; the dated declaration is `report/operator_attestations.json`. The original `challenge.md` remains unchanged.

**Infrastructure-normalized cost is intentional.** The primary comparison asks what one valid execution of each policy costs without avoidable provider/quota or sandbox setup failures. Original failed Astropy/Xarray attempts are not added to their selected replacements. Failed dispatches without returned usage do not acquire invented charges. This is distinct from free compute: response-bearing format errors, the first 100 failed sklearn queries, incomplete review/repair and unsuccessful submitted B all remain charged under the declared policy. Original failure records and unknowns remain available, rather than being rewritten or classified as model failures after inspecting grades.

**Free tier and the $100 constraint.** On **2026-11-28** the user confirmed: “no actual charges, but the billed rates are accurate.” Actual model-API cash charges for **all selected experiment runs, including controls, repeat repair and missing/failed attempts, are $0, user-attested**. The versioned [declaration](operator_attestations.json) is loaded and hashed by the audit, separately from frozen evidence. This supports the selected-run cash claim without an independent provider invoice; it does not establish whole-account spending, unknown consumed compute, or host/grader costs. Known bill-equivalent prices total **$3.94140068**, not a complete rated-cost reconstruction. Normalized and hypothetical-cache policy totals remain analytical comparisons. A cross-process financial hard guard is a safeguard, not an added challenge requirement; no new deduction follows from the waiver.
