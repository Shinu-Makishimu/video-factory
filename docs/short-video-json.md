# Правила: JSON для короткого видео

Один файл описывает один ролик. Формат: сценарий v4, [схема](../schemas/scenario.v4.schema.json). Полный справочник полей: [configuration.md](configuration.md). Здесь только то, что нужно для ролика примерно от 5 до 60 секунд, который генерирует H3.

## Готовый шаблон

Вертикальный ролик на 15 секунд с речью, титром и музыкой. Картинки не нужны: первый кадр создаёт Qwen Image.

```json
{
  "version": 4,
  "title": "Coffee in the rain",
  "duration_seconds": 15,
  "characters": {
    "barista": {
      "appearance": "Woman about 30, short dark curly hair, green canvas apron over a white T-shirt, calm low voice"
    }
  },
  "generation": {
    "width": 576,
    "height": 1024,
    "aspect_ratio": "9:16",
    "seed": 4101
  },
  "scenes": [
    {
      "id": "main",
      "duration_seconds": 15,
      "starting_frame": {"strategy": "generated"},
      "opening_composition": "The barista stands behind a wooden counter, waist-up, facing the camera. One empty white cup stands on the counter in front of her",
      "environment": "Small coffee shop, rain on the window at left, brass espresso machine at right. Furniture stays fixed",
      "visual_style": "Photorealistic, natural skin texture, shallow depth of field",
      "camera": "Locked vertical medium shot at eye level. No zoom, pan or cuts",
      "lighting": "Soft grey daylight from the window, one warm lamp above the counter",
      "props": {"cup": "empty on the counter"},
      "actions": [
        {
          "id": "pour",
          "duration_seconds": 5,
          "actors": ["barista"],
          "action": "She pours coffee from a steel jug into the cup in one slow movement, then puts the jug down.",
          "transitions": {"cup": {"from": "empty on the counter", "to": "full on the counter"}}
        },
        {
          "id": "speak",
          "duration_seconds": 5,
          "actors": ["barista"],
          "action": "She looks up at the camera and speaks with a slight smile, hands resting on the counter.",
          "emotion": "warm"
        },
        {
          "id": "offer",
          "duration_seconds": "remaining",
          "actors": ["barista"],
          "action": "She slides the full cup towards the camera and stays still, lips closed.",
          "transitions": {"cup": {"from": "full on the counter", "to": "full, close to the camera"}}
        }
      ],
      "dialogue": [
        {
          "action_id": "speak",
          "speaker": "barista",
          "language": "Russian",
          "emotion": "warm",
          "text": "В такой дождь кофе всегда вкуснее."
        }
      ],
      "constraints": ["Exactly one person and one cup", "Only the barista speaks, once"],
      "negative_instructions": ["on-screen text", "extra limbs", "scene cuts", "background music"],
      "ending_composition": "The full cup is large in the foreground, the barista is behind it",
      "finish": {
        "mix": {"native": 1, "music": 0.15},
        "music": {
          "enabled": true,
          "provider": "wangp",
          "model": "ace_step_v1_5_turbo_lm_1_7b",
          "prompt": "Quiet lo-fi jazz, soft piano and brushes",
          "instrumental": true,
          "duration": 15,
          "seed": 4102,
          "fade_out": 1.5
        },
        "output": {
          "style": {"position": "bottom", "size": 40, "margin": 90},
          "overlays": [{"start": 10.5, "end": 14.5, "text": "Кофе за углом"}]
        }
      }
    }
  ]
}
```

## 1. Файл

- UTF-8, строгий JSON: без комментариев и висячих запятых. Неизвестное поле даёт ошибку.
- Обязательны `version: 4`, `title`, `scenes` и `duration_seconds` (последнее можно опустить, если задан `soundtrack`).
- Храните свои сценарии в `private/`. Пути к файлам считаются от папки, где лежит сам JSON.
- ID сцен, ассетов и персонажей: латиница, цифры, `_` и `-`. ID сцен уникальны в файле, ID действий уникальны в сцене.

