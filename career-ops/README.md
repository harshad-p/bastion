# career-ops: local AI job-search copilot

A self-contained Python 3 CLI and local web dashboard that ranks job postings against your profile, writes a
tailored application pack, resume, and cover letter for each one, prepares you for
the interview, and tracks application status, all on your own machine.

| Stage | Runs on | What it does |
|-------|---------|--------------|
| `cpu_ingest` | CPU | Reads and normalizes files, computes deterministic keyword overlap |
| `gpu_extract_job` | GPU (local LLM) | Extracts company, role, must-have/nice-to-have skills, core problems |
| `gpu_score_and_tailor` | GPU (local LLM) | Two calls. **Score:** fit score, 1.0–5.0 rubric, recommendation, strengths, gaps, red flags. **Tailor:** CV bullets, 3-paragraph cover letter, outreach note |
| `cpu_verify_grounding` | CPU | Flags names, skills, and numbers in the generated text that are not in `profile.md` |
| `export_artifacts` | CPU | Writes the application pack, tailored resume, cover letter, tracker, and leaderboard |
| `prep` | GPU + CPU | Five interview questions with STAR talking points; drops any talking point it cannot verify |
| `fetch-ats` / `add-url` | Network + CPU | Pulls live postings from public Greenhouse or Lever boards, or any job page, and saves them as plain-text job files (`fetch_cpu_ms`) |
| `serve` | CPU | Offline web dashboard over `tracker.json` and the per-job files |

Files: `career_ops.py` (CLI, pipeline, server), `llm_client.py` (local LLM client),
`job_sources.py` (live job ingestion), `dashboard.py` (the dashboard page). Standard
library only; `requests` is used if installed.

Built for a 2019 MacBook Pro (6-core Intel i7, AMD Radeon Pro 5300M, 4 GB VRAM). Every
call stays under about 1,200 input tokens with `temperature=0.2`; output is capped at
700 tokens (650 for `prep`). Scoring and tailoring are separate calls because a rubric,
a cover letter, and an outreach note do not fit reliably in one 700-token reply.

## Requirements

- Python 3.9 or newer. No `pip install` needed: it uses `requests` if installed,
  otherwise the standard library.
- A local OpenAI-compatible server: Ollama, llama.cpp's `llama-server`, or LM Studio.

## Configuration

| Variable | Default |
|----------|---------|
| `LLM_BASE_URL` | `http://127.0.0.1:8080/v1` |
| `LLM_MODEL` | `local-model` |
| `LLM_TIMEOUT` | `90` (seconds) |
| `LLM_REASONING_EFFORT` | `none`: stops thinking models such as Qwen 3.x from spending the whole token budget on reasoning. Set to empty to omit the field. |
| `LLM_STRUCTURED_OUTPUT` | `1`: sends each call's JSON schema as `response_format`, so the server can only produce matching JSON. If the server rejects it, the client falls back to prompt-only JSON automatically. Set to `0` to turn it off. |

## Run the demo

1. Start a small instruct model that fits in 4 GB of VRAM. With Ollama, the setup
   Apply or Not's local relay uses (tested with `qwen3.5:2b-q4_K_M`):

```bash
export LLM_BASE_URL=http://127.0.0.1:11434/v1 LLM_MODEL=qwen3.5:2b-q4_K_M
```

   Or with llama.cpp on the default port:

