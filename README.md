# bastion

**career-ops**: a local AI job-search copilot. It ranks job postings against your
profile, writes a tailored resume, cover letter, and outreach note for each one,
prepares you for the interview, and tracks where each application stands, all on your
own machine with a small local model. Nothing is sent to a cloud AI service.

- Python 3.9+, standard library only (`requests` is used if installed)
- Any local OpenAI-compatible server: Ollama, llama.cpp's `llama-server`, or LM Studio
- Built for a 2019 MacBook Pro with a 4 GB AMD Radeon Pro 5300M

**Full guide: [career-ops/README.md](career-ops/README.md)**: configuration, every
command, outputs, how grounding checks work, and a step-by-step manual test checklist.

## Quick start

With Ollama running and the model pulled (`ollama pull qwen3.5:2b-q4_K_M`):

```bash
cd career-ops
```

```bash
export LLM_BASE_URL=http://127.0.0.1:11434/v1 LLM_MODEL=qwen3.5:2b-q4_K_M
```

Analyze the three sample jobs against the sample profile:

```bash
python3 career_ops.py run --out-dir output
```

Open the dashboard at http://127.0.0.1:8000/ :

```bash
python3 career_ops.py serve --out-dir output --port 8000
```

From the dashboard you can paste a job description, import live jobs from Greenhouse,
Lever, or any job page, set statuses, generate interview prep, and copy the tailored
resume, cover letter, and prep as Markdown, all without the terminal.

## Commands

| Command | What it does |
|---------|--------------|
| `run` | Analyze every job file in `data/jobs/`; `--watch` keeps watching for new or changed files |
| `status` | Show the ranked tracker |
| `update` | Set a job's status: `new`, `ready`, `applied`, `interview`, `rejected` |
| `prep` | Five interview questions with STAR talking points checked against your profile |
| `fetch-ats` | Save matching roles from a public Greenhouse or Lever board |
| `add-url` | Save one job posting from a web page |
| `serve` | Local web dashboard (works offline) |

## Layout

```
career-ops/
├── career_ops.py     # CLI, pipeline, and dashboard server
├── llm_client.py     # client for the local LLM
├── job_sources.py    # Greenhouse, Lever, web page, and pasted-text ingestion
├── dashboard.py      # the dashboard page
├── README.md         # full guide
└── data/
    ├── profile.md    # sample candidate profile (replace with yours)
    └── jobs/         # job descriptions, one .txt or .md file each
```

Use your own data by replacing `data/profile.md` and the files in `data/jobs/`; the
full guide describes the profile format.
