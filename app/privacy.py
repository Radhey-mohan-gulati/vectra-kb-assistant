"""Mask personal data before it is logged, stored or sent to an AI model.

Example: "I'm Anand Sharma (anand.sharma@vectralogistics.example, +91 9876543210)"
becomes  "I'm [NAME] ([EMAIL], [PHONE])".

Not masked on purpose: extensions like "ext. 4357", error codes like
"ZT-401" or "0x80070005", and dates. Those are needed to answer.

Names are only caught when the user introduces themselves ("I'm Anand Sharma",
"my name is Anand"). A production system would add an NER tool (e.g. Presidio).
"""

import re

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
EMPLOYEE_ID = re.compile(r"\bVX\d{5}\b", re.IGNORECASE)
PHONE_CANDIDATE = re.compile(r"(?<![\w-])\+?\d[\d\s().-]{7,}\d(?![\w-])")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# Intro words in any case; the name itself must be Capitalised. "I'm/this is" need
# first + last name (so "I'm Unable to log in" is not a name); "my name is" needs one.
NAME_AFTER_INTRO = re.compile(r"\b(?i:i['’]m|i am|this is)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)")
NAME_AFTER_MY_NAME = re.compile(r"\b(?i:my name is)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)*)")


def _mask_phone(m: re.Match) -> str:
    digits = re.sub(r"\D", "", m.group(0))
    if 10 <= len(digits) <= 15 and not DATE.fullmatch(m.group(0)):
        return "[PHONE]"
    return m.group(0)


def _mask_name(m: re.Match) -> str:
    return m.group(0).replace(m.group(1), "[NAME]")


def mask_pii(text: str) -> tuple[str, list[str]]:
    """Return (masked_text, what was masked, e.g. ['email', 'phone'])."""
    found: list[str] = []

    def apply(pattern: re.Pattern, repl, label: str, value: str) -> str:
        new = pattern.sub(repl, value)
        if new != value:
            found.append(label)
        return new

    out = apply(EMAIL, "[EMAIL]", "email", text)
    out = apply(EMPLOYEE_ID, "[EMPLOYEE_ID]", "employee_id", out)
    out = apply(PHONE_CANDIDATE, _mask_phone, "phone", out)
    out = apply(NAME_AFTER_MY_NAME, _mask_name, "name", out)
    if "name" not in found:
        out = apply(NAME_AFTER_INTRO, _mask_name, "name", out)
    return out, found
