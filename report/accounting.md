# Accounting and interpretation

This is the detailed accounting appendix. Start with [analysis choices](analysis_choices.md) for why we cap trajectories, route follow-up work and separate infrastructure normalization from cache sensitivity; the [research report](report.pdf) leads with the experiments and findings. USD values below are recorded response-price subtotals unless explicitly labeled normalized or hypothetical. Query totals count logical model queries, not physical dispatch attempts/retries.

## 1. Recorded historical evidence

| Scope | Known response price, USD | Meaning |
| --- | ---: | --- |
| Full selected historical baseline | 1.68695807 | Includes failed scikit-learn work; not just the nine successful submissions |
| All nine primary fresh high reviews | 0.40320705 | Historical review execution before normalized eligibility filtering |
| Primary repair, 9 Django + 19 Xarray queries | 0.06665355 | New repair responses only; retained A context is not a second generation run |
| Full primary policy known subtotal | **2.15681867** | Baseline once + all nine reviews + primary repair |
| Independent high-generation baseline | **1.20039221** | 396 queries; nine of ten officially resolved |

The failed scikit-learn trajectory records **438 priced responses across 439 calls**. The [historical ledger](operations.md) additionally includes both review controls and repeat repair: **$3.94** across **1,904 unique response IDs**, with 724 embedded-prefix occurrences excluded from repeat charging.

**Accounting scope.** Saved response usage and accurate recorded prices are the cost ground truth. The ledger covers 18 selected run directories and three grading campaigns. Requests or costs not captured in those records, including the two initial failed trajectories without usage, are excluded rather than estimated; host/grader compute and unrelated campaigns are outside this model-response analysis. `results/experiment_spend.csv` and `results/operational_audit.json` retain run-level inclusion and source hashes.

Independent high generation is a separate solve campaign with its own official grades, not a reconstruction of capped original A. Exact source runs appear in the technical reference below.

## 2. Normalized valid-algorithm comparison

This analytical view applies a retrospective 100-logical-query A prefix cap and excludes identified infrastructure-only attempts from the valid-algorithm policy. Those attempts remain in the historical record.

- A: **$0.89 / 556 queries / 5 of 10**. SymPy-18621 and failed scikit-learn-13142 are DNF within the cap. A submission after query 100 receives no credit; intermediate repository states are not graded.
- Eight A patches are eligible for normalized review. The historical nine-review run also reviewed SymPy-18621, which is not eligible under this A cap.
- Eligible default/minimal fresh review: **$0.18 / 143 queries**, no candidates; total **$1.07 / 699 queries / 5 of 10**. The provider default was requested by omission of an explicit reasoning override, not an explicitly configured minimal/off setting.
- Eligible history review: **$0.21 / 73 queries**; A + review subtotal **$1.09 / 629 queries**. The Django review submits a candidate, but repair B and the final full-history policy outcome are unobserved (**—**, null in analysis). A structural-gate `keep_A` is pre-repair, not the final policy. The reviewer sees reviewer instructions plus A history, not a resumed solver prompt.
- Eligible fresh high review: **$0.34 / 155 queries**; two routed candidates. Review alone retains A: **$1.22 / 711 queries / 5 of 10**.
- Primary repair adds **$0.07 / 28 queries**: **$1.29 / 739 queries / 6 of 10**, before any extra cache assumption.

These are not all prospectively executed end-to-end policies. In particular, capped original A is a retrospective prefix calculation; an instructed 100-call solver could behave differently. Exact subtotals are retained in the [per-policy results](../results/policies.csv).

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

Both pipeline views retain **739 queries and 6 of 10** successes. The additional modeled credit is approximately **$0.01**, reducing the total from **$1.29** to **$1.28**. The recorded token rates are accurate; additional cache hits remain hypothetical because history reuse alone does not establish prefix eligibility, overlap or cache lifetime. The modeled credit is kept separate from recorded-response accounting.

## 4. Grade composition, repeats and qualitative analysis

Primary repair selected two byte-changed patches, both officially graded. Its 6/10 composes unchanged-A grades and the two B outcomes: Django adds one resolved task, Xarray adds none. Five successes remain unchanged A. The baseline failure/missing-generation task remains in the denominator. This is not a full-cohort B regrade.

**Qualitative patch analysis.** Xarray B is **source-equivalent to A**, with identical hunks/blob IDs and only the diff index-line mode `100755` → `100644` differing. This does not change the source or establish a repository chmod. Historical B selection, all **19 calls / $0.05**, and its unresolved official outcome remain unchanged; the saved public assertion still fails. The [operational audit](operations.md) records exact source coordinates and patch hashes.

Repeat repair has the **same 30-query cap**, not a different inference budget. Its Django B matches primary B and Xarray falls back to A. The repeat has no separate official grading result and is not an independent six-success policy or budget point. Its costs remain separate from the primary policy.

**Qualitative candidate analysis.** The history Django candidate rediscovered the same `get_extra_select` omission but used a whole-SQL substring assertion that also forbids valid CASE text. The fresh assertion scopes the first extra SELECT expression and checks it does not start with `then`. Structural reproduction alone does not validate an oracle, and rediscovering the same defect receives no additional success credit.

## 5. Plot semantics, latency and budget boundary

- [recorded.svg](../results/recorded.svg): historical policy points priced from saved responses, with incomplete-price caveats.
- [normalized100.svg](../results/normalized100.svg): valid-algorithm normalization; no extra hypothetical cache discount.
- [hypothetical_cache.svg](../results/hypothetical_cache.svg): explicitly modeled cache sensitivity, not another measured experiment.

Use the same ten-task success denominator wherever an outcome is known; the incomplete history arm has no final outcome and is not plotted. The additional [budget replay](budgets.md) derives shared total-query-cap curves from existing trajectories; prospective budget-aware and matched-dollar experiments have not been run. Sampled points are joined by dotted visual guides, with filled diamonds for review/repair. The guides add no measurements and do not estimate smooth performance between caps. In normalized cost/success space, A and independent high generation are nondominated; high generation dominates the repair pipeline even with the modeled credit.

**Latency analysis is omitted.** Severe provider limits, pacing, retries, tool execution and environment setup confound elapsed time as a comparison between approaches. The latency requirement was waived through verbal/private guidance. Raw timing records remain available in the [operational reference](operations.md); they are not analyzed as a performance outcome.

**Infrastructure-normalized cost.** The primary comparison asks what one valid execution of each policy costs without avoidable provider/quota or sandbox setup failures. Original failed Astropy/Xarray attempts are not added to their selected replacements. Response-bearing format errors, the first 100 failed sklearn queries, incomplete review/repair and unsuccessful submitted B all remain charged under the declared policy.

**Free access and the broad budget guideline.** Actual model-API cash charges for the selected experiments, including controls, repeat repair and failed attempts, were **$0.00**. The recorded response rates are accurate, and the selected experiments total **$3.94** at those rates, far below the broad **$100** guideline. The dated access and waiver record is [operator_attestations.json](operator_attestations.json).

## Technical reference: source runs

- Independent high generation: `a-baseline-high-steps100-001`, `b-baseline-high-steps100-001`, `c-baseline-high-steps100-001`, `d-baseline-high-steps100-001` and `e-baseline-high-steps100-001`; prediction export `export-baseline-high-steps100-001`; official grading campaign `grade-baseline-high-20261126-214154`.
- Primary repair: `repair-fresh-20261125-215551`.
- Repeat repair: `repair-fresh-20261125-225753`.
- The complete budget-replay source list is in [budgets.md](budgets.md#sources-exactly-which-runs).
