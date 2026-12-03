"""Одноразовая генерация файлов озвучки для кассы.

Фразы в кассе фиксированные, поэтому их достаточно сгенерировать ОДИН РАЗ и
возить готовыми WAV. После этого на кассе не нужен ни torch, ни модели.

Запуск (из корня проекта):
    python tools/build_voice.py

Скрипт пишет файлы в  voice/ru/<N>.wav  и  voice/en/<N>.wav  (N = 0..40).

Откуда берётся звук (по убыванию приоритета):
  1) из старого кэша tts_cache/<md5>.npy — если он есть рядом (быстро, без torch);
  2) иначе — синтез через Silero (torch + models/v3_1_ru.pt, models/v3_en.pt).
     torch нужен ТОЛЬКО для этого шага и ТОЛЬКО на этой машине, один раз.

requirements для этого шага: см. requirements-voice.txt (ставить во временное
окружение, в саму кассу их тащить не нужно).
"""
import hashlib
import os
import wave

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TTS_CACHE = os.path.join(ROOT, "tts_cache")
MODELS_DIR = os.path.join(ROOT, "models")
VOICE_DIR = os.path.join(ROOT, "voice")
SAMPLE_RATE = 24000

NUM_WORDS = {
    0: "ноль", 1: "один", 2: "два", 3: "три", 4: "четыре", 5: "пять", 6: "шесть",
    7: "семь", 8: "восемь", 9: "девять", 10: "десять", 11: "одиннадцать",
    12: "двенадцать", 13: "тринадцать", 14: "четырнадцать", 15: "пятнадцать",
    16: "шестнадцать", 17: "семнадцать", 18: "восемнадцать", 19: "девятнадцать",
    20: "двадцать", 21: "двадцать один", 22: "двадцать два", 23: "двадцать три",
    24: "двадцать четыре", 25: "двадцать пять", 26: "двадцать шесть",
    27: "двадцать семь", 28: "двадцать восемь", 29: "двадцать девять",
    30: "тридцать", 31: "тридцать один", 32: "тридцать два", 33: "тридцать три",
    34: "тридцать четыре", 35: "тридцать пять", 36: "тридцать шесть",
    37: "тридцать семь", 38: "тридцать восемь", 39: "тридцать девять", 40: "сорок",
}
NUM_WORDS_EN = {
    0: "zero", 1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six",
    7: "seven", 8: "eight", 9: "nine", 10: "ten", 11: "eleven", 12: "twelve",
    13: "thirteen", 14: "fourteen", 15: "fifteen", 16: "sixteen", 17: "seventeen",
    18: "eighteen", 19: "nineteen", 20: "twenty", 21: "twenty one",
    22: "twenty two", 23: "twenty three", 24: "twenty four", 25: "twenty five",
    26: "twenty six", 27: "twenty seven", 28: "twenty eight", 29: "twenty nine",
    30: "thirty", 31: "thirty one", 32: "thirty two", 33: "thirty three",
    34: "thirty four", 35: "thirty five", 36: "thirty six", 37: "thirty seven",
    38: "thirty eight", 39: "thirty nine", 40: "forty",
}


def ru_text(n: int) -> str:
    return f"Заказ {NUM_WORDS[n]}. Пройдите на кассу!"


def en_text(n: int) -> str:
    return f"Order {NUM_WORDS_EN[n]}, please proceed to the cashier"


def from_cache(text: str):
    """Пробуем взять уже посчитанный звук из старого tts_cache (без torch)."""
    path = os.path.join(TTS_CACHE, hashlib.md5(text.encode("utf-8")).hexdigest() + ".npy")
    if os.path.exists(path):
        try:
            return np.load(path)
        except Exception as e:
            print(f"  ! битый кэш {path}: {e}")
    return None


_models = {}


def from_silero(text: str, lang: str):
    """Фолбэк: синтез через Silero. Грузит torch и модель только при первом вызове."""
    import torch  # тяжёлый импорт — только если кэша не хватило
    if lang not in _models:
        fname = "v3_1_ru.pt" if lang == "ru" else "v3_en.pt"
        path = os.path.join(MODELS_DIR, fname)
        if not os.path.exists(path):
            raise FileNotFoundError(
                f"Нет ни кэша, ни модели {path}. Либо положите tts_cache/ рядом, "
                f"либо models/{fname}."
            )
        _models[lang] = torch.package.PackageImporter(path).load_pickle("tts_models", "model")
    model = _models[lang]
    if lang == "en":
        audio = model.apply_tts(text=text, speaker="en_0", sample_rate=SAMPLE_RATE)
    else:
        audio = model.apply_tts(text=text, sample_rate=SAMPLE_RATE)
    return audio.numpy()


def save_wav(path: str, audio: np.ndarray):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    pcm = np.clip(audio, -1.0, 1.0)
    pcm = (pcm * 32767).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())


def main():
    made, cached, synth = 0, 0, 0
    for lang, textf in (("ru", ru_text), ("en", en_text)):
        for n in range(0, 41):
            text = textf(n)
            audio = from_cache(text)
            if audio is not None:
                cached += 1
            else:
                audio = from_silero(text, lang)
                synth += 1
            save_wav(os.path.join(VOICE_DIR, lang, f"{n}.wav"), audio)
            made += 1
    print(f"Готово: {made} файлов в {VOICE_DIR} (из кэша: {cached}, синтез: {synth})")


if __name__ == "__main__":
    main()
