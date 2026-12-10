"""Read an EPUB and turn its chapters into clean text an English voice can read.

General rules (contents pages, repeated titles, scene breaks, footnotes) apply to
every book. Rules for translated web novels (translator notes, name glosses,
Chinese characters) are switched on by the book's profile; see profiles.py.
"""
import re
import warnings
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from itertools import product
from pathlib import Path

import ebooklib
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
from num2words import num2words
from wordfreq import zipf_frequency

from pinyin import ENGLISH_WORD_ZIPF, segment_pinyin

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)  # EPUB XHTML parses fine as HTML

MIN_CHAPTER_CHARS = 200   # spine items with less text (title pages, separators) are skipped
MAX_CHARS = 600           # longest piece spoken in one request; longer sentences split at commas, then words
SCENE_BREAK = "* * *"     # marks a longer pause: scene breaks, and after spoken titles
PARAGRAPH_PAUSE_MS = 650  # silence after a paragraph
SCENE_PAUSE_MS = 1500     # silence at SCENE_BREAK
# Each sentence is spoken on its own, then a pause sized by how it ends (owner found one long
# request per 1,200 characters rushed): '.' short, '?' '!' a little longer, '…' or '—' trailing off longest
SENTENCE_PAUSE_MS = 300
QUESTION_PAUSE_MS = 380
TRAILING_PAUSE_MS = 550
BLOCK_TAGS = ["p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote",
              "div", "pre", "td", "dd", "dt"]


@dataclass
class Chapter:
    title: str
    paragraphs: list
    removed: list = field(default_factory=list)  # [(reason, text)]
    section: str = ""                            # enclosing TOC entry, e.g. "Book 1: The Ring"


# Pages that aren't story (matched anywhere in a title that isn't 'Chapter N'): reference pages
# in web novels, and the front and back matter of published books
NOT_STORY = re.compile(r"(?i)\b(chronology|timeline|glossary|terminology of|credits|copyright|table of contents"
                       r"|character list|list of characters|dramatis personae"
                       r"|about the (author|translator|publisher)|acknowledge?ments?|dedication"
                       r"|(also|other books) by|praise for|newsletter|bibliography|sneak peek|excerpt from)\b")


# ---------- Reading the EPUB ----------

def collect_toc_titles(entries, titles, section=""):
    """Fill `titles` with {href_without_fragment: (title, enclosing section title)} from an EPUB TOC tree."""
    for entry in entries:
        if isinstance(entry, tuple):
            node, children = entry
            if getattr(node, "href", None):
                titles.setdefault(node.href.split("#")[0], (node.title, section))
            collect_toc_titles(children, titles, node.title)
        elif getattr(entry, "href", None):
            titles.setdefault(entry.href.split("#")[0], (entry.title, section))
    return titles


def is_not_story(title):
    """True for reference pages like 'Linley Chronology' or 'Credits' (never for 'Chapter N' titles)."""
    return not TITLE_NUMBER.match(title) and bool(NOT_STORY.search(title))


def make_soup(html):
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "sup"]):  # sup = footnote markers
        tag.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    return soup


def block_paragraphs(soup):
    """Return the text of each innermost block element, keeping inline text (em, span) joined."""
    blocks = [b for b in soup.find_all(BLOCK_TAGS) if not b.find(BLOCK_TAGS)]
    raw = [b.get_text() for b in blocks] if blocks else [soup.get_text("\n")]
    lines = (" ".join(line.split()) for text in raw for line in text.split("\n"))
    return [line for line in lines if line]


def first_heading(soup):
    heading = soup.find(["h1", "h2", "h3"])
    return " ".join(heading.get_text().split()) if heading else None


def looks_like_contents(paragraphs):
    """True for a contents page: mostly short lines that start with Chapter/Volume or a number."""
    if len(paragraphs) < 10:
        return False
    entries = sum(1 for p in paragraphs
                  if len(p) < 150 and re.match(r"(?i)(chapter|ch\.|volume|vol\.|book|part|\d+[.\s])", p))
    return entries / len(paragraphs) >= 0.6


def looks_like_index(paragraphs):
    """True for a back-of-book index: mostly short entries ending in page numbers ('Isil Quenya name
    of the Moon. 114-5') or cross-referencing ('Grey-elves See Sindar.')."""
    if len(paragraphs) < 30:
        return False
    entries = sum(1 for p in paragraphs if len(p) < 200
                  and re.search(r"\d+(\s*[-–]\s*\d+)?\s*$|\bSee (also )?[A-Z(]", p))
    return entries / len(paragraphs) >= 0.5


