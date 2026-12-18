"""Presentation-only cleanup for OOTP's uppercase shortlist names."""
import re


def display_player_name(value):
    """Normalize all-caps names while preserving deliberately mixed-case names."""
    name = str(value or '').strip()
    if not name.isupper():
        return name
    result = name.title()
    result = re.sub(r'\bMc([a-z])', lambda m: 'Mc' + m[1].upper(), result)
    # Common Mac names cannot be handled by a blanket prefix rule (Macias).
    for plain, styled in (('Mackenzie', 'MacKenzie'), ('Macdonald', 'MacDonald'),
                          ('Macarthur', 'MacArthur'), ('Macbride', 'MacBride')):
        result = re.sub(r'\b' + plain + r'\b', styled, result)
    words = result.split()
    for i, word in enumerate(words):
        if i and word.lower() in {'van', 'von', 'de', 'del', 'den', 'der', 'da', 'dos', 'la'}:
            words[i] = word.lower()
    if len(words) > 2 and words[-1].upper() in {'II', 'III', 'IV', 'V', 'VI', 'VII', 'VIII', 'IX'}:
        words[-1] = words[-1].upper()
    return ' '.join(words)
