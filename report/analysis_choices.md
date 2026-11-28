# Analysis choices: comparing compute-allocation policies

This note explains the adjustments behind the research comparison. The experiments and findings are in [the main report](report.pdf); this document separates **recorded runs**, **retrospective stopping policies**, and **a hypothetical cache scenario**. It is a methodological rationale, not a data-extraction tutorial.

## 1. Why analyze stopping points after the run?

The research question is where additional inference-time compute becomes worthwhile. Running a fresh campaign at every possible limit would spend more calls on repeated prefixes and on short runs that may stop before submitting a solution. Instead, the saved long trajectories let us examine several candidate stopping points before choosing limits for a subsequent experiment.

For each candidate allowance, we ask:

1. Has the original solve submitted a usable A within the generation allowance?
2. If so, how much review fits in the remaining total allowance?
3. Does review produce the public evidence needed to route repair?
4. Does repair submit B before the remaining allowance is exhausted?

This reuses the available observations rather than buying a separate set of cap-specific runs. It supports selecting promising limits for later validation. **It saves new inference calls for the budget analysis itself; it does not retrospectively save calls already made.** A solver explicitly told it has a smaller budget might behave differently, so the curves estimate fixed-trace stopping policies, not fresh budget-aware agents.

The caps were examined retrospectively on a small sample that seemed feasible based on past results. They guide the next experiment rather than establish an optimal stopping limit.

## 2. What is clamped, and what receives success credit?

The main normalized comparison caps default A at **100 logical model queries per task**. Review and repair have their own **30-query stage ceilings**. The budget curves additionally impose a **shared total** allowance of **20, 30, 50, 75, 100, 130 or 160** queries across all stages; advancing a stage does not reset that total.

The 100-query A cap supplies a practical comparison with the independent high-generation arm's native 100-step setup and limits long solving tails. The shared-cap grid then exposes the trade-off rather than presenting 100 as a proven optimal cutoff. A native step ceiling and a retrospectively counted logical-query prefix are distinct implementations, not identical budget-aware behavior.

- Count logical queries chronologically, including response-bearing format errors, not only assistant-role messages.
- If no A submission fits, mark the task **DNF** and retain it in the fixed **ten-task** denominator.
- Do not grade intermediate repository states or credit a submission that occurs after the cap.
- If review or repair is incomplete at the shared limit, keep a completed A and charge all consumed follow-up responses.
- A completed, selected B remains selected regardless of its eventual official grade. No hidden grader information routes repair or selects patches.

SymPy-18621 and scikit-learn-13142 do not submit within the default A cap. Their first 100 queries remain priced; no later completion receives capped-policy credit. This gives **556 queries / $0.89 / 5 resolved** for normalized A.

## 3. Why only some tasks receive review or repair?

A review needs a completed A. Repair additionally needs the review's public counterexample/replay gate to route that task. The intended policy therefore spends follow-up compute only on tasks reaching the relevant stage, rather than extending all ten solves indiscriminately.

In the **normalized replay**, eight A patches qualify for review. At smaller shared caps, fewer complete their initial solve or have enough allowance for follow-up. Under the existing high-fresh review evidence, Django-11001 and Xarray-4094 route repair; they use **9 and 19 new repair queries** respectively. Retained A history is context, not a second set of new model calls. New repair requests are still charged for their recorded prompt/output usage.

The **historical** high-fresh review campaign reviewed **nine** A submissions, including SymPy-18621 after its longer initial solve. The eight-task review subtotal is a derived eligibility filter, not a claim that the historical campaign skipped that ninth review. This distinction keeps the proposed resource-allocation policy separate from the work already performed.

Two boundaries illustrate the interpretation:

- Django's successful replacement needs **64 total queries: 27 A + 28 review + 9 repair**.
- Xarray's submitted B needs **101: 63 + 19 + 19**. At total cap 100, only 18 repair queries fit, so A stays selected. With enough allowance for the full stage-capped pipeline, B is selected at **739 queries**. Both policies cost **$1.29**, rounded to cents, and both Xarray outcomes are unresolved. The [budget table](budgets.md) retains exact prices for these distinct prefixes.

These are submission boundaries, not extra observed model runs. The repeat repair uses the same 30-query repair ceiling and is not another budget point.

## 4. Which costs are excluded, and which remain?

