"""Knowledge-base retrieval for SDU Help Desk Bot.

Loads knowledge_base/<category>/*.md files, parses YAML front-matter, and
provides keyword-based retrieval so answers stay grounded in official docs.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import List, Optional

try:
    import yaml  # type: ignore
except Exception:  # pragma: no cover - optional dep fallback
    yaml = None

try:
    from db import kb_save, kb_delete, kb_load_all  # type: ignore
except Exception:  # pragma: no cover - db may not be importable in some contexts
    kb_save = kb_delete = kb_load_all = None  # type: ignore


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
KB_DIR = os.path.join(BASE_DIR, "knowledge_base")


@dataclass
class KBDoc:
    path: str
    category: str
    title: str
    menu_number: Optional[int]
    keywords: List[str]
    menu_summary: str
    source_url: Optional[str]
    source_label: Optional[str]
    body: str
    raw: str


def _parse_front_matter(text: str):
    """Return (front_matter_dict, body). Supports --- delimited YAML front matter."""
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            fm_text = text[4:end]
            body = text[end + 5:]
            if yaml is not None:
                try:
                    fm = yaml.safe_load(fm_text) or {}
                except Exception:
                    fm = {}
            else:
                fm = _simple_yaml(fm_text)
            return fm, body
    return {}, text


def _simple_yaml(text: str) -> dict:
    """Tiny YAML subset parser for scalar values, lists and block scalars."""
    result: dict = {}
    key = None
    block_style = None
    block_lines: List[str] = []
    list_key = None
    list_items: List[str] = []

    def _parse_inline_list(value: str):
        v = value.strip()
        if not (v.startswith("[") and v.endswith("]")):
            return None
        inner = v[1:-1].strip()
        if not inner:
            return []
        items = []
        for part in inner.split(","):
            p = part.strip().strip('"').strip("'")
            if p:
                items.append(p)
        return items

    def _flush_list():
        nonlocal list_key, list_items
        if list_key is not None and list_items:
            result[list_key] = list_items
        list_key = None
        list_items = []

    def _flush_block():
        nonlocal key, block_style, block_lines
        if key is not None and block_style is not None:
            indents = [len(ln) - len(ln.lstrip(" ")) for ln in block_lines if ln.strip()]
            cut = min(indents) if indents else 0
            trimmed = [ln[cut:] if ln.strip() else "" for ln in block_lines]
            if block_style == "|":
                result[key] = "\n".join(trimmed).strip()
            else:
                result[key] = " ".join(part.strip() for part in trimmed).strip()
        key = None
        block_style = None
        block_lines = []

    for raw in text.splitlines():
        if key is not None and block_style is not None:
            if not raw.strip() or raw.startswith((" ", "\t")):
                block_lines.append(raw)
                continue
            _flush_block()
        if not raw.strip() or raw.strip().startswith("#"):
            continue
        m = re.match(r"^(\w+):\s*(.*)$", raw)
        if m:
            _flush_list()
            name = m.group(1)
            value = m.group(2).strip()
            if value in (">", "|", ">-", "|-", ">+", "|+"):
                key = name
                block_style = value[0]
                block_lines = []
                continue
            if value == "":
                list_key = name
                list_items = []
                continue
            inline = _parse_inline_list(value)
            if inline is not None:
                result[name] = inline
            else:
                scalar = value.strip('"').strip("'")
                # Match PyYAML: a bare integer is an int, not a string.
                if re.fullmatch(r"-?\d+", scalar):
                    result[name] = int(scalar)
                else:
                    result[name] = scalar
            continue
        if raw.lstrip().startswith("- ") and list_key is not None:
            list_items.append(raw.lstrip()[2:].strip().strip('"').strip("'"))
            continue
    _flush_block()
    _flush_list()
    return result


def load_docs() -> List[KBDoc]:
    docs: List[KBDoc] = []
    seen: set[str] = set()
    if not os.path.isdir(KB_DIR):
        return docs
    for category in sorted(os.listdir(KB_DIR)):
        cat_dir = os.path.join(KB_DIR, category)
        if not os.path.isdir(cat_dir):
            continue
        for fname in sorted(os.listdir(cat_dir)):
            if not fname.endswith(".md"):
                continue
            path = os.path.join(cat_dir, fname)
            rel = os.path.relpath(path, KB_DIR).replace("\\", "/")
            if rel in seen:
                continue
            seen.add(rel)
            with open(path, "r", encoding="utf-8") as fh:
                raw = fh.read()
            fm, body = _parse_front_matter(raw)
            docs.append(
                KBDoc(
                    path=rel,
                    category=str(fm.get("category", category)),
                    title=str(fm.get("menu_title", fname)),
                    menu_number=fm.get("menu_number"),
                    keywords=[str(k).lower() for k in (fm.get("keywords") or [])],
                    menu_summary=str(fm.get("menu_summary", "")),
                    source_url=fm.get("source_url"),
                    source_label=str(fm.get("source_label")
                                     or fm.get("source_name")
                                     or fm.get("source_url")
                                     or rel),
                    body=body.strip(),
                    raw=raw,
                )
            )
    # Also load KB docs persisted in Neon/Postgres (survives redeploys)
    if kb_load_all is not None:
        try:
            for d in kb_load_all():
                rel = d["rel_path"]
                if rel in seen:
                    continue
                seen.add(rel)
                docs.append(
                    KBDoc(
                        path=d["rel_path"],
                        category=str(d.get("category", "advisor_defined")),
                        title=str(d.get("title", d["rel_path"])),
                        menu_number=None,
                        keywords=[str(k).lower() for k in (d.get("keywords") or [])],
                        menu_summary=str(d.get("menu_summary", "")),
                        source_url=None,
                        source_label=str(d.get("source_label", "advisors")),
                        body=str(d.get("body", "")).strip(),
                        raw=str(d.get("raw", "")),
                    )
                )
        except Exception:
            pass
    return docs


DOCS: List[KBDoc] = load_docs()


RETRIEVAL_ALIASES = (
    ("справк", "transcript student service center ssc certificate"),
    ("транскрип", "transcript"),
    ("общежит", "dormitory student house"),
    ("жатақхан", "dormitory student house"),
    ("жатакхан", "dormitory student house"),
    ("оплат", "tuition payment fees"),
    ("оқу ақы", "tuition fees"),
    ("стоит обуч", "tuition fees"),
    ("сколько сто", "tuition fees"),
    ("стоимост", "tuition fees"),
    ("стипенд", "scholarship"),
    ("библиотек", "library"),
    ("кітапхан", "library"),
    ("вайфай", "wifi network"),
    ("интернет", "internet wifi"),
    ("кабинет", "room cabinet block"),
    ("аудитор", "room cabinet block"),
    ("дедлайн", "deadline"),
    ("мерзім", "deadline"),
    ("куратор", "advisor"),
    ("расписан", "calendar schedule"),
    ("регистрац", "registration"),
    ("тіркел", "registration"),
)


def _score_docs(q: str, limit: int) -> List[KBDoc]:
    tokens = set(re.findall(r"[\w']+", q))
    scored = []
    for doc in DOCS:
        score = 0
        for kw in doc.keywords:
            if not kw:
                continue
            if kw.isdigit():
                # A bare menu number only matches when it is the whole query.
                if q.strip() == kw:
                    score += 2
                continue
            if len(kw) <= 2:
                if kw in tokens:
                    score += 2
                continue
            if kw in q:
                score += 2
        # menu_summary / title hints
        if doc.menu_summary and doc.menu_summary.lower() in q:
            score += 1
        if doc.title.lower() in q:
            score += 1
        if score > 0:
            scored.append((score, doc))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [doc for _, doc in scored[:limit]]


def find_relevant_docs(query: str, limit: int = 3) -> List[KBDoc]:
    """Score docs by keyword overlap and return top matches.

    Russian and Kazakh questions get English keyword expansions, but only when
    the raw query matched nothing, so English scoring never changes.
    """
    q = (query or "").lower()
    docs = _score_docs(q, limit)
    if docs:
        return docs
    extra = [english for stem, english in RETRIEVAL_ALIASES if stem in q]
    if not extra:
        return []
    return _score_docs(q + " " + " ".join(extra), limit)


# ---------------------------------------------------------------------------
# US-11: Knowledge Base Maintenance
# ---------------------------------------------------------------------------
def resolve_kb_path(relative_path: str) -> str:
    """Resolve a KB-relative path to an absolute path under knowledge_base/."""
    rel = relative_path.strip().replace("\\", "/")
    # Strip leading knowledge_base/ if present
    if rel.lower().startswith("knowledge_base/"):
        rel = rel[len("knowledge_base/"):]
    return os.path.join(KB_DIR, rel)


def write_kb_doc(relative_path: str, content: str) -> tuple[bool, str]:
    """Create or overwrite a KB markdown document. Returns (success, message)."""
    abs_path = resolve_kb_path(relative_path)
    # Safety: must be inside knowledge_base/
    if not os.path.abspath(abs_path).startswith(os.path.abspath(KB_DIR) + os.sep) and \
       os.path.abspath(abs_path) != os.path.abspath(KB_DIR):
        return False, "Path must be inside knowledge_base/"
    os.makedirs(os.path.dirname(abs_path), exist_ok=True)
    try:
        with open(abs_path, "w", encoding="utf-8") as fh:
            fh.write(content)
        # Also persist to Neon/Postgres so it survives redeploys
        if kb_save is not None:
            try:
                fm, _ = _parse_front_matter(content)
                kb_save(
                    rel_path=relative_path,
                    title=str(fm.get("title", relative_path)),
                    category=str(fm.get("category", "advisor_defined")),
                    keywords=list(fm.get("keywords") or []),
                    menu_summary=str(fm.get("menu_summary", "")),
                    source_label=str(fm.get("source_label", "advisors")),
                    body=content,
                    raw=content,
                )
            except Exception:
                pass
        return True, abs_path
    except Exception as exc:
        return False, str(exc)


def remove_kb_doc(relative_path: str) -> tuple[bool, str]:
    """Delete a KB document by its relative path under knowledge_base/.

    Returns (success, message). Safety: path must be inside knowledge_base/.
    """
    abs_path = resolve_kb_path(relative_path)
    if not os.path.abspath(abs_path).startswith(os.path.abspath(KB_DIR) + os.sep) and \
       os.path.abspath(abs_path) != os.path.abspath(KB_DIR):
        return False, "Path must be inside knowledge_base/"
    if not os.path.exists(abs_path):
        return False, f"KB document not found: {relative_path}"
    try:
        os.remove(abs_path)
        # Also delete from Neon/Postgres
        if kb_delete is not None:
            try:
                kb_delete(relative_path)
            except Exception:
                pass
        return True, abs_path
    except Exception as exc:
        return False, str(exc)


def list_kb_docs() -> list[dict]:
    """List all KB documents with their paths and titles."""
    result = []
    seen = set()
    if not os.path.isdir(KB_DIR):
        return result
    for category in sorted(os.listdir(KB_DIR)):
        cat_dir = os.path.join(KB_DIR, category)
        if not os.path.isdir(cat_dir):
            continue
        for fname in sorted(os.listdir(cat_dir)):
            if not fname.endswith(".md"):
                continue
            path = os.path.join(cat_dir, fname)
            rel = os.path.relpath(path, KB_DIR).replace("\\", "/")
            if rel in seen:
                continue
            seen.add(rel)
            with open(path, "r", encoding="utf-8") as fh:
                raw = fh.read()
            fm, _ = _parse_front_matter(raw)
            result.append({
                "path": rel,
                "title": str(fm.get("menu_title", fname)),
                "category": str(fm.get("category", category)),
            })
    # Also load KB docs from Neon/Postgres
    if kb_load_all is not None:
        try:
            for d in kb_load_all():
                rel = d["rel_path"]
                if rel in seen:
                    continue
                seen.add(rel)
                result.append({
                    "path": rel,
                    "title": str(d.get("title", d["rel_path"])),
                    "category": str(d.get("category", "advisor_defined")),
                })
        except Exception:
            pass
    return result


def reload_docs() -> int:
    """Reload the DOCS list from disk. Returns the number of docs loaded."""
    global DOCS
    DOCS = load_docs()
    return len(DOCS)


# ---------------------------------------------------------------------------
# US-11: Advisor-defined KB facts (plain language)
# ---------------------------------------------------------------------------
ADVISOR_DEFINED_DIR = "advisor_defined"


def _slugify(text: str) -> str:
    """Convert plain text to a safe filename slug."""
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:80] or "fact"


def create_advisor_kb_fact(fact_text: str, title_hint: str | None = None,
                           relative_path: str | None = None) -> tuple[bool, str]:
    """Create a KB document from plain language fact text.

    If relative_path is provided, saves there (must end in .md, inside KB_DIR).
    Otherwise saves to advisor_defined/ with slug from title.
    Generates proper YAML front-matter so the doc integrates with retrieval.
    Returns (success, relative_path).
    """
    if not fact_text or not fact_text.strip():
        return False, "Empty fact text."
    fact_text = fact_text.strip()
    title = (title_hint or fact_text.split(".")[0])[:100].strip()

    if relative_path:
        rel_path = relative_path.strip().replace("\\", "/")
        if not rel_path.endswith(".md"):
            rel_path += ".md"
        # Normalize: strip leading knowledge_base/ if present
        if rel_path.lower().startswith("knowledge_base/"):
            rel_path = rel_path[len("knowledge_base/"):]
    else:
        slug = _slugify(title_hint or fact_text)
        rel_path = f"{ADVISOR_DEFINED_DIR}/{slug}.md"

    abs_path = resolve_kb_path(rel_path)
    if not os.path.abspath(abs_path).startswith(os.path.abspath(KB_DIR) + os.sep) and \
       os.path.abspath(abs_path) != os.path.abspath(KB_DIR):
        return False, "Unsafe path."
    if os.path.exists(abs_path):
        return False, f"KB document already exists: {rel_path}\nUse /kb_edit to modify it."
    os.makedirs(os.path.dirname(abs_path), exist_ok=True)
    # Extract simple keywords from title and first sentence
    words = re.findall(r"[a-zA-Zа-яА-ЯёЁ]{3,}", (title_hint + " " + fact_text).lower())
    keywords = sorted(set(w for w in words if len(w) >= 3))[:8]
    category = os.path.dirname(rel_path).replace("/", "_") or "advisor_defined"
    content = (
        f"---\n"
        f"title: \"{title}\"\n"
        f"category: {category}\n"
        f"menu_title: \"{title}\"\n"
        f"menu_number: null\n"
        f"keywords: {keywords}\n"
        f"menu_summary: \"Advisor-defined fact: {title}\"\n"
        f"source_label: \"advisors\"\n"
        f"---\n\n"
        f"{fact_text}\n"
    )
    try:
        with open(abs_path, "w", encoding="utf-8") as fh:
            fh.write(content)
        # Also persist to Neon/Postgres so it survives redeploys
        if kb_save is not None:
            try:
                kb_save(
                    rel_path=rel_path,
                    title=title,
                    category=category,
                    keywords=keywords,
                    menu_summary=f"Advisor-defined fact: {title}",
                    source_label="advisors",
                    body=fact_text,
                    raw=content,
                )
            except Exception:
                pass
        return True, rel_path
    except Exception as exc:
        return False, str(exc)