```bash
llama-server -m ~/models/qwen2.5-3b-instruct-q4_k_m.gguf --port 8080 -ngl 99 -c 4096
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

5. Prepare for an interview:

```bash
python3 career_ops.py prep --job-id 02_ml_ops_architect --out-dir output
```

6. Mark a job as applied and see the leaderboard update:

```bash
python3 career_ops.py update --job-id 01_senior_ai_platform_engineer --status applied --out-dir output
```

```bash
cat output/leaderboard.md
```

7. Watch for new postings: every 2.5 s the watcher checks `data/jobs/`. A file is
   analyzed only if it is new or its content changed; each file's modification time
   and SHA-256 are stored in `tracker.json`, so a restart does not redo old work and a
   `touch` without edits is ignored. Press Ctrl+C (or send SIGTERM) to stop.

```bash
python3 career_ops.py run --watch --out-dir output
```

8. Open the dashboard at http://127.0.0.1:8000/ . It needs no internet: a telemetry
   bar (hardware, model, whether it runs on CPU or GPU, jobs processed, average CPU ms vs local LLM ms, auto-refresh), the
   ranked job list with rubric, red-flag and grounding badges and a status dropdown,
   and per-job tabs for gaps, tailored resume, cover letter and outreach, and interview
   prep (with a button that generates it when missing). It can run next to `--watch`;
   tracker writes are atomic.

```bash
python3 career_ops.py serve --out-dir output --port 8000
```

   The dashboard covers the whole workflow without a terminal:
   - **+ Paste Job Text** opens a modal: paste a job description (plain text or HTML),
     optionally add the role title and company, and click **Save & analyze**. It is
     saved as `data/jobs/paste_<company>-<role>.txt`, analyzed on the local model, and
     opened when the analysis finishes. Pasting the same text again re-analyzes the
     same file; a different posting with the same name gets a `-2` suffix. Texts under
     120 or over 60,000 characters are refused with a message in the modal.
   - **Copy Markdown** on the Tailored Resume, Cover Letter, and Interview Prep tabs
     copies that document's Markdown to the clipboard, ready for a doc, an email, or an
     ATS text box. The outreach note has its own plain **Copy** button.
   - Status dropdowns, the interview prep button, and **Import Live Jobs** cover the rest.

9. Import live jobs (needs internet). From a public Greenhouse or Lever board, keeping
   roles whose title, department, location, or description contains the query:

```bash
python3 career_ops.py fetch-ats --source greenhouse --board <board_token> --query "AI" --limit 3 --jobs-dir data/jobs --run
```

   The board token is the name in the board's URL, e.g. `acme` in
   `boards.greenhouse.io/acme` or `jobs.lever.co/acme`. Files are saved as
   `ats_<source>_<board>_<id>.txt`. Or from any single job page (saved as `url_<slug>.txt`):

```bash
python3 career_ops.py add-url --url "<job_url>" --jobs-dir data/jobs --run
```

   Drop `--run` to only save the files. The dashboard's **Import Live Jobs** panel does
   the same and analyzes in the background, one GPU job at a time. Network failures,
   invalid URLs, empty matches, and pages that render the job with JavaScript return a
   clear error instead of crashing. `add-url` sends a generic browser User-Agent and
   nothing about you.

## Verify

```bash
python3 -m py_compile career_ops.py llm_client.py job_sources.py dashboard.py
python3 career_ops.py fetch-ats --help
python3 career_ops.py add-url --help
```

Expected results with the sample data:

- `01_senior_ai_platform_engineer` scores highest and is recommended **apply**.
- `02_ml_ops_architect` lands in **stretch**, with Kubernetes, Terraform, Helm, and
  MLflow/Kubeflow listed as skill gaps.
- `03_senior_frontend_designer` is recommended **skip**.
- Re-running `run` keeps any status you set with `update`.

## Manual test checklist

A step-by-step pass over every feature, with what to expect at each step. Run it from
this folder, with the model server from "Run the demo" step 1 running and
`LLM_BASE_URL` / `LLM_MODEL` exported in the tab you use. Each new Terminal tab needs
the `export` and `cd career-ops` again. With a 2B model on the target machine, expect
about 1–2 minutes per job.

1. **Compile.** Prints `OK`.

```bash
python3 -m py_compile career_ops.py llm_client.py job_sources.py dashboard.py && echo OK
```

2. **Analyze the samples.** Expect 01 **apply** and ranked first, 02 **stretch** with
   Kubernetes and Terraform among its gaps, 03 **skip**.

```bash
python3 career_ops.py run --out-dir output
```

3. **Read the materials.** `output/01_senior_ai_platform_engineer/` holds
   `application_pack.md`, `tailored_resume.md`, and `cover_letter.md`. Check every
   claim in the cover letter against `data/profile.md`; anything marked
   `[UNVERIFIED_TERM: …]` in the pack needs a second look.

```bash
open output/01_senior_ai_platform_engineer/
```

4. **Status.** The table shows `applied` for 01, and `output/leaderboard.md` agrees.

```bash
python3 career_ops.py update --job-id 01_senior_ai_platform_engineer --status applied --out-dir output
```

```bash
python3 career_ops.py status --out-dir output
```

5. **Interview prep.** Prints 5 questions and how many unverifiable talking points were
   removed; writes `output/01_senior_ai_platform_engineer/interview_prep.md`.

```bash
python3 career_ops.py prep --job-id 01_senior_ai_platform_engineer --out-dir output
```

6. **Watch mode.** Start the watcher, then in another tab:

```bash
python3 career_ops.py run --watch --out-dir output
```

   - Copy a job: within a few seconds the watcher prints `new: 04_copy_test.txt`.

```bash
cp data/jobs/02_ml_ops_architect.txt data/jobs/04_copy_test.txt
```

   - Touch it: nothing happens, because the content did not change.

```bash
touch data/jobs/04_copy_test.txt
```

   - Edit it: the watcher prints `changed: 04_copy_test.txt` and re-analyzes.

```bash
echo "Must have: Rust." >> data/jobs/04_copy_test.txt
```

   - Press Ctrl+C in the watcher tab: it prints `Stopped watching.` Then clean up:

```bash
rm data/jobs/04_copy_test.txt
```

7. **Dashboard.** Start it and open http://127.0.0.1:8000/ :

```bash
python3 career_ops.py serve --out-dir output --port 8000
```

   - The top bar shows the hardware, model, job count, and average CPU ms vs GPU ms.
   - Jobs are sorted by score. Change a status in its dropdown, then check that
     `output/leaderboard.md` shows the new status.
   - Click a job and open each tab: Overview & Gaps, Tailored Resume, Cover Letter &
     Outreach, Interview Prep.
   - On a job with no prep yet (02), click the prep button: a spinner, then the
     questions after a minute or two.
   - Click **+ Paste Job Text**. Click **Save & analyze** with only a sentence in the
     box: a red error appears in the modal and your text stays. Paste a full job
     description (any posting, or the contents of `data/jobs/02_ml_ops_architect.txt`)
     and save: the modal closes, a task line shows the analysis, and the new job opens
     when it is done. The file appears in `data/jobs/` as `paste_….txt`.
   - On the Tailored Resume, Cover Letter, and Interview Prep tabs, click **Copy
     Markdown** and paste into a text editor: you get the whole document as Markdown.

8. **Live import (needs internet).** Pick a company whose careers page is at
   `job-boards.greenhouse.io/<name>` or `jobs.lever.co/<name>`; `<name>` is the board
   token. Expect `ats_greenhouse_<name>_<id>.txt` files in `data/jobs/` with clean text
   and a Company/Role/Location/Source header. Add `--run` to analyze them right away;
   use `--source lever` for Lever boards.

```bash
python3 career_ops.py fetch-ats --source greenhouse --board <name> --query "AI" --limit 2 --jobs-dir data/jobs
```

```bash
python3 career_ops.py add-url --url "<job_posting_url>" --jobs-dir data/jobs --run
```

   In the dashboard, expand **Import Live Jobs** and use either form: a message under
   the form lists the saved files, a task line tracks the analysis, and the job joins
   the list when it finishes.

9. **Error handling.** Each prints a one-line error and exits with status 1, never a
   traceback. Turning Wi-Fi off should give "Could not reach …". The dashboard forms
   show the same errors in red.

```bash
python3 career_ops.py add-url --url "not a url"
```

```bash
python3 career_ops.py fetch-ats --source greenhouse --board this-board-does-not-exist-123
```

```bash
python3 career_ops.py fetch-ats --source greenhouse --board <name> --query "zzzzqqq"
```

10. **Clean up.** `output/` holds everything generated. Remove imported and pasted jobs
    so the next `run` only sees the samples:

```bash
rm -f data/jobs/ats_*.txt data/jobs/url_*.txt data/jobs/paste_*.txt
```

Some job pages load the posting with JavaScript, so there is no text to save;
`add-url` says so. Use the company's Greenhouse or Lever board with `fetch-ats`
instead, or paste the posting into a `.txt` file in `data/jobs/`.

## Outputs

```
output/
├── leaderboard.md                  # ranked table: fit, rubric, red-flag and warning counts, timings
├── tracker.json                    # every field, per-stage timings (cpu_ms, gpu_ms, verify_ms) and status
└── <job_id>/
    ├── application_pack.md         # fit, rubric table, strengths, gaps, red flags, grounding warnings, outreach
    ├── tailored_resume.md          # ATS-friendly resume: profile summary and experience + tailored bullets
    ├── cover_letter.md             # ready-to-send letter
    └── interview_prep.md           # written by `prep`
