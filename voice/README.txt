Сюда кладутся файлы озвучки номеров заказов:

    voice/ru/0.wav .. voice/ru/40.wav
    voice/en/0.wav .. voice/en/40.wav

Они нужны программе в рантайме (их проигрывает orders/sound.py).
Сгенерировать их ОДИН РАЗ:

    python tools/build_voice.py

Скрипт возьмёт звук из старого tts_cache/ (если он рядом) или синтезирует
через Silero (нужен torch + models/, см. requirements-voice.txt).
После генерации положите папку voice/ в сборку/установщик.
