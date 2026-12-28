"""Give every speaking character one reference recording for the whole film."""

from pathlib import Path

from video_factory.audio import tts
from video_factory.postprocessing import Cache, media
from video_factory.providers.local import job, verify_workers

DESIGNER = "qwen3_tts_voicedesign"
# Plain sentences, so no word of a film can leak from the sample.
SAMPLES = {
    "english": "The morning train leaves at nine. I packed a warm coat, two books and some bread for the road.",
    "russian": "Утренний поезд уходит в девять. Я взял тёплое пальто, две книги и немного хлеба в дорогу.",
    "german": "Der Morgenzug fährt um neun. Ich habe einen warmen Mantel, zwei Bücher und etwas Brot dabei.",
    "french": "Le train du matin part à neuf heures. J'ai pris un manteau chaud, deux livres et du pain.",
    "spanish": "El tren de la mañana sale a las nueve. Llevo un abrigo, dos libros y algo de pan.",
}


def speakers(doc):
    names = [
        beat["say"]["who"]
        for shot in doc["shots"]
        for beat in shot["beats"]
        if "say" in beat
    ]
    return list(dict.fromkeys(names))


def design(folder, entry, language, seed):
    raw = job(
        folder / "job",
        tts(
            dict(provider=DESIGNER, language=language, seed=seed, voice=entry["voice"]),
            dict(text=SAMPLES[language]),
        ),
    )
    return media.ff(
        folder / "voice.wav",
        "-i",
        raw,
        "-af",
        "silenceremove=start_periods=1:start_threshold=-45dB,loudnorm=I=-18:TP=-2",
        "-t",
        12,
        "-ac",
        1,
        "-ar",
        32000,
    )


def voices(doc, root, config):
    """Return recordings by character. A character without a voice stays free."""
    language = doc.get("language", "English").lower()
    cache = Cache(Path(root))
    result = {}
    for number, name in enumerate(speakers(doc)):
        entry = doc["cast"][name]
        if "voice_sample" in entry:
            result[name] = entry["voice_sample"]
        elif "voice" in entry:
            # Only the timbre is taken, so a foreign sample beats a voice that drifts.
            spoken = language if language in SAMPLES else "english"
            if DESIGNER not in config.get("installed", []):
                continue
            verify_workers(config, [DESIGNER])
            seed = doc["seed"] + number
            result[name] = str(
                cache.stage(
                    "voice",
                    [entry["voice"], spoken, seed, SAMPLES[spoken]],
                    lambda tmp: design(tmp, entry, spoken, seed),
                )
            )
    return result