```

The job id is the job file's name without its extension. Statuses are
`new`, `ready`, `applied`, `interview`, and `rejected`.

## Grounding and scoring

The prompts forbid inventing tools, skills, employers, degrees, or numbers that are not
in `profile.md`, and the tailoring call is told the skill gaps so it cannot claim them.
Small models still slip (a 2B model once claimed Kubernetes experience "via ECS"), so
the CPU checks every reply:

- **Removed:** a strength or CV bullet that names a known skill missing from the
  profile. The skill is added to `skill_gaps`.
- **Flagged as `[UNVERIFIED_TERM: …]`:** capitalized tech, tool, or organization names
  (AWS, PyTorch, Databricks, Stanford), known skills and buzzwords in any case (RAG,
  fine-tuning), and numbers that appear in the CV bullets, cover letter, or outreach
  note but not in the profile. The cover letter and outreach may name the employer and
  quote the posting's own numbers. Each warning shows the surrounding text.
- **Interview prep:** talking points are said aloud, so any with an unverified term
  or number is dropped, not just flagged.
- **Score:** the final `fit_score` is 60% the model's score and 40% the deterministic
  keyword overlap, and the recommendation follows that blend. The model's own score is
  kept as `llm_fit_score`.

Limits of the check: numbers are matched as a set, so "15 teams" passes if "15"
appears anywhere in the profile; and a true claim worded differently from the profile
may be flagged. Treat warnings as a review list, not a verdict.

## Measured on the target machine

With `qwen3.5:2b-q4_K_M` on Ollama (Metal on the Radeon Pro 5300M), an earlier
version of the pipeline took about 40–85 s per job for extract + score + tailor, with
prompts of 1,160–1,190 tokens. CPU stages take milliseconds: `cpu_ingest` about 2–4 ms,
`cpu_verify_grounding` about 10–20 ms, `fetch_cpu_ms` about 1–2 ms per board. The
current version (rubric, cover letter, outreach) has not been re-timed on the target
machine; every run records its own timings in `tracker.json` and `leaderboard.md`.

## Use your own data

Replace `data/profile.md` with your profile and drop job postings as `.txt` or `.md`
files into `data/jobs/`. Start the profile with `# Name: Headline`, a contact line,
then `## ` sections (Summary, Core Skills, Experience, Education, …): the resume and
cover letter are built from them. A `## Preferences` section is used for scoring but
left out of the resume. Keep the profile under about 3,200 characters; longer
profiles are truncated so the prompt fits the token budget.
