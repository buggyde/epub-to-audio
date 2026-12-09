"""Read an EPUB and turn its chapters into clean text an English voice can read.

Handles the usual problems in translated web-novel EPUBs: contents pages in the
reading order, chapter titles repeated two or three times, scene-break lines,
translator credits and notes, and Chinese (pinyin) names that an English voice
mispronounces.
"""
import re
import warnings
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

import ebooklib
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
from num2words import num2words
from wordfreq import zipf_frequency

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)  # EPUB XHTML parses fine as HTML

MIN_CHAPTER_CHARS = 200   # spine items with less text (title pages, separators) are skipped
MAX_CHARS = 4000          # Ollama speech input limit is 4,096 characters per request
CHUNK_CHARS = 1200        # target request size: shorter chunks keep the voice's delivery steady
SCENE_BREAK = "* * *"     # marks a longer pause: scene breaks, and after spoken titles
PARAGRAPH_PAUSE_MS = 450  # silence between chunks (chunks always end at a paragraph)
SCENE_PAUSE_MS = 1500     # silence at SCENE_BREAK
BLOCK_TAGS = ["p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote",
              "div", "pre", "td", "dd", "dt"]


@dataclass
class Chapter:
    title: str
    paragraphs: list
    removed: list = field(default_factory=list)  # [(reason, text)]
    section: str = ""                            # enclosing TOC entry, e.g. "Book 1: The Ring"


# Pages that are reference material rather than story (matched anywhere in a non-chapter title)
NOT_STORY = re.compile(r"(?i)\b(chronology|timeline|glossary|credits|copyright|table of contents"
                       r"|character list|list of characters|dramatis personae"
                       r"|about the (author|translator)|acknowledge?ments?)\b")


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


def read_chapters(book):
    """Return (chapters, skipped) in reading order; skipped is [(file name, reason)]."""
    titles = collect_toc_titles(book.toc, {})
    chapters, skipped = [], []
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
            if number and number[1].lower().startswith("ch"):   # a real chapter whose text is missing
                skipped.append((name, f"{EMPTY_CHAPTER}: {', '.join(filter(None, [section, title]))}"))
            elif not paragraphs and chapters:                    # untitled blank page mid-book
                skipped.append((name, f"{EMPTY_CHAPTER}: blank page after '{full_title(chapters[-1])}'"))
            else:
                skipped.append((name, "almost no text"))
        elif looks_like_contents(paragraphs):
            skipped.append((name, "table of contents"))
        elif is_not_story(title):
            skipped.append((name, f"not part of the story: {title}"))
        else:
            chapters.append(Chapter(title or f"Section {len(chapters) + 1}", paragraphs,
                                    section=" ".join(section.split())))
    if len({c.section for c in chapters}) <= 1:  # a single enclosing entry is just the book itself
        for chapter in chapters:
            chapter.section = ""
    return chapters, skipped


EMPTY_CHAPTER = "EMPTY, text missing from the EPUB"
SECTION_PREFIX = re.compile(r"(?i)^((?:book|volume|vol\.?|part)\s*\d+)\s*[,:\-–—]\s*(ch(?:apter)?\.?\s*\d.*)$")


def split_section_prefix(title):
    """'Book 1, Chapter 6 - The Path' -> ('Book 1', 'Chapter 6 - The Path'); others -> ('', title)."""
    match = SECTION_PREFIX.match(title)
    return (match[1], match[2]) if match else ("", title)


def section_label(section):
    """'Book 1: The Ring' -> 'Book 1'; other section titles are returned unchanged."""
    match = TITLE_NUMBER.match(section)
    return f"{match[1].rstrip('.').capitalize()} {int(match[2])}" if match else section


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


def read_metadata(book):
    """Return (title, author); either may be empty."""
    def first(field_name):
        values = book.get_metadata("DC", field_name)
        return values[0][0].strip() if values else ""
    return first("title"), first("creator")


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

