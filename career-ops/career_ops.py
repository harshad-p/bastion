#!/usr/bin/env python3
"""career_ops: a local AI job-search and application copilot.

CPU work: file ingestion, text normalization, deterministic keyword overlap,
JSON schema validation, grounding verification, and Markdown/JSON artifacts
(application pack, tailored resume, cover letter, leaderboard, tracker).
GPU work (through a local OpenAI-compatible server): structured job extraction,
rubric scoring with red flags, grounded tailoring, and interview preparation.

Subcommands:
  run     Analyze every job in --jobs-dir against --profile and write reports.
          With --watch, keep polling and process new or changed files.
  status  Print the tracker as an ASCII table.
  update  Change one job's status and regenerate the leaderboard.
  prep    Generate interview questions and STAR talking points for one job.
  fetch-ats  Save matching roles from a public Greenhouse or Lever board.
  add-url    Save one job posting from any web page.
  serve   Local web dashboard (offline) over the tracker and per-job files.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import signal
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import job_sources
import llm_client

STATUSES = ("new", "ready", "applied", "interview", "rejected")
RECOMMENDATIONS = ("apply", "stretch", "skip")
PREP_FOCUSES = ("skill_gap", "red_flag", "core_problem")
RUBRIC_KEYS = ("skills_match", "domain_alignment", "seniority_fit", "role_clarity")
RUBRIC_LABELS = {
    "skills_match": "Skills match",
    "domain_alignment": "Domain alignment",
    "seniority_fit": "Seniority fit",
    "role_clarity": "Role clarity",
}
JOB_SUFFIXES = (".txt", ".md")
PROFILE_CHAR_BUDGET = 3200  # about 800 tokens, keeps each call under ~1,200 input tokens
JOB_CHAR_BUDGET = 3200
PREP_MAX_TOKENS = 650
WATCH_INTERVAL_S = 2.5
HARDWARE_LABEL = os.environ.get("CAREER_OPS_HARDWARE", "Intel Core i7 CPU + AMD Radeon Pro 5300M 4GB VRAM")
WATCH_SETTLE_S = 1.0  # skip files modified this recently; they may still be being written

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

# Common tech terms and buzzwords small models slip into generated text, including
# lowercase ones the capitalized-name scan would miss.
BUZZWORD_PATTERNS = {
    "LLM": r"\bllms?\b|\blarge language models?\b",
    "Generative AI": r"\bgen\s?ai\b|\bgenerative ai\b",
    "RAG": r"\brag\b|\bretrieval[- ]augmented\b",
    "LangChain": r"\blangchain\b",
    "Vector database": r"\bvector (?:db|database|store)s?\b",
    "Fine-tuning": r"\bfine[- ]tun\w*",
    "MLOps": r"\bmlops\b",
    "Microservices": r"\bmicro-?services?\b",
    "Serverless": r"\bserverless\b",
    "Real-time": r"\breal[- ]time\b",
    "Big data": r"\bbig data\b",
    "Data mesh": r"\bdata mesh\b",
    "Lakehouse": r"\blakehouse\b|\bdelta lake\b",
    "Databricks": r"\bdatabricks\b",
    "BigQuery": r"\bbigquery\b",
    "Redshift": r"\bredshift\b",
    "Hadoop": r"\bhadoop\b",
    "Flink": r"\bflink\b",
    "Redis": r"\bredis\b",
    "MongoDB": r"\bmongo(?:db)?\b",
    "Elasticsearch": r"\belastic\s?search\b",
    "CUDA": r"\bcuda\b",
    "TensorRT": r"\btensorrt\b",
    "OpenVINO": r"\bopenvino\b",
    "Triton": r"\btriton\b",
    "Java": r"\bjava\b",
    "Scala": r"\bscala\b",
    "C++": r"\bc\+\+",
    "Rust": r"\brust\b",
    "Jenkins": r"\bjenkins\b",
    "Ansible": r"\bansible\b",
    "Tableau": r"\btableau\b",
    "Power BI": r"\bpower ?bi\b",
    "Agile/Scrum": r"\bagile\b|\bscrum\b",
    "Blockchain": r"\bblockchain\b",
}

# Capitalized words that are ordinary in CV and letter prose, never tool names.
CAPITALIZED_ALLOWLIST = {
    "i", "a", "an", "the", "my", "our", "your", "we", "you", "it", "this", "that", "these", "in", "at",
    "on", "as", "by", "for", "with", "from", "and", "but", "while", "when", "if", "to", "of",
    "dear", "hi", "hello", "hiring", "manager", "team", "sincerely", "regards", "best", "kind",
    "thank", "thanks", "re", "mr", "ms", "dr", "gmbh", "inc", "ltd", "ag", "llc", "situation",
    "task", "action", "result", "star", "q1", "q2", "q3", "q4", "no", "not", "yes",
}

EXTRACT_SYSTEM = """You extract structured data from a job posting.
Reply with ONLY one JSON object, no prose, matching exactly:
{"company": str, "role_title": str, "must_have_skills": [str], "nice_to_have_skills": [str], "core_problems": [str]}
Rules: use only facts stated in the posting; keep each list item under 12 words;
at most 8 items per list; use "Unknown" when a value is not stated."""

SCORE_SYSTEM = """You are a career copilot. Score how well the candidate PROFILE fits the extracted JOB.
Reply with ONLY one JSON object, no prose, matching exactly:
{"fit_score": int 0-100, "rubric": {"skills_match": float, "domain_alignment": float, "seniority_fit": float, "role_clarity": float}, "recommendation": "apply"|"stretch"|"skip", "matched_strengths": [str], "skill_gaps": [str], "red_flags": [str]}
rubric: each 1.0-5.0. skills_match = must-have skills evidenced in PROFILE; domain_alignment = PROFILE industry/problem experience vs JOB; seniority_fit = years and scope vs JOB level; role_clarity = how clear and realistic the JOB is.
GROUNDING (strict): only claim what PROFILE explicitly states. A similar tool is NOT a match (ECS is not Kubernetes, SageMaker is not MLflow). Any JOB requirement not evidenced in PROFILE goes into skill_gaps.
red_flags: concerns about the JOB itself: vague scope, unrealistic unicorn stack, conflicting seniority, unclear expectations, domain mismatch with PROFILE; [] if none.
Scoring: apply >= 75, stretch 45-74, skip < 45. Any unmet must-have skill caps fit_score at 74.
Limits: 3-5 matched_strengths, 0-6 skill_gaps, 0-4 red_flags; every item under 15 words."""

TAILOR_SYSTEM = """You write application materials for the candidate in PROFILE, applying to JOB.
Reply with ONLY one JSON object, no prose, matching exactly:
{"tailored_cv_bullets": [str], "cover_letter": str, "outreach_message": str}
GROUNDING (strict): NEVER invent tools, skills, employers, job titles, degrees, or numbers that are not in PROFILE. Never claim anything listed in GAPS.
- tailored_cv_bullets: 3-4 real PROFILE achievements reworded toward JOB, keeping their exact numbers; each under 30 words.
- cover_letter: exactly 3 paragraphs separated by blank lines, under 170 words in total, first person, no greeting and no sign-off. Paragraph 1: interest in the role; 2: two matching PROFILE achievements; 3: honest note on one gap and a call to talk.
- outreach_message: a short note from the candidate to the recruiter or hiring manager, under 60 words, first person, signed with the candidate's name."""

