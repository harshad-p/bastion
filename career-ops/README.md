# career-ops: local AI job-search copilot

A self-contained Python 3 CLI that ranks job postings against your profile, writes a
tailored application pack for each one, and tracks application status, all on your
own machine.

| Stage | Runs on | What it does |
|-------|---------|--------------|
| `cpu_ingest` | CPU | Reads and normalizes files, computes deterministic keyword overlap |
| `gpu_extract_job` | GPU (local LLM) | Extracts company, role, must-have/nice-to-have skills, core problems as JSON |
| `gpu_score_and_tailor` | GPU (local LLM) | Fit score, recommendation, strengths, gaps, grounded CV bullets, outreach message |
| `export_artifacts` | CPU | Validates JSON, checks grounding, writes Markdown and JSON reports |

Built for a 2019 MacBook Pro (6-core Intel i7, AMD Radeon Pro 5300M, 4 GB VRAM).
Prompts stay under about 1,200 input tokens with `temperature=0.2` and `max_tokens=600`.

## Requirements

- Python 3.9 or newer. No `pip install` needed: it uses `requests` if installed,
  otherwise the standard library.
- A local OpenAI-compatible server, for example llama.cpp's `llama-server` built with
  Metal or Vulkan, or LM Studio.

## Configuration

| Variable | Default |
|----------|---------|
| `LLM_BASE_URL` | `http://127.0.0.1:8080/v1` |
| `LLM_MODEL` | `local-model` |
| `LLM_TIMEOUT` | `90` (seconds) |
| `LLM_REASONING_EFFORT` | `none`: stops thinking models such as Qwen 3.x from spending the whole token budget on reasoning. Set to empty to omit the field. |

## Run the demo

1. Start a small instruct model that fits in 4 GB of VRAM (a 3B–4B model at Q4), for example:

```bash
llama-server -m ~/models/qwen2.5-3b-instruct-q4_k_m.gguf --port 8080 -ngl 99 -c 4096
```

   Or use Ollama, which is what Apply or Not's local relay uses. Tested with
   `qwen3.5:2b-q4_K_M`; set these before the commands below:

```bash
export LLM_BASE_URL=http://127.0.0.1:11434/v1 LLM_MODEL=qwen3.5:2b-q4_K_M
```

2. Check that the server answers:

```bash
curl -s ${LLM_BASE_URL:-http://127.0.0.1:8080/v1}/models
```

3. From this folder, analyze the three sample jobs:

```bash
cd career-ops
```

```bash
python3 career_ops.py run --profile data/profile.md --jobs-dir data/jobs --out-dir output
```

4. Show the tracker:

```bash
python3 career_ops.py status --out-dir output
```

5. Mark a job as applied and see the leaderboard update:

```bash
python3 career_ops.py update --job-id 01_senior_ai_platform_engineer --status applied --out-dir output
```

```bash
cat output/leaderboard.md
```

## Verify

```bash
python3 -m py_compile career_ops.py llm_client.py
```

Expected results with the sample data:

- `01_senior_ai_platform_engineer` scores highest and is recommended **apply**.
- `02_ml_ops_architect` lands in **stretch**, with Kubernetes, Terraform, Helm, and
  MLflow/Kubeflow listed as skill gaps.
- `03_senior_frontend_designer` is recommended **skip**.
- Re-running `run` keeps any status you set with `update`.

## Outputs

```
output/
├── leaderboard.md                       # ranked table, linked to each pack
├── tracker.json                         # every job's results, telemetry and status
└── <job_id>/application_pack.md         # strengths, gaps, CV bullets, outreach, telemetry
```

The job id is the job file's name without its extension. Statuses are
`new`, `ready`, `applied`, `interview`, and `rejected`.

## Grounding and scoring

The tailoring prompt forbids inventing skills, tools, job titles, or numbers that are
not in `profile.md`, and sends unmet requirements to `skill_gaps`. Small models still
slip (a 2B model once claimed Kubernetes experience "via ECS"), so the CPU checks
every reply:

- A strength or CV bullet that names a known skill missing from the profile is
  removed, and the skill is added to `skill_gaps`.
- Skills or numbers in the outreach message or bullets that are not in the profile
  are flagged for you to edit.
- The final `fit_score` is 60% the model's score and 40% the deterministic keyword
  overlap, and the recommendation follows that blend. The model's own score is kept
  as `llm_fit_score`.

Every fix appears under "Grounding check" in the job's application pack.

## Measured on the target machine

With `qwen3.5:2b-q4_K_M` in Ollama on the 2019 MacBook Pro, each job took about
40–85 seconds of GPU time (extraction 12–16 s, scoring and tailoring 25–70 s) and
under 10 ms of CPU time. If scoring calls time out, raise `LLM_TIMEOUT`.

## Use your own data

Replace `data/profile.md` with your profile and drop job postings as `.txt` or `.md`
files into `data/jobs/`. Keep the profile under about 3,200 characters; longer
profiles are truncated so the prompt fits the token budget.
