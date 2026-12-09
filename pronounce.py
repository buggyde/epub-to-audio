"""Pronunciation pass: an LLM suggests English respellings for a book's unusual names.

Names come from pinyin.capitalised_names (always capitalised, not common English words).
Names the fixes file already covers are skipped, so the Chinese respellings that `check`
writes (and anything the owner typed) are left alone. Suggestions are appended to the
fixes file as ordinary 'Name = Say-as' lines, marked so the owner can check them by ear.
"""
import re
from collections import Counter

from wordfreq import zipf_frequency

import pinyin
import script

MIN_COUNT = 3            # a name must appear this often to be worth asking about
MAX_NAMES = 200          # most frequent names sent per book
BATCH = 100              # names per request
WORD = r"[^\W\d_]+(?:['’-][^\W\d_]+)*"   # letters in any alphabet, so 'Fëanor' and "Gil-galad" stay whole

PROMPT = """These names come from the book "{title}" by {author}. An English text-to-speech voice
reads written words the way an English speaker would guess them.

For each name it would get wrong, give a respelling in plain English syllables, separated by
hyphens, that makes the voice say it the way the book means. Capitalise only the first letter
(the voice spells out capital letters): for example Fëanor = Fay-ah-nor, Xiao = Shyow,
Nuwa = Noo-wah, Hermione = Her-my-oh-nee.
Leave out names the voice would already say correctly.

Return ONLY a JSON object mapping each name you respell to its respelling.

Names:
{names}"""

RESPELLING = re.compile(r"^[A-Z]?[a-z][a-z' -]{0,39}$")   # no capitals after the first: they get spelled out


POSSESSIVE = re.compile(r"['’]s$")
ENGLISH_ZIPF = 2.5       # rarer English words (Elysium 2.7, Leviathan 3.1) the voice already knows
COMPOUND_PART_ZIPF = 3.0  # both halves of a made-up compound are English words (High + dragon)


def singulars(word):
    """The word and its possible singulars ('Divinities' -> divinity, 'Daos' -> dao), lowercase."""
    lower = word.lower()
    forms = [lower]
    if lower.endswith("ies"):
        forms.append(lower[:-3] + "y")
    if lower.endswith("es"):
        forms.append(lower[:-2])
    if lower.endswith("s") and not lower.endswith("ss"):
        forms.append(lower[:-1])
    return forms


def is_english(word):
    """A word an English voice already says right: a real English word (or its plural), or two
    joined (Highdragon)."""
    lower = word.lower()
    if any(zipf_frequency(form, "en") >= ENGLISH_ZIPF for form in singulars(word)):
        return True
    return any(zipf_frequency(lower[:i], "en") >= COMPOUND_PART_ZIPF
               and zipf_frequency(lower[i:], "en") >= COMPOUND_PART_ZIPF
               for i in range(3, len(lower) - 2))


def candidates(chapters, fixes, profile):
    """[(name, count)] most frequent first, worth asking the LLM about.

    Leaves out names the fixes file already covers, English words and compounds, and, when
    the profile respells Chinese names, pinyin names: pinyin.py decides those (it deliberately
    leaves easy ones like Feng alone). Possessives count towards their name ("Ning’s" is Ning).
    """
    names = Counter()
    for word, count in pinyin.capitalised_names(chapters, 1, WORD).items():
        names[POSSESSIVE.sub("", word)] += count
    return [(name, count) for name, count in names.most_common()
            if count >= MIN_COUNT and name not in fixes.say_as and not is_english(name)
            and not (profile.pinyin_names and any(pinyin.segment_pinyin(f) for f in singulars(name)))][:MAX_NAMES]


def valid_respelling(name, said):
    """A usable suggestion: plain letters (capital only first), hyphens, spaces or apostrophes,
    and not the name itself."""
    said = " ".join(str(said or "").split())
    return bool(RESPELLING.match(said)) and said.replace("-", "").lower() != name.lower()


def ask_respellings(client, models, title, author, names):
    """{name: respelling} from the first model that answers each batch; bad answers are dropped."""
    found = {}
    for start in range(0, len(names), BATCH):
        batch = names[start:start + BATCH]
        prompt = (PROMPT.replace("{title}", title).replace("{author}", author or "unknown")
                  .replace("{names}", "\n".join(batch)))
        for model in models:
            try:
                reply = client.chat.completions.create(model=model, temperature=0,
                                                       messages=[{"role": "user", "content": prompt}])
                answer = script.json_object(reply.choices[0].message.content or "")
            except Exception as err:   # try the next model
                print(f"      {model}: {type(err).__name__}: {str(err)[:120]}", flush=True)
                continue
            found.update({name: " ".join(str(answer[name]).split()) for name in batch
                          if name in answer and valid_respelling(name, answer[name])})
            break
    return found


def append_suggestions(path, rows, model):
    """Add [(name, respelling, count)] to the end of the fixes file, as ordinary fixes lines."""
    if not rows:
        return
    width = max(len(name) for name, _, _ in rows)
    lines = ["", f"# Respellings suggested by {model}. Listen (sample / a test chapter) and correct",
             "# or delete any that sound wrong. The number after # is how often a name appears.", ""]
    lines += [f"{name.ljust(width)} = {said}  # {count} (LLM)" for name, said, count in rows]
    text = path.read_text(encoding="utf-8")
    path.write_text(text + ("" if text.endswith("\n") else "\n") + "\n".join(lines) + "\n", encoding="utf-8")
