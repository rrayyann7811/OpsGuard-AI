# OpsGuard RCA on a Colab T4

## Export locally

From the repository root, run this single command on the benchmark Mac.

```sh
PYTHONPATH=/tmp/rcalibs HF_HUB_OFFLINE=1 REDACTION_SALT=public-offline-benchmark-only backend/.venv/bin/python -m training.llm.build_dataset
```

Allow about 2–6 minutes on CPU. This uses the existing backend RAG
environment, cached MiniLM, datasets/requirements-rca.txt (installed in
/tmp/rcalibs on this Mac), generated v3 cases and trusted local
models/root-cause.joblib from the ranker training guide. If the temporary
directory is gone, install the RCA requirements into your environment or
recreate it and install them there. The export uses no Ollama or hosted LLM.
Keep training/llm/data/ for results verification.

The command creates **training/llm/colab_bundle.zip** with the notebook,
this guide, scoring.py and six JSONL files. No weights or raw case folders
are uploaded. Review the observation text before uploading. Use a private
runtime and only a bundle you built yourself, as it contains executable code.

## Run the notebook

Times below are estimates for a free T4. Availability, download speed and
session limits vary. Keep the tab open and download outputs before disconnecting.

1. Open [Colab](https://colab.research.google.com/). Choose **File → Upload
   notebook**, then select training/llm/colab_finetune.ipynb from this
   checkout (also inside the zip). Allow a minute.
2. Select **Runtime → Change runtime type → T4 GPU → Save**, then **Connect**
   (1–3 minutes). If no GPU is available, retry later.
3. Run the install cell using its play icon (3–8 minutes). If Colab requests
   a restart, use **Runtime → Restart session**, then continue with the upload
   cell. Run each remaining cell once in order.
4. In the upload cell click **Choose Files** and select the intact
   **colab_bundle.zip**. Allow 3–10 minutes to download the 4-bit base.
   Llama access errors switch to Qwen. Check the printed model and GPU.
5. Run the prompt and base generation cell (roughly 10–30 minutes). Expect
   356 train and 72 validation examples across the two variants. No scores
   are shown until checkpoint selection finishes.
6. Run the training cell (roughly 15–60 minutes). One response-only LoRA
   adapter sees both variants equally. It trains for at most five epochs,
   stopping at the first non-improving mean validation response loss.
   The best weights are restored and saved under /content/opsguard/adapter.
7. Run the tuned generation cell (10–30 minutes) and accept the **results.json**
   download. Run the next cell to download **adapter.zip** (1–3 minutes).
   If the browser blocks downloads, use the left Files pane, refresh,
   open opsguard and use each file's three-dot menu → **Download**.
8. Optional, after saving both files, change EXPORT_GGUF to True in the
   last cell and run it (15–40 extra minutes, may exceed free resources).
   On a machine with Ollama, unzip opsguard-rca.zip and run
   `ollama create opsguard-rca -f Modelfile` from that directory.
   Use `ollama run opsguard-rca` with the same input format.

## Bring the results back

Save results.json to Downloads. From the same checkout run

```sh
backend/.venv/bin/python training/llm/record_results.py ~/Downloads/results.json
git diff -- docs/BENCHMARKS.md
```

This takes seconds. The importer checks the model, test file digest,
generation counts and comparator totals, then recomputes all tables from
raw outputs. Repeating it replaces the same section. Keep adapter.zip and
raw generations private. Only the Markdown summary belongs in git.

## What is measured

The export checks indexed datagen labels and Sock Shop case identities
and categories against the converter conventions. Only faults have
verified root services. Train has 178 faults, validation 36 and test 116
(36 original and 80 test_b). Test B contains datagen only. The simple
detector supplies the boundary. The input is the candidate list and
features() summary with identifying log lines removed. No split,
reference predictions or answer fields are passed to the chat template.
Evidence targets are copied observations prioritising the verified service.
Confidence 1.0 encodes a verified target. Generated confidence is uncalibrated.

Training hints use three shuffled folds (seed 42), refitting the selected
ranker and building the neighbor index without the held-out fold. Validation
and test use the saved ranker and training-only neighbors. Hints are three
independent probabilities. For an undetected case the model still gets
event evidence and available estimates, but benchmark references abstain
as in PR 17. Thus the LLM is evaluated on supplied fault cases, including
the undetected one, not as an alerting system.

Each test file has the same ordering. Each model generates greedily with
and without hints. Exact JSON requires a listed candidate, a supported
category, 2–4 distinct verbatim observation lines and numeric confidence
in [0,1]. Invalid outputs count as misses. Reported intervals are 95%
Wilson, paired p values are two-sided exact McNemar without multiplicity
adjustment. Do not use test scores to select checkpoints or prompts.

### Saved Llama 3.2 3B run

The best validation checkpoint was epoch 3. The local adapter and
tokenizer are in `models/opsguard-rca-lora/` (gitignored). To restore
them from the trusted Colab download on a fresh checkout, run
`unzip -n ~/Downloads/adapter.zip -d models/opsguard-rca-lora/`.
Use the matching Llama base model with this adapter. Keep the weights
and raw results out of git.

The importer also reports lenient top-1 beside strict top-1. It reads
the first valid JSON object in each saved response and scores only the
listed service. It ignores surrounding prose and evidence errors and
never searches later objects for a better answer. The strict score
remains the measure of complete output compliance.
