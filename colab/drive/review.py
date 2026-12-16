# %run -i /content/review.py  -- every speaker with voice, genders, line count and chapters
import json, re
from collections import Counter, defaultdict
cast = script.load_cast(CAST)
lines_by = Counter(); chapters_by = defaultdict(set); all_lines = []
for f in sorted(SCRIPTS.glob("ch*.json")):
    number = int(re.match(r"ch(\d+)", f.name)[1])
    for line in json.loads(f.read_text(encoding="utf-8")):
        if line.get("speaker") and line["speaker"] != script.NARRATOR and not line.get("scene_break"):
            all_lines.append(line); lines_by[line["speaker"]] += 1; chapters_by[line["speaker"]].add(number)
genders = script.speaker_genders(all_lines)
voice_users = defaultdict(list)
print(f"{'speaker':28} {'voice':14} {'v-sex':6} {'lines-sex':9} {'lines':>5}  chapters")
for name, count in lines_by.most_common():
    key = script.speaker_key(name)
    entry = cast.get(key, (name, "?"))[1]
    voice = script.voice_for(cast, name) if key in cast else "?"
    alias = f"={entry}" if entry != voice else ""
    vg = script.voice_gender(voice) or "?"
    g = genders.get(name, "unknown")
    flag = "  <-- WRONG GENDER" if g in ("male", "female") and vg not in ("?", g) else ("  <-- gender unknown" if g == "unknown" else "")
    ch = sorted(chapters_by[name])
    voice_users[voice].append((name, count))
    print(f"{name[:28]:28} {voice:14} {vg:6} {g:9} {count:5}  {ch[0]}-{ch[-1]}{alias and '  ' + alias}{flag}")
print("\nVoices shared by more than one character (main characters should not share):")
for voice, users in sorted(voice_users.items(), key=lambda kv: -sum(c for _, c in kv[1])):
    if len(users) > 1:
        print(f"  {voice}: " + ", ".join(f"{n} ({c})" for n, c in sorted(users, key=lambda u: -u[1])))


def set_voice(name, value):
    """Change one speaker's line in the cast file (a voice, or another speaker's name for an alias)."""
    text = CAST.read_text(encoding="utf-8").splitlines()
    key = script.speaker_key(name)
    for i, line in enumerate(text):
        left = line.split("#", 1)[0]
        if "=" in left and script.speaker_key(left.split("=", 1)[0]) == key:
            note = line.split("#", 1)[1].strip() if "#" in line else ""
            text[i] = f"{name} = {value}" + (f"  # {note}" if note else "")
            break
    else:
        text.append(f"{name} = {value}")
    CAST.write_text("\n".join(text) + "\n", encoding="utf-8")
    print(f"{name} = {value}")
