"""Response-level accounting. Unknown usage and invoice charges are never zero."""
from dataclasses import dataclass, replace
from decimal import Decimal


class EvidenceError(ValueError):
    """Evidence is missing, ambiguous, inconsistent, or outside the selected study."""


def number(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise EvidenceError(f"Expected a number, got {value!r}")
    result = Decimal(str(value))
    if not result.is_finite() or result < 0:
        raise EvidenceError("Usage, costs and durations must be finite and nonnegative")
    return result


def integer(value):
    result = number(value)
    if result is not None and result != result.to_integral_value():
        raise EvidenceError(f"Expected an integer, got {value!r}")
    return None if result is None else int(result)


def close(actual, expected, label, tolerance=Decimal('0.000000001')):
    if actual is None or abs(Decimal(str(actual)) - Decimal(str(expected))) > tolerance:
        raise EvidenceError(f"{label}: expected {expected}, got {actual}")


@dataclass(frozen=True)
class Response:
    prompt_tokens: int | None
    cached_tokens: int | None
    completion_tokens: int | None
    reasoning_tokens: int | None
    cost_usd: Decimal | None
    role: str = 'assistant'
    format_error: bool = False
    response_id: str | None = None
    effective_cached_tokens: int | None = None
    cache_zero_inferred: bool = False

    @classmethod
    def from_record(cls, record):
        usage = record.get('usage') or {}
        pd = usage.get('prompt_tokens_details') or {}
        cd = usage.get('completion_tokens_details') or {}
        cached_values = [usage.get('cached_tokens'), usage.get('cache_read_input_tokens'), pd.get('cached_tokens')]
        present = [integer(v) for v in cached_values if v is not None]
        if present and len(set(present)) != 1:
            raise EvidenceError('Conflicting cached-token fields')
        cached = present[0] if present else None
        prompt = integer(usage.get('prompt_tokens'))
        output = integer(usage.get('completion_tokens'))
        reasoning = integer(usage.get('reasoning_tokens', cd.get('reasoning_tokens')))
        if cached is not None and prompt is not None and cached > prompt:
            raise EvidenceError('Cached tokens exceed prompt tokens')
        if reasoning is not None and output is not None and reasoning > output:
            raise EvidenceError('Reasoning tokens exceed inclusive completion tokens')
        cost = record.get('cost_usd') if record.get('cost_known') is True else None
        return cls(prompt, cached, output, reasoning, number(cost),
                   record.get('role', 'assistant'),
                   bool(record.get('format_error', record.get('format_error_response', False))),
                   record.get('response_id'), cached)


def trajectory_responses(trajectory):
    """Include response-bearing user FormatErrors, in original model-query order."""
    result = []
    for message in trajectory.get('messages', []):
        extra = message.get('extra') or {}
        response = extra.get('response')
        if not isinstance(response, dict):
            continue
        role = message.get('role', 'assistant')
        record = {'usage': response.get('usage'), 'cost_usd': extra.get('cost_usd'),
                  'cost_known': extra.get('cost_known') is True,
                  'role': role, 'format_error': role == 'user', 'response_id': response.get('id')}
        result.append(Response.from_record(record))
    return result


@dataclass(frozen=True)
class Rates:
    """USD per million tokens, inferred from recorded response prices."""
    input: Decimal
    cached: Decimal
    output: Decimal

    def price(self, prompt, cached, output):
        return (self.input * (prompt - cached) + self.cached * cached + self.output * output) / 1_000_000

    @classmethod
    def infer(cls, responses):
        # Build a three-row independent system without importing numerical packages.
        basis = []
        for r in responses:
            if None in (r.prompt_tokens, r.cached_tokens, r.completion_tokens, r.cost_usd):
                continue
            row = [Decimal(r.prompt_tokens - r.cached_tokens), Decimal(r.cached_tokens),
                   Decimal(r.completion_tokens), r.cost_usd * 1_000_000]
            for pivot, existing in basis:
                factor = row[pivot]
                row = [x - factor * y for x, y in zip(row, existing)]
            pivot = next((i for i in range(3) if abs(row[i]) > Decimal('1e-16')), None)
            if pivot is None:
                continue
            divisor = row[pivot]
            row = [v / divisor for v in row]
            basis.append((pivot, row))
            if len(basis) == 3:
                break
        if len(basis) != 3:
            raise EvidenceError('Cannot infer three pricing rates from independent recorded responses')
        solution = [Decimal(0)] * 3
        for pivot, row in reversed(basis):
            solution[pivot] = row[3] - sum(row[j] * solution[j] for j in range(pivot + 1, 3))
        rates = cls(*(v.quantize(Decimal('0.00000001')) for v in solution))
        if not (rates.input > rates.cached >= 0 and rates.output > 0):
            raise EvidenceError('Invalid inferred response pricing rates')
        return rates

    def reconcile(self, response):
        r = response
        if None in (r.prompt_tokens, r.completion_tokens, r.cost_usd):
            return r
        cached = r.cached_tokens
        inferred = cached is None
        if inferred:
            # A missing cache field is NOT generally zero. Infer zero only when
            # the recorded price independently reconciles to cold-input pricing.
            if abs(self.price(r.prompt_tokens, 0, r.completion_tokens) - r.cost_usd) > Decimal('1e-10'):
                return r
            cached = 0
        close(self.price(r.prompt_tokens, cached, r.completion_tokens), r.cost_usd,
              'Response price reconciliation', Decimal('1e-10'))
        return replace(r, effective_cached_tokens=cached, cache_zero_inferred=inferred)


def nullable_sum(values):
    values = list(values)
    return None if any(v is None for v in values) else sum(values)


def summarize(responses):
    responses = list(responses)
    known = [r.cost_usd for r in responses if r.cost_usd is not None]
    return {
        'provider_responses': len(responses),
        'assistant_responses': sum(r.role == 'assistant' for r in responses),
        'format_error_responses': sum(r.format_error for r in responses),
        'priced_responses': len(known),
        'unknown_response_costs': len(responses) - len(known),
        'known_cost_subtotal_usd': sum(known, Decimal(0)),
        'response_cost_usd': sum(known, Decimal(0)) if len(known) == len(responses) else None,
        'prompt_tokens': nullable_sum(r.prompt_tokens for r in responses),
        'cached_tokens': nullable_sum(r.cached_tokens for r in responses),
        'effective_cached_tokens': nullable_sum(r.effective_cached_tokens for r in responses),
        'cache_zero_inferred_responses': sum(r.cache_zero_inferred for r in responses),
        'completion_tokens': nullable_sum(r.completion_tokens for r in responses),
        'reasoning_tokens': nullable_sum(r.reasoning_tokens for r in responses),
        'known_reasoning_tokens_subtotal': sum(r.reasoning_tokens or 0 for r in responses),
        'reasoning_usage_complete': all(r.reasoning_tokens is not None for r in responses),
    }


def model_repair_cache(responses, eligible_prefix_tokens, rates):
    """Hold responses fixed; assume the final A prompt aligns with repair prefixes.

    E is the final original A response's prompt length, NOT an initial repair
    request length. Existing recorded cache Ci is not discounted a second time.
    """
    eligible = integer(eligible_prefix_tokens)
    if eligible is None:
        raise EvidenceError('Cache scenario needs final-A prompt tokens')
    rows, total_discount = [], Decimal(0)
    for index, raw in enumerate(responses, 1):
        r = rates.reconcile(raw)
        if None in (r.prompt_tokens, r.effective_cached_tokens, r.cost_usd):
            raise EvidenceError('Cache scenario requires price-reconciled current repair usage')
        c = r.effective_cached_tokens
        h = min(r.prompt_tokens - c, max(0, eligible - c))
        discount = (rates.input - rates.cached) * h / 1_000_000
        modeled = r.cost_usd - discount
        if modeled < 0:
            raise EvidenceError('Cache model generated a negative response price')
        rows.append({'query_index': index, 'eligible_final_A_prompt_tokens': eligible,
                     'prompt_tokens': r.prompt_tokens, 'recorded_cached_tokens': r.cached_tokens,
                     'effective_cached_tokens': c, 'cache_zero_inferred': r.cache_zero_inferred,
                     'additional_cache_hit_tokens': h, 'recorded_cost_usd': r.cost_usd,
                     'discount_usd': discount, 'modeled_cost_usd': modeled})
        total_discount += discount
    return {'eligible_final_A_prompt_tokens': eligible, 'responses': rows,
            'discount_usd': total_discount,
            'modeled_cost_usd': sum((r['modeled_cost_usd'] for r in rows), Decimal(0))}
