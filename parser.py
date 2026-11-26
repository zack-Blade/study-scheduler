"""
Smart Exam-Prep Scheduler — Phase 2: Syllabus PDF Parser

Goal: extract topic headings from a syllabus/manual PDF.
Approach: headings in this document are BOLD, body text is not —
so we detect headings by font weight, not font size.
"""

import re
import sys

import pdfplumber


def extract_lines(pdf_path: str) -> list[dict]:
    """
    Reads the PDF and returns a list of lines, each as:
    {"text": "...", "bold": True/False, "size": float}
    """
    lines = []
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            chars_by_line = {}
            for char in page.chars:
                key = round(char["top"], 1)   # groups characters sitting on the same line
                chars_by_line.setdefault(key, []).append(char)

            for top in sorted(chars_by_line):
                chars = chars_by_line[top]
                text = "".join(c["text"] for c in chars).strip()
                if not text:
                    continue
                is_bold = "700" in chars[0]["fontname"] or "Bold" in chars[0]["fontname"]
                font_size = round(chars[0]["size"], 1)
                lines.append({"text": text, "bold": is_bold, "size": font_size})
    return lines


# Marker words and number, e.g. "Chapter:-03", "Module 1:-", "Unit 4"
_MARKER = r"(?:Practical|Unit|Chapter|Module|Topic)[\s\x00.:\-]*\d+\b"
_TOP_LEVEL = re.compile(rf"^{_MARKER}[\s\x00.:\-]*(.+)$", re.IGNORECASE)
_ONLY_MARKER = re.compile(rf"^{_MARKER}$", re.IGNORECASE)


def _tidy(text: str) -> str:
    return " ".join(text.replace("\x00", " ").split())


def extract_topics(pdf_path: str) -> list[str]:
    """
    Returns top-level topic headings: bold lines that start with
    'Practical/Unit/Chapter/Module/Topic N'.
    If the rest of the line is just another marker ("Module 1:- Chapter 4"),
    the real title is on the next bold line, so we use that.
    """
    lines = extract_lines(pdf_path)
    topics = []

    for i, line in enumerate(lines):
        if not line["bold"]:
            continue
        match = _TOP_LEVEL.match(line["text"])
        if not match:
            continue
        title = _tidy(match.group(1))
        if _ONLY_MARKER.match(title) and i + 1 < len(lines) and lines[i + 1]["bold"]:
            title = _tidy(lines[i + 1]["text"])
        if title:
            topics.append(title)

    return topics


def extract_topics_by_aim(pdf_path: str) -> list[str]:
    """
    Extracts topic titles from lines starting with 'Aim:'.
    The aim can span several lines, so keep reading until a stop marker
    like 'Code:-' or 'Output:-'.
    """
    lines = extract_lines(pdf_path)
    topics = []

    aim_pattern = re.compile(r"^Aim\s*[:\-]*\s*(.+)$", re.IGNORECASE)
    stop_pattern = re.compile(r"^(Code|Output|\d+\s*\([a-zA-Z]\)|\d+[a-zA-Z]?\s*[:\-])", re.IGNORECASE)

    i = 0
    while i < len(lines):
        match = aim_pattern.match(lines[i]["text"])
        if match:
            collected = [match.group(1)]
            j = i + 1
            while j < len(lines) and not stop_pattern.match(lines[j]["text"]):
                collected.append(lines[j]["text"])
                j += 1

            full_title = _tidy(" ".join(collected))
            if full_title:
                topics.append(full_title)

            i = j   # skip the lines we just consumed
        else:
            i += 1

    return topics


def clean_topic_name(name: str) -> str:
    """Strips stray leading punctuation and brackets wrapping the whole name."""
    name = re.sub(r"^[\s\-–—:.•]+", "", name).strip()
    if name.startswith("(") and name.endswith(")"):
        name = name[1:-1].strip()
    return name


def extract_topics_auto(pdf_path: str) -> list[str]:
    """Bold-heading detection first, then 'Aim:' lines as fallback."""
    topics = extract_topics(pdf_path) or extract_topics_by_aim(pdf_path)
    return [clean_topic_name(t) for t in topics]


if __name__ == "__main__":
    # usage: python parser.py uploads/somefile.pdf
    for t in extract_topics_auto(sys.argv[1]):
        print(" -", t)