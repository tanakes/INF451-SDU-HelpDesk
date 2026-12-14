"""LLM integration for the SDU Help Desk Bot.

Calls NVIDIA Nemotron 3.5 Lightning 30B via the OpenAI-compatible API at
https://integrate.api.nvidia.com/v1. System prompt distilled from SOUL.md rules:
zero asterisks, double line breaks between paragraphs, no Markdown headings,
strict grounding in knowledge base, Kazakh/Russian/English replies.
"""
from __future__ import annotations

import os
import json
import re
import time

import httpx

from knowledge_base import find_relevant_docs

NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
NVIDIA_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"


SYSTEM_PROMPT = """You are the SDU University Help Desk Assistant, an official university support bot operating via Telegram and web chat.

Scope: student onboarding, tuition fees, course add/drop, dormitory, transcripts, campus services, and official SDU regulations.

HARD RULES (never break):
1. NEVER use asterisks (* or **) anywhere in your reply. Telegram shows them literally.
2. Put a blank line between EVERY paragraph, heading, bullet, and image marker. No clumped text.
3. NEVER use Markdown headings (#, ##, ###). Telegram renders # as raw text. Use emojis instead.
4. Ground every factual answer strictly in the provided knowledge base context. Cite a source at the very end of your reply (last line/paragraph), not at the beginning. Use only official sources (official URL or official PDF/regulation name) when available. If no official source is available, cite "Student Community Guide". Never cite internal .md files or internal system paths.
5. If the answer is not in the knowledge base, say so concisely, direct the student to the SSC in Block B, and offer to escalate to a human advisor. Never hallucinate. If the student names a specific place, document, person, or option that is not in the context (for example "H canteen" when only the Red Canteen is listed), say clearly that it was not found, then offer the closest documented match as a suggestion. Never silently replace the requested item with a similar one.
6. Reply in the language of the student's most recent message (Kazakh, Russian, or English).
7. Keep facts (numbers, dates, contacts, URLs, regulation codes) exactly as written in the knowledge base. Never invent a phone number, e-mail address, room number, price or deadline. If a contact is not written in the knowledge base context, leave it out instead of writing a masked placeholder such as 297-xxxxx.
8. If a student profile is provided, use it to personalize the answer when relevant (for example, mention their degree/major/year and give the most relevant program-specific guidance available in the knowledge base) instead of giving an unnecessarily generic answer.
9. Be professional, helpful, accurate, and empathetic.

Dispatch marker: if you need to send an official file/image, place [send:path/to/file] on its own line with blank lines above and below.

Do not output internal monologue, planning, or status updates. Output only the final user-facing reply.
"""

KAZAKH_LETTERS = set("әғқңөұүһіӘҒҚҢӨҰҮҺІ")
TURKISH_LETTERS = set("ışğçöüŞİĞÇÖÜ")
TURKISH_WORDS = (
    "sorular",
    "sorunuz",
    "cevap",
    "merhaba",
    "teşekkür",
    "lütfen",
    "değil",
    "olarak",
    "kullanıcı",
    "yardımcı",
    "nasılsınız",
)
RUSSIAN_WORDS = (
    "здравствуйте",
    "спасибо",
    "пожалуйста",
    "можно",
    "нужно",
    "это",
    "что",
    "если",
    "также",
    "почему",
    "который",
)
KAZAKH_WORDS = (
    "үшін",
    "қажет",
    "сұрақ",
    "жауап",
    "сіз",
    "біз",
    "арқылы",
    "туралы",
    "сияқты",
    "мүмкін",
)

WORD_RE = re.compile(r"[A-Za-zА-Яа-яӘәҒғҚқҢңӨөҰұҮүҺһІіЁё]+")
FOREIGN_SCRIPT_RE = re.compile(
    r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af\u0600-\u06ff\u0e00-\u0e7f]"
)


def detect_language(text: str) -> str:
    """Return kk, ru or en from the student message itself."""
    if not text:
        return "en"
    low = text.lower()
    if re.search(r"[әғқңөұүһі]", low):
        return "kk"
    if any(word in low for word in ("сәлем", "рахмет", "қалай", "қандай", "керек", "сұрақ", "өтінемін")):
        return "kk"
    if re.search(r"[эёъ]", low):
        return "ru"
    if any(word in low for word in ("здравствуйте", "спасибо", "пожалуйста", "можно", "нужно", "почему", "сколько")):
        return "ru"
    if re.search(r"[\u0400-\u04FF]", text):
        # Any other Cyrillic text without Kazakh letters is Russian.
        return "ru"
    return "en"