PREP_SYSTEM = """You are an interview coach. Prepare the candidate in PROFILE for the JOB.
Reply with ONLY one JSON object, no prose, matching exactly:
{"questions": [{"question": str, "focus": "skill_gap"|"red_flag"|"core_problem", "project": str, "talking_points": [str]}]}
Rules:
- Exactly 5 questions the interviewer is likely to ask, each under 25 words, each targeting one listed skill gap, red flag, or core problem.
- project: the PROFILE role or project the answer draws on, under 8 words.
- talking_points: 2 STAR points, each under 22 words: "Situation/Task: ..." then "Action/Result: ...", using only facts and exact numbers from PROFILE.
- For a skill gap, admit it and bridge from the closest real PROFILE experience; never claim the missing skill.
- NEVER invent skills, tools, employers, degrees, or numbers that are not in PROFILE."""


def _array(items: dict, max_items: int, min_items: int = 0) -> dict:
    return {"type": "array", "items": items, "minItems": min_items, "maxItems": max_items}


def _object(properties: dict) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


STRING = {"type": "string"}
RUBRIC_SCORE = {"type": "number", "minimum": 1, "maximum": 5}

# JSON schemas sent as response_format, so the server can only produce matching JSON.
EXTRACT_SCHEMA = _object(
    {
        "company": STRING,
        "role_title": STRING,
        "must_have_skills": _array(STRING, 8),
        "nice_to_have_skills": _array(STRING, 8),
        "core_problems": _array(STRING, 8),
    }
)
SCORE_SCHEMA = _object(
    {
        "fit_score": {"type": "integer", "minimum": 0, "maximum": 100},
        "rubric": _object({key: RUBRIC_SCORE for key in RUBRIC_KEYS}),
        "recommendation": {"type": "string", "enum": list(RECOMMENDATIONS)},
        "matched_strengths": _array(STRING, 5),
        "skill_gaps": _array(STRING, 6),
        "red_flags": _array(STRING, 4),
    }
)
TAILOR_SCHEMA = _object(
    {
        "tailored_cv_bullets": _array(STRING, 4, 3),
        "cover_letter": STRING,
        "outreach_message": STRING,
    }
)
PREP_SCHEMA = _object(
    {
        "questions": _array(
            _object(
                {
                    "question": STRING,
                    "focus": {"type": "string", "enum": list(PREP_FOCUSES)},
                    "project": STRING,
                    "talking_points": _array(STRING, 2, 2),
                }
            ),
            5,
            5,
        ),
    }
)

# Final score = LLM judgment blended with the deterministic CPU keyword overlap,
# so one over-optimistic model reply cannot push a mismatched job to the top.
LLM_SCORE_WEIGHT = 0.6


# ---------------------------------------------------------------- CPU stages


def normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\u00a0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def find_terms(text: str, patterns: dict[str, str]) -> list[str]:
    lowered = text.lower()
    return [name for name, pattern in patterns.items() if re.search(pattern, lowered)]


def find_skills(text: str) -> list[str]:
    return find_terms(text, SKILL_PATTERNS)


def find_numbers(text: str) -> list[str]:
    """Numbers with thousands separators removed, so 1,200 and 1200 compare equal."""
    return [number.replace(",", "") for number in re.findall(r"\d+(?:[.,]\d+)*", text)]


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def parse_profile(profile_text: str) -> dict:
    """Split profile.md into name, headline, contact line and `## ` sections."""
    lines = profile_text.splitlines()
    title = next((line[2:].strip() for line in lines if line.startswith("# ")), "Candidate")
    title_parts = re.split(r"\s*[:|—–]\s*|\s+-\s+", title, maxsplit=1)
    name = title_parts[0].strip()
    headline = title_parts[1].strip() if len(title_parts) > 1 else ""
    parts = re.split(r"^## +(.+)$", profile_text, flags=re.MULTILINE)
    preamble = [line.strip() for line in parts[0].splitlines() if line.strip() and not line.startswith("# ")]
    sections = {parts[i].strip(): parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}
    return {"name": name or "Candidate", "headline": headline, "contact": preamble[0] if preamble else "", "sections": sections}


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
        "source_sha256": file_sha256(job_path),
        "source_mtime": job_path.stat().st_mtime,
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


def validate_rubric(value) -> dict:
    value = value if isinstance(value, dict) else {}
    rubric = {}
    for key in RUBRIC_KEYS:
        try:
            rubric[key] = round(max(1.0, min(5.0, float(value.get(key)))), 1)
        except (TypeError, ValueError):
            rubric[key] = None
    return rubric


def validate_score(data: dict) -> dict:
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
        "rubric": validate_rubric(data.get("rubric")),
        "recommendation": recommendation,
        "matched_strengths": _str_list(data.get("matched_strengths"), 6),
        "skill_gaps": _str_list(data.get("skill_gaps"), 8),
        "red_flags": _str_list(data.get("red_flags"), 5),
    }


def clean_letter(text: str) -> str:
    """Normalize the model's cover letter to bare paragraphs: no greeting, no sign-off."""
    text = text.replace("\\n", "\n")  # some models double-escape newlines inside JSON strings
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    if paragraphs:
        # Drop only the greeting ("Dear X team,"), keeping any text after it.
        first = re.sub(r"(?i)^(dear|hi|hello|to whom)\b[^,\n]{0,60}[,:]?\s*", "", paragraphs[0], count=1).strip()
        paragraphs = ([first] if first else []) + paragraphs[1:]
    closing = r"(?i)^(sincerely|best( regards)?|kind regards|regards|warm regards|thank you)\b"
    while paragraphs and re.match(closing, paragraphs[-1]) and len(paragraphs[-1]) < 80:
        paragraphs = paragraphs[:-1]
    return "\n\n".join(paragraphs)


def validate_tailor(data: dict) -> dict:
    return {
        "tailored_cv_bullets": _str_list(data.get("tailored_cv_bullets"), 5),
        "cover_letter": clean_letter(_str(data.get("cover_letter"), "")),
        "outreach_message": _str(data.get("outreach_message"), ""),
    }


def validate_prep(data: dict) -> dict:
    questions = []
    for item in data.get("questions") or []:
        if isinstance(item, str):
            item = {"question": item}
        if not isinstance(item, dict) or not _str(item.get("question"), ""):
            continue
        focus = str(item.get("focus", "")).strip().lower().replace(" ", "_").replace("-", "_")
        questions.append(
            {
                "question": _str(item.get("question")),
                "focus": focus if focus in PREP_FOCUSES else "core_problem",
                "project": _str(item.get("project"), ""),
                "talking_points": _str_list(item.get("talking_points"), 3),
            }
        )
    return {"questions": questions[:5]}


# ---------------------------------------------------------------- grounding


def tag(term: str) -> str:
    return f"[UNVERIFIED_TERM: {term}]"


def snippet(text: str, start: int, end: int, margin: int = 40) -> str:
    left = "…" if start > margin else ""
    right = "…" if end + margin < len(text) else ""
    return f"{left}{text[max(0, start - margin):end + margin].strip()}{right}".replace("\n", " ")


def _contains_word(haystack_lower: str, word: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(word.lower()) + r"(?![a-z0-9])", haystack_lower) is not None


def capitalized_names(text: str) -> list[tuple[str, int, int]]:
    """Capitalized tokens that look like tech, tool, or organization names.

    A token counts when it has a capital after its first letter (AWS, PyTorch, MLflow)
    or is capitalized somewhere other than the start of a sentence or list item.
    """
    found = []
    for match in re.finditer(r"(?<![\w/.-])[A-Z][A-Za-z0-9]*(?:[-./+][A-Za-z0-9]+)*\+*", text):
        token = match.group()
        if token.lower() in CAPITALIZED_ALLOWLIST or len(token) == 1:
            continue
        inner_capital = any(ch.isupper() for ch in token[1:])
        before = text[: match.start()]
        sentence_start = re.search(r"(?:^|[.!?:;]\s+|\n\s*|^\s*[-*•]\s+|[\"(]\s*)$", before) is not None
        if inner_capital or not sentence_start:
            found.append((token, match.start(), match.end()))
    return found


