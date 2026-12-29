//! Edits of a direction. Every field of the page is named by a JSON pointer.

use serde_json::{Map, Value, json};

/// Lists of names inside a shot that point at an entry of the same section.
const CAST: [&str; 4] = ["/cast", "/start/cast", "/end/cast", "/who"];

pub fn escape(name: &str) -> String {
    name.replace('~', "~0").replace('/', "~1")
}

fn split(pointer: &str) -> Result<(&str, String), String> {
    let (parent, last) =
        pointer.rsplit_once('/').ok_or_else(|| format!("Неверный адрес поля: {pointer}"))?;
    Ok((parent, last.replace("~1", "/").replace("~0", "~")))
}

fn container<'a>(doc: &'a mut Value, pointer: &str) -> Result<&'a mut Value, String> {
    doc.pointer_mut(pointer).ok_or_else(|| format!("Нет поля {pointer}. Обновите страницу"))
}

/// Set a field. An empty optional field leaves the file, as does its empty parent.
fn set(doc: &mut Value, pointer: &str, value: Value) -> Result<(), String> {
    let (parent, key) = split(pointer)?;
    if value.is_null() {
        if doc.pointer(parent).is_some() {
            remove(doc, pointer)?;
            if matches!(doc.pointer(parent), Some(Value::Object(m)) if m.is_empty())
                && ["say", "music", "caption", "crop"].contains(&split(parent)?.1.as_str())
            {
                remove(doc, parent)?;
            }
        }
        return Ok(());
    }
    if doc.pointer(parent).is_none() {
        set(doc, parent, Value::Object(Map::new()))?;
    }
    match container(doc, parent)? {
        Value::Object(fields) => {
            fields.insert(key, value);
        }
        Value::Array(items) => {
            let index: usize = key.parse().map_err(|_| "Неверный номер")?;
            *items.get_mut(index).ok_or("Нет такой строки")? = value;
        }
        _ => return Err(format!("В {parent} нельзя добавить поле")),
    }
    Ok(())
}

fn remove(doc: &mut Value, pointer: &str) -> Result<(), String> {
    let (parent, key) = split(pointer)?;
    match container(doc, parent)? {
        Value::Object(fields) => {
            fields.shift_remove(&key);
        }
        Value::Array(items) => {
            let index: usize = key.parse().map_err(|_| "Неверный номер")?;
            if index >= items.len() {
                return Err("Такой строки уже нет. Обновите страницу".into());
            }
            items.remove(index);
        }
        _ => {}
    }
    Ok(())
}

fn free_name(taken: &Map<String, Value>, stem: &str) -> String {
    (1..)
        .map(|n| if n == 1 { stem.to_owned() } else { format!("{stem}{n}") })
        .find(|name| !taken.contains_key(name))
        .expect("endless range")
}

/// Add a new entry. A list gets it at the end, a section under a free name.
fn add(doc: &mut Value, pointer: &str, value: Value, stem: &str) -> Result<(), String> {
    if doc.pointer(pointer).is_none() {
        let empty = if stem.is_empty() { json!([]) } else { json!({}) };
        set(doc, pointer, empty)?;
    }
    match container(doc, pointer)? {
        Value::Array(items) => items.push(value),
        Value::Object(fields) => {
            let name = free_name(fields, if stem.is_empty() { "new" } else { stem });
            fields.insert(name, value);
        }
        _ => return Err("Сюда нельзя добавить запись".into()),
    }
    Ok(())
}

fn shift(doc: &mut Value, pointer: &str, by: i64) -> Result<(), String> {
    let (parent, key) = split(pointer)?;
    let Value::Array(items) = container(doc, parent)? else {
        return Err("Переставлять можно только строки списка".into());
    };
    let from: usize = key.parse().map_err(|_| "Неверный номер")?;
    let to = from as i64 + by;
    if from >= items.len() || to < 0 || to >= items.len() as i64 {
        return Ok(());
    }
    let item = items.remove(from);
    items.insert(to as usize, item);
    Ok(())
}

fn swap_name(value: Option<&mut Value>, old: &str, new: &str) {
    match value {
        Some(Value::Array(names)) => {
            for name in names.iter_mut().filter(|n| *n == old) {
                *name = json!(new);
            }
        }
        Some(text @ Value::String(_)) if *text == old => *text = json!(new),
        _ => {}
    }
}