JUNK_RULES = [
    ("translator credit", r"(?i)^(translated|translator|edited|editor|proofread|proofreader|tl|tlc|ed|pr)\b\s*(by\b|:)"),
    ("translator note", r"(?i)^[(\[]?\s*(t/?l\s*/?\s*n(ote)?|t/?n|e/?n|translator'?s? notes?|editor'?s? notes?)\s*[:)\]]"),
    ("link or advert", r"(?i)https?://|www\.|patreon|ko-?fi|discord\.gg|support (the )?translat"
                       r"|read (the )?(latest|next|more|advanced) chapters?"),
    ("no words (scene break)", r"^[^A-Za-z0-9]+$"),
]
INLINE_NOTE = re.compile(
    r"\s*[(\[]\s*(t/?l\s*/?\s*n(ote)?|t/?n|tl|e/?n|ed|translator'?s? note|editor'?s? note)\s*[:：][^)\]]*[)\]]",
    re.IGNORECASE)


def drop_reason(paragraph, extra_drops=()):
    """Return why a paragraph should not be read aloud, or None to keep it."""
    for label, pattern in JUNK_RULES:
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
NOTE_HINT = re.compile(r"(?i)=|\bi\.?e\.|\bie\b|\bch\.\s*\d|\blit(\.|erally)|\bnote\b|\bt/?l\b|\bmeans?\b")
FOOTNOTE = re.compile(r"^\d+[.)]\s")                       # [1. In the classical Chinese ...]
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


def bracket_kind(inner, text_before):
    """'note', 'gloss' or 'name' for the contents of [ ] given the text before it.

    A gloss translates the name just before it, so its contents are pinyin or plain
    English: 'Redleaf [Hongye]', 'Dylla [Dai'ya]', 'Golden Crow [Sun]'. Anything else,
    like "Ning's [Starseizing Hand]", is a technique or item name and stays in the story.
    """
    if FOOTNOTE.match(inner) or NOTE_HINT.search(inner):
        return "note"                     # [1. Qi can mean strange] / [One mace = 3 grams]
    if (len(inner.split()) <= 4 and AFTER_NAME.search(text_before)
            and (is_pinyin_phrase(inner) or is_plain_english(inner))):
        return "gloss"
    return "name"


def strip_bracketed(paragraph):
    """Remove bracketed notes and glosses, unwrap bracketed technique names. Return (text, removed)."""
    removed = []

    def replace(match):
        inner = match[2].strip()
        if bracket_kind(inner, paragraph[:match.start()]) == "name":
            return f"{match[1]}{inner}"
        removed.append(match[0].strip())
        return ""
    return BRACKETED.sub(replace, paragraph), removed


def strip_inline(paragraph):
    """Remove inline translator notes, bracketed glosses and Chinese characters. Return (text, [(reason, text)])."""
    removed = [("translator note", m[0].strip()) for m in INLINE_NOTE.finditer(paragraph)]
    text, bracketed = strip_bracketed(INLINE_NOTE.sub("", paragraph))
    removed += [("bracketed name or note", b) for b in bracketed]
    removed += [("Chinese characters", m[0].strip()) for m in CJK.finditer(text)]
    return " ".join(CJK.sub("", text).split()), removed


def clean_chapter(chapter, extra_drops=()):
    """Return a copy of the chapter without junk paragraphs, inline notes or repeated titles."""
    kept, removed = [], []
    keys = {title_key(chapter.title), title_key(full_title(chapter))} - {""}
    for paragraph in chapter.paragraphs:
        # Strip inline notes first, so a footnote with a link doesn't take the story sentence with it
        text, inline = strip_inline(paragraph)
        removed += inline
        if not text:
            continue
        reason = drop_reason(text, extra_drops)
        if reason is None and len(kept) < 3 and title_key(text) in keys:
            reason = "repeated title"
        if reason:
            removed.append((reason, text))
            if reason.startswith("no words") and kept and kept[-1] != SCENE_BREAK:
                kept.append(SCENE_BREAK)          # keep the scene break as a pause
        else:
            kept.append(text)
    while kept and kept[-1] == SCENE_BREAK:
        kept.pop()
    return Chapter(chapter.title, kept, removed, chapter.section)


