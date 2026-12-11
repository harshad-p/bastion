#!/usr/bin/env python3
"""career_ops: a local AI job-search and application copilot.

CPU work: file ingestion, text normalization, deterministic keyword overlap,
JSON schema validation, and Markdown/JSON report generation.
GPU work (through a local OpenAI-compatible server): structured job extraction
and grounded CV/outreach tailoring.

Subcommands:
  run     Analyze every job in --jobs-dir against --profile and write reports.
  status  Print the tracker as an ASCII table.
  update  Change one job's status and regenerate the leaderboard.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import llm_client

STATUSES = ("new", "ready", "applied", "interview", "rejected")
RECOMMENDATIONS = ("apply", "stretch", "skip")
PROFILE_CHAR_BUDGET = 3200  # about 800 tokens, keeps each call under ~1,200 input tokens
JOB_CHAR_BUDGET = 3200

# Deterministic skill vocabulary for the CPU overlap check: canonical name -> regex.
SKILL_PATTERNS = {
    "Python": r"\bpython\b",
    "SQL": r"\bsql\b",
    "Bash": r"\bbash\b",
    "TypeScript": r"\btypescript\b",
    "JavaScript": r"\bjavascript\b",
    "PyTorch": r"\bpytorch\b",
    "TensorFlow": r"\btensorflow\b",
    "ONNX": r"\bonnx\b",
    "scikit-learn": r"\bscikit-learn\b|\bsklearn\b",
    "Hugging Face": r"\bhugging\s?face\b",
    "Quantization": r"\bquantiz\w*",
    "Machine Learning": r"\bmachine learning\b|\bml\b",
    "Edge Inference": r"\bedge\b|\bon-device\b|\bembedded\b",
    "Airflow": r"\bairflow\b",
    "Spark": r"\bspark\b",
    "dbt": r"\bdbt\b",
    "Kafka": r"\bkafka\b",
    "PostgreSQL": r"\bpostgres(?:ql)?\b",
    "Snowflake": r"\bsnowflake\b",
    "Data Pipelines": r"\bdata pipelines?\b|\betl\b",
    "AWS": r"\baws\b|\bsagemaker\b",
    "Azure": r"\bazure\b|\baks\b",
    "GCP": r"\bgcp\b|\bgoogle cloud\b",
    "Docker": r"\bdocker\b",
    "Kubernetes": r"\bkubernetes\b|\bk8s\b|\beks\b",
    "Terraform": r"\bterraform\b",
    "Helm": r"\bhelm\b",
    "MLflow": r"\bmlflow\b",
    "Kubeflow": r"\bkubeflow\b",
    "NVIDIA Jetson": r"\bjetson\b",
    "FastAPI": r"\bfastapi\b",
    "REST": r"\brest\b",
    "gRPC": r"\bgrpc\b",
    "CI/CD": r"\bci/cd\b|\bgithub actions\b",
    "Prometheus": r"\bprometheus\b",
    "Grafana": r"\bgrafana\b",
    "Monitoring": r"\bmonitoring\b|\bobservab\w*",
    "React": r"\breact\b",
    "CSS": r"\bcss\b",
    "Figma": r"\bfigma\b",
    "Storybook": r"\bstorybook\b",
    "Design Systems": r"\bdesign systems?\b",
    "Accessibility": r"\baccessibility\b|\bwcag\b",
    "German": r"\bgerman\b",
}

EXTRACT_SYSTEM = """You extract structured data from a job posting.
Reply with ONLY one JSON object, no prose, matching exactly:
{"company": str, "role_title": str, "must_have_skills": [str], "nice_to_have_skills": [str], "core_problems": [str]}
Rules: use only facts stated in the posting; keep each list item under 12 words;
at most 8 items per list; use "Unknown" when a value is not stated."""

SCORE_SYSTEM = """You are a career copilot. Compare the candidate PROFILE with the extracted JOB.
Reply with ONLY one JSON object, no prose, matching exactly:
{"fit_score": int 0-100, "recommendation": "apply"|"stretch"|"skip", "matched_strengths": [str], "skill_gaps": [str], "tailored_cv_bullets": [str], "outreach_message": str}
GROUNDING RULES (strict):
- NEVER invent skills, tools, job titles, employers, or numbers that are not explicitly present in PROFILE.
- Every tailored_cv_bullets item must restate a real PROFILE achievement, reworded toward the JOB, keeping its original numbers.
- Any JOB requirement not evidenced in PROFILE goes into skill_gaps, never into strengths or bullets.
- A similar-sounding tool is NOT a match (ECS is not Kubernetes, SageMaker is not MLflow): list the required one as a gap.
Scoring: apply >= 75, stretch 45-74, skip < 45. Any unmet must-have skill caps fit_score at 74.
outreach_message: written BY the candidate, in first person, TO the hiring team; sign with the candidate's name.
Limits: 3-5 matched_strengths, 0-6 skill_gaps, 3-4 tailored_cv_bullets, outreach_message under 90 words."""

# Final score = LLM judgment blended with the deterministic CPU keyword overlap,
# so one over-optimistic model reply cannot push a mismatched job to the top.
LLM_SCORE_WEIGHT = 0.6


# ---------------------------------------------------------------- CPU stages


def normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\u00a0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def find_skills(text: str) -> list[str]:
    lowered = text.lower()
    return [name for name, pattern in SKILL_PATTERNS.items() if re.search(pattern, lowered)]


def cpu_ingest(profile_path: Path, job_path: Path) -> dict:
    """Read and normalize both files, then compute deterministic keyword overlap."""
    started = time.perf_counter()
    profile_text = normalize(profile_path.read_text(encoding="utf-8"))
    job_text = normalize(job_path.read_text(encoding="utf-8"))
    profile_skills = set(find_skills(profile_text))
    job_skills = find_skills(job_text)
    matched = [skill for skill in job_skills if skill in profile_skills]
    missing = [skill for skill in job_skills if skill not in profile_skills]
    overlap_pct = round(100 * len(matched) / len(job_skills)) if job_skills else 0
    return {
        "profile_text": profile_text,
        "job_text": job_text,
        "keyword_overlap_pct": overlap_pct,
        "keyword_matched": matched,
        "keyword_missing": missing,
        "cpu_ms": round((time.perf_counter() - started) * 1000, 2),
    }


def _str(value, default: str = "Unknown") -> str:
    if value is None:
        return default
    text = str(value).strip()
    return text or default


def _str_list(value, limit: int = 8) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()][:limit]


def validate_job(data: dict) -> dict:
    return {
        "company": _str(data.get("company")),
        "role_title": _str(data.get("role_title")),
        "must_have_skills": _str_list(data.get("must_have_skills")),
        "nice_to_have_skills": _str_list(data.get("nice_to_have_skills")),
        "core_problems": _str_list(data.get("core_problems")),
    }


def recommendation_for(score: int) -> str:
    return "apply" if score >= 75 else "stretch" if score >= 45 else "skip"


def validate_fit(data: dict) -> dict:
    try:
        score = int(round(float(data.get("fit_score", 0))))
    except (TypeError, ValueError):
        score = 0
    score = max(0, min(100, score))
    recommendation = str(data.get("recommendation", "")).strip().lower()
    if recommendation not in RECOMMENDATIONS:
        recommendation = recommendation_for(score)
    return {
        "fit_score": score,
        "recommendation": recommendation,
        "matched_strengths": _str_list(data.get("matched_strengths"), 6),
        "skill_gaps": _str_list(data.get("skill_gaps"), 8),
        "tailored_cv_bullets": _str_list(data.get("tailored_cv_bullets"), 5),
        "outreach_message": _str(data.get("outreach_message"), ""),
    }


def ground_fit(fit: dict, profile_text: str, keyword_overlap_pct: int) -> tuple[dict, list[str]]:
    """CPU guardrails on the model's output.

    - Strengths or CV bullets naming a known skill absent from the profile are
      removed, and that skill is moved into skill_gaps.
    - Numbers in bullets or outreach that never appear in the profile are flagged.
    - fit_score is blended with keyword overlap; recommendation follows the blend.
    """
    profile_skills = set(find_skills(profile_text))
    profile_numbers = set(re.findall(r"\d+(?:[.,]\d+)?", profile_text))
    warnings: list[str] = []
    gaps = list(fit["skill_gaps"])

    def unsupported(text: str) -> list[str]:
        return [skill for skill in find_skills(text) if skill not in profile_skills]

    for field, label in (("matched_strengths", "strength"), ("tailored_cv_bullets", "CV bullet")):
        kept = []
        for item in fit[field]:
            invented = unsupported(item)
            if invented:
                warnings.append(f"Removed {label} claiming {', '.join(invented)} (not in profile): {item[:90]}")
                for skill in invented:
                    if not any(skill.lower() in gap.lower() for gap in gaps):
                        gaps.append(skill)
            else:
                kept.append(item)
        fit[field] = kept
    fit["skill_gaps"] = gaps

    invented = unsupported(fit["outreach_message"])
    if invented:
        warnings.append(f"Outreach mentions {', '.join(invented)}, which the profile does not show. Edit before sending.")
    for text in fit["tailored_cv_bullets"] + [fit["outreach_message"]]:
        for number in re.findall(r"\d+(?:[.,]\d+)?", text):
            if number not in profile_numbers:
                warnings.append(f"Number '{number}' not found in profile: {text[:80]}")

    fit["llm_fit_score"] = fit["fit_score"]
    blended = LLM_SCORE_WEIGHT * fit["fit_score"] + (1 - LLM_SCORE_WEIGHT) * keyword_overlap_pct
    fit["fit_score"] = int(round(blended))
    fit["recommendation"] = recommendation_for(fit["fit_score"])
    return fit, warnings


# ---------------------------------------------------------------- GPU stages


def gpu_extract_job(job_text: str) -> tuple[dict, dict]:
    user = f"JOB POSTING:\n{job_text[:JOB_CHAR_BUDGET]}"
    data, telemetry = llm_client.chat_json(EXTRACT_SYSTEM, user)
    return validate_job(data), telemetry


def gpu_score_and_tailor(profile_text: str, job: dict) -> tuple[dict, dict]:
    user = (
        f"PROFILE:\n{profile_text[:PROFILE_CHAR_BUDGET]}\n\n"
        f"JOB:\n{json.dumps(job, ensure_ascii=False)}"
    )
    data, telemetry = llm_client.chat_json(SCORE_SYSTEM, user)
    return validate_fit(data), telemetry


# ---------------------------------------------------------------- exports


def tracker_path(out_dir: Path) -> Path:
    return out_dir / "tracker.json"


def load_tracker(out_dir: Path) -> dict:
    path = tracker_path(out_dir)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"jobs": {}}


def save_tracker(out_dir: Path, tracker: dict) -> None:
    tracker["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    path = tracker_path(out_dir)
    path.write_text(json.dumps(tracker, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def md_cell(value) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def write_leaderboard(out_dir: Path, tracker: dict) -> Path:
    jobs = sorted(tracker["jobs"].values(), key=lambda job: job.get("fit_score", 0), reverse=True)
    lines = [
        "# Job Leaderboard",
        "",
        f"_Updated {tracker.get('updated_at', '')}_",
        "",
        "| # | Job | Company | Role | Fit | Recommendation | Keyword overlap | Status | CPU ms | GPU ms |",
        "|---|-----|---------|------|-----|----------------|-----------------|--------|--------|--------|",
    ]
    for rank, job in enumerate(jobs, start=1):
        link = f"[{job['job_id']}]({job['job_id']}/application_pack.md)"
        lines.append(
            f"| {rank} | {link} | {md_cell(job['company'])} | {md_cell(job['role_title'])} "
            f"| {job['fit_score']} | {job['recommendation']} | {job['keyword_overlap_pct']}% "
            f"| {job['status']} | {job['cpu_ms']} | {job['gpu_ms']} |"
        )
    path = out_dir / "leaderboard.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def bullet_list(items: list[str], empty: str = "_None_") -> str:
    return "\n".join(f"- {item}" for item in items) if items else empty


def write_application_pack(out_dir: Path, record: dict) -> Path:
    job_dir = out_dir / record["job_id"]
    job_dir.mkdir(parents=True, exist_ok=True)
    extracted = record["extracted"]
    warnings = record["grounding_warnings"]
    text = f"""# Application Pack: {record['role_title']} at {record['company']}