## 2. Длительность

- Сумма сцен равна длительности ролика, сумма действий равна длительности сцены. Последнему элементу можно дать `"remaining"`, и он займёт остаток.
- Частота H3 всегда 24 кадра/с. Берите значения, кратные 0,5 с: они точно попадают на кадр. В ролике из одной сцены 10.01 с не пройдёт проверку.
- **До 20 секунд на сцену** H3 снимает одним запросом. Более длинная сцена делится на запросы, склеенные по последнему кадру, и на стыке возможен сдвиг. Лучше разбить её на сцены самостоятельно.
- Минимальный запрос к H3: 124 кадра (около 5,2 с). Сцена короче будет сгенерирована с запасом и обрезана.
- Не задавайте `frame_count`, `window_frames` и `mode`: они вычисляются сами. Общий `frame_count` ломает ролик со сценами разной длины.

## 3. Размер кадра и seed

| Формат | `width` × `height` | `aspect_ratio` |
|---|---|---|
| Вертикальный | 576 × 1024 | `9:16` |
| Горизонтальный | 1024 × 576 | `16:9` |
| Квадрат | 768 × 768 | `1:1` |

- Обе стороны кратны 32, поэтому 1080 × 1920 в `generation` недопустимо. Чтобы получить такой файл, задайте `finish.output.width` и `height`: это простое масштабирование. `finish.output.seedvr2` с полем `seed` увеличивает кадр вдвое нейросетью.
- Один `aspect_ratio` размер не меняет. По умолчанию кадр 1024 × 576, для вертикали нужны все три поля.
- `seed` обязателен. Для другого дубля поменяйте его. Для сцены можно задать свой в `scenes[].generation.seed`.
- Не меняйте `steps` (только 8) и `fps` (только 24).

## 4. Первый кадр

У каждой H3-сцены есть `starting_frame`:

| `strategy` | Когда | Что ещё нужно |
|---|---|---|
| `generated` | Нет готового кадра | `opening_composition`; референсы по желанию |
| `provided` | Есть готовый первый кадр | `asset` с ID картинки; её пропорции должны совпадать с кадром |
| `reference_only` | Есть фото героя или товара, начало свободное | Хотя бы один элемент в `references` |

`previous_frame: true` продолжает сцену с последнего кадра предыдущей. Для первой сцены это недоступно. `starting_frame` всё равно обязателен, но его стратегия не используется.

## 5. Герои, товары, места

- Картинки перечислите в `assets`: `"hero": "hero.png"`. В сцене укажите их в `references` с полями `asset`, `role` и `description`. Роли: `character`, `environment`, `prop` (сюда же товар), `other`. Не больше 9 на сцену.
- В `description` пишите, что взять из картинки и что игнорировать: «match the bottle shape and label, ignore the background».
- У персонажа есть `appearance` (текст), `reference_assets` (картинки) или и то и другое. Каждая его картинка должна быть в `references` сцены с ролью `character`.
- Без `cast` в промпт сцены попадают **все** персонажи файла. Если героев несколько, перечисляйте нужных. Для кадров без людей ставьте `"cast": []`.
- Не пишите `<Picture 1>` сами: нумерация расставляется автоматически.

## 6. Действия

- Одно действие равно одному видимому событию. Ориентир: 3–5 секунд на действие, 3–4 действия на 15 секунд.
- Описывайте то, что видит камера: кто, что делает, чем закончил. «Она радуется» хуже, чем «she smiles and lowers the cup».
- Описания лучше писать на английском, как в рабочих сценариях репозитория. Язык речи задаётся отдельно.
- Общее для сцены (`camera`, `lighting`, `environment`, `visual_style`) пишите на уровне сцены. В действии указывайте только изменения.
- Предмет, который меняет состояние, заведите в `props` и меняйте через `transitions`. `from` должен дословно совпадать с текущим состоянием.
- Задайте количество явно: «exactly one cup». Запреты пишите в `negative_instructions` без слова «no»: система сама добавит «Avoid:».
- Склейка внутри сцены ненадёжна. Новый ракурс, место или одежда — новая сцена. Переход один: жёсткая склейка.

