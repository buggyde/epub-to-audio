# %run -i /content/review.py  -- every speaker with voice, gender, line count and chapters
print(script.format_cast_summary(script.cast_summary(script.load_cast(CAST), SCRIPTS)))


def set_voice(name, value):
    """Change one speaker's line in the cast file (a voice, a blend, or another speaker's name for an alias)."""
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
