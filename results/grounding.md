# Grounding results

Produced by `logproof evaluate`. Model: `qwen3.5:9b` (ollama), prompt v1, 100 failed sessions caught by the decision tree on the chronological test split.

A claim is one sentence. Plain claims are checked against the whole session; cited claims against the lines they cite. "Shown" means what a reader would see: the checked variants hide claims the checker does not support.

| Variant | Claims generated | Claims shown | Supported (of generated) | Supported (of shown) | Unsupported shown per explanation | Explanations with at least one shown claim |
|---|---|---|---|---|---|---|
| Plain LLM (no citations) | 348 | 348 | 42.5% | 42.5% | 2.00 | 100.0% |
| Cited (all claims shown) | 377 | 377 | 46.7% | 46.7% | 2.01 | 100.0% |
| Cited + checker | 377 | 176 | 46.7% | 100.0% | 0.00 | 88.0% |
| Cited + checker + repair | 367 | 253 | 68.9% | 100.0% | 0.00 | 96.0% |

## Verdict breakdown and cost

| Variant | Supported | Unsupported | Unverifiable | Valid JSON | Retries | Input tokens / expl. | Output tokens / expl. | LLM time / expl. (number timed) | Cost / expl. |
|---|---|---|---|---|---|---|---|---|---|
| Plain LLM (no citations) | 148 | 199 | 1 | 100.0% | 0 | 1793 | 145 | 13.9 s (21) | $0.00000 |
| Cited (all claims shown) | 176 | 199 | 2 | 100.0% | 0 | 1868 | 332 | 21.4 s (22) | $0.00000 |
| Cited + checker | 176 | 199 | 2 | 100.0% | 0 | 0 | 0 | no extra call | $0.00000 |
| Cited + checker + repair | 253 | 112 | 2 | 100.0% | 22 | 2637 | 448 | 26.7 s (60) | $0.00000 |

Cost uses $0 per million input tokens and $0 per million output tokens (settings `LOGPROOF_LLM_PRICE_INPUT_PER_MTOK` and `LOGPROOF_LLM_PRICE_OUTPUT_PER_MTOK`). Tokens of cached answers are counted, so this is the cost without the cache. LLM time is averaged over explanations that made a fresh call; answers served from the cache are left out, and the number timed is in brackets. The last variant's tokens and time are for the repair call alone and come on top of the cited call.

## Checker quality against hand labels

50 claims, each read against its evidence lines and labelled on a sheet that hides the checker's verdict. Labelled by: the author. The rule is in [labelling_rule.md](labelling_rule.md).

| Measure | Value | 95% range |
|---|---|---|
| Precision (claims the checker supports that the labeller also supports) | 72.0% | 52% to 86% |
| Rejection precision (claims the checker rejects that the labeller also rejects) | 76.0% | 57% to 89% |
| Recall, weighted by how common each verdict is | 77.1% | not computed |
| Raw agreement on the labelled sample | 74.0% | 60% to 84% |

The same agreement per variant. The groups are very small, so read these as a hint, not a result.

| Claims from | Checker says supported, labeller agrees | Checker rejects, labeller agrees |
|---|---|---|
| Plain LLM | 4 of 9 | 8 of 8 |
| Cited | 7 of 8 | 7 of 9 |
| Cited + checker + repair | 7 of 8 | 4 of 8 |

The table below corrects every variant with the same pooled rates from the first table.

| Variant | Supported of shown, by the checker | Estimated supported of shown, corrected with hand labels | Estimated unsupported shown per explanation |
|---|---|---|---|
| Plain LLM (no citations) | 42.5% | 44.4% | 1.93 |
| Cited (all claims shown) | 46.7% | 46.4% | 2.02 |
| Cited + checker | 100.0% | 72.0% | 0.49 |
| Cited + checker + repair | 100.0% | 72.0% | 0.71 |
