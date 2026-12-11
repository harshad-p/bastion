"""Live job ingestion for career_ops, standard library only.

- Public ATS boards: Greenhouse and Lever JSON APIs.
- Any single job page: fetched and reduced to readable text with html.parser.

Every network or parsing problem raises FetchError with a message that is safe to
show a user, so the CLI and the web dashboard can report it instead of crashing.
"""

from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
FETCH_TIMEOUT_S = 15
MAX_BYTES = 5 * 1024 * 1024
MAX_SAVED_CHARS = 20_000
MIN_PAGE_TEXT_CHARS = 200
SOURCES = ("greenhouse", "lever")
ATS_URLS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{board}?mode=json",
}

SKIP_TAGS = {"script", "style", "nav", "header", "footer", "noscript", "svg", "template", "iframe"}
BLOCK_TAGS = {
    "p", "div", "br", "li", "ul", "ol", "section", "article", "main", "table", "tr", "h1", "h2", "h3",
    "h4", "h5", "h6", "blockquote", "pre", "dd", "dt", "hr",
}
VOID_TAGS = {"br", "hr", "img", "input", "meta", "link", "source", "wbr", "area", "base", "col", "embed"}


class FetchError(RuntimeError):
    """A user-facing ingestion error.

    `status` is the HTTP status the dashboard API returns: 400 bad input, 404 nothing
    found, 422 page without usable job text, 502 network or upstream failure.
    """

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------- HTML to text


