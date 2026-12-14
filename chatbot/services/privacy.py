import re

_EMAIL_PATTERN = re.compile(r'\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b')
_PHONE_PATTERN = re.compile(r'\b(?:\+?\d[\d\s().-]{7,}\d)\b')
_STUDENT_REFERENCE_PATTERN = re.compile(r'\b[A-Za-z]{1,6}[-_ ]?\d{3,}\b')
_NAMED_STUDENT_PATTERN = re.compile(
    r'(?i:\b(?:student|learner|mentee)\s+named\s+)'
    r'[A-Za-z][A-Za-z\'-]*(?:\s+[A-Za-z][A-Za-z\'-]*){0,2}'
    r'|(?i:\b(?:student|learner|mentee)\s+)'
    r'([A-Z][A-Za-z\'-]*(?:\s+[A-Z][A-Za-z\'-]*){0,2})',
)
_POSSESSIVE_NAME_PATTERN = re.compile(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)'s\b")


def redact_sensitive_identifiers(text: str, identifiers: tuple[str, ...] = ()) -> str:
    redacted = _EMAIL_PATTERN.sub('[redacted email]', text)
    redacted = _PHONE_PATTERN.sub('[redacted phone]', redacted)
    redacted = _STUDENT_REFERENCE_PATTERN.sub('[redacted reference]', redacted)
    for identifier in sorted((value for value in identifiers if value), key=len, reverse=True):
        redacted = re.sub(re.escape(identifier), '[redacted student]', redacted, flags=re.IGNORECASE)
    redacted = _NAMED_STUDENT_PATTERN.sub('student [redacted]', redacted)
    return _POSSESSIVE_NAME_PATTERN.sub('[redacted person]', redacted)