def read_chapters(book):
    """Return (chapters, skipped) in reading order; skipped is [(file name, reason)].

    A contents entry often points at a heading-only page with the text on the next,
    untitled page (Calibre splits chapters this way). Its title then carries over to
    that page; it is only reported empty if the next page has a title of its own.
    """
    titles = collect_toc_titles(book.toc, {})
    chapters, skipped, waiting = [], [], None   # waiting: (file, title, section) of a heading-only page

    def report_empty(page):
        name, title, section = page
        skipped.append((name, f"{EMPTY_CHAPTER}: {', '.join(filter(None, [section, title]))}"))

    for idref, _ in book.spine:
        item = book.get_item_with_id(idref)
        if item is None or item.get_type() != ebooklib.ITEM_DOCUMENT:
            continue
        name = item.get_name()
        soup = make_soup(item.get_content())
        paragraphs = block_paragraphs(soup)
        toc_title, section = titles.get(name, ("", ""))
        title = " ".join((toc_title or first_heading(soup) or "").split())
        if not section:
            section, title = split_section_prefix(title)
        if sum(map(len, paragraphs)) < MIN_CHAPTER_CHARS:
            number = TITLE_NUMBER.match(title)
            if number and number["kind"].lower().startswith("ch"):   # a chapter page with no text (yet)
                if waiting:
                    report_empty(waiting)
                waiting = (name, title, section)
            elif not paragraphs and chapters:                       # untitled blank page mid-book
                skipped.append((name, f"{EMPTY_CHAPTER}: blank page after '{full_title(chapters[-1])}'"))
            else:
                skipped.append((name, "almost no text"))
            continue
        if waiting:
            if toc_title:          # this page has its own title, so the waiting chapter really is empty
                report_empty(waiting)
            else:                  # this page is the waiting chapter's text
                _, title, section = waiting
            waiting = None
        if looks_like_contents(paragraphs):
            skipped.append((name, "table of contents"))
        elif looks_like_index(paragraphs):
            skipped.append((name, "index"))
        elif is_not_story(title):
            skipped.append((name, f"not part of the story: {title}"))
        else:
            chapters.append(Chapter(title or f"Section {len(chapters) + 1}", paragraphs,
                                    section=" ".join(section.split())))
    if waiting:
        report_empty(waiting)
    if chapters and sum(len("".join(c.paragraphs)) for c in chapters) / len(chapters) > REBUILD_AVG_CHARS:
        chapters, front = rebuild_chapters(chapters)   # e.g. a PDF conversion split into files by size
        skipped += front
    if len({c.section for c in chapters}) <= 1:  # a single enclosing entry is just the book itself
        for chapter in chapters:
            chapter.section = ""
    return chapters, skipped


# ---------- Rebuilding chapters for books with no usable structure ----------

REBUILD_AVG_CHARS = 60000     # 'chapters' averaging more than this mean the files aren't chapters
SECTION_HEADING = re.compile(r"(?i)^(book|part|volume)\s+(\d+|[a-z]+)$")   # 'Book 1', 'Book Two'
LABELLED = re.compile(r"(?i)^((?:appendix|prologue|epilogue|interlude|afterword|foreword|preface)"
                      r"(?:\s+(?:[IVXLC]+|\d+)\b)?)[\s:.\-–—]*")
WORD_NUMBERS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split())}


def chapter_separator(paragraphs):
    """The symbol-only line repeated most often ('= = = = = =') if it occurs 3+ times, else None."""
    lines = Counter(p for p in paragraphs if re.fullmatch(r"[^A-Za-z0-9]+", p))
    line, count = lines.most_common(1)[0] if lines else (None, 0)
    return line if count >= 3 else None


def is_heading_line(text):
    """Short line without sentence punctuation at the end: 'Book Two', 'MUAD'DIB', 'Appendix I: ...'."""
    return len(text) <= 120 and not re.search(r"[.!?,;\"”’]$", text)


def section_name(heading_lines):
    """['Book Two', "MUAD'DIB"] -> "Book 2: Muad'Dib"; None if this isn't a Book/Part heading."""
    match = SECTION_HEADING.match(heading_lines[0]) if heading_lines else None
    if not match:
        return None
    number = WORD_NUMBERS.get(match[2].lower(), match[2])
    name = f"{match[1].capitalize()} {number}"
    subtitle = " ".join(heading_lines[1:])
    return f"{name}: {subtitle.title() if subtitle.isupper() else subtitle}" if subtitle else name


def split_heading(paragraphs, limit=3):
    """Return (heading lines, rest): up to `limit` leading heading lines."""
    count = 0
    while count < min(limit, len(paragraphs) - 1) and is_heading_line(paragraphs[count]):
        count += 1
    return paragraphs[:count], paragraphs[count:]


