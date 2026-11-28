# Related work, study framing, and research options

## Sources

The source notes below retain the arXiv abstract-page checks made on 2026-11-28. They describe the methods that motivate this study and its proposed extensions, rather than a systematic literature review. The study adapts these ideas; it does not replicate the published systems.

## Why this direction is scientifically motivated

### Self-Refine: Iterative Refinement with Self-Feedback

Source: https://arxiv.org/abs/2303.17651

The paper describes a model generating an initial response, supplying feedback and iteratively refining its output without additional model training. This motivates separating initial construction from critique and revision. Our difference is a fresh reviewer context, a public-contract counterexample format, and retained solver history during repair. The paper is not evidence that fresh context outperforms retained context or that a model-generated counterexample is semantically correct.

### Reflexion: Language Agents with Verbal Reinforcement Learning

Source: https://arxiv.org/abs/2303.11366

Reflexion uses verbal reflections retained in episodic memory to condition later attempts without changing model parameters. Feedback can be external or internally simulated. This supports the idea of using explicit failure evidence at inference time rather than training new weights. Our reviewer handoff is a narrower evidence-conditioned continuation, not an implementation of Reflexion's memory architecture. Provider reasoning visibility is not part of this claim.

### CodeT: Code Generation with Generated Tests

Source: https://arxiv.org/abs/2207.10397

CodeT generates candidate programs and tests, executes the candidates, and selects using agreement with generated expectations and agreement among candidate behaviors. It motivates allocating compute to diverse alternatives plus execution-based selection. Our study instead investigates one initial A and sparse targeted repair. Adapting CodeT to repository patches is a proposed extension, not a published SWE-bench result established by the abstract. Agreement can still reflect a shared mistake; generated tests are not trusted oracles.

### SWE-Search: Enhancing Software Agents with Monte Carlo Tree Search and Iterative Refinement

Source: https://arxiv.org/abs/2410.20285

SWE-Search explores alternative software-agent trajectories with MCTS, evaluator scores/critiques and multi-agent selection. This motivates branching rather than committing to one sequential repair path. Our primary policy follows one repair branch; it does not implement MCTS or a learned value function. The abstract's results do not establish how our model, costs, checks or ten-task cohort would behave.

### Agentless: Demystifying LLM-based Software Engineering Agents

Source: https://arxiv.org/abs/2407.01489

Agentless describes a structured localization, repair and patch-validation pipeline rather than allowing an autonomous agent to choose every next step. This motivates reducing broad repository investigation overhead and using a constrained patch-generation workflow. Combining that structure with CodeT-style candidate/test agreement is our proposed adaptation, not a sampling or selection method attributed to the Agentless abstract.

## Practical reporting decisions

### Latency

Latency analysis is omitted. Severe provider limits, enforced pacing, transient failures, retry backoff, tool execution and environment setup confound elapsed time as a comparison between approaches. We compare correctness, logical queries, token usage and recorded response prices. The latency requirement was waived through verbal/private guidance; the dated record is [operator_attestations.json](operator_attestations.json). Raw timings remain an optional operational reference.

### Failed work and normalized cost

Infrastructure-only replacement attempts are excluded from the valid-execution comparison, while the original records remain intact. Response-bearing format errors, capped failed sklearn work, unfinished review/repair and unsuccessful completed B remain counted. Free access made actual API cash charges **$0.00**; the accurate recorded response prices measure compute cost under the [accounting scope](accounting.md).

### Qualitative analysis: why history review is not an ordinary-continuation control

`implementation/legacy/research/review_context.py:49-60` replaces the original solver system/task framing with reviewer instructions and a frozen-A review task. History mode additionally inserts normalized nonterminal A assistant/tool exchanges. Its handoff, at lines 12-20, explicitly instructs: "do not continue solving, repair, or edit A." It is a new reviewer process, not the original solving loop.