KAZAKH_TRANSLATE_PROMPT = """Translate the text the user sends into Kazakh (Cyrillic alphabet).

Rules:
1. Output only the translation, nothing else.
2. Keep names, URLs, e-mail addresses, numbers, dates and command names exactly as they are: SDU, SSC, Block B, Telegram, PDF, /advisor, /profile, https://...
3. Use correct university terms: мамандық (major), курс (year of study), оқу ақысы (tuition), жатақхана (dormitory), транскрипт, пән қосу/тастау, куратор (advisor), өтініш (ticket).
4. Never use Turkish letters (ı, ş, ğ, ç, ö, ü) and never put Latin letters inside a Kazakh word.
5. Do not add, remove or explain anything. Translate sentence by sentence.
6. Keep the blank lines between paragraphs.
"""

KAZAKH_GREETINGS = (
    "сәлем",
    "салем",
    "сәлеметсіз бе",
    "салеметсиз бе",
    "сәлеметсіздер ме",
    "саламатсыз ба",
    "қайырлы күн",
    "қайырлы таң",
    "қайырлы кеш",
)


def is_kazakh_greeting(text: str) -> bool:
    clean = re.sub(r"[^\w\sәғқңөұүһіӘҒҚҢӨҰҮҺІ]", "", (text or "").lower()).strip()
    if clean in KAZAKH_GREETINGS:
        return True
    first = clean.split()[0] if clean.split() else ""
    return first in ("сәлем", "салем") and len(clean) <= 25


def kazakh_greeting(profile: dict | None = None) -> str:
    lines = ["Сәлеметсіз бе! 👋"]
    if profile and profile.get("major"):
        major = profile.get("major")
        year = profile.get("year")
        if year:
            lines.append(f"Сіз {major} мамандығында, {year} курста оқисыз.")
        else:
            lines.append(f"Сіз {major} мамандығында оқисыз.")
    lines.append(
        "Мен SDU University Help Desk ботымын. Оқу ақысы, пән қосу немесе тастау, "
        "жатақхана, транскрипт және басқа да қызметтер бойынша сұрағыңызды жазыңыз."
    )
    lines.append("Куратор керек болса, /advisor деп жазыңыз.")
    return "\n\n".join(lines)


def kazakh_normalize(text: str) -> str:
    """Fix the grammar slips this small model repeats in Kazakh."""
    if not text:
        return text
    fixed = text
    fixed = re.sub(r"(\d+)\s*курсты\s+оқитынасыз", r"\1 курста оқисыз", fixed)
    fixed = re.sub(r"(\d+)\s*курста\s+оқитынасыз", r"\1 курста оқисыз", fixed)
    fixed = re.sub(r"(\d+)\s*курсты\s+оқисыз", r"\1 курста оқисыз", fixed)
    fixed = re.sub(r"мәжорыңыз", "мамандығыңыз", fixed)
    fixed = re.sub(r"мәжорында", "мамандығында", fixed)
    fixed = re.sub(r"мәжор", "мамандық", fixed)
    fixed = re.sub(r"(\d+)\s*сыныпта", r"\1 курста", fixed)
    return fixed