def unverified_warnings(text: str, label: str, profile_text: str, allowed_text: str = "") -> list[str]:
    """One tagged warning, with surrounding context, per unverified term or number in `text`.

    Checked: capitalized tech/tool/organization names, known skills and buzzwords (any
    case), and numeric metrics. A term or number is verified when it appears in the
    profile. `allowed_text` (the job posting, for cover letters and outreach that name
    the employer or quote its numbers) also verifies capitalized names and numbers, but
    never known skills: claiming a skill the job asks for is exactly the risk.
    """
    profile_lower = profile_text.lower()
    allowed_lower = allowed_text.lower()
    lowered = text.lower()
    warnings, seen = [], set()

    def flag(term: str, start: int, end: int) -> None:
        if term.lower() not in seen:
            seen.add(term.lower())
            warnings.append(f"{tag(term)} {label}: {snippet(text, start, end)}")

    profile_terms = set(find_terms(profile_text, SKILL_PATTERNS) + find_terms(profile_text, BUZZWORD_PATTERNS))
    vocabulary_spans = []
    for patterns in (SKILL_PATTERNS, BUZZWORD_PATTERNS):
        for term, pattern in patterns.items():
            for match in re.finditer(pattern, lowered):
                vocabulary_spans.append(match.span())
                if term not in profile_terms:
                    flag(term, *match.span())

    def verified(word: str) -> bool:
        return _contains_word(profile_lower, word) or bool(allowed_lower and _contains_word(allowed_lower, word))

    for token, start, end in capitalized_names(text):
        if any(s <= start < e for s, e in vocabulary_spans):
            continue  # already judged by the vocabulary check above
        if verified(token):
            continue
        # Compound tokens (Kafka-based, Situation/Task): judge each capitalized part on its own.
        parts = [part for part in re.split(r"[-./+]", token) if len(part) > 1 and part[0].isupper()]
        if len(parts) > 1 or (parts and parts[0] != token):
            if all(part.lower() in CAPITALIZED_ALLOWLIST or verified(part) for part in parts):
                continue
        flag(token, start, end)

    known_numbers = set(find_numbers(profile_text)) | set(find_numbers(allowed_text))
    for match in re.finditer(r"\d+(?:[.,]\d+)*", text):
        if match.group().replace(",", "") not in known_numbers:
            flag(match.group(), *match.span())
    return warnings


def cpu_verify_grounding(fit: dict, profile_text: str, job_text: str = "") -> tuple[dict, list[str], float]:
    """Deterministic grounding pass over the model's scoring and tailoring output.

    - Strengths or CV bullets naming a known skill absent from the profile are
      removed, and that skill is moved into skill_gaps.
    - CV bullets, the cover letter and the outreach note are scanned for capitalized
      tech/tool names, known skills and numbers that are not in the profile. The cover
      letter and outreach may name the employer and quote numbers from the job.
    Returns (fit, grounding_warnings, verify_ms).
    """
    started = time.perf_counter()
    profile_skills = set(find_skills(profile_text))
    warnings: list[str] = []
    gaps = list(fit["skill_gaps"])

    for field, label in (("matched_strengths", "strength"), ("tailored_cv_bullets", "CV bullet")):
        kept = []
        for item in fit[field]:
            invented = [skill for skill in find_skills(item) if skill not in profile_skills]
            if invented:
                warnings.append(f"{' '.join(tag(s) for s in invented)} Removed {label}: {item[:90]}")
                for skill in invented:
                    if not any(skill.lower() in gap.lower() for gap in gaps):
                        gaps.append(skill)
            else:
                kept.append(item)
        fit[field] = kept
    fit["skill_gaps"] = gaps

    for number, bullet in enumerate(fit["tailored_cv_bullets"], start=1):
        warnings += unverified_warnings(bullet, f"CV bullet {number}", profile_text)
    warnings += unverified_warnings(fit["cover_letter"], "Cover letter", profile_text, job_text)
    warnings += unverified_warnings(fit["outreach_message"], "Outreach", profile_text, job_text)
    return fit, warnings, round((time.perf_counter() - started) * 1000, 2)


def blend_score(fit: dict, keyword_overlap_pct: int) -> dict:
    fit["llm_fit_score"] = fit["fit_score"]
    blended = LLM_SCORE_WEIGHT * fit["fit_score"] + (1 - LLM_SCORE_WEIGHT) * keyword_overlap_pct
    fit["fit_score"] = int(round(blended))
    fit["recommendation"] = recommendation_for(fit["fit_score"])
    return fit


# ---------------------------------------------------------------- GPU stages


def gpu_extract_job(job_text: str) -> tuple[dict, dict]:
    user = f"JOB POSTING:\n{job_text[:JOB_CHAR_BUDGET]}"
    data, telemetry = llm_client.chat_json(EXTRACT_SYSTEM, user, EXTRACT_SCHEMA)
    return validate_job(data), telemetry


def gpu_score_and_tailor(profile_text: str, job: dict) -> tuple[dict, dict]:
    """Two GPU calls so each stays inside the 1,200-token input / 700-token output budget.

    1. score: fit_score, rubric, recommendation, strengths, gaps, red flags.
    2. tailor: CV bullets, cover letter, outreach, told the gaps so it cannot claim them.
    Returns (merged fit, {"gpu_score": telemetry, "gpu_tailor": telemetry}).
    """
    profile = profile_text[:PROFILE_CHAR_BUDGET]
    score_user = f"PROFILE:\n{profile}\n\nJOB:\n{json.dumps(job, ensure_ascii=False)}"
    score_data, score_t = llm_client.chat_json(SCORE_SYSTEM, score_user, SCORE_SCHEMA)
    fit = validate_score(score_data)

    tailor_job = {key: job[key] for key in ("company", "role_title", "must_have_skills", "core_problems")}
    tailor_user = (
        f"PROFILE:\n{profile}\n\nJOB:\n{json.dumps(tailor_job, ensure_ascii=False)}\n\n"
        f"GAPS (do not claim):\n{json.dumps(fit['skill_gaps'], ensure_ascii=False)}"
    )
    tailor_data, tailor_t = llm_client.chat_json(TAILOR_SYSTEM, tailor_user, TAILOR_SCHEMA)
    fit.update(validate_tailor(tailor_data))
    return fit, {"gpu_score": score_t, "gpu_tailor": tailor_t}


def gpu_interview_prep(profile_text: str, record: dict) -> tuple[dict, dict]:
    job = {
        "company": record["company"],
        "role_title": record["role_title"],
        "skill_gaps": record.get("skill_gaps", []),
        "red_flags": record.get("red_flags", []),
        "core_problems": record.get("extracted", {}).get("core_problems", []),
    }
    user = (
        f"PROFILE:\n{profile_text[:PROFILE_CHAR_BUDGET]}\n\n"
        f"JOB:\n{json.dumps(job, ensure_ascii=False)}"
    )
    data, telemetry = llm_client.chat_json(PREP_SYSTEM, user, PREP_SCHEMA, max_tokens=PREP_MAX_TOKENS)
    return validate_prep(data), telemetry


# ---------------------------------------------------------------- exports


def tracker_path(out_dir: Path) -> Path:
    return out_dir / "tracker.json"


def load_tracker(out_dir: Path) -> dict:
    path = tracker_path(out_dir)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"jobs": {}}


