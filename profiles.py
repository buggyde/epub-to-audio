"""Rule profiles: which clean-up rules apply to which kind of book.

Every book gets the general rules. Translated Asian web novels also need rules
that would damage an ordinary English novel (removing '[Hongye]' after a name,
translator notes, respelling names), so those only run under their profile.
Add a profile here when a new kind of book needs its own rules.
"""
import re
from dataclasses import dataclass

import pinyin
import textprep


@dataclass(frozen=True)
class Profile:
    name: str
    description: str
    translator_notes: bool = False   # translator credits, TL/N notes, [notes = explanations]
    glosses: bool = False            # remove glosses after names: Redleaf [Hongye], Golden Crow [Sun]
    remove_cjk: bool = False         # remove Chinese/Japanese/Korean characters
    pinyin_names: bool = False       # suggest English respellings for Chinese names


PROFILES = {
    "general": Profile(
        "general",
        "any book: contents and front/back matter pages, repeated titles, scene breaks, "
        "numbered footnotes, links, duplicate and empty chapters"),
    "translated": Profile(
        "translated",
        "general + translator credits and notes, [glosses] after names, Chinese/Japanese/Korean characters",
        translator_notes=True, glosses=True, remove_cjk=True),
    "chinese": Profile(
        "chinese",
        "translated + respelling Chinese (pinyin) names for an English voice",
        translator_notes=True, glosses=True, remove_cjk=True, pinyin_names=True),
}

# Evidence thresholds for auto-detection
MIN_PINYIN_NAMES = 5            # distinct Chinese names
MIN_PINYIN_SHARE = 0.0003       # Chinese-name words per word of text (Coiling Dragon: 0.0005)
MIN_GLOSSES = 5


def translation_evidence(chapters):
    """Count signs of a translated web novel: (translator lines, paragraphs with CJK, name glosses)."""
    translator = cjk = glosses = 0
    for chapter in chapters:
        for paragraph in chapter.paragraphs:
            if any(re.search(p, paragraph) for _, p in textprep.TRANSLATOR_JUNK):
                translator += 1
            if textprep.CJK.search(paragraph):
                cjk += 1
            for match in textprep.BRACKETED.finditer(paragraph):
                if textprep.bracket_kind(match[2].strip(), paragraph[:match.start()],
                                         PROFILES["translated"]) == "gloss":
                    glosses += 1
    return translator, cjk, glosses


def detect_profile(chapters):
    """Return (profile name, reason) from what the book's text contains."""
    words = sum(len(p.split()) for c in chapters for p in c.paragraphs) or 1
    names = pinyin.suggest_pronunciations(chapters)
    uses = sum(count for _, _, count in names)
    translator, cjk, glosses = translation_evidence(chapters)
    evidence = [f"{n} {what}" for n, what in [(translator, "translator notes/credits"),
                                              (cjk, "paragraphs with Chinese characters"),
                                              (glosses, "name glosses")] if n]
    if len(names) >= MIN_PINYIN_NAMES and uses / words >= MIN_PINYIN_SHARE:
        return "chinese", ", ".join([f"{len(names)} Chinese names used {uses:,} times", *evidence])
    if translator >= 2 or cjk or glosses >= MIN_GLOSSES:
        return "translated", ", ".join(evidence)
    return "general", "no signs of a translated web novel"