def rebuild_chapters(chapters):
    """Re-split a book whose files aren't chapters at its repeated separator line.

    Text before the first chapter is front matter (title, copyright, converter
    credits) and is dropped, except a 'Book 1' heading at its end. Headings like
    'Book Two' / 'MUAD'DIB' start a Book section; other headings ('Appendix I: ...')
    become the chapter title; untitled chapters are numbered within their Book.
    Returns (chapters, [(name, reason)] for dropped parts).
    """
    paragraphs = [p for c in chapters for p in c.paragraphs]
    separator = chapter_separator(paragraphs)
    if not separator:
        return chapters, []
    segments, current = [], []
    for paragraph in paragraphs:
        if paragraph == separator:
            segments.append(current)
            current = []
        else:
            current.append(paragraph)
    segments.append(current)

    rebuilt, skipped, section, number, carried = [], [], "", 0, []
    for index, segment in enumerate(segments):
        # A 'Book N' heading at the end of a segment (front matter) belongs to the next one
        tail = next((i for i in range(max(0, len(segment) - 3), len(segment))
                     if SECTION_HEADING.match(segment[i])), None)
        heading_tail, segment = (segment[tail:], segment[:tail]) if tail is not None else ([], segment)
        heading, body = split_heading(carried + segment)
        carried = heading_tail
        if index == 0 or sum(map(len, body)) < MIN_CHAPTER_CHARS:
            if segment:
                skipped.append(("text before chapter 1" if index == 0 else f"part {index + 1}",
                                "front matter or almost no text"))
            continue
        label = LABELLED.match(heading[0] if heading else body[0])
        if (name := section_name(heading)):
            section, number, title = name, 1, "Chapter 1"
        elif label:   # 'Appendix III: Report on...' (title may be glued to the text or wrap lines)
            word, *numeral = label[1].split()
            section, title = "", " ".join([word.capitalize(), *(n.upper() for n in numeral)])
            rest = (heading + body)[0][label.end():].strip()
            body = ([rest] if rest else []) + (heading + body)[1:]
        elif heading:
            section, title, body = "", heading[0], heading[1:] + body
        else:
            number += 1
            title = f"Chapter {number}"
        if is_not_story(title):
            skipped.append((title, f"not part of the story: {title}"))
        else:
            rebuilt.append(Chapter(title, body, section=section))
    return rebuilt, skipped


EMPTY_CHAPTER = "EMPTY, text missing from the EPUB"
SECTION_PREFIX = re.compile(r"(?i)^((?:book|volume|vol\.?|part)\s*\d+)\s*[,:\-–—]\s*(ch(?:apter)?\.?\s*\d.*)$")


def split_section_prefix(title):
    """'Book 1, Chapter 6 - The Path' -> ('Book 1', 'Chapter 6 - The Path'); others -> ('', title)."""
    match = SECTION_PREFIX.match(title)
    return (match[1], match[2]) if match else ("", title)


def section_label(section):
    """'Book 1: The Ring' -> 'Book 1'; other section titles are returned unchanged."""
    match = TITLE_NUMBER.match(section)
    return f"{match['kind'].rstrip('.').capitalize()} {int(match['num'])}" if match else section


def full_title(chapter):
    """Chapter title including its Book/Volume, e.g. 'Book 10, Chapter 1: Delia and Linley'."""
    if not chapter.section:
        return chapter.title
    label = section_label(chapter.section)
    return chapter.title if label.lower() in chapter.title.lower() else f"{label}, {chapter.title}"


def section_starts(chapters):
    """[bool] per chapter: True where a new Book/Volume begins, so its title can be announced."""
    starts, previous = [], None
    for chapter in chapters:
        starts.append(bool(chapter.section) and chapter.section != previous)
        previous = chapter.section
    return starts


PLACEHOLDER_TITLE = re.compile(r"(?i)^(untitled|unknown|book)?[\w ]*_\d+|\d+\s*-\s*\d+\s*$|^(untitled|unknown)\b")


def read_metadata(book):
    """Return (title, author); either may be empty. Placeholder titles ('book_15: 0-1199') count as empty."""
    def first(field_name):
        values = book.get_metadata("DC", field_name)
        return values[0][0].strip() if values else ""
    title = first("title")
    return ("" if PLACEHOLDER_TITLE.search(title) else title), first("creator")


def cover_image(book):
    """Return (file extension, bytes) of the cover, or None."""
    images = list(book.get_items_of_type(ebooklib.ITEM_IMAGE))
    meta_ids = [attrs.get("content") for _, attrs in book.get_metadata("OPF", "cover")]
    candidates = (list(book.get_items_of_type(ebooklib.ITEM_COVER))
                  + [i for i in images if i.get_id() in meta_ids or "cover" in i.get_name().lower()]
                  + (images if len(images) == 1 else []))
    for item in candidates:
        ext = Path(item.get_name()).suffix.lower()
        if ext in (".jpg", ".jpeg", ".png"):
            return ext, item.get_content()
    return None


# ---------- Cleaning ----------

GENERAL_JUNK = [
    ("link or advert", r"(?i)https?://|www\.|patreon|ko-?fi|discord\.gg|support (the )?translat"
                       r"|read (the )?(latest|next|more|advanced) chapters?|^\(?click here\b"),
    ("no words (scene break)", r"^[^A-Za-z0-9]+$"),
]
TRANSLATOR_JUNK = [
    ("translator credit", r"(?i)^(translated|translator|edited|editor|proofread|proofreader|tl|tlc|ed|pr)\b\s*(by\b|:)"),
    ("translator note", r"(?i)^[(\[]?\s*(t/?l\s*/?\s*n(ote)?|t/?n|e/?n|translator'?s? notes?|editor'?s? notes?)\s*[:)\]]"),
]
INLINE_NOTE = re.compile(
    r"\s*[(\[]\s*(t/?l\s*/?\s*n(ote)?|t/?n|tl|e/?n|ed|translator'?s? note|editor'?s? note)\s*[:：][^)\]]*[)\]]",
    re.IGNORECASE)