The normalized policy asks what a selected execution costs, excluding identified infrastructure-only original attempts that were replaced because of provider/quota or setup problems. It compares the algorithm rather than incidental campaign logistics. The historical record and its broader ledger are retained separately under the [accounting scope](accounting.md).

This does **not** remove consumed model behavior:

- The first 100 queries of capped unsuccessful generation remain counted.
- Response-bearing format errors, incomplete review/repair and an unsuccessful completed B remain counted.
- A successful replacement is not combined with every earlier attempt to define one policy execution, but those attempts remain in historical accounting where usage is recorded.

| Scope | Recorded or modeled response price, USD | Interpretation |
| --- | ---: | --- |
| Selected historical A | 1.68695807 | Before the retrospective A cap |
| Historical A + all nine primary high-fresh reviews + primary repair | 2.15681867 | Historical pipeline subtotal |
| Normalized A + eight eligible reviews + primary repair | 1.28979864 | Selected execution with the 100-query A cap |
| Same normalized pipeline with additional modeled cache reuse | 1.27899000 | Separate hypothetical price scenario |
| All selected exported experiment cohorts, including controls/repeat | 3.94140068 | 1,904 unique response IDs |

Embedded A histories and the independent-high prediction export do not create new model responses and are not charged again. Free access made actual model-API cash charges **$0.00** for the selected experiments; recorded usage and accurate response prices measure their compute cost.

## 5. Why include a separate cache scenario?

The proposed design passes A's solving history into repair. An immediately following repair might reuse a warm prompt prefix. This is a deployment sensitivity question, not a reason to alter recorded prices.

For each consumed repair response, let `P` be prompt tokens, `C` effective current cached tokens, and `E` the full final-A prompt: **7,498** tokens for Django and **27,210** for Xarray. Under an aligned leading-prefix assumption:

```text
additional_hits = min(P - C, max(0, E - C))
additional_credit = additional_hits × (0.30 - 0.03) / 1,000,000
```

The uncached/cached input rates are **$0.30/$0.03 per million tokens**; output is **$2.50 per million** and gets no cache discount. Existing cache hits are not discounted twice. Effective zero cache is inferred only when saved prices reconcile with the token rates, not from missing metadata alone.

The full modeled repair credit is approximately **$0.01**: repair becomes **$0.06**, and the normalized pipeline **$1.28**, with the same **739 queries and 6/10**. Provider prefix overlap, eligibility and cache lifetime determine whether that saving could be realized; aggregate token counts do not establish those conditions. This scenario still does not beat independent high generation at **$1.20 / 9 of 10**.

## 6. Correctness, controls and qualitative analysis

Only the two byte-changed primary B submissions were newly officially graded; unchanged A results are reused with exact patch identity. That yields 6/10 by grade composition, rather than a new full-cohort regrade. Django adds one success.

**Qualitative patch analysis.** Xarray B has the same source hunks/blob IDs as A, with only a diff index-line mode difference. It stays selected/unresolved and its **19 calls / $0.05** remain included. Detailed diagnosis is available in [operations](operations.md).

History review receives reviewer instructions plus A history and explicitly forbids continued solving. It is not an ordinary-continuation control and has no observed final repair outcome.

Latency analysis is omitted: severe provider limits, pacing, retries, tool execution and environment setup confound elapsed time as a comparison between approaches. The latency requirement was waived through verbal/private guidance. Raw operational timing records remain an optional technical reference in [operations](operations.md), not a study outcome.

## 7. What does `provenance/` mean?

It is the evidence package's **traceability appendix**: where saved materials came from, what was included, and whether exported copies differ from originals. It is not an experiment, an algorithmic contribution or a report-reading prerequisite.

| File | Purpose |
| --- | --- |
| `source-provenance.json` | Original repositories/versions, selected runs and export-handling policies |
| `source-identities.json` | Recorded source-code identities tied to historical experiment manifests |
| `export-manifest.json` | Original-to-export file mapping, hashes and recorded transformations/redactions |
| `export-manifest.sha256` | Checksum of the export manifest itself |
| `inventory.json` | What retained evidence is present and its volume |
| `exclusions.json` | Deliberate omissions from selected trees, with reasons |
| `missing-artifacts.json` | Historical material that was unavailable, rather than fabricated |

For example, redacting a credential-bearing line changes an exported file's bytes. Keeping both original and exported hashes explains that difference without rewriting the historical record. These records support traceability and consistency checks. Readers can use this appendix to check a specific source claim; the experiment and results stand at the center of the report.