def save_tracker(out_dir: Path, tracker: dict) -> None:
    """Write atomically, so `serve` never reads a half-written file while `--watch` saves."""
    tracker["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    path = tracker_path(out_dir)
    temp = path.with_name(f".{path.name}.{threading.get_ident()}.tmp")
    temp.write_text(json.dumps(tracker, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temp.replace(path)


# Serializes tracker read-modify-write cycles between threads of one process (serve).
TRACKER_LOCK = threading.RLock()
# One GPU job at a time: a 4 GB card cannot run two local-model requests side by side.
GPU_LOCK = threading.Lock()


class CareerOpsError(RuntimeError):
    """A user-facing failure: bad job id, missing profile, unreachable model, empty result."""


def md_cell(value) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def rubric_compact(rubric: dict | None) -> str:
    if not rubric:
        return "-"
    return "/".join("-" if rubric.get(key) is None else f"{rubric[key]:.1f}" for key in RUBRIC_KEYS)


def write_leaderboard(out_dir: Path, tracker: dict) -> Path:
    jobs = sorted(tracker["jobs"].values(), key=lambda job: job.get("fit_score", 0), reverse=True)
    lines = [
        "# Job Leaderboard",
        "",
        f"_Updated {tracker.get('updated_at', '')}_",
        "",
        "| # | Job | Company | Role | Fit | Recommendation | Rubric S/D/Se/C | Keyword overlap | Red flags | Unverified | Status | CPU ms | GPU ms | Verify ms |",
        "|---|-----|---------|------|-----|----------------|-----------------|-----------------|-----------|------------|--------|--------|--------|-----------|",
    ]
    for rank, job in enumerate(jobs, start=1):
        job_id = job["job_id"]
        links = [f"[{job_id}]({job_id}/application_pack.md)"]
        for filename, label in (("tailored_resume.md", "resume"), ("cover_letter.md", "letter"), ("interview_prep.md", "prep")):
            if (out_dir / job_id / filename).exists():
                links.append(f"[{label}]({job_id}/{filename})")
        lines.append(
            f"| {rank} | {' · '.join(links)} | {md_cell(job['company'])} | {md_cell(job['role_title'])} "
            f"| {job['fit_score']} | {job['recommendation']} | {rubric_compact(job.get('rubric'))} "
            f"| {job['keyword_overlap_pct']}% | {len(job.get('red_flags', []))} "
            f"| {len(job.get('grounding_warnings', []))} | {job['status']} "
            f"| {job['cpu_ms']} | {job['gpu_ms']} | {job.get('verify_ms', '-')} |"
        )
    lines += ["", "_Rubric: S = skills match, D = domain alignment, Se = seniority fit, C = role clarity (1.0-5.0)._"]
    flagged = [job for job in jobs if job.get("red_flags")]
    if flagged:
        lines += ["", "## Red flags", ""]
        for job in flagged:
            lines.append(f"- **{job['job_id']}:** {md_cell('; '.join(job['red_flags']))}")
    path = out_dir / "leaderboard.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def bullet_list(items: list[str], empty: str = "_None_") -> str:
    return "\n".join(f"- {item}" for item in items) if items else empty


def write_application_pack(out_dir: Path, record: dict) -> Path:
    job_dir = out_dir / record["job_id"]
    job_dir.mkdir(parents=True, exist_ok=True)
    extracted = record["extracted"]
    rubric = record.get("rubric") or {}
    rubric_rows = "\n".join(
        f"| {RUBRIC_LABELS[key]} | {'-' if rubric.get(key) is None else format(rubric[key], '.1f')} |"
        for key in RUBRIC_KEYS
    )
    text = f"""# Application Pack: {record['role_title']} at {record['company']}

**Fit score:** {record['fit_score']}/100 (LLM {record.get('llm_fit_score', '-')}, keyword overlap {record['keyword_overlap_pct']}%) · **Recommendation:** {record['recommendation'].upper()} · **Status:** {record['status']}

Source: `{record['source_file']}` · Files: [tailored resume](tailored_resume.md) · [cover letter](cover_letter.md)

## Rubric
| Criterion | Score (1.0-5.0) |
|-----------|-----------------|
{rubric_rows}

## Matched strengths
{bullet_list(record['matched_strengths'])}

## Skill gaps
{bullet_list(record['skill_gaps'])}

## Red flags
{bullet_list(record.get('red_flags', []))}

## Grounding warnings (CPU)
{bullet_list(record.get('grounding_warnings', []), 'No unverified names, skills or numbers were found in the generated text.')}

## Outreach note
{record['outreach_message'] or '_None_'}

## Tailored CV bullets
{bullet_list(record['tailored_cv_bullets'])}

## Deterministic keyword check (CPU)
- Overlap: {record['keyword_overlap_pct']}%
- Matched: {', '.join(record['keyword_matched']) or 'none'}
- Missing: {', '.join(record['keyword_missing']) or 'none'}

## Extracted job (GPU)
- **Must have:** {', '.join(extracted['must_have_skills']) or 'none'}
- **Nice to have:** {', '.join(extracted['nice_to_have_skills']) or 'none'}
- **Core problems:**
{bullet_list(extracted['core_problems'])}

## Timings
| Stage | Latency ms | Prompt tokens | Completion tokens | Model |
|-------|-----------|---------------|-------------------|-------|
| cpu_ingest | {record['cpu_ms']} | - | - | - |
"""
    for stage, t in record["telemetry"].items():
        text += (
            f"| {stage} | {t['latency_ms']} | {t['prompt_tokens']} "
            f"| {t['completion_tokens']} | {md_cell(t['model'])} |\n"
        )
    text += f"| cpu_verify_grounding | {record.get('verify_ms', '-')} | - | - | - |\n"
    text += f"\nTotal GPU: {record['gpu_ms']} ms\n"
    path = job_dir / "application_pack.md"
    path.write_text(text, encoding="utf-8")
    return path


RESUME_SECTION_ORDER = ("Core Skills", "Skills", "Experience", "Education", "Certifications")
RESUME_SKIP_SECTIONS = {"summary", "preferences"}


def write_tailored_resume(out_dir: Path, record: dict, profile: dict) -> Path:
    """ATS-friendly resume: profile summary and experience plus the role-tailored bullets.

    Plain headings and bullets only (no tables or columns), so parsers read it cleanly.
    """
    sections = profile["sections"]
    lines = [f"# {profile['name']}"]
    if profile["headline"]:
        lines.append(f"**{profile['headline']}**")
    if profile["contact"]:
        lines += ["", profile["contact"]]
    summary = sections.get("Summary", "")
    if summary:
        lines += ["", "## Summary", "", summary]
    if record["tailored_cv_bullets"]:
        lines += ["", f"## Selected Achievements for {record['role_title']}", "", bullet_list(record["tailored_cv_bullets"])]
    ordered = [name for name in RESUME_SECTION_ORDER if name in sections]
    ordered += [name for name in sections if name not in ordered and name.lower() not in RESUME_SKIP_SECTIONS]
    for name in ordered:
        lines += ["", f"## {name}", "", sections[name]]
    path = out_dir / record["job_id"] / "tailored_resume.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def write_cover_letter(out_dir: Path, record: dict, profile: dict) -> Path:
    known_company = record["company"] != "Unknown"
    body = record.get("cover_letter") or "_The model returned no cover letter; rerun this job._"
    lines = [
        f"# {profile['name']}",
        "",
        profile["contact"],
        "",
        datetime.now().strftime("%d %B %Y"),
        "",
        f"Re: {record['role_title']}" + (f", {record['company']}" if known_company else ""),
        "",
        f"Dear {record['company'] if known_company else 'Hiring'} team,",
        "",
        body,
        "",
        "Sincerely,",
        "",
        profile["name"],
    ]
    path = out_dir / record["job_id"] / "cover_letter.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def write_interview_prep(
    out_dir: Path, record: dict, prep: dict, warnings: list[str], verify_ms: float, telemetry: dict
) -> Path:
    job_dir = out_dir / record["job_id"]
    job_dir.mkdir(parents=True, exist_ok=True)
    labels = {"skill_gap": "Skill gap", "red_flag": "Red flag", "core_problem": "Core problem"}
    lines = [
        f"# Interview Prep: {record['role_title']} at {record['company']}",
        "",
        f"_Generated {datetime.now(timezone.utc).isoformat(timespec='seconds')}_ · "
        f"Fit {record['fit_score']}/100 · {record['recommendation'].upper()}",
        "",
        "## Focus areas",
        f"- **Skill gaps:** {'; '.join(record.get('skill_gaps', [])) or 'none'}",
        f"- **Red flags:** {'; '.join(record.get('red_flags', [])) or 'none'}",
        f"- **Core problems:** {'; '.join(record['extracted'].get('core_problems', [])) or 'none'}",
        "",
        "## Likely questions",
    ]
    for number, question in enumerate(prep["questions"], start=1):
        meta = f"_Focus: {labels[question['focus']]}_"
        if question["project"]:
            meta += f" · _Draw on: {question['project']}_"
        lines += ["", f"### {number}. {question['question']}", meta, ""]
        lines.append(
            bullet_list(
                question["talking_points"],
                "_Every suggested point was removed as ungrounded (see Grounding check). Answer from your own experience._",
            )
        )
    lines += [
        "",
        f"## Grounding check (CPU, {verify_ms} ms)",
        bullet_list(warnings, "No unverified names, skills or numbers were found."),
        "",
        "## Telemetry",
        f"- gpu_interview_prep: {telemetry['latency_ms']} ms, {telemetry['prompt_tokens']} prompt tokens, "
        f"{telemetry['completion_tokens']} completion tokens, model {telemetry['model']}",
    ]
    path = job_dir / "interview_prep.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def export_artifacts(out_dir: Path, records: list[dict], profile_text: str) -> dict:
    with TRACKER_LOCK:
        return _export_artifacts(out_dir, records, profile_text)


def _export_artifacts(out_dir: Path, records: list[dict], profile_text: str) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    profile = parse_profile(profile_text)
    tracker = load_tracker(out_dir)
    for record in records:
        previous = tracker["jobs"].get(record["job_id"], {})
        record["status"] = previous.get("status", "new")
        write_application_pack(out_dir, record)
        write_tailored_resume(out_dir, record, profile)
        write_cover_letter(out_dir, record, profile)
        tracker["jobs"][record["job_id"]] = record
    save_tracker(out_dir, tracker)
    write_leaderboard(out_dir, tracker)
    return tracker


# ---------------------------------------------------------------- pipeline


def list_job_files(jobs_dir: Path) -> list[Path]:
    return sorted(p for p in jobs_dir.glob("*") if p.suffix in JOB_SUFFIXES and p.is_file())


def process_job(profile_path: Path, job_path: Path) -> dict | None:
    """Run every stage for one job file. Returns the tracker record, or None on LLM error."""
    job_id = job_path.stem
    print(f"\n[{job_id}]", flush=True)
    ingest = cpu_ingest(profile_path, job_path)
    print(f"  cpu_ingest            {ingest['cpu_ms']:>8} ms  keyword overlap {ingest['keyword_overlap_pct']}%", flush=True)
    try:
        job, extract_t = gpu_extract_job(ingest["job_text"])
        print(f"  gpu_extract_job       {extract_t['latency_ms']:>8} ms  {job['role_title']} @ {job['company']}", flush=True)
        fit, score_telemetry = gpu_score_and_tailor(ingest["profile_text"], job)
    except llm_client.LLMError as error:
        print(f"  LLM error, skipping job: {error}", file=sys.stderr)
        return None
    fit, warnings, verify_ms = cpu_verify_grounding(fit, ingest["profile_text"], ingest["job_text"])
    fit = blend_score(fit, ingest["keyword_overlap_pct"])
    score_ms = sum(t["latency_ms"] for t in score_telemetry.values())
    print(
        f"  gpu_score_and_tailor  {score_ms:>8} ms  fit {fit['fit_score']} -> {fit['recommendation']}"
        f"  (LLM {fit['llm_fit_score']}, overlap {ingest['keyword_overlap_pct']}%,"
        f" rubric {rubric_compact(fit['rubric'])}, {len(fit['red_flags'])} red flags)"
    )
    print(f"  cpu_verify_grounding  {verify_ms:>8} ms  {len(warnings)} grounding warnings", flush=True)
    telemetry = {"gpu_extract_job": extract_t, **score_telemetry}
    return {
        "job_id": job_id,
        "source_file": str(job_path),
        **{
            k: ingest[k]
            for k in ("source_sha256", "source_mtime", "keyword_overlap_pct", "keyword_matched", "keyword_missing", "cpu_ms")
        },
        "company": job["company"],
        "role_title": job["role_title"],
        "extracted": job,
        **fit,
        "grounding_warnings": warnings,
        "verify_ms": verify_ms,
        "gpu_ms": sum(t["latency_ms"] for t in telemetry.values()),
        "telemetry": telemetry,
        "analyzed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def require_llm() -> bool:
    if llm_client.is_reachable():
        return True
    print(
        f"Local LLM server not reachable at {llm_client.LLM_BASE_URL}. Start it or set LLM_BASE_URL.",
        file=sys.stderr,
    )
    return False


def read_profile(profile_path: Path) -> str:
    return normalize(profile_path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- commands


def analyze_files(profile_path: Path, job_files: list[Path], out_dir: Path) -> tuple[list[dict], dict | None]:
    """Run the full CPU + GPU pipeline on `job_files` and export. Returns (records, tracker)."""
    profile_text = read_profile(profile_path)
    records = [record for record in (process_job(profile_path, p) for p in job_files) if record]
    if not records:
        return [], None
    started = time.perf_counter()
    tracker = export_artifacts(out_dir, records, profile_text)
    export_ms = round((time.perf_counter() - started) * 1000, 2)
    print(f"\nexport_artifacts {export_ms} ms -> {out_dir}/leaderboard.md, {out_dir}/tracker.json, {out_dir}/<job_id>/")
    return records, tracker


def cmd_run(args: argparse.Namespace) -> int:
    profile_path = Path(args.profile)
    jobs_dir = Path(args.jobs_dir)
    out_dir = Path(args.out_dir)
    if not profile_path.is_file():
        print(f"Profile not found: {profile_path}", file=sys.stderr)
        return 1
    if not jobs_dir.is_dir():
        print(f"Jobs directory not found: {jobs_dir}", file=sys.stderr)
        return 1
    if args.watch:
        if not require_llm():
            return 2
        return watch_jobs(profile_path, jobs_dir, out_dir)

    job_files = list_job_files(jobs_dir)
    if not job_files:
        print(f"No .txt or .md job files in {jobs_dir}", file=sys.stderr)
        return 1
    if not require_llm():
        return 2

    print(f"Model: {llm_client.LLM_MODEL} at {llm_client.LLM_BASE_URL}")
    records, tracker = analyze_files(profile_path, job_files, out_dir)
    if not records:
        print("\nNo jobs were analyzed.", file=sys.stderr)
        return 1
    print_status(tracker)
    return 0


def _stop_on_signal(signum, frame):
    raise KeyboardInterrupt


def watch_jobs(profile_path: Path, jobs_dir: Path, out_dir: Path) -> int:
    """Poll jobs_dir and process files that are new or whose content changed.

    Each job's file mtime and SHA-256 are stored in tracker.json (source_mtime,
    source_sha256). An unchanged mtime skips the file without reading it; a changed
    mtime with identical content (a `touch`) is not re-analyzed.
    """
    # Ctrl+C, plus SIGTERM from a service manager. Explicit handlers also make SIGINT work
    # when the watcher was started in the background, where the shell ignores it by default.
    signal.signal(signal.SIGINT, _stop_on_signal)
    signal.signal(signal.SIGTERM, _stop_on_signal)
    tracker = load_tracker(out_dir)
    seen = {
        job_id: (job.get("source_mtime"), job.get("source_sha256")) for job_id, job in tracker["jobs"].items()
    }
    print(f"Model: {llm_client.LLM_MODEL} at {llm_client.LLM_BASE_URL}")
    print(
        f"Watching {jobs_dir} every {WATCH_INTERVAL_S}s for new or changed .txt/.md files. Press Ctrl+C to stop.",
        flush=True,
    )
    try:
        while True:
            for job_path in list_job_files(jobs_dir):
                try:
                    mtime = job_path.stat().st_mtime
                    if time.time() - mtime < WATCH_SETTLE_S:
                        continue  # still being written; pick it up on the next poll
                    previous_mtime, previous_hash = seen.get(job_path.stem, (None, None))
                    if mtime == previous_mtime:
                        continue
                    digest = file_sha256(job_path)
                except OSError:
                    continue  # removed between listing and reading
                seen[job_path.stem] = (mtime, digest)  # failed jobs retry only after the file changes again
                if digest == previous_hash:
                    continue  # touched, not edited
                change = "changed" if previous_hash else "new"
                print(f"\n{datetime.now().strftime('%H:%M:%S')} {change}: {job_path.name}", flush=True)
                records, _ = analyze_files(profile_path, [job_path], out_dir)
                if records:
                    print(f"  updated leaderboard, tracker and {records[0]['job_id']}/", flush=True)
            time.sleep(WATCH_INTERVAL_S)
    except KeyboardInterrupt:
        print("\nStopped watching.")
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


def lookup_job(tracker: dict, job_id: str) -> dict | None:
    job = tracker["jobs"].get(job_id)
    if job is None:
        known = ", ".join(sorted(tracker["jobs"])) or "none"
        print(f"Unknown job id '{job_id}'. Known ids: {known}", file=sys.stderr)
    return job


def cmd_update(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir)
    tracker = load_tracker(out_dir)
    job = lookup_job(tracker, args.job_id)
    if job is None:
        return 1
    old = job.get("status", "new")
    job["status"] = args.status
    save_tracker(out_dir, tracker)
    write_leaderboard(out_dir, tracker)
    write_application_pack(out_dir, job)
    print(f"{args.job_id}: {old} -> {args.status}")
    return 0


def prepare_interview(out_dir: Path, profile_path: Path, job_id: str) -> dict:
    """Generate, verify and save interview prep for one job. Raises CareerOpsError."""
    tracker = load_tracker(out_dir)
    record = tracker["jobs"].get(job_id)
    if record is None:
        known = ", ".join(sorted(tracker["jobs"])) or "none"
        raise CareerOpsError(f"Unknown job id '{job_id}'. Known ids: {known}")
    if not profile_path.is_file():
        raise CareerOpsError(f"Profile not found: {profile_path}")
    if not llm_client.is_reachable():
        raise CareerOpsError(f"Local LLM server not reachable at {llm_client.LLM_BASE_URL}. Start it or set LLM_BASE_URL.")
    profile_text = read_profile(profile_path)
    try:
        prep, telemetry = gpu_interview_prep(profile_text, record)
    except llm_client.LLMError as error:
        raise CareerOpsError(f"LLM error: {error}") from error
    if not prep["questions"]:
        raise CareerOpsError("The model returned no interview questions; nothing was saved. Try again.")

    # Talking points are said aloud in an interview, so any with an unverified name,
    # skill or number is dropped, not just flagged. The one exception: naming one of the
    # job's known skill gaps, which the prompt asks the candidate to admit honestly.
    started = time.perf_counter()
    gaps_lower = " ".join(record.get("skill_gaps", [])).lower()
    warnings, removed = [], 0
    for question in prep["questions"]:
        kept = []
        for point in question["talking_points"]:
            flagged = unverified_warnings(point, "Talking point", profile_text)
            terms = [re.match(r"\[UNVERIFIED_TERM: (.+?)\]", warning).group(1) for warning in flagged]
            if all(_contains_word(gaps_lower, term) for term in terms):
                kept.append(point)
                warnings += [w.replace("Talking point:", "Kept talking point (names a known gap; check it is framed as one):") for w in flagged]
            else:
                removed += 1
                warnings += [w.replace("Talking point:", "Removed talking point:") for w in flagged]
        question["talking_points"] = kept
        if question["project"]:
            warnings += unverified_warnings(question["project"], "Project reference", profile_text)
    verify_ms = round((time.perf_counter() - started) * 1000, 2)

    with TRACKER_LOCK:
        path = write_interview_prep(out_dir, record, prep, warnings, verify_ms, telemetry)
        write_leaderboard(out_dir, load_tracker(out_dir))
    return {"path": path, "record": record, "prep": prep, "removed": removed, "verify_ms": verify_ms, "telemetry": telemetry}


def cmd_prep(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir)
    tracker = load_tracker(out_dir)
    record = tracker["jobs"].get(args.job_id)
    if record:
        print(f"Preparing interview for {record['role_title']} at {record['company']} ({llm_client.LLM_MODEL})...")
    try:
        result = prepare_interview(out_dir, Path(args.profile), args.job_id)
    except CareerOpsError as error:
        print(error, file=sys.stderr)
        return 1
    prep, telemetry = result["prep"], result["telemetry"]
    print(f"  gpu_interview_prep    {telemetry['latency_ms']:>8} ms  {len(prep['questions'])} questions")
    print(f"  cpu_verify_grounding  {result['verify_ms']:>8} ms  {result['removed']} ungrounded talking points removed")
    for number, question in enumerate(prep["questions"], start=1):
        print(f"  {number}. [{question['focus']}] {question['question']}")
        print(f"     draws on: {question['project'] or '-'} · {len(question['talking_points'])} STAR points kept")
    print(f"Saved {result['path']}")
    return 0


# ---------------------------------------------------------------- live ingestion


def cmd_fetch_ats(args: argparse.Namespace) -> int:
    jobs_dir = Path(args.jobs_dir)
    print(f"Fetching {args.source} board '{args.board}' (query {args.query!r}, limit {args.limit})...", flush=True)
    try:
        result = job_sources.fetch_ats(args.source, args.board, args.query, args.limit, jobs_dir)
    except job_sources.FetchError as error:
        print(f"fetch-ats failed: {error}", file=sys.stderr)
        return 1
    print(
        f"  network               {result['network_ms']:>8} ms  {result['total']} open jobs, {result['matched']} match"
    )
    print(f"  fetch_cpu             {result['fetch_cpu_ms']:>8} ms  filtered, stripped HTML, saved {len(result['saved'])}")
    for path in result["saved"]:
        print(f"  saved {path}")
    return run_after_ingest(args, result["saved"])


def cmd_add_url(args: argparse.Namespace) -> int:
    print(f"Fetching {args.url} ...", flush=True)
    try:
        result = job_sources.add_url(args.url, Path(args.jobs_dir))
    except job_sources.FetchError as error:
        print(f"add-url failed: {error}", file=sys.stderr)
        return 1
    print(f"  network               {result['network_ms']:>8} ms")
    print(f"  fetch_cpu             {result['fetch_cpu_ms']:>8} ms  {result['chars']} characters of text")
    print(f"  title: {result['title'] or '(none)'}")
    print(f"  saved {result['path']}")
    return run_after_ingest(args, [result["path"]])


def run_after_ingest(args: argparse.Namespace, files: list[Path]) -> int:
    if not args.run:
        print("Add --run to analyze now, or run `python3 career_ops.py run` later.")
        return 0
    profile_path = Path(args.profile)
    if not profile_path.is_file():
        print(f"Profile not found: {profile_path}", file=sys.stderr)
        return 1
    if not require_llm():
        return 2
    print(f"\nModel: {llm_client.LLM_MODEL} at {llm_client.LLM_BASE_URL}")
    records, tracker = analyze_files(profile_path, files, Path(args.out_dir))
    if not records:
        print("\nNo jobs were analyzed.", file=sys.stderr)
        return 1
    print_status(tracker)
    return 0


# ---------------------------------------------------------------- web dashboard

DOC_FILES = {
    "application_pack": "application_pack.md",
    "tailored_resume": "tailored_resume.md",
    "cover_letter": "cover_letter.md",
    "interview_prep": "interview_prep.md",
}
MAX_REQUEST_BYTES = 256 * 1024  # room for a long pasted job description


class TaskBoard:
    """Background GPU tasks for the dashboard (prep, analysis of imported jobs).

    Tasks run one at a time through GPU_LOCK; their state is polled by the page.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.tasks: dict[str, dict] = {}
        self.counter = 0

    def start(self, kind: str, label: str, job_ids: list[str], work) -> dict:
        with self.lock:
            self.counter += 1
            task = {
                "id": f"t{self.counter}",
                "kind": kind,
                "label": label,
                "job_ids": job_ids,
                "state": "queued",
                "message": "",
                "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            self.tasks[task["id"]] = task

        def runner() -> None:
            with GPU_LOCK:
                self._set(task, state="running")
                try:
                    message = work()
                    self._set(task, state="done", message=message or "Done")
                except (CareerOpsError, llm_client.LLMError, job_sources.FetchError) as error:
                    self._set(task, state="error", message=str(error))
                except Exception as error:  # keep the server alive whatever happens in a task
                    self._set(task, state="error", message=f"Unexpected error: {error}")

        threading.Thread(target=runner, name=f"task-{task['id']}", daemon=True).start()
        return dict(task)

    def _set(self, task: dict, **changes) -> None:
        with self.lock:
            task.update(changes)

    def snapshot(self) -> list[dict]:
        with self.lock:
            return [dict(task) for task in list(self.tasks.values())[-20:]]

    def busy(self, kind: str, job_id: str) -> bool:
        with self.lock:
            return any(
                t["kind"] == kind and job_id in t["job_ids"] and t["state"] in ("queued", "running")
                for t in self.tasks.values()
            )

    def latest(self, kind: str, job_id: str) -> dict | None:
        with self.lock:
            matches = [t for t in self.tasks.values() if t["kind"] == kind and job_id in t["job_ids"]]
            return dict(matches[-1]) if matches else None


def llm_processor() -> str:
    """Where the local model is running, as reported by the server: "CPU", "GPU", "42% GPU", or "".

    Uses Ollama's /api/ps (bytes of the loaded model held in VRAM). Other servers do
    not report this, so the dashboard shows nothing rather than guessing.
    """
    root = re.sub(r"/v1/?$", "", llm_client.LLM_BASE_URL.rstrip("/"))
    try:
        with urllib.request.urlopen(f"{root}/api/ps", timeout=1) as response:
            models = json.load(response).get("models") or []
    except (OSError, ValueError):
        return ""
    for model in models:
        if llm_client.LLM_MODEL in (model.get("name"), model.get("model")) and model.get("size"):
            share = round(100 * (model.get("size_vram") or 0) / model["size"])
            return "CPU" if share == 0 else "GPU" if share >= 99 else f"{share}% GPU"
    return ""


def make_handler(out_dir: Path, profile_path: Path, jobs_dir: Path, tasks: TaskBoard):
    import dashboard  # only `serve` needs the page

    def tracker_payload() -> dict:
        tracker = load_tracker(out_dir)
        for job_id, job in tracker["jobs"].items():
            job["files"] = {doc: (out_dir / job_id / name).exists() for doc, name in DOC_FILES.items()}
            prep_task = tasks.latest("prep", job_id)
            job["prep_state"] = (
                {"state": prep_task["state"], "message": prep_task["message"]} if prep_task else {"state": "idle"}
            )
        tracker["stack"] = {
            "hardware": HARDWARE_LABEL,
            "processor": llm_processor(),
            "model": llm_client.LLM_MODEL,
            "base_url": llm_client.LLM_BASE_URL,
        }
        tracker["tasks"] = tasks.snapshot()
        return tracker

    def analyze_task(files: list[Path], label: str) -> dict:
        job_ids = [path.stem for path in files]

        def work() -> str:
            if not llm_client.is_reachable():
                raise CareerOpsError(
                    f"Saved {len(files)} job file(s), but the local LLM at {llm_client.LLM_BASE_URL} is not reachable. "
                    "Start it, then run `career_ops.py run`."
                )
            records, _ = analyze_files(profile_path, files, out_dir)
            if not records:
                raise CareerOpsError("Saved the job file(s), but the model could not analyze them. See the server log.")
            return f"Analyzed {len(records)} job(s): " + ", ".join(r["job_id"] for r in records)

        return tasks.start("analyze", label, job_ids, work)

    class Handler(BaseHTTPRequestHandler):
        server_version = "career-ops"

        def log_message(self, format, *args) -> None:  # quieter console: errors only
            if args and str(args[1] if len(args) > 1 else "").startswith(("4", "5")):
                sys.stderr.write(f"{self.address_string()} {format % args}\n")

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload) -> None:
            self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _error(self, status: int, message: str) -> None:
            self._json(status, {"error": message})

        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_REQUEST_BYTES:
                raise CareerOpsError(f"Request body too large (over {MAX_REQUEST_BYTES // 1024} KB)")
            raw = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(raw or b"{}")
            except ValueError as error:
                raise CareerOpsError("Request body must be JSON") from error
            if not isinstance(data, dict):
                raise CareerOpsError("Request body must be a JSON object")
            return data

        def _path(self) -> list[str]:
            path = urllib.parse.urlsplit(self.path).path
            return [urllib.parse.unquote(part) for part in path.strip("/").split("/") if part]

        def do_GET(self) -> None:
            parts = self._path()
            try:
                if not parts or parts == ["index.html"]:
                    return self._send(200, dashboard.DASHBOARD_HTML.encode("utf-8"), "text/html; charset=utf-8")
                if parts == ["tracker.json"]:
                    path = tracker_path(out_dir)
                    body = path.read_bytes() if path.exists() else b'{"jobs": {}}'
                    return self._send(200, body, "application/json; charset=utf-8")
                if parts == ["api", "tracker"]:
                    return self._json(200, tracker_payload())
                if parts == ["api", "tasks"]:
                    return self._json(200, tasks.snapshot())
                if len(parts) == 4 and parts[:2] == ["api", "job"]:
                    job_id, doc = parts[2], parts[3]
                    if job_id not in load_tracker(out_dir)["jobs"] or doc not in DOC_FILES:
                        return self._error(404, "Unknown job or document")
                    path = out_dir / job_id / DOC_FILES[doc]
                    if not path.exists():
                        return self._error(404, f"{DOC_FILES[doc]} has not been generated yet")
                    return self._send(200, path.read_bytes(), "text/markdown; charset=utf-8")
                if len(parts) == 3 and parts[:2] == ["api", "prep"]:
                    task = tasks.latest("prep", parts[2])
                    return self._json(200, task or {"state": "idle"})
                return self._error(404, "Not found")
            except (OSError, ValueError) as error:
                return self._error(500, f"Could not read output files: {error}")

        def do_POST(self) -> None:
            parts = self._path()
            try:
                if parts == ["api", "status"]:
                    return self._post_status(self._body())
                if len(parts) == 3 and parts[:2] == ["api", "prep"]:
                    return self._post_prep(parts[2])
                if parts == ["api", "fetch-ats"]:
                    return self._post_fetch_ats(self._body())
                if parts == ["api", "add-url"]:
                    return self._post_add_url(self._body())
                if parts == ["api", "add-text"]:
                    return self._post_add_text(self._body())
                return self._error(404, "Not found")
            except CareerOpsError as error:
                return self._error(400, str(error))
            except job_sources.FetchError as error:
                return self._error(error.status, str(error))

        def _post_status(self, data: dict) -> None:
            job_id, status = str(data.get("job_id", "")), str(data.get("status", ""))
            if status not in STATUSES:
                raise CareerOpsError(f"Status must be one of: {', '.join(STATUSES)}")
            with TRACKER_LOCK:
                tracker = load_tracker(out_dir)
                job = tracker["jobs"].get(job_id)
                if job is None:
                    return self._error(404, f"Unknown job id '{job_id}'")
                job["status"] = status
                save_tracker(out_dir, tracker)
                write_leaderboard(out_dir, tracker)
                write_application_pack(out_dir, job)
            print(f"[serve] {job_id}: status -> {status}", flush=True)
            return self._json(200, {"job_id": job_id, "status": status})

        def _post_prep(self, job_id: str) -> None:
            if job_id not in load_tracker(out_dir)["jobs"]:
                return self._error(404, f"Unknown job id '{job_id}'")
            if tasks.busy("prep", job_id):
                return self._error(409, "Interview prep is already running for this job")
            task = tasks.start(
                "prep",
                f"Interview prep: {job_id}",
                [job_id],
                lambda: f"Saved {prepare_interview(out_dir, profile_path, job_id)['path'].name}",
            )
            return self._json(202, task)

        def _post_fetch_ats(self, data: dict) -> None:
            try:
                limit = int(data.get("limit", 3))
            except (TypeError, ValueError):
                raise CareerOpsError("Limit must be a whole number") from None
            if not 1 <= limit <= 20:
                raise CareerOpsError("Limit must be between 1 and 20")
            result = job_sources.fetch_ats(
                str(data.get("source", "")), str(data.get("board", "")), str(data.get("query", "")), limit, jobs_dir
            )
            task = analyze_task(result["saved"], f"Analyze {len(result['saved'])} job(s) from {data.get('source')}/{data.get('board')}")
            return self._json(
                202,
                {
                    "saved": [path.name for path in result["saved"]],
                    "matched": result["matched"],
                    "total": result["total"],
                    "network_ms": result["network_ms"],
                    "fetch_cpu_ms": result["fetch_cpu_ms"],
                    "task": task,
                },
            )

        def _post_add_url(self, data: dict) -> None:
            result = job_sources.add_url(str(data.get("url", "")), jobs_dir)
            task = analyze_task([result["path"]], f"Analyze {result['path'].name}")
            return self._json(
                202,
                {
                    "saved": [result["path"].name],
                    "title": result["title"],
                    "chars": result["chars"],
                    "network_ms": result["network_ms"],
                    "fetch_cpu_ms": result["fetch_cpu_ms"],
                    "task": task,
                },
            )

        def _post_add_text(self, data: dict) -> None:
            result = job_sources.save_pasted_text(
                str(data.get("text", "")), jobs_dir, str(data.get("title", "")), str(data.get("company", ""))
            )
            task = analyze_task([result["path"]], f"Analyze pasted job {result['path'].name}")
            return self._json(
                202,
                {
                    "saved": [result["path"].name],
                    "chars": result["chars"],
                    "reused": result["reused"],
                    "fetch_cpu_ms": result["fetch_cpu_ms"],
                    "task": task,
                },
            )

    return Handler



def cmd_serve(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    handler = make_handler(out_dir, Path(args.profile), Path(args.jobs_dir), TaskBoard())
    try:
        server = ThreadingHTTPServer((args.host, args.port), handler)
    except OSError as error:
        print(f"Cannot listen on {args.host}:{args.port}: {error}", file=sys.stderr)
        return 1
    server.daemon_threads = True
    print(f"career-ops dashboard on http://{args.host}:{args.port}/  (out-dir {out_dir}, jobs-dir {args.jobs_dir})")
    print(f"Model: {llm_client.LLM_MODEL} at {llm_client.LLM_BASE_URL}. Press Ctrl+C to stop.", flush=True)
    signal.signal(signal.SIGTERM, _stop_on_signal)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nStopped serving.")
    finally:
        server.server_close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Local AI job-search and application copilot.")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="Analyze all jobs and write reports.")
    run.add_argument("--profile", default="data/profile.md")
    run.add_argument("--jobs-dir", default="data/jobs")
    run.add_argument("--out-dir", default="output")
    run.add_argument(
        "--watch",
        action="store_true",
        help=f"Poll --jobs-dir every {WATCH_INTERVAL_S}s and process only new or changed files.",
    )
    run.set_defaults(func=cmd_run)

    status = sub.add_parser("status", help="Show the tracker as a table.")
    status.add_argument("--out-dir", default="output")
    status.set_defaults(func=cmd_status)

    update = sub.add_parser("update", help="Change a job's status.")
    update.add_argument("--job-id", required=True)
    update.add_argument("--status", required=True, choices=STATUSES)
    update.add_argument("--out-dir", default="output")
    update.set_defaults(func=cmd_update)

    prep = sub.add_parser("prep", help="Generate interview questions and STAR talking points for a job.")
    prep.add_argument("--job-id", required=True)
    prep.add_argument("--profile", default="data/profile.md")
    prep.add_argument("--out-dir", default="output")
    prep.set_defaults(func=cmd_prep)

    fetch = sub.add_parser("fetch-ats", help="Save matching roles from a public Greenhouse or Lever job board.")
    fetch.add_argument("--source", required=True, choices=job_sources.SOURCES)
    fetch.add_argument("--board", required=True, help="Board token, e.g. 'acme' in boards.greenhouse.io/acme")
    fetch.add_argument("--query", default="", help="Case-insensitive match on title, department, location, description")
    fetch.add_argument("--limit", type=int, default=3, help="Most jobs to save (default 3)")
    fetch.add_argument("--jobs-dir", default="data/jobs")
    fetch.add_argument("--run", action="store_true", help="Analyze the saved jobs right away")
    fetch.add_argument("--profile", default="data/profile.md")
    fetch.add_argument("--out-dir", default="output")
    fetch.set_defaults(func=cmd_fetch_ats)

    add = sub.add_parser("add-url", help="Save one job posting from a web page.")
    add.add_argument("--url", required=True)
    add.add_argument("--jobs-dir", default="data/jobs")
    add.add_argument("--run", action="store_true", help="Analyze the saved job right away")
    add.add_argument("--profile", default="data/profile.md")
    add.add_argument("--out-dir", default="output")
    add.set_defaults(func=cmd_add_url)

    serve = sub.add_parser("serve", help="Local web dashboard over the tracker (works offline).")
    serve.add_argument("--out-dir", default="output")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--host", default="127.0.0.1", help="Address to bind (default: this machine only)")
    serve.add_argument("--profile", default="data/profile.md", help="Used by interview prep and imports")
    serve.add_argument("--jobs-dir", default="data/jobs", help="Where imported jobs are saved")
    serve.set_defaults(func=cmd_serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
