# Evaluation sets

| File | What it holds |
|---|---|
| `golden.jsonl` | 50 questions about 6 openly licensed documents: 40 answerable, 10 not |
| `tool_tasks.json` | 30 requests, 7 planned tools and the known correct call for each. 6 requests need no tool |
| `corpus/` | The documents, with source, terms and checksum in `SOURCES.md` |
| `baselines/` | Saved results, including every answer and the hardware they were measured on |

```bash
python -m evals.run rag   --out result.json    # 3 passes, several minutes on a GPU
python -m evals.run tools --out result.json    # about half a minute
pytest tests/test_evals.py                     # checks the sets and the scoring, no GPU
```

The document run needs the `qwen2.5vl:7b` model as the judge (`--judge` changes it). Both runs use a temporary
database and index, never your own chats, and keep the outbound firewall on.

## How the numbers are made

- **recall@k, MRR, nDCG:** each question has an exact quote from its document. A passage counts only if it contains the quote.
- **Expected facts:** patterns the answer must contain. This is strict: a good paraphrase can fail.
- **Refusal:** the answer says the documents do not hold the information. Found by pattern, not by a model.
- **Faithfulness:** a model from another family decides whether the passages support the answer. Refusals are left out.
  It is first marked itself (`judge_check` in the results): it accepted 97% of right answers, rejected all 33 wrong ones, and
  rejected 90% of right answers shown with unrelated passages.
- **Percentiles** are measured values, not interpolated. Loading the model the first time is not counted.
- **Tool calls:** the tool and every argument must be right. SQL is run on a small throwaway table and its rows are compared.
  Python written by the model is only checked for key parts, never run.

## Limits

- 50 questions are few: one question is 2.5 points of recall. Treat small changes as noise.
- The chat model samples, so answers differ between passes. That is why there are 3.
- After a first trial run, three questions were relabelled because a second passage also answered them, and the
  refusal rule was corrected. The saved baseline is a complete new run with the final rules.
- The model may know some of these public documents already, so a right answer does not prove that search worked.
