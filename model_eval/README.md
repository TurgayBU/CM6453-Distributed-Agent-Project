# Model Capability Evaluation (S2-02)

Scores local Ollama models in three areas (0–100 each). The results feed the agent capability profiles in the database (S2-01) that the agent selector (S2-04) uses.

Standalone: needs only Ollama running on `localhost:11434` and `pip install requests`. It does not import any project code.

## Scripts

| Script | What it measures |
| --- | --- |
| `model_eval.py` | First, easier version. Every strong model scored the same (ceiling effect), so it is kept only for reference. |
| `model_eval_zor.py` | Harder version used for the official scores. Partial credit per check, trap answers. |

What `model_eval_zor.py` tests:

- **Coding:** 6 tasks (LRU cache, expression evaluator without `eval`, interval merging, dependency ordering with cycle detection, duration parsing, SQL query). The generated code is executed against 4–7 checks per task.
- **Reasoning:** 2 dependency-aware task plans (10 rules each) and 2 agent assignment puzzles with a single correct answer.
- **Context:** 15 questions on long notes where decisions change over time; earlier, rejected decisions count as wrong.

## Usage

Run one model at a time, from this folder:

```bash
python3 model_eval_zor.py qwen2.5-coder:7b
python3 model_eval_zor.py gemma3:4b
python3 model_eval_zor.py qwen3.5:4b --no-think   # turn off hidden "thinking" for reasoning models
```

- Results are appended to `model_eval_zor_sonuclari.json` (re-running a model replaces its entry).
- Raw model answers are saved in `model_eval_zor_debug/` for inspection.
- `--no-think` sends `"think": false` to Ollama; without it, models such as qwen3.5 and deepseek-r1 can be several times slower.

## Getting the scores into the database

The dashboard reads the scores from `agents.db` and `start.py` refreshes them at every start, so a new measurement only needs to be in this folder's `model_eval_zor_sonuclari.json`: restart the dashboard and the agent card shows it. (`python3 import_model_scores.py` in `worker-agents/database-agent/db/` does the same by hand; the agent → model mapping is `AGENT_MODELS` in that script.)

A model with no measurement is not an error: its name is stored and the card says the scores were not measured.

## Results (Oct 10–11, 2026; qwen3.5:9b-q8_0 on Dec 3, 2026; qwen3:30b-a3b on the DGX on Dec 5, 2026)

| Model | Coding | Reasoning | Context |
| --- | --- | --- | --- |
| qwen2.5-coder:7b | 79 | 73 | 73 |
| gemma3:4b | 76 | 73 | 73 |
| qwen2.5:7b | 72 | 77 | 73 |
| qwen3.5:4b (thinking off) | 57 | 83 | 80 |
| qwen3.5:9b-q8_0 (thinking off) | 67 | 90 | 93 |
| qwen3:30b-a3b (thinking off, RAIF DGX) | 79 | 80 | 80 |
| llama3.2:3b | 57 | 77 | 60 |

Speeds were measured on a fanless laptop during a long session; compare them relative to each other only.

`qwen3:30b-a3b` runs on the university's DGX Spark (shared Ollama) and is measured there with `python3 master-agent/raif_olc.py` (a GPU job; ~90 tokens/s). As in the agents, thinking is switched off with Qwen3's chat format and an empty thinking block, and code answers start with a code fence; without the fence the model reasoned in plain text and coding scored 17. The answers and the per-task check notes are saved in `model_eval/dgx_olcum/`.
