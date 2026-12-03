"""Озвучка номеров заказов — воспроизведение заранее сгенерированных WAV.

Почему так, а не синтез «на лету» через нейросеть (как было раньше):
  • фразы фиксированные — «Заказ N. Пройдите на кассу!» для N = 0..40 (RU и EN),
    поэтому их достаточно один раз сгенерировать в WAV и возить с программой;
  • из рантайма полностью убран torch/NeMo/Silero — именно он делал старт
    медленным (≈2 минуты загрузки моделей) и практически не давал собрать
    программу в .exe. Теперь на кассе не нужен ни torch, ни модели, ни интернет.

Готовые файлы лежат в  <BASE_DIR>/voice/ru/<N>.wav  и  <BASE_DIR>/voice/en/<N>.wav.
Сгенерировать их один раз помогает  tools/build_voice.py  (см. README).

Публичный API модуля не менялся: announce(num) и announce_en(num).
"""
import os
import queue
import threading
import wave

import numpy as np
import sounddevice as sd
from django.conf import settings

VOICE_DIR = os.path.join(str(settings.BASE_DIR), "voice")
SAMPLE_RATE = 24000  # частота, в которой сгенерированы файлы

# Очередь фраз на озвучку. Единственный поток ниже (_player_worker) читает из
# неё и реально трогает аудио-устройство — это гарантирует, что
# sd.play()/sd.wait() НИКОГДА не вызываются параллельно из разных потоков.
# Именно параллельный доступ к аудио-устройству ронял программу при быстрых
# повторных нажатиях кнопки вызова.
_play_queue: "queue.Queue[tuple[str, int]]" = queue.Queue()
_MAX_QUEUE_SIZE = 3  # не даём очереди раздуваться, если кнопку долбят

_cache: dict[str, np.ndarray] = {}
_cache_lock = threading.Lock()
_ready_event = threading.Event()  # выставляется, когда аудио-драйвер прогрет


def _wav_path(lang: str, num: int) -> str:
    return os.path.join(VOICE_DIR, lang, f"{num}.wav")


def _load_wav(path: str) -> np.ndarray | None:
    """Читает WAV в float32 [-1..1] (моно). None — если файла нет/битый."""
    if not os.path.exists(path):
        return None
    try:
        with wave.open(path, "rb") as w:
            frames = w.readframes(w.getnframes())
            width = w.getsampwidth()
            channels = w.getnchannels()
        if width == 2:  # int16 — обычный случай
            audio = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
        elif width == 4:
            audio = np.frombuffer(frames, dtype=np.int32).astype(np.float32) / 2147483648.0
        else:  # 8-bit unsigned
            audio = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128) / 128.0
        if channels > 1:  # на всякий случай сводим в моно
            audio = audio.reshape(-1, channels).mean(axis=1)
        return audio
    except Exception as e:  # битый файл не должен ронять кассу
        print(f"[sound] Не удалось прочитать {path}: {e}")
        return None


def _get(lang: str, num: int) -> np.ndarray | None:
    key = f"{lang}/{num}"
    with _cache_lock:
        audio = _cache.get(key)
    if audio is not None:
        return audio
    audio = _load_wav(_wav_path(lang, num))
    if audio is not None:
        with _cache_lock:
            _cache[key] = audio
    return audio


def _player_worker():
    """Единственный поток, которому разрешено вызывать sd.play()/sd.wait()."""
    while True:
        lang, num = _play_queue.get()
        _ready_event.wait()  # ждём прогрева драйвера
        try:
            audio = _get(lang, num)
            if audio is None:
                print(f"[sound] Нет аудио для заказа {num} ({lang})")
            else:
                sd.play(audio, samplerate=SAMPLE_RATE)
                sd.wait()
        except Exception as e:
            print(f"[sound] Ошибка воспроизведения {lang}/{num}: {e}")
        finally:
            _play_queue.task_done()


def _enqueue(lang: str, num: int):
    # Если кассир кликнул много раз подряд и очередь уже полна — оставляем
    # только самые свежие вызовы, старые не актуальны.
    if _play_queue.qsize() >= _MAX_QUEUE_SIZE:
        try:
            while True:
                _play_queue.get_nowait()
                _play_queue.task_done()
        except queue.Empty:
            pass
    _play_queue.put((lang, num))


def announce(num: int):
    """Озвучить номер заказа по-русски. Не блокирует вызывающего."""
    _enqueue("ru", num)


def announce_en(num: int):
    """Озвучить номер заказа по-английски. Не блокирует вызывающего."""
    _enqueue("en", num)


def _warmup():
    """Прогрев аудио-драйвера коротким молчанием + предзагрузка файлов в память.
    Лёгкая операция (без нейросетей) — старт занимает доли секунды."""
    try:
        sd.play(np.zeros(2400, dtype=np.float32), samplerate=SAMPLE_RATE)
        sd.wait()
        for lang in ("ru", "en"):
            for n in range(0, 41):
                _get(lang, n)  # положит в кэш, если файл есть
        print("[sound] Озвучка готова (WAV, без torch)")
    except Exception as e:
        print(f"[sound] Ошибка прогрева: {e}")
    finally:
        _ready_event.set()


# Поток-плеер живёт всё время работы процесса.
threading.Thread(target=_player_worker, daemon=True, name="voice-player").start()
# Прогрев — в фоне, чтобы импорт модуля (и старт Django) не ждал.
threading.Thread(target=_warmup, daemon=True, name="voice-warmup").start()