fn swap_key(value: Option<&mut Value>, old: &str, new: &str) {
    if let Some(Value::Object(fields)) = value
        && fields.contains_key(old)
    {
        *fields = std::mem::take(fields)
            .into_iter()
            .map(|(k, v)| (if k == old { new.to_owned() } else { k }, v))
            .collect();
    }
}

/// Rename an entry of a section or a shot together with everything that names it.
fn rename(doc: &mut Value, pointer: &str, new: &str) -> Result<(), String> {
    let new = new.trim();
    if new.is_empty() {
        return Err("Имя не может быть пустым".into());
    }
    // The schema of the factory allows nothing else in names.
    if !new.chars().all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-') {
        return Err("В имени можно только латинские буквы, цифры, «_» и «-»".into());
    }
    let (parent, key) = split(pointer)?;
    if key == "id" {
        let old = doc.pointer(pointer).and_then(Value::as_str).unwrap_or("").to_owned();
        let shots = doc["shots"].as_array().into_iter().flatten();
        if old != new && shots.clone().any(|s| s["id"] == new) {
            return Err(format!("Шот {new} уже есть"));
        }
        set(doc, pointer, json!(new))?;
        for shot in doc["shots"].as_array_mut().into_iter().flatten() {
            for end in ["start", "end"] {
                for frame in ["start", "end"] {
                    let from = shot.pointer_mut(&format!("/{end}/from"));
                    swap_name(from, &format!("{old}.{frame}"), &format!("{new}.{frame}"));
                }
            }
        }
        return Ok(());
    }
    if key == new {
        return Ok(());
    }
    match container(doc, parent)? {
        Value::Object(fields) if fields.contains_key(new) => {
            return Err(format!("Имя {new} уже занято"));
        }
        Value::Object(_) => {}
        _ => return Err("Здесь нечего переименовывать".into()),
    }
    swap_key(doc.pointer_mut(parent), &key, new);
    let section = parent.trim_start_matches('/').to_owned();
    if section == "places" {
        for setup in doc["setups"].as_object_mut().into_iter().flat_map(|m| m.values_mut()) {
            swap_name(setup.get_mut("place"), &key, new);
        }
    }
    if section == "setups" {
        for setup in doc["setups"].as_object_mut().into_iter().flat_map(|m| m.values_mut()) {
            swap_name(setup.get_mut("relight"), &key, new);
            swap_name(setup.pointer_mut("/crop/of"), &key, new);
        }
    }
    let look = section.strip_prefix("cast/").and_then(|s| s.strip_suffix("/looks"));
    for shot in doc["shots"].as_array_mut().into_iter().flatten() {
        match section.as_str() {
            "cast" => {
                for list in CAST {
                    swap_name(shot.pointer_mut(list), &key, new);
                }
                swap_key(shot.get_mut("wear"), &key, new);
            }
            "props" => {
                swap_name(shot.get_mut("props"), &key, new);
                swap_key(shot.pointer_mut("/start/state"), &key, new);
            }
            "setups" => {
                swap_name(shot.get_mut("setup"), &key, new);
                for end in ["start", "end"] {
                    let from = shot.pointer_mut(&format!("/{end}/from"));
                    swap_name(from, &format!("set.{key}"), &format!("set.{new}"));
                }
            }
            _ => {}
        }
        if let Some(who) = look {
            swap_name(shot.pointer_mut(&format!("/wear/{who}")), &key, new);
        }
        for beat in shot["beats"].as_array_mut().into_iter().flatten() {
            match section.as_str() {
                "cast" => {
                    swap_name(beat.get_mut("who"), &key, new);
                    swap_name(beat.pointer_mut("/say/who"), &key, new);
                }
                "props" => swap_key(beat.get_mut("change"), &key, new),
                _ => {}
            }
        }
    }
    Ok(())
}

/// Apply one edit sent by the page.
pub fn apply(doc: &mut Value, edit: &Value) -> Result<(), String> {
    let text = |key: &str| edit[key].as_str().unwrap_or_default();
    let path = text("path");
    match text("op") {
        "set" => set(doc, path, edit["value"].clone()),
        "remove" => remove(doc, path),
        "add" => add(doc, path, edit["value"].clone(), text("stem")),
        "up" => shift(doc, path, -1),
        "down" => shift(doc, path, 1),
        "rename" => rename(doc, path, text("value")),
        other => Err(format!("Неизвестная правка {other}")),
    }
}