Thus the two review contexts ask the same review question with versus without solver exchanges. They do not compare reviewer-assisted repair against ordinary continued solving. Furthermore, the history arm has no submitted repair B or final grading. It supports a limited observation about review outputs, not proof that reviewer evidence beats ordinary continuation. Both contexts identify the same Django omission, and history's broad SQL-substring assertion is unsound.

A valid ordinary-continuation control would retain the solver role/task/history, provide no reviewer candidate, allow a matched additional solving budget and grade the resulting frozen B. Grades must not choose the branch, and hidden tests or grader labels must not enter prompts.

## Performance–cost research options — proposals only

These are proposed experiments, not completed extensions or commitments to additional inference spend.

### 1. Localized candidate portfolio with execution-guided selection — strongest next bet

**Research basis:** Agentless-style structure plus CodeT-style candidate/test agreement.

Localize the likely fault, generate several independent patches in the constrained scope, then spend verification compute on a frozen public-test matrix. Rank patches using valid public evidence, regressions and behavioral disagreement, not prose confidence or official benchmark outcomes. Adaptively add another candidate only when existing evidence does not separate them.

**Why it may improve our economics:** replace long critic investigations on every A with diverse fixes and reusable verification, directly testing whether compute is better spent proposing alternatives. It also provides a best-of-N comparator missing from the current study.

**Extra resources:** several patch-generation passes, isolated worktrees/containers and a patch-by-test execution matrix. Repository localization and independent test validity need engineering work. Correlated patches and mutually mistaken generated tests are the principal risks.

### 2. Bounded branching repair search

**Research basis:** SWE-Search.

Fork two or more distinct repair hypotheses from A, evaluate partial trajectories with public execution feedback, and allocate further rollouts to promising branches. Stop branches on concrete contradictions or repeated lack of progress; preserve and select terminal patches using a predeclared public criterion.

**Why it may help:** a single repair can commit early to the wrong diagnosis. Branching buys alternatives instead of lengthening one possibly mistaken path.

**Extra resources:** more inference, checkpointable repository state, branch-isolated execution and reliable intermediate feedback. LLM-only scoring can reward persuasive but incorrect branches, and evaluation overhead can erase gains. Shared-prefix cache reuse remains a modeled possibility, not a measured saving.

### 3. Execution-grounded reflection memory with selective escalation

**Research basis:** Reflexion and Self-Refine.

After a trusted public check fails, create a short factual record of the failed assumption, observation and next hypothesis; condition a bounded retry on that record. Escalate to another candidate or deeper analysis only when the check still fails. Memory contains public evidence, not hidden grader labels or reference solutions.

**Why it may help:** concentrates feedback on observed failures and avoids repeatedly reconstructing the same diagnosis or paying for generic review across every task. It would also directly test whether a cheap feedback handoff captures most of the benefit attributed to counterexample review.

**Extra resources:** several controlled retries, a trustworthy public-check inventory and repeat/held-out-task experiments. The danger is reinforcing a wrong expectation or leaking task-specific knowledge across evaluation boundaries.

### 4. Targeted critique with selective escalation

**Research basis:** Self-Refine's critique/refinement loop, adapted to the cost of repository-level review.

Use inexpensive public checks and a short critique to identify a concrete failure hypothesis. Spend a deeper review or repair budget only when that evidence warrants it; otherwise retain A. Compare this policy with uniform review and with spending the same resources on ordinary continuation or another independent patch.

**Why it may help:** the current fresh reviewer spends substantial compute on tasks that do not route repair. Targeting critique could retain useful discoveries while reducing follow-up cost.

**Extra resources:** a public-check suite and repeated cost-matched experiments. The main risk is missing defects that cheap checks do not expose; measure both routing decisions and final patch correctness.

## Minimum comparison for any chosen option

Compare against high generation and ordinary continuation at declared resource caps; keep the same ten-task denominator, exact source/configuration pins, partial-phase costs and grade-independent selection. Repeat and then test on held-out tasks before generalizing. Validation quality, not merely more candidates or more tokens, is the key unresolved bottleneck.