# ---------- Making text speakable ----------

# "Chapter 12", "Chapter 2014A", "Chapter 924(B)", "Chapter 314.2" (split chapters carry a suffix)
TITLE_NUMBER = re.compile(
    r"(?i)^(chapter|ch\.?|volume|vol\.?|book|part)\s*0*(\d+)(\.\d+|\(?[a-z]\)?(?![a-z]))?[\s\-–—:.]*(.*)$")


def number_suffix(raw):
    """'.2' -> '2', '(b)' -> 'B', None -> ''."""
    return (raw or "").strip(".()").upper()


def spoken_title(title):
    """'Chapter 2014A – Fire God Galaxy' -> 'Chapter two thousand and fourteen A. Fire God Galaxy.'"""
    title = re.sub(r"[\[\]]", "", title)  # 'Chapter 5 - [Soulshaker Art]'
    match = TITLE_NUMBER.match(title)
    if not match:
        return title.rstrip(".") + "."
    kind = "Chapter" if match[1].lower().startswith("ch") else match[1].rstrip(".").capitalize()
    kind = "Volume" if kind == "Vol" else kind
    suffix = number_suffix(match[3])
    if suffix.isdigit():
        suffix = f"part {num2words(int(suffix))}"
    number = num2words(int(match[2])) + (f" {suffix}" if suffix else "")
    rest = match[4].strip().rstrip(".")
    return f"{kind} {number}." + (f" {rest}." if rest else "")


def spell_out_numbers(text):
    """Write digits as words, since the voice reads text literally."""
    text = re.sub(r"\b\d{1,3}(?:,\d{3})+\b", lambda m: num2words(int(m[0].replace(",", ""))), text)
    text = re.sub(r"\b\d+\.\d+\b", lambda m: num2words(Decimal(m[0])), text)
    text = re.sub(r"\b(\d+)(st|nd|rd|th)\b", lambda m: num2words(int(m[1]), to="ordinal"), text)
    text = re.sub(r"\b(1[1-9]\d\d|20\d\d)\b", lambda m: num2words(int(m[0]), to="year"), text)
    return re.sub(r"\b\d+\b", lambda m: num2words(int(m[0])), text)


STRETCHED = re.compile(r"([a-z])\1{2,}")   # 'Whoooosh', 'Ahhhhh' (lowercase only: leaves 'III' alone)


def speech_text(chapter, fixes, announce_section=False):
    """Full text to speak for a cleaned chapter: Book title if it starts one, chapter title, then the body.

    A pause (SCENE_BREAK) follows each title. Stretched sound effects are shortened
    ('Whoooosh' -> 'Whoosh') because voices drag them out awkwardly.
    """
    titles = [spoken_title(chapter.section)] if announce_section and chapter.section else []
    titles.append(spoken_title(chapter.title))
    opening = [part for title in titles for part in (title, SCENE_BREAK)]
    text = "\n\n".join([*opening, *chapter.paragraphs])
    return spell_out_numbers(STRETCHED.sub(r"\1\1", fixes.say(text)))


def plan_speech(text, chunk_chars=CHUNK_CHARS):
    """Turn speech text into [str to speak | int milliseconds of silence], in order."""
    plan = []
    for block in text.split(f"\n\n{SCENE_BREAK}\n\n"):
        block = block.replace(SCENE_BREAK, "").strip()
        if not block:
            continue
        if plan:
            plan.append(SCENE_PAUSE_MS)
        for i, chunk in enumerate(chunk_text(block, min(chunk_chars, MAX_CHARS))):
            if i:
                plan.append(PARAGRAPH_PAUSE_MS)
            plan.append(chunk)
    return plan


def split_long(piece, pattern, limit):
    """Split `piece` on `pattern`, regrouping parts so each is <= limit."""
    parts, current = [], ""
    for part in re.split(pattern, piece):
        candidate = f"{current} {part}".strip()
        if len(candidate) <= limit:
            current = candidate
        else:
            if current:
                parts.append(current)
            current = part
    if current:
        parts.append(current)
    return parts