/// The smallest direction that has every required section.
pub fn blank(title: &str) -> Value {
    json!({
        "direction": 1, "title": title, "language": "Russian", "format": "16:9",
        "seed": 1000, "style": "photorealistic, natural light",
        "cast": {}, "places": {}, "props": {}, "setups": {}, "shots": []
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample() -> Value {
        json!({
            "cast": {"a": {"look": "x", "looks": {"wet": {"look": "y"}}}, "b": {"look": "z"}},
            "places": {"p": {"look": "room"}}, "props": {"cup": {"look": "c", "starts": "full"}},
            "setups": {"s": {"place": "p"}, "night": {"place": "p", "relight": "s"},
                       "near": {"place": "p", "crop": {"of": "s"}}},
            "shots": [
                {"id": "one", "setup": "s", "cast": ["a", "b"], "props": ["cup"], "wear": {"a": "wet"},
                 "start": {"show": "f", "cast": ["a"], "from": "set.s", "state": {"cup": "empty"}},
                 "beats": [{"do": "d", "who": ["a"], "say": {"who": "a", "text": "t"},
                            "change": {"cup": "half"}}]},
                {"id": "two", "setup": "s", "start": {"from": "one.end"}, "beats": []}
            ]
        })
    }

    fn edit(doc: &mut Value, op: &str, path: &str, value: Value) -> Result<(), String> {
        apply(doc, &json!({"op": op, "path": path, "value": value}))
    }

    #[test]
    fn empty_fields_leave_the_file() {
        let mut doc = sample();
        edit(&mut doc, "set", "/music/prompt", json!("piano")).unwrap();
        assert_eq!(doc["music"], json!({"prompt": "piano"}));
        edit(&mut doc, "set", "/music/prompt", Value::Null).unwrap();
        assert!(doc.get("music").is_none());
        edit(&mut doc, "set", "/shots/1/light", Value::Null).unwrap();
        edit(&mut doc, "set", "/shots/1/end/show", Value::Null).unwrap();
        assert!(doc["shots"][1].get("end").is_none());
    }

    #[test]
    fn rows_are_added_moved_and_removed() {
        let mut doc = sample();
        edit(&mut doc, "up", "/shots/1", Value::Null).unwrap();
        assert_eq!(doc["shots"][0]["id"], "two");
        edit(&mut doc, "up", "/shots/0", Value::Null).unwrap();
        edit(&mut doc, "add", "/shots/0/check", json!({"ask": "?"})).unwrap();
        assert_eq!(doc["shots"][0]["check"][0]["ask"], "?");
        edit(&mut doc, "remove", "/shots/0", Value::Null).unwrap();
        assert_eq!(doc["shots"].as_array().unwrap().len(), 1);
        assert!(edit(&mut doc, "remove", "/shots/7", Value::Null).is_err());
        let entry = json!({"op": "add", "path": "/cast", "stem": "a", "value": {"look": ""}});
        apply(&mut doc, &entry).unwrap();
        assert!(doc["cast"]["a2"].is_object());
    }

    #[test]
    fn a_new_name_reaches_every_reference() {
        let mut doc = sample();
        for (path, name) in [
            ("/cast/a/looks/wet", "soaked"),
            ("/cast/a", "hero"),
            ("/props/cup", "mug"),
            ("/places/p", "yard"),
            ("/setups/s", "wide"),
            ("/shots/0/id", "first"),
        ] {
            edit(&mut doc, "rename", path, json!(name)).unwrap();
        }
        let text = doc.to_string();
        for old in ["\"a\"", "\"cup\"", "\"p\"", "\"s\"", "set.s\"", "one", "\"wet\""] {
            assert!(!text.contains(old), "{old} in {text}");
        }
        assert_eq!(doc["shots"][0]["wear"], json!({"hero": "soaked"}));
        assert_eq!(doc["shots"][1]["start"]["from"], "first.end");
        // The order of the entries is the order the user sees.
        assert_eq!(doc["cast"].as_object().unwrap().keys().next().unwrap(), "hero");
        assert!(edit(&mut doc, "rename", "/cast/hero", json!("b")).is_err());
        assert!(edit(&mut doc, "rename", "/cast/hero", json!("Анна/1")).is_err());
        assert!(edit(&mut doc, "rename", "/shots/0/id", json!("two")).is_err());
    }
}