def drop_reason(paragraph, profile, extra_drops=()):
    """Return why a paragraph should not be read aloud, or None to keep it."""
    rules = GENERAL_JUNK + (TRANSLATOR_JUNK if profile.translator_notes else [])
    for label, pattern in rules:
        if re.search(pattern, paragraph):
            return label
    if any(p.search(paragraph) for p in extra_drops):
        return "matched your fixes file"
    return None


def title_key(text):
    """Normalise a title so 'Chapter 0002 Peculiar Stone.' matches 'Chapter 2 - Peculiar Stone'."""
    text = re.sub(r"(?i)\bchapter\b|\bch\.", " ", text)
    text = re.sub(r"\b0+(\d)", r"\1", text)
    return re.sub(r"[^a-z0-9]", "", text.lower())


BRACKETED = re.compile(r"(\s*)\[([^\[\]]{1,3000})\]")
# Translator notes start with a marker ('TL –', 'Note –', "Translator's note –"); short explanations
# ('One mace = 3 grams') give themselves away with these words. A bracket that merely contains
# 'note' is story text, e.g. a system message: '[Beep! ... Please take note!]'
NOTE_START = re.compile(r"(?i)^(t/?l|t/?n|e/?n|note|(translator|editor|author)[’']?s? notes?)\b")
NOTE_HINT = re.compile(r"(?i)=|\bi\.?e\.|\bie\b|\bch\.\s*\d|\blit(\.|erally)|\bmeans?\b")
SHORT_NOTE_CHARS = 80
# Footnote markers [1] [a] [*]; notes [1. In the classical...] and [1 If you want to re-read...]
# (one digit then a capitalised sentence: '[108 Swords of...]' and '[14 Hours 23 Minutes...]' are story);
# leftover web widgets [collapse] [spoiler]
FOOTNOTE = re.compile(r"^(\d+|[a-z]|\*+)$|^\d+[.)]\s|^[1-9]\s+[A-Z][a-z]*(\s+\S+){3,}"
                      r"|^(?i:collapse|expand|spoiler|show|hide)(?i: all)?$")
# 'Redleaf [Hongye]', 'Golden Crow [Sun]' - not 'The [Raindrop Sutra]' or 'Ning’s [Starseizing Hand]'
AFTER_NAME = re.compile(r"\b(?!(?:The|A|An|His|Her|Its|My|Your|Our|Their|This|That|These|Those)\b)"
                        r"[A-Z][\w’'\-]*(?<![’']s)\s*$")
CJK = re.compile(r"\s*[(（]?[　-〿㐀-鿿豈-﫿＀-￯]+[)）]?")


def is_pinyin_phrase(text):
    """True for glosses like "Dai'ya", "Ha'mu'lin" or "dou qi"."""
    words = [w for w in re.split(r"[\s’'\-]+", text.lower()) if w]
    return bool(words) and all(w.isalpha() and segment_pinyin(w) for w in words)


def is_plain_english(text):
    """True if every word is common English ('Sun', 'the Way', 'Heaven, Earth, Man')."""
    words = re.findall(r"[A-Za-z]+", text)
    return bool(words) and all(zipf_frequency(w.lower(), "en") >= ENGLISH_WORD_ZIPF for w in words)


def bracket_kind(inner, text_before, profile):
    """'note', 'gloss' or 'text' for the contents of [ ] given the text before it.

    Numbered footnotes ([1. ...]) are notes in any book. Under a translated-novel
    profile, explanations ([One mace = 3 grams]) are notes too, and a gloss
    translating the name just before it ('Redleaf [Hongye]', 'Golden Crow [Sun]')
    is removed. Anything else, like "Ning's [Starseizing Hand]", is story text:
    the words stay, the brackets go.
    """
    if FOOTNOTE.match(inner):
        return "note"
    if profile.translator_notes and (NOTE_START.match(inner)
                                     or (len(inner) <= SHORT_NOTE_CHARS and NOTE_HINT.search(inner))):
        return "note"
    if (profile.glosses and len(inner.split()) <= 4 and AFTER_NAME.search(text_before)
            and (is_pinyin_phrase(inner) or is_plain_english(inner))):
        return "gloss"
    return "text"


def strip_bracketed(paragraph, profile):
    """Remove bracketed notes and glosses, unwrap other brackets. Return (text, removed)."""
    removed = []

    def replace(match):
        inner = match[2].strip()
        if bracket_kind(inner, paragraph[:match.start()], profile) == "text":
            return f"{match[1]}{inner}"
        removed.append(match[0].strip())
        return ""
    return BRACKETED.sub(replace, paragraph), removed


def strip_inline(paragraph, profile):
    """Remove inline notes, glosses and (per profile) CJK characters. Return (text, [(reason, text)])."""
    removed = []
    if profile.translator_notes:
        removed += [("translator note", m[0].strip()) for m in INLINE_NOTE.finditer(paragraph)]
        paragraph = INLINE_NOTE.sub("", paragraph)
    text, bracketed = strip_bracketed(paragraph, profile)
    removed += [("bracketed name or note", b) for b in bracketed]
    if profile.remove_cjk:
        removed += [("Chinese characters", m[0].strip()) for m in CJK.finditer(text)]
        text = CJK.sub("", text)
    return " ".join(text.split()), removed


