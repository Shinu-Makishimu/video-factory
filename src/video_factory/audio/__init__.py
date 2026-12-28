QWEN_LANGUAGES = dict(
    en="english",
    ru="russian",
    zh="chinese",
    ja="japanese",
    ko="korean",
    de="german",
    fr="french",
    pt="portuguese",
    es="spanish",
    it="italian",
)


def tts(v, line):
    ref = v.get("reference_audio")
    if v["provider"] == "vieneu":
        if v["language"] != "vi" or line.get("emotion"):
            raise ValueError("VieNeu Nano supports Vietnamese, no emotion control")
        if bool(ref) == bool(v.get("voice")):
            raise ValueError("Choose one voice or reference")
        return dict(v, text=line["text"])
    if v["language"] != "auto" and v["language"] not in QWEN_LANGUAGES.values():
        raise ValueError("Unsupported Qwen3 language")
    s = dict(
        model_type=v["provider"],
        seed=v["seed"],
        prompt=line["text"],
        model_mode=v["language"],
        duration_seconds=60,
        prompt_enhancer="",
    )
    if v["provider"] == "qwen3_tts_base":
        if not ref or line.get("emotion"):
            raise ValueError("Base requires reference and has no emotion control")
        return dict(s, audio_guide=ref, audio_prompt_type="A", alt_prompt="")
    if ref:
        raise ValueError("Use Base for reference audio")
    return dict(s, alt_prompt=" ".join(filter(None, [v["voice"], line.get("emotion")])))


def score(t):
    lyrics = "[Instrumental]" if t["instrumental"] else t["lyrics"]
    if t["instrumental"] and t.get("lyrics"):
        raise ValueError("Instrumental conflicts with lyrics")
    s = dict(
        model_type=t["model"],
        prompt=lyrics,
        alt_prompt=t["prompt"],
        seed=t["seed"],
        duration_seconds=t["duration"],
        num_inference_steps=8,
        prompt_enhancer="",
    )
    if t.get("reference_audio"):
        s.update(audio_prompt_type="B", audio_guide2=t["reference_audio"])
    return s