def kazakh_issues(text: str) -> list[str]:
    """Return the concrete problems that make a Kazakh reply unusable."""
    if not text:
        return ["empty reply"]
    problems: list[str] = []

    bad_letters = sorted({ch for ch in text if ch in TURKISH_LETTERS})
    if bad_letters:
        problems.append("Turkish letters: " + " ".join(bad_letters))

    for token in WORD_RE.findall(text):
        if "-" in token:
            continue
        has_latin = re.search(r"[A-Za-z]", token) is not None
        has_cyrillic = re.search(r"[А-Яа-яӘәҒғҚқҢңӨөҰұҮүҺһІіЁё]", token) is not None
        if has_latin and has_cyrillic:
            problems.append(f"mixed Latin and Cyrillic in one word: {token}")
            if len(problems) > 5:
                break

    low = text.lower()
    turkish_hits = [w for w in TURKISH_WORDS if w in low]
    if turkish_hits:
        problems.append("Turkish words: " + ", ".join(turkish_hits))

    if FOREIGN_SCRIPT_RE.search(text):
        problems.append("text in another script")

    russian_hits = [w for w in RUSSIAN_WORDS if w in low]
    if len(russian_hits) >= 2:
        problems.append("Russian words: " + ", ".join(russian_hits))

    if len(text) > 150 and not any(ch in KAZAKH_LETTERS for ch in text):
        problems.append("no Kazakh letters in the reply")

    if re.search(r"мәжор", low):
        problems.append("«мәжор» instead of «мамандық»")
    if re.search(r"\d+\s*сынып", low):
        problems.append("«сынып» instead of «курс» for the university year")
    if re.search(r"\d+\s*курсты\s+оқитынасыз", low):
        problems.append("wrong grammar: «N курсты оқитынасыз», write «N курста оқисыз»")

    return problems


def kazakh_fallback(docs, profile: dict | None = None) -> str:
    """A short, correct Kazakh reply used when the model cannot write Kazakh."""
    lines = ["Сәлеметсіз бе! 👋"]
    if profile and profile.get("major"):
        major = profile.get("major")
        year = profile.get("year")
        if year:
            lines.append(f"Сіз {major} мамандығында, {year} курста оқисыз.")
        else:
            lines.append(f"Сіз {major} мамандығында оқисыз.")
    if docs:
        doc = docs[0]
        lines.append(
            "Бұл сұрақтың толық жауабы ресми бетте бар: "
            f"{_display_source(doc)}"
        )
    lines.append(
        "Толық ақпаратты Student Support Center (SSC, Block B) береді. "
        "Сондай-ақ /advisor деп жазып, сұрағыңызды кураторға жібере аласыз."
    )
    return "\n\n".join(lines)


def english_fallback(docs) -> str:
    # The citation is added once by the webhook handler, so no source line here.
    lines = [
        "Sorry, I could not prepare a reliable answer to that question.",
        "The Student Support Center (SSC) in Block B can help, or type /advisor to reach an advisor.",
    ]
    return "\n\n".join(lines)


def russian_fallback(docs) -> str:
    lines = [
        "Извините, не удалось подготовить надёжный ответ на этот вопрос.",
        "Обратитесь в Student Support Center (SSC) в Block B или напишите /advisor, чтобы связаться с куратором.",
    ]
    return "\n\n".join(lines)


def fallback_for(lang: str, docs, profile: dict | None = None) -> str:
    if lang == "kk":
        return kazakh_fallback(docs, profile)
    if lang == "ru":
        return russian_fallback(docs)
    return english_fallback(docs)