**Fit score:** {record['fit_score']}/100 (LLM {record.get('llm_fit_score', '-')}, keyword overlap {record['keyword_overlap_pct']}%) · **Recommendation:** {record['recommendation'].upper()} · **Status:** {record['status']}

Source: `{record['source_file']}`

## Matched strengths
{bullet_list(record['matched_strengths'])}

## Skill gaps
{bullet_list(record['skill_gaps'])}

## Tailored CV bullets
{bullet_list(record['tailored_cv_bullets'])}

## Outreach message
{record['outreach_message'] or '_None_'}

## Deterministic keyword check (CPU)
- Overlap: {record['keyword_overlap_pct']}%
- Matched: {', '.join(record['keyword_matched']) or 'none'}
- Missing: {', '.join(record['keyword_missing']) or 'none'}

## Grounding check (CPU)
{bullet_list(warnings, 'No invented skills or numbers were found in the generated text.')}

## Extracted job (GPU)
- **Must have:** {', '.join(extracted['must_have_skills']) or 'none'}
- **Nice to have:** {', '.join(extracted['nice_to_have_skills']) or 'none'}
- **Core problems:**
{bullet_list(extracted['core_problems'])}

## Telemetry
| Stage | Latency ms | Prompt tokens | Completion tokens | Model |
|-------|-----------|---------------|-------------------|-------|
| cpu_ingest | {record['cpu_ms']} | - | - | - |
"""
    for stage, t in record["telemetry"].items():
        text += (
            f"| {stage} | {t['latency_ms']} | {t['prompt_tokens']} "
            f"| {t['completion_tokens']} | {md_cell(t['model'])} |\n"
        )
    path = job_dir / "application_pack.md"
    path.write_text(text, encoding="utf-8")
    return path


def export_artifacts(out_dir: Path, records: list[dict]) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    tracker = load_tracker(out_dir)
    for record in records:
        previous = tracker["jobs"].get(record["job_id"], {})
        record["status"] = previous.get("status", "new")
        write_application_pack(out_dir, record)
        tracker["jobs"][record["job_id"]] = {
            key: value for key, value in record.items() if key not in ("profile_text", "job_text")
        }
    save_tracker(out_dir, tracker)
    write_leaderboard(out_dir, tracker)
    return tracker


# ---------------------------------------------------------------- commands


def cmd_run(args: argparse.Namespace) -> int:
    profile_path = Path(args.profile)
    jobs_dir = Path(args.jobs_dir)
    out_dir = Path(args.out_dir)
    if not profile_path.is_file():
        print(f"Profile not found: {profile_path}", file=sys.stderr)
        return 1
    job_files = sorted(p for p in jobs_dir.glob("*") if p.suffix in (".txt", ".md") and p.is_file())
    if not job_files:
        print(f"No .txt or .md job files in {jobs_dir}", file=sys.stderr)
        return 1
    if not llm_client.is_reachable():
        print(
            f"Local LLM server not reachable at {llm_client.LLM_BASE_URL}. "
            "Start it or set LLM_BASE_URL.",
            file=sys.stderr,
        )
        return 2

    print(f"Model: {llm_client.LLM_MODEL} at {llm_client.LLM_BASE_URL}")
    records = []
    for job_path in job_files:
        job_id = job_path.stem
        print(f"\n[{job_id}]")
        ingest = cpu_ingest(profile_path, job_path)
        print(f"  cpu_ingest            {ingest['cpu_ms']:>8} ms  keyword overlap {ingest['keyword_overlap_pct']}%")
        try:
            job, extract_t = gpu_extract_job(ingest["job_text"])
            print(f"  gpu_extract_job       {extract_t['latency_ms']:>8} ms  {job['role_title']} @ {job['company']}")
            fit, score_t = gpu_score_and_tailor(ingest["profile_text"], job)
            fit, warnings = ground_fit(fit, ingest["profile_text"], ingest["keyword_overlap_pct"])
            print(
                f"  gpu_score_and_tailor  {score_t['latency_ms']:>8} ms  fit {fit['fit_score']} -> {fit['recommendation']}"
                f"  (LLM {fit['llm_fit_score']}, overlap {ingest['keyword_overlap_pct']}%, {len(warnings)} grounding fixes)"
            )
        except llm_client.LLMError as error:
            print(f"  LLM error, skipping job: {error}", file=sys.stderr)
            continue
        records.append(
            {
                "job_id": job_id,
                "source_file": str(job_path),
                **{k: ingest[k] for k in ("keyword_overlap_pct", "keyword_matched", "keyword_missing", "cpu_ms")},
                "company": job["company"],
                "role_title": job["role_title"],
                "extracted": job,
                **fit,
                "grounding_warnings": warnings,
                "gpu_ms": extract_t["latency_ms"] + score_t["latency_ms"],
                "telemetry": {"gpu_extract_job": extract_t, "gpu_score_and_tailor": score_t},
                "analyzed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        )

    if not records:
        print("\nNo jobs were analyzed.", file=sys.stderr)
        return 1
    started = time.perf_counter()
    tracker = export_artifacts(out_dir, records)
    export_ms = round((time.perf_counter() - started) * 1000, 2)
    print(f"\nexport_artifacts {export_ms} ms -> {out_dir}/leaderboard.md, {out_dir}/tracker.json")
    print_status(tracker)
    return 0


def print_status(tracker: dict) -> None:
    columns = ["job_id", "company", "role_title", "fit_score", "recommendation", "status", "cpu_ms", "gpu_ms"]
    jobs = sorted(tracker["jobs"].values(), key=lambda job: job.get("fit_score", 0), reverse=True)
    rows = [[str(job.get(column, "")) for column in columns] for job in jobs]
    rows = [[cell if len(cell) <= 36 else cell[:33] + "..." for cell in row] for row in rows]
    widths = [max(len(column), *(len(row[i]) for row in rows)) for i, column in enumerate(columns)]
    border = "+" + "+".join("-" * (width + 2) for width in widths) + "+"

    def line(cells):
        return "| " + " | ".join(cell.ljust(width) for cell, width in zip(cells, widths)) + " |"

    print(border)
    print(line(columns))
    print(border)
    for row in rows:
        print(line(row))
    print(border)


def cmd_status(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir)
    if not tracker_path(out_dir).exists():
        print(f"No tracker at {tracker_path(out_dir)}. Run `python3 career_ops.py run` first.", file=sys.stderr)
        return 1
    tracker = load_tracker(out_dir)
    if not tracker["jobs"]:
        print("Tracker is empty.")
        return 0
    print_status(tracker)
    return 0


def cmd_update(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir)
    tracker = load_tracker(out_dir)
    job = tracker["jobs"].get(args.job_id)
    if job is None:
        known = ", ".join(sorted(tracker["jobs"])) or "none"
        print(f"Unknown job id '{args.job_id}'. Known ids: {known}", file=sys.stderr)
        return 1
    old = job.get("status", "new")
    job["status"] = args.status
    save_tracker(out_dir, tracker)
    write_leaderboard(out_dir, tracker)
    write_application_pack(out_dir, job)
    print(f"{args.job_id}: {old} -> {args.status}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Local AI job-search and application copilot.")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="Analyze all jobs and write reports.")
    run.add_argument("--profile", default="data/profile.md")
    run.add_argument("--jobs-dir", default="data/jobs")
    run.add_argument("--out-dir", default="output")
    run.set_defaults(func=cmd_run)

    status = sub.add_parser("status", help="Show the tracker as a table.")
    status.add_argument("--out-dir", default="output")
    status.set_defaults(func=cmd_status)

    update = sub.add_parser("update", help="Change a job's status.")
    update.add_argument("--job-id", required=True)
    update.add_argument("--status", required=True, choices=STATUSES)
    update.add_argument("--out-dir", default="output")
    update.set_defaults(func=cmd_update)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