class _TextExtractor(HTMLParser):
    """Collects readable text, dropping script/style/nav/header/footer blocks.

    Text inside <main> or <article> is also collected separately, because on most
    job pages that is the posting itself without site chrome.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.in_title = False
        self.title_parts: list[str] = []
        self.parts: list[str] = []
        self.main_depth = 0
        self.main_parts: list[str] = []

    def _emit(self, text: str) -> None:
        self.parts.append(text)
        if self.main_depth:
            self.main_parts.append(text)

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in SKIP_TAGS:
            if tag not in VOID_TAGS:
                self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if tag == "title":
            self.in_title = True
        if tag in ("main", "article"):
            self.main_depth += 1
        if tag in BLOCK_TAGS:
            self._emit("\n")
        if tag == "li":
            self._emit("- ")
        if tag in ("td", "th"):
            self._emit(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in SKIP_TAGS:
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.skip_depth:
            return
        if tag == "title":
            self.in_title = False
        if tag in BLOCK_TAGS and tag != "li":  # the next <li> starts its own line, so lists stay tight
            self._emit("\n")
        if tag in ("main", "article"):
            self.main_depth = max(0, self.main_depth - 1)

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)
            return
        if not self.skip_depth:
            self._emit(data)


def clean_text(text: str) -> str:
    """Collapse whitespace: single spaces inside lines, at most one blank line between blocks."""
    lines = [re.sub(r"[ \t ​]+", " ", line).strip() for line in text.splitlines()]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"(?m)^- *$\n?", "", text)  # list markers left behind by empty <li>
    return text.strip()


def html_to_text(markup: str) -> tuple[str, str]:
    """Return (page title, readable text) for an HTML document or fragment."""
    parser = _TextExtractor()
    try:
        parser.feed(markup)
        parser.close()
    except Exception as error:  # html.parser is lenient; this is a last resort
        raise FetchError(f"Could not parse the page's HTML: {error}", 422) from error
    title = clean_text(" ".join(parser.title_parts))
    full = clean_text("".join(parser.parts))
    main = clean_text("".join(parser.main_parts))
    return title, (main if len(main) >= MIN_PAGE_TEXT_CHARS else full)


# ---------------------------------------------------------------- HTTP


def http_get(url: str, accept: str = "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8") -> tuple[str, str]:
    """GET `url` with a browser User-Agent and a 15 s timeout. Returns (text, content type)."""
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": accept, "Accept-Language": "en-US,en;q=0.9"}
    )
    try:
        with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_S) as response:
            raw = response.read(MAX_BYTES + 1)
            content_type = response.headers.get("Content-Type", "")
            charset = response.headers.get_content_charset() or "utf-8"
    except urllib.error.HTTPError as error:
        hint = {404: "not found: check the board token or URL", 403: "the site refused automated access",
                429: "rate limited: try again in a minute"}.get(error.code, error.reason)
        status = 404 if error.code == 404 else 502
        raise FetchError(f"HTTP {error.code} from {urllib.parse.urlsplit(url).netloc}: {hint}", status) from error
    except urllib.error.URLError as error:
        raise FetchError(f"Could not reach {urllib.parse.urlsplit(url).netloc}: {error.reason} (offline?)") from error
    except TimeoutError as error:
        raise FetchError(f"Timed out after {FETCH_TIMEOUT_S}s fetching {url}") from error
    except ValueError as error:
        raise FetchError(f"Invalid URL: {url}", 400) from error
    if len(raw) > MAX_BYTES:
        raise FetchError(f"Response from {url} is larger than {MAX_BYTES // (1024 * 1024)} MB")
    return raw.decode(charset, errors="replace"), content_type


def validate_url(url: str) -> str:
    url = (url or "").strip()
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not host or ("." not in host and host != "localhost"):
        raise FetchError(f"Not a valid http(s) URL: {url!r}", 400)
    return url


def safe_name(value: str, max_len: int = 60) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(value).lower()).strip("-")
    return slug[:max_len].strip("-") or "job"


# ---------------------------------------------------------------- ATS boards


def _greenhouse_jobs(data: dict, board: str) -> list[dict]:
    jobs = []
    for job in data.get("jobs") or []:
        content = html.unescape(job.get("content") or "")  # Greenhouse sends entity-escaped HTML
        jobs.append(
            {
                "id": str(job.get("id", "")),
                "title": job.get("title") or "Untitled role",
                "company": (job.get("company_name") or board),
                "location": (job.get("location") or {}).get("name", ""),
                "department": ", ".join(d.get("name", "") for d in job.get("departments") or [] if d.get("name")),
                "url": job.get("absolute_url", ""),
                "html": content,
            }
        )
    return jobs


def _lever_jobs(data: list, board: str) -> list[dict]:
    jobs = []
    for job in data or []:
        categories = job.get("categories") or {}
        sections = [job.get("description") or ""]
        for block in job.get("lists") or []:
            sections.append(f"<h3>{html.escape(block.get('text', ''))}</h3><ul>{block.get('content', '')}</ul>")
        sections.append(job.get("additional") or "")
        jobs.append(
            {
                "id": str(job.get("id", "")),
                "title": job.get("text") or "Untitled role",
                "company": board,
                "location": categories.get("location", ""),
                "department": ", ".join(v for v in (categories.get("department"), categories.get("team")) if v),
                "url": job.get("hostedUrl", ""),
                "html": "\n".join(sections),
            }
        )
    return jobs


def fetch_ats(source: str, board: str, query: str, limit: int, jobs_dir: Path) -> dict:
    """Fetch a public ATS board, keep roles matching `query`, and save up to `limit` files.

    Returns {"saved": [paths], "matched": n, "total": n, "network_ms": ms, "fetch_cpu_ms": ms}.
    fetch_cpu_ms covers JSON parsing, filtering, HTML stripping and writing files.
    """
    source = (source or "").strip().lower()
    if source not in SOURCES:
        raise FetchError(f"Unknown source {source!r}: use greenhouse or lever", 400)
    board = (board or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", board):
        raise FetchError("Board token must be letters, digits, dots, dashes or underscores (e.g. 'acme')", 400)
    if limit < 1:
        raise FetchError("Limit must be at least 1", 400)

    url = ATS_URLS[source].format(board=urllib.parse.quote(board))
    started = time.perf_counter()
    body, _ = http_get(url, accept="application/json")
    network_ms = round((time.perf_counter() - started) * 1000)

    cpu_started = time.perf_counter()
    try:
        data = json.loads(body)
    except ValueError as error:
        raise FetchError(f"{source} returned something other than JSON for board {board!r}") from error
    jobs = _greenhouse_jobs(data, board) if source == "greenhouse" else _lever_jobs(data, board)

    needle = (query or "").strip().lower()
    matched = []
    for job in jobs:
        _, text = html_to_text(job["html"])
        job["text"] = text
        haystack = " ".join((job["title"], job["department"], job["location"], text)).lower()
        if not needle or needle in haystack:
            matched.append(job)
    if not jobs:
        raise FetchError(f"The {source} board {board!r} has no open jobs", 404)
    if not matched:
        raise FetchError(f"None of the {len(jobs)} jobs on {board!r} match {query!r}", 404)

    jobs_dir.mkdir(parents=True, exist_ok=True)
    saved = []
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for job in matched[:limit]:
        header = [
            f"Company: {job['company']}",
            f"Role: {job['title']}",
            f"Location: {job['location']}" if job["location"] else "",
            f"Department: {job['department']}" if job["department"] else "",
            f"Source: {job['url'] or url}",
            f"Fetched: {fetched_at} ({source} board {board})",
        ]
        content = "\n".join(line for line in header if line) + "\n\n" + job["text"][:MAX_SAVED_CHARS] + "\n"
        path = jobs_dir / f"ats_{source}_{safe_name(board)}_{safe_name(job['id'], 40)}.txt"
        path.write_text(content, encoding="utf-8")
        saved.append(path)
    return {
        "saved": saved,
        "matched": len(matched),
        "total": len(jobs),
        "network_ms": network_ms,
        "fetch_cpu_ms": round((time.perf_counter() - cpu_started) * 1000, 2),
    }


# ---------------------------------------------------------------- single URL


def add_url(url: str, jobs_dir: Path) -> dict:
    """Fetch one job page, strip it to readable text, and save url_<slug>.txt.

    Returns {"path", "title", "chars", "network_ms", "fetch_cpu_ms"}.
    """
    url = validate_url(url)
    started = time.perf_counter()
    body, content_type = http_get(url)
    network_ms = round((time.perf_counter() - started) * 1000)
    if content_type and not re.search(r"html|text/plain|xml", content_type, re.IGNORECASE):
        raise FetchError(f"{url} is not a web page (content type {content_type})", 422)

    cpu_started = time.perf_counter()
    if "html" in content_type.lower() or "<html" in body[:2000].lower():
        title, text = html_to_text(body)
    else:
        title, text = "", clean_text(body)
    if len(text) < MIN_PAGE_TEXT_CHARS:
        raise FetchError(
            f"Only {len(text)} characters of text on that page. It may load the job with JavaScript; "
            "try the company's Greenhouse or Lever board with fetch-ats, or paste the posting into a .txt file.",
            422,
        )
    parts = urllib.parse.urlsplit(url)
    slug = safe_name(title or f"{parts.netloc} {parts.path}")
    jobs_dir.mkdir(parents=True, exist_ok=True)
    path = jobs_dir / f"url_{slug}.txt"
    header = f"Title: {title}\n" if title else ""
    header += f"Source: {url}\nFetched: {datetime.now(timezone.utc).isoformat(timespec='seconds')}\n\n"
    path.write_text(header + text[:MAX_SAVED_CHARS] + "\n", encoding="utf-8")
    return {
        "path": path,
        "title": title,
        "chars": len(text),
        "network_ms": network_ms,
        "fetch_cpu_ms": round((time.perf_counter() - cpu_started) * 1000, 2),
    }


# ---------------------------------------------------------------- pasted text

MIN_PASTED_CHARS = 120
MAX_PASTED_CHARS = 60_000


def save_pasted_text(text: str, jobs_dir: Path, title: str = "", company: str = "") -> dict:
    """Save a job description pasted by the user as paste_<slug>.txt.

    HTML is reduced to text, so a posting copied as page source works too. A file
    with identical content is reused instead of duplicated; a different posting with
    the same name gets a numbered suffix rather than overwriting the first.
    Returns {"path", "chars", "reused", "fetch_cpu_ms"}.
    """
    started = time.perf_counter()
    text = (text or "").replace("\r\n", "\n")
    title, company = " ".join((title or "").split())[:150], " ".join((company or "").split())[:150]
    if len(text) > MAX_PASTED_CHARS:
        raise FetchError(f"That is {len(text):,} characters; paste at most {MAX_PASTED_CHARS:,} (just the job description).", 400)
    if re.search(r"<(p|div|li|ul|br|h[1-6]|body)\b", text, re.IGNORECASE):
        text = html_to_text(text)[1]
    else:
        text = clean_text(html.unescape(text))
    if len(text) < MIN_PASTED_CHARS:
        raise FetchError(
            f"Only {len(text)} characters of text. Paste the full job description "
            f"(at least {MIN_PASTED_CHARS} characters) so the model has something to work with.",
            400,
        )
    first_line = next((line for line in text.splitlines() if line.strip()), "")
    slug = safe_name(" ".join(part for part in (company, title) if part) or first_line[:80])
    header = "".join(
        line for line in (f"Company: {company}\n" if company else "", f"Role: {title}\n" if title else "") if line
    )
    content = (header + "Source: pasted in the dashboard\n\n" if header else "") + text + "\n"

    jobs_dir.mkdir(parents=True, exist_ok=True)
    body_marker = text + "\n"
    for number in range(1, 100):
        path = jobs_dir / (f"paste_{slug}.txt" if number == 1 else f"paste_{slug}-{number}.txt")
        if not path.exists():
            path.write_text(content, encoding="utf-8")
            reused = False
            break
        if path.read_text(encoding="utf-8").endswith(body_marker):
            reused = True  # the same posting was pasted before
            if path.read_text(encoding="utf-8") != content:
                path.write_text(content, encoding="utf-8")  # keep the newer title/company
            break
    else:
        raise FetchError(f"Too many pasted jobs named paste_{slug}; rename or delete some in {jobs_dir}", 409)
    return {
        "path": path,
        "chars": len(text),
        "reused": reused,
        "fetch_cpu_ms": round((time.perf_counter() - started) * 1000, 2),
    }