def chunk_text(text, limit=MAX_CHARS):
    """Split text into chunks <= limit, breaking at paragraphs, then sentences, then words."""
    pieces = []
    for paragraph in text.split("\n\n"):
        if len(paragraph) <= limit:
            pieces.append(paragraph)
            continue
        for sentence in split_long(paragraph, r"(?<=[.!?…])\s+", limit):
            pieces += [sentence] if len(sentence) <= limit else split_long(sentence, r"\s+", limit)
    chunks, current = [], ""
    for piece in pieces:
        candidate = f"{current}\n\n{piece}" if current else piece
        if len(candidate) <= limit:
            current = candidate
        else:
            chunks.append(current)
            current = piece
    if current:
        chunks.append(current)
    return chunks


# ---------- Pinyin names ----------

PINYIN = frozenset("""
a ai an ang ao ba bai ban bang bao bei ben beng bi bian biao bie bin bing bo bu ca cai can cang cao
ce cen ceng cha chai chan chang chao che chen cheng chi chong chou chu chua chuai chuan chuang chui
chun chuo ci cong cou cu cuan cui cun cuo da dai dan dang dao de dei den deng di dian diao die ding
diu dong dou du duan dui dun duo e ei en eng er fa fan fang fei fen feng fo fou fu ga gai gan gang
gao ge gei gen geng gong gou gu gua guai guan guang gui gun guo ha hai han hang hao he hei hen heng
hong hou hu hua huai huan huang hui hun huo ji jia jian jiang jiao jie jin jing jiong jiu ju juan
jue jun ka kai kan kang kao ke kei ken keng kong kou ku kua kuai kuan kuang kui kun kuo la lai lan
lang lao le lei leng li lia lian liang liao lie lin ling liu long lou lu luan lun luo ma mai man
mang mao me mei men meng mi mian miao mie min ming miu mo mou mu na nai nan nang nao ne nei nen neng
ni nian niang niao nie nin ning niu nong nou nu nuan nuo o ou pa pai pan pang pao pei pen peng pi
pian piao pie pin ping po pou pu qi qia qian qiang qiao qie qin qing qiong qiu qu quan que qun ran
rang rao re ren reng ri rong rou ru rua ruan rui run ruo sa sai san sang sao se sen seng sha shai
shan shang shao she shei shen sheng shi shou shu shua shuai shuan shuang shui shun shuo si song sou
su suan sui sun suo ta tai tan tang tao te teng ti tian tiao tie ting tong tou tu tuan tui tun tuo
wa wai wan wang wei wen weng wo wu xi xia xian xiang xiao xie xin xing xiong xiu xu xuan xue xun ya
yan yang yao ye yi yin ying yo yong you yu yuan yue yun za zai zan zang zao ze zei zen zeng zha zhai
zhan zhang zhao zhe zhei zhen zheng zhi zhong zhou zhu zhua zhuai zhuan zhuang zhui zhun zhuo zi
zong zou zu zuan zui zun zuo""".split())

INITIALS = ("zh", "ch", "sh", "b", "p", "m", "f", "d", "t", "n", "l", "g", "k", "h",
            "j", "q", "x", "r", "z", "c", "s")
