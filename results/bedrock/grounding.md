# Grounding results

Produced by `logproof evaluate`. Model: `qwen.qwen3-32b` (bedrock-mantle), prompt v1, 100 failed sessions caught by the decision tree on the chronological test split.

A claim is one sentence. Plain claims are checked against the whole session, cited claims against the lines they cite. "Shown" counts the claims a reader would see. The checked variants hide claims the checker does not support.

| Variant | Claims generated | Claims shown | Supported (of generated) | Supported (of shown) | Unsupported shown per explanation | Explanations with at least one shown claim |
|---|---|---|---|---|---|---|
| Plain LLM (no citations) | 411 | 411 | 47.0% | 47.0% | 2.18 | 100.0% |
| Cited (all claims shown) | 467 | 467 | 79.4% | 79.4% | 0.96 | 100.0% |
| Cited + checker | 467 | 371 | 79.4% | 100.0% | 0.00 | 99.0% |
| Cited + checker + repair | 466 | 419 | 89.9% | 100.0% | 0.00 | 100.0% |

## Verdict breakdown and cost

| Variant | Supported | Unsupported | Unverifiable | Valid JSON | Retries | Input tokens / expl. | Output tokens / expl. | LLM time / expl. (number timed) | Cost / expl. |
|---|---|---|---|---|---|---|---|---|---|
| Plain LLM (no citations) | 193 | 217 | 1 | 100.0% | 0 | 1791 | 139 | 0.8 s (80) | $0.00035 |
| Cited (all claims shown) | 371 | 88 | 8 | 100.0% | 0 | 1866 | 394 | 1.3 s (80) | $0.00052 |
| Cited + checker | 371 | 88 | 8 | 100.0% | 0 | 0 | 0 | no extra call | $0.00000 |
| Cited + checker + repair | 419 | 42 | 5 | 100.0% | 0 | 1408 | 82 | 0.5 s (52) | $0.00026 |

Cost uses $0.15 per million input tokens and $0.6 per million output tokens (settings `LOGPROOF_LLM_PRICE_INPUT_PER_MTOK` and `LOGPROOF_LLM_PRICE_OUTPUT_PER_MTOK`). Tokens of cached answers are counted, so this is the cost without the cache. LLM time is averaged over explanations that made a fresh call; answers served from the cache are left out, and the number timed is in brackets. The last variant's tokens and time are for the repair call alone and come on top of the cited call.

## Checker quality against hand labels

Pending: fill in `results/hand_labels.csv` and run `logproof import-labels`.
