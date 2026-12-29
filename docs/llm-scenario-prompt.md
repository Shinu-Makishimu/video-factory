# Запрос для чата

Скопируйте текст ниже вместе с примером и добавьте свой сюжет. Ответ сохраните в `direction.json` и проверьте командой `video-factory direct direction.json --until lint`.

---

По моему сюжету верни только один JSON-объект режиссуры без разметки. Следуй примеру. Все описания для видео пиши по-английски. Название и реплики сохрани на языке сюжета.

1. Укажи direction равным 1, title, целый seed от 0 до 2000000000, format, style, language и sound со звуками места без музыки. Для фильма с речью добавь dialogue со значением sound_first.
2. Ключи cast, places, props и setups — постоянные id из латиницы, цифр и _. В cast разделяй внешность look и голос voice. Голос за кадром пометь unseen со значением true. Костюмы задай в looks как словарь описаний с look, в шоте выбери их через wear по id героя. В places опиши пустое место. В props разделяй вид look и начальное состояние starts. Указывай picture только для переданных файлов.
3. Для каждой неподвижной камеры задай place, camera и light. Пиши shots по порядку с уникальными id. Укажи setup, cast всех участников, включая говорящих, и props видимых предметов. Разных голосов в шоте должно быть не больше, чем видимых героев.
4. Для новой камеры опиши start.show. Для продолжения предыдущего кадра этой камеры пропусти start. Если время прошло или картина изменилась, задай новый start с cut равным true. При входе, выходе или изменении предмета дай end.show. В start.cast и end.cast указывай только видимых в этот момент.
5. В beats сохрани каждое действие и реплику в исходном порядке. В do опиши движение, в who перечисли исполнителей. Слова дословно перенеси только в say.text. Для речи можно опустить seconds. Целься в 5–8 секунд на шот, максимум 15. В change укажи новое состояние по id предмета. Оно действует до следующего изменения. Не повторяй автоматические вопросы о предметах. Для необязательных вопросов check ставь weight равным prefer.

Пример

```json
{
  "direction": 1,
  "title": "Поворот",
  "seed": 12,
  "format": "9:16",
  "style": "natural colours",
  "language": "Russian",
  "sound": "quiet room tone, no music",
  "dialogue": "sound_first",
  "cast": {
    "actor": {"look": "adult in a grey shirt", "voice": "soft low voice"}
  },
  "places": {"room": {"look": "plain white studio"}},
  "props": {},
  "setups": {
    "wide": {"place": "room", "camera": "locked wide shot", "light": "diffuse daylight"}
  },
  "shots": [
    {
      "id": "first",
      "setup": "wide",
      "cast": ["actor"],
      "props": [],
      "start": {"show": "The actor faces the camera.", "cast": ["actor"]},
      "beats": [
        {"do": "The actor turns left.", "who": ["actor"], "seconds": 5},
        {"do": "The actor nods.", "who": ["actor"], "say": {"who": "actor", "text": "Готово."}}
      ]
    }
  ]
}
```