SAY_INITIAL = {"zh": "j", "q": "ch", "x": "sh", "z": "dz", "c": "ts"}
SAY_FINAL = {
    "a": "ah", "ai": "eye", "an": "ahn", "ang": "ahng", "ao": "ow", "e": "uh", "ei": "ay",
    "en": "un", "eng": "ung", "er": "ar", "i": "ee", "ia": "yah", "ian": "yen", "iang": "yahng",
    "iao": "yow", "ie": "yeh", "in": "in", "ing": "ing", "iong": "yoong", "iu": "yoe", "o": "aw",
    "ong": "oong", "ou": "oh", "u": "oo", "ua": "wah", "uai": "why", "uan": "wahn", "uang": "wahng",
    "ue": "weh", "ui": "way", "un": "wun", "uo": "waw",
}
SAY_AFTER_JQX = {"u": "yoo", "uan": "wen", "un": "yoon", "ue": "weh"}   # u is ü after j, q, x
SAY_WHOLE = {
    "ya": "yah", "yan": "yen", "yang": "yahng", "yao": "yow", "ye": "yeh", "yi": "ee", "yin": "yin",
    "ying": "ying", "yo": "yaw", "yong": "yoong", "you": "yoe", "yu": "yoo", "yuan": "ywen",
    "yue": "yweh", "yun": "yoon", "wa": "wah", "wai": "why", "wan": "wahn", "wang": "wahng",
    "wei": "way", "wen": "wun", "weng": "wung", "wo": "waw", "wu": "woo",
}
TRICKY_INITIALS = {"zh", "q", "x", "z", "c"}
TRICKY_FINALS = {"ao", "ui", "iu", "uo", "ian", "ue", "uai", "iao"}
# Valid pinyin, but almost never in names: a word using one is a Western name (Monica, Cena, Heiden)
RARE_IN_NAMES = {"ca", "ce", "cen", "ne", "nen", "me", "le", "se", "sen", "re", "te", "ke", "ze", "zei",
                 "o", "fo", "fou", "lo", "yo", "den", "dei", "kei", "gei", "nou", "pou", "rua", "shei",
                 "zhei", "pie", "lia", "miu", "diu"}
TRICKY_WHOLE = {"yue", "yuan", "yi", "yao", "wei"}
BUZZ_INITIALS = {"zh", "ch", "sh", "r", "z", "c", "s"}   # their "i" is not "ee"
ENGLISH_WORD_ZIPF = 4.0   # wordfreq score at or above which a word is common English, not a name


def split_syllable(syllable):
    """'zhuang' -> ('zh', 'uang'); 'ai' -> ('', 'ai')."""
    for initial in INITIALS:
        if syllable.startswith(initial) and len(syllable) > len(initial):
            return initial, syllable[len(initial):]
    return "", syllable


@lru_cache(maxsize=None)
def segment_pinyin(word):
    """Split a lowercase word into the fewest pinyin syllables, or None if it isn't pinyin.

    Only the first syllable may start with a vowel (pinyin marks later ones with an
    apostrophe), which keeps English words like 'Acacia' out.
    """
    best = [None] * (len(word) + 1)
    best[0] = []
    for end in range(1, len(word) + 1):
        for start in range(max(0, end - 6), end):
            if start > 0 and word[start] in "aeo":
                continue
            if best[start] is not None and word[start:end] in PINYIN:
                option = best[start] + [word[start:end]]
                if best[end] is None or len(option) < len(best[end]):
                    best[end] = option
    return tuple(best[-1]) if best[-1] else None


def say_syllable(syllable):
    """Respell one pinyin syllable for an English voice: 'xuan' -> 'shwen'."""
    if syllable in SAY_WHOLE:
        return SAY_WHOLE[syllable]
    initial, final = split_syllable(syllable)
    if final == "i" and initial in BUZZ_INITIALS:
        sound = "ur" if initial in ("zh", "ch", "sh", "r") else "uh"
    elif initial in ("j", "q", "x") and final in SAY_AFTER_JQX:
        sound = SAY_AFTER_JQX[final]
    elif initial and final == "ai":
        sound = "igh"
    elif initial and final == "ou":
        sound = "oe"
    else:
        sound = SAY_FINAL[final]
    return SAY_INITIAL.get(initial, initial) + sound


def is_tricky(syllables):
    """True if an English voice is likely to misread these syllables as written."""
    for syllable in syllables:
        initial, final = split_syllable(syllable)
        if (syllable in TRICKY_WHOLE or initial in TRICKY_INITIALS or final in TRICKY_FINALS
                or (final == "i" and initial in BUZZ_INITIALS)):
            return True
    return False