## 7. Речь

- Каждой реплике дайте `action_id`. Одно действие — одна реплика. Если привязана хотя бы одна реплика сцены, привязаны должны быть все.
- Текст реплики пишите **только** в `dialogue.text`. Повтор в `action` даёт ошибку.
- `speaker` — ID из `characters`. Если у действия есть `actors`, говорящий должен быть среди них.
- Ориентир: около 2 слов в секунду. Для 5 секунд это до 10 слов.
- Действие с речью должно быть короче 20 секунд и начинаться и заканчиваться на целом кадре.
- Нельзя отключать `native_audio`, если есть `dialogue`.
- H3 не гарантирует точность слов и губ. Прослушайте результат. Неудачную реплику можно заменить файлом через `replacement_file`, губы при этом не меняются.

## 8. Музыка, звук, титры

- **Музыка под речь:** `finish.music`, как в шаблоне, или `"provider": "file"` с полем `file`. Держите `mix.music` низким: автоматическое приглушение работает только под внешнюю озвучку `finish.dialogue`, не под речь H3.
- **Непрерывный трек на весь ролик:** корневой `soundtrack.file` (WAV или MP3). Он полностью заглушает звук сцен, поэтому с речью несовместим. Общей музыки поверх речи сразу на несколько сцен нет: `finish.music` в каждой сцене начинается заново. Если нужны и речь, и музыка, делайте одну сцену.
- Если музыку добавляете отдельно, впишите `background music` в `negative_instructions`, чтобы H3 не создал свою.
- **Титры:** `finish.output.overlays`, время от начала сцены. Не просите H3 рисовать текст. Длинную строку переносите через `\n`. Нужен `font` в `factory.local.json`.
- `burn` и `srt` берут текст только из `finish.dialogue`. Для субтитров к речи H3 используйте `overlays`.

## 9. Проверка и запуск

```powershell
video-factory validate private/my-short.json
```

```powershell
video-factory doctor private/my-short.json
```

```powershell
video-factory render private/my-short.json
```

`validate` работает без GPU, но проверяет только структуру, файлы и тайминг, а не качество промпта. `doctor` проверяет модели и сервер. Генерацию запускает только `render`.

| Ошибка | Что исправить |
|---|---|
| `Additional properties are not allowed` | Опечатка или поле не на своём уровне |
| `Timeline duration and total frame count must agree` | Длительность не кратна кадру или лишний `frame_count` |
| `Action durations must sum to scene duration` | Пересчитать действия или дать последнему `"remaining"` |
| `aspect_ratio conflicts with dimensions` | Задать `width` и `height` под пропорции |
| `Set generation.seed` | Добавить `seed` |
| `Missing character reference for …` | Добавить картинку героя в `references` или исключить его через `cast` |
| `Unexpected state of …` | `from` не совпал с текущим состоянием предмета |
| `Bind every line to a distinct existing action_id` | Не у всех реплик есть `action_id`, он повторяется или неизвестен |
| `Remove duplicate spoken text from action …` | Убрать текст реплики из `action` |
| `Event exceeds scene duration` | Титр или звук выходит за конец сцены |

## Если JSON пишет нейросеть

Дайте ей этот файл и задание по форме:

```text
Составь сценарий v4 по правилам из short-video-json.md. Верни только JSON.
Идея: …
Длительность: … с. Формат: 9:16 / 16:9 / 1:1.
Герой: … Реплики дословно и язык: …
Картинки (ID, файл, что на них): … или «нет».
Музыка: … Титры: …
```

Она не должна придумывать файлы, которых вы не назвали. Результат обязательно прогоните через `validate`.