def rejoin_broken(paragraphs):
    """Join paragraphs split mid-sentence (a PDF conversion artefact): no end punctuation + lowercase next."""
    joined = []
    for paragraph in paragraphs:
        if joined and re.fullmatch(r"[a-z]{1,3}", paragraph) and re.search(r"[A-Za-z]$", joined[-1]):
            joined[-1] += paragraph                       # word split across lines: 'Blue Cit' + 'y'
        elif joined and re.match(r"[a-z]", paragraph) and not re.search(r"[.!?:;\"”’'—)\]\-]$", joined[-1]):
            joined[-1] = f"{joined[-1]} {paragraph}"
        else:
            joined.append(paragraph)
    return joined


def clean_chapter(chapter, profile, extra_drops=()):
    """Return a copy of the chapter without junk paragraphs, inline notes or repeated titles."""
    kept, removed, title = [], [], chapter.title
    keys = {title_key(chapter.title), title_key(full_title(chapter))} - {""}
    for paragraph in rejoin_broken(chapter.paragraphs):
        # Strip inline notes first, so a footnote with a link doesn't take the story sentence with it
        text, inline = strip_inline(paragraph, profile)
        removed += inline
        if not text:
            continue
        reason = drop_reason(text, profile, extra_drops)
        if reason is None and len(kept) < 3 and keys:
            key = title_key(text)
            if key in keys:
                reason = "repeated title"
            elif any(len(k) >= 8 and key.startswith(k) and len(key) - len(k) <= 3 for k in keys):
                reason, title = "repeated title", text    # fuller title: 'Marvel Blue Cit' -> '...City'
        if reason:
            removed.append((reason, text))
            if reason.startswith("no words") and kept and kept[-1] != SCENE_BREAK:
                kept.append(SCENE_BREAK)          # keep the scene break as a pause
        else:
            kept.append(text)
    while kept and kept[-1] == SCENE_BREAK:
        kept.pop()
    if kept and is_chapter_name(title, kept[0]):
        if TITLE_NUMBER.match(kept[0]):                   # 'Chapter 1307B' + 'Chapter 1307B – Divine Dream Space'
            removed.append(("repeated title", kept[0]))
            title = kept.pop(0)
        else:                                             # 'Chapter 1' + 'Of the Beginning of Days'
            removed.append(("chapter name moved into the title", kept[0]))
            title = f"{title}: {kept.pop(0)}"
    return Chapter(title, kept, removed, chapter.section)


def is_chapter_name(title, first_line):
    """True if `title` is a bare number ('Chapter 1') and `first_line` reads like its name."""
    match = TITLE_NUMBER.match(title)
    return bool(match and not match["rest"] and first_line != SCENE_BREAK
                and is_heading_line(first_line) and len(first_line.split()) <= 15
                and re.match(r"[A-Z]", first_line))


# ---------- Making text speakable ----------

# "Chapter 12", "Chapter 2014A", "Chapter 924(B)", "Chapter 314.2" (split chapters carry a suffix),
# "Chapter 582 and 583" / "Chapter 582-583" (combined chapters; '1 - 3 Heads' with spaces is not a range)
TITLE_NUMBER = re.compile(
    r"(?i)^(?P<kind>chapter|ch\.?|volume|vol\.?|book|part)\s*0*(?P<num>\d+)"
    r"(?P<suffix>\.\d+|\(?[a-z]\)?(?![a-z]))?"
    r"(?:(?:\s+(?:and|&|to)\s+|[-–])0*(?P<last>\d+)\b)?"
    r"[\s\-–—:.]*(?P<rest>.*)$")


def number_suffix(raw):
    """'.2' -> '2', '(b)' -> 'B', None -> ''."""
    return (raw or "").strip(".()").upper()


ROMAN_TITLE = re.compile(r"^((?i:chapter|book|part|volume|appendix))\s+([IVXLCDM]+)\b")   # numerals must be capitals
ROMAN_VALUES = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}


def roman_to_int(numeral):
    """'XIV' -> 14."""
    values = [ROMAN_VALUES[c] for c in numeral]
    return sum(-v if v < nxt else v for v, nxt in zip(values, values[1:] + [0]))


def spoken_title(title):
    """'Chapter 2014A – Fire God Galaxy' -> 'Chapter two thousand and fourteen A. Fire God Galaxy.'"""
    title = re.sub(r"[\[\]]", "", title)  # 'Chapter 5 - [Soulshaker Art]'
    title = ROMAN_TITLE.sub(lambda m: f"{m[1]} {roman_to_int(m[2])}", title)  # 'Chapter IV' -> 'Chapter 4'
    match = TITLE_NUMBER.match(title)
    if not match:
        return title.rstrip(".") + "."
    kind = "Chapter" if match["kind"].lower().startswith("ch") else match["kind"].rstrip(".").capitalize()
    kind = "Volume" if kind == "Vol" else kind
    suffix = number_suffix(match["suffix"])
    if suffix.isdigit():
        suffix = f"part {num2words(int(suffix))}"
    number = num2words(int(match["num"])) + (f" {suffix}" if suffix else "")
    if match["last"]:
        kind, number = f"{kind}s", f"{number} and {num2words(int(match['last']))}"
    rest = match["rest"].strip().rstrip(".")
    return f"{kind} {number}." + (f" {rest}." if rest else "")