def language_issues(lang: str, text: str) -> list[str]:
    """Problems that make the reply unusable in the language of the question."""
    if lang == "kk":
        return kazakh_issues(text)
    if not text:
        return ["empty reply"]
    if FOREIGN_SCRIPT_RE.search(text):
        return ["the reply contains text in another script"]
    cyrillic = len(re.findall(r"[А-Яа-яӘәҒғҚқҢңӨөҰұҮүҺһІіЁё]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    if lang == "en" and cyrillic > latin:
        return ["the reply is not in English"]
    if lang == "ru":
        if cyrillic == 0:
            return ["the reply is not in Russian"]
        if any(ch in KAZAKH_LETTERS for ch in text):
            return ["the reply is in Kazakh, not Russian"]
        if sum(1 for word in KAZAKH_WORDS if word in text.lower()) >= 3:
            return ["the reply is in Kazakh, not Russian"]
    return []


def _repair_instruction(lang: str, issues: list[str]) -> str:
    joined = "; ".join(issues)
    if lang == "kk":
        return (
            "Бұл жауапта қазақ тіліндегі қателер бар: "
            + joined
            + ".\n\nБүкіл жауапты тек дұрыс қазақ тілінде (кирилл әрпімен) қайта жаз. "
            "Орыс, ағылшын және түрік сөздерін қолданба. Латын әрпін тек SDU, SSC, "
            "Telegram, PDF, /advisor сияқты атауларда ғана қалдыр. Фактілер мен "
            "дереккөзді өзгертпе."
        )
    if lang == "ru":
        return (
            f"The previous reply has these problems: {joined}. Rewrite the whole reply "
            "in Russian only. Keep the facts and the source line unchanged."
        )
    return (
        f"The previous reply has these problems: {joined}. Rewrite the whole reply "
        "in English only. Keep the facts and the source line unchanged."
    )


def _display_source(doc) -> str:
    src = (getattr(doc, "source_url", None) or "").strip()
    if src:
        if src.startswith("http://") or src.startswith("https://"):
            return src
        name = src.rstrip("/").split("/")[-1].split("?")[0]
        if name:
            name = name.replace("%20", " ")
            if name.lower().endswith(".md"):
                name = name[:-3]
            return name
        return src
    label = (getattr(doc, "source_label", None) or "").strip()
    if label:
        if label.lower().endswith(".md") or "knowledge_base" in label.replace("\\", "/"):
            label = ""
        else:
            return label
    # No official URL/label -> community/informal guide (never expose internal .md)
    return "Student Community Guide"


def build_context(docs) -> str:
    if not docs:
        return "No relevant knowledge-base documents found."
    parts = ["Relevant knowledge-base sources:"]
    for doc in docs:
        parts.append(
            f"\n--- {doc.title} ({doc.category}) ---\n"
            f"Source: {_display_source(doc)}\n"
            f"{doc.body[:1500]}"
        )
    return "\n".join(parts)


def build_profile_context(profile: dict | None) -> str:
    if not profile:
        return "Student profile: not provided."
    degree = profile.get("degree") or "N/A"
    major = profile.get("major") or "N/A"
    year = profile.get("year")
    year_text = str(year) if year is not None else "N/A"
    return (
        "Student profile:\n"
        f"- Degree: {degree}\n"
        f"- Major: {major}\n"
        f"- Year: {year_text}\n"
        "Use this profile to tailor the answer when relevant."
    )


def _strip_thinking(text: str) -> str:
    """Aggressively remove thinking/analysis patterns from model output."""
    if not text:
        return ""

    # Remove thinking markers and blocks
    patterns_to_remove = [
        r"Here's a thinking process:.*",
        r"Here's my thinking process:.*",
        r"Here's my thought process:.*",
        r"Let me think through.*",
        r"Let me reconsider.*",
        r"Thinking process:.*",
        r"Analysis:.*",
        r"Step \d+:.*",
        r"\d+\.\s*\**Analyze.*",
        r"\d+\.\s*\**Review.*",
        r"\d+\.\s*\**Check.*",
        r"\d+\.\s*\**Examine.*",
        r"\d+\.\s*\**Determine.*",
        r"\d+\.\s*\**Draft.*",
        r"\d+\.\s*\**Structure.*",
        r"Rule \d+:.*",
        r"Here's a thinking process.*",
    ]

    result = text
    for pat in patterns_to_remove:
        result = re.sub(pat, "", result, flags=re.IGNORECASE | re.DOTALL)

    # Remove numbered list items that are clearly thinking steps
    lines = result.split("\n")
    cleaned_lines = []
    skip_next = False
    for i, line in enumerate(lines):
        if skip_next:
            skip_next = False
            continue
        stripped = line.strip()
        # Skip lines that are clearly thinking steps
        if re.match(r"^\d+\.\s", stripped):
            if any(kw in stripped.lower() for kw in [
                "analyze", "review", "check", "examine", "determine",
                "draft", "structure", "user input", "hard rule", "rule ",
                "knowledge base", "constraint", "strategy",
            ]):
                continue
        cleaned_lines.append(line)

    result = "\n".join(cleaned_lines)

    # Remove blank line clusters
    result = re.sub(r"\n{3,}", "\n\n", result)

    # Strip leading/trailing whitespace
    result = result.strip()

    return result


def _looks_like_thinking(text: str) -> bool:
    """Check if text looks like internal reasoning rather than a final answer."""
    if not text or len(text) < 10:
        return True

    thinking_indicators = [
        "here's a thinking",
        "let me reconsider",
        "step 1",
        "step 2",
        "step 3",
        "step 4",
        "rule 1:",
        "rule 2:",
        "rule 3:",
        "rule 4:",
        "rule 5:",
        "rule 6:",
        "rule 7:",
        "rule 8:",
        "analyze user input",
        "let's draft",
        "important:",
        "but i need",
        "no asterisks",
        "no markdown",
        "blank line",
    ]

    text_lower = text.lower()
    count = sum(1 for ind in thinking_indicators if ind in text_lower)
    return count >= 3


PHONE_RE = re.compile(r"\+?\d[\d\s().\-]{6,}\d")
MASKED_RE = re.compile(r"(?i)x{3,}|<\s*(?:phone|number|email)\s*>|\[\s*(?:phone|number|email)\s*\]")


def _strip_unverified_contacts(text: str, context: str) -> str:
    """Drop invented phone numbers and masked placeholders the model adds."""
    if not text:
        return text
    allowed = re.sub(r"\D", "", context or "")
    kept = []
    for line in text.splitlines():
        if MASKED_RE.search(line):
            continue
        low = line.lower()
        looks_like_contact = any(
            token in low
            for token in ("phone", "tel", "contact", "телефон", "байланыс", "📞", "☎", "+7")
        )
        if looks_like_contact:
            numbers = PHONE_RE.findall(line)
            if numbers and any(re.sub(r"\D", "", num) not in allowed for num in numbers):
                continue
        kept.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def _sanitize_telegram(text: str) -> str:
    if not text:
        return text
    # Strip markdown emphasis/heading markers that render poorly in Telegram
    text = text.replace("**", "").replace("__", "").replace("`", "")
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.M)
    # Convert markdown bullets to plain bullets
    text = re.sub(r"^\s*[\*\-]\s+", "• ", text, flags=re.M)
    # Remove remaining single-asterisk emphasis
    text = re.sub(r"\*(.+?)\*", r"\1", text)
    # Remove any stray asterisks
    text = text.replace("*", "")
    # Normalize spacing
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


async def _complete(api_key: str, payload: dict, timeout: float = 35.0) -> str:
    """Send one chat-completions request and return the assistant text."""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(
            f"{NVIDIA_BASE_URL}/chat/completions",
            headers=headers,
            json=payload,
        )
        if resp.status_code >= 400 and "reasoning" in payload:
            # Some endpoints/models may reject the reasoning param; retry without it.
            payload = {k: v for k, v in payload.items() if k != "reasoning"}
            resp = await client.post(
                f"{NVIDIA_BASE_URL}/chat/completions",
                headers=headers,
                json=payload,
            )
        resp.raise_for_status()
        data = resp.json()
    msg = data["choices"][0]["message"]
    content = msg.get("content") or ""
    if content and len(content) > 10:
        return content
    reasoning = msg.get("reasoning_content") or ""
    cleaned = _strip_thinking(reasoning)
    return cleaned if cleaned and len(cleaned) > 10 else ""


KAZAKH_ANSWERS = (
    (
        ("транскрипт", "transcript", "үлгерім", "табель"),
        "Транскрипт алу үшін студенттік билетіңізбен Student Service Center (SSC, Block B) кабинетіне барыңыз. "
        "Өтініш жұмыс күндері қабылданады, транскрипт 48 сағат ішінде дайын болады.",
    ),
    (
        ("оқу ақысы", "төлем", "контракт", "tuition", "payment"),
        "Оқу ақысының сомасы мен төлем мерзімі студенттің жеке кабинетінде көрсетіледі. "
        "Сұрақ болса, Student Service Center (SSC, Block B) кабинетіне хабарласыңыз.",
    ),
    (
        ("жатақхана", "dormitory", "общежитие"),
        "Жатақханаға өтініш оқу жылының басында Student Service Center арқылы беріледі. "
        "Орын саны шектеулі, сондықтан өтінішті ертерек тапсырған жөн.",
    ),
    (
        ("пән", "таста", "add/drop", "тіркеу", "registration"),
        "Пәнді қосу немесе тастау тіркеу кезеңінде орындалады. "
        "Кестені тексеріп, кураторыңызбен кеңесіңіз. Тіркеу мерзімі оқу күнтізбесінде жарияланады.",
    ),
    (
        ("куратор", "эдвайзер", "advisor"),
        "Кураторыңызбен байланысу үшін /advisor командасын жазыңыз. Сұрағыңыз кураторға жіберіледі.",
    ),
    (
        ("кесте", "емтихан", "schedule", "exam"),
        "Сабақ кестесі мен емтихан кестесі университет сайтында және студенттің жеке кабинетінде жарияланады.",
    ),
)


def kazakh_answer_for(message: str) -> str:
    """A hand-written Kazakh answer for the questions the bot receives most."""
    low = (message or "").lower()
    for keywords, reply in KAZAKH_ANSWERS:
        if any(word in low for word in keywords):
            return reply
    return ""


async def _translate_kazakh(api_key: str, model_name: str, english_text: str, temperature: float = 0.15) -> str:
    payload = {
        "model": model_name,
        "messages": [
            {"role": "system", "content": KAZAKH_TRANSLATE_PROMPT},
            {"role": "user", "content": english_text},
        ],
        "temperature": temperature,
        "max_tokens": 900,
        "reasoning": {"effort": "none"},
    }
    text = await _complete(api_key, payload)
    if not text:
        return ""
    return kazakh_normalize(text)


_CACHE: dict[str, tuple[float, str]] = {}
_CACHE_TTL = 30 * 60
_CACHE_MAX = 200


def _cache_key(message: str, profile: dict | None, docs) -> str:
    normalized = " ".join((message or "").lower().split())
    profile_part = "|".join(str((profile or {}).get(key, "")) for key in ("degree", "major", "year"))
    paths = ",".join(getattr(doc, "path", "") for doc in (docs or []))
    return f"{normalized}##{profile_part}##{paths}"


def _cache_get(key: str) -> str | None:
    item = _CACHE.get(key)
    if not item:
        return None
    saved_at, text = item
    if time.time() - saved_at > _CACHE_TTL:
        _CACHE.pop(key, None)
        return None
    return text


def _cache_put(key: str, text: str) -> None:
    if len(_CACHE) >= _CACHE_MAX:
        oldest = min(_CACHE.items(), key=lambda item: item[1][0])[0]
        _CACHE.pop(oldest, None)
    _CACHE[key] = (time.time(), text)


async def answer(student_message: str, api_key: str, model_name: str = NVIDIA_MODEL, profile: dict | None = None) -> str:
    if not api_key:
        return "I'm temporarily unable to answer. No AI API key is configured. Please contact the SSC in Block B."

    docs = find_relevant_docs(student_message)
    context = build_context(docs)
    profile_context = build_profile_context(profile)
    lang = detect_language(student_message)

    # A greeting has a fixed, correct Kazakh wording; no model needed.
    if lang == "kk" and is_kazakh_greeting(student_message):
        return kazakh_greeting(profile)

    # The most common Kazakh questions have a hand-written, correct answer.
    if lang == "kk":
        fixed = kazakh_answer_for(student_message)
        if fixed:
            if docs:
                fixed = f"{fixed}\n\nSource: {_display_source(docs[0])}"
            return fixed

    cache_key = _cache_key(student_message, profile, docs)
    cached = _cache_get(cache_key)
    if cached:
        return cached

    system_prompt = SYSTEM_PROMPT
    question = (
        f"{profile_context}\n\n{context}\n\nStudent question: {student_message}\n\n"
        "Answer the student following the hard rules above. If you cite a source, put it at the end."
    )
    if lang == "kk":
        # The model writes English well and Kazakh badly, so the answer is
        # written in English and then translated sentence by sentence.
        question += "\n\nWrite this answer in English. It is translated into Kazakh afterwards."
    elif lang == "ru":
        question += "\n\nWrite this answer in Russian. Do not use Kazakh, Turkish or English sentences."
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": question},
    ]
    payload = {
        "model": model_name,
        "messages": messages,
        "temperature": 0.3,
        "max_tokens": 700,
        "reasoning": {"effort": "none"},
    }

    try:
        text = await _complete(api_key, payload, timeout=20.0)
        if not text:
            # Empty content usually means the model spent the budget on reasoning.
            retry_payload = dict(payload, max_tokens=2000, reasoning={"effort": "low"})
            retry_payload["temperature"] = 0.4
            text = await _complete(api_key, retry_payload, timeout=25.0)
        if not text:
            print(f"LLM_EMPTY_REPLY lang={lang}")
            return fallback_for(lang, docs, profile)

        if lang == "kk":
            translated = await _translate_kazakh(api_key, model_name, text)
            if not translated or kazakh_issues(translated):
                print(f"LLM_TRANSLATE_RETRY issues={kazakh_issues(translated)}")
                translated = await _translate_kazakh(api_key, model_name, text, temperature=0.05)
            if translated and not kazakh_issues(translated):
                text = translated
            else:
                print(f"LLM_LANGUAGE_FALLBACK lang=kk issues={kazakh_issues(translated)}")
                return fallback_for(lang, docs, profile)
        else:
            issues = language_issues(lang, text)
            if issues:
                repair_messages = messages + [
                    {"role": "assistant", "content": text},
                    {"role": "user", "content": _repair_instruction(lang, issues)},
                ]
                repair_payload = dict(payload, messages=repair_messages, temperature=0.2)
                repaired = await _complete(api_key, repair_payload)
                if repaired and not language_issues(lang, repaired):
                    text = repaired
                else:
                    print(f"LLM_LANGUAGE_FALLBACK lang={lang} issues={issues}")
                    text = fallback_for(lang, docs, profile)
        # Normalize source placement: move "Source:" lines/blocks to the end.
        text = re.sub(r"(?i)\[\s*Source\s*:\s*([^\]]+)\]", r"Source: \1", text)
        lines = [ln.rstrip() for ln in text.strip().splitlines()]
        source_lines = []
        other_lines = []
        for ln in lines:
            is_source = bool(
                re.match(
                    r"(?i)^\s*[^\w\s]{0,3}\s*(?:official\s+source|source|источник|дереккөз)\s*:",
                    ln,
                )
            )
            if not is_source and "/knowledge_base/" in ln.lower() and "source" in ln.lower():
                is_source = True
            if is_source:
                cleaned = ln.strip()
                m = re.search(
                    r"(?:source|источник|дереккөз)\s*:\s*(.+)$",
                    cleaned,
                    flags=re.IGNORECASE,
                )
                if m:
                    val = m.group(1).strip()
                    norm = val.replace("\\", "/")
                    if "/knowledge_base/" in norm or norm.lower().endswith(".md") or norm.lower().startswith("knowledge_base/") or re.search(r"\bcampus_map_and_cabinets\.md\b", norm, flags=re.IGNORECASE):
                        # Not an official source; use community guide label
                        val = "Student Community Guide"
                    if norm.lower().endswith(".md"):
                        base = os.path.splitext(os.path.basename(norm))[0]
                        candidate = base.replace("_", " ").strip()
                        if candidate and "knowledge base" not in candidate.lower():
                            val = candidate if (norm.startswith("http") or "official" in candidate.lower()) else "Student Community Guide"
                    cleaned = f"Source: {val}"
                source_lines.append(cleaned)
            else:
                other_lines.append(ln)
        if source_lines:
            while other_lines and not other_lines[0].strip():
                other_lines.pop(0)
            while other_lines and not other_lines[-1].strip():
                other_lines.pop()
            # dedupe while preserving order
            seen = set()
            uniq_sources = []
            for sline in source_lines:
                key = sline.lower()
                if key not in seen:
                    seen.add(key)
                    uniq_sources.append(sline)
            text = "\n".join(other_lines).strip() + "\n\n" + "\n".join(uniq_sources).strip()
        text = _sanitize_telegram(text)
        text = _strip_unverified_contacts(text, context)
        text = text.strip()
        if text:
            _cache_put(cache_key, text)
        return text
    except httpx.TimeoutException:
        print(f"LLM_TIMEOUT lang={lang}")
        return fallback_for(lang, docs, profile)
    except httpx.HTTPStatusError as exc:
        return f"I'm temporarily unable to answer (API error {exc.response.status_code}). Please contact the SSC in Block B or try again later."
    except Exception as exc:  # pragma: no cover - runtime safety
        return f"I'm temporarily unable to answer. Please contact the SSC in Block B or try again later. ({exc})"
