"""Pinyin (Chinese romanisation) helpers: spot Chinese names and respell them for an English voice.

An English voice reads 'Xiao' as 'Zee-ow' and 'Qin' as 'Kwin'. These helpers split a
word into pinyin syllables and respell it ('Xiao' -> 'Shyow', 'Qin' -> 'Chin').
"""
import re
from collections import Counter
from functools import lru_cache

from wordfreq import zipf_frequency

ENGLISH_WORD_ZIPF = 4.0   # wordfreq score at or above which a word is common English, not a name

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


def capitalised_names(chapters, min_count=2, word_pattern=r"[A-Za-z]+"):
    """Counter of words that look like names: always capitalised, used at least `min_count`
    times, and not common English words, which keeps 'Can', 'She' or 'Chinese' out."""
    capitalised, lowercase = Counter(), set()
    for chapter in chapters:
        for paragraph in chapter.paragraphs:
            for word in re.findall(word_pattern, paragraph):
                if word[0].isupper() and word[1:].islower():
                    capitalised[word] += 1
                elif word.islower():
                    lowercase.add(word)
    return Counter({word: count for word, count in capitalised.items()
                    if count >= min_count and len(word) >= 2 and word.lower() not in lowercase
                    and zipf_frequency(word.lower(), "en") < ENGLISH_WORD_ZIPF})


def suggest_pronunciations(chapters, min_count=2):
    """Return [(name, respelling, count)] for capitalised pinyin words an English voice would misread."""
    suggestions = []
    for word, count in capitalised_names(chapters, min_count).items():
        syllables = segment_pinyin(word.lower())
        if syllables and is_tricky(syllables) and not RARE_IN_NAMES.intersection(syllables):
            suggestions.append((word, say_word(syllables), count))
    return sorted(suggestions, key=lambda s: -s[2])