def spell_out_numbers(text):
    """Write digits as words, since the voice reads text literally."""
    text = re.sub(r"\b\d{1,3}(?:,\d{3})+\b", lambda m: num2words(int(m[0].replace(",", ""))), text)
    text = re.sub(r"\b\d+\.\d+\b", lambda m: num2words(Decimal(m[0])), text)
    text = re.sub(r"\b(\d+)(st|nd|rd|th)\b", lambda m: num2words(int(m[1]), to="ordinal"), text)
    text = re.sub(r"\b(1[1-9]\d\d|20\d\d)\b", lambda m: num2words(int(m[0]), to="year"), text)
    return re.sub(r"\b\d+\b", lambda m: num2words(int(m[0])), text)


def shorten_stretched(word):
    """'Whoooosh' -> 'Whoosh', 'RUUUUUUMMMMBLLLLE' -> 'RUUMBLE': vowel runs to two, consonant runs to one.

    Roman numerals ('III', 'XXX') are left alone.
    """
    if re.fullmatch(r"[IVXLCDM]+", word):
        return word
    return re.sub(r"([A-Za-z])\1{2,}", lambda m: m[1] * (2 if m[1].lower() in "aeiou" else 1), word)


def calm_shouting(paragraph):
    """A line that is only a shouted sound effect ('BOOM!', 'RUMBLE!!') -> 'Boom!' so it isn't spelled out."""
    if len(paragraph.split()) <= 4 and re.fullmatch(r"[^a-z]*[A-Z]{3,}[^a-z]*", paragraph):
        return paragraph.capitalize()
    return paragraph


def speech_text(chapter, fixes, announce_section=False):
    """Full text to speak for a cleaned chapter: Book title if it starts one, chapter title, then the body.

    A pause (SCENE_BREAK) follows each title. Sound effects are tamed: stretched letters
    shortened and shouted lines put in normal case, since voices drag out or spell them.
    """
    opening = [part for title in spoken_titles(chapter, announce_section) for part in (title, SCENE_BREAK)]
    return speakable("\n\n".join([*opening, *(calm_shouting(p) for p in chapter.paragraphs)]), fixes)


def spoken_titles(chapter, announce_section=False):
    """Titles read at the start of a chapter: the Book title if it starts one, then the chapter title."""
    titles = [spoken_title(chapter.section)] if announce_section and chapter.section else []
    return titles + [spoken_title(chapter.title)]


def speakable(text, fixes):
    """Apply the speech rules to written text: dashes, respellings, broken characters, stretched words, numbers."""
    text = re.sub(r"\s*--+\s*", "—", text)          # typewriter dashes: 'But--' -> 'But—', a pause
    text = drop_broken_chars(fixes.say(text))       # broken letters not fixed in the fixes file: drop the '?'
    text = re.sub(r"[A-Za-z]+", lambda m: shorten_stretched(m[0]), text)
    return spell_out_numbers(text)


def plan_speech(text):
    """Turn speech text into [str to speak | int milliseconds of silence]: sentences, paragraphs, scenes."""
    plan = []
    for block in text.split(f"\n\n{SCENE_BREAK}\n\n"):
        block = block.replace(SCENE_BREAK, "").strip()
        if not block:
            continue
        if plan:
            plan.append(SCENE_PAUSE_MS)
        for i, paragraph in enumerate(p for p in block.split("\n\n") if p.strip()):
            if i:
                plan.append(PARAGRAPH_PAUSE_MS)
            plan += sentence_plan(paragraph)
    return plan


# A sentence ends at . ! ? or … (plus any closing quote or bracket) before a space and a capital,
# digit or opening quote. Abbreviations like 'Mr.' don't end one.
SENTENCE_END = re.compile(r"[.!?…]+[\"”’)\]]*(?=\s+[\"“‘(\[]?[A-Z0-9])")
ABBREVIATION = re.compile(r"(?:^|\s)(?:Mr|Mrs|Ms|Dr|St|Mt|Jr|Sr|Prof|Gen|Capt|Lt|Col|Sgt|vs|etc|No)\.$")


def split_sentences(text):
    """Split a passage into sentences, keeping every character."""
    sentences, start = [], 0
    for m in SENTENCE_END.finditer(text):
        if ABBREVIATION.search(text[start:m.end()]):
            continue
        sentences.append(text[start:m.end()].strip())
        start = m.end()
    if text[start:].strip():
        sentences.append(text[start:].strip())
    return sentences


def sentence_pause(sentence):
    """Silence after a sentence, from how it ends."""
    end = sentence.rstrip("\"”’)] ")
    if end.endswith(("…", "...", "—", "-")):
        return TRAILING_PAUSE_MS
    if end.endswith(("?", "!")):
        return QUESTION_PAUSE_MS
    return SENTENCE_PAUSE_MS