def say_word(syllables):
    return "-".join(say_syllable(s) for s in syllables).capitalize()


def suggest_pronunciations(chapters, min_count=2):
    """Return [(name, respelling, count)] for capitalised pinyin words an English voice would misread.

    A word counts as a name only if it never appears in lowercase and isn't a
    common English word, which keeps 'Can', 'She' or 'Chinese' out.
    """
    capitalised, lowercase = Counter(), set()
    for chapter in chapters:
        for paragraph in chapter.paragraphs:
            for word in re.findall(r"[A-Za-z]+", paragraph):
                if word[0].isupper() and word[1:].islower():
                    capitalised[word] += 1
                elif word.islower():
                    lowercase.add(word)
    suggestions = []
    for word, count in capitalised.items():
        if (count < min_count or len(word) < 2 or word.lower() in lowercase
                or zipf_frequency(word.lower(), "en") >= ENGLISH_WORD_ZIPF):
            continue
        syllables = segment_pinyin(word.lower())
        if syllables and is_tricky(syllables) and not RARE_IN_NAMES.intersection(syllables):
            suggestions.append((word, say_word(syllables), count))
    return sorted(suggestions, key=lambda s: -s[2])


# ---------- Fixes file ----------

@dataclass
class Fixes:
    say_as: dict = field(default_factory=dict)
    drops: list = field(default_factory=list)          # paragraph patterns ("! ...")
    skip_chapters: list = field(default_factory=list)  # chapter title patterns ("!! ...")

    def __post_init__(self):
        names = sorted(self.say_as, key=len, reverse=True)
        self._pattern = re.compile(r"\b(" + "|".join(map(re.escape, names)) + r")\b") if names else None

    def say(self, text):
        """Replace every listed name with how it should be said."""
        if not self._pattern:
            return text
        return re.sub(r"  +", " ", self._pattern.sub(lambda m: self.say_as[m[0]], text))


def load_fixes(path):
    """Parse a fixes file ('Name = Say-as', '! pattern' and '!! pattern' lines)."""
    say_as, drops, skip_chapters = {}, [], []
    for number, raw in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("!"):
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
            raise ValueError(f"{path} line {number}: expected 'Name = Say-as', '! pattern' or '!! pattern'")
    return Fixes(say_as, drops, skip_chapters)


def skip_chapters(chapters, fixes):
    """Return (chapters to read, [(title, reason)]) after the fixes file's '!!' chapter rules."""
    kept, skipped = [], []
    for chapter in chapters:
        if any(p.search(full_title(chapter)) for p in fixes.skip_chapters):
            skipped.append((full_title(chapter), "skipped by your fixes file"))
        else:
            kept.append(chapter)
    return kept, skipped


def write_fixes_file(path, book_title, suggestions):
    """Write a starter fixes file with pronunciation suggestions for the user to review."""
    width = max((len(name) for name, _, _ in suggestions), default=4)
    lines = [
        f'# Fixes for "{book_title}". Edit, add or delete lines, then run convert.',
        "#",
        "#   Name = Say-as    the voice says Say-as wherever Name appears (whole word, case-sensitive)",
        "#   Name =           leaves Name out",
        "#   ! pattern        skips any paragraph matching this regular expression",
        "#   !! pattern       skips whole chapters whose title matches (e.g. !! Side Story)",
        "#",
        "# The suggestions below respell Chinese names so an English voice gets close.",
        "# Listen to a test chapter and adjust. The number after # is how often a name appears.",
        "",
    ]
    lines += [f"{name.ljust(width)} = {said}  # {count}" for name, said, count in suggestions]
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------- Checks for the report ----------

def numbering_problems(chapters):
    """Return (missing, repeated) chapter numbers from 'Chapter N' titles, checked within each Book."""
    seen = Counter()
    for chapter in chapters:
        match = TITLE_NUMBER.match(chapter.title)
        if match and match[1].lower().startswith("ch"):
            seen[(chapter.section, int(match[2]), number_suffix(match[3]))] += 1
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