COMMA_PAUSE_MS = 150      # between the pieces of a sentence too long for one request


def sentence_plan(text):
    """[sentence | ms of silence] for one passage, with no pause at the end."""
    plan = []
    for sentence in split_sentences(text):
        for i, piece in enumerate(split_long(sentence, MAX_CHARS)):
            if plan:
                plan.append(COMMA_PAUSE_MS if i else sentence_pause(plan[-1]))
            plan.append(piece)
    return plan


def split_long(sentence, limit):
    """Split a sentence longer than `limit` at commas, semicolons and colons, then at spaces."""
    if len(sentence) <= limit:
        return [sentence]
    for pattern in (r"(?<=[,;:])\s+", r"\s+"):
        parts, current = [], ""
        for part in re.split(pattern, sentence):
            candidate = f"{current} {part}".strip()
            if len(candidate) <= limit or not current:
                current = candidate
            else:
                parts.append(current)
                current = part
        parts.append(current)
        if all(len(part) <= limit for part in parts):
            return parts
        sentence_parts = parts
    return [piece[i:i + limit] for piece in sentence_parts for i in range(0, len(piece), limit)]


# ---------- Broken characters ----------

# A '?' where an accented letter was lost in conversion: 'F?anor' (between letters), or at the end
# of a capitalised name carrying on the sentence: 'Aul? and Yavanna', 'Manw?,'. A real question mark
# ends a sentence or a quotation ('faster?”', 'Who? He'), so those are left alone.
# Each match ends with the broken '?': either just the '?' (between letters) or 'Name?' (end of a name).
# ('Where is Paul? she asked herself.' is a real question: unquoted thoughts, Dune.)
BROKEN_CHAR = re.compile(r"(?<=[A-Za-z])\?(?=[A-Za-z])|\b[A-Z][A-Za-z\-]*[a-z]\?"
                         r"(?=[,;:]|\s+(?!(?:he|she|they|i|we|you|it)\b)[a-z])")


def drop_broken_chars(text):
    """Remove broken-character '?'s ('F?anor' -> 'Fanor', 'Aul? and' -> 'Aul and'); real questions stay."""
    return BROKEN_CHAR.sub(lambda m: m[0][:-1], text)
GUESS_LETTERS = "aeiouáéíóúâêîôûäëïöü"
GUESS_LANGUAGES = ("en", "fr", "de", "es")
MIN_GUESS_ZIPF = 1.0


def broken_words(chapters):
    """Counter of words containing a broken-character '?' ('F?anor': 244)."""
    counts = Counter()
    for chapter in chapters:
        for paragraph in chapter.paragraphs:
            spans = set()
            for match in BROKEN_CHAR.finditer(paragraph):
                start, end = match.start(), match.end()
                while start and (paragraph[start - 1].isalpha() or paragraph[start - 1] in "-?"):
                    start -= 1
                while end < len(paragraph) and (paragraph[end].isalpha() or paragraph[end] in "-?"):
                    end += 1
                spans.add((start, end))
            counts.update(paragraph[s:e] for s, e in spans)
    return counts


def guess_spelling(word):
    """Best accented spelling for a broken word ('F?anor' -> 'Fëanor'), or None if unsure.

    Only accented guesses count: a plain-letter guess usually finds an unrelated
    common word ('E?l' -> 'Eel' instead of 'Eöl').
    """
    if word.count("?") > 2:
        return None
    best_score, best = 0.0, None
    for letters in product(GUESS_LETTERS, repeat=word.count("?")):
        candidate = word
        for letter in letters:
            candidate = candidate.replace("?", letter, 1)
        if candidate.isascii():
            continue
        score = max(zipf_frequency(candidate.lower(), lang) for lang in GUESS_LANGUAGES)
        if score > best_score:
            best_score, best = score, candidate
    return best if best_score >= MIN_GUESS_ZIPF else None


# ---------- Fixes file ----------

@dataclass
class Fixes:
    say_as: dict = field(default_factory=dict)
    drops: list = field(default_factory=list)          # paragraph patterns ("! ...")
    skip_chapters: list = field(default_factory=list)  # chapter title patterns ("!! ...")
    profile: str = ""                                  # rule profile ("@profile chinese")

    def __post_init__(self):
        names = sorted(self.say_as, key=len, reverse=True)
        # whole words; lookarounds rather than \b so names ending in '?' (broken characters) match
        self._pattern = (re.compile(r"(?<![\w?])(" + "|".join(map(re.escape, names)) + r")(?![\w?])")
                         if names else None)

    def say(self, text):
        """Replace every listed name with how it should be said."""
        if not self._pattern:
            return text
        return re.sub(r"  +", " ", self._pattern.sub(lambda m: self.say_as[m[0]], text))

    def repair(self, text):
        """Fix only broken characters ('F?anor' -> 'Fëanor'), for text people read, such as chapter
        marks; pronunciation respellings ('Xingxuan = Shing-shwen') are for the voice only."""
        if not self._pattern:
            return text
        return self._pattern.sub(lambda m: self.say_as[m[0]] if "?" in m[0] else m[0], text)


def load_fixes(path):
    """Parse a fixes file ('@profile name', 'Name = Say-as', '! pattern' and '!! pattern' lines)."""
    say_as, drops, skip_chapters, profile = {}, [], [], ""
    for number, raw in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("@profile"):
            words = line.split("#")[0].split()   # '@profile chinese  # detected: ...'
            profile = words[1] if len(words) > 1 else ""
        elif line.startswith("!"):
            target, pattern = (skip_chapters, line[2:]) if line.startswith("!!") else (drops, line[1:])
            try:
                target.append(re.compile(pattern.strip()))
            except re.error as err:
                raise ValueError(f"{path} line {number}: bad pattern ({err})") from err
        elif "=" in line:
            name, said = line.split("=", 1)
            name, said = name.strip(), said.split(" #")[0].strip()
            if not name:
                raise ValueError(f"{path} line {number}: nothing before '='")
            say_as[name] = said
        else:
            raise ValueError(f"{path} line {number}: expected '@profile', 'Name = Say-as', '! pattern' or '!! pattern'")
    return Fixes(say_as, drops, skip_chapters, profile)


def skip_chapters(chapters, fixes):
    """Return (chapters to read, [(title, reason)]) after the fixes file's '!!' chapter rules."""
    kept, skipped = [], []
    for chapter in chapters:
        if any(p.search(full_title(chapter)) for p in fixes.skip_chapters):
            skipped.append((full_title(chapter), "skipped by your fixes file"))
        else:
            kept.append(chapter)
    return kept, skipped


def write_fixes_file(path, book_title, profile_name, reason, profile_names, suggestions, broken=()):
    """Write a starter fixes file: the profile, name respellings and broken-character repairs to review.

    `suggestions` is [(name, respelling, count)]; `broken` is [(word, guess or None, count)].
    """
    width = max((len(name) for name, _, _ in [*suggestions, *broken]), default=4)
    lines = [
        f'# Fixes for "{book_title}". Edit, add or delete lines, then run check again.',
        "#",
        f"#   @profile name    which rules to use: {', '.join(profile_names)}",
        "#   Name = Say-as    the voice says Say-as wherever Name appears (whole word, case-sensitive)",
        "#   Name =           leaves Name out",
        "#   ! pattern        skips any paragraph matching this regular expression",
        "#   !! pattern       skips whole chapters whose title matches (e.g. !! Side Story)",
        "",
        f"@profile {profile_name}  # detected: {reason}",
        "",
    ]
    if suggestions:
        lines += ["# Respellings of Chinese names so an English voice gets close. Listen to a test",
                  "# chapter and adjust. The number after # is how often a name appears.", ""]
    lines += [f"{name.ljust(width)} = {said}  # {count}" for name, said, count in suggestions]
    if broken:
        lines += ["", "# Broken characters: the EPUB has '?' where a letter was lost. Guesses are marked",
                  "# (guessed) - check them. For the rest, remove the leading # and type the right",
                  "# spelling; until then the '?' is simply left out when spoken.", ""]
        lines += [f"{word.ljust(width)} = {guess}  # {count} (guessed)" if guess
                  else f"# {word.ljust(width)} =   # {count}" for word, guess, count in broken]
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------- Checks for the report ----------

def numbering_problems(chapters):
    """Return (missing, repeated) chapter numbers from 'Chapter N' titles, checked within each Book."""
    seen = Counter()
    for chapter in chapters:
        match = TITLE_NUMBER.match(chapter.title)
        if match and match["kind"].lower().startswith("ch"):
            first = int(match["num"])
            last = int(match["last"]) if match["last"] and int(match["last"]) > first else first
            for n in range(first, last + 1):
                seen[(chapter.section, n, number_suffix(match["suffix"]))] += 1
    missing, repeated = [], []
    for section in dict.fromkeys(s for s, _, _ in seen):
        prefix = f"{section_label(section)} ch " if section else ""
        numbers = {n for s, n, _ in seen if s == section}
        missing += [f"{prefix}{n}" for n in sorted(set(range(min(numbers), max(numbers) + 1)) - numbers)]
        repeated += [f"{prefix}{n}{x}" for (s, n, x), c in seen.items() if s == section and c > 1]
    return missing, repeated


def drop_identical_chapters(chapters):
    """Return (chapters without word-for-word repeats, [(repeated title, earlier title)])."""
    first_seen, kept, dropped = {}, [], []
    for chapter in chapters:
        key = "\n".join(chapter.paragraphs)
        if key in first_seen:
            dropped.append((chapter.title, first_seen[key]))
        else:
            first_seen[key] = chapter.title
            kept.append(chapter)
    return kept, dropped


def unusual_characters(chapters):
    """Return [(title, sample)] for chapters containing CJK, broken or invisible characters."""
    pattern = re.compile(r"[　-鿿가-힯＀-￯�​-‏]")
    found = []
    for chapter in chapters:
        for paragraph in chapter.paragraphs:
            match = pattern.search(paragraph)
            if match:
                start = max(0, match.start() - 30)
                found.append((chapter.title, paragraph[start:match.end() + 30]))
                break
    return found
